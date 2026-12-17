#!/usr/bin/env python3
"""Per-aircraft and per-campaign test-flight durations (epic org-eujf, org-eujf.3).

For every test aircraft in the registry (category ``test_candidate`` — French
manufacturer test registrations such as F-WW* and Airbus test callsigns), this
finds the days the airframe showed *local* activity (within ``LOCAL_KM`` of the
LFBO reference point), groups consecutive active days into test **campaigns**,
and reports:

  * per-campaign start / end / duration / active-day count;
  * per-aircraft campaign count, total active days, first/last seen, span;
  * fleet-level duration statistics (mean / median / max) so unusually long
    test programmes stand out.

The daily tiers (``data/derived/daily/*.parquet``) are the source of per-day
activity; the registry (``data/derived/aircraft/registry.parquet``) supplies the
test-aircraft set + registration/actype context.

Output: ``site/static/data/test_durations.json`` (consumed by the site).

The public tier withholds the rolling recent window (dates >= cutoff) just like
the rest of the site data, so this script is tier-aware: ``--tier public``
filters the daily tiers to dates older than the cutoff.

Usage:
    python3 scripts/processing/calculate_test_durations.py --tier subscriber
"""
from __future__ import annotations

import argparse
import json
import os
from collections import defaultdict
from datetime import UTC, date, datetime
from pathlib import Path

import duckdb  # pyright: ignore[reportMissingImports]
from tiering import add_tier_args, is_public_date, resolve_cutoff

ROOT = Path(__file__).resolve().parents[2]
from siteconfig import active_site  # site-scoped data paths
_SITE = active_site()
DAILY_DIR = _SITE.derived / "daily"
REGISTRY = _SITE.derived / "aircraft" / "registry.parquet"
OUT = ROOT / "site" / "static" / "data" / "test_durations.json"

# An aircraft-day counts as local test activity when its closest approach to the
# LFBO reference point is within this radius (matches classify_aircraft's
# "local" corroboration threshold).
LOCAL_KM = 3.0
# A gap of more than this many days between active days starts a new campaign.
#
# The default allows a genuine campaign to survive a short recording gap (a
# missing archive day, an ADS-B coverage hole, or a quiet weekend) without being
# split in two. It is deliberately a parameter, not a magic number: tighter
# values fragment campaigns, looser values merge separate flight-test phases.
# Override with --campaign-gap-days or the CAMPAIGN_GAP_DAYS env var.
DEFAULT_CAMPAIGN_GAP_DAYS = 7
CAMPAIGN_GAP_DAYS = int(os.environ.get("CAMPAIGN_GAP_DAYS",
                                       DEFAULT_CAMPAIGN_GAP_DAYS))


def campaign_gap_days(gap: int | None = None) -> int:
    """Inactivity gap (in days) that still counts as the same campaign."""
    return CAMPAIGN_GAP_DAYS if gap is None else gap


def load_test_aircraft(con) -> dict[str, dict]:
    """icao -> {registration, actype} for every test_candidate in the registry."""
    rows = con.execute(
        "SELECT icao, registration, actype FROM read_parquet(?)"
        " WHERE category = 'test_candidate'",
        [str(REGISTRY)],
    ).fetchall()
    return {r[0]: {"registration": r[1], "actype": r[2]} for r in rows}


def daily_tier_files(cutoff: str | None) -> list[str]:
    """Per-day summary tier parquets (excludes trajectory-point tiers).

    For the public tier, days in the rolling recent window (date >= cutoff) are
    withheld so the build cannot leak recent data past the no-leak gate.
    """
    files = []
    for p in sorted(DAILY_DIR.glob("*.parquet")):
        if ".points." in p.name:
            continue
        if not is_public_date(p.stem, cutoff):
            continue
        files.append(str(p))
    return files


def collect_local_days(con, test_icas: set[str],
                       cutoff: str | None) -> dict[str, list[str]]:
    """icao -> sorted list of YYYY-MM-DD with local (<= LOCAL_KM) activity.

    Reads the daily tiers once (closest-approach filter pushed into SQL), then
    keeps only rows whose aircraft is a test candidate. For the public tier the
    daily tiers are pre-filtered to dates < cutoff.
    """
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


def group_campaigns(dates: list[str], gap_days: int | None = None) -> list[list[str]]:
    """Split sorted ISO dates into campaigns separated by more than `gap_days`.

    A campaign begins on the first local-activity day after a gap larger than
    the threshold and ends on the last day before the next such gap (or on the
    final date in the window). A run of consecutive days therefore stays one
    campaign, and a single missing day does not split it.
    """
    gap = campaign_gap_days(gap_days)
    campaigns: list[list[str]] = []
    current: list[str] = []
    prev: date | None = None
    for ds in dates:
        d = date.fromisoformat(ds)
        if prev is not None and (d - prev).days > gap:
            campaigns.append(current)
            current = []
        current.append(ds)
        prev = d
    if current:
        campaigns.append(current)
    return campaigns


def summarize(values: list[float]) -> dict:
    """count / mean / median / min / max for a list of numbers."""
    if not values:
        return {"count": 0}
    s = sorted(values)
    n = len(s)
    mid = n // 2
    median = float(s[mid]) if n % 2 else (s[mid - 1] + s[mid]) / 2.0
    return {
        "count": n,
        "mean": round(sum(s) / n, 2),
        "median": median,
        "min": s[0],
        "max": s[-1],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    add_tier_args(ap)
    ap.add_argument(
        "--campaign-gap-days", type=int, default=None,
        help="inactivity gap (days) that still counts as the same test "
             f"campaign (default {DEFAULT_CAMPAIGN_GAP_DAYS})",
    )
    args = ap.parse_args()
    cutoff = resolve_cutoff(args)
    gap = campaign_gap_days(args.campaign_gap_days)

    con = duckdb.connect()
    test_icas = load_test_aircraft(con)
    if not test_icas:
        print("no test_candidate aircraft in registry; nothing to do")
        return 0
    local_days = collect_local_days(con, set(test_icas), cutoff)

    aircraft: list[dict] = []
    campaign_durations: list[float] = []
    for icao, dates in local_days.items():
        info = test_icas.get(icao, {})
        campaigns = group_campaigns(dates, gap)
        camp_summaries = []
        for camp in campaigns:
            start = date.fromisoformat(camp[0])
            end = date.fromisoformat(camp[-1])
            duration = (end - start).days + 1  # inclusive day count
            camp_summaries.append({
                "start": camp[0],
                "end": camp[-1],
                "duration_days": duration,
                "active_days": len(camp),
            })
            campaign_durations.append(float(duration))
        camp_durs = [float(c["duration_days"]) for c in camp_summaries]
        first = date.fromisoformat(dates[0])
        last = date.fromisoformat(dates[-1])
        aircraft.append({
            "icao": icao,
            "registration": info.get("registration"),
            "actype": info.get("actype"),
            "n_campaigns": len(camp_summaries),
            "active_days": len(dates),
            "first_seen": dates[0],
            "last_seen": dates[-1],
            "span_days": (last - first).days + 1,
            "longest_campaign_days": max(camp_durs) if camp_durs else 0,
            "campaign_stats": summarize(camp_durs),
            "campaigns": camp_summaries,
        })

    # Longest / most active test programmes first.
    aircraft.sort(key=lambda a: (-a["active_days"], -a["span_days"], a["registration"] or ""))

    # Airframe test-duration analysis by aircraft type (org-eujf.4): which
    # types carry the longest / most active test programmes.
    by_actype: dict[str, list[dict]] = defaultdict(list)
    for a in aircraft:
        by_actype[a["actype"] or "unknown"].append(a)
    actype_analysis = []
    for actype, acs in by_actype.items():
        actype_analysis.append({
            "actype": actype,
            "n_aircraft": len(acs),
            "active_days": summarize([float(a["active_days"]) for a in acs]),
            "longest_campaign_days": summarize(
                [float(c["duration_days"]) for a in acs for c in a["campaigns"]]),
        })
    actype_analysis.sort(key=lambda x: -x["active_days"].get("mean", 0))

    out = {
        "description": (
            "Per-aircraft and per-campaign test-flight durations for test_candidate "
            "aircraft. An aircraft-day is local test activity when its closest "
            "approach to LFBO is within LOCAL_KM; consecutive active days (gap <= "
            "CAMPAIGN_GAP_DAYS) form one test campaign."
        ),
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tier": "public" if cutoff else "subscriber",
        "local_km": LOCAL_KM,
        "campaign_gap_days": CAMPAIGN_GAP_DAYS,
        "n_test_aircraft": len(aircraft),
        "n_campaigns": len(campaign_durations),
        "campaign_duration_stats": summarize(campaign_durations),
        "aircraft_active_days_stats": summarize([float(a["active_days"]) for a in aircraft]),
        "aircraft_span_days_stats": summarize([float(a["span_days"]) for a in aircraft]),
        "by_actype": actype_analysis,
        "aircraft": aircraft,
    }

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, indent=2) + "\n")

    print(f"wrote {OUT.relative_to(ROOT)}")
    print(f"  test aircraft with local activity: {len(aircraft)}")
    print(f"  campaigns: {len(campaign_durations)}")
    print(f"  campaign duration stats: {out['campaign_duration_stats']}")
    print(f"  aircraft active-days stats: {out['aircraft_active_days_stats']}")
    print("  test-duration by type (top 5 by mean active days):")
    for t in actype_analysis[:5]:
        print(f"    {t['actype']}: {t['n_aircraft']} aircraft, mean {t['active_days'].get('mean')}d, "
              f"longest campaign {t['longest_campaign_days'].get('max')}d")
    print("  top 5 airframes by active days:")
    for a in aircraft[:5]:
        print(f"    {a['registration']} ({a['actype']}): {a['active_days']}d active, "
              f"longest campaign {a['longest_campaign_days']}d, {a['n_campaigns']} campaign(s), "
              f"span {a['span_days']}d ({a['first_seen']}..{a['last_seen']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
