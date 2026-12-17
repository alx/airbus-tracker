#!/usr/bin/env python3
"""Generate one self-contained static detail page per aircraft at /aircraft/<hex>/.

Each page embeds the aircraft's registry record plus its complete event history
(as JSON in a <script type="application/json"> block) and renders client-side
with a tiny dependency-free script (static/js/detail.js) and stylesheet
(static/css/detail.css). No runtime fetch, no fingerprinted-asset path issues.

Inputs : site/static/data/aircraft.json, data/derived/events/events.csv
Output : site/static/aircraft/<hex>/index.html  (Hugo copies static/ -> public/)
"""
from __future__ import annotations

import csv
import json
import os
import shutil
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
from siteconfig import active_site  # site-scoped derived paths
_SITE = active_site()

# Public origin for canonical URLs and the sitemap. Override when the site
# moves; the default matches the deployed location so generated pages carry a
# correct absolute canonical even in a plain local build.
SITE_URL = os.environ.get(
    "TOULOUSE_SITE_URL",
    "https://girard-davila.net" + _SITE.base_path.rstrip("/"),
).rstrip("/")

SHELL = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__ · Toulouse Airbus Flow Tracker</title>
<meta name="description" content="__DESC__">
<link rel="canonical" href="__CANONICAL__">
<meta property="og:type" content="article">
<meta property="og:title" content="__TITLE__">
<meta property="og:description" content="__DESC__">
<meta property="og:url" content="__CANONICAL__">
<meta property="og:site_name" content="Toulouse Airbus Industrial Flow Tracker">
<meta property="og:image" content="__OGIMAGE__">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:image" content="__OGIMAGE__">
<meta name="robots" content="index,follow">
<meta name="color-scheme" content="light">
<meta name="theme-color" content="#ffffff">
<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='6' fill='%230b1220'/%3E%3Cpath d='M5 21 L16 7 L27 21 L16 16.5 Z' fill='%234da3ff'/%3E%3Ccircle cx='16' cy='24' r='2' fill='%23f0b429'/%3E%3C/svg%3E">
<link rel="stylesheet" href="../../css/detail.css">
<!-- Google tag (gtag.js) — same property as girard-davila.net -->
<script async src="https://www.googletagmanager.com/gtag/js?id=G-7D47B90KEJ"></script>
<script>
  window.dataLayer = window.dataLayer || [];
  function gtag(){dataLayer.push(arguments);}
  gtag('js', new Date());
  gtag('config', 'G-7D47B90KEJ');
</script>
</head>
<body class="is-detail">
<header class="site-header"><div class="wrap header-inner">
<a class="brand" href="../../"><strong>Toulouse Airbus</strong> <em>Industrial Flow Tracker</em></a>
<a class="back-link" href="../../aircraft/">&larr; All aircraft</a>
</div></header>
<section class="detail-cta"><div class="wrap">
<div class="cta">
<h2 class="cta-h">Get the daily Toulouse Airbus digest</h2>
<p class="cta-lead">One email a day with the previous day's observed activity around Toulouse-Blagnac &mdash; new airframes, test flights, Beluga movements and the fleet roll-up.</p>
<form class="cta-form" action="https://formspree.io/f/xjyrwwdg" method="POST">
<label class="cta-label" for="cta-email">Email address</label>
<div class="cta-field">
<input class="cta-input" id="cta-email" type="email" name="email" placeholder="you@example.com" autocomplete="email" required>
<input type="text" name="_gotcha" tabindex="-1" autocomplete="off" aria-hidden="true" class="cta-hp">
<input type="hidden" name="_subject" value="Toulouse Airbus daily digest — subscribe">
<input type="hidden" name="source" value="/aircraft/__HEX__/">
<button class="cta-submit" type="submit">Subscribe</button>
</div>
<p class="cta-note">Unsubscribe any time from a link in every email. ADS-B-derived observations, not official Airbus statistics.</p>
</form>
</div>
</div></section>
<main class="site-main"><div class="wrap">
<div id="detail" data-icao="__HEX__"></div>
</div></main>
<footer class="site-footer"><div class="wrap">
<p>ADS-B-derived data from the adsb.lol historical archive (ODbL). Not official Airbus flight data.</p>
</div></footer>
<script type="application/json" id="ac-data">__DATA__</script>
<script src="../../js/detail.js"></script>
</body>
</html>
"""

EVENT_FIELDS = ("date", "event_type", "callsign", "points", "min_dist_km")


def _num(value, cast):
    try:
        return cast(str(value).strip())
    except (TypeError, ValueError):
        return None


def compact_events(rows):
    out = []
    for row in rows:
        out.append({
            "date": row.get("date", ""),
            "type": row.get("event_type", ""),
            "callsign": row.get("callsign", ""),
            "points": _num(row.get("points"), int) or 0,
            "min_dist_km": _num(row.get("min_dist_km"), float),
        })
    return out


def esc(text):
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def main():
    ac_path = _SITE.static_data / "aircraft.json"
    events_csv = _SITE.derived / "events" / "events.csv"
    out = _SITE.static_root / "aircraft"

    if not ac_path.exists():
        print("aircraft.json missing; run export_site_data.py first", file=sys.stderr)
        return 1
    try:
        aircraft = json.loads(ac_path.read_text(encoding="utf-8"))["aircraft"]
    except (json.JSONDecodeError, KeyError, OSError) as exc:
        print(f"could not read aircraft.json: {exc}", file=sys.stderr)
        return 1

    # Per-aircraft itinerary (first/last seen, lifecycle periods, routes and
    # observations outside Toulouse). Loaded once and embedded per page: the
    # full itineraries.json is ~2 MB, far too heavy for a single detail page.
    itinerary: dict[str, dict] = {}
    itin_path = _SITE.static_data / "itineraries.json"
    if itin_path.exists():
        try:
            itin_doc = json.loads(itin_path.read_text(encoding="utf-8"))
            itinerary = {r["icao"]: r for r in itin_doc.get("aircraft", [])
                         if r.get("icao")}
        except (json.JSONDecodeError, OSError) as exc:
            print(f"could not read itineraries.json: {exc}", file=sys.stderr)

    by_icao = defaultdict(list)
    if events_csv.exists():
        with events_csv.open(newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                by_icao[row.get("icao", "")].append(row)

    # Clear pages from any previous tier build: an aircraft first seen inside
    # the recent window must not keep a page in the public build. Fail loudly
    # rather than serve stale pages from the wrong tier.
    if out.exists():
        try:
            shutil.rmtree(out)
        except OSError as exc:
            raise SystemExit(
                f"cannot clear stale aircraft pages in {out}: {exc}") from exc
    out.mkdir(parents=True, exist_ok=True)
    written = 0
    for rec in aircraft:
        icao = rec.get("icao")
        if not icao:
            continue
        payload = {
            "aircraft": rec,
            "events": compact_events(by_icao.get(icao, [])),
            "itinerary": itinerary.get(icao),
        }
        data = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/")
        reg = rec.get("registration") or icao
        actype = rec.get("actype") or ""
        title = esc(reg + (f" ({actype})" if actype else ""))
        # Absolute canonical/social metadata. Without these, 9k+ detail pages
        # were invisible to search engines and social previews.
        canonical = f"{SITE_URL}/aircraft/{icao}/"
        desc = (f"Observed activity for {reg}"
                + (f" ({actype})" if actype else "")
                + " around Toulouse-Blagnac: identity evidence, observations "
                  "and detected industrial events.")
        html = (SHELL.replace("__TITLE__", title)
                      .replace("__DESC__", esc(desc))
                      .replace("__CANONICAL__", canonical)
                      .replace("__OGIMAGE__", f"{SITE_URL}/img/social-preview.svg")
                      .replace("__HEX__", icao)
                      .replace("__DATA__", data))
        dest = out / icao
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "index.html").write_text(html, encoding="utf-8")
        written += 1

    # A <urls> sitemap for the detail pages. Hugo only enumerates its own
    # content, so these 9k+ generated pages were absent from the site sitemap
    # and effectively unindexable. It is written into the static tree so the
    # build ships it, and robots/head can point to it.
    sitemap = ["<?xml version=\"1.0\" encoding=\"UTF-8\"?>",
               '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for rec in aircraft:
        icao = rec.get("icao")
        if not icao:
            continue
        sitemap.append(f"  <url><loc>{SITE_URL}/aircraft/{icao}/</loc></url>")
    sitemap.append("</urlset>")
    map_path = _SITE.static_root / "aircraft-sitemap.xml"
    map_path.parent.mkdir(parents=True, exist_ok=True)
    map_path.write_text("\n".join(sitemap) + "\n", encoding="utf-8")
    print(f"wrote {written} aircraft detail pages to {out}")
    print(f"wrote {written}-entry sitemap to {map_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
