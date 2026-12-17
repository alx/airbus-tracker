"""Programme breadth and repeat sightings from candidate sightings."""
import csv
import json
from collections import defaultdict
from datetime import timedelta
from pathlib import Path

DAY = timedelta(days=1)
GROUPS = {
    "A320 family": "A318 A319 A320 A321 A19N A20N A21N".split(),
    "A330": "A332 A333 A338 A339".split(),
    "A350": "A359 A35K".split(),
}
OTHER = "Other / uncertain"
ALL = "All candidates"
LOOKUP = {code: name for name, codes in GROUPS.items() for code in codes}


def span(start, length):
    return [start + i * DAY for i in range(length)]


def reconcile(totals, events):
    usable, gaps, differences = {}, [], []
    for day in span(min(totals), (max(totals) - min(totals)).days + 1):
        count = totals.get(day)
        bucket = events.get(str(day), {})
        # Older exports include local sightings without evidence of flight.
        # Never assign the smaller daily flight total to particular addresses.
        if count is not None and count <= len(bucket):
            if count < len(bucket):
                differences.append(dict(date=str(day), daily=count, events=len(bucket)))
            usable[day] = bucket
        else:
            gaps.append(dict(date=str(day), daily=count, events=len(bucket)))
    return usable, gaps, differences


def family(codes):
    names = {LOOKUP.get(code, OTHER) for code in codes}
    return next(iter(names)) if len(names) == 1 else OTHER


def period(usable, end, size=28):
    days = span(end - (size - 1) * DAY, size)
    if any(day not in usable for day in days):
        return None
    activity = defaultdict(list)
    for day in days:
        for address, code in usable[day].items():
            activity[address].append((day, code))
    return {address: dict(icao=address, group=family(c for _, c in hits),
                          days=len(hits), first=str(hits[0][0]), last=str(hits[-1][0]),
                          types=", ".join(sorted({code for _, code in hits})))
            for address, hits in activity.items()}


def measure(activity, group):
    if activity is None:
        return None
    members = [x for x in activity.values() if group == ALL or x["group"] == group]
    active = len(members)
    total = sum(x["days"] for x in members)
    return dict(active=active, total=total, extra=total-active,
                multiple=sum(x["days"] > 1 for x in members),
                mean=round(total/active, 2) if active else None)


def starts(usable, end):
    """Start = observed on day d and absent throughout the preceding 28 days."""
    week = span(end - 6*DAY, 7)
    if any(d not in usable for d in span(week[0] - 28*DAY, 35)):
        return None
    result = {}
    for d in week:
        for address, code in usable[d].items():
            if all(address not in usable[d - i*DAY] for i in range(1, 29)):
                result[address] = (d, LOOKUP.get(code, OTHER))
    return result


def follow_up(usable, entries, end, group, cutoff):
    row = dict(end=str(end), starts=None, weeks=[])
    if entries is not None:
        selected = [(a, d) for a, (d, name) in entries.items() if group == ALL or name == group]
        row["starts"] = len(selected)
    for i in range(4):
        offset = 1 + i*7
        # Require the entire starting week to have equal opportunity for follow-up.
        if end + (offset+6)*DAY > cutoff:
            cell = dict(state="pending")
        elif entries is None or any(d not in usable for d in span(end - 6*DAY + offset*DAY, 13)):
            cell = dict(state="gap")
        elif not selected:
            cell = dict(state="empty")
        else:
            n = sum(any(a in usable[t] for t in span(d + offset*DAY, 7)) for a, d in selected)
            cell = dict(state="observed", count=n, pct=round(100*n/len(selected)))
        row["weeks"].append(cell)
    return row


def matured(usable, entries, group):
    """Four complete start weeks, each with a full 28 days of follow-up."""
    if any(batch is None for batch in entries):
        return None
    samples = [(a, d) for batch in entries for a, (d, name) in batch.items()
               if group == ALL or name == group]
    if any(t not in usable for _, d in samples for t in span(d+DAY, 28)):
        return None
    n = len(samples)
    again = sum(any(a in usable[t] for t in span(d+DAY, 28)) for a, d in samples)
    return dict(n=n, again=again, pct=round(100*again/n, 1) if n else None)


def analyse(totals, events):
    cutoff = max(totals)
    usable, gaps, differences = reconcile(totals, events)
    latest = period(usable, cutoff)
    prior = period(usable, cutoff - 28*DAY)
    ends = [cutoff - 7*i*DAY for i in reversed(range(13))]
    weeks = [(end, period(usable, end, 7), starts(usable, end)) for end in ends]
    batches = [batch for _, _, batch in weeks]
    panels = []
    for name in [ALL, *GROUPS, OTHER]:
        now, before = measure(latest, name), measure(prior, name)
        panel = dict(name=name, current=now, prior=before, history=[], cohorts=[])
        panel["mature"] = matured(usable, batches[-8:-4], name)
        panel["previous_mature"] = matured(usable, batches[-12:-8], name)
        if now and before:
            panel["change"] = {k: now[k]-before[k] for k in ("active", "extra", "total")}
        for end, activity, entries in weeks:
            panel["history"].append(dict(end=str(end), values=measure(activity, name)))
            panel["cohorts"].append(follow_up(usable, entries, end, name, cutoff))
        panel["peak"] = max([1] + [w["values"]["total"] for w in panel["history"] if w["values"]])
        panels.append(panel)
    flight_days = [totals.get(d) for d in span(cutoff - 27*DAY, 28)]
    return dict(version=2, differences=differences,
                flight_days=sum(flight_days) if None not in flight_days else None, through=str(cutoff), since=str(cutoff-27*DAY),
                previous=str(cutoff-55*DAY), previous_end=str(cutoff-28*DAY),
                older_start=str(cutoff-83*DAY), older_end=str(cutoff-56*DAY),
                usable=sum(d in usable for d in span(cutoff-55*DAY, 56)),
                groups=GROUPS, panels=panels, gaps=gaps,
                addresses=sorted((latest or {}).values(), key=lambda a: (-a["days"], a["icao"])),
                source="adsb.lol via daily.json and downloads/events.csv",
                unit="Candidate sightings by ICAO address and UTC date, including possible ground activity")



_REPO_ROOT = Path(__file__).resolve().parents[1]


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


def publish_programmes(site, totals, events):
    report = analyse(totals, events)
    data = _static_data(site)
    payload = json.dumps(report, allow_nan=False)
    hugo_data = _hugo_data(site)
    hugo_data.mkdir(parents=True, exist_ok=True)
    (hugo_data / "programmes.json").write_text(payload)
    (data / "programmes.json").write_text(payload)
    with (data / "programme-weeks.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["through_utc", "group", "observed_addresses", "sighting_days",
                         "additional_days", "starts", "days_after_start", "status", "seen_again"])
        for panel in report["panels"]:
            for week, cohort in zip(panel["history"], panel["cohorts"]):
                metrics = week["values"] or {}
                for i, cell in enumerate(cohort["weeks"]):
                    writer.writerow([week["end"], panel["name"], metrics.get("active"),
                                     metrics.get("total"), metrics.get("extra"), cohort["starts"],
                                     f"days {7*i+1}-{7*i+7}", cell["state"], cell.get("count")])
