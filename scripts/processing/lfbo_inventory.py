"""LFBO candidate inventory and a separate trade-press delivery scenario."""

import re
from collections import Counter, defaultdict
from datetime import UTC, datetime

import polars as pl
from industrial import TEST, days, shift


def reported(rows, end, first):
    """Reject ambiguous multi-aircraft news items and conflicting dates."""
    indexed = defaultdict(set)
    for r in rows:
        if r["site"] != "toulouse" or r["date"] > end:
            continue
        text = r["text"]
        types = re.findall(r"\bA(319|320|321|330|350|220)\b", text)
        if len(types) != 1 or types[0] == "220":
            continue
        if first and "first flight at Toulouse" not in text:
            continue
        if not first and "TLS to " not in text:
            continue
        if r.get("msn") and r.get("registration"):
            family = "A320" if types[0] in ("319", "320", "321") else "A" + types[0]
            indexed[family, r["msn"], r["registration"]].add(r["date"])
    return {k: min(v) for k, v in indexed.items() if len(v) == 1}


def outlook(news, as_of, cutoff):
    """Estimate reported matches over the next 30 days, conditional on age."""
    vintage = news.get("generated_at", "")[:10]
    if not vintage or (cutoff and vintage >= cutoff):
        return None
    end = min(as_of, news["coverage"]["to"])
    if end < news["coverage"]["from"]:
        return None
    first = reported(news["first_flights"], end, True)
    delivered = reported(news["deliveries"], end, False)
    samples = []
    pending = []
    for key, start in first.items():
        age = days(start, end)
        lag = days(start, delivered[key]) if key in delivered else None
        if lag is not None and lag < 0:
            continue
        samples.append((key[0], age, lag))
        if lag is None:
            pending.append((key[0], age))

    estimates = []
    for family, age in pending:
        # Only older cohorts observable through age+30. Unmatched reports
        # stay in the denominator to avoid selecting only fast deliveries.
        risk = [
            lag
            for f, elapsed, lag in samples
            if f == family and elapsed >= age + 30 and (lag is None or lag > age)
        ]
        if len(risk) >= 10:
            estimates.append(
                sum(lag is not None and lag <= age + 30 for lag in risk) / len(risk)
            )
    return {
        "as_of": end,
        "through": shift(end, 30),
        "vintage": vintage,
        "pending": len(pending),
        "scored": len(estimates),
        "expected": round(sum(estimates), 1) if estimates else None,
        "source": news.get("source"),
    }


# French AIP LFBO AD 2.12, THR 14R 43 38 38.81 N 001 20 45.36 E,
# true bearing 142.90 degrees. Approximate sectors, never individual stands.
def sector(lat, lon):
    east = (lon - 1.3459333) * 80700
    north = (lat - 43.6441139) * 111100
    along = 0.603 * east - 0.798 * north
    west = -0.798 * east - 0.603 * north
    if -400 <= along <= 3900 and 280 <= west <= 1250:
        return "west_north" if along < 1750 else "west_south"
    return None


def visits(folder, coverage, end, candidates):
    """Two or more consecutive ground fixes spanning 30s with <=120s gaps."""
    seen, available, airborne = defaultdict(list), [], set()
    for day in sorted(coverage):
        if not shift(end, -13) <= day <= end:
            continue
        path = folder / (day + ".points.parquet")
        if not path.exists():
            continue
        start = datetime.fromisoformat(day).replace(tzinfo=UTC).timestamp()
        df = pl.read_parquet(
            path, columns=["icao", "ts_utc", "lat", "lon", "on_ground"]
        )
        df = df.filter((pl.col("ts_utc") >= start) & (pl.col("ts_utc") < start + 86400))
        if not df.height:
            continue
        available.append(day)
        previous = None
        last = since = 0
        recorded = False
        for key, t, lat, lon, ground in (
            df.filter(pl.col("icao").is_in(sorted(candidates)))
            .sort(["icao", "ts_utc"])
            .iter_rows()
        ):
            if ground is False:
                airborne.add(key)
            zone = sector(lat, lon) if ground and lat and lon else None
            if previous != (key, zone) or t - last > 120:
                since = t
                recorded = False
            previous, last = (key, zone), t
            if zone and not recorded and t - since >= 30:
                seen[key].append({"date": day, "sector": zone, "ts": since})
                recorded = True
    return seen, available, airborne


def inventory_snapshot(result, coverage, legs, history, refs, folder):
    end = result["as_of"]
    families = {"A320", "A320neo", "A330", "A350"}
    excluded = {
        r["icao"]
        for r in refs
        if r["known_on"] <= end
        and (r.get("role") == "development" or (r.get("confirmed_on") or "9999") <= end)
    }
    flown = {leg["icao"] for day in legs.values() for leg in day}
    test_legs = {
        leg["leg_id"] for day in legs.values() for leg in day if leg["identity"] == TEST
    }
    candidates = {
        r["icao"]: r
        for r in history
        if r["identity"] == TEST
        and r["date"] >= shift(end, -13)
        and r["actype"] != "A337"
        and r["family"] in families
        and r["icao"] not in flown
        and r["icao"] not in excluded
    }
    tracked = {a["icao"] for a in result["aircraft"]}
    tracked.update(e["icao"] for a in result["aircraft"] for e in a["events"])
    prep_keys = candidates.keys() - tracked
    ground, available, airborne = visits(folder, coverage, end, tracked | prep_keys)
    rows = []
    for key in sorted(prep_keys - airborne):
        if ground[key]:
            rows.append(
                {
                    "icao": key,
                    "family": candidates[key]["family"],
                    "stage": "preparing",
                    "visits": ground[key],
                    "age": None,
                }
            )

    buckets = ("0–7", "8–14", "15–30", "31+")
    ages = defaultdict(lambda: dict.fromkeys(buckets, 0))
    for a in result["aircraft"]:
        keys = {a["icao"]} | {e["icao"] for e in a["events"]}
        if (
            a["exit"]
            or keys & excluded
            or a.get("confirmed_on")
            or a.get("role") == "development"
            or a["family"] not in families
        ):
            continue
        evidence = sorted(
            (v for key in keys for v in ground[key]), key=lambda v: v["ts"]
        )
        last_test = max(
            e["date"]
            for e in a["events"]
            if e["leg_id"] in test_legs
            and e["origin"] == e["destination"] == "LFBO"
            and e["seconds"] >= 300
        )
        stage = "unresolved"
        if a["events"][-1]["destination"] == "LFBO":
            if days(last_test, end) < 7:
                stage = "testing"
            elif evidence and evidence[-1]["date"] > a["last"]:
                stage = "holding"
        age = days(a["first"], end)
        if stage != "unresolved":
            ages[a["family"]][buckets[sum(age > x for x in (7, 14, 30))]] += 1
        rows.append(
            {
                "icao": a["icao"],
                "family": a["family"],
                "stage": stage,
                "first_test": a["first"],
                "last_test": last_test,
                "age": age,
                "visits": evidence,
            }
        )
    counts = Counter(r["stage"] for r in rows)
    recent = [shift(end, -i) for i in range(14)]
    leg_days = sum(coverage.get(d) in ("full", "summary") for d in recent)
    return {
        "as_of": end,
        "point_days": len(available),
        "leg_days": leg_days,
        "preparing": counts["preparing"] if available else None,
        "testing": counts["testing"] if leg_days else None,
        "holding": counts["holding"] if available and leg_days else None,
        "unresolved": counts["unresolved"],
        "ages": dict(ages),
        "aircraft": rows,
    }
