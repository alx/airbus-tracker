"""Compare like-for-like delivery periods and separate simulations from issues."""
import calendar
import json
from datetime import date

if __package__:
    from . import outlook
else:
    import outlook


def pace(row):
    end = date.fromisoformat(row["through"])
    share = end.timetuple().tm_yday / (365 + calendar.isleap(end.year))
    targets = row.get("target", [])
    expected = [round(x * share, 1) for x in targets]
    actual = row["delivered"]
    return dict(maker=row["maker"], through=str(end), actual=actual, source=row["source"],
                target=targets, expected=expected,
                gap=[round(actual - x, 1) for x in reversed(expected)],
                remaining=[max(0, x - actual) for x in targets])


def compare(forecast, events, coverage, actuals, today):
    start, end = (date.fromisoformat(forecast[k]) for k in ("start", "end"))
    if start != date.fromisoformat(forecast["issued"]) + outlook.DAY or (end-start).days != 29:
        raise ValueError("Invalid 30-day forecast window")
    totals = outlook.counts(events, start, end)
    rows = []
    for item in forecast["global_rows"] + forecast["sites"]:
        maker, site = item["maker"], item.get("site")
        actual = None
        if end < today:
            if site and coverage and coverage[0] <= start and coverage[1] >= end:
                actual = totals[site, maker]
            elif not site:
                for r in actuals:
                    if (r["maker"] == maker and r["start"] == str(start) and r["end"] == str(end)
                            and r["source"] and str(end) <= r["published"] <= str(today)):
                        actual = r["delivered"]
        rows.append(dict(maker=maker, site=site or "worldwide", expected=item["expected"],
                         actual=actual, gap=None if actual is None else round(actual-item["expected"], 1)))
    return dict(start=str(start), end=str(end), rows=rows)


def build(root, current):
    today = date.fromisoformat(current["issued"])
    ref = root / "data/reference"
    path = ref / "phils/deliveries.json"
    events, coverage, replay, activity = [], None, None, []
    if path.exists():
        doc = json.loads(path.read_text())
        if doc["generated_at"][:10] <= str(today):
            begin, last = (date.fromisoformat(doc["coverage"][k]) for k in ("from", "to"))
            last = min(last, today - outlook.DAY)
            coverage = begin, last
            events = outlook.series(doc)
            cutoff = last - 30 * outlook.DAY
            if cutoff - begin >= 59 * outlook.DAY:
                simulated = dict(issued=str(cutoff), start=str(cutoff+outlook.DAY), end=str(last),
                                 sites=outlook.local(events, begin, cutoff, cutoff), global_rows=[])
                replay = compare(simulated, events, coverage, [], today)
            if cutoff < begin - outlook.DAY:
                coverage_start = begin
            else:
                coverage_start = cutoff + outlook.DAY
            flown = outlook.counts(outlook.series(doc, "first_flights"), coverage_start, last)
            delivered = outlook.counts(events, coverage_start, last)
            for key in sorted(flown.keys() | delivered.keys()):
                activity.append(dict(site=key[0], maker=key[1], first=flown[key],
                                     delivered=delivered[key], start=str(coverage_start), end=str(last)))
    actuals = json.loads((root / "config/delivery-actuals.json").read_text())
    issues = []
    for file in sorted((ref / "forecasts").glob("????-??-??.json"), reverse=True):
        if file.stem <= str(today):
            issues.append(compare(json.loads(file.read_text()), events, coverage, actuals, today))
    return dict(pace=[pace(r) for r in current["global_rows"]], activity=activity,
                replay=replay, issues=issues)
