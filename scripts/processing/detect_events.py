#!/usr/bin/env python3
"""Detect industrial-activity events from the daily tiers and aircraft registry.

Every event carries the fields the methodology page requires: a unique id,
timestamp, aircraft identity, geographic area, event type, the evidence behind
it, a confidence level, the classification method, and the source archive date.

Event types:
  first_observation    - an aircraft appears in the dataset for the first time
                         (first observed in the AVAILABLE dataset, not a claim
                         of a first-ever flight)
  test_flight_candidate- a classified Airbus test candidate showing a local
                         activity pattern on that day
  beluga_movement      - a Beluga freighter observed that day
  repeated_activity    - an aircraft seen on two or more distinct days

Events are derived observations. They are not official Airbus statistics.

Usage:
    python3 scripts/processing/detect_events.py
    python3 scripts/processing/detect_events.py --out-dir data/derived/events
"""
from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from pathlib import Path

import duckdb  # pyright: ignore[reportMissingImports]
import polars as pl  # pyright: ignore[reportMissingImports]
from calculate_metrics import looks_like_flight
from tiering import add_tier_args, resolve_cutoff

ROOT = Path(__file__).resolve().parents[2]
from siteconfig import active_site  # site-scoped derived paths
_SITE = active_site()

AREA_LABEL = (f"{_SITE.name} observation area "
              f"({_SITE.radius_km:g} km radius, {_SITE.icao} centre)")


def daily_dates(daily_dir: Path, cutoff: str | None = None) -> list[str]:
    out = []
    for p in sorted(daily_dir.glob("*.parquet")):
        if ".points." in p.name:
            continue
        if cutoff is not None and p.stem >= cutoff:
            continue  # public tier: withhold the rolling recent window
        out.append(p.stem)  # file stem is the YYYY-MM-DD date
    return out


def load_registry(registry_path: Path) -> dict[str, dict]:
    if not registry_path.exists():
        return {}
    con = duckdb.connect()
    rows = con.execute(
        "SELECT icao, category, confidence, evidence, registration, actype "
        "FROM read_parquet(?)", [str(registry_path)]).fetchall()
    return {r[0]: {"category": r[1], "confidence": r[2], "evidence": r[3],
                   "registration": r[4], "actype": r[5]} for r in rows}


def build_events(daily_dir: Path, registry: dict[str, dict],
                 cutoff: str | None = None) -> list[dict]:
    dates = daily_dates(daily_dir, cutoff)
    if not dates:
        return []

    con = duckdb.connect()
    paths = [str(daily_dir / f"{d}.parquet") for d in dates]

    # One row per (date, aircraft) with the day's aggregate figures.
    rows = con.execute("""
        SELECT date, icao, registration, actype, callsign,
               first_ts, last_ts, points, local_points,
               was_on_ground, max_alt_ft, min_dist_km, new_leg_count
        FROM read_parquet(?, union_by_name=true) ORDER BY date, icao
    """, [paths]).fetchall()
    cols = ("date", "icao", "registration", "actype", "callsign", "first_ts",
            "last_ts", "points", "local_points", "was_on_ground", "max_alt_ft",
            "min_dist_km", "new_leg_count")

    # Track per-aircraft observation days to detect repeats and first sightings.
    days_seen: dict[str, list[str]] = defaultdict(list)
    for row in rows:
        rec = dict(zip(cols, row, strict=True))
        days_seen[rec["icao"]].append(rec["date"])
    for icao in days_seen:
        days_seen[icao].sort()

    events: list[dict] = []
    seq = 0

    def emit(date: str, icao: str, rec: dict, event_type: str,
             evidence: str, confidence: str, method: str) -> None:
        nonlocal seq
        seq += 1
        reg = registry.get(icao, {})
        events.append({
            "event_id": f"{date}-{event_type}-{seq:06d}",
            "date": date,
            "timestamp": rec.get("first_ts"),
            "icao": icao,
            "registration": rec.get("registration") or reg.get("registration"),
            "actype": rec.get("actype") or reg.get("actype"),
            "callsign": rec.get("callsign"),
            "area": AREA_LABEL,
            "event_type": event_type,
            "evidence": evidence,
            "confidence": confidence,
            "classification_method": method,
            "source_archive_date": date,
            "points": rec.get("points"),
            "local_points": rec.get("local_points"),
            "min_dist_km": rec.get("min_dist_km"),
        })

    for row in rows:
        rec = dict(zip(cols, row, strict=True))
        icao = rec["icao"]
        date = rec["date"]
        cat = registry.get(icao, {}).get("category", "other")
        conf = registry.get(icao, {}).get("confidence", "UNKNOWN")
        evidence = registry.get(icao, {}).get("evidence", "")
        method = "rules: config/classification_rules.yaml"

        # first_observation: this is the earliest day the aircraft appears.
        if days_seen[icao][0] == date:
            emit(date, icao, rec, "first_observation",
                 f"first observation in the available dataset on {date}",
                 "OBSERVED", "archive day boundary")

        # repeated_activity: seen on more than one distinct day.
        if len(days_seen[icao]) >= 2:
            emit(date, icao, rec, "repeated_activity",
                 f"observed on {len(days_seen[icao])} distinct days",
                 "OBSERVED", "cross-day aggregation")

        # test_flight_candidate: classified candidate with local activity.
        if cat == "test_candidate" and looks_like_flight(rec):
            min_dist = rec.get("min_dist_km")
            local = min_dist is not None and float(min_dist) <= 3.0
            if local:
                emit(date, icao, rec, "test_flight_candidate",
                     f"{cat} with local activity within 3 km of {_SITE.icao}; {evidence}",
                     conf, method)

        # beluga_movement: a flying Beluga that day.
        if cat == "beluga" and looks_like_flight(rec):
            emit(date, icao, rec, "beluga_movement",
                 f"Beluga freighter observed; {evidence}",
                 conf, method)

    return events


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--daily-dir", default=str(_SITE.derived / "daily"))
    ap.add_argument("--registry", default=str(
        _SITE.derived / "aircraft" / "registry.parquet"))
    ap.add_argument("--out-dir", default=str(_SITE.derived / "events"))
    add_tier_args(ap)
    args = ap.parse_args()

    cutoff = resolve_cutoff(args)
    daily_dir = Path(args.daily_dir)
    registry = load_registry(Path(args.registry))
    if not registry:
        print("warning: no registry found; run classify_aircraft.py first "
              "(events will lack category/confidence)", file=sys.stderr)

    events = build_events(daily_dir, registry, cutoff)
    if not events:
        print("no events produced (no daily tiers?)", file=sys.stderr)
        return 1

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    df = pl.DataFrame(events)
    df.write_parquet(out_dir / "events.parquet")
    df.write_csv(out_dir / "events.csv")

    by_type: dict[str, int] = defaultdict(int)
    for e in events:
        by_type[e["event_type"]] += 1
    print(f"events: {len(events)} from {len(daily_dates(daily_dir, cutoff))} daily tiers")
    for t, n in sorted(by_type.items()):
        print(f"  {t:24} {n}")
    print(f"wrote {out_dir}/events.parquet and events.csv")
    return 0


if __name__ == "__main__":
    sys.exit(main())
