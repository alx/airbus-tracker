"""Chronological LFBO production proxies. Results are hypotheses, never deliveries."""

from calendar import monthrange
from collections import Counter, defaultdict
from datetime import date, timedelta
from statistics import correlation, median

# The home site comes from config/sites.yaml (SITE env var, else the
# configured default), so this script is not tied to Toulouse.
from siteconfig import active_site  # noqa: E402
HOME = active_site().icao
TEST = "airbus_test_experimental"
BELUGA = "beluga_transport"
parse = date.fromisoformat


def days(a, b):
    return (parse(b) - parse(a)).days


def shift(d, n):
    return (parse(d) + timedelta(days=n)).isoformat()


def km(records):
    """Kaplan-Meier with (elapsed days, observed exit) pairs."""
    risk, survival, curve = len(records), 1.0, []
    counts = defaultdict(Counter)
    for elapsed, event in records:
        counts[elapsed][bool(event)] += 1
    for age, c in sorted(counts.items()):
        survival *= 1 - c[True] / risk
        curve.append(
            {
                "age": age,
                "at_risk": risk,
                "exits": c[True],
                "survival": round(survival, 6),
            }
        )
        risk -= sum(c.values())
    return curve


def distribution(records):
    curve = km(records)
    return {
        f"p{p}": next(
            (x["age"] for x in curve if x["survival"] <= 1 - p / 100 + 1e-8), None
        )
        for p in (50, 75, 90)
    }


def summarize(fleet, group):
    groups = defaultdict(list)
    for a in fleet:
        groups[a.get(group) or "Unknown"].append(a)
    out = []
    for label, rows in sorted(groups.items()):
        active = [a for a in rows if not a["exit"]]
        finished = [a for a in rows if a["exit"]]
        out.append(
            dict(
                name=label,
                entrants=len(rows),
                active=len(active),
                aged=sum(a["age"] > 30 for a in active),
                exits=len(finished),
                repeat=sum(a["tests"] > 1 for a in rows),
                median_tests=median([a["tests"] for a in finished])
                if finished
                else None,
                **distribution([(a["age"], a["exit"]) for a in rows]),
            )
        )
    return out


def forecast(day, fleet, coverage):
    """Expected exits among today's open cases. Suppress unsupported extrapolation."""
    d = parse(day)
    left = monthrange(d.year, d.month)[1] - d.day
    month = day[:7]
    observed = sum((a["exit"] or "").startswith(month) for a in fleet)
    result = {"as_of": day, "observed": observed, "expected": None, "reason": None}
    if not all(coverage.get(shift(day, -i)) == "full" for i in range(max(60, d.day))):
        result["reason"] = "Requires 60 consecutive days of full trace reconstruction"
        return result
    if sum(bool(a["exit"]) for a in fleet) < 20:
        result["reason"] = "Fewer than 20 historical candidate exits"
        return result
    curve = km([(a["age"], a["exit"]) for a in fleet])
    estimate = observed
    for a in fleet:
        if a["exit"] or left == 0:
            continue
        age = a["age"]
        if sum(b["age"] >= age + left for b in fleet) < 3:
            result["reason"] = "Insufficient follow-up for the oldest open case"
            return result
        survival = 1.0
        for point in curve:
            if age < point["age"] <= age + left:
                survival *= 1 - point["exits"] / point["at_risk"]
        estimate += 1 - survival
    result["expected"] = round(estimate, 1)
    return result


def signals(series):
    """Compare like weekdays, excluding known closures and adverse weather."""
    valid = {
        r["date"]: r for r in series if r["coverage"] == "full" and not r["disrupted"]
    }
    alerts = []
    for day, r in valid.items():
        prev = [
            valid[shift(day, -7 * i)]
            for i in range(1, 13)
            if shift(day, -7 * i) in valid
        ]
        if len(prev) < 6:
            continue
        for key in ("tests", "inbound", "entrants", "exits", "background"):
            values = [x[key] for x in prev]
            mid = median(values)
            mad = median(abs(x - mid) for x in values)
            if abs(r[key] - mid) >= max(3, 4.45 * mad):
                alerts.append(
                    {
                        "date": day,
                        "measure": key,
                        "value": r[key],
                        "baseline": mid,
                        "background": r["background"],
                        "background_baseline": median(x["background"] for x in prev),
                    }
                )
    # Weekly changes remove fixed weekday effects and reduce trend confounding.
    lags = []
    for lag in (7, 14, 30, 60, 90):
        pairs = []
        for d in valid:
            other = shift(d, lag)
            if all(x in valid for x in (shift(d, -7), other, shift(other, -7))):
                pairs.append(
                    (
                        valid[d]["inbound"] - valid[shift(d, -7)]["inbound"],
                        valid[other]["entrants"] - valid[shift(other, -7)]["entrants"],
                    )
                )

        def corr(sample):
            if len(sample) >= 30:
                x, y = zip(*sample)
                if len(set(x)) > 1 and len(set(y)) > 1:
                    return round(correlation(x, y), 3)

        split = len(pairs) * 2 // 3
        lags.append(
            {
                "days": lag,
                "pairs": len(pairs),
                "train": corr(pairs[:split]),
                "holdout": corr(pairs[split:]),
            }
        )
    return alerts, lags


def analyze(coverage, by_day, history, refs=(), context=None):
    if not coverage:
        raise ValueError("No processed days")
    context = context or {}
    meta = defaultdict(list)
    for ref in refs:
        if not ref.get("source") or not ref.get("known_on"):
            raise ValueError("Aircraft references require source and known_on")
        meta[ref["icao"]].append(ref)
    seen_ground, prior, fleet, inbound = {}, set(), {}, {}
    visits, series, forecasts, identity_changes = [], [], [], []
    registrations = {}
    aliases = {}
    family_days = defaultdict(Counter)
    first, end = min(coverage), max(coverage)
    for r in history:
        if (
            r["was_on_ground"]
            and r["min_dist_km"] is not None
            and r["min_dist_km"] <= 3
        ):
            seen_ground.setdefault(r["icao"], r["date"])
        key, reg = r["icao"], r["registration"]
        if reg:
            if key in registrations and registrations[key] != reg:
                identity_changes.append(
                    {
                        "date": r["date"],
                        "icao": key,
                        "before": registrations[key],
                        "after": reg,
                    }
                )
            registrations[key] = reg
    for i in range(days(first, end) + 1):
        day = shift(first, i)
        level = coverage.get(day, "missing")
        ctx = context.get(day, {})
        r = {
            "date": day,
            "coverage": level,
            "entrants": 0,
            "tests": 0,
            "exits": 0,
            "returns": 0,
            "inbound": 0,
            "background": 0,
            "disrupted": bool(ctx.get("closure") or ctx.get("adverse_weather")),
        }
        baseline = all(
            coverage.get(shift(day, -n)) in ("full", "summary") for n in range(1, 31)
        )
        for leg in sorted(
            by_day.get(day, []),
            key=lambda x: x["dep_ts"] if x["dep_ts"] is not None else x["arr_ts"],
        ):
            key, dep, arr = leg["icao"], leg["dep_airport"], leg["arr_airport"]
            if HOME not in (dep, arr):
                continue
            identity = leg["identity"]
            if identity == BELUGA or leg["actype"] in ("A337", "A3ST", "BLG"):
                if dep == HOME and key in inbound:
                    visit = inbound.pop(key)
                    minutes = (leg["dep_ts"] - visit["arrival_ts"]) / 60
                    if 0 < minutes < 1440:
                        visit["turnaround_min"] = round(minutes)
                if arr == HOME and dep and dep != HOME:
                    r["inbound"] += 1
                    visit = {
                        "date": day,
                        "icao": key,
                        "origin": dep,
                        "arrival_ts": leg["arr_ts"],
                        "turnaround_min": None,
                    }
                    inbound[key] = visit
                    visits.append(visit)
                continue
            if identity != TEST:
                r["background"] += 1
            evidence = [
                m
                for m in meta[key]
                if m["known_on"] <= day
                and m.get("valid_from", "") <= day
                and (not m.get("valid_until") or day <= m["valid_until"])
            ]
            info = max(evidence, key=lambda x: x["known_on"], default={})
            # A documented physical ID can link a new hex to an existing case.
            # Do not backdate the link or infer one from similar registrations.
            observed_hex = key
            if info.get("airframe_id"):
                key = aliases.setdefault(info["airframe_id"], key)
            if info.get("role") == "development":
                prior.add(key)
                continue
            local = (
                dep == arr == HOME
                and identity == TEST
                and leg["duration_seconds"] >= 300
            )
            if local:
                r["tests"] += 1
                family_days[leg["family"]][day] += 1
            if local and baseline and key not in prior and key not in fleet:
                fleet[key] = {
                    "icao": key,
                    "airframe_id": info.get("airframe_id") or "icao:" + key,
                    "registration": leg["registration"],
                    "family": leg["family"],
                    "actype": leg["actype"],
                    "first": day,
                    "ground": seen_ground.get(key)
                    if seen_ground.get(key, "9999") <= day
                    else None,
                    "tests": 0,
                    "seconds": 0,
                    "exit": None,
                    "returns": 0,
                    "events": [],
                    "last": day,
                    "confidence": "candidate"
                    if leg["quality"] == "paired"
                    else "limited",
                }
                r["entrants"] += 1
            prior.add(key)
            if key not in fleet:
                continue
            a = fleet[key]
            a["last"] = day
            if a["exit"] and (arr == HOME or dep == HOME):
                a["exit"] = None
                a["returns"] += 1
                r["returns"] += 1
            if local:
                a["tests"] += 1
                a["seconds"] += leg["duration_seconds"]
            if dep == HOME and arr and arr != HOME:
                a["exit"] = day
                r["exits"] += 1
            a["events"].append(
                {
                    "date": day,
                    "icao": observed_hex,
                    "leg_id": leg["leg_id"],
                    "origin": dep,
                    "destination": arr,
                    "quality": leg["quality"],
                    "seconds": leg["duration_seconds"],
                }
            )
        for key, a in fleet.items():
            a["age"] = days(a["first"], a["exit"] or day)
            a["idle"] = days(a["last"], day)
            a["stage"] = (
                "Outbound candidate"
                if a["exit"]
                else "Repeat testing"
                if a["tests"] > 1
                else "First local test"
            )
        active = [a for a in fleet.values() if not a["exit"]]
        r.update(
            active=len(active),
            aged=sum(a["age"] > 30 for a in active),
            inactive=sum(a["idle"] > 14 for a in active),
        )
        if level in ("missing", "unavailable"):
            for k in (
                "entrants",
                "tests",
                "exits",
                "returns",
                "inbound",
                "background",
                "active",
                "aged",
                "inactive",
            ):
                r[k] = None
        series.append(r)
        if day == end or parse(day).day == 14:
            forecasts.append(forecast(day, list(fleet.values()), coverage))
        if parse(day).day == monthrange(parse(day).year, parse(day).month)[1]:
            for f in forecasts:
                if (
                    f["as_of"][:7] == day[:7]
                    and f["expected"] is not None
                    and all(
                        coverage.get(shift(day, -j)) == "full"
                        for j in range(parse(day).day)
                    )
                ):
                    f["actual"] = sum(
                        (a["exit"] or "").startswith(day[:7]) for a in fleet.values()
                    )
                    f["error"] = round(f["expected"] - f["actual"], 1)
    for key, a in fleet.items():
        for m in sorted(meta[key], key=lambda x: x["known_on"]):
            if m["known_on"] <= end and m.get("valid_from", "") <= a["first"] <= (
                m.get("valid_until") or end
            ):
                a.update(
                    {
                        k: m.get(k)
                        for k in (
                            "msn",
                            "engine",
                            "customer",
                            "source",
                            "role",
                            "variant",
                            "delivery_registration",
                        )
                    }
                )
                if m.get("confirmed_on") and m["confirmed_on"] <= end:
                    a["confirmed_on"] = m["confirmed_on"]
                    a["stage"] = "Confirmed by reference"
    aircraft = list(fleet.values())
    alerts, lags = signals(series)
    divergence = []
    for family, counts in sorted(family_days.items()):

        def window(offset):
            interval = [shift(end, -n) for n in range(offset, offset + 28)]
            return (
                sum(counts[d] for d in interval)
                if all(coverage.get(d) == "full" for d in interval)
                else None
            )

        current, previous = window(0), window(28)
        divergence.append(
            {
                "family": family,
                "current": current,
                "prior": previous,
                "change": current - previous
                if current is not None and previous is not None
                else None,
            }
        )
    routes = defaultdict(list)
    for visit in visits:
        routes[visit["origin"]].append(visit)
    supply = []
    for origin, records in sorted(routes.items()):
        times = [
            v["turnaround_min"] for v in records if v["turnaround_min"] is not None
        ]
        dates = sorted({v["date"] for v in records})
        gaps = [days(a, b) for a, b in zip(dates, dates[1:])]
        gap = days(dates[-1], end)
        uninterrupted = all(
            coverage.get(shift(end, -n)) == "full" for n in range(gap + 1)
        )
        supply.append(
            {
                "origin": origin,
                "visits": len(records),
                "last": dates[-1],
                "gap": gap,
                "turnaround_min": median(times) if times else None,
                "interruption": bool(len(gaps) >= 5 and gap > max(3, 2 * median(gaps)))
                if uninterrupted
                else None,
            }
        )
    active = [a for a in aircraft if not a["exit"]]
    ageing = [
        {"range": label, "count": sum(lo <= a["age"] <= hi for a in active)}
        for label, lo, hi in [
            ("0–7", 0, 7),
            ("8–14", 8, 14),
            ("15–30", 15, 30),
            ("31–60", 31, 60),
            ("61+", 61, 10**6),
        ]
    ]

    return {
        "as_of": end,
        "coverage": Counter(coverage.values()),
        "daily": series,
        "aircraft": aircraft,
        "family": summarize(aircraft, "family"),
        "divergence": divergence,
        "supply": supply,
        "ageing": ageing,
        "engine": summarize(aircraft, "engine"),
        "customer": summarize(aircraft, "customer"),
        "alerts": alerts,
        "lags": lags,
        "visits": visits,
        "changes": identity_changes,
        "nowcast": forecasts[-1],
        "backtest": forecasts[:-1],
        "durations": distribution([(a["age"], a["exit"]) for a in aircraft]),
    }
