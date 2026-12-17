#!/usr/bin/env python3
"""Build a versioned data-release manifest (org-fbw3.20).

Tags each dataset release so a researcher can cite exactly which snapshot they
used, and so two runs can be compared. Without this, "the Toulouse data" means
whatever happened to be published that day.

Release IDs include dataset and methodology hashes as well as row counts. A rebuild that
produces identical data therefore produces an identical id, which is what makes
"did the data change?" answerable.

Output: site/static/data/release.json
Usage: python3 scripts/processing/build_release_manifest.py --tier subscriber
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import polars as pl  # pyright: ignore[reportMissingImports]
from tiering import add_tier_args, resolve_cutoff

ROOT = Path(__file__).resolve().parents[2]
from siteconfig import active_site  # site-scoped data paths
_SITE = active_site()
STATIC = ROOT / "site" / "static" / "data"
QUALITY = _SITE.derived / "data_quality.parquet"
OUT = STATIC / "release.json"

# Datasets offered for download, with a short description.
DOWNLOADS = {
    "daily_metrics.csv": "One row per processed archive day",
    "monthly_metrics.csv": "Monthly aggregates",
    "aircraft_registry.csv": "One row per aircraft, with classification and evidence",
    "events.csv": "Detected industrial-activity events",
    "data_quality.csv": "Coverage and data-quality metrics",
}

# JSON endpoints the site reads, exposed so the API section is honest about what
# actually exists rather than describing an imagined service.
JSON_FEEDS = {
    "indicators.json": "Headline indicators",
    "industrial.json": "Industrial lifecycle and nowcast",
    "daily.json": "Daily aggregate series",
    "monthly.json": "Monthly aggregate series",
    "aircraft.json": "Aircraft directory",
    "events.json": "Detected events",
    "coverage.json": "Coverage and reporting window",
    "quality.json": "Data-quality summary",
}


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def git_sha() -> str | None:
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"],
                             cwd=ROOT, capture_output=True, text=True, timeout=10)
        return out.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def file_entry(path: Path, url_base: str) -> dict | None:
    if not path.exists():
        return None
    raw = path.read_bytes()
    return {
        "path": f"{url_base}{path.name}",
        "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }


def quality() -> dict:
    if not QUALITY.exists():
        return {}
    row = pl.read_parquet(QUALITY).row(0, named=True)
    return {
        "days_available": row.get("days_available"),
        "days_processed": row.get("days_processed"),
        "coverage_pct": row.get("coverage_pct"),
        "aircraft_records": row.get("aircraft_records"),
        "total_observations": row.get("total_observations"),
    }


def release_id(q: dict, cutoff: str | None) -> str:
    """A content-derived id, so identical data gives an identical release.

    Derived from the processed window rather than the clock: rebuilding without
    new data must not mint a new version, or nothing downstream can tell whether
    anything actually changed.
    """
    material = {
        "days_processed": q.get("days_processed"),
        "days_available": q.get("days_available"),
        "aircraft_records": q.get("aircraft_records"),
        "total_observations": q.get("total_observations"),
        "cutoff": cutoff,
    }
    for path in (ROOT/"config/classification_rules.yaml", ROOT/"rust/trace_parser/src/main.rs",
                 *sorted((ROOT/"scripts/reference").glob("*.py")),
                 STATIC.parent/"api/v1/manifest.json", *sorted((ROOT/"scripts/processing").glob("*.py")),
                 *sorted((STATIC/"downloads").glob("*.csv"))):
        if path.is_file():
            material[str(path.relative_to(ROOT))] = hashlib.sha256(path.read_bytes()).hexdigest()
    digest = hashlib.sha256(
        json.dumps(material, sort_keys=True).encode()).hexdigest()[:12]
    return f"r{digest}"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    add_tier_args(ap)
    args = ap.parse_args()
    cutoff = resolve_cutoff(args)

    q = quality()
    if not q:
        print("no data_quality.parquet; run the aggregate chain first")
        return 1

    downloads = {}
    for name, desc in DOWNLOADS.items():
        entry = file_entry(STATIC / "downloads" / name, "downloads/")
        if entry:
            entry["description"] = desc
            downloads[name] = entry

    feeds = {}
    for name, desc in JSON_FEEDS.items():
        entry = file_entry(STATIC / name, "")
        if entry:
            entry["description"] = desc
            feeds[name] = entry

    rid = release_id(q, cutoff)
    payload = {
        "description": (
            "Versioned snapshot of this dataset. The release id is derived from "
            "the data itself, so rebuilding unchanged data yields the same id."
        ),
        "release": rid,
        "tier": args.tier,
        "generated_at": now_iso(),
        "code_commit": git_sha(),
        "data_quality": q,
        "downloads": downloads,
        "json_feeds": feeds,
        "licence": {
            "name": "ODbL 1.0",
            "url": "https://opendatacommons.org/licenses/odbl/1-0/",
            "note": "Source ADS-B archive: adsb.lol, shared under the same licence.",
        },
        "api_note": (
            "There is no query API. Every JSON feed above is a static file "
            "regenerated at build time, so the endpoints are stable but read-only "
            "and not filtered server-side."
        ),
    }

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, indent=2) + "\n")

    print(f"release {rid} ({args.tier})")
    print(f"  downloads: {len(downloads)} | json feeds: {len(feeds)}")
    print(f"  days_processed={q.get('days_processed')} "
          f"coverage={q.get('coverage_pct')}%")
    print(f"  wrote {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
