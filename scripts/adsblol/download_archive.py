#!/usr/bin/env python3
"""Download an adsb.lol daily release and reassemble its multipart tar.

Each daily release is published as a set of ``.tar.aa``, ``.tar.ab`` ... parts
(each part under GitHub's 2 GB asset limit).  Concatenating the parts in
lexical order yields a valid tar file.

Design points:
  * Resumable: parts are downloaded to ``<name>.part`` then atomically renamed,
    and a manifest records per-part byte counts.  Interrupted downloads resume
    with an HTTP Range request from the last byte.
  * Integrity: download size is compared against the API-reported size; a
    SHA-256 of the reassembled tar is recorded for provenance.
  * Safe extraction: never shells out to tar and never trusts member paths.
    Only ``./traces/<bucket>/trace_full_<hex>.json`` and ``./acas/*`` members
    are extracted, and each path is validated to stay inside the destination.
  * Disk guard: refuses to start unless the free space covers the expected
    volume plus a safety margin.

Usage:
    python3 scripts/adsblol/download_archive.py --date 2026-12-09
    python3 scripts/adsblol/download_archive.py --date 2026-12-09 --pod prod
    python3 scripts/adsblol/download_archive.py --date 2026-12-09 --extract
    python3 scripts/adsblol/download_archive.py --date 2026-12-09 --keep-parts
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO

CHUNK = 1 << 20  # 1 MiB
SAFETY_MARGIN = 2 * (1 << 30)  # keep 2 GiB headroom
ALLOWED_ROOTS = ("traces/", "acas/")


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------
def project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return default


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True))
    tmp.replace(path)


def free_bytes(path: Path) -> int:
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return shutil.disk_usage(probe).free


def human(n: float) -> str:
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(n) < 1024 or unit == "TiB":
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TiB"


# --------------------------------------------------------------------------
# download with resume
# --------------------------------------------------------------------------
def download_part(url: str, dest: Path, expected: int, token: str | None,
                  retries: int = 5) -> int:
    """Download one part, resuming if a ``.part`` file already exists.

    Returns the number of bytes on disk.  Raises on unrecoverable failure.
    """
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https":
        raise ValueError(f"refusing non-https asset URL: {url!r}")

    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size == expected:
        return expected

    tmp = dest.with_suffix(dest.suffix + ".part")
    have = tmp.stat().st_size if tmp.exists() else 0
    if have > expected:
        tmp.unlink()  # stale/corrupt partial: start over
        have = 0

    for attempt in range(retries):
        try:
            headers = {"User-Agent": "toulouse-airbus-flow-tracker"}
            if token:
                headers["Authorization"] = f"Bearer {token}"
            if have:
                headers["Range"] = f"bytes={have}-"
            req = urllib.request.Request(url, headers=headers)  # noqa: S310
            with urllib.request.urlopen(req, timeout=120) as resp:  # noqa: S310
                if have and resp.status != 206:
                    # Server ignored Range: restart from scratch.
                    have = 0
                mode = "ab" if have else "wb"
                with open(tmp, mode) as fh:
                    while True:
                        block = resp.read(CHUNK)
                        if not block:
                            break
                        fh.write(block)
                        have += len(block)
            if have == expected:
                tmp.replace(dest)
                return have
            # Short read: loop and retry with Range from where we stopped.
            print(f"    short read {human(have)}/{human(expected)}, retrying",
                  file=sys.stderr)
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 429, 500, 502, 503, 504):
                wait = int(exc.headers.get("Retry-After") or 0) or 2 ** attempt
                print(f"    HTTP {exc.code}; retry in {wait}s", file=sys.stderr)
                time.sleep(wait)
                continue
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            print(f"    network error ({exc}); retry {attempt + 1}/{retries}",
                  file=sys.stderr)
            time.sleep(2 ** attempt)
            have = tmp.stat().st_size if tmp.exists() else 0
            continue
    raise RuntimeError(f"failed to download {dest.name} after {retries} tries")


def _gh_token() -> str | None:
    """Return a GitHub token from the gh CLI, else the environment."""
    try:
        out = subprocess.run(["gh", "auth", "token"], capture_output=True,
                             text=True, timeout=15)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except (FileNotFoundError, subprocess.SubprocessError, OSError):
        pass
    return os.environ.get("GITHUB_TOKEN") or None


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:  # noqa: PTH123 - streamed hashing
            for block in iter(lambda: fh.read(CHUNK), b""):
                h.update(block)
    except OSError as exc:
        raise RuntimeError(f"cannot hash {path}: {exc}") from exc
    return h.hexdigest()


def reassemble(tar_path: Path, parts: list[Path]) -> Path:
    """Concatenate ``.aa/.ab/...`` parts into one tar file."""
    if tar_path.exists() and tar_path.stat().st_size == sum(
            p.stat().st_size for p in parts):
        return tar_path
    tmp = tar_path.with_suffix(".tar.assembling")
    try:
        with open(tmp, "wb") as out:  # noqa: PTH123 - streamed copy
            for part in parts:
                with open(part, "rb") as fh:  # noqa: PTH123 - streamed copy
                    shutil.copyfileobj(fh, out, CHUNK)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"cannot assemble {tar_path.name}: {exc}") from exc
    tmp.replace(tar_path)
    return tar_path


# --------------------------------------------------------------------------
# safe tar extraction (pure python, no shell)
# --------------------------------------------------------------------------
def _parse_octal(field: bytes) -> int:
    raw = field.split(b"\0", 1)[0].strip()
    if not raw:
        return 0
    try:
        return int(raw, 8)
    except ValueError:
        return 0


def _safe_member_path(name: str) -> str | None:
    """Return a sanitised relative member path, or None if unacceptable."""
    if name.startswith("./"):
        name = name[2:]
    name = name.strip("/")
    if not name:
        return None
    parts = Path(name).parts
    if any(p in ("..", "") for p in parts) or name.startswith("/"):
        return None
    if "\\" in name:  # never expected in a tar; treat as hostile
        return None
    if not name.startswith(ALLOWED_ROOTS):
        return None
    return name


def _pax_path(block: bytes, size: int) -> str | None:
    """Extract the ``path=`` record from a PAX extended header payload."""
    payload = block[:size]
    for record in payload.split(b"\n"):
        if b" path=" in record or record.startswith(b"path="):
            _, _, value = record.partition(b"path=")
            try:
                return value.decode("utf-8", "replace")
            except Exception:  # noqa: BLE001 - defensive only
                return None
    return None


def iter_tar_members(tar_path: Path) -> Iterator[tuple[str, int, int]]:
    """Yield (name, offset, size) for regular files in the tar stream.

    A minimal reader: enough for ustar + PAX records produced by GNU tar,
    without trusting a system tar binary.
    """
    try:
        with open(tar_path, "rb") as fh:  # noqa: PTH123 - random-access tar reader
            yield from _read_tar_stream(fh)
    except OSError as exc:
        raise RuntimeError(f"cannot read tar {tar_path}: {exc}") from exc


def _read_tar_stream(fh: BinaryIO) -> Iterator[tuple[str, int, int]]:
    pos = 0
    fh.seek(0, os.SEEK_END)
    total = fh.tell()
    fh.seek(0)
    while pos + 512 <= total:
        fh.seek(pos)
        header = fh.read(512)
        if len(header) < 512:
            break
        if header == b"\0" * 512:  # end-of-archive marker
            break
        name = header[0:100].rstrip(b"\0").decode("utf-8", "replace")
        size = _parse_octal(header[124:136])
        flag = header[156:157]
        typeflag = flag.decode("latin-1") if flag else "0"
        prefix = header[345:500].rstrip(b"\0").decode("utf-8", "replace")
        if prefix and typeflag == "0":
            name = f"{prefix}/{name}"
        data_off = pos + 512
        padded = data_off + ((size + 511) // 512) * 512

        if typeflag == "x":  # PAX extended header: overrides next name
            fh.seek(data_off)
            pax = _pax_path(fh.read(size), size)
            pos = padded
            if not pax:
                continue
            # Read the following real header for size/type.
            fh.seek(pos)
            header = fh.read(512)
            if len(header) < 512:
                break
            size = _parse_octal(header[124:136])
            flag = header[156:157]
            typeflag = flag.decode("latin-1") if flag else "0"
            data_off = pos + 512
            padded = data_off + ((size + 511) // 512) * 512
            name = pax

        if typeflag in ("0", "\0"):
            yield name, data_off, size
        pos = padded


def extract_traces(tar_path: Path, dest: Path,
                   progress_every: int = 20000) -> dict:
    """Extract trace and acas members from ``tar_path`` into ``dest``."""
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    stats = {"files": 0, "bytes": 0, "skipped": 0, "rejected": 0}
    started = time.time()
    try:
        with open(tar_path, "rb") as src:  # noqa: PTH123 - random-access tar reader
            for i, (name, offset, size) in enumerate(_read_tar_stream(src)):
                _extract_one(src, name, offset, size, dest, root, stats)
                if progress_every and i and i % progress_every == 0:
                    rate = stats["bytes"] / max(1e-6, time.time() - started)
                    print(f"    {i} members, {stats['files']} written, "
                          f"{human(stats['bytes'])}, {human(rate)}/s")
    except OSError as exc:
        raise RuntimeError(f"cannot read tar {tar_path}: {exc}") from exc
    return stats


def _extract_one(src: BinaryIO, name: str, offset: int, size: int,
                 dest: Path, root: Path, stats: dict) -> None:
    rel = _safe_member_path(name)
    if rel is None:
        stats["rejected"] += 1
        return
    target = (dest / rel).resolve()
    if root not in target.parents and target != root:
        stats["rejected"] += 1
        return
    if target.exists() and target.stat().st_size == size:
        stats["skipped"] += 1
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    src.seek(offset)
    remaining = size
    tmp = target.with_suffix(target.suffix + ".part")
    try:
        with open(tmp, "wb") as out:  # noqa: PTH123 - streamed copy
            while remaining > 0:
                block = src.read(min(CHUNK, remaining))
                if not block:
                    break
                out.write(block)
                remaining -= len(block)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"cannot write {target}: {exc}") from exc
    tmp.replace(target)
    stats["files"] += 1
    stats["bytes"] += size


# --------------------------------------------------------------------------
# main flow
# --------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--date", required=True, help="archive date, YYYY-MM-DD")
    ap.add_argument("--pod", default=None,
                    help="release pod (default: inventory preferred_pod)")
    ap.add_argument("--out", default=None, help="data root (default: <project>/data)")
    ap.add_argument("--extract", action="store_true", help="extract traces after download")
    ap.add_argument("--keep-parts", action="store_true",
                    help="keep the multipart pieces after assembling the tar")
    ap.add_argument("--keep-tar", action="store_true",
                    help="keep the assembled tar after extraction")
    ap.add_argument("--force", action="store_true", help="re-download even if complete")
    args = ap.parse_args()

    root = project_root()
    data_root = Path(args.out) if args.out else root / "data"
    ds = args.date

    year = datetime.strptime(ds, "%Y-%m-%d").year
    suffix = "" if year == 2026 else f"-{year}"
    inventory = load_json(data_root / f"manifests/release_inventory{suffix}.json", None)
    if not inventory or ds not in inventory.get("days", {}):
        print(f"error: {ds} is not in the release inventory; run discover first",
              file=sys.stderr)
        return 2
    day = inventory["days"][ds]
    pod = args.pod or day["preferred_pod"]
    if pod not in day["pods"]:
        print(f"error: pod {pod!r} unavailable for {ds}; have "
              f"{sorted(day['pods'])}", file=sys.stderr)
        return 2
    release = day["pods"][pod]
    assets = release["assets"]
    expected = sum(a["size"] for a in assets)

    raw_dir = data_root / f"raw/adsblol/{year}" / ds
    manifest_path = data_root / "manifests/downloads" / f"{ds}.json"
    manifest = load_json(manifest_path, {
        "date": ds, "pod": pod, "tag": release["tag"],
        "assets": [{"name": a["name"], "url": a["url"], "expected": a["size"]}
                   for a in assets],
        "status": "pending", "parts": {},
    })
    manifest.update({"tag": release["tag"], "pod": pod,
                     "expected_bytes": expected, "updated_at": now_iso()})

    # Disk guard: need room for parts + the tar (same size) unless we drop parts.
    need = expected if args.keep_parts else expected * 2
    avail = free_bytes(data_root)
    print(f"{ds} pod={pod} parts={len(assets)} expected={human(expected)} "
          f"free={human(avail)}")
    if avail < need + SAFETY_MARGIN:
        print(f"error: need ~{human(need + SAFETY_MARGIN)} free, only "
              f"{human(avail)} available. Free space or choose another date.",
              file=sys.stderr)
        manifest["status"] = "insufficient_disk"
        save_json(manifest_path, manifest)
        return 3

    token = _gh_token()

    raw_dir.mkdir(parents=True, exist_ok=True)
    parts: list[Path] = []
    try:
        for asset in assets:
            dest = raw_dir / asset["name"]
            print(f"  {asset['name']} ({human(asset['size'])})")
            if not args.force:
                download_part(asset["url"], dest, asset["size"], token)
            prefix = manifest["parts"].get(asset["name"], {})
            if not prefix.get("sha256") or args.force:
                prefix["sha256"] = sha256_file(dest)
            manifest["parts"][asset["name"]] = {
                **prefix, "bytes": dest.stat().st_size,
                "expected": asset["size"], "complete": True,
            }
            save_json(manifest_path, manifest)
            parts.append(dest)
        manifest["status"] = "downloaded"
        save_json(manifest_path, manifest)
    except (RuntimeError, urllib.error.URLError) as exc:
        manifest["status"] = "error"
        manifest["error"] = str(exc)
        save_json(manifest_path, manifest)
        print(f"error: {exc}", file=sys.stderr)
        return 1

    tar_path = raw_dir / f"{release['tag']}.tar"
    print(f"assembling {tar_path.name}")
    reassemble(tar_path, parts)
    if not manifest.get("tar_sha256"):
        manifest["tar_sha256"] = sha256_file(tar_path)
    manifest["tar_bytes"] = tar_path.stat().st_size
    manifest["status"] = "assembled"
    save_json(manifest_path, manifest)
    if not args.keep_parts:
        for p in parts:
            p.unlink(missing_ok=True)

    if args.extract:
        dest = raw_dir / "extracted"
        print(f"extracting into {dest}")
        stats = extract_traces(tar_path, dest)
        manifest["extract"] = stats
        manifest["status"] = "extracted"
        save_json(manifest_path, manifest)
        print(f"extracted {stats['files']} files, {human(stats['bytes'])} "
              f"(skipped {stats['skipped']}, rejected {stats['rejected']})")
        if not args.keep_tar:
            tar_path.unlink(missing_ok=True)
            manifest["status"] = "ready"

    save_json(manifest_path, manifest)
    print(f"ok: {ds} -> {manifest['status']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
