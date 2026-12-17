#!/usr/bin/env python3
"""Aircraft type-mix trends (epic org-eujf, org-eujf.7).

For each month, counts the distinct aircraft of every ICAO aircraft type
(``actype``) observed in the Toulouse area, showing how the type mix evolves
over the year — e.g. more A220s entering the traffic, A350 test programmes
ramping up, freighter vs. narrowbody balance shifting.

The daily tiers (``data/derived/daily/*.parquet``) are the source. The public
tier withholds the rolling recent window exactly like the rest of the site
data, so this script is tier-aware (``--tier public`` filters to dates older
than the cutoff).

Output structure is chart-ready: ``months`` (x-axis) + ``series`` (one dataset
per actype, sorted by total so the top types come first).

Output: ``site/static/data/type_mix.json`` (consumed by the site).

Usage:
    python3 scripts/processing/calculate_type_mix.py --tier subscriber
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

import duckdb  # pyright: ignore[reportMissingImports]
from tiering import add_tier_args, is_public_date, resolve_cutoff

ROOT = Path(__file__).resolve().parents[2]
from siteconfig import active_site  # site-scoped data paths
_SITE = active_site()
DAILY_DIR = _SITE.derived / "daily"
OUT = ROOT / "site" / "static" / "data" / "type_mix.json"


def daily_tier_files(cutoff: str | None) -> list[str]:
    """Per-day summary tier parquets, withheld to dates < cutoff for public."""
    files = []
    for p in sorted(DAILY_DIR.glob("*.parquet")):
        if ".points." in p.name:
            continue
        if not is_public_date(p.stem, cutoff):
            continue
        files.append(str(p))
    return files


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    add_tier_args(ap)
    args = ap.parse_args()
    cutoff = resolve_cutoff(args)

    files = daily_tier_files(cutoff)
    if not files:
        print("no daily tier files; nothing to do")
        return 0

    con = duckdb.connect()
    # Distinct aircraft of each type active per month (YYYY-MM).
    rows = con.execute(
        "SELECT substr(date, 1, 7) AS month, actype, count(DISTINCT icao) AS n"
        " FROM read_parquet(?) GROUP BY 1, 2",
        [files],
    ).fetchall()

    month_actype: dict[str, dict[str, int]] = defaultdict(dict)
    for month, actype, n in rows:
        month_actype[month][actype or "unknown"] = n

    months = sorted(month_actype)
    actypes = sorted({a for m in month_actype.values() for a in m})
    series = []
    for actype in actypes:
        counts = [month_actype[m].get(actype, 0) for m in months]
        series.append({"actype": actype, "counts": counts, "total": sum(counts)})
    series.sort(key=lambda s: -s["total"])

    out = {
        "description": (
            "Aircraft type-mix trends: distinct aircraft of each ICAO type "
            "(actype) observed per month in the Toulouse area. Series are sorted "
            "by total across the period, so the most-seen types come first."
        ),
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tier": "public" if cutoff else "subscriber",
        "months": months,
        "series": series,
    }

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, indent=2) + "\n")

    print(f"wrote {OUT.relative_to(ROOT)}")
    print(f"  months: {len(months)} ({months[0]}..{months[-1]})")
    print(f"  actypes: {len(series)}")
    print("  top 5 types by total aircraft-months:")
    for s in series[:5]:
        print(f"    {s['actype']}: total {s['total']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
