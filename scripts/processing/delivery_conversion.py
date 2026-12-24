"""Conservative retrospective linkage of local test cohorts to trade-press deliveries.

No inferred delivery from ADS-B. Matching is intentionally strict to avoid
reused test registrations and programme-specific MSN collisions.
"""
from collections import defaultdict, Counter
from datetime import date
import re
from statistics import median
from urllib.parse import urlparse

SOURCE = "https://philsairlinefleetnews.co.uk"
FAMILIES = {
    "A318": "A320", "A319": "A320", "A320": "A320", "A321": "A320",
    "A19N": "A320", "A20N": "A320", "A21N": "A320",
    "A332": "A330", "A333": "A330", "A338": "A330", "A339": "A330",
    "A359": "A350", "A35K": "A350", "BCS1": "A220", "BCS3": "A220",
}
WINDOWS = (14, 30, 60)


def day(value):
    try:
        if isinstance(value, str) and len(value) == 10:
            return date.fromisoformat(value)
    except ValueError:
        pass
    return None


def source_url(value):
    p = urlparse(value or "")
    return value if p.scheme == "https" and p.hostname in (
        "philsairlinefleetnews.co.uk", "www.philsairlinefleetnews.co.uk"
    ) else SOURCE


def identity(row):
    """Extract the type adjacent to the stated customer registration and MSN."""
    reg = row.get("registration") or ""
    msn = row.get("msn") or ""
    if not re.fullmatch(r"[A-Z0-9-]+", reg) or not re.fullmatch(r"\d+", msn):
        return None
    pattern = (
        r"\b(A(?:220|318|319|320|321|330|350)(?:-[A-Z0-9]+)?)\s+"
        + re.escape(reg) + r"\s+\(" + re.escape(msn) + r"\)"
    )
    match = re.search(pattern, row.get("text") or "")
    if not match:
        return None
    family = match.group(1)[:4]
    if family in ("A318", "A319", "A321"):
        family = "A320"
    return family, msn, reg


def test_registration(row):
    text = row.get("text") or ""
    # Stop at the first first-flight clause; not an unrelated later ferry.
    match = re.search(r"made its first flight at [^.;]*?\bas ([A-Z0-9-]+)", text)
    if not match:
        match = re.search(r"made its first flight at [^.;]*?\b(F-W[A-Z0-9]{3})\s*\.?$", text)
    return match.group(1) if match else None


def conversion(cases, reference, as_of, site):
    """Return a date-bounded lower-bound cohort report, never a fleet-wide rate."""
    start = day(reference.get("coverage", {}).get("from"))
    end = day(reference.get("coverage", {}).get("to"))
    archive = day(as_of)
    empty = {"available": False, "archive_as_of": as_of, "site": site,
             "source": SOURCE, "methodology": "test-delivery-1"}
    if not (start and end and archive) or min(end, archive) < start:
        return empty
    end = min(end, archive)

    def valid(row):
        d = day(row.get("date"))
        return row.get("site") == site and d is not None and start <= d <= end

    # Unique canonical evidence; duplicate reports of the same event collapse.
    first_by_reg, first_by_msn, deliveries = defaultdict(set), defaultdict(set), defaultdict(set)
    first_urls, delivery_urls = {}, {}
    for row in reference.get("first_flights", []):
        ident = identity(row)
        if not valid(row) or ident is None:
            continue
        family, msn, reg = ident
        test_reg = test_registration(row)
        key = (family, msn, reg, row["date"], test_reg or "")
        first_by_msn[(family, msn)].add(key)
        for observed_reg in {reg, test_reg} - {None}:
            first_by_reg[(family, observed_reg, row["date"])].add(key)
        first_urls[key] = source_url(row.get("source_url"))
    for row in reference.get("deliveries", []):
        ident = identity(row)
        if not valid(row) or ident is None:
            continue
        family, msn, reg = ident
        key = (reg, row["date"], row.get("to") or "")
        deliveries[(family, msn)].add(key)
        delivery_urls[(family, msn, key)] = source_url(row.get("source_url"))

    eligible = []
    for case in cases:
        first = day(case.get("first"))
        family = FAMILIES.get(case.get("actype"))
        if family and first and start <= first <= end and case.get("role") != "development":
            eligible.append(dict(case, conversion_family=family))
    # Do not silently double count a physical MSN matched to multiple observed cases.
    tentative = []
    for case in eligible:
        family, first = case["conversion_family"], case["first"]
        hits = first_by_reg[(family, case.get("registration"), first)]
        hit = next(iter(hits)) if len(hits) == 1 else None
        if hit and len(first_by_msn[hit[:2]]) != 1:
            hit = None
        if hit and case.get("msn") and str(case["msn"]) != hit[1]:
            hit = None
        tentative.append((case, hit))
    counts = Counter(hit[:2] for _, hit in tentative if hit)
    states, matches = [], []
    for case, hit in tentative:
        family, first = case["conversion_family"], case["first"]
        matched = bool(hit and counts[hit[:2]] == 1)
        elapsed = None
        if matched:
            _, msn, reg, _, test_reg = hit
            reports = deliveries[(family, msn)]
            # Conflicting report date, destination or registration is unresolved.
            if len(reports) == 1:
                report = next(iter(reports))
                if report[0] == reg and report[1] >= first:
                    elapsed = (day(report[1]) - day(first)).days
                    matches.append({
                        "icao": case["icao"], "family": family, "msn": msn,
                        "registration": reg, "test_registration": test_reg or None,
                        "first": first, "delivery": report[1], "destination": report[2],
                        "days": elapsed, "first_source": first_urls[hit],
                        "delivery_source": delivery_urls[(family, msn, report)],
                    })
        states.append({"family": family, "first": first, "identity_matched": matched,
                       "elapsed": elapsed})

    def summary(group):
        durations = [s["elapsed"] for s in group if s["elapsed"] is not None]
        return {
            "candidates": len(group),
            "identity_matched": sum(s["identity_matched"] for s in group),
            "reported_deliveries": len(durations),
            "unmatched": len(group) - len(durations),
            "median_days": median(durations) if durations else None,
        }

    def windows(group):
        result = []
        for n in WINDOWS:
            mature = [s for s in group if (end - day(s["first"])).days >= n]
            reported = sum(s["elapsed"] is not None and s["elapsed"] <= n for s in mature)
            result.append({"days": n, "eligible": len(mature),
                           "reported": reported,
                           "share_pct": round(100 * reported / len(mature), 1) if mature else None})
        return result

    programmes = []
    for family in sorted({s["family"] for s in states}):
        group = [s for s in states if s["family"] == family]
        programmes.append({"family": family, **summary(group), "windows": windows(group)})

    # Calendar-week start cohorts, with maturity for each individual test case.
    weeks = defaultdict(list)
    for s in states:
        first = day(s["first"])
        monday = date.fromordinal(first.toordinal() - first.weekday()).isoformat()
        weeks[monday].append(s)
    return {
        **empty, "available": True,
        "coverage": {"from": start.isoformat(), "to": end.isoformat()},
        **summary(states), "windows": windows(states), "programmes": programmes,
        "weeks": [{"week_start": w, **summary(group), "windows": windows(group)}
                  for w, group in sorted(weeks.items())],
        "matches": sorted(matches, key=lambda x: (x["delivery"], x["msn"]), reverse=True),
    }
