#!/usr/bin/env python3
"""Per-sortie (point-level) test-flight durations for test aircraft.

Complements calculate_test_durations.py (test *campaigns* in days from daily
summary tiers). This goes to the trajectory-point tiers and measures individual
test *sorties*: each contiguous airborne run (takeoff -> landing) of a
test_candidate aircraft. A sortie is a *local test sortie* when its closest
approach to LFBO is within LOCAL_KM (matches the daily local-activity rule).

Reports per-airframe local-sortie count + duration stats (minutes) and
fleet/by-actype rollups. Tier-aware: public withholds the rolling recent window.

Output: site/static/data/sortie_durations.json
Usage: python3 scripts/processing/calculate_sortie_durations.py --tier subscriber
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
REGISTRY = _SITE.derived / "aircraft" / "registry.parquet"
OUT = ROOT / "site" / "static" / "data" / "sortie_durations.json"

LOCAL_KM = 3.0          # closest approach to LFBO for a sortie to count as local
MIN_SORTIE_POINTS = 3   # ignore airborne blips shorter than this many points
GAP_MIN = 60.0          # airborne gap > this many minutes ends a sortie (real
                        # flights have fixes every few s..min; multi-day "runs"
                        # are parked/test-airframe artifacts, not one flight)


def points_files(cutoff: str | None) -> list[str]:
    """Trajectory-point tier parquets, withheld to dates < cutoff for public."""
    out = []
    for p in sorted(DAILY_DIR.glob("*.points.parquet")):
        if is_public_date(p.name[:-len(".points.parquet")], cutoff):
            out.append(str(p))
    return out


def load_test_aircraft(con) -> dict[str, dict]:
    rows = con.execute(
        "SELECT icao, registration, actype FROM read_parquet(?)"
        " WHERE category = 'test_candidate'", [str(REGISTRY)]).fetchall()
    return {r[0]: {"registration": r[1], "actype": r[2]} for r in rows}


def summarize(values: list[float]) -> dict:
    if not values:
        return {"count": 0}
    s = sorted(values)
    n = len(s)
    mid = n // 2
    median = float(s[mid]) if n % 2 else (s[mid - 1] + s[mid]) / 2.0
    return {"count": n, "mean": round(sum(s) / n, 1), "median": median,
            "min": s[0], "max": s[-1]}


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
    test_icaos = list(test_icas.keys())

    files = points_files(cutoff)
    if not files:
        print("no points tiers available; nothing to do")
        return 0

    # Contiguous airborne runs (on_ground=False) per aircraft = sorties.
    # Stale fixes (position not updating) are dropped: they are unreliable and
    # can glue a parked airframe's repeated positions into a fake multi-day run.
    prows = con.execute(
        "SELECT icao, ts_utc, on_ground, dist_km FROM read_parquet(?)"
        " WHERE icao = ANY(?) AND stale IS NOT TRUE ORDER BY icao, ts_utc",
        [files, test_icaos]).fetchall()

    sorties_by_ac: dict[str, list[tuple]] = defaultdict(list)
    cur_icao: str | None = None
    cur: list[tuple] = []

    def flush(icao: str | None, flight: list[tuple]) -> None:
        if icao is not None and len(flight) >= MIN_SORTIE_POINTS:
            ts0, ts1 = flight[0][0], flight[-1][0]
            dists = [p[1] for p in flight if p[1] is not None]
            sorties_by_ac[icao].append({
                "start_ts": ts0, "end_ts": ts1,
                "duration_min": round((ts1 - ts0) / 60.0, 1),
                "min_dist_km": round(min(dists), 2) if dists else None,
                "date": datetime.fromtimestamp(ts0, UTC).strftime("%Y-%m-%d"),
            })

    for icao, ts, on_ground, dist in prows:
        if icao != cur_icao:
            flush(cur_icao, cur)
            cur_icao, cur = icao, []
        if on_ground:
            flush(icao, cur)
            cur = []
        else:
            # A gap larger than GAP_MIN ends the current sortie: the airframe
            # was not continuously airborne (data gap or it landed out of view).
            if cur and (ts - cur[-1][0]) > GAP_MIN * 60.0:
                flush(icao, cur)
                cur = []
            cur.append((ts, dist))
    flush(cur_icao, cur)

    # Keep only local test sorties; aggregate per airframe.
    all_local: list[float] = []
    aircraft: list[dict] = []
    for icao, info in test_icas.items():
        local = [s for s in sorties_by_ac.get(icao, [])
                 if s["min_dist_km"] is not None and s["min_dist_km"] <= LOCAL_KM]
        durs = [float(s["duration_min"]) for s in local]
        all_local.extend(durs)
        aircraft.append({
            "icao": icao,
            "registration": info.get("registration"),
            "actype": info.get("actype"),
            "n_local_sorties": len(local),
            "sortie_duration_min_stats": summarize(durs),
            "total_sortie_minutes": round(sum(durs), 1),
            "longest_sortie_min": max(durs) if durs else 0,
            "first_sortie": local[0]["date"] if local else None,
            "last_sortie": local[-1]["date"] if local else None,
        })
    aircraft.sort(key=lambda a: (-a["n_local_sorties"], -a["total_sortie_minutes"],
                                 a["registration"] or ""))

    by_actype: dict[str, list[dict]] = defaultdict(list)
    for a in aircraft:
        if a["n_local_sorties"]:
            by_actype[a["actype"] or "unknown"].append(a)
    actype_analysis = []
    for actype, acs in by_actype.items():
        actype_analysis.append({
            "actype": actype,
            "n_aircraft": len(acs),
            "n_local_sorties": sum(a["n_local_sorties"] for a in acs),
            "sortie_duration_min_stats": summarize(
                [float(s["duration_min"]) for a in acs
                 for s in sorties_by_ac.get(a["icao"], [])
                 if s["min_dist_km"] is not None and s["min_dist_km"] <= LOCAL_KM]),
        })
    actype_analysis.sort(key=lambda x: -x["n_local_sorties"])

    out = {
        "description": (
            "Per-sortie (point-level) test-flight durations for test_candidate "
            "aircraft. A sortie is one contiguous airborne run (takeoff to "
            "landing) from the trajectory-point tiers; it counts as a local "
            "test sortie when its closest approach to LFBO is within LOCAL_KM. "
            "Durations are in minutes. Complements the campaign-day analysis "
            "in test_durations.json."
        ),
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tier": "public" if cutoff else "subscriber",
        "local_km": LOCAL_KM,
        "min_sortie_points": MIN_SORTIE_POINTS,
        "n_test_aircraft": len(test_icas),
        "n_aircraft_with_sorties": sum(1 for a in aircraft if a["n_local_sorties"]),
        "n_local_sorties": len(all_local),
        "local_sortie_duration_stats": summarize(all_local),
        "by_actype": actype_analysis,
        "aircraft": aircraft,
    }

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, indent=2) + "\n")

    print(f"wrote {OUT.relative_to(ROOT)}")
    print(f"  test aircraft: {len(test_icas)}; with local sorties: "
          f"{out['n_aircraft_with_sorties']}")
    print(f"  local test sorties: {len(all_local)}")
    print(f"  sortie duration stats (min): {out['local_sortie_duration_stats']}")
    print("  top 5 airframes by local sortie count:")
    for a in aircraft[:5]:
        st = a["sortie_duration_min_stats"]
        print(f"    {a['registration']} ({a['actype']}): {a['n_local_sorties']} sorties, "
              f"mean {st.get('mean')}min, longest {a['longest_sortie_min']}min")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
