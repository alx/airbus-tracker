#!/usr/bin/env python3
"""Weekly intelligence briefing: generate a reviewable digest (org-fbw3.19).

Produces a ready-to-copy briefing of notable observed activity from the already
computed datasets. It DELIBERATELY does not send anything: the owner reads the
address list from Formspree and mails the briefing themselves.

Two formats from one pass:
  data/derived/briefing/briefing-<from>-<to>.md   human-reviewable Markdown
  site/static/data/briefing.json                  machine-readable summary

Every figure comes from the generated datasets, and the copy states what is
measured rather than why it happened. A quiet week says so; it does not invent
a story.

Usage:
  python3 scripts/processing/generate_briefing.py            # last 7 days
  python3 scripts/processing/generate_briefing.py --days 30
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

from siteconfig import active_site
_SITE = active_site()
HOME = active_site().icao
DATA = ROOT / "site" / "static" / "data"
OUT_MD_DIR = _SITE.derived / "briefing"
OUT_JSON = DATA / "briefing.json"


def load(name: str, default):
    try:
        return json.loads((DATA / name).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def fmt(n) -> str:
    if n is None:
        return "—"
    try:
        return f"{int(n):,}".replace(",", " ")
    except (TypeError, ValueError):
        return str(n)


def build(days: int) -> tuple[str, dict]:
    daily = load("daily.json", {})
    anomalies = load("anomalies.json", {"anomalies": []})
    routes = load("routes.json", {})
    background = load("background.json", {})
    itineraries = load("itineraries.json", {"aircraft": []})
    beluga = load("beluga_tracking.json", {})

    dates = daily.get("dates") or []
    if not dates:
        return "", {"error": "no daily series available"}

    end = date.fromisoformat(dates[-1])
    start = end - timedelta(days=days - 1)
    lo, hi = start.isoformat(), end.isoformat()

    window = [i for i, d in enumerate(dates) if lo <= d <= hi]

    def series(key):
        vals = daily.get(key) or []
        return [vals[i] for i in window if i < len(vals) and vals[i] is not None]

    def total(key) -> int:
        return sum(series(key))

    # --- what the window looks like ------------------------------------
    aircraft_days = series("unique_aircraft")
    mean_aircraft = round(sum(aircraft_days) / len(aircraft_days), 1) if aircraft_days else None

    period_anoms = [a for a in anomalies.get("anomalies", [])
                    if lo <= a.get("date", "") <= hi]
    # Industrial signals first: those are the interesting ones.
    industrial = [a for a in period_anoms
                  if a.get("series") in ("test_flight_candidates",
                                         "beluga_movements", "airbus_candidates")]
    industrial.sort(key=lambda a: -abs(a.get("deviation") or 0))

    # Aircraft first observed inside the window.
    newly = [r for r in itineraries.get("aircraft", [])
             if lo <= (r.get("first_observed") or "") <= hi]
    newly.sort(key=lambda r: (r.get("category") or "", r.get("registration") or ""))

    # Airbus industrial links observed.
    site_links = routes.get("airbus_site_links") or []
    tls_conn = routes.get("toulouse_connections") or []

    payload = {
        "generated_at": now_iso(),
        "window": {"from": lo, "to": hi, "days": len(window)},
        "totals": {
            "airbus_related_aircraft_days": total("airbus_candidates"),
            "test_flight_candidate_days": total("test_flight_candidates"),
            "beluga_movements": total("beluga_movements"),
            "aircraft_observed_days": total("unique_aircraft"),
            "mean_aircraft_per_day": mean_aircraft,
        },
        "anomalies": len(period_anoms),
        "industrial_anomalies": industrial[:5],
        "newly_observed": len(newly),
        "newly_observed_sample": [
            {"icao": r.get("icao"), "registration": r.get("registration"),
             "actype": r.get("actype"), "category": r.get("category"),
             "first_seen": r.get("first_observed")}
            for r in newly[:8]
        ],
        "airbus_site_links": site_links[:5],
        "beluga_aircraft": beluga.get("n_beluga"),
        "toulouse_top_connections": tls_conn[:5],
        "background": background.get("window"),
    }

    # --- Markdown briefing --------------------------------------------
    L: list[str] = []
    L.append(f"# Toulouse Airbus Intelligence Briefing — {lo} to {hi}")
    L.append("")
    L.append("Independent analysis from publicly available ADS-B observations. "
             "Not official Airbus information.")
    L.append("")
    L.append(f"Reporting window: **{len(window)} day(s)**. "
             f"Mean {fmt(mean_aircraft)} aircraft observed per day.")
    L.append("")
    L.append("## At a glance")
    L.append("")
    L.append("| Indicator | Observed in this window |")
    L.append("| --- | --- |")
    L.append(f"| Aircraft with industrial activity (aircraft-days) | {fmt(payload['totals']['airbus_related_aircraft_days'])} |")
    L.append(f"| Candidate test-flight aircraft-days | {fmt(payload['totals']['test_flight_candidate_days'])} |")
    L.append(f"| Beluga flight days | {fmt(payload['totals']['beluga_movements'])} |")
    L.append(f"| Aircraft first observed in Toulouse | {fmt(len(newly))} |")
    L.append("")

    L.append("## Notable patterns")
    L.append("")
    if industrial:
        for a in industrial[:5]:
            L.append(f"- **{a['date']}** — {a.get('description', '')}.")
    else:
        L.append("- No industrial-activity day in this window deviated from the "
                 "trailing four-week baseline by more than the detection "
                 "threshold. A quiet week is reported as quiet.")
    L.append("")

    L.append("## Aircraft first observed")
    L.append("")
    if newly:
        L.append(f"{len(newly)} airframe(s) first appeared in the Toulouse archive "
                 "during this window. A first observation means the aircraft "
                 "entered our ADS-B record here; it does not prove the aircraft "
                 "is newly built.")
        L.append("")
        L.append("| Registration | Type | Category | First seen |")
        L.append("| --- | --- | --- | --- |")
        for r in newly[:8]:
            L.append(f"| {r.get('registration') or r.get('icao')} | "
                     f"{r.get('actype') or '—'} | {r.get('category') or '—'} | "
                     f"{r.get('first_seen')} |")
        if len(newly) > 8:
            L.append(f"| … | | | {len(newly) - 8} more |")
    else:
        L.append("No aircraft was observed for the first time during this window.")
    L.append("")

    L.append("## Airbus industrial links")
    L.append("")
    if site_links:
        # Collapse A->B and B->A into one undirected link, and never report a
        # site paired with itself: taking e["to"] blindly printed
        # "Toulouse <-> LFBO" because LFBO can be either end of the pair.
        paired: dict[tuple[str, str], int] = {}
        for e in site_links:
            a, b = e["from"], e["to"]
            if a == b:
                continue
            key = tuple(sorted((a, b)))
            paired[key] = paired.get(key, 0) + int(e["count"])
        for (a, b), n in sorted(paired.items(), key=lambda kv: -kv[1])[:5]:
            # One end is Toulouse; report the OTHER end. If neither is Toulouse
            # (an inter-site link such as EDHI <-> LEGT) name both.
            if a == HOME:
                label = b
            elif b == HOME:
                label = a
            else:
                label = f"{a} ↔ {b}"
                L.append(f"- {label} — {n} detected movement(s)")
                continue
            L.append(f"- Toulouse ↔ {label} — {n} detected movement(s)")
    else:
        L.append("No movement between Toulouse and another Airbus industrial site "
                 "was observed in the processed data.")
    L.append("")
    if tls_conn:
        top = ", ".join(f"{c['airport']} ({c['count']})" for c in tls_conn[:5])
        L.append(f"Most frequent Toulouse connections: {top}.")
        L.append("")

    if payload["background"]:
        bg = payload["background"]
        L.append("## Context")
        L.append("")
        L.append(f"Airbus-related aircraft were {bg.get('airbus_share_pct')}% of all "
                 f"aircraft observed across the whole processed window. This is an "
                 f"observed-data ratio, not an official airport traffic share: the "
                 f"denominator depends on ADS-B coverage.")
        L.append("")

    industrial_data = load("industrial.json", {})
    if industrial_data.get("as_of") == hi:
        payload["pipeline"] = industrial_data["briefing"]
        L.extend(["## Observed production candidates", ""])
        for key in ("active", "aged", "inactive"):
            L.append(f"- {key.capitalize()} at period end: {fmt(payload['pipeline']['metrics'][key])}")
        L.extend(["", "Aged means over 30 days since first local test. Inactive means more than 14 days without a local movement. Coverage limits apply.", ""])
    L.append("---")
    L.append("")
    L.append("All figures are generated from the published datasets. Candidate "
             "test flights are ADS-B-derived candidates, not official flight-test "
             "statistics. An absent observation means the aircraft was not seen, "
             "not that it was not there.")
    L.append("")

    return "\n".join(L), payload


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--days", type=int, default=7,
                    help="window length in days (default 7)")
    args = ap.parse_args()

    md, payload = build(max(1, args.days))
    if not md:
        print(f"cannot build briefing: {payload.get('error', 'unknown')}",
              file=sys.stderr)
        return 1

    lo, hi = payload["window"]["from"], payload["window"]["to"]
    OUT_MD_DIR.mkdir(parents=True, exist_ok=True)
    md_path = OUT_MD_DIR / f"briefing-{lo}-{hi}.md"
    md_path.write_text(md, encoding="utf-8")

    payload["markdown_path"] = str(md_path.relative_to(ROOT))
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(payload, indent=2) + "\n")

    print(f"briefing {lo}..{hi}: {payload['anomalies']} anomaly day(s), "
          f"{payload['newly_observed']} newly observed aircraft")
    print(f"  wrote {md_path.relative_to(ROOT)}")
    print(f"  wrote {OUT_JSON.relative_to(ROOT)}")
    print("  NOTE: nothing is sent. Copy the Markdown into your mail client.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
