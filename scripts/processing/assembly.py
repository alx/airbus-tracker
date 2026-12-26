"""Experimental, manufacturer-neutral observations. Never mutate the Airbus tiers."""
import argparse
import json
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = json.loads((ROOT / "config/assembly.json").read_text())
AIRPORTS = REGISTRY["airports"]


def programmes(site, day=None):
    return {code: (maker, family)
            for maker, families in site["lines"].items()
            for family in families
            if day is None or day.isoformat() >= site.get("since", {}).get(family, "")
            for code in REGISTRY["types"][family]}


def snapshot(site, data):
    """Count fresh direct ADS-B positions, excluding towers and ground vehicles."""
    if data.get("msg") != "No error":
        raise ValueError(data.get("msg"))
    ground = low = 0
    for ac in data["ac"]:
        if (ac.get("type") != "adsb_icao" or ac.get("seen_pos", 999) > 30
                or str(ac.get("category")).startswith("C")
                or ac.get("t") in ("TWR", "GRND") or ac.get("dst") is None):
            continue
        alt = ac.get("alt_baro")
        if alt == "ground" and ac["dst"] <= 2:
            ground += 1
        elif (isinstance(alt, (int, float)) and ac["dst"] <= 5
              and -300 <= alt - site["elevation_ft"] <= 1500):
            low += 1
    stamp = datetime.fromtimestamp(data["now"] / 1000, timezone.utc)
    return dict(utc=stamp.isoformat(), ground=ground, low=low)


def probe(codes):
    for i, code in enumerate(codes):
        site = AIRPORTS[code]
        if i:
            time.sleep(8)
        url = f"https://api.adsb.lol/v2/point/{site['lat']}/{site['lon']}/5"
        with urlopen(url, timeout=30) as response:
            print(json.dumps(dict(airport=code, **snapshot(site, json.load(response)))), flush=True)


def selection(phase, airports):
    if phase:
        return REGISTRY["phases"][phase]
    return dict.fromkeys(airports or AIRPORTS)


def audit(site, points, day=None):
    """One UTC day. Count distinct addresses with a local ground-to-climb sequence."""
    import polars as pl

    types = programmes(site, day)
    grounded, low, climbs, matches = {}, set(), set(), set()
    rows = points.filter((pl.col("source") == "adsb_icao") & ~pl.col("stale")
                         & (pl.col("dist_km") <= 9.26)
                         & ~pl.col("actype").fill_null("").is_in(["TWR", "GRND"]))
    for p in rows.sort("ts_utc").iter_rows(named=True):
        addr, t = p["icao"], p["ts_utc"]
        if p["on_ground"]:
            if p["dist_km"] <= 3.704:
                grounded[addr] = t
            continue
        if p["alt_ft"] is None:
            continue
        height = p["alt_ft"] - site["elevation_ft"]
        if -300 <= height <= 1500:
            low.add(addr)
            if (addr in grounded and 0 < t - grounded[addr] <= 120
                    and (p["gs_kt"] or 0) >= 70 and (p["vrate_fpm"] or 0) >= 300):
                climbs.add(addr)
                if p["actype"] in types:
                    matches.add((addr, *types[p["actype"]]))
    return dict(ground=len(grounded), low=len(low), departures=len(climbs),
                type_matches=[dict(hex=h, manufacturer=m, programme=f)
                              for h, m, f in sorted(matches)])


def archive(code, day):
    import polars as pl
    import ingest_day
    import siteconfig

    ds = day.isoformat()
    site = AIRPORTS[code]
    # Prefer existing points. Parse retained raw data only into isolated storage.
    for sid in siteconfig.site_ids():
        current = siteconfig.load_site(sid)
        path = current.derived / "daily" / f"{ds}.points.parquet"
        if current.icao == code and path.exists():
            return audit(site, pl.read_parquet(path), day)
    target = SimpleNamespace(id=code, icao=code, lat=site["lat"], lon=site["lon"],
                             radius_km=10, derived=ROOT / "data/assembly" / code)
    path = target.derived / "daily" / f"{ds}.points.parquet"
    if not path.exists():
        result = ingest_day._parse_site(ds, ROOT, target,
                                        SimpleNamespace(force=True, airport_match_km=8),
                                        lambda msg: print(msg, file=sys.stderr))
        if result["status"] != "ok":
            raise RuntimeError(result)
    return audit(site, pl.read_parquet(path), day)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--probe", action="store_true")
    mode.add_argument("--date", type=date.fromisoformat)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--phase", choices=sorted(REGISTRY["phases"]))
    scope.add_argument("--airport", action="append", choices=sorted(AIRPORTS))
    args = parser.parse_args()
    codes = selection(args.phase, args.airport)
    if args.probe:
        probe(codes)
    else:
        for code, maker in codes.items():
            row = archive(code, args.date)
            if maker:
                row["type_matches"] = [x for x in row["type_matches"] if x["manufacturer"] == maker]
            print(json.dumps(dict(airport=code, date=str(args.date), phase=args.phase,
                                  manufacturer=maker, **row)), flush=True)
