"""Offline LFBO ground coverage and experimental zone visits. No publication."""

import argparse
import itertools
import json
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from math import floor, isfinite
from pathlib import Path
from statistics import median

import polars as pl
from tiering import add_tier_args, resolve_cutoff

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = ROOT / "config/geofences/toulouse.geojson"
FIELDS = ["icao", "ts_utc", "lat", "lon", "on_ground"]
MAX_GAP = 120


def cross(a, b, p):
    return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])


def zones_for(registry, day):
    """Only convex, counterclockwise, single-ring polygons are supported."""
    if registry["scope"] != "audit_only" or not registry["version"]:
        raise ValueError("Expected versioned audit registry")
    zones = {}
    for feature in registry["features"]:
        props = feature["properties"]
        if (
            not props["enabled"]
            or day < props["valid_from"]
            or (props["valid_until"] and day > props["valid_until"])
        ):
            continue
        key = props["zone_id"]
        shape = feature["geometry"]
        if (
            key in zones
            or props["site_id"] != "toulouse"
            or not props["source_urls"]
            or shape["type"] != "Polygon"
            or len(shape["coordinates"]) != 1
            or props["minimum_dwell_seconds"] <= 0
        ):
            raise ValueError(f"Invalid or duplicate zone: {key}")
        ring = shape["coordinates"][0]
        edges = list(itertools.pairwise(ring))
        if (
            len(ring) < 4
            or ring[0] != ring[-1]
            or any(not (1.25 < x < 1.46 and 43.55 < y < 43.72) for x, y in ring)
            or len(set(map(tuple, ring[:-1]))) != len(edges)
            or any(
                cross(a, b, p) <= 0
                for a, b in edges
                for p in ring[:-1]
                if p != a and p != b
            )
        ):
            raise ValueError(f"Invalid LFBO polygon: {key}")
        zones[key] = (edges, props["minimum_dwell_seconds"])
    return zones


def locate(zones, point):
    # Discard shared boundaries and overlaps instead of assigning by file order.
    hits = [
        k
        for k, (edges, _) in zones.items()
        if all(cross(a, b, point) > 1e-14 for a, b in edges)
    ]
    return hits[0] if len(hits) == 1 else None


def audit_day(path, day, zones, grid):
    report = {"date": day, "status": "missing"}
    if not path.exists():
        return report
    schema = pl.read_parquet_schema(path)
    report["fields"] = sorted(schema)
    if not set(FIELDS) <= set(schema):
        report["status"] = "missing_fields"
        return report
    optional = [k for k in ("stale", "actype") if k in schema]
    df = pl.read_parquet(path, columns=FIELDS + optional)
    start = datetime.fromisoformat(day).replace(tzinfo=UTC).timestamp()
    df = df.filter((pl.col("ts_utc") >= start) & (pl.col("ts_utc") < start + 86400))
    if df.is_empty():
        report["status"] = "empty"
        return report
    if "stale" not in schema:
        df = df.with_columns(pl.lit(False).alias("stale"))
    if "actype" not in schema:
        df = df.with_columns(pl.lit(None).alias("actype"))
    df = df.select(*FIELDS, "stale", "actype")
    unique = df.unique()
    # Ambiguous fixes at the same timestamp interrupt a visit.
    ordered = unique.with_columns(pl.len().over("icao", "ts_utc").alias("n")).sort(
        "icao", "ts_utc"
    )
    visits = []
    hours = Counter()
    by_type = Counter()
    addresses = Counter()
    samples = Counter()
    gaps = []
    previous = None
    current = None
    rejected = 0
    for key, t, lat, lon, ground, stale, actype, n in ordered.iter_rows():
        if (
            not key
            or n != 1
            or ground is not True
            or stale is not False
            or lat is None
            or lon is None
            or not isfinite(lat)
            or not isfinite(lon)
            or not (1.30 < lon < 1.43 and 43.59 < lat < 43.68)
        ):
            previous = current = None
            rejected += int(ground is True)
            continue
        addresses[key] += 1
        hours[int((t - start) // 3600)] += 1
        by_type[actype or "unknown"] += 1
        grid[floor((lon - 1.36) * 807), floor((lat - 43.63) * 1111)] += 1
        zone = locate(zones, (lon, lat))
        if zone:
            samples[zone] += 1
        if previous and previous[0] == key:
            gaps.append(t - previous[1])
        if (
            zone
            and current
            and current["zone"] == zone
            and current["icao"] == key
            and t - current["last"] <= MAX_GAP
        ):
            current["max_gap"] = max(current["max_gap"], t - current["last"])
            current["last"] = t
            current["fixes"] += 1
            current["span_seconds"] = t - current["first"]
            if current["span_seconds"] >= zones[zone][1] and not current["qualified"]:
                current["qualified"] = True
                visits.append(current)
        else:
            current = (
                {
                    "zone": zone,
                    "icao": key,
                    "first": t,
                    "last": t,
                    "max_gap": 0,
                    "fixes": 1,
                    "qualified": False,
                }
                if zone
                else None
            )
        previous = (key, t)
    return {
        **report,
        "status": "observed" if addresses else "no_usable_ground",
        "points": df.height,
        "duplicates": df.height - unique.height,
        "rejected_ground": rejected,
        "ground_fixes": sum(hours.values()),
        "ground_addresses": len(addresses),
        "fixes_by_address": dict(addresses),
        "hour_utc": dict(hours),
        "type_fixes": dict(by_type),
        "median_gap_s": median(gaps) if gaps else None,
        "long_gaps": sum(g > MAX_GAP for g in gaps),
        "zone_fixes": {k: samples[k] for k in zones},
        "visits": visits,
    }


def audit(folder, registry, start, end, cutoff=None):
    if start > end:
        raise ValueError("Start after end")
    grid = Counter()
    reports = []
    while start <= end and (not cutoff or start.isoformat() < cutoff):
        day = start.isoformat()
        reports.append(
            audit_day(
                folder / f"{day}.points.parquet", day, zones_for(registry, day), grid
            )
        )
        start += timedelta(days=1)
    return {
        "version": registry["version"],
        "scope": "audit_only",
        "cutoff": cutoff,
        "coverage": dict(Counter(d["status"] for d in reports)),
        "days": reports,
        "density": {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {"fixes": count},
                    "geometry": {
                        "type": "Point",
                        "coordinates": [
                            1.36 + (x + 0.5) / 807,
                            43.63 + (y + 0.5) / 1111,
                        ],
                    },
                }
                for (x, y), count in sorted(grid.items())
            ],
        },
    }


if __name__ == "__main__":
    parser = add_tier_args(argparse.ArgumentParser(description=__doc__))
    parser.add_argument("--daily-dir", type=Path, default=ROOT / "data/derived/daily")
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    parser.set_defaults(tier="public")
    args = parser.parse_args()
    print(
        json.dumps(
            audit(
                args.daily_dir,
                json.loads(REGISTRY.read_text()),
                args.start,
                args.end,
                resolve_cutoff(args),
            ),
            sort_keys=True,
            allow_nan=False,
        )
    )
