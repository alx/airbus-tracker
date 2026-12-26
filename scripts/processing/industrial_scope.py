"""Select industrial aircraft-days before retention or aggregation."""
import argparse
import fcntl
import json
import os
import tempfile
from functools import lru_cache
from pathlib import Path

import polars as pl
import yaml

import siteconfig

ROOT = Path(__file__).resolve().parents[2]
RULES = ROOT / "config/classification_rules.yaml"
SCOPE = "industrial_v1"


@lru_cache
def patterns():
    rules = yaml.safe_load(RULES.read_text())
    def strong(key):
        return tuple(r["pattern"] for r in rules[key] if r["signal"] == "strong")
    return (strong("registrations"), strong("callsigns"),
            {r["code"] for r in rules["beluga"]["types"]})


def label_files():
    return [ROOT / "data/reference/phils/deliveries.json",
            *sorted((ROOT / "data/assembly/labels").glob("*.json"))]


@lru_cache
def dated_registrations():
    """Exact, serial-numbered events only. Do not follow a customer into service."""
    aliases = {sid: siteconfig.load_site(sid).icao for sid in siteconfig.site_ids()}
    events = set()
    for path in label_files():
        if not path.exists():
            continue
        doc = json.loads(path.read_text())
        for key in ("first_flights", "deliveries"):
            for row in doc.get(key, []):
                site = row.get("site")
                reg = row.get("test_registration") if key == "first_flights" else None
                reg = reg or row.get("registration")
                if site and row.get("msn") and reg and "*" not in reg:
                    events.add((aliases.get(site, site), row["date"], reg))
    return events


def select(daily, points, code):
    """Use the day's evidence only. Type alone qualifies dedicated transports."""
    regs, calls, transports = patterns()
    keep = set()
    events = dated_registrations()
    # Additional site-specific candidate signals, never type-only matches.
    if code == "EDHI":
        regs += ("D-AV", "D-AU", "D-AX")
    if code == "SBSJ":
        regs += ("PT-X", "PR-X")
        calls += ("EMB",)
    if code in ("KRNT", "KPAE", "KCHS"):
        calls += ("BOE",)
    if code == "LFBO":
        calls += ("EVX",)

    def matches(value, prefixes):
        return (value or "").strip().upper().startswith(prefixes)

    for row in daily.iter_rows(named=True):
        if (row["actype"] in transports or matches(row["registration"], regs)
                or matches(row.get("callsign"), calls)
                or any(matches(cs, calls) for cs in (row.get("callsigns") or "").split("|"))
                or (code, row["date"], row["registration"]) in events):
            keep.add(row["icao"])
    # The daily summary stores only the first callsign. A later test sortie
    # must keep the associated taxi/ground fixes even if their callsign is blank.
    if points is not None:
        for addr, cs in points.select("icao", "callsign").unique().iter_rows():
            if matches(cs, calls):
                keep.add(addr)
    ids = list(keep)

    def subset(frame):
        return frame.filter(pl.col("icao").is_in(ids))
    return subset(daily), subset(points) if points is not None else None


def filter_pair(pair, dest, code):
    daily, points = pair
    frame = pl.read_parquet(daily)
    if frame.height and set(frame["date"]) != {daily.stem}:
        raise ValueError(f"wrong date in {daily}")
    fixes = pl.read_parquet(points) if points.exists() else None
    if fixes is not None and bool(frame.height) != bool(fixes.height):
        raise ValueError(f"inconsistent tiers for {daily}")
    # Preserve the source's coverage even when there were no industrial flights.
    full = "boundaries" in frame.columns and frame.height and "unavailable" not in frame["boundaries"]
    summary = "dep_airport" in frame.columns and any(
        frame[c].count() for c in ("dep_airport", "arr_airport") if c in frame.columns)
    coverage = "full" if full else "summary" if summary and "boundaries" not in frame.columns else "unavailable"
    kept, tracks = select(frame, fixes, code)
    if tracks is not None:
        if set(kept["icao"]) != set(tracks["icao"]):
            raise ValueError(f"unpaired industrial data for {daily}")
        # Propagate late callsigns into the leg classifier on older archives.
        if "callsigns" not in kept.columns:
            calls = tracks.group_by("icao").agg(
                pl.col("callsign").cast(pl.String).drop_nulls().unique().sort().str.join("|").alias("callsigns"))
            kept = kept.join(calls, on="icao", how="left", maintain_order="left")
        tracks.write_parquet(dest[1])
    if frame.height and not kept.height:
        kept = kept.with_columns(pl.lit(True).alias("scope_zero"))
    kept.with_columns(pl.lit(True).alias(SCOPE),
                      pl.lit(True).alias("scope_coverage_" + coverage)).write_parquet(dest[0])


def stamp(paths):
    return [[s.st_ino, s.st_size, s.st_mtime_ns] for p in paths
            if p.exists() for s in [p.stat()]]


def prepare(site):
    """Project legacy inputs once. New filtered files share blocks via hard links."""
    view = site.derived / "industrial-daily"
    view.mkdir(parents=True, exist_ok=True)
    state = view / "inputs.json"
    old = json.loads(state.read_text()) if state.exists() else {}
    records = {}
    visible = set()
    # Only invalidate affected days when a dated label is added to a feed.
    events = {}
    for code, ds, reg in sorted(dated_registrations()):
        if code == site.icao:
            events.setdefault(ds, []).append(reg)
    with tempfile.TemporaryDirectory(dir=view) as tmp:
        for daily in sorted(site.daily.glob("????-??-??.parquet")):
            pair = daily, daily.with_suffix(".points.parquet")
            output = tuple(view / p.name for p in pair)
            visible.update(p.name for p in pair if p.exists())
            key = [stamp([*pair, RULES, Path(__file__)]), events.get(daily.stem, [])]
            if old.get(daily.stem) != [key, stamp(output)]:
                staged = tuple(Path(tmp) / p.name for p in pair)
                if SCOPE in pl.read_parquet_schema(daily):
                    for src, dst in zip(pair, staged):
                        if src.exists():
                            os.link(src, dst)
                else:
                    filter_pair(pair, staged, site.icao)
                for src, dst in zip(staged, output):
                    if src.exists():
                        src.replace(dst)
            records[daily.stem] = [key, stamp(output)]
        for p in view.glob("*.parquet"):
            if p.name not in visible:
                p.unlink()
        new = Path(tmp) / state.name
        new.write_text(json.dumps(records))
        new.replace(state)


def compact(apply):
    """Only modify verified pairs. Keep source signatures and re-audit retained rows."""
    import fleet_sync as fleet
    total = 0
    fleet.MANIFESTS.mkdir(parents=True, exist_ok=True)
    with (fleet.MANIFESTS / "backfill.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for code, (folder, _) in fleet.targets().items():
            for daily in sorted(folder.glob("????-??-??.parquet")):
                ds = daily.stem
                pair = fleet.paths(folder, ds)
                record = fleet.marker(code, ds)
                if not record.exists() or not pair[1].exists():
                    continue
                status = json.loads(record.read_text())
                if status.get("sizes") != [p.stat().st_size for p in pair]:
                    continue
                if SCOPE in pl.read_parquet_schema(daily):
                    continue
                with tempfile.TemporaryDirectory(dir=folder) as tmp:
                    staged = fleet.paths(Path(tmp), ds)
                    filter_pair(pair, staged, code)
                    stats = fleet.validate(staged, code, ds)
                    sizes = [p.stat().st_size for p in staged]
                    total += sum(status["sizes"]) - sum(sizes)
                    if apply:
                        for src, dst in zip(reversed(staged), reversed(pair)):
                            src.replace(dst)
                        fleet.write(record, dict(status, sizes=sizes, scope=SCOPE, **stats))
            print(code, "cumulative logical bytes saved" if apply else "potential bytes saved", total, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if args.prepare:
        prepare(siteconfig.active_site())
    else:
        compact(args.apply)
