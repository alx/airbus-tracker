#!/usr/bin/env python3
"""Export derived data into static files the Hugo site consumes.

The site is fully static: every published value comes from a generated
JSON/CSV/GeoJSON file. This script reads the processed datasets and writes
them under static/data/, which Hugo serves verbatim. No runtime backend, no
DuckDB, no adsb.lol API at request time.

Outputs (under static/data/):
  indicators.json   - homepage indicator cards
  daily.json        - daily time series for the activity charts
  monthly.json      - monthly aggregates
  aircraft.json     - searchable aircraft directory
  events.json       - chronological event feed
  coverage.json     - archive coverage and freshness
  quality.json      - data-quality metrics
  downloads/*.csv   - downloadable datasets for the /data/ page

Usage:
    python3 scripts/processing/export_site_data.py
    python3 scripts/processing/export_site_data.py --static-dir static/data
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import duckdb  # pyright: ignore[reportMissingImports]
from tiering import add_tier_args, is_public_date, resolve_cutoff

ROOT = Path(__file__).resolve().parents[2]
from siteconfig import active_site  # site-scoped derived paths
_SITE = active_site()


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=False) + "\n")


def parquet_to_records(con, path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows = con.execute("SELECT * FROM read_parquet(?)", [str(path)]).fetchall()
    cols = [d[0] for d in con.description]
    return [dict(zip(cols, r, strict=True)) for r in rows]


def build_indicators(daily: list[dict], monthly: list[dict],
                     registry: list[dict], quality: list[dict],
                     coverage: dict | None = None) -> dict:
    """Homepage indicator cards, all from real computed data."""
    total_days = len(daily)
    last_date = daily[-1]["date"] if daily else None
    first_date = daily[0]["date"] if daily else None

    # Coverage must be measured against the days that actually EXIST in the
    # archive, never against a fixed 365. Dividing processed days by the size
    # of the processed window would be circular and would report ~100% however
    # many archive days were missed.
    cov = coverage or {}
    available_days = cov.get("prod_count", cov.get("prod_2026_dates"))
    available_dates = set(cov.get("prod_dates") or [])
    processed = {d["date"] for d in daily if d.get("date")}
    if available_days and available_dates:
        # Count only the overlap: a processed day with no upstream release does
        # not count as coverage, and an available day with no parquet is a gap.
        covered = len(processed & available_dates)
        coverage_pct = round(100.0 * covered / available_days, 1)
        coverage_note = (f"{covered} of {available_days} available archive "
                         f"days processed")
    else:
        available_days = None
        coverage_pct = None
        coverage_note = "archive availability unknown"

    # Cumulative unique aircraft = registry size (one row per aircraft ever seen).
    unique_aircraft = len(registry)
    # Count by OBSERVED ACTIVITY, not by identity (review §2B). A test airframe
    # that was never seen flying a test sortie is not evidence of industrial
    # activity, and an Airbus type on an ordinary airline service is explicitly
    # excluded. Falling back to `category` keeps older registries working.
    def _act(r: dict) -> str | None:
        return r.get("activity") or r.get("category")

    candidates = [r for r in registry
                  if _act(r) in ("candidate_test_flight", "logistics_movement",
                                 "test_candidate", "beluga")]
    beluga = [r for r in registry
              if _act(r) in ("logistics_movement", "beluga")]
    test_candidates = [r for r in registry
                       if _act(r) in ("candidate_test_flight",
                                      "test_candidate")]
    # Industrial activity = seen flying industrial sorties. Ordinary commercial
    # traffic and parked presence are counted separately, never folded in.
    ordinary = [r for r in registry
                if _act(r) == "ordinary_commercial_operation"]
    presence_only = [r for r in registry if _act(r) == "local_presence"]

    # Cumulative movements across the processed window.
    candidate_movements = sum(d.get("airbus_candidates", 0) for d in daily)
    test_movements = sum(d.get("test_flight_candidates", 0) for d in daily)
    beluga_movements = sum(d.get("beluga_movements", 0) for d in daily)
    # new_aircraft is null inside the baseline window (see calculate_metrics);
    # treat null as 0 for the cumulative card.
    new_aircraft = sum(d.get("new_aircraft") or 0 for d in daily)

    q = quality[0] if quality else {}
    return {
        "generated_at": datetime.now(UTC).replace(microsecond=0)
        .isoformat().replace("+00:00", "Z"),
        "reporting_period": {
            "first_date": first_date,
            "last_date": last_date,
            "days_processed": total_days,
            "available_days": available_days,
            "coverage_pct": coverage_pct,
            "coverage_note": coverage_note,
        },
        "cards": [
            {"key": "unique_aircraft", "label": "Unique aircraft observed",
             "value": unique_aircraft,
             "note": "distinct ICAO hex in the processed archive"},
            {"key": "airbus_candidates", "label": "Aircraft with industrial activity",
             "value": len(candidates),
             "note": "seen on candidate test flights or Beluga logistics "
                     "movements — not merely Airbus-built"},
            {"key": "new_aircraft", "label": "Aircraft first observed",
             "value": new_aircraft,
             "note": "first seen in our ADS-B archive, not proof of a "
                     "newly built airframe"},
            {"key": "test_movements", "label": "Candidate test aircraft-days",
             "value": test_movements,
             "note": "ADS-B-derived candidates, not official Airbus statistics"},
            {"key": "beluga_movements", "label": "Beluga aircraft-days in flight",
             "value": beluga_movements,
             "note": "Beluga freighter observations"},
        ],
        "detail": {
            "test_candidate_aircraft": len(test_candidates),
            "beluga_aircraft": len(beluga),
            "candidate_movements": candidate_movements,
            # Kept separate so ordinary traffic can never inflate the
            # industrial figures above.
            "ordinary_commercial_aircraft": len(ordinary),
            "presence_only_aircraft": len(presence_only),
            "coverage_pct": coverage_pct if coverage_pct is not None
            else q.get("coverage_pct", 0),
            "days_processed": total_days,
            "available_days": available_days,
        },
    }


def build_series(daily: list[dict]) -> dict:
    """Daily time series for the charts, plus a 7-day rolling mean."""
    dates = [d["date"] for d in daily]
    series_keys = ("unique_aircraft", "airbus_candidates",
                   "test_flight_candidates", "beluga_movements", "new_aircraft")
    out = {"dates": dates}
    for key in series_keys:
        values = [d.get(key, 0) for d in daily]
        out[key] = values
        # 7-day rolling mean (trailing). null values (the masked new_aircraft
        # baseline window) are skipped; an all-null window stays null.
        rolling = []
        for i in range(len(values)):
            window = [v for v in values[max(0, i - 6):i + 1]
                      if v is not None]
            rolling.append(round(sum(window) / len(window), 2) if window else None)
        out[f"{key}_7d"] = rolling
    return out


def build_aircraft_directory(registry: list[dict],
                             first_flights: dict | None = None) -> dict:
    """Searchable aircraft directory. Sorted by activity, most recent first.

    ``first_flights`` (from enrich_phils.py) adds a trade-press first-flight
    date to matched aircraft: {icao: {date, site, evidence, source}}.
    """
    ff = first_flights or {}
    records = []
    for r in registry:
        records.append({
            "icao": r.get("icao"),
            "registration": r.get("registration"),
            "actype": r.get("actype"),
            "callsigns": r.get("callsigns"),
            "category": r.get("category"),
            # Two independent dimensions (review §2B): identity is what the
            # aircraft IS, activity is what it was SEEN DOING. Exported so the
            # site can avoid inflating industrial counts with ordinary traffic.
            "identity": r.get("identity"),
            "activity": r.get("activity"),
            "confidence": r.get("confidence"),
            "evidence": r.get("evidence"),
            "first_ts": r.get("first_ts"),
            "last_ts": r.get("last_ts"),
            "days_observed": r.get("days_observed"),
            "points": r.get("points"),
            "local_points": r.get("local_points"),
            "min_dist_km": round(r["min_dist_km"], 3)
            if r.get("min_dist_km") is not None else None,
            "max_alt_ft": r.get("max_alt_ft"),
        })
    # Attach the trade-press first-flight date where one is matched, so the
    # aircraft page and the searchable directory can show it. Kept separate
    # from the ADS-B fields: it is external context, not a measurement.
    for rec, src in zip(records, registry, strict=True):
        e = ff.get(rec.get("icao"))
        if e and e.get("source_url") and e.get("msn"):
            rec["first_flight"] = {
                "date": e.get("date"),
                "site": e.get("site"),
                "source": e.get("source"),
                "source_url": e.get("source_url"),
                "msn": e.get("msn"),
            }
    records.sort(key=lambda r: -(r.get("points") or 0))
    return {"count": len(records), "aircraft": records}


def build_events(events: list[dict], limit: int = 500) -> dict:
    """Chronological event feed, newest first, bounded for the browser."""
    events = sorted(events, key=lambda e: (e.get("date") or "",
                                           e.get("timestamp") or 0),
                    reverse=True)
    return {"count": len(events), "shown": min(limit, len(events)),
            "events": events[:limit]}


def build_coverage(inventory: dict | None, cutoff: str | None = None) -> dict:
    """Archive coverage: which days exist upstream and are processed.

    Public tier: inventory dates inside the recent window are withheld too,
    so coverage metadata cannot reveal which recent days exist upstream.
    """
    if not inventory:
        return {"available": False}
    days = inventory.get("days", {})
    visible = {d:v for d,v in days.items() if is_public_date(d,cutoff)}
    prod = [d for d,v in visible.items() if "prod" in v.get("pods",{})]
    date_range = [min(visible),max(visible)] if visible else None
    return {
        "available": True,
        "generated_at": inventory.get("generated_at"),
        "date_range": date_range,
        "total_2026_dates": sum(d.startswith("2026") for d in visible),
        "prod_2026_dates": sum(d.startswith("2026") for d in prod),
        "prod_count": len(prod),
        # The actual available days, so callers can compute coverage against
        # availability instead of against a hard-coded year length.
        "prod_dates": sorted(prod),
        "dates": sorted(visible),
    }


def prune_maps(static: Path, cutoff: str | None) -> None:
    """Keep the static maps tree consistent with the export tier.

    export_trajectories.py writes every day to static/data/maps. The public
    tier removes day files dated >= cutoff and rewrites index.json to list
    only public days, so the build physically cannot ship recent tracks.
    """
    maps_dir = static / "maps"
    if not maps_dir.exists() or cutoff is None:
        return  # subscriber tier: everything stays, index is already full
    index = read_json(maps_dir / "index.json", default={"days": []}) \
        or {"days": []}
    for f in maps_dir.glob("*.geojson"):
        day = f.name[: -len(".geojson")]
        if not is_public_date(day, cutoff):
            f.unlink()
    index["days"] = [d for d in index.get("days", [])
                     if is_public_date(d.get("date"), cutoff)]
    write_json(maps_dir / "index.json", index)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--derived-dir", default=str(_SITE.derived))
    ap.add_argument("--static-dir", default=str(_SITE.static_data))
    ap.add_argument("--inventory", default=str(
        ROOT / "data/manifests/release_inventory.json"))
    add_tier_args(ap)
    args = ap.parse_args()

    cutoff = resolve_cutoff(args)
    derived = Path(args.derived_dir)
    static = Path(args.static_dir)
    con = duckdb.connect()

    daily = parquet_to_records(con, derived / "daily_metrics.parquet")
    monthly = parquet_to_records(con, derived / "monthly_metrics.parquet")
    registry = parquet_to_records(con, derived / "aircraft/registry.parquet")
    events = parquet_to_records(con, derived / "events/events.parquet")
    # Trade-press first-flight dates (enrich_phils.py), optional: the export
    # works without them (no phils run yet) and simply omits the field.
    first_flights = {}
    ff_path = derived / "aircraft" / "first-flights.json"
    if ff_path.exists():
        first_flights = (read_json(ff_path) or {}).get("aircraft", {}) or {}
    quality = parquet_to_records(con, derived / "data_quality.parquet")
    inventory = read_json(Path(args.inventory)) or {}
    for year in {r["date"][:4] for r in daily} - {"2026"}:
        other = read_json(Path(args.inventory).with_name(f"release_inventory-{year}.json")) or {}
        inventory.setdefault("days", {}).update(other.get("days", {}))

    if not daily:
        print("error: no daily metrics; run calculate_metrics.py first",
              file=sys.stderr)
        return 1

    # Defense in depth: the aggregate pass is already cutoff-aware, but
    # re-filter here so a stale derived dir can never leak recent days.
    if cutoff is not None:
        daily = [r for r in daily if is_public_date(r.get("date"), cutoff)]
        events = [e for e in events if is_public_date(e.get("date"), cutoff)]

    meta = {"tier": args.tier, "cutoff": cutoff,
            "generated_at": datetime.now(UTC).replace(microsecond=0)
            .isoformat().replace("+00:00", "Z")}

    def stamped(payload):
        payload["meta"] = meta
        return payload

    # Coverage is built first so the homepage indicators can express the
    # processed share of the days that actually EXIST upstream.
    coverage_payload = build_coverage(inventory, cutoff)

    write_json(static / "indicators.json",
               stamped(build_indicators(daily, monthly, registry, quality,
                                        coverage_payload)))
    write_json(static / "daily.json", stamped(build_series(daily)))
    write_json(static / "monthly.json", stamped({"months": monthly}))
    write_json(static / "aircraft.json",
               stamped(build_aircraft_directory(registry, first_flights)))
    write_json(static / "events.json", stamped(build_events(events)))
    write_json(static / "coverage.json", stamped(coverage_payload))
    write_json(static / "quality.json",
               stamped({"metrics": quality[0] if quality else {}}))
    prune_maps(static, cutoff)

    # Downloadable CSVs for the /data/ page.
    dl = static / "downloads"
    dl.mkdir(parents=True, exist_ok=True)
    for name in ("daily_metrics", "monthly_metrics", "data_quality"):
        src = derived / f"{name}.csv"
        if src.exists():
            (dl / src.name).write_bytes(src.read_bytes())
    reg_csv = derived / "aircraft/registry.csv"
    if reg_csv.exists():
        (dl / "aircraft_registry.csv").write_bytes(reg_csv.read_bytes())
    ev_csv = derived / "events/events.csv"
    if ev_csv.exists():
        (dl / "events.csv").write_bytes(ev_csv.read_bytes())

    print(f"exported site data to {static}")
    print(f"  indicators.json: {len(registry)} aircraft, "
          f"{len(daily)} daily rows")
    print(f"  daily.json: {len(daily)} points")
    print(f"  aircraft.json: {len(registry)} records")
    print(f"  events.json: {min(500, len(events))} of {len(events)} events")
    print("  downloads/: CSV datasets")
    return 0


if __name__ == "__main__":
    sys.exit(main())
