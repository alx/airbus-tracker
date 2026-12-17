#!/usr/bin/env python3
"""Per-aircraft itinerary: the lifecycle chain across dates (org-fbw3.8).

Rolls the per-day origin/destination columns into one record per aircraft:
when it was first and last seen locally, how many days it was active, the
airports it departed and arrived at, its candidate test-flight periods, the
callsigns it used, and where it was observed afterwards.

"Observed elsewhere" is real, not aspirational: the parser derives O/D from the
FULL trace before the 30 km clip, so a Toulouse departure can be followed to a
landing anywhere in the world. In the current data that is thousands of
arrivals across 150+ airports, so the lifecycle chain is grounded in evidence
rather than inferred from local presence.

Outputs:
  data/derived/aircraft/itinerary.parquet   one row per aircraft (analysis)
  site/static/data/itineraries.json         compact per-aircraft histories (UI)

Usage: python3 scripts/processing/calculate_itinerary.py --tier subscriber
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import UTC, date, datetime
from pathlib import Path

import duckdb  # pyright: ignore[reportMissingImports]

sys.path.insert(0, str(Path(__file__).resolve().parent))
from siteconfig import active_site
_SITE = active_site()
HOME = active_site().icao
from tiering import add_tier_args, is_public_date, resolve_cutoff  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DAILY = _SITE.derived / "daily" / "*.parquet"
REGISTRY = _SITE.derived / "aircraft" / "registry.parquet"
OUT_PARQUET = _SITE.derived / "aircraft" / "itinerary.parquet"
OUT_JSON = ROOT / "site" / "static" / "data" / "itineraries.json"

# Same tight-match rule used by calculate_movements: an airport attribution is
# only asserted when the point was genuinely close to it.
MAX_MATCH_KM = 8.0
# A gap larger than this between active days closes a "period" (lifecycle phase).
PERIOD_GAP_DAYS = 7


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def tight(code, dist) -> bool:
    if code is None:
        return False
    return dist is None or dist <= MAX_MATCH_KM


def load_first_observed(con, cutoff: str | None) -> dict[str, str]:
    """icao -> the first date this aircraft appears in ANY daily tier.

    Distinct from first_seen, which is the first day carrying reconstructable
    O/D. Those differ: a day can contain an aircraft with no usable departure or
    arrival, and while the O/D reparse is incomplete most days lack O/D entirely.
    Measured on the current archive, 283 of 4,751 aircraft (6.0%) would sit in a
    different month depending on which definition is used, and that gap GROWS as
    the reparse fills in earlier days.

    Cohort-style analysis needs the first day the aircraft was actually seen, so
    that is what this returns. first_seen is left untouched for itinerary use,
    where "first day with known routing" is the meaningful quantity.
    """
    rows = con.execute(
        """
        SELECT icao, min(date) AS first_observed
        FROM read_parquet(?, union_by_name = true)
        GROUP BY icao
        """,
        [str(DAILY)],
    ).fetchall()
    out: dict[str, str] = {}
    for icao, first in rows:
        if not icao or not first:
            continue
        if not is_public_date(str(first), cutoff):
            continue
        out[str(icao)] = str(first)
    return out


def load_days(con, cutoff: str | None) -> dict[str, list[dict]]:
    """icao -> ordered list of that aircraft's days with O/D evidence."""
    rows = con.execute(
        """
        SELECT date, icao, registration, actype, callsign,
               dep_airport, dep_country, dep_ts, dep_dist_km, dep_in_region,
               arr_airport, arr_country, arr_ts, arr_dist_km, arr_in_region,
               last_dep_airport, last_dep_country, ground_airports
        FROM read_parquet(?, union_by_name = true)
        WHERE dep_airport IS NOT NULL OR arr_airport IS NOT NULL
        ORDER BY icao, date, dep_ts
        """,
        [str(DAILY.parent.parent / "legs" / "*.parquet")],
    ).fetchall()
    cols = [d[0] for d in con.description]
    by_icao: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        rec = dict(zip(cols, r, strict=True))
        icao = rec.get("icao")
        if not icao or not rec.get("date"):
            continue
        if not is_public_date(rec["date"], cutoff):
            continue
        by_icao[str(icao)].append(rec)
    return by_icao


def load_registry(con) -> dict[str, dict]:
    try:
        rows = con.execute(
            "SELECT icao, registration, actype, category, confidence, evidence"
            " FROM read_parquet(?)",
            [str(REGISTRY)],
        ).fetchall()
    except Exception:                                       # noqa: BLE001
        return {}
    out = {}
    for icao, reg, actype, cat, conf, ev in rows:
        if icao:
            out[str(icao)] = {
                "registration": reg, "actype": actype,
                "category": cat, "confidence": conf, "evidence": ev,
            }
    return out


def split_periods(days: list[str], gap: int = PERIOD_GAP_DAYS) -> list[list[str]]:
    """Group active dates into lifecycle periods separated by > gap days."""
    periods: list[list[str]] = []
    cur: list[str] = []
    prev: date | None = None
    for ds in days:
        d = date.fromisoformat(ds)
        if prev is not None and (d - prev).days > gap:
            periods.append(cur)
            cur = []
        cur.append(ds)
        prev = d
    if cur:
        periods.append(cur)
    return periods


def build(by_icao: dict[str, list[dict]], registry: dict[str, dict],
          first_observed: dict[str, str] | None = None) -> list[dict]:
    first_observed = first_observed or {}
    out: list[dict] = []
    for icao, days in sorted(by_icao.items()):
        dates = [d["date"] for d in days]
        info = registry.get(icao, {})

        dep_airports: dict[str, int] = defaultdict(int)
        arr_airports: dict[str, int] = defaultdict(int)
        dep_countries: set[str] = set()
        arr_countries: set[str] = set()
        callsigns: set[str] = set()

        for d in days:
            if tight(d.get("dep_airport"), d.get("dep_dist_km")):
                dep_airports[d["dep_airport"]] += 1
                if d.get("dep_country"):
                    dep_countries.add(d["dep_country"])
            if tight(d.get("arr_airport"), d.get("arr_dist_km")):
                arr_airports[d["arr_airport"]] += 1
                if d.get("arr_country"):
                    arr_countries.add(d["arr_country"])
            cs = d.get("callsign")
            if cs:
                callsigns.add(str(cs).strip())

        # Local presence: at least one inbound arrival at LFBO, or a departure
        # from LFBO. This is what makes the aircraft part of the Toulouse story.
        local_days = [d for d in days
                      if d.get("dep_airport") == HOME
                      or d.get("arr_airport") == HOME
                      or d.get("last_dep_airport") == HOME]

        # Anything the aircraft touched that is NOT Toulouse, i.e. the wider
        # lifecycle visible only because O/D comes from the full trace.
        elsewhere = sorted({a for a in list(dep_airports) + list(arr_airports)
                            if a != HOME})

        periods = split_periods(sorted(set(dates)))

        out.append({
            "icao": icao,
            "registration": info.get("registration"),
            "actype": info.get("actype"),
            "category": info.get("category"),
            "confidence": info.get("confidence"),
            "first_seen": dates[0],
            # First day in ANY tier. Falls back to first_seen when the aircraft
            # has no non-O/D day on record, so the column is never null.
            "first_observed": first_observed.get(icao, dates[0]),
            "last_seen": dates[-1],
            "active_days": len(set(dates)),
            "local_days": len({d["date"] for d in local_days}),
            "n_periods": len(periods),
            "periods": [{"start": p[0], "end": p[-1], "days": len(p)}
                        for p in periods],
            "n_departures": sum(dep_airports.values()),
            "n_arrivals": sum(arr_airports.values()),
            "departure_airports": dict(sorted(dep_airports.items(),
                                              key=lambda kv: -kv[1])),
            "arrival_airports": dict(sorted(arr_airports.items(),
                                            key=lambda kv: -kv[1])),
            "departure_countries": sorted(dep_countries),
            "arrival_countries": sorted(arr_countries),
            "observed_elsewhere": elsewhere,
            "n_elsewhere": len(elsewhere),
            "callsigns": sorted(callsigns)[:20],
        })
    return out


def write_parquet(con, rows: list[dict]) -> None:
    OUT_PARQUET.parent.mkdir(parents=True, exist_ok=True)
    # One relation from all rows, written in a single pass. A per-row INSERT
    # loop issued thousands of statements and dominated the runtime.
    flat = [[
        r["icao"], r["registration"], r["actype"], r["category"],
        r["confidence"], r["first_seen"], r["first_observed"], r["last_seen"],
        r["active_days"], r["local_days"], r["n_periods"],
        r["n_departures"], r["n_arrivals"], r["n_elsewhere"],
        ",".join(r["observed_elsewhere"]),
        ",".join(r["departure_countries"]),
        ",".join(r["arrival_countries"]),
        ",".join(r["callsigns"]),
    ] for r in rows]
    # Build the table from a parameterised relation instead of concatenating a
    # schema or a multi-row INSERT into SQL. String-built SQL is both a lint
    # failure and a needless injection surface; DuckDB ingests the Python rows
    # directly against the fixed schema below.
    con.execute("DROP TABLE IF EXISTS itinerary")
    con.execute("CREATE TABLE itinerary ("
                "icao VARCHAR, registration VARCHAR, actype VARCHAR, "
                "category VARCHAR, confidence VARCHAR, "
                "first_seen VARCHAR, first_observed VARCHAR, last_seen VARCHAR, "
                "active_days BIGINT, local_days BIGINT, n_periods BIGINT, "
                "n_departures BIGINT, n_arrivals BIGINT, n_elsewhere BIGINT, "
                "observed_elsewhere VARCHAR, departure_countries VARCHAR, "
                "arrival_countries VARCHAR, callsigns VARCHAR)")
    if flat:
        # DuckDB can replace-scan a pyarrow table, not a plain Python list, so
        # build one and insert with a fixed statement. This keeps the SQL
        # static (no schema or VALUES concatenation) while still writing all
        # rows in a single pass.
        import pyarrow as pa  # pyright: ignore[reportMissingImports]
        table = pa.table({
            "icao": pa.array([r[0] for r in flat], pa.string()),
            "registration": pa.array([r[1] for r in flat], pa.string()),
            "actype": pa.array([r[2] for r in flat], pa.string()),
            "category": pa.array([r[3] for r in flat], pa.string()),
            "confidence": pa.array([r[4] for r in flat], pa.string()),
            "first_seen": pa.array([r[5] for r in flat], pa.string()),
            "first_observed": pa.array([r[6] for r in flat], pa.string()),
            "last_seen": pa.array([r[7] for r in flat], pa.string()),
            "active_days": pa.array([r[8] for r in flat], pa.int64()),
            "local_days": pa.array([r[9] for r in flat], pa.int64()),
            "n_periods": pa.array([r[10] for r in flat], pa.int64()),
            "n_departures": pa.array([r[11] for r in flat], pa.int64()),
            "n_arrivals": pa.array([r[12] for r in flat], pa.int64()),
            "n_elsewhere": pa.array([r[13] for r in flat], pa.int64()),
            "observed_elsewhere": pa.array([r[14] for r in flat], pa.string()),
            "departure_countries": pa.array([r[15] for r in flat], pa.string()),
            "arrival_countries": pa.array([r[16] for r in flat], pa.string()),
            "callsigns": pa.array([r[17] for r in flat], pa.string()),
        })
        con.register("itinerary_rows", table)
        con.execute("INSERT INTO itinerary SELECT * FROM itinerary_rows")
        con.unregister("itinerary_rows")
    # Bind the path as a parameter rather than interpolating it into SQL, so a
    # path can never be read as SQL. DuckDB accepts a bound parameter for COPY.
    con.execute("COPY itinerary TO ? (FORMAT PARQUET)", [str(OUT_PARQUET)])


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    add_tier_args(ap)
    args = ap.parse_args()
    cutoff = resolve_cutoff(args)

    con = duckdb.connect()
    by_icao = load_days(con, cutoff)
    if not by_icao:
        print("No movement evidence in this tier. Publishing an empty itinerary.")
    registry = load_registry(con)
    first_observed = load_first_observed(con, cutoff)
    rows = build(by_icao, registry, first_observed)

    if rows:
        write_parquet(con, rows)
    else:
        OUT_PARQUET.unlink(missing_ok=True)

    elsewhere = sum(1 for r in rows if r["n_elsewhere"] > 0)
    payload = {
        "description": (
            "Per-aircraft lifecycle: first/last observation, active days, "
            "lifecycle periods, departures and arrivals, and airports observed "
            "outside Toulouse. Derived from O/D computed on the full trace."
        ),
        "generated_at": now_iso(),
        "tier": args.tier,
        "period_gap_days": PERIOD_GAP_DAYS,
        "max_match_km": MAX_MATCH_KM,
        "count": len(rows),
        "aircraft_observed_elsewhere": elsewhere,
        "aircraft": rows,
    }
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(payload, indent=2) + "\n")

    print(f"itinerary: {len(rows)} aircraft, {elsewhere} observed outside "
          f"Toulouse")
    print(f"  wrote {OUT_PARQUET}")
    print(f"  wrote {OUT_JSON}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
