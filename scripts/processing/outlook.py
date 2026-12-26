"""Public reference-based delivery baselines. No proprietary activity data."""
import json
import re
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DAY = timedelta(days=1)
MODEL = "delivery-pace-v1"


def series(doc, key="deliveries"):
    events = {}
    for item in doc[key]:
        match = re.search(r"\b(ATR\s*(?:42|72)|A(?:220|319|320|321|330|350))\b", item["text"])
        if not match or not item.get("msn"):
            continue
        model = match[1]
        maker = "ATR" if model.startswith("ATR") else "Airbus"
        family = "A320" if model in ("A319", "A320", "A321") else model
        identity = (maker, family, item["msn"])
        event = (date.fromisoformat(item["date"]), item["site"], maker)
        events[identity] = min(events.get(identity, event), event)
    return list(events.values())


def counts(events, start, end):
    return Counter((site, maker) for day, site, maker in events if start <= day <= end)


def local(events, start, through, issued):
    cutoff = min(issued, through)
    begin = cutoff - 59 * DAY
    if begin < start or issued - cutoff > 30 * DAY:
        return []
    totals = counts(events, begin, cutoff)
    return [dict(site=site, maker=maker, expected=n / 2, sample=n,
                 through=str(cutoff)) for (site, maker), n in sorted(totals.items()) if n >= 5]


def worldwide(reports, issued):
    latest = {}
    for row in sorted(reports, key=lambda x: (x["through"], x["published"])):
        end = date.fromisoformat(row["through"])
        if not end <= date.fromisoformat(row["published"]) <= issued:
            continue
        days = end.timetuple().tm_yday
        if days >= 60 and issued - end <= 100 * DAY:
            latest[row["maker"]] = dict(row, expected=round(row["delivered"] * 30 / days, 1))
    return list(latest.values())


def build(issued=None):
    issued = issued or datetime.now(timezone.utc).date()
    reports = json.loads((ROOT / "config/delivery-reports.json").read_text())
    path = ROOT / "data/reference/phils/deliveries.json"
    result = dict(model=MODEL, issued=str(issued), start=str(issued + DAY),
                  end=str(issued + 30 * DAY), global_rows=worldwide(reports, issued), sites=[])
    if path.exists():
        doc = json.loads(path.read_text())
        if doc["generated_at"][:10] <= str(issued):
            start = date.fromisoformat(doc["coverage"]["from"])
            through = date.fromisoformat(doc["coverage"]["to"])
            result["sites"] = local(series(doc), start, through, issued)
    return result


def vintage(directory, issued=None):
    """Reuse the first run for a UTC date, including its original inputs."""
    issued = issued or datetime.now(timezone.utc).date()
    path = directory / f"{issued}.json"
    if not path.exists():
        directory.mkdir(parents=True, exist_ok=True)
        payload = build(issued)
        with path.open("x") as stream:
            json.dump(payload, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
    return json.loads(path.read_text())


if __name__ == "__main__":
    print(json.dumps(build(), indent=2, ensure_ascii=False))
