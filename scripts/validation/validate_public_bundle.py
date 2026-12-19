#!/usr/bin/env python3
"""Validate a candidate public bundle before it may enter public output.

The rolling release asset (``toulouse-build``) is consumed by two public
hosts: ``www.girard-davila.net/airbus-tracker/`` (girard-davila.net
deploy.yml) and ``alx.github.io/airbus-tracker/`` (this repository's
pages.yml via build_pages.py). Neither consumer verifies which edition of
the data the asset carries, and the publisher (scripts/daily_update.sh)
currently uploads the subscriber (full-data) tier with gating deferred.
This validator is the fail-closed gate that must pass before a bundle may
enter public output. It changes nothing by itself; wiring it into the
production paths is a deliberate, documented migration step
(see docs/release-boundary.md).

Checks — every one must pass; any doubt rejects:

1. The archive opens and contains no unsafe member paths.
2. Every expected site is present and no unexpected site is present (a
   top-level directory carrying ``data/release.json`` is a site; asset
   directories such as css/ js/ img/ vendor/ are not).
3. Per site, ``data/release.json`` exists and parses.
4. Its ``tier`` equals the expected tier; an unknown tier rejects.
5. Per site, ``api/v1/manifest.json`` exists and parses, and its ``tier``
   agrees with release.json — edition metadata must not disagree.
6. A cutoff is determinable: the release.json ``cutoff`` field when
   present, else ``--cutoff``. Without one the edition cannot be verified
   and the bundle rejects (fail closed).
7. The newest date in ``data/daily.json`` is strictly older than the
   cutoff (the public tier withholds the rolling recent window,
   exclusive). An empty date series rejects.
8. Every file listed in release.json (``downloads``, ``json_feeds``) and
   in the manifest ``sha256`` map exists and matches its recorded byte
   count and sha256. Any mismatch or missing file rejects.

On success the validator writes a receipt (``--receipt``) recording, per
site: tier, release id, code commit, cutoff, observed window, the number
of files verified and a digest over the verified asset inventory. The
receipt proves only that these checks passed at validation time. It does
not prove the data is exact, and it is not a licence-compliance
attestation; the release id alone proves nothing about either.

Usage::

    validate_public_bundle.py BUNDLE.tar.gz
        [--expected-sites SITE ...] [--tier public]
        [--cutoff YYYY-MM-DD] [--receipt PATH]

Exit codes: 0 valid, 1 rejected, 2 usage error.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import re
import sys
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

KNOWN_TIERS = ("public", "subscriber")
# Top-level bundle directories that are portal assets, not sites.
ASSET_DIRS = {"css", "js", "img", "vendor", "fonts", "images"}
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def extract_safe(archive: Path, dest: Path) -> None:
    """Extract the bundle, refusing absolute paths and '..' traversal."""
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar.getmembers():
            p = PurePosixPath(member.name)
            if p.is_absolute() or ".." in p.parts:
                raise ValueError(f"unsafe member path in archive: {member.name}")
        try:
            tar.extractall(dest, filter="data")  # Python >= 3.12
        except TypeError:  # pragma: no cover - older interpreters
            tar.extractall(dest)


def load_json(path: Path) -> dict:
    """Parse a JSON document; raise ValueError when missing or malformed."""
    if not path.is_file():
        raise ValueError(f"missing {path.name}")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"malformed {path.name}: {exc}") from exc
    if not isinstance(doc, dict):
        raise ValueError(f"malformed {path.name}: expected an object")
    return doc


def verify_hashed(root: Path, base: Path, entries: dict,
                  inventory: list[tuple[str, str]], site: str,
                  errors: list[str]) -> None:
    """Verify one {name: {path, bytes?, sha256}} map; record into inventory."""
    for name, entry in sorted(entries.items()):
        if not isinstance(entry, dict):
            errors.append(f"{site}: {name}: malformed entry")
            continue
        rel = entry.get("path")
        want = entry.get("sha256")
        if not isinstance(rel, str) or not isinstance(want, str):
            errors.append(f"{site}: {name}: entry lacks path/sha256")
            continue
        target = (base / rel).resolve()
        try:
            target.relative_to(root.resolve())
        except ValueError:
            errors.append(f"{site}: {name}: path escapes the site tree")
            continue
        if not target.is_file():
            errors.append(f"{site}: {name}: listed file missing ({rel})")
            continue
        got_bytes = target.stat().st_size
        if "bytes" in entry and entry["bytes"] != got_bytes:
            errors.append(
                f"{site}: {name}: byte count {got_bytes} != {entry['bytes']}")
            continue
        got = sha256_file(target)
        if got != want:
            errors.append(f"{site}: {name}: sha256 mismatch ({rel})")
            continue
        inventory.append((f"{site}/{rel}", got))


def validate_site(site_dir: Path, site: str, expected_tier: str,
                  cutoff_arg: str | None,
                  inventory: list[tuple[str, str]],
                  errors: list[str]) -> dict | None:
    """Validate one site; return its receipt fragment or None on error."""
    release_path = site_dir / "data" / "release.json"
    try:
        release = load_json(release_path)
    except ValueError as exc:
        errors.append(f"{site}: {exc}")
        return None

    tier = release.get("tier")
    if tier not in KNOWN_TIERS:
        errors.append(f"{site}: unknown or missing tier {tier!r}")
        return None
    if tier != expected_tier:
        errors.append(
            f"{site}: tier is {tier!r}, expected {expected_tier!r}")
        return None

    try:
        manifest = load_json(site_dir / "api" / "v1" / "manifest.json")
    except ValueError as exc:
        errors.append(f"{site}: {exc}")
        return None
    manifest_tier = manifest.get("tier")
    if manifest_tier != tier:
        errors.append(
            f"{site}: manifest tier {manifest_tier!r} disagrees with "
            f"release tier {tier!r}")
        return None

    # Cutoff: recorded in release.json when present, else the argument.
    cutoff = release.get("cutoff")
    cutoff_source = "release.json"
    if not (isinstance(cutoff, str) and DATE_RE.match(cutoff)):
        cutoff = cutoff_arg
        cutoff_source = "argument"
    if not (isinstance(cutoff, str) and DATE_RE.match(cutoff)):
        errors.append(
            f"{site}: cutoff not determinable (no valid release.json "
            "cutoff field and no --cutoff); edition unverifiable")
        return None

    # Cutoff compliance: newest observed date must be strictly older.
    try:
        daily = load_json(site_dir / "data" / "daily.json")
    except ValueError as exc:
        errors.append(f"{site}: {exc}")
        return None
    dates = daily.get("dates")
    if not isinstance(dates, list) or not dates:
        errors.append(f"{site}: daily.json has no usable date series")
        return None
    bad = [d for d in dates if not (isinstance(d, str) and DATE_RE.match(d))]
    if bad:
        errors.append(f"{site}: daily.json has malformed dates: {bad[:3]}")
        return None
    newest = max(dates)
    if newest >= cutoff:
        errors.append(
            f"{site}: newest observed date {newest} is not older than "
            f"cutoff {cutoff} (public tier leak)")
        return None

    # Byte-level verification of every listed asset.
    before = len(inventory)
    verify_hashed(site_dir, site_dir / "data", release.get("downloads", {}),
                  inventory, site, errors)
    verify_hashed(site_dir, site_dir / "data", release.get("json_feeds", {}),
                  inventory, site, errors)
    manifest_hashes = manifest.get("sha256")
    if not isinstance(manifest_hashes, dict):
        errors.append(f"{site}: manifest has no sha256 map")
        return None
    for key, want in sorted(manifest_hashes.items()):
        # Keys are relative to api/v1/ and may climb into the site's data
        # tree ("../../data/industrial.json"); the resolved target must
        # stay inside the site directory.
        if PurePosixPath(key).is_absolute():
            errors.append(f"{site}: manifest key escapes site tree: {key}")
            continue
        target = (site_dir / "api" / "v1" / key).resolve()
        try:
            target.relative_to(site_dir.resolve())
        except ValueError:
            errors.append(f"{site}: manifest key escapes site tree: {key}")
            continue
        if not target.is_file():
            errors.append(f"{site}: manifest file missing ({key})")
            continue
        got = sha256_file(target)
        if got != want:
            errors.append(f"{site}: manifest sha256 mismatch ({key})")
            continue
        inventory.append((f"{site}/api/v1/{key}", got))

    if len(inventory) == before:
        errors.append(f"{site}: no assets were verified (empty inventory)")
        return None

    return {
        "tier": tier,
        "release": release.get("release"),
        "code_commit": release.get("code_commit"),
        "cutoff": cutoff,
        "cutoff_source": cutoff_source,
        "observed_window": {"from": min(dates), "to": newest},
        "files_verified": len(inventory) - before,
    }


def validate(bundle: Path, expected_sites: list[str], expected_tier: str,
             cutoff_arg: str | None) -> tuple[dict | None, list[str]]:
    """Validate a bundle. Returns (receipt|None, error list)."""
    errors: list[str] = []
    if expected_tier not in KNOWN_TIERS:
        return None, [f"unknown expected tier {expected_tier!r}"]
    if not expected_sites:
        return None, ["no expected sites given"]

    with tempfile.TemporaryDirectory(prefix="ael-bundle-") as tmp:
        root = Path(tmp)
        try:
            extract_safe(bundle, root)
        except (tarfile.TarError, ValueError, OSError) as exc:
            return None, [f"cannot open archive: {exc}"]

        # Site discovery: a top-level directory with data/release.json.
        found = sorted(
            p.name for p in root.iterdir()
            if p.is_dir() and p.name not in ASSET_DIRS
            and (p / "data" / "release.json").is_file()
        )
        missing = [s for s in expected_sites if s not in found]
        unexpected = [s for s in found if s not in expected_sites]
        if missing:
            errors.append(f"missing expected site(s): {missing}")
        if unexpected:
            errors.append(f"unexpected site(s) in bundle: {unexpected}")

        inventory: list[tuple[str, str]] = []
        sites: dict[str, dict] = {}
        if not errors:
            for site in expected_sites:
                frag = validate_site(root / site, site, expected_tier,
                                     cutoff_arg, inventory, errors)
                if frag is None:
                    break
                sites[site] = frag

        if errors or not sites:
            return None, errors

        digest_input = "\n".join(f"{p} {h}" for p, h in sorted(inventory))
        receipt = {
            "validated_at": datetime.now(timezone.utc)
                                   .replace(microsecond=0).isoformat(),
            "bundle_sha256": sha256_file(bundle),
            "expected_tier": expected_tier,
            "sites": sites,
            "inventory_files": len(inventory),
            "inventory_digest": hashlib.sha256(
                digest_input.encode()).hexdigest(),
            "not_proven": [
                "the release id alone does not prove the data is exact",
                "this receipt is not a licence-compliance attestation",
                "code_commit is the short SHA recorded in the bundle; "
                "full-commit provenance requires the publisher to record it",
                "upstream source manifests are not yet recorded in the "
                "bundle; the inventory digest covers verified files only",
            ],
        }
        return receipt, []


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Validate a candidate public bundle before it may "
                    "enter public output (fail closed).")
    ap.add_argument("bundle", type=Path, help="bundle tarball to validate")
    ap.add_argument("--expected-sites", nargs="+", default=None,
                    help="sites the bundle must contain exactly "
                         "(default: configured sites from sites.yaml)")
    ap.add_argument("--tier", default="public",
                    help="edition the bundle must carry (default: public)")
    ap.add_argument("--cutoff", default=None,
                    help="exclusive cutoff YYYY-MM-DD when the bundle does "
                         "not record one; without any cutoff the bundle "
                         "rejects (fail closed)")
    ap.add_argument("--receipt", type=Path, default=None,
                    help="write the success receipt to this path")
    args = ap.parse_args(argv)

    expected = args.expected_sites
    if expected is None:
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parents[1]
                                   / "processing"))
            siteconfig = importlib.import_module("siteconfig")
            expected = siteconfig.site_ids()
        except Exception:
            print("error: --expected-sites is required outside the repo",
                  file=sys.stderr)
            return 2

    receipt, errors = validate(args.bundle, expected, args.tier, args.cutoff)
    if errors or receipt is None:
        for err in errors:
            print(f"REJECT: {err}", file=sys.stderr)
        print(f"bundle {args.bundle} REJECTED ({len(errors)} reason(s))",
              file=sys.stderr)
        return 1

    if args.receipt:
        args.receipt.parent.mkdir(parents=True, exist_ok=True)
        args.receipt.write_text(json.dumps(receipt, indent=2) + "\n",
                                encoding="utf-8")
    sites = ", ".join(f"{s}={r['release']}" for s, r in receipt["sites"].items())
    print(f"bundle {args.bundle} VALID ({receipt['inventory_files']} files "
          f"verified): {sites}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())