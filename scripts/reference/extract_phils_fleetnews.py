#!/usr/bin/env python3
"""Extract Phil's Airline Fleet News daily entries (deliveries, first flights).

SOURCE: https://philsairlinefleetnews.co.uk/ - a daily trade-press fleet-news
bulletin. Each post is dated (title "Airline Fleet News – 3rd November 2026")
and has two sections:

    New Deliveries   <airline> <type> <reg> (<msn>)  <from> to <to>
    News             <airline> ferried ...; Airbus (AIB) ... made its first
                     flight at Mirabel (YMX); ...

WHAT THIS IS FOR
1. Delivery evidence from the FAL sites (Mobile/BFM, Mirabel/YMX, Toulouse/TLS):
   "Breeze Airways (MXY) A220-371 N275BZ (55496) BFM to TPA" = a delivery out of
   the Mobile FAL. It is a published figure (trade press), kept as context and
   never mixed with the ADS-B measurements.
2. First-flight / test-flight evidence by date: "Airbus (AIB) A220-371 C-FPDR
   (55495) made its first flight at Mirabel (YMX)". The airbus_validation
   blind review needs exactly this kind of dated independent evidence.

COVERAGE: the site only starts 10 September 2026 (posts backfilled on
2026-10-02); earlier dates have no post. Record the coverage gap honestly.

Output: data/reference/phils/fleetnews.json (+ _cache/ of raw pages)
Usage: python3 scripts/reference/extract_phils_fleetnews.py
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT_DIR = ROOT / "data" / "reference" / "phils"
OUT = OUT_DIR / "fleetnews.json"
CACHE = OUT_DIR / "_cache"

BASE = "https://philsairlinefleetnews.co.uk"
UA = "Mozilla/5.0 (X11; Linux x86_64) airframe-flow reference extractor"

# Month archives to mine for post URLs (the site only lists Sep-2026 onward).
MONTHS = ["2026/09", "2026/10", "2026/11", "2026/12"]

# The FAL airport codes -> site name, for delivery-origin tagging.
FAL_AIRPORTS = {
    "BFM": "mobile",
    "TLS": "toulouse",
    "LFBO": "toulouse",
    "YMX": "mirabel",
    "CYMX": "mirabel",
}


def fetch(url: str, cache_name: str) -> str:
    CACHE.mkdir(parents=True, exist_ok=True)
    p = CACHE / cache_name
    if p.is_file() and p.stat().st_size > 0:
        return p.read_text(encoding="utf-8", errors="replace")
    time.sleep(0.2)  # Throttle network requests only.
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = r.read().decode("utf-8", errors="replace")
    p.write_text(data, encoding="utf-8")
    return data


def post_urls() -> list[str]:
    urls: set[str] = set()
    for m in MONTHS:
        try:
            h = fetch(f"{BASE}/{m}/", f"archive-{m.replace('/', '-')}.html")
        except urllib.error.URLError:
            continue
        for u in re.findall(
            r"https://philsairlinefleetnews\.co\.uk/2026/\d\d/\d\d/"
            r"airline-fleet-news-[a-z0-9-]+", h):
            urls.add(u.rstrip("/"))
    return sorted(urls)


def _news_date(title: str) -> str | None:
    """'Airline Fleet News – 3rd November 2026' -> '2026-11-03'."""
    m = re.search(r"(\d{1,2})(?:st|nd|rd|th)\s+([A-Za-z]+)\s+(\d{4})", title)
    if not m:
        return None
    day = int(m.group(1))
    month = datetime.strptime(m.group(2)[:3], "%b").month
    return f"{int(m.group(3)):04d}-{month:02d}-{day:02d}"


def _strip(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def parse_post(raw: str) -> dict:
    title_m = re.search(
        r'<h2[^>]*class="[^"]*wp-block-post-title[^"]*"[^>]*>(.*?)</h2>', raw,
        re.S)
    title = _strip(title_m.group(1)) if title_m else ""
    date = _news_date(title)
    body_m = re.search(
        r'<div class="entry-content[^"]*">(.*?)</div>', raw, re.S)
    body = body_m.group(1) if body_m else raw
    paras = re.findall(r"<p[^>]*>(.*?)</p>", body, re.S)

    entries = []
    section = None
    for p in paras:
        txt = _strip(p)
        if not txt:
            continue
        low = txt.lower().strip(" :")
        if low in ("new deliveries", "news"):
            section = "delivery" if low.startswith("new") else "news"
            continue
        if section is None:
            continue
        e = {"section": section, "text": txt}
        # The post HTML wraps the airline and the registration in <strong>:
        #   <strong>Breeze Airways (MXY)</strong> A220-371
        #   <strong>N275BZ</strong> (55496) BFM to TPA
        strongs = [_strip(s) for s in re.findall(r"<strong>(.*?)</strong>", p, re.S)]
        # airline + code: "Breeze Airways (MXY)"
        am = re.match(r"^(.*?)\s*\(([A-Z0-9]{2,4})\)", txt)
        if am:
            e["airline"] = am.group(1).strip()
            e["airline_code"] = am.group(2)
        # registration = the strong tag that is NOT the airline/heading
        reg = None
        for s in strongs:
            if s.lower() in ("new deliveries", "news"):
                continue
            if re.fullmatch(r"[A-Z0-9][A-Z0-9-]{2,10}", s) and s != e.get("airline"):
                reg = s
                break
        if reg:
            e["registration"] = reg
            # msn is the (NNNNN) group right after the registration in the text
            mm = re.search(re.escape(reg) + r"\s*\(([0-9A-Z ]+?)(?:\s*/\s*\d+)?\)", txt)
            if mm:
                e["msn"] = mm.group(1).replace(" ", "").strip()
        if "msn" not in e:
            rm = re.search(r"\)\s*\(([0-9]{2,6})(?:\s*/\s*\d+)?\)", txt)
            if rm:
                e["msn"] = rm.group(1)
        # route "BFM to TPA" / "from Paris (CDG) to Riga (RIX)"
        rtm = re.search(r"\b([A-Z]{3})\s+to\s+([A-Z]{3})\b", txt)
        if rtm:
            e["from"] = rtm.group(1)
            e["to"] = rtm.group(2)
        for kw, kind in (("first flight", "first_flight"),
                         ("ferried", "ferry"),
                         ("delivered", "delivery"),
                         ("taken delivery", "delivery")):
            if kw in txt.lower():
                e["kind"] = kind
                break
        entries.append(e)
    return {"title": title, "date": date, "entries": entries}


# FAL site names as they appear in the first-flight sentences.
# Match event-local airport, not a site mentioned elsewhere in the paragraph.
# Iterate *all* airports, including non-FAL events, so the next clause cannot
# inherit their airframe or registration.
FLIGHT_RE = re.compile(
    r"\bmade (its|their) first flights? at ([^(),.;]+?) \(([A-Z]{3,4})\)"
)
AIRFRAME_RE = re.compile(
    r"(?<![A-Z0-9*-])([A-Z0-9*][A-Z0-9*-]+) \((\d+)\)"
    r"(?: as ([A-Z0-9-]+))?"
)
AFTER_SITE_REG_RE = re.compile(r"^\s+(?:as ([A-Z0-9-]+)|"
                               r"(F-W[A-Z0-9]{3})(?=[\s.,;]|$))")


def first_flight_rows(post: dict, entry: dict) -> list[dict]:
    """Parse each explicit first-flight clause; abstain on ambiguous subjects."""
    text = entry.get("text", "")
    rows = []
    cursor = 0
    for event in FLIGHT_RE.finditer(text):
        segment = text[cursor:event.start()]
        subjects = list(AIRFRAME_RE.finditer(segment))
        cursor = event.end()
        suffix = AFTER_SITE_REG_RE.match(text[cursor:])
        if suffix:
            cursor += suffix.end()
        site = FAL_AIRPORTS.get(event.group(3))
        if not site or not subjects:
            continue
        if event.group(1) == "its":
            # The subject must immediately precede the event verb.
            subject = subjects[-1]
            if segment[subject.end():].strip():
                continue
            subjects = [subject]
        else:
            # Work backwards through the contiguous list of subjects only.
            # Unrelated aircraft in an earlier ferry clause must not join it.
            if suffix or segment[subjects[-1].end():].strip():
                continue
            group = [subjects[-1]]
            for previous in reversed(subjects[:-1]):
                connector = segment[previous.end():group[0].start()]
                if not re.fullmatch(r"\s*(?:,|and)\s+(?:[A-Z0-9-]+\s+)?", connector):
                    break
                group.insert(0, previous)
            if len(group) < 2:
                continue
            subjects = group
        for subject in subjects:
            reg, msn, alias = subject.groups()
            if suffix and event.group(1) == "its":
                trailing = suffix.group(1) or suffix.group(2)
                if alias and alias != trailing:
                    continue
                alias = trailing
            rows.append({
                "date": post.get("date"), "site": site,
                "registration": None if "*" in reg else reg,
                "test_registration": alias,
                "airline": entry.get("airline"), "msn": msn,
                "text": text,
                "source_url": post.get("url"),
            })
    return rows


def summarise(posts: list[dict]) -> dict:
    """FAL deliveries and first flights, aggregated from the parsed posts.

    This is the 'more data about deliveries from FAL' layer: every delivery
    that left a FAL airport (BFM/TLS/YMX) and every first flight made AT a
    FAL site, by month and by site. Trade-press context, kept apart from the
    ADS-B measurements.
    """
    from collections import Counter, defaultdict
    deliveries = []
    first_flights = []
    by_month: dict[str, Counter] = defaultdict(Counter)
    ff_by_month: dict[str, Counter] = defaultdict(Counter)
    for p in posts:
        date = p.get("date")
        for e in p.get("entries", []):
            txt = e.get("text", "")
            if e.get("section") == "delivery" and e.get("from") in FAL_AIRPORTS:
                site = FAL_AIRPORTS[e["from"]]
                deliveries.append({
                    "date": date, "site": site, "source_url": p.get("url"),
                    "airline": e.get("airline"),
                    "airline_code": e.get("airline_code"),
                    "registration": e.get("registration"),
                    "msn": e.get("msn"),
                    "to": e.get("to"), "text": txt,
                })
                by_month[(date or "")[:7]][site] += 1
            if e.get("kind") == "first_flight":
                for row in first_flight_rows(p, e):
                    first_flights.append(row)
                    ff_by_month[(date or "")[:7]][row["site"]] += 1
    dates = [p.get("date") for p in posts if p.get("date")]
    return {
        "description": (
            "FAL deliveries and first flights from Phil's Airline Fleet "
            "News (trade press). Published context; not a measurement by "
            "this project. Deliveries = New Deliveries rows whose origin "
            "airport is a FAL (BFM/TLS/YMX); first flights = 'made its "
            "first flight at <FAL>' sentences."
        ),
        "source": BASE,
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "coverage": {"from": min(dates) if dates else None,
                     "to": max(dates) if dates else None},
        "deliveries_total": len(deliveries),
        "first_flights_total": len(first_flights),
        "deliveries_by_month": {m: dict(c) for m, c in sorted(by_month.items())},
        "first_flights_by_month": {m: dict(c)
                                   for m, c in sorted(ff_by_month.items())},
        "deliveries": deliveries,
        "first_flights": first_flights,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--max-posts", type=int, default=0,
                    help="limit posts fetched (debug); 0 = all")
    args = ap.parse_args()

    urls = post_urls()
    if args.max_posts:
        urls = urls[:args.max_posts]
    posts = []
    for u in urls:
        key = hashlib.sha1(u.encode()).hexdigest()[:12]
        try:
            raw = fetch(u, f"post-{key}.html")
        except urllib.error.URLError as exc:
            print(f"warn: {u}: {exc}", file=sys.stderr)
            continue
        post = parse_post(raw)
        post["url"] = u
        posts.append(post)

    posts.sort(key=lambda p: p.get("date") or "")
    dates = [p["date"] for p in posts if p.get("date")]
    out = {
        "description": (
            "Phil's Airline Fleet News daily bulletin: New Deliveries and "
            "News entries (first flights, ferries, deliveries). Trade-press "
            "published context; not a measurement by this project."
        ),
        "source": BASE,
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "coverage": {"from": min(dates) if dates else None,
                     "to": max(dates) if dates else None,
                     "posts": len(posts)},
        "fal_airports": FAL_AIRPORTS,
        "posts": posts,
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, indent=1) + "\n")
    summary = summarise(posts)
    (OUT_DIR / "deliveries.json").write_text(json.dumps(summary, indent=1) + "\n")
    print(f"phils: {len(posts)} posts, coverage {out['coverage']} -> {OUT}")
    print(f"phils deliveries: {summary['deliveries_total']} FAL deliveries, "
          f"{summary['first_flights_total']} FAL first flights")
    return 0


if __name__ == "__main__":
    sys.exit(main())
