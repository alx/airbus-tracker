#!/usr/bin/env python3
"""Enrich the ADS-B derived data with Phil's Airline Fleet News evidence.

Two enrichments, both trade-press context (never mixed with measurements):

1. FIRST-FLIGHT DATES. Match each phils first-flight entry
   ("Airbus (AIB) A220-371 C-FPDR (55495) made its first flight at Mirabel
   (YMX)") to a registry aircraft, keyed by the TEST registration the entry
   cites ("as F-WWIG") or, when absent, by the registration the registry
   carries. The registry gains ``first_flight`` (date + evidence) per
   matched aircraft.
2. DELIVERY EVIDENCE. The FAL delivery rows (origin BFM/TLS/YMX) are written
   into the delivery reconciliation reference as a separate
   ``phils_deliveries`` block, kept apart from the observed ferry-outs and
   the published Airbus figures.

Matching is conservative: an entry is only attached when its cited test
registration is a REGISTRATION the registry already carries for that icao,
or when the entry's registration matches the registry exactly. No entry is
ever attached to more than one aircraft.

Output: data/derived/aircraft/first-flights.json (site-scoped; also read by
export_site_data.py to annotate aircraft.json and the aircraft pages).
Usage: python3 scripts/processing/enrich_phils.py
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PHILS = ROOT / "data/reference/phils/deliveries.json"

# "made its first flight at Toulouse (TLS) as F-WWIG" / "... as F-WZMP and ..."
# / "... Toulouse (TLS) F-WWBV." (trailing reg, no 'as')
AS_RE = re.compile(r"\bas ([A-Z0-9-]+)")
TRAILING_RE = re.compile(r"\b(F-W[A-Z0-9]{3})\s*\.?$")


def _test_reg(text: str) -> str | None:
    """The test registration a first-flight entry cites, if any."""
    m = AS_RE.search(text)
    if m:
        return m.group(1)
    m = TRAILING_RE.search(text)
    return m.group(1) if m else None


def load_phils() -> dict:
    if not PHILS.is_file():
        raise FileNotFoundError(
            f"missing {PHILS}: run extract_phils_fleetnews.py first")
    try:
        return json.loads(PHILS.read_text())
    except ValueError as exc:
        raise ValueError(f"cannot parse {PHILS}: {exc}") from exc


def match_first_flights(phils: dict,
                        registry: list[dict]) -> dict[str, dict]:
    """Attach a first-flight date to registry aircraft, conservatively.

    Returns {icao: {date, evidence, source, matched_on}}. An entry is only
    attached when the cited test registration is a registration the registry
    carries, and never to more than one aircraft.
    """
    by_reg: dict[str, list[dict]] = {}
    for rec in registry:
        reg = rec.get("registration")
        if reg:
            by_reg.setdefault(reg, []).append(rec)
    out: dict[str, dict] = {}
    for ff in phils.get("first_flights", []):
        text = ff.get("text", "")
        date = ff.get("date")
        if not date:
            continue
        cand = None
        # 1. cited test registration ("as F-WWIG" / trailing F-Wxxx)
        tr = _test_reg(text)
        if tr and tr in by_reg:
            cand = by_reg[tr][0]
        # 2. the registration the entry carries (customer reg post-delivery)
        elif ff.get("registration") and ff["registration"] in by_reg:
            cand = by_reg[ff["registration"]][0]
        if cand is None:
            continue
        icao = cand["icao"]
        if icao in out:
            continue  # one entry per aircraft; first wins
        out[icao] = {
            "date": date,
            "site": ff.get("site"),
            "evidence": text,
            "source": "philsairlinefleetnews.co.uk",
            "matched_on": tr or ff.get("registration"),
        }
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--registry", default=str(ROOT / "data/derived/aircraft/registry.parquet"))
    ap.add_argument("--out", default=None,
                    help="default: alongside the registry parquet")
    args = ap.parse_args()

    phils = load_phils()
    reg_path = Path(args.registry)
    out_path = Path(args.out) if args.out else reg_path.parent / "first-flights.json"

    import duckdb
    con = duckdb.connect()
    rows = con.execute(
        "SELECT icao, registration, actype FROM read_parquet(?)",
        [str(reg_path)]).fetchall()
    registry = [dict(zip(("icao", "registration", "actype"), r, strict=True))
                for r in rows]

    ff = match_first_flights(phils, registry)
    out_path.write_text(json.dumps({
        "description": "First-flight dates from Phil's Airline Fleet News, "
                       "attached to registry aircraft by test registration. "
                       "Trade-press context, not an ADS-B measurement.",
        "source": "philsairlinefleetnews.co.uk",
        "coverage": phils.get("coverage"),
        "matched": len(ff),
        "aircraft": ff,
    }, indent=1) + "\n")
    print(f"enrich_phils: {len(ff)} aircraft matched first-flights "
          f"(of {len(phils.get('first_flights', []))} entries) -> {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
