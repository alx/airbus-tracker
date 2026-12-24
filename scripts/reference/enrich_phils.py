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

Matching is conservative: event-local registrations must resolve to one
registry aircraft without a conflicting date, site or MSN in the source.
Reused registrations, contradictory rows and legacy paragraph-level rows
are left unmatched; these are retrospective annotations, not ground truth.

Output: data/derived/aircraft/first-flights.json (site-scoped; also read by
export_site_data.py to annotate aircraft.json and the aircraft pages).
Usage: python3 scripts/reference/enrich_phils.py
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PHILS = ROOT / "data/reference/phils/deliveries.json"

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
    by_reg: dict[str, set[str]] = {}
    for rec in registry:
        reg = rec.get("registration")
        if reg and rec.get("icao"):
            by_reg.setdefault(reg, set()).add(rec["icao"])

    # A test registration can be recycled. If the source itself assigns one
    # registration to multiple first-flight identities, no registration-only
    # match can resolve it. Legacy paragraph-level rows lack this provenance.
    rows = [ff for ff in phils.get("first_flights", [])
            if "test_registration" in ff and ff.get("source_url")
            and ff.get("date") and ff.get("msn") and ff.get("site")]
    identities: dict[str, set[tuple]] = {}
    for ff in rows:
        identity = (ff["date"], ff["site"], ff["msn"])
        for reg in (ff.get("test_registration"), ff.get("registration")):
            if reg:
                identities.setdefault(reg, set()).add(identity)

    candidates: dict[str, list[dict]] = {}
    for ff in rows:
        regs = [reg for reg in (ff.get("test_registration"), ff.get("registration"))
                if reg]
        matched = [(reg, by_reg[reg]) for reg in regs if reg in by_reg]
        if not matched or any(len(ids) != 1 or len(identities[reg]) != 1
                              for reg, ids in matched):
            continue
        icaos = set().union(*(ids for _, ids in matched))
        if len(icaos) != 1:
            continue
        icao = next(iter(icaos))
        candidates.setdefault(icao, []).append({
            "date": ff["date"], "site": ff["site"], "msn": ff["msn"],
            "evidence": ff.get("text", ""),
            "source": "philsairlinefleetnews.co.uk",
            "source_url": ff["source_url"],
            "matched_on": matched[0][0],
        })

    # Avoid first-wins matches for contradictory first flights.
    return {icao: matches[0] for icao, matches in candidates.items()
            if len({(m["date"], m["site"], m["msn"]) for m in matches}) == 1}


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
