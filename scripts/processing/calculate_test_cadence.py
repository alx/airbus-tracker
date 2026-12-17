#!/usr/bin/env python3
"""Test-flight cadence per airframe (epic org-eujf, org-eujf.5).

For each test aircraft, counts its local test-activity days per month (its
*cadence* over time), and detects fleet-level surges — months where total test
activity spikes above the norm. This complements the per-campaign durations in
org-eujf.3: duration = how long a test programme runs; cadence = how busy the
test effort is month-to-month, and when surges happen.

The test-activity detection (test_candidate set + local-activity threshold) is
duplicated here rather than imported, matching this repo's convention of
self-contained processing scripts that share only ``tiering``. Keep the
thresholds in sync with calculate_test_durations.py.

Output: ``site/static/data/test_cadence.json`` (consumed by the site).
Tier-aware: the public tier withholds the rolling recent window.

Usage:
    python3 scripts/processing/calculate_test_cadence.py --tier subscriber
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from statistics import mean, pstdev

import duckdb  # pyright: ignore[reportMissingImports]
from tiering import add_tier_args, is_public_date, resolve_cutoff

ROOT = Path(__file__).resolve().parents[2]
from siteconfig import active_site  # site-scoped data paths
_SITE = active_site()
DAILY_DIR = _SITE.derived / "daily"
REGISTRY = _SITE.derived / "aircraft" / "registry.parquet"
OUT = ROOT / "site" / "static" / "data" / "test_cadence.json"

# Keep in sync with calculate_test_durations.py.
LOCAL_KM = 3.0
# A month is a "surge" when fleet test-activity days exceed mean + this many
# standard deviations.
SURGE_ZSCORE = 1.5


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


def load_test_aircraft(con) -> dict[str, dict]:
    """icao -> {registration, actype} for every test_candidate in the registry."""
    rows = con.execute(
        "SELECT icao, registration, actype FROM read_parquet(?)"
        " WHERE category = 'test_candidate'",
        [str(REGISTRY)],
    ).fetchall()
    return {r[0]: {"registration": r[1], "actype": r[2]} for r in rows}


def collect_local_days(con, test_icas: set[str],
                       cutoff: str | None) -> dict[str, list[str]]:
    """icao -> sorted list of YYYY-MM-DD with local (<= LOCAL_KM) activity."""
    files = daily_tier_files(cutoff)
    if not files:
        return {}
    rows = con.execute(
        "SELECT date, icao, min_dist_km, max_alt_ft, new_leg_count FROM read_parquet(?)"
        " WHERE min_dist_km <= ?",
        [files, LOCAL_KM],
    ).fetchall()
    days: dict[str, list[str]] = defaultdict(list)
    from calculate_metrics import looks_like_flight
    for d, icao, _md, alt, count in rows:
        if icao in test_icas and looks_like_flight(dict(max_alt_ft=alt, new_leg_count=count)):
            days[icao].append(d)
    for icao in days:
        days[icao].sort()
    return days


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    add_tier_args(ap)
    args = ap.parse_args()
    cutoff = resolve_cutoff(args)

    con = duckdb.connect()
    test_icas = load_test_aircraft(con)
    if not test_icas:
        print("no test_candidate aircraft in registry; nothing to do")
        return 0
    local_days = collect_local_days(con, set(test_icas), cutoff)

    months_set: set[str] = set()
    fleet_monthly: dict[str, int] = defaultdict(int)
    aircraft: list[dict] = []
    for icao, dates in local_days.items():
        monthly: dict[str, int] = defaultdict(int)
        for d in dates:
            m = d[:7]
            monthly[m] += 1
            fleet_monthly[m] += 1
            months_set.add(m)
        info = test_icas.get(icao, {})
        aircraft.append({
            "icao": icao,
            "registration": info.get("registration"),
            "actype": info.get("actype"),
            "total_active_days": len(dates),
            "monthly_counts": dict(sorted(monthly.items())),
        })

    months = sorted(months_set)
    fleet_series = [fleet_monthly.get(m, 0) for m in months]

    # Surge detection: months above mean + SURGE_ZSCORE * stdev.
    surges: list[dict] = []
    surge_threshold = None
    if len(fleet_series) >= 2:
        sd = pstdev(fleet_series)
        if sd > 0:
            surge_threshold = mean(fleet_series) + SURGE_ZSCORE * sd
            for m, v in zip(months, fleet_series, strict=True):
                if v > surge_threshold:
                    surges.append({"month": m, "active_days": v})

    aircraft.sort(key=lambda a: (-a["total_active_days"], a["registration"] or ""))

    out = {
        "description": (
            "Test-flight cadence per airframe: local test-activity day counts "
            "per month for each test_candidate aircraft, plus fleet-level "
            "monthly totals with surge detection (months above mean + "
            f"{SURGE_ZSCORE} stdev). Complements test_durations.json."
        ),
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tier": "public" if cutoff else "subscriber",
        "months": months,
        "fleet_monthly_active_days": fleet_series,
        "surge_threshold": round(surge_threshold, 1) if surge_threshold else None,
        "surges": surges,
        "n_test_aircraft": len(aircraft),
        "aircraft": aircraft,
    }

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, indent=2) + "\n")

    print(f"wrote {OUT.relative_to(ROOT)}")
    print(f"  test aircraft: {len(aircraft)}")
    print(f"  months: {len(months)} ({months[0] if months else '-'}..{months[-1] if months else '-'})")
    print(f"  fleet monthly active days: {fleet_series}")
    print(f"  surge threshold: {out['surge_threshold']} | surges: {surges}")
    print("  top 5 airframes by total active days:")
    for a in aircraft[:5]:
        print(f"    {a['registration']} ({a['actype']}): {a['total_active_days']}d")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
