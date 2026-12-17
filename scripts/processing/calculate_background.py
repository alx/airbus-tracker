#!/usr/bin/env python3
"""Background-traffic comparison index (org-fbw3.14, review §2E).

An Airbus activity count means little on its own: it is more interesting to
know whether Airbus-related traffic rose BECAUSE the whole airport got busier,
or despite it. This emits the ratio of Airbus-related aircraft to all observed
aircraft, per day and per month, so the two can be told apart.

What this is NOT: an official airport traffic share. The denominator is
"aircraft we happened to observe by ADS-B inside 30 km", which depends on
receiver coverage, weather, and the archive's own completeness. Every value is
labelled as an OBSERVED-DATA ratio.

Output: site/static/data/background.json
Usage: python3 scripts/processing/calculate_background.py --tier subscriber
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

import duckdb  # pyright: ignore[reportMissingImports]

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tiering import add_tier_args, is_public_date, resolve_cutoff  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
from siteconfig import active_site  # site-scoped data paths
_SITE = active_site()
METRICS = _SITE.derived / "daily_metrics.parquet"
OUT = ROOT / "site" / "static" / "data" / "background.json"

# Minimum observed aircraft for a ratio to be reported. A day with 2 aircraft
# and 1 Airbus candidate is 50%, which says nothing; small denominators are
# suppressed rather than published as a trend.
MIN_BASE = 20


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def pct(part: int, whole: int) -> float | None:
    if whole < MIN_BASE:
        return None
    return round(100.0 * part / whole, 2)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    add_tier_args(ap)
    args = ap.parse_args()
    cutoff = resolve_cutoff(args)

    con = duckdb.connect()
    if not METRICS.exists():
        print("daily_metrics.parquet missing; run calculate_metrics.py first",
              file=sys.stderr)
        return 1
    rows = con.execute(
        "SELECT date, unique_aircraft, airbus_candidates,"
        " test_flight_candidates, beluga_movements"
        " FROM read_parquet(?) ORDER BY date",
        [str(METRICS)],
    ).fetchall()

    daily = []
    monthly: dict[str, dict] = defaultdict(
        lambda: {"total": 0, "airbus": 0, "test": 0, "beluga": 0, "days": 0})
    for d, total, airbus, test, beluga in rows:
        if not is_public_date(d, cutoff):
            continue
        # daily_metrics stores distinct-aircraft counts; null means the day has
        # no metrics at all, not zero traffic.
        total = total or 0
        airbus = airbus or 0
        test = test or 0
        beluga = beluga or 0
        daily.append({
            "date": d,
            "all_aircraft": total,
            "airbus_related": airbus,
            "test_flight_candidates": test,
            "beluga_movements": beluga,
            "airbus_share_pct": pct(airbus, total),
            "non_airbus_aircraft": max(0, total - airbus),
        })
        m = d[:7]
        bucket = monthly[m]
        bucket["total"] += total
        bucket["airbus"] += airbus
        bucket["test"] += test
        bucket["beluga"] += beluga
        bucket["days"] += 1

    monthly_rows = []
    for m in sorted(monthly):
        b = monthly[m]
        monthly_rows.append({
            "month": m,
            "days": b["days"],
            "all_aircraft_sum": b["total"],
            "airbus_related_sum": b["airbus"],
            "airbus_share_pct": pct(b["airbus"], b["total"]),
            "mean_all_aircraft": round(b["total"] / b["days"], 1)
            if b["days"] else None,
            "mean_airbus_related": round(b["airbus"] / b["days"], 1)
            if b["days"] else None,
        })

    # A share can move because the numerator changed OR because the denominator
    # (our observation coverage) changed. Report both per-day means against the
    # window average so the two effects can be told apart: comparing sums or
    # shares alone invites reading a coverage drop as an Airbus ramp-up.
    all_mean = round(sum(x["all_aircraft"] for x in daily) / len(daily), 1) \
        if daily else None
    air_mean = round(sum(x["airbus_related"] for x in daily) / len(daily), 1) \
        if daily else None
    for row in monthly_rows:
        row["all_vs_window_pct"] = (
            round(100.0 * (row["mean_all_aircraft"] - all_mean) / all_mean, 1)
            if all_mean and row["mean_all_aircraft"] is not None else None)
        row["airbus_vs_window_pct"] = (
            round(100.0 * (row["mean_airbus_related"] - air_mean) / air_mean, 1)
            if air_mean and row["mean_airbus_related"] is not None else None)

    # Overall ratio across the whole window, still observed-only.
    tot = sum(x["all_aircraft"] for x in daily)
    air = sum(x["airbus_related"] for x in daily)
    payload = {
        "description": (
            "Airbus-related aircraft as a share of all aircraft observed around "
            "Toulouse. Tells 'Airbus activity up' apart from 'the whole airport "
            "got busier'."
        ),
        "caveat": (
            "OBSERVED-DATA RATIO, not an official airport traffic share. The "
            "denominator is aircraft we observed by ADS-B inside 30 km, which "
            "depends on receiver coverage and archive completeness."
        ),
        "generated_at": now_iso(),
        "tier": args.tier,
        "min_base_aircraft": MIN_BASE,
        "window": {
            "first_date": daily[0]["date"] if daily else None,
            "last_date": daily[-1]["date"] if daily else None,
            "days": len(daily),
            "all_aircraft_observed": tot,
            "airbus_related_observed": air,
            "airbus_share_pct": pct(air, tot),
        },
        "daily": daily,
        "monthly": monthly_rows,
    }

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, indent=2) + "\n")

    w = payload["window"]
    print(f"background: {w['days']} days, {tot} aircraft-days observed, "
          f"Airbus share {w['airbus_share_pct']}%")
    if monthly_rows:
        last = monthly_rows[-1]
        print(f"  latest month {last['month']}: "
              f"{last['airbus_share_pct']}% Airbus of {last['all_aircraft_sum']}")
    print(f"  wrote {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
