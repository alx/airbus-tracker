#!/usr/bin/env python3
"""Beluga movement / delivery tracking (epic org-eujf, org-eujf.6).

Tracks the Airbus Beluga fleet (BelugaST A337 + Beluga A3ST): an activity
timeline, delivery visits near Toulouse, and flight routes extracted from
trajectory points (contiguous airborne runs = one flight). Tier-aware: the
public tier withholds the rolling recent window.

Output: site/static/data/beluga_tracking.json
Usage: python3 scripts/processing/calculate_beluga.py --tier subscriber
"""
from __future__ import annotations

import argparse
import json
import math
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
OUT = ROOT / "site" / "static" / "data" / "beluga_tracking.json"

LOCAL_KM = 5.0          # within this distance of LFBO counts as a delivery visit
PATH_MAX_POINTS = 24    # downsample cap per route path
MIN_FLIGHT_POINTS = 3   # ignore airborne blips shorter than this many points
# A gap larger than this between consecutive airborne points ends the flight.
# Without it, an aircraft airborne on day 1 and again on day 3 (with no ground
# point captured between) became a single multi-day "route": the old output
# contained runs up to 52,166 minutes (36 days) long. Real Beluga sectors are a
# few hours, so 60 minutes is generous and matches the sortie analysis.
FLIGHT_GAP_MIN = 60.0
# A flight must also actually GO somewhere. Airborne-flagged points while the
# aircraft is stationary on the apron produced "routes" of 0.0 km travelled, so
# distance is part of the definition, not just point count.
MIN_FLIGHT_KM = 5.0


def is_real_flight(flight: list) -> bool:
    """True when a run of airborne points is a real sector, not noise.

    Requires enough points, some actual travel, and a plausible duration. The
    gap check in the loop already prevents joining separate days.
    """
    if len(flight) < MIN_FLIGHT_POINTS:
        return False
    traveled = sum(
        haversine_km(flight[i][1], flight[i][2],
                     flight[i + 1][1], flight[i + 1][2])
        for i in range(len(flight) - 1)
    )
    return traveled >= MIN_FLIGHT_KM


def tier_files(points: bool, cutoff: str | None) -> list[str]:
    """Daily-tier or points-tier parquets in DAILY_DIR, withheld to dates <
    cutoff for the public tier."""
    out = []
    for p in sorted(DAILY_DIR.glob("*.parquet")):
        is_points = ".points." in p.name
        if is_points != points:
            continue
        date_str = p.name[:-len(".points.parquet")] if is_points else p.name[:-len(".parquet")]
        if is_public_date(date_str, cutoff):
            out.append(str(p))
    return out


def load_beluga(con) -> dict[str, dict]:
    """icao -> {registration, actype} for every Beluga in the registry."""
    rows = con.execute(
        "SELECT icao, registration, actype FROM read_parquet(?)"
        " WHERE category = 'beluga'", [str(REGISTRY)]).fetchall()
    return {r[0]: {"registration": r[1], "actype": r[2]} for r in rows}


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    add_tier_args(ap)
    args = ap.parse_args()
    cutoff = resolve_cutoff(args)

    # Beluga freighters are based at Toulouse and do not serve the A220 sites.
    # A site without beluga traffic must not show an empty "Beluga logistics"
    # dashboard as if it were a measured zero - write an explicit empty payload
    # saying the site has no beluga operations.
    if not _SITE.beluga:
        out = {
            "description": (
                "Beluga logistics is a Toulouse-only indicator: the Beluga fleet "
                "is based there and does not serve the A220 final assembly sites."
            ),
            "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "tier": "public" if cutoff else "subscriber",
            "site": _SITE.id,
            "beluga_available": False,
            "n_beluga": 0,
            "n_routes": 0,
            "months": [],
            "monthly": {},
            "aircraft": [],
            "routes": [],
        }
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(json.dumps(out, indent=2) + "\n")
        print(f"wrote {OUT.relative_to(ROOT)} (site {_SITE.id}: no beluga operations)")
        return 0

    con = duckdb.connect()
    beluga = load_beluga(con)
    if not beluga:
        print("no beluga aircraft in registry; nothing to do")
        return 0
    bel_icaos = list(beluga.keys())

    # Timeline + delivery visits from the daily summary tiers.
    daily_files = tier_files(points=False, cutoff=cutoff)
    rows = con.execute(
        "SELECT icao, date, min_dist_km FROM read_parquet(?)"
        " WHERE icao = ANY(?)",
        [daily_files, bel_icaos]).fetchall()
    active: dict[str, list[str]] = defaultdict(list)
    visits: dict[str, list[str]] = defaultdict(list)
    for icao, d, md in rows:
        active[icao].append(d)
        if md is not None and float(md) <= LOCAL_KM:
            visits[icao].append(d)
    for icao in active:
        active[icao].sort()
        visits[icao].sort()

    # Routes from trajectory points: contiguous airborne runs = flights.
    points_files = tier_files(points=True, cutoff=cutoff)
    prows = con.execute(
        "SELECT icao, ts_utc, lat, lon, on_ground, dist_km FROM read_parquet(?)"
        " WHERE icao = ANY(?) ORDER BY icao, ts_utc",
        [points_files, bel_icaos]).fetchall()

    flights_by_ac: dict[str, list[list]] = defaultdict(list)
    cur_icao = None
    cur_flight: list = []
    for icao, ts, lat, lon, on_ground, dist in prows:
        if icao != cur_icao:
            if cur_icao is not None and is_real_flight(cur_flight):
                flights_by_ac[cur_icao].append(cur_flight)
            cur_icao = icao
            cur_flight = []
        if on_ground:
            if is_real_flight(cur_flight):
                flights_by_ac[icao].append(cur_flight)
            cur_flight = []
        else:
            # A long silence ends the flight: the aircraft was not continuously
            # airborne for that span, so joining the points would fabricate a
            # route that never existed.
            if cur_flight and (ts - cur_flight[-1][0]) / 60.0 > FLIGHT_GAP_MIN:
                if is_real_flight(cur_flight):
                    flights_by_ac[icao].append(cur_flight)
                cur_flight = []
            cur_flight.append((ts, lat, lon, dist))
    if cur_icao is not None and is_real_flight(cur_flight):
        flights_by_ac[cur_icao].append(cur_flight)

    routes = []
    for icao, flights in flights_by_ac.items():
        reg = beluga.get(icao, {}).get("registration")
        for fl in flights:
            ts0, lat0, lon0, _d0 = fl[0]
            ts1, lat1, lon1, _d1 = fl[-1]
            dists = [p[3] for p in fl if p[3] is not None]
            lats = [p[1] for p in fl]
            lons = [p[2] for p in fl]
            traveled = sum(haversine_km(fl[i][1], fl[i][2], fl[i + 1][1], fl[i + 1][2])
                           for i in range(len(fl) - 1))
            step = max(1, len(fl) // PATH_MAX_POINTS)
            path = [[round(fl[i][1], 4), round(fl[i][2], 4)] for i in range(0, len(fl), step)]
            last_pt = [round(lat1, 4), round(lon1, 4)]
            if path[-1] != last_pt:
                path.append(last_pt)
            routes.append({
                "icao": icao,
                "registration": reg,
                "date": datetime.fromtimestamp(ts0, UTC).strftime("%Y-%m-%d"),
                "start_ts": ts0,
                "end_ts": ts1,
                "duration_min": round((ts1 - ts0) / 60.0, 1),
                "distance_km": round(traveled, 1),
                "max_dist_km": round(max(dists), 1) if dists else None,
                "bbox": [round(min(lats), 4), round(min(lons), 4),
                         round(max(lats), 4), round(max(lons), 4)],
                "point_count": len(fl),
                "path": path,
            })
    routes.sort(key=lambda r: r["start_ts"])

    months = sorted({d[:7] for ds in active.values() for d in ds})

    # Three DIFFERENT quantities, kept apart on purpose (review §2D):
    #   unique aircraft  = distinct airframes present that month
    #   activity days    = airframe-days (one aircraft on one day)
    #   movements        = detected flights (routes) starting that month
    # They must never be added together or plotted as if interchangeable.
    def _month(ts: float) -> str:
        return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m")

    monthly_unique_aircraft: dict[str, set] = {m: set() for m in months}
    monthly_activity_days: dict[str, int] = {m: 0 for m in months}
    monthly_movements: dict[str, int] = {m: 0 for m in months}

    for icao, ds_list in active.items():
        for d in ds_list:
            m = d[:7]
            if m in monthly_activity_days:
                monthly_activity_days[m] += 1
                monthly_unique_aircraft[m].add(icao)
    for r in routes:
        m = _month(r["start_ts"])
        if m in monthly_movements:
            monthly_movements[m] += 1

    monthly = [{
        "month": m,
        "unique_aircraft": len(monthly_unique_aircraft[m]),
        "activity_days": monthly_activity_days[m],
        "movements": monthly_movements[m],
    } for m in months]

    # Kept for backward compatibility with any existing consumer, but now
    # explicitly named for what it measures.
    monthly_activity = monthly_activity_days

    aircraft = []
    for icao, info in beluga.items():
        a_days = active.get(icao, [])
        v_days = visits.get(icao, [])
        aircraft.append({
            "icao": icao,
            "registration": info.get("registration"),
            "actype": info.get("actype"),
            "days_observed": len(a_days),
            "delivery_visit_days": len(v_days),
            "first_seen": a_days[0] if a_days else None,
            "last_seen": a_days[-1] if a_days else None,
            "n_routes": sum(1 for r in routes if r["icao"] == icao),
        })
    aircraft.sort(key=lambda a: -a["days_observed"])

    out = {
        "description": (
            "Beluga movement / delivery tracking: activity timeline, delivery "
            "visits near Toulouse, and flight routes (contiguous airborne runs) "
            "extracted from trajectory points within the observation area."
        ),
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tier": "public" if cutoff else "subscriber",
        "local_km": LOCAL_KM,
        "n_beluga": len(aircraft),
        "n_routes": len(routes),
        "months": months,
        "monthly_activity": monthly_activity,
        # Explicit, separated series: aircraft vs days vs movements.
        "monthly": monthly,
        "definitions": {
            "unique_aircraft": "distinct Beluga airframes observed that month",
            "activity_days": "airframe-days: one aircraft on one day",
            "movements": "detected flights (routes) starting that month",
        },
        "aircraft": aircraft,
        "routes": routes,
    }

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, indent=2) + "\n")

    print(f"wrote {OUT.relative_to(ROOT)}")
    print(f"  beluga aircraft: {len(aircraft)}")
    print(f"  routes (flights): {len(routes)}")
    print(f"  months: {len(months)}")
    print("  top beluga by days observed:")
    for a in aircraft[:5]:
        print(f"    {a['registration']} ({a['actype']}): {a['days_observed']}d, "
              f"{a['delivery_visit_days']} delivery visits, {a['n_routes']} routes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
