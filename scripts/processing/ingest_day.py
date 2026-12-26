#!/usr/bin/env python3
"""Ingest ONE archive day, then free the disk again.

The 2026 archive is ~1.24 TB in total and ~3.5 GB per day. Holding a year at
once is impossible on most machines, and it is not necessary: every day is an
independent input. This script processes exactly one date and then deletes the
raw archive, leaving behind only the small daily tier.

Per day:
  1. download the release (multipart, resumable)
  2. parse the traces with the Rust extractor
  3. write data/derived/daily/<date>.parquet  (one row per aircraft)
  4. delete the raw archive and extracted traces unless --keep-raw
  5. record the outcome in the manifest

The daily tier is what the site aggregates. Nothing here requires any other
day to be present on disk.

Usage:
    python3 scripts/processing/ingest_day.py --date 2026-12-09
    python3 scripts/processing/ingest_day.py --from 2026-06-01 --to 2026-06-15
    python3 scripts/processing/ingest_day.py --date 2026-12-09 --keep-raw
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Sequence
from datetime import date, timedelta
from pathlib import Path

import siteconfig as _siteconfig


def project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True))
    tmp.replace(path)


def human(n: float) -> str:
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(n) < 1024 or unit == "TiB":
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TiB"


def free_bytes(path: Path) -> int:
    return shutil.disk_usage(path if path.exists() else path.parent).free


def run(cmd: Sequence[str | Path], root: Path, log) -> int:
    """Run a pipeline stage, streaming output to the log."""
    argv = [str(c) for c in cmd]
    log(f"  $ {' '.join(argv)}")
    try:
        proc = subprocess.run(argv, cwd=root, capture_output=True, text=True)
    except OSError as exc:
        log(f"    ! cannot execute: {exc}")
        return 127
    for line in (proc.stdout or "").splitlines():
        log(f"    {line}")
    for line in (proc.stderr or "").splitlines():
        log(f"    ! {line}")
    return proc.returncode


def retain_industrial(derived, code):
    from industrial_scope import filter_pair
    import tempfile
    with tempfile.TemporaryDirectory(dir=derived.parent) as tmp:
        pair = (derived, derived.with_suffix(".points.parquet"))
        staged = tuple(Path(tmp) / path.name for path in pair)
        filter_pair(pair, staged, code)
        for src, dst in zip(reversed(staged), reversed(pair)):
            if src.exists():
                src.replace(dst)


def ingest_one(ds: str, root: Path, args, log) -> dict:
    """Process one archive date. Returns a manifest record."""
    record = {
        "date": ds,
        "started_at": now_iso(),
        "status": "pending",
    }
    # Annotated explicitly: the initial values are all str, which would
    # otherwise narrow the dict to dict[str, str] and reject int fields.
    record: dict[str, object] = {
        "date": ds,
        "started_at": now_iso(),
        "status": "pending",
    }
    # Site-scoped output: a second site must not overwrite Toulouse's daily
    # parquet. Raw stays global - the adsb.lol release is the same archive.
    derived = _siteconfig.active_site().derived / "daily" / f"{ds}.parquet"
    if derived.exists() and not args.force:
        record["status"] = "skipped"
        record["reason"] = "daily parquet already present"
        log(f"{ds}: already ingested, skipping (use --force to redo)")
        return record

    # A day costs its archive size twice (parts + assembled tar) plus a
    # margin; refuse rather than fill the disk half-way through. The floor is
    # a safety net, not a hard ceiling: the backfill is strictly serialized and
    # deletes each day's raw archive after parsing, so a day's peak (~9.5G)
    # sits well under this. Override with INGEST_DISK_GUARD_GB to run tighter.
    try:
        guard_gb = int(os.environ.get("INGEST_DISK_GUARD_GB", "10"))
    except ValueError:
        guard_gb = 10
    need = guard_gb * 1024**3
    avail = free_bytes(root / "data")
    if avail < need:
        record["status"] = "insufficient_disk"
        record["free_bytes"] = avail
        log(f"{ds}: not enough disk ({human(avail)} free, need ~{human(need)})")
        return record

    # 1. download
    dl = [sys.executable, "scripts/adsblol/download_archive.py",
          "--date", ds, "--extract", "--keep-parts"]
    rc = run(dl, root, log)
    if rc != 0:
        record["status"] = "download_failed"
        record["rc"] = rc
        return record

    # 2. parse
    raw_dir = root / "data/raw/adsblol" / ds[:4] / ds / "extracted"
    if not raw_dir.exists():
        record["status"] = "no_extracted_traces"
        return record
    parser = root / "rust/trace_parser/target/release/trace_parser"
    if not parser.exists() or (root / "rust/trace_parser/src/main.rs").stat().st_mtime > parser.stat().st_mtime:
        log("building Rust parser")
        if run(["mise", "exec", "--", "cargo", "build", "--release",
             "--manifest-path", "rust/trace_parser/Cargo.toml"], root, log) != 0:
            raise RuntimeError("trace parser build failed")

    derived.parent.mkdir(parents=True, exist_ok=True)

    # Origin/destination needs the global airport table. It is optional: if the
    # file is absent the parser still runs, just without O/D columns.
    airports = root / "data/reference/airports.json"
    od_args: list[str] = []
    if airports.exists():
        od_args = ["--airports", str(airports),
                   "--airport-match-km", str(args.airport_match_km)]
    else:
        log(f"{ds}: no {airports}; parsing without O/D")

    rc = run([parser,
              "--in", raw_dir,
              "--out", derived.with_suffix(".points.parquet"),
              "--daily-out", derived,
              "--date", ds,
              "--lat", str(args.lat),
              "--lon", str(args.lon),
              "--radius-km", str(args.radius_km)] + od_args, root, log)
    if rc != 0:
        record["status"] = "parse_failed"
        record["rc"] = rc
        return record

    retain_industrial(derived, _siteconfig.active_site().icao)
    # 3. measure what we kept
    size = derived.stat().st_size if derived.exists() else 0
    record["daily_bytes"] = size
    record["finished_at"] = now_iso()
    record["status"] = "ok"

    # 4. free the disk. The raw archive is the whole point of this script:
    #    without deleting it, a year loop cannot run on a normal machine.
    if not args.keep_raw:
        day_dir = root / "data/raw/adsblol" / ds[:4] / ds
        freed = sum(f.stat().st_size for f in day_dir.rglob("*") if f.is_file())
        try:
            shutil.rmtree(day_dir)
        except OSError as exc:
            log(f"{ds}: warning: could not delete {day_dir}: {exc}")
        record["freed_bytes"] = freed
        log(f"{ds}: freed {human(freed)} of raw archive")

    return record


def _parser_path(root: Path, log) -> Path:
    """The Rust trace parser, rebuilt if the source is newer."""
    parser = root / "rust/trace_parser/target/release/trace_parser"
    src = root / "rust/trace_parser/src/main.rs"
    if not parser.exists() or src.stat().st_mtime > parser.stat().st_mtime:
        log("building Rust parser")
        if run(["mise", "exec", "--", "cargo", "build", "--release",
                "--manifest-path", "rust/trace_parser/Cargo.toml"], root, log) != 0:
            raise RuntimeError("trace parser build failed")
    return parser


def _parse_site(ds: str, root: Path, site, args, log) -> dict:
    """Parse one site's circle from the day's extracted traces.

    The raw archive is GLOBAL and already on disk: the adsb.lol release is the
    same file for every airport, and the 30 km circle is applied here. So one
    download can feed every site.
    """
    rec: dict[str, object] = {"site": site.id, "date": ds, "status": "pending"}
    derived = site.derived / "daily" / f"{ds}.parquet"
    if derived.exists() and not args.force:
        rec["status"] = "skipped"
        log(f"{ds} [{site.icao}]: already ingested, skipping")
        return rec

    raw_dir = root / "data/raw/adsblol" / ds[:4] / ds / "extracted"
    if not raw_dir.exists():
        rec["status"] = "no_extracted_traces"
        return rec

    parser = _parser_path(root, log)
    derived.parent.mkdir(parents=True, exist_ok=True)
    airports = root / "data/reference/airports.json"
    od_args: list[str] = []
    if airports.exists():
        od_args = ["--airports", str(airports),
                   "--airport-match-km", str(args.airport_match_km)]

    rc = run([parser,
              "--in", raw_dir,
              "--out", derived.with_suffix(".points.parquet"),
              "--daily-out", derived,
              "--date", ds,
              "--lat", str(site.lat),
              "--lon", str(site.lon),
              "--radius-km", str(site.radius_km)] + od_args, root, log)
    if rc != 0:
        rec["status"] = "parse_failed"
        rec["rc"] = rc
        return rec
    retain_industrial(derived, site.icao)
    rec["daily_bytes"] = derived.stat().st_size if derived.exists() else 0
    rec["status"] = "ok"
    log(f"{ds} [{site.icao}]: ok ({derived.stat().st_size if derived.exists() else 0} bytes)")
    return rec


def ingest_all_sites(ds: str, root: Path, args, log) -> dict:
    """One download, every site: parse each site's circle from the same traces.

    The alternative - one full ingest per site - downloads the ~2.6 GB global
    archive again for each airport, which is pure waste. The archive does not
    depend on the site; only the circle does.
    """
    sites = [_siteconfig.load_site(sid) for sid in _siteconfig.site_ids()]
    todo = [s for s in sites
            if args.force or not (s.derived / "daily" / f"{ds}.parquet").exists()]
    record: dict[str, object] = {"date": ds, "started_at": now_iso()}
    if not todo:
        record["status"] = "skipped"
        log(f"{ds}: all {len(sites)} site(s) already ingested, skipping")
        return record

    try:
        guard_gb = int(os.environ.get("INGEST_DISK_GUARD_GB", "10"))
    except ValueError:
        guard_gb = 10
    need = guard_gb * 1024**3
    avail = free_bytes(root / "data")
    if avail < need:
        record["status"] = "insufficient_disk"
        record["free_bytes"] = avail
        log(f"{ds}: not enough disk ({human(avail)} free, need ~{human(need)})")
        return record

    # 1. ONE download + extract, shared by every site
    dl = [sys.executable, "scripts/adsblol/download_archive.py",
          "--date", ds, "--extract", "--keep-parts"]
    if run(dl, root, log) != 0:
        record["status"] = "download_failed"
        return record

    # 2. parse each site's circle from those traces
    per_site = [_parse_site(ds, root, site, args, log) for site in todo]
    record["sites"] = per_site
    ok = sum(1 for r in per_site if r["status"] == "ok")
    skipped = sum(1 for r in per_site if r["status"] == "skipped")
    record["ok"] = ok
    record["skipped"] = skipped
    record["status"] = "ok" if ok or skipped else "failed"

    # 3. free the shared raw archive once, after every site has read it
    if not args.keep_raw:
        day_dir = root / "data/raw/adsblol" / ds[:4] / ds
        try:
            shutil.rmtree(day_dir)
        except OSError as exc:
            log(f"{ds}: warning: could not delete {day_dir}: {exc}")
    record["finished_at"] = now_iso()
    return record


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--date", help="single archive date YYYY-MM-DD")
    ap.add_argument("--from", dest="start", help="first date (inclusive)")
    ap.add_argument("--to", dest="end", help="last date (inclusive)")
    # Defaults come from the active site in config/sites.yaml, so the circle
    # centre follows the site rather than being baked in.
    # SITE=all is only meaningful with --all-sites: the per-site circle comes
    # from config, not from these defaults, and "all" is not a site id.
    try:
        _site = _siteconfig.active_site()
    except KeyError:
        _site = None
    ap.add_argument("--lat", type=float, default=_site.lat if _site else 0.0)
    ap.add_argument("--lon", type=float, default=_site.lon if _site else 0.0)
    ap.add_argument("--radius-km", type=float, default=_site.radius_km if _site else 30.0)
    ap.add_argument("--airport-match-km", type=float, default=8.0,
                    help="max distance from a point to attribute it to an airport")
    ap.add_argument("--keep-raw", action="store_true",
                    help="do not delete the archive after parsing")
    ap.add_argument("--force", action="store_true", help="re-ingest existing days")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--all-sites", action="store_true",
                    help="download once and parse every configured site's circle "
                         "(saves re-downloading the global archive per site)")
    args = ap.parse_args()

    root = project_root()

    def log(msg: str) -> None:
        print(msg, flush=True)

    if args.date:
        dates = [args.date]
    elif args.start and args.end:
        d0, d1 = date.fromisoformat(args.start), date.fromisoformat(args.end)
        if d1 < d0:
            log("error: --to must not be before --from")
            return 2
        dates = [(d0 + timedelta(days=i)).isoformat()
                 for i in range((d1 - d0).days + 1)]
    else:
        log("error: give --date, or --from and --to")
        return 2

    manifest_path = root / "data/manifests/ingest.json"
    loaded = load_json(manifest_path, {})
    manifest: dict[str, object] = loaded if isinstance(loaded, dict) else {}
    days = manifest.get("days")
    if not isinstance(days, dict):
        days = {}
        manifest["days"] = days

    ok = failed = 0
    for i, ds in enumerate(dates, 1):
        log(f"[{i}/{len(dates)}] {ds}")
        if args.dry_run:
            days[ds] = {"status": "planned"}
            save_json(manifest_path, manifest)
            continue
        rec = (ingest_all_sites(ds, root, args, log) if args.all_sites
               else ingest_one(ds, root, args, log))
        days[ds] = rec
        save_json(manifest_path, manifest)
        if rec["status"] == "ok":
            ok += 1
        elif rec["status"] != "skipped":
            failed += 1

    manifest["updated_at"] = now_iso()
    manifest["ok"] = ok
    manifest["failed"] = failed
    save_json(manifest_path, manifest)
    log(f"\ndone: {ok} ok, {failed} failed, {len(dates)} planned")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
