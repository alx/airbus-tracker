#!/usr/bin/env python3
"""Airport route network from observed origins and destinations (org-fbw3.11).

Turns the per-day O/D pairs into a graph: airports are nodes, detected
movements are edges. Toulouse is the hub; Airbus industrial sites (Hamburg
Finkenwerder, Getafe, Bremen, Seville, Mobile, Tianjin, Mirabel) are tagged as
such so the network can answer the question the review poses — how Toulouse
connects to the rest of the Airbus industrial system.

Edges are labelled as OBSERVED movements only. A missing edge means "not seen
in this dataset", never "does not exist": ADS-B coverage is incomplete and the
archive is days short.

Output: site/static/data/routes.json
Usage: python3 scripts/processing/calculate_routes.py --tier subscriber
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

import duckdb  # pyright: ignore[reportMissingImports]

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tiering import add_tier_args, is_public_date, resolve_cutoff  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
from siteconfig import active_site
_SITE = active_site()
HOME = _SITE.icao
DAILY = _SITE.derived / "legs" / "*.parquet"
AIRPORTS = ROOT / "data" / "reference" / "airports.json"
OUT = ROOT / "site" / "static" / "data" / "routes.json"

MAX_MATCH_KM = 8.0
# The home site comes from config/sites.yaml (SITE env var, else the
# configured default), so this script is not tied to Toulouse.

# Airbus industrial sites. Tagged so a Toulouse-centric view can highlight them
# instead of treating them as generic European traffic.
AIRBUS_SITES = {
    "LFBO": ("Toulouse-Blagnac", "FR", "Final assembly (A320/A330/A350)"),
    "EDHI": ("Hamburg-Finkenwerder", "DE", "Final assembly (A320 family)"),
    "LEGT": ("Getafe", "ES", "Final assembly (A400M) / Airbus DS"),
    "EDDW": ("Bremen", "DE", "Wing assembly"),
    "LEZL": ("Seville", "ES", "Final assembly (A400M) / DS"),
    "KBFM": ("Mobile", "US", "Final assembly (A220/A320)"),
    "ZBTJ": ("Tianjin", "CN", "Final assembly (A320 Asia)"),
    "CYMX": ("Mirabel", "CA", "A220 site"),
    "LFBF": ("Toulouse-Francazal", "FR", "Toulouse test/transport airfield"),
}


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def load_airports() -> dict[str, dict]:
    try:
        data = json.loads(AIRPORTS.read_text())
    except (OSError, json.JSONDecodeError):
        return {}
    return {a["icao"]: a for a in data if a.get("icao")}


def tight(code, dist) -> bool:
    return code is not None and (dist is None or dist <= MAX_MATCH_KM)


def collect(con, cutoff: str | None) -> list[tuple[str, str, dict]]:
    """(dep, arr, row) for every day where both ends are known and differ."""
    rows = con.execute(
        """
        SELECT date, icao, actype,
               last_dep_airport, last_dep_country, arr_airport, arr_country,
               arr_dist_km, dep_dist_km, arr_in_region
        FROM read_parquet(?, union_by_name = true)
        WHERE last_dep_airport IS NOT NULL AND arr_airport IS NOT NULL
          AND last_dep_airport <> arr_airport
        """,
        [str(DAILY)],
    ).fetchall()
    cols = [d[0] for d in con.description]
    out = []
    for r in rows:
        rec = dict(zip(cols, r, strict=True))
        if not is_public_date(rec.get("date"), cutoff):
            continue
        if not tight(rec["last_dep_airport"], rec.get("dep_dist_km")):
            continue
        if not tight(rec["arr_airport"], rec.get("arr_dist_km")):
            continue
        out.append((rec["last_dep_airport"], rec["arr_airport"], rec))
    return out


def build(moves: list[tuple[str, str, dict]], airports: dict[str, dict]) -> dict:
    edge_count: Counter = Counter()
    edge_actype: dict[tuple[str, str], Counter] = defaultdict(Counter)
    edge_regions: dict[tuple[str, str], set] = defaultdict(set)
    node_deg: Counter = Counter()

    for dep, arr, rec in moves:
        edge_count[(dep, arr)] += 1
        edge_actype[(dep, arr)][rec.get("actype") or "unknown"] += 1
        edge_regions[(dep, arr)].add(bool(rec.get("arr_in_region")))
        node_deg[dep] += 1
        node_deg[arr] += 1

    def node(code: str) -> dict:
        a = airports.get(code, {})
        site = AIRBUS_SITES.get(code)
        return {
            "icao": code,
            "iata": a.get("iata") or "",
            "name": site[0] if site else (a.get("name") or code),
            "country": (site[1] if site else a.get("cc")) or "",
            "lat": a.get("lat"),
            "lon": a.get("lon"),
            "airbus_site": bool(site),
            "airbus_role": site[2] if site else None,
            "movements": node_deg.get(code, 0),
        }

    nodes = [node(c) for c in node_deg]
    nodes.sort(key=lambda n: -n["movements"])

    edges = [{
        "from": dep,
        "to": arr,
        "count": n,
        "actypes": dict(edge_actype[(dep, arr)].most_common(5)),
        # True when the arrival was inside the 30 km observation circle.
        "arrival_in_region": all(edge_regions[(dep, arr)]),
    } for (dep, arr), n in edge_count.most_common()]

    # Toulouse-centric view: every airport directly connected to LFBO.
    toulouse = [e for e in edges if e["from"] == HOME or e["to"] == HOME]
    toulouse_partners: Counter = Counter()
    for e in toulouse:
        other = e["to"] if e["from"] == HOME else e["from"]
        toulouse_partners[other] += e["count"]

    # Links between Airbus industrial sites. Toulouse is itself a site, so it
    # must be excluded from the test: otherwise every Toulouse edge qualifies and
    # the list is just the whole network. What matters is a connection between
    # two distinct sites (e.g. Toulouse <-> Hamburg-Finkenwerder).
    def _other_site(code: str) -> bool:
        return code in AIRBUS_SITES and code != HOME

    airbus_links = [e for e in edges
                    if (_other_site(e["from"]) or _other_site(e["to"]))
                    and (e["from"] == HOME or e["to"] == HOME
                         or (_other_site(e["from"]) and _other_site(e["to"])))]

    return {
        "description": (
            "Airport route network from observed origins and destinations. "
            "An edge is a detected movement. A missing edge means 'not "
            "observed in this dataset', never 'does not exist'."
        ),
        "generated_at": now_iso(),
        "max_match_km": MAX_MATCH_KM,
        "home": HOME,
        "observed_movements": len(moves),
        "node_count": len(nodes),
        "edge_count": len(edges),
        "nodes": nodes,
        "edges": edges[:400],
        "toulouse_connections": [{
            "airport": code,
            "count": n,
            **{k: v for k, v in node(code).items()
               if k in ("name", "country", "airbus_site", "airbus_role")},
        } for code, n in toulouse_partners.most_common(60)],
        "airbus_site_links": airbus_links[:100],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    add_tier_args(ap)
    args = ap.parse_args()
    cutoff = resolve_cutoff(args)

    con = duckdb.connect()
    moves = collect(con, cutoff)
    airports = load_airports()
    payload = build(moves, airports)
    payload["tier"] = args.tier

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, indent=2) + "\n")

    print(f"routes: {payload['observed_movements']} movements, "
          f"{payload['node_count']} airports, {payload['edge_count']} edges")
    if payload["toulouse_connections"]:
        top = ", ".join(f"{c['airport']}({c['count']})"
                        for c in payload["toulouse_connections"][:5])
        print(f"  Toulouse connections: {top}")
    sites = [c for c in payload["toulouse_connections"] if c["airbus_site"]]
    if sites:
        print("  Airbus sites connected to Toulouse: "
              + ", ".join(f"{c['airport']}({c['count']})" for c in sites))
    print(f"  wrote {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
