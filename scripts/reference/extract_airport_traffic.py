#!/usr/bin/env python3
"""Extract Toulouse-Blagnac published airport traffic (org-rhtz).

Reads the airport's own traffic press releases and records what they say, as
PUBLISHED CONTEXT. This is not a measurement by this project and must never be
used as a baseline or expressed as a completeness ratio.

WHY THAT RULE IS LOAD-BEARING
The releases report all commercial movements. This project counts ADS-B aircraft
inside a 30 km circle, on days carrying reconstructed O/D. Q3 2026 reported 15,549
commercial movements; a naive comparison against observed legs would read as a
coverage gap and is a category error. org-fbw3.34.3 had to delete a ratio row for
exactly this reason.

SOURCES: only Toulouse publishes parseable traffic releases. Peer Airbus sites
were probed and are unobtainable (Hamburg and AENA 404, data.gouv.fr has no
aviation-traffic datasets, DGAC traffic paths 404). The pages are French only;
no English version exists. Each figure keeps its original sentence.

Output: data/reference/toulouse-airport/traffic.json
Usage: python3 scripts/reference/extract_airport_traffic.py
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT_DIR = ROOT / "data" / "reference" / "toulouse-airport"
OUT = OUT_DIR / "traffic.json"
CACHE = OUT_DIR / "_cache"

BASE = "https://www.toulouse.aeroport.fr"

# One entry per published release. Slugs are stable once published, so they are
# recorded rather than discovered by crawling: a crawler on this site returns
# promo pages alongside traffic ones.
RELEASES = [
    ("2026-Q1",
     "/espace-presse/publications/1er-trimestre-2026-forte-dynamique-sur-paris-et-linternational-hors"),
    ("2026-Q2",
     "/espace-presse/publications/2eme-trimestre-2026-un-trafic-dynamique-tant-sur-linternational-que-le"),
    ("2026-Q3",
     "/espace-presse/publications/3eme-trimestre-2026-la-progression-du-trafic-se-confirme"),
    ("2025",
     "/espace-presse/publications/en-2025-evolution-du-trafic-contrastee-selon-les-destinations"),
]

UA = "toulouse-airbus-tracker/1.0 (research; contact via project repository)"


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _check_scheme(url: str) -> str:
    """Allow only https, and only to the publisher's own host.

    urllib will happily open file:, ftp: and custom schemes, so an unfiltered
    urlopen turns a configurable URL into local file read. These pages are
    https on one host, so nothing legitimate is lost by refusing the rest.
    """
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https":
        raise ValueError(f"refusing non-https URL: {url}")
    if parts.hostname != "www.toulouse.aeroport.fr":
        raise ValueError(f"refusing unexpected host: {parts.hostname}")
    return url


def fetch(url: str, cache_path: Path) -> str:
    """Fetch a page, caching the raw HTML so a re-run is reproducible.

    Falls back to the cache when the network is unavailable: a transient failure
    must not silently produce an empty reference file.
    """
    if cache_path.exists():
        return cache_path.read_text(encoding="utf-8", errors="ignore")
    # _check_scheme refuses anything that is not https on the publisher's own
    # host, so the open below can only reach that host over TLS.
    url = _check_scheme(url)
    # _check_scheme above has already refused anything that is not https on the
    # publisher's own host, so neither the scheme nor the target is free input.
    req = urllib.request.Request(          # noqa: S310
        url, headers={"User-Agent": UA})
    try:
        body = urllib.request.urlopen(req, timeout=30).read().decode(   # noqa: S310
            "utf-8", "ignore")
    except (urllib.error.URLError, OSError) as exc:
        print(f"  warning: cannot fetch {url}: {exc}", file=sys.stderr)
        return ""
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(body, encoding="utf-8")
    return body


def to_text(page: str) -> str:
    s = re.sub(r"<script.*?</script>|<style.*?</style>", " ", page, flags=re.S)
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", s)).split())


def _int(raw: str) -> int | None:
    digits = re.sub(r"[^\d]", "", raw)
    return int(digits) if digits else None


def _sentence(text: str, start: int, span: int = 260) -> str:
    """The source sentence around a figure match.

    Bounded rather than delimited by the nearest full stop: the pages carry
    navigation and browser-warning boilerplate containing dots ("Chrome.",
    "Edge"), and searching backwards for '.' reached into it and returned
    "Telecharger Chrome..." as the context for a passenger figure.
    """
    lo = max(0, start - 120)
    hi = min(len(text), start + span)
    return text[lo:hi].strip()


def parse_period(label: str, text: str) -> dict:
    """Extract the figures a release reports, keeping the French sentence."""
    out: dict = {"period": label}

    pax = re.search(r"([\d\s\u00a0]{6,})\s*passagers", text, re.I)
    if pax:
        out["passengers"] = _int(pax.group(1))
        out["passengers_sentence"] = _sentence(text, pax.start())

    # The movement figure follows phrases like "au nombre de 15 549".
    mov = re.search(
        r"mouvements?\s+commerciaux[^.]{0,80}?(?:au nombre de\s+)?"
        r"(\d[\d\s\u00a0]{2,})", text, re.I)
    if mov:
        out["commercial_movements"] = _int(mov.group(1))
        out["commercial_movements_sentence"] = _sentence(text, mov.start())

    freight = re.search(r"([\d\s\u00a0]{3,})\s*tonnes", text, re.I)
    if freight:
        out["freight_tonnes"] = _int(freight.group(1))

    bounds = re.search(
        r"p[ée]riode du (\d{2}/\d{2}/\d{4}) au (\d{2}/\d{2}/\d{4})", text)
    if bounds:
        d1, d2 = bounds.group(1), bounds.group(2)
        out["window"] = {"from": f"{d1[6:]}-{d1[3:5]}-{d1[:2]}",
                         "to": f"{d2[6:]}-{d2[3:5]}-{d2[:2]}"}

    pub = re.search(r"Publi[ée] le (\d{1,2} \w+ \d{4})", text)
    if pub:
        out["published_fr"] = pub.group(1)

    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--refresh", action="store_true",
                    help="ignore the cache and re-fetch every page")
    args = ap.parse_args()

    if args.refresh and CACHE.exists():
        for old in CACHE.glob("*.html"):
            old.unlink()

    records = []
    # Non-traffic releases (promo pieces) live at the same paths, so a release
    # that yields no figure is skipped and counted rather than stored blank.
    skipped = []
    for label, path in RELEASES:
        url = BASE + path
        cache_path = CACHE / (path.rstrip("/").split("/")[-1] + ".html")
        page = fetch(url, cache_path)
        if not page:
            skipped.append({"period": label, "reason": "unreachable"})
            continue
        rec = parse_period(label, to_text(page))
        if "passengers" not in rec and "commercial_movements" not in rec:
            skipped.append({"period": label, "reason": "no traffic figures"})
            continue
        rec["url"] = url
        rec["sha256"] = hashlib.sha256(page.encode("utf-8")).hexdigest()
        records.append(rec)

    if not records:
        print("no traffic releases could be parsed", file=sys.stderr)
        return 1

    payload = {
        "description": (
            "Toulouse-Blagnac airport traffic as published by the airport. "
            "Reference context only - NOT a measurement by this project."
        ),
        "generated_at": now_iso(),
        "airport": {"icao": "LFBO", "iata": "TLS",
                    "name": "Toulouse-Blagnac"},
        "source": {
            "publisher": "Aeroport Toulouse-Blagnac (press releases)",
            "language": "fr",
            "retrieved": now_iso(),
        },
        "periods": records,
        "skipped": skipped,
        "not_comparable_warning": (
            "These are airport-wide published counts. This project counts ADS-B "
            "aircraft inside a 30 km circle on days carrying reconstructed O/D. "
            "The two measure different things and must never be combined into a "
            "ratio, a coverage figure, or a baseline."
        ),
        "scope_note": (
            "LFBO only. Peer Airbus sites publish no reachable machine-readable "
            "traffic data: Hamburg and AENA returned 404, data.gouv.fr holds no "
            "aviation-traffic datasets, and DGAC traffic paths returned 404."
        ),
        "caveats": [
            "Published figures, not measurements by this site.",
            "Quarterly releases; not every period reports movements.",
            "French-language source; original sentences are retained with each "
            "figure so the extraction can be checked.",
        ],
    }

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, indent=2) + "\n")

    print(f"parsed {len(records)} release(s)"
          + (f", skipped {len(skipped)}" if skipped else ""))
    for r in records:
        print(f"  {r['period']:<8} pax={r.get('passengers')} "
              f"movements={r.get('commercial_movements')}")
    print(f"  wrote {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
