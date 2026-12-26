#!/usr/bin/env python3
"""Export simplified aircraft trajectories as per-day GeoJSON for the map.

Reads the per-day point tier (daily/YYYY-MM-DD.points.parquet), groups points
by aircraft, segments them into flights, simplifies each track, and writes one
GeoJSON per day plus an index. The map loads a single day at a time.

Segmentation: a new flight starts at the readsb new_leg flag or after a gap
longer than GAP_S seconds. Simplification: Douglas-Peucker at TOL_DEG, then a
stride cap of MAX_PTS points. GeoJSON coordinates are [lon, lat].
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from collections import defaultdict
from datetime import UTC, datetime
from itertools import groupby
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
from siteconfig import active_site  # site-scoped derived paths
_SITE = active_site()
GAP_S = 900       # split flights on gaps > 15 min
TOL_DEG = 0.0004  # Douglas-Peucker tolerance (~40 m at Toulouse latitude)
MAX_PTS = 250     # cap points per exported track


def _perp(p, a, b):
    """Distance from point p to the segment a-b (degree space, for simplify)."""
    lat, lon = p
    la1, lo1 = a
    la2, lo2 = b
    dx, dy = lo2 - lo1, la2 - la1
    if dx == 0 and dy == 0:
        return math.hypot(lon - lo1, lat - la1)
    t = max(0.0, min(1.0, ((lon - lo1) * dx + (lat - la1) * dy) / (dx * dx + dy * dy)))
    return math.hypot(lon - (lo1 + t * dx), lat - (la1 + t * dy))


def simplify(pts, tol):
    """Iterative Douglas-Peucker; keeps endpoints and points beyond tol."""
    if len(pts) < 3:
        return pts
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        i, j = stack.pop()
        if j <= i + 1:
            continue
        far, dmax = i, -1.0
        for k in range(i + 1, j):
            d = _perp(pts[k], pts[i], pts[j])
            if d > dmax:
                dmax, far = d, k
        if dmax > tol:
            keep[far] = True
            stack.append((i, far))
            stack.append((far, j))
    return [p for p, k in zip(pts, keep, strict=True) if k]


def stride(pts, n):
    if len(pts) <= n:
        return pts
    step = (len(pts) - 1) / (n - 1)
    return [pts[round(i * step)] for i in range(n)]


def haversine_km(a, b, c, d):
    R = 6371.0088
    p1, p2 = math.radians(a), math.radians(c)
    dp, dl = p2 - p1, math.radians(d - b)
    x = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.asin(min(1.0, math.sqrt(x)))


def ground_tracks(points, start, lat, lon):
    """Retain timed surface fixes within 5 km. Never interpolate a lost signal."""
    tracks = []
    current = []
    for _, fixes in groupby(points, key=lambda p: p["ts_utc"]):
        p = next(fixes)
        t, y, x = p["ts_utc"], p["lat"], p["lon"]
        if (p["on_ground"] is not True or p.get("stale") is not False
                or next(fixes, None) is not None
                or None in (t, y, x) or not start <= t < start + 86400
                or not (-90 <= y <= 90 and -180 <= x <= 180)
                or haversine_km(lat, lon, y, x) > 5):
            current = []
            continue
        if current:
            last_x, last_y, last_t = current[-1]
            dt = t - start - last_t
            if (p["new_leg"] or not 0 < dt <= 60 or
                    haversine_km(y, x, last_y, last_x) * 1000 > 30 + dt * 110):
                current = []
        if not current:
            tracks.append(current)
        current.append([round(x, 6), round(y, 6), t - start])
    # Preserve the endpoints of stops and turns. Thin only redundant nearby fixes.
    for track in tracks:
        if len(track) < 2:
            continue
        kept = [track[0]]
        for x, y, elapsed in track[1:-1]:
            px, py, previous = kept[-1]
            if elapsed - previous >= 15 or haversine_km(y, x, py, px) >= 0.015:
                kept.append([x, y, elapsed])
        yield kept + [track[-1]]


def build_day(con, pf, date, cat):
    cols = ("icao", "registration", "actype", "callsign", "ts_utc",
            "lat", "lon", "on_ground", "new_leg", "stale")
    start = datetime.fromisoformat(date).replace(tzinfo=UTC).timestamp()
    fields = con.read_parquet(str(pf)).columns
    stale = "stale" if "stale" in fields else "false"
    rows = con.execute(
        "SELECT icao, registration, actype, callsign, ts_utc, lat, lon, "
        f"on_ground, new_leg, {stale} FROM read_parquet(?) ORDER BY icao, ts_utc",
        [str(pf)]).fetchall()

    by_ac = defaultdict(list)
    for r in rows:
        by_ac[r[0]].append(dict(zip(cols, r, strict=True)))

    feats = []
    ground = []
    for icao, pts in by_ac.items():
        segs, cur, prev = [], [], None
        for p in pts:
            if cur and (p["new_leg"] or (prev is not None and p["ts_utc"] - prev > GAP_S)):
                segs.append(cur)
                cur = []
            cur.append(p)
            prev = p["ts_utc"]
        if cur:
            segs.append(cur)

        ccat, cconf = cat.get(icao, ("other", "UNKNOWN"))
        paths = list(ground_tracks(pts, start, _SITE.lat, _SITE.lon))
        if paths:
            ground.append({
                "icao": icao, "category": ccat,
                "registration": pts[0]["registration"], "actype": pts[0]["actype"],
                "paths": paths,
            })
        for seg in segs:
            simp = stride(simplify([(p["lat"], p["lon"]) for p in seg], TOL_DEG), MAX_PTS)
            if len(simp) < 2:
                continue
            dist = sum(haversine_km(simp[i][0], simp[i][1], simp[i + 1][0], simp[i + 1][1])
                       for i in range(len(simp) - 1))
            feats.append({
                "type": "Feature",
                "geometry": {"type": "LineString",
                             "coordinates": [[lo, la] for la, lo in simp]},
                "properties": {
                    "icao": icao,
                    "registration": seg[0]["registration"],
                    "actype": seg[0]["actype"],
                    "callsign": seg[0]["callsign"],
                    "category": ccat, "confidence": cconf,
                    "start_ts": seg[0]["ts_utc"], "end_ts": seg[-1]["ts_utc"],
                    "points": len(seg), "distance_km": round(dist, 2),
                    "on_ground": bool(seg[0]["on_ground"]),
                },
            })

    return {"type": "FeatureCollection", "features": feats, "ground": ground}, len(rows)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def reuse_geometry(dest, record, source, cat):
    """Reuse only verified geometry. Labels always come from this tier."""
    if not isinstance(record, dict) or record.get("source") != source:
        return None
    try:
        raw = dest.read_bytes()
        if hashlib.sha256(raw).hexdigest() != record["output"]:
            return None
        doc = json.loads(raw)
        for feature in doc["features"]:
            props = feature["properties"]
            props["category"], props["confidence"] = cat.get(props["icao"], ("other", "UNKNOWN"))
        for track in doc["ground"]:
            track["category"] = cat.get(track["icao"], ("other", "UNKNOWN"))[0]
        return doc, int(record["points"])
    except (OSError, KeyError, TypeError, ValueError):
        return None


def main():
    # Lazy import: duckdb is only needed to read the point tier; keeping it out
    # of module scope lets the pure helpers be unit-tested without duckdb present.
    import duckdb  # pyright: ignore[reportMissingImports]
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--reuse", action="store_true", help="reuse verified historical map geometry")
    ap.add_argument("--daily-dir", default=str(_SITE.derived / "daily"))
    ap.add_argument("--registry", default=str(_SITE.derived / "aircraft" / "registry.parquet"))
    ap.add_argument("--out-dir", default=str(_SITE.static_data / "maps"))
    from tiering import add_tier_args, resolve_cutoff
    args = add_tier_args(ap).parse_args()
    cutoff = resolve_cutoff(args)

    daily, out = Path(args.daily_dir), Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()

    cat = {}
    reg = Path(args.registry)
    if reg.exists():
        for icao, c, conf in con.execute(
                "SELECT icao, category, confidence FROM read_parquet(?)",
                [str(reg)]).fetchall():
            cat[icao] = (c, conf)

    point_files = sorted(daily.glob("*.points.parquet"))
    point_files = [p for p in point_files if not cutoff or p.name[:10] < cutoff]
    visible = {p.name[:10] for p in point_files}
    for stale in out.glob("????-??-??.geojson"):
        if stale.stem not in visible:
            stale.unlink()
    if not point_files:
        print("no point-tier files; run ingest first", file=sys.stderr)
        return 1

    index = {"generated_by": "export_trajectories.py", "days": []}
    total_pts = total_trk = 0

    manifest = _SITE.manifests / "trajectory-cache.json"
    previous = {}
    version = []
    records = {}
    reused = 0
    if args.reuse:
        try:
            saved = json.loads(manifest.read_text())
            if isinstance(saved, dict):
                previous = saved
        except (OSError, ValueError):
            pass
        version = [digest(Path(__file__)), _SITE.id, _SITE.lat, _SITE.lon, duckdb.__version__]

    for pf in point_files:
        date = pf.name[: -len(".points.parquet")]
        dest = out / f"{date}.geojson"
        cached = None
        source = []
        if args.reuse:
            source = [*version, date, digest(pf)]
            cached = reuse_geometry(dest, previous.get(date), source, cat)
        if cached is None:
            doc, count = build_day(con, pf, date, cat)
        else:
            doc, count = cached
            reused += 1
        feats = doc["features"]
        raw = json.dumps(doc, separators=(",", ":")).encode()
        checksum = hashlib.sha256(raw).hexdigest()
        if cached is None or checksum != previous[date]["output"]:
            dest.write_bytes(raw)
        if args.reuse:
            records[date] = {"source": source, "output": checksum, "points": count}
        size = dest.stat().st_size
        index["days"].append({"date": date, "tracks": len(feats), "bytes": size})
        total_pts += count
        total_trk += len(feats)
        print(f"{date}: {count:>7} pts -> {len(feats):>5} tracks ({size // 1024} KiB)")

    if args.reuse:
        manifest.parent.mkdir(parents=True, exist_ok=True)
        tmp = manifest.with_suffix(".tmp")
        tmp.write_text(json.dumps(records))
        tmp.replace(manifest)
        print(f"Reused geometry for {reused}/{len(point_files)} days")
    (out / "index.json").write_text(json.dumps(index, indent=2))
    print(f"\n{len(index['days'])} day files: {total_pts} pts -> {total_trk} tracks "
          f"-> {out}/index.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
