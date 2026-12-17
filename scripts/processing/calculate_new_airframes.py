#!/usr/bin/env python3
"""True new-airframe detection (epic org-eujf, org-eujf.8).

For every aircraft seen in the daily tiers, finds its first-appearance date
(the earliest day it was observed). Aircraft first seen within the initial
``BASELINE_DAYS`` window are "present at start" — they were already in the
traffic when tracking began, so they are NOT genuinely new. Aircraft first
seen later are true new airframes that entered the Toulouse traffic during
the tracking period.

This complements the daily rolling ``new_aircraft`` metric (org-eujf.1, which
counts day-by-day "not seen in the prior 30 days" appearances including
re-appearances): here the unit is the airframe, reported as a first-appearance
timeline.

Output: ``site/static/data/new_airframes.json`` (consumed by the site).
Tier-aware: the public tier withholds the rolling recent window, so only
aircraft first seen before the cutoff appear.

Usage:
    python3 scripts/processing/calculate_new_airframes.py --tier subscriber
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import duckdb  # pyright: ignore[reportMissingImports]
from tiering import add_tier_args, is_public_date, resolve_cutoff

ROOT = Path(__file__).resolve().parents[2]
from siteconfig import active_site  # site-scoped data paths
_SITE = active_site()
DAILY_DIR = _SITE.derived / "daily"
OUT = ROOT / "site" / "static" / "data" / "new_airframes.json"

# Aircraft first seen within this many days of the dataset start are treated as
# "present at start" (baseline), not genuinely new airframes.
BASELINE_DAYS = 30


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
    # First-appearance date per aircraft (icao), with registration/actype label.
    rows = con.execute(
        "SELECT icao, min(date) AS first_seen,"
        " min(registration) AS registration, min(actype) AS actype"
        " FROM read_parquet(?) GROUP BY icao",
        [files],
    ).fetchall()

    if not rows:
        print("no aircraft in daily tiers; nothing to do")
        return 0

    dataset_start = min(r[1] for r in rows)
    baseline_end = (
        date.fromisoformat(dataset_start) + timedelta(days=BASELINE_DAYS)
    ).isoformat()

    n_baseline = 0
    new_arrivals = []
    for icao, first_seen, registration, actype in rows:
        if first_seen > baseline_end:
            new_arrivals.append({
                "icao": icao,
                "registration": registration,
                "actype": actype,
                "first_seen": first_seen,
            })
        else:
            n_baseline += 1

    new_arrivals.sort(key=lambda r: (r["first_seen"], r["registration"] or ""))
    monthly = Counter(r["first_seen"][:7] for r in new_arrivals)

    # Monthly ACTIVE fleet, i.e. distinct aircraft seen at all that month.
    #
    # This denominator is what stops the chart being misread. A first-appearance
    # count falls every month by construction: the population of aircraft flying
    # into Toulouse is finite, so each month has fewer unseen airframes left to
    # discover than the month before. Measured on the current archive the active
    # fleet GROWS (3,443 in January to 4,799 in October) while new appearances
    # shrink, which is discovery running out of candidates - not fewer arrivals.
    #
    # Without the denominator a reader sees a curve decaying to nothing and
    # concludes Toulouse activity collapsed through 2026. It did not.
    active_rows = con.execute(
        "SELECT date, icao FROM read_parquet(?)",
        [files],
    ).fetchall()
    active_by_month: dict[str, set[str]] = {}
    for d, icao in active_rows:
        if not d or not icao:
            continue
        active_by_month.setdefault(str(d)[:7], set()).add(str(icao))
    monthly_active = {m: len(v) for m, v in sorted(active_by_month.items())}

    out = {
        "description": (
            "True new-airframe detection: first-appearance date per aircraft. "
            "Aircraft first seen within BASELINE_DAYS of the dataset start are "
            "'present at start' (not genuinely new); later first-seen aircraft "
            "are true new airframes that entered the Toulouse traffic."
        ),
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tier": "public" if cutoff else "subscriber",
        "baseline_days": BASELINE_DAYS,
        "dataset_start": dataset_start,
        "baseline_end": baseline_end,
        "n_aircraft_total": len(rows),
        "n_present_at_start": n_baseline,
        "n_new_arrivals": len(new_arrivals),
        "monthly_new_arrivals": dict(sorted(monthly.items())),
        "monthly_active_aircraft": monthly_active,
        "chart_note": (
            "First appearances fall every month by construction: the pool of "
            "aircraft flying into Toulouse is finite, so each month has fewer "
            "unseen airframes left to discover. Compare against "
            "monthly_active_aircraft, which GROWS - the falling curve is "
            "discovery running out of candidates, not a decline in activity."
        ),
        "new_arrivals": new_arrivals,
    }

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, indent=2) + "\n")

    print(f"wrote {OUT.relative_to(ROOT)}")
    print(f"  aircraft total: {len(rows)}")
    print(f"  present at start (first_seen <= {baseline_end}): {n_baseline}")
    print(f"  new arrivals (first_seen > {baseline_end}): {len(new_arrivals)}")
    print(f"  monthly new arrivals: {dict(sorted(monthly.items()))}")
    print("  first 5 new arrivals:")
    for r in new_arrivals[:5]:
        print(f"    {r['registration']} ({r['actype']}): first seen {r['first_seen']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
