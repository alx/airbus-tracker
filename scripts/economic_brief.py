"""Reproducible LFBO activity comparisons using only published daily summaries."""
import argparse
import csv
import json
import re
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path
from statistics import median
from typing import Any

if __package__:
    from .programmes import publish_programmes
else:
    from programmes import publish_programmes

TEST = "test_flight_candidates"
BELUGA = "beluga_movements"
AREA = "unique_aircraft"
MEASURES = {TEST: "Test candidates", BELUGA: "Belugas in flight", AREA: "Industrial airframes observed"}
WINDOWS = (7, 28, 91)
DAY = timedelta(days=1)


def index_daily(data):
    rows = {}
    for i, stamp in enumerate(data["dates"]):
        day = date.fromisoformat(stamp)
        if day in rows:
            raise ValueError(f"Duplicate observation date {stamp}")
        rows[day] = {}
        for key in MEASURES:
            series = data.get(key) or []
            value = series[i] if i < len(series) else None
            rows[day][key] = value if type(value) is int and value >= 0 else None
    return rows


def event_index(records):
    """Deduplicate by day and address. Invalid or conflicting types stay visible."""
    events = defaultdict(dict)
    for row in records:
        if row.get("event_type") != "test_flight_candidate":
            continue
        address = (row.get("icao") or "").lower()
        if not re.fullmatch("[0-9a-f]{6}", address):
            continue
        code = (row.get("actype") or "").upper()
        if not re.fullmatch("[A-Z0-9]{2,4}", code):
            code = "Unknown"
        bucket = events[row["date"]]
        bucket[address] = code if bucket.get(address, code) == code else "Unknown"
    return events


def dates(end, n):
    return [end - DAY * i for i in reversed(range(n))]


def counts(rows, days, key):
    values = [rows.get(day, {}).get(key) for day in days]
    return values if None not in values else None


def attribution(rows, events, previous, current) -> dict[str, Any] | None:
    groups = []
    by_type = []
    for period in (previous, current):
        addresses, types = Counter(), Counter()
        for day in period:
            observed = events.get(day.isoformat(), {})
            if len(observed) != rows[day][TEST]:
                return None
            addresses.update(observed.keys())
            types.update(observed.values())
        groups.append(addresses)
        by_type.append(types)
    old, new = groups
    shared = new.keys() & old.keys()
    gained = sum(new[a] for a in new.keys() - old.keys())
    lost = sum(old[a] for a in old.keys() - new.keys())
    repeat = sum(new[a] - old[a] for a in shared)
    before, after = by_type
    types = [
        dict(code=k, prior=before[k], current=after[k], delta=after[k]-before[k])
        for k in sorted(before.keys() | after.keys(),
                        key=lambda k: (-abs(after[k]-before[k]), -after[k], k))
    ]
    drivers = sorted(new.keys() | old.keys(), key=lambda a: (-abs(new[a]-old[a]), a))
    return dict(prior=len(old), current=len(new), shared=len(shared),
                gained=gained, lost=-lost, repeat=repeat, types=types,
                drivers=[dict(icao=a, prior=old[a], current=new[a], delta=new[a]-old[a])
                         for a in drivers if new[a] != old[a]])


def metric(rows, end, n, key):
    now, prior = dates(end, n), dates(end - DAY*n, n)
    a, b = counts(rows, now, key), counts(rows, prior, key)
    weeks = []
    for i in reversed(range(13)):
        finish = end - DAY * (7*i)
        values = counts(rows, dates(finish, 7), key)
        weeks.append(dict(end=str(finish), total=sum(values) if values else None))
    result: dict[str, Any] = dict(key=key, label=MEASURES[key], weeks=weeks,
                  peak=max([1] + [w["total"] or 0 for w in weeks]),
                  current=sum(a) if a else None, prior=sum(b) if b else None,
                  active=sum(v > 0 for v in a) if a else None)
    if a and b:
        delta = sum(a) - sum(b)
        result.update(delta=delta, pct=round(100*delta/sum(b), 1) if sum(b) else None)
    return result


def compare(rows, events, end, n, metrics):
    now, prior = dates(end, n), dates(end - DAY*n, n)
    usable = sum(day in rows and None not in rows[day].values() for day in prior + now)
    out: dict[str, Any] = dict(days=n, start=str(now[0]), end=str(end), previous=str(prior[0]),
               previous_end=str(prior[-1]), usable=usable, required=2*n, metrics=metrics)
    # Key-based, not positional: sites without Beluga traffic omit that
    # measure entirely (economic_brief.py: _tracks_beluga).
    by_key = {m["key"]: m for m in metrics}
    test, area = by_key[TEST], by_key[AREA]
    beluga = by_key.get(BELUGA)
    if "delta" not in test:
        out["headline"] = "Test activity lacks two complete periods"
        return out
    delta = test["delta"]
    out["headline"] = (f"Test candidates recorded {abs(delta)} "
                       f"{'more' if delta > 0 else 'fewer'} aircraft-days"
                       if delta else "Test aircraft-days held steady")
    out["fleet"] = attribution(rows, events, prior, now)
    if delta and out["fleet"]:
        # Drop the single address contributing most in the direction of change.
        sign = 1 if delta > 0 else -1
        driver = max(out["fleet"]["drivers"], key=lambda d: sign*d["delta"])
        residual = delta - driver["delta"]
        out["fleet"]["sensitivity"] = dict(
            icao=driver["icao"], contribution=driver["delta"], residual=residual,
            persists=sign*residual > 0)
    if beluga is not None and "delta" in beluga:
        change = beluga["delta"]
        out["logistics"] = (f"Beluga activity {'rose' if change > 0 else 'fell'} by "
                            f"{abs(change)} aircraft-days." if change else
                            "Beluga aircraft-days were unchanged.")
    if ("delta" in area and min(area["prior"], area["current"]) > 0
            and all(rows[d][TEST] <= rows[d][AREA] for d in prior + now)):
        shares = [1000*test[k]/area[k] for k in ("prior", "current")]
        out["share"] = [round(s, 2) for s in shares]
    return out


def brief(rows, events, beluga=True):
    end = max(rows)
    keys = [k for k in MEASURES if beluga or k != BELUGA]
    windows = []
    for n in WINDOWS:
        metrics = [metric(rows, end, n, k) for k in keys]
        windows.append(compare(rows, events, end, n, metrics))
    default = 28 if windows[1]["usable"] == 56 else 7
    weeks = windows[0]["metrics"][0]["weeks"]
    baseline = [w["total"] for w in weeks[:-1] if w["total"] is not None]
    return dict(as_of=str(end), default=default, windows=windows,
                prior_weeks=len(baseline), median=median(baseline) if len(baseline) >= 8 else None,
                units="Aircraft-days by UTC date. Candidate activity cannot confirm output or deliveries.",
                source="adsb.lol via daily.json and downloads/events.csv", version=1)



_REPO_ROOT = Path(__file__).resolve().parents[1]


def _tracks_beluga(site: Path) -> bool:
    """Beluga freighters serve Toulouse only; the A220 sites omit the series
    from the brief so no Beluga statistics render there. Test fixtures keep
    the full three-series layout."""
    if site.resolve() == (_REPO_ROOT / "site").resolve():
        import sys
        sys.path.insert(0, str(_REPO_ROOT / "scripts" / "processing"))
        from siteconfig import active_site
        return active_site().beluga
    return True


def _static_data(site: Path) -> Path:
    """The static data dir for this build.

    The repo's own site directory follows the active site's bucket
    (data/sites/<id>/site-static/data). Any other directory is a test fixture
    that uses the plain site/static/data layout.
    """
    if site.resolve() == (_REPO_ROOT / "site").resolve():
        import sys
        sys.path.insert(0, str(_REPO_ROOT / "scripts" / "processing"))
        import siteconfig as _sc
        return _sc.active_site().static_data
    return site / "static/data"


def _hugo_data(site: Path) -> Path:
    """Hugo's data dir for this build (economy.json, programmes.json).

    The repo's site dir follows the active site's own dir; any other directory
    is a test fixture using the plain site/data layout.
    """
    if site.resolve() == (_REPO_ROOT / "site").resolve():
        import sys
        sys.path.insert(0, str(_REPO_ROOT / "scripts" / "processing"))
        import siteconfig as _sc
        return _sc.active_site().hugo_data
    return site / "data"


def publish(site):
    data = _static_data(site)
    rows = index_daily(json.loads((data / "daily.json").read_text()))
    with (data / "downloads/events.csv").open(encoding="utf-8-sig", newline="") as stream:
        events = event_index(csv.DictReader(stream))
    report = brief(rows, events, beluga=_tracks_beluga(site))
    payload = json.dumps(report, allow_nan=False)
    hugo_data = _hugo_data(site)
    hugo_data.mkdir(parents=True, exist_ok=True)
    (hugo_data / "economy.json").write_text(payload)
    publish_programmes(site, {d: row[TEST] for d, row in rows.items()}, events)
    (data / "economic-brief.json").write_text(payload)
    with (data / "economic-history.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["through_utc", "window_days", "measure", "current", "prior", "delta"])
        for end in dates(max(rows), (max(rows)-min(rows)).days+1):
            for n in WINDOWS:
                for key in MEASURES:
                    a = counts(rows, dates(end, n), key)
                    b = counts(rows, dates(end-DAY*n, n), key)
                    writer.writerow([end, n, key, sum(a) if a else None, sum(b) if b else None,
                                     sum(a)-sum(b) if a and b else None])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("site", type=Path, help="Hugo site directory after data export")
    publish(parser.parse_args().site)
