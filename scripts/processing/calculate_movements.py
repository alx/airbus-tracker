#!/usr/bin/env python3
"""Origin/destination movements: real departures, arrivals and routes (org-fbw3.7).

Complements calculate_sortie_durations.py, which infers sorties from contiguous
airborne runs in the clipped point tier. That heuristic fragments easily: a
short ADS-B gap splits one flight into two "sorties", which is why the point
tier reports thousands of sub-minute sorties for a single airframe.

This script uses the O/D columns the parser derives from the FULL (unclipped)
trace, so a movement is defined by evidence instead of by silence:

  * a departure is a takeoff from a known airport (dep_*),
  * an arrival is a landing at a known airport (arr_*),
  * a route is one airport pair.

It keeps the three things the review insists must never be mixed apart:
unique aircraft, activity days, and movements. Each is reported on its own.

Days processed before the O/D columns existed are skipped, not zeroed, so a
partial reparse cannot silently deflate the counts.

Output: site/static/data/movements.json
Usage: python3 scripts/processing/calculate_movements.py --tier subscriber
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import duckdb  # pyright: ignore[reportMissingImports]

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tiering import add_tier_args, is_public_date, resolve_cutoff  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DAILY = ROOT / "data" / "derived" / "daily" / "*.parquet"
OUT = ROOT / "site" / "static" / "data" / "movements.json"

# Airport codes are stored as given by the reference table. A movement is only
# asserted when the match distance is tight; the parser already caps this at
# --airport-match-km (default 8 km) and records the distance, so re-check here
# to keep a loosened parser default from inflating the routes.
MAX_MATCH_KM = 8.0


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def summarize(values: list[float]) -> dict:
    if not values:
        return {"count": 0}
    s = sorted(values)
    n = len(s)
    mid = n // 2
    median = s[mid] if n % 2 else (s[mid - 1] + s[mid]) / 2.0
    return {
        "count": n,
        "mean": round(sum(s) / n, 1),
        "median": round(median, 1),
        "min": round(s[0], 1),
        "max": round(s[-1], 1),
    }


def load(con, cutoff: str | None) -> list[dict]:
    """Per-aircraft-day rows that carry O/D evidence.

    union_by_name is required: while a reparse is in flight the daily glob
    holds both pre- and post-O/D schemas. Without it the glob raises a schema
    mismatch rather than simply skipping the older files.
    """
    rows = con.execute(
        """
        SELECT date, icao, registration, actype, callsign,
               dep_airport, dep_country, dep_ts, dep_dist_km, dep_in_region,
               arr_airport, arr_country, arr_ts, arr_dist_km, arr_in_region,
               last_dep_airport, last_dep_country, last_dep_ts,
               ground_airports
        FROM read_parquet(?, union_by_name = true)
        WHERE dep_airport IS NOT NULL OR arr_airport IS NOT NULL
        ORDER BY date, icao
        """,
        [str(DAILY)],
    ).fetchall()
    cols = [d[0] for d in con.description]
    out = []
    for r in rows:
        rec = dict(zip(cols, r, strict=True))
        if not is_public_date(rec.get("date"), cutoff):
            continue
        out.append(rec)
    return out


def tight(value, dist) -> bool:
    """True when an airport attribution is close enough to assert."""
    if value is None:
        return False
    return dist is None or dist <= MAX_MATCH_KM


def build(rows: list[dict]) -> dict:
    dep_counter: Counter = Counter()
    arr_counter: Counter = Counter()
    dep_country: Counter = Counter()
    arr_country: Counter = Counter()
    routes: Counter = Counter()
    route_countries: Counter = Counter()

    dep_by_actype: Counter = Counter()
    arr_by_actype: Counter = Counter()

    departure_aircraft: set[str] = set()
    arrival_aircraft: set[str] = set()
    all_aircraft: set[str] = set()
    activity_days: set[str] = set()

    # Multi-airport days are the only place a same-day route (dep -> arr with
    # a different pair) can legitimately appear.
    same_day_routes: Counter = Counter()

    for rec in rows:
        # Rows come back from parquet as untyped dicts; only count records that
        # actually identify an aircraft and a day, so the distinct-count sets
        # cannot be polluted by a NULL key.
        icao = rec.get("icao")
        day = rec.get("date")
        if not icao or not day:
            continue
        icao = str(icao)
        day = str(day)
        actype = rec.get("actype") or "unknown"
        all_aircraft.add(icao)
        activity_days.add(day)

        dep = rec.get("dep_airport")
        arr = rec.get("arr_airport")
        dep_ok = tight(dep, rec.get("dep_dist_km"))
        arr_ok = tight(arr, rec.get("arr_dist_km"))

        if dep_ok:
            dep_counter[dep] += 1
            departure_aircraft.add(icao)
            dep_by_actype[actype] += 1
            if rec.get("dep_country"):
                dep_country[rec["dep_country"]] += 1
        if arr_ok:
            arr_counter[arr] += 1
            arrival_aircraft.add(icao)
            arr_by_actype[actype] += 1
            if rec.get("arr_country"):
                arr_country[rec["arr_country"]] += 1

        # The outbound leg of the day is the LAST departure, not the first:
        # an aircraft that started the day at Madrid and flew to Toulouse has
        # dep=LEMD but last_dep=LFBO for the leg that actually left.
        last_dep = rec.get("last_dep_airport")
        if tight(last_dep, rec.get("dep_dist_km")) and arr_ok and last_dep != arr:
            same_day_routes[(last_dep, arr)] += 1
            if rec.get("last_dep_country") and rec.get("arr_country"):
                route_countries[(rec["last_dep_country"], rec["arr_country"])] += 1

        if dep_ok and arr_ok and dep != arr:
            routes[(dep, arr)] += 1

    def top(counter: Counter, n: int = 20) -> list[dict]:
        return [{"key": k, "count": v} for k, v in counter.most_common(n)]

    n_dep = sum(dep_counter.values())
    n_arr = sum(arr_counter.values())

    return {
        "description": (
            "Departures, arrivals and routes derived from origin/destination "
            "airports observed on the full, unclipped trace. A movement is a "
            "detected departure or arrival, which is NOT the same thing as an "
            "aircraft or an activity day."
        ),
        "generated_at": now_iso(),
        "max_match_km": MAX_MATCH_KM,
        "definitions": {
            "unique_aircraft": "distinct ICAO hex with at least one O/D record",
            "activity_days": "distinct dates carrying O/D evidence",
            "departures": "aircraft-days whose departure airport is known",
            "arrivals": "aircraft-days whose arrival airport is known",
            "route": "one departure airport paired with one arrival airport",
        },
        # The three quantities the review says must never be mixed.
        "unique_aircraft": len(all_aircraft),
        "activity_days": len(activity_days),
        "departures": n_dep,
        "arrivals": n_arr,
        "aircraft_with_departure": len(departure_aircraft),
        "aircraft_with_arrival": len(arrival_aircraft),
        "departure_airports": top(dep_counter, 25),
        "arrival_airports": top(arr_counter, 25),
        "departure_countries": top(dep_country, 15),
        "arrival_countries": top(arr_country, 15),
        "routes": top(routes, 25),
        "same_day_routes": top(same_day_routes, 25),
        "route_countries": [{"from": k[0], "to": k[1], "count": v}
                            for k, v in route_countries.most_common(20)],
        "departures_by_actype": top(dep_by_actype, 20),
        "arrivals_by_actype": top(arr_by_actype, 20),
    }


def build_daily(con, cutoff: str | None) -> list[dict]:
    """Per-day departure/arrival counts for charting."""
    rows = con.execute(
        """
        SELECT date,
               count(dep_airport) AS departures,
               count(arr_airport) AS arrivals,
               count(DISTINCT icao) AS aircraft
        FROM read_parquet(?, union_by_name = true)
        WHERE dep_airport IS NOT NULL OR arr_airport IS NOT NULL
        GROUP BY date ORDER BY date
        """,
        [str(DAILY)],
    ).fetchall()
    return [
        {"date": d, "departures": dep, "arrivals": arr, "aircraft": ac}
        for d, dep, arr, ac in rows
        if is_public_date(d, cutoff)
    ]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    add_tier_args(ap)
    args = ap.parse_args()
    cutoff = resolve_cutoff(args)

    con = duckdb.connect()
    rows = load(con, cutoff)
    if not rows:
        print("no days carry O/D data yet; run the reparse first")
        # Still write a well-formed file so the site build does not break.
        payload = build([])
        payload["tier"] = args.tier
        payload["note"] = "no O/D data available yet"
        payload["daily"] = []
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(json.dumps(payload, indent=2) + "\n")
        return 0

    payload = build(rows)
    payload["tier"] = args.tier
    payload["daily"] = build_daily(con, cutoff)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, indent=2) + "\n")

    print(f"movements: {payload['departures']} departures, "
          f"{payload['arrivals']} arrivals across {payload['activity_days']} "
          f"day(s), {payload['unique_aircraft']} aircraft")
    if payload["departure_airports"]:
        top3 = ", ".join(f"{d['key']}({d['count']})"
                         for d in payload["departure_airports"][:3])
        print(f"  top departure airports: {top3}")
    print(f"  wrote {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
