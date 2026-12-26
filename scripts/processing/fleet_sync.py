"""Airframe Flow archive queue. Plan by default. One global download per UTC day."""
import argparse
import fcntl
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import polars as pl

import assembly
import ingest_day
import industrial_scope
import siteconfig

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"
STORE = DATA / "assembly"
MANIFESTS = DATA / "manifests"


def write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, indent=2, sort_keys=True) + "\n")
    tmp.replace(path)


def disabled():
    """Airports removed from the refill queue until a usable source exists."""
    return {code for code, spec in assembly.AIRPORTS.items()
            if spec.get("refill") is False}


def targets():
    active = {s.icao: s for s in map(siteconfig.load_site, siteconfig.site_ids())}
    result = {}
    for code, spec in assembly.AIRPORTS.items():
        if spec.get("refill") is False:
            continue
        s = active.get(code)
        if s and (s.lat, s.lon) != (spec["lat"], spec["lon"]):
            raise ValueError(f"{code}: conflicting centres")
        result[code] = (s.daily, s.radius_km) if s else (STORE / code / "daily", 30)
    if active.keys() - result.keys():
        raise ValueError("Missing active airport in config/assembly.json")
    return result


def inventory_name(year):
    return "release_inventory" + ("" if year == 2026 else f"-{year}") + ".json"


def inventory(start, end):
    releases = {}
    for year in range(start.year, end.year + 1):
        path = MANIFESTS / inventory_name(year)
        if not path.exists() and year == end.year and end.month == 1 and end.day < 15 and year > 2026:
            continue
        for ds, row in json.loads(path.read_text())["days"].items():
            if (ds.startswith(f"{year}-") and start <= date.fromisoformat(ds) <= end
                    and "prod" in row["pods"]):
                releases[ds] = row
    return releases


def paths(folder, ds):
    return folder / f"{ds}.parquet", folder / f"{ds}.points.parquet"


def signature(code, radius, row):
    body = [1, assembly.AIRPORTS[code], assembly.REGISTRY["types"], radius,
            row["preferred_pod"], row["pods"][row["preferred_pod"]]]
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def marker(code, ds):
    return STORE / "checks" / code / f"{ds}.json"


def pending(ds, row, sites):
    missing = []
    for code, (folder, radius) in sites.items():
        try:
            status = json.loads(marker(code, ds).read_text())
            if (status["signature"] == signature(code, radius, row)
                    and status["sizes"] == [p.stat().st_size for p in paths(folder, ds)]
                    and min(status["sizes"]) > 0):
                continue
        except (OSError, ValueError, KeyError, TypeError):
            pass
        missing.append(code)
    return missing


def queue(releases, sites, daily, today):
    jobs, backlog = [], []
    for ds in sorted(releases, reverse=True):
        row = releases[ds]
        codes = pending(ds, row, sites)
        if not codes:
            continue
        # Always service a new or repaired date before the initial history.
        recent = str(today - timedelta(days=7))
        published = row["pods"]["prod"].get("published_at") or ""
        priority = (ds >= recent or published[:10] >= recent or
                    any(marker(c, ds).exists() or
                        (not folder.is_relative_to(STORE) and
                         not all(p.is_file() for p in paths(folder, ds)))
                        for c, (folder, _) in sites.items() if c in codes))
        (jobs if priority else backlog).append((ds, codes))
    return jobs + (backlog[:1] if daily else backlog)


def download(tmp, ds, row):
    name = inventory_name(int(ds[:4]))
    write(tmp / "manifests" / name, {"days": {ds: row}})
    subprocess.run([sys.executable, ROOT / "scripts/adsblol/download_archive.py",
                    "--out", tmp, "--date", ds, "--extract"], check=True)
    report = json.loads((tmp / "manifests/downloads" / f"{ds}.json").read_text())
    # The archive ships ~51 non-trace members (outside traces/ and acas/), which
    # extraction rejects by design; only a non-ready manifest or an empty trace
    # set means the day is incomplete.
    if report.get("status") != "ready" or not report.get("extract", {}).get("files"):
        raise RuntimeError(f"{ds}: incomplete extraction")
    return tmp / "raw/adsblol" / ds[:4] / ds / "extracted"


def parse(parser, raw, stage, code, radius, ds):
    spec = assembly.AIRPORTS[code]
    daily, points = paths(stage, ds)
    cmd = [parser, "--in", raw, "--out", points, "--daily-out", daily, "--date", ds,
           "--lat", str(spec["lat"]), "--lon", str(spec["lon"]), "--radius-km", str(radius)]
    airports = DATA / "reference/airports.json"
    if airports.exists():
        cmd.extend(["--airports", airports, "--airport-match-km", "8"])
    proc = subprocess.run(cmd, check=True, capture_output=True, text=True)
    if not json.loads(proc.stdout)["points_total"] or "warning: cannot read" in proc.stderr:
        raise RuntimeError(f"{ds} {code}: invalid source traces")
    return daily, points


def validate(pair, code, ds):
    daily, points = map(pl.read_parquet, pair)
    if not {"date", "icao", "actype", "registration"} <= set(daily.columns):
        raise ValueError("missing daily columns")
    if daily.height and set(daily["date"]) != {ds}:
        raise ValueError("wrong daily date")
    if bool(daily.height) != bool(points.height):
        raise ValueError("inconsistent point and daily tiers")
    if not {"registration", "callsign", "lat", "lon"} <= set(points.columns):
        raise ValueError("missing point columns")
    stats: dict[str, Any] = assembly.audit(
        assembly.AIRPORTS[code], points, date.fromisoformat(ds))
    # Attach the observed registration only to a qualifying departure.
    registrations = dict(zip(daily["icao"], daily["registration"]))
    for match in stats["type_matches"]:
        match["registration"] = registrations.get(match["hex"])
    return dict(stats, rows=points.height, aircraft=daily.height)


def check_space(ds, row):
    source = row["pods"][row["preferred_pod"]]
    need = max(int(os.getenv("MIN_FREE_GB", "10")) * 2**30, 2 * source["total_bytes"] + 2**31)
    if shutil.disk_usage(DATA).free < need:
        raise RuntimeError(f"{ds}: insufficient disk, need {need} bytes")
    return need


def process(ds, row, codes, sites, parser, workers=1):
    check_space(ds, row)

    def checkpoint(code, stats, adopted):
        folder, radius = sites[code]
        write(marker(code, ds), dict(signature=signature(code, radius, row), date=ds, airport=code,
                                     sizes=[p.stat().st_size for p in paths(folder, ds)], adopted=adopted,
                                     pod=row["preferred_pod"], anomaly=row.get("anomaly"), **stats))
        print(ds, code, stats["rows"], "points", flush=True)

    missing = []
    for code in codes:
        folder, _ = sites[code]
        pair = paths(folder, ds)
        # Only adopt existing legacy tiers after decoding both files.
        if (not marker(code, ds).exists() and not folder.is_relative_to(STORE)
                and all(p.is_file() for p in pair)):
            try:
                stats = validate(pair, code, ds)
            except (ValueError, OSError, pl.exceptions.PolarsError):
                pass
            else:
                checkpoint(code, stats, True)
                continue
        missing.append(code)
    if not missing:
        return

    with tempfile.TemporaryDirectory(dir=STORE, prefix=f"stage-{ds}-") as work:
        tmp = Path(work)
        raw = download(tmp, ds, row)

        def parse_airport(code):
            stage = tmp / code
            stage.mkdir()
            return parse(parser, raw, stage, code, sites[code][1], ds)

        # Only parser subprocesses overlap. Keep Polars validation and commits
        # serial to bound peak memory. Drain successful siblings on failure.
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for i in range(0, len(missing), workers):
                batch = {pool.submit(parse_airport, c): c for c in missing[i:i + workers]}
                error = None
                for future in as_completed(batch):
                    code = batch[future]
                    folder, _ = sites[code]
                    try:
                        staged = future.result()
                        # Reduce both temporary files before promoting either.
                        industrial_scope.filter_pair(staged, staged, code)
                        stats = validate(staged, code, ds)
                        stats["scope"] = industrial_scope.SCOPE
                    except Exception as exc:
                        error = exc
                        continue
                    folder.mkdir(parents=True, exist_ok=True)
                    for src, dst in zip(reversed(staged), reversed(paths(folder, ds))):
                        src.replace(dst)
                    checkpoint(code, stats, False)
                if error is not None:
                    raise error


def window_open(now, samples):
    # UTC timer schedule. Reserve eight minutes before and two after each fire.
    fires = [now.replace(hour=h, minute=0, second=0, microsecond=0) for h in (5, 13)]
    if any(0 <= (now - fire).total_seconds() < 120 for fire in fires):
        return False
    upcoming = next((f for f in fires if f > now), fires[0] + timedelta(days=1))
    estimate = 27 * 60
    if samples:
        p90 = sorted(samples)[math.ceil(0.9 * len(samples)) - 1]
        estimate = max(estimate if len(samples) < 3 else 15 * 60, p90)
    return (upcoming - now).total_seconds() >= estimate + 8 * 60


def run_loop(args):
    samples = []
    while True:
        now = datetime.now(timezone.utc)
        if not window_open(now, samples) or subprocess.run(
                ["pgrep", "-f", r"daily_update\.sh"], check=False).returncode != 1:
            time.sleep(60)
            continue
        started = time.monotonic()
        try:
            with ExitStack() as stack:
                remaining = run_once(args, now.date(), stack)
        except SystemExit as exc:
            if exc.code != 3:
                raise
            time.sleep(30)
            continue
        elapsed = time.monotonic() - started
        print(now.isoformat(), f"day elapsed={elapsed:.1f}s remaining={remaining}", flush=True)
        if not remaining:
            return
        samples = (samples + [elapsed])[-20:]


def main():
    today = datetime.now(timezone.utc).date()
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--from", dest="start", type=date.fromisoformat, default=date(2026, 1, 1))
    ap.add_argument("--to", dest="end", type=date.fromisoformat, default=today-timedelta(days=1))
    ap.add_argument("--limit", type=int)
    ap.add_argument("--daily", action="store_true")
    ap.add_argument("--workers", type=int, choices=range(1, 5), default=1)
    ap.add_argument("--loop", action="store_true", help="run one date per lock between daily updates")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--preflight", action="store_true")
    mode.add_argument("--verify", action="store_true")
    args = ap.parse_args()
    if args.start > args.end or args.end >= today or (args.limit is not None and args.limit < 1):
        ap.error("choose completed UTC dates and a positive limit")
    if args.daily:
        args.start = date(max(today.year-1, 2026), 1, 1)
    if args.loop:
        if not args.apply or args.daily or args.limit is not None:
            ap.error("--loop requires --apply without --daily or --limit")
        args.limit = 1
        run_loop(args)
        return
    with ExitStack() as stack:
        run_once(args, today, stack)


def run_once(args, today, stack):
    sites = targets()
    if args.apply or args.preflight:
        STORE.mkdir(parents=True, exist_ok=True)
        lock = stack.enter_context((MANIFESTS / "backfill.lock").open("a"))
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            # Another fleet run holds the lock. Exit 3 so the daily publisher
            # skips quietly and retries on the next fire (same as the legacy
            # backfill race guard) instead of crashing.
            print("busy: another backfill holds data/manifests/backfill.lock")
            raise SystemExit(3)
    releases = inventory(args.start, args.end)
    if not releases:
        raise SystemExit("No eligible production releases in range")
    jobs = queue(releases, sites, args.daily and not args.verify, today)
    selected = jobs[:args.limit]
    print(f"{len(sites)} airports, {len(releases)} releases, {len(jobs)} queued, {len(selected)} selected")
    for ds, codes in selected:
        print(ds, *codes)
    if args.verify:
        if jobs:
            raise SystemExit("INCOMPLETE: missing airport-days")
        print("COMPLETE: all eligible releases accounted for")
        return
    if args.preflight:
        phase_codes = {code for phase in assembly.REGISTRY["phases"].values() for code in phase}
        if (not phase_codes <= (sites.keys() | disabled())
                or set(assembly.REGISTRY["phases"]) != set("123456")):
            raise SystemExit("Incomplete phase configuration")
        for ds, row in releases.items():
            source = row["pods"][row["preferred_pod"]]
            if not source["assets"] or not source["total_bytes"]:
                raise SystemExit(f"{ds}: empty release")
            check_space(ds, row)
        parser = ingest_day._parser_path(ROOT, print)
        if not os.access(parser, os.X_OK):
            raise SystemExit("Missing executable parser")
        print("READY_FOR_REINGEST" if jobs else "ALREADY_COMPLETE")
        return
    if not args.apply:
        return
    if selected:
        parser = ingest_day._parser_path(ROOT, print)
        for ds, codes in selected:
            process(ds, releases[ds], codes, sites, parser, args.workers)
            if pending(ds, releases[ds], sites):
                raise RuntimeError(f"{ds}: incomplete after parse")
    outstanding = {ds: gaps for ds, row in releases.items() if (gaps := pending(ds, row, sites))}
    write(STORE / "sync.json", dict(start=str(args.start), end=str(args.end), airports=list(sites),
                                    releases=len(releases), outstanding=outstanding))
    print("Remaining release dates:", len(outstanding))
    # The scheduled publisher refreshes reference labels inside make tiers.
    if not args.daily:
        import aircraft_probability
        aircraft_probability.refresh(DATA, STORE, today)
    return len(outstanding)


if __name__ == "__main__":
    main()
