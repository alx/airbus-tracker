"""Private 30-day estimates for dated, serial-numbered first-flight cohorts."""
from collections import defaultdict
from datetime import date, timedelta
import json
import re

import assembly
import siteconfig

HORIZON = 30
MIN_PEERS = 10


def identity(row, aliases):
    code = aliases.get(row["site"], row["site"])
    if not row.get("msn") or code not in assembly.AIRPORTS:
        return None
    family = row.get("programme")
    if not family:
        m = re.search(r"\b(ATR\s*(42|72)|A(?:220|319|320|321|330|350))\b", row.get("text", ""))
        if not m:
            return None
        family = "ATR " + m[2] if m[2] else m[1]
        if family in ("A319", "A320", "A321"):
            family = "A320 family"
    for maker, lines in assembly.AIRPORTS[code]["lines"].items():
        if family in lines:
            return code, maker, family, str(row["msn"])
    return None


def estimate(age, durations):
    """Only mature peers still awaiting delivery at the subject's age."""
    eligible = [d for d in durations if d is None or d > age]
    n = len(eligible)
    hits = sum(d is not None and d <= age + HORIZON for d in eligible)
    return dict(peers=n, hits=hits,
                probability_30d=round((hits + 1) / (n + 2), 4) if n >= MIN_PEERS else None)


def score(doc, asof, aliases, evidence):
    start = date.fromisoformat(doc["coverage"]["from"])
    end = min(asof, date.fromisoformat(doc["coverage"]["to"]))
    first, delivered = {}, {}
    for key, table in (("first_flights", first), ("deliveries", delivered)):
        for row in doc[key]:
            day = date.fromisoformat(row["date"])
            ident = identity(row, aliases)
            if ident and start <= day <= end and (ident not in table or day < table[ident][0]):
                table[ident] = (day, row)
    groups = defaultdict(list)
    for ident, (day, row) in first.items():
        delivery = delivered.get(ident)
        duration = (delivery[0] - day).days if delivery else None
        if duration is None or duration >= 0:
            groups[ident[:3]].append((ident[-1], day, row, duration))
    rows = []
    for (code, maker, family), group in sorted(groups.items()):
        for msn, first_day, row, duration in group:
            if duration is not None:
                continue
            age = (end - first_day).days
            peers = [d for _, day, _, d in group if (end - day).days >= age + HORIZON]
            reg = row.get("test_registration") or row.get("registration")
            match = evidence(code, str(first_day), family, reg) if reg and "*" not in reg else None
            result = estimate(age, peers)
            if not match:
                result["probability_30d"] = None
            rows.append(dict(airport=code, maker=maker, programme=family, msn=msn,
                             first=str(first_day), age=age, hex=match, **result))
    return dict(through=str(end), horizon_end=str(end + timedelta(days=HORIZON)),
                source=doc.get("source"), data_vintage=doc["generated_at"], aircraft=rows)


def refresh(data, store, today):
    aliases = {sid: siteconfig.load_site(sid).icao for sid in siteconfig.site_ids()}

    def evidence(code, ds, family, registration):
        path = store / "checks" / code / f"{ds}.json"
        if not path.exists():
            return None
        check = json.loads(path.read_text())
        if check.get("anomaly") or check["pod"] != "prod":
            return None
        addresses = {m["hex"] for m in check["type_matches"]
                     if m["programme"] == family and m["registration"] == registration}
        return next(iter(addresses)) if len(addresses) == 1 else None

    reports = []
    for path in [data / "reference/phils/deliveries.json",
                 *sorted((store / "labels").glob("*.json"))]:
        if path.exists():
            doc = json.loads(path.read_text())
            if doc["generated_at"][:10] <= str(today):
                reports.append(score(doc, today - timedelta(days=1), aliases, evidence))
    output = store / "probabilities.json"
    tmp = output.with_suffix(".tmp")
    tmp.write_text(json.dumps(dict(model="age-cohort-v1", run=str(today), reports=reports), indent=2))
    tmp.replace(output)


if __name__ == "__main__":
    from datetime import datetime, timezone
    import fcntl

    data = siteconfig.ROOT / "data"
    with (data / "manifests/backfill.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        refresh(data, data / "assembly", datetime.now(timezone.utc).date())
