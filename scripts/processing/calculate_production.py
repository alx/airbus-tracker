#!/usr/bin/env python3
"""Airframe production estimate at Toulouse, by aircraft type.

WHAT THIS IS
------------
An estimate of how many Airbus airframes came through Toulouse's flight line
in the archive year, broken down by ICAO aircraft type, with an explicit
pro-rata adjustment for the days the archive could not observe.

It is an OBSERVATION-BASED proxy, not a production count:
  * the unit is a distinct airframe first observed flying a candidate test
    flight at Toulouse (registry activity == "candidate_test_flight") —
    the briefing's "aircraft with industrial activity" definition, minus the
    Beluga freighters (logistics, not production);
  * an airframe is counted on its FIRST-SEEN day in the archive;
  * airframes already present on day one cannot be dated here (there are
    none for the candidate-test set: the archive started 2026-01-01 with
    zero test candidates on that day).

MISSING-DAY ADJUSTMENT
----------------------
The archive has a known hole: 2026-05-05 and 2026-05-06 ingested zero
observations (anomalous upstream release) and 2026-05-07 is heavily partial
(154 aircraft vs ~620 typical). The gap is estimated in DAY-EQUIVALENTS:
  * 2 full days (zero observations),
  * 1 partial day counted as (1 - observed/typical) ≈ 0.75 lost.
The lost airframes are estimated pro-rata with that month's daily rate,
per type. The point estimate is an expectation, not a count; the interval is
shown to make that honest: [observed, observed + gap estimate] and the gap
itself is reported separately so nobody mistakes it for measurement.

Output: ``<site>/site-static/data/production.json``

Usage:
    python3 scripts/processing/calculate_production.py --tier subscriber
"""
from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

import duckdb  # pyright: ignore[reportMissingImports]
from tiering import add_tier_args, is_public_date, resolve_cutoff

ROOT = Path(__file__).resolve().parents[2]
from siteconfig import active_site  # site-scoped data paths
_SITE = active_site()
DAILY_DIR = _SITE.derived / "daily"
REGISTRY = _SITE.derived / "aircraft" / "registry.parquet"
OUT = _SITE.static_data / "production.json"

# The known archive hole (upstream anomalous release), in day-equivalents.
# Kept as data so the report says WHY a number is adjusted.
DEGRADED_DAYS = {
    "2026-05-05": 1.0,
    "2026-05-06": 1.0,
    "2026-05-07": 0.75,
}
TYPICAL_DAY_AIRCRAFT = 620


def daily_tier_files(cutoff: str | None) -> list[str]:
    """Per-day summary parquets, withheld to dates < cutoff for public."""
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
    # Production airframes = distinct aircraft whose activity is a candidate
    # test flight (the briefing's "industrial activity" definition, without
    # Beluga logistics aircraft). The registry carries the classification.
    prod_rows = con.execute(
        "SELECT icao, min(registration) AS registration,"
        " min(actype) AS actype FROM read_parquet(?)"
        " WHERE activity = 'candidate_test_flight' GROUP BY icao",
        [str(REGISTRY)],
    ).fetchall()
    if not prod_rows:
        print("registry has no candidate_test_flight aircraft; nothing to do")
        return 0
    prod = {r[0]: r[2] or "?" for r in prod_rows}

    # First-seen day per production airframe.
    first_seen = con.execute(
        "SELECT icao, min(date) AS first_seen FROM read_parquet(?)"
        " GROUP BY icao",
        [files],
    ).fetchall()
    seen = {}
    for icao, day in first_seen:
        if icao in prod and icao not in seen:
            seen[icao] = str(day)

    # Seen-day count, to know which calendar days the archive actually has.
    dates = [r[0] for r in con.execute(
        "SELECT DISTINCT date FROM read_parquet(?) ORDER BY date", [files],
    ).fetchall()]
    dates = [str(d) for d in dates]

    by_month_type: dict[str, Counter] = defaultdict(Counter)
    for icao, day in seen.items():
        by_month_type[day[:7]][prod[icao]] += 1

    # Observed airframes per month (first-seen), all types summed.
    monthly = {m: sum(c.values()) for m, c in sorted(by_month_type.items())}

    # --- missing-day adjustment -------------------------------------------
    # Only count degraded days that are actually inside the observed window
    # (the public tier withholds recent days, so the gap may not apply).
    first_day = min(dates)
    last_day = max(dates)
    deg = {d: w for d, w in DEGRADED_DAYS.items()
           if first_day <= d <= last_day and d in dates or
           (first_day <= d <= last_day)}
    degraded_total = sum(deg.values())

    # May is the month the gap sits in; use that month's observed daily rate
    # per type for the pro-rata expectation (the gap is inside May).
    may_days = sum(1 for d in dates if d.startswith("2026-05"))
    may_counts = by_month_type.get("2026-05", Counter())
    may_rate_per_day = (sum(may_counts.values()) / may_days) if may_days else 0

    # Per-type expected shortfall from the gap: may-rate share x gap days.
    types = sorted({t for c in by_month_type.values() for t in c},
                   key=lambda t: -sum(c.get(t, 0) for c in by_month_type.values()))
    gap_total = may_rate_per_day * degraded_total
    gap_by_type = {}
    if sum(may_counts.values()) > 0:
        for t in types:
            gap_by_type[t] = round(
                may_counts.get(t, 0) / may_days * degraded_total, 1)

    observed_total = len(seen)
    rows = []
    for t in types:
        obs = sum(c.get(t, 0) for c in by_month_type.values())
        gap = gap_by_type.get(t, 0.0)
        rows.append({
            "actype": t,
            "observed": obs,
            "share_pct": round(100.0 * obs / observed_total, 1),
            "gap_estimate": gap,
            "estimated": round(obs + gap, 1),
        })

    out = {
        "description": (
            "Airframe production estimate at Toulouse, based on distinct "
            "airframes first observed flying a candidate test flight "
            "(industrial activity). An observation-based proxy, not an "
            "Airbus production count. Includes a pro-rata adjustment for "
            "the known degraded archive days (2026-05-05..07)."
        ),
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tier": "public" if cutoff else "subscriber",
        "methodology": {
            "definition": "distinct airframe first observed on a candidate "
                          "test flight at Toulouse (activity="
                          "candidate_test_flight, Beluga excluded)",
            "first_seen_rule": "first date the airframe appears in the "
                               "archive (archive starts 2026-01-01; no "
                               "production airframe was present on day one)",
            "degraded_days": {d: w for d, w in deg.items()},
            "degraded_day_equivalents": round(degraded_total, 2),
            "gap_rate_basis": "May 2026 observed daily rate (per type)",
        },
        "observed_total": observed_total,
        "gap_estimate_total": round(gap_total, 1),
        "estimated_total": round(observed_total + gap_total, 1),
        "monthly_first_seen": dict(sorted(monthly.items())),
        "by_type": rows,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, indent=2) + "\n")
    print(f"production: {observed_total} observed, "
          f"+{gap_total:.1f} estimate = {observed_total + gap_total:.1f} "
          f"({len(types)} types) -> {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
