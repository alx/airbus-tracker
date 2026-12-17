#!/usr/bin/env python3
"""Build the multi-site portal page at /airbus-monitoring/.

Lists each tracked airport with its headline numbers and a link to its own
site. The numbers come from each site's generated indicators.json, so the
portal stays in step with the sites without a second place to edit.

Usage: python3 scripts/processing/build_portal.py --out <dir>
Output: <dir>/index.html
"""
from __future__ import annotations

import argparse
import html
import json
from pathlib import Path

import siteconfig as sc

ROOT = Path(__file__).resolve().parents[2]

# The cards shown on the portal, in order. Beluga is Toulouse-only, so a site
# without beluga simply has no such card in its indicators.json.
CARDS = [
    ("unique_aircraft", "Aircraft observed"),
    ("airbus_candidates", "Aircraft with industrial activity"),
    ("new_aircraft", "Aircraft first observed"),
    ("test_movements", "Candidate test-flight movements"),
    ("beluga_movements", "Beluga transport movements"),
]


def site_stats(site) -> dict | None:
    """Headline numbers for one site, or None when it has no data yet."""
    path = site.static_data / "indicators.json"
    if not path.exists():
        return None
    try:
        doc = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None
    cards = {c["key"]: c["value"] for c in doc.get("cards", [])}
    rp = doc.get("reporting_period") or {}
    return {
        "cards": cards,
        "first": rp.get("first_date"),
        "last": rp.get("last_date"),
        "coverage": rp.get("coverage_pct"),
    }


def esc(v) -> str:
    return html.escape(str(v if v is not None else ""))


def build_html(sites: list[dict]) -> str:
    rows = []
    for s in sites:
        stats = s["stats"]
        base = s["base_path"].rstrip("/")
        if stats:
            items = "".join(
                f'<li><span class="k">{esc(label)}</span>'
                f'<span class="v">{esc(f"{stats["cards"].get(key, "—"):,}" if isinstance(stats["cards"].get(key), int) else stats["cards"].get(key, "—"))}</span></li>'
                for key, label in CARDS if key in stats["cards"]
            )
            window = ""
            if stats.get("first"):
                window = (f'<p class="window">Observed {esc(stats["first"])} – '
                          f'{esc(stats["last"])}'
                          + (f' · {esc(stats["coverage"])}% coverage'
                             if stats.get("coverage") is not None else "")
                          + "</p>")
            body = f'<ul class="stats">{items}</ul>{window}'
        else:
            body = '<p class="nodata">No data ingested yet.</p>'
        rows.append(f'''
    <a class="site" href="{esc(base)}/">
      <h2>{esc(s["name"])} <span>{esc(s["icao"])}</span></h2>
      <p class="programmes">{esc(", ".join(s["programmes"]))}</p>
      {body}
      <span class="go">Open the {esc(s["short_name"])} tracker →</span>
    </a>''')

    return f'''<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Airbus Monitoring</title>
<meta name="description" content="ADS-B derived observation of Airbus industrial activity, by site.">
<style>
  :root {{ color-scheme: light dark; }}
  body {{ font: 15px/1.5 system-ui, sans-serif; margin: 0; padding: 2rem 1rem;
         background: #f6f7f9; color: #16202c; }}
  @media (prefers-color-scheme: dark) {{
    body {{ background: #0e1620; color: #e2e8f0; }}
    .site {{ background: #16202c; border-color: #243044; }}
    .site .k, .window, .programmes {{ color: #94a3b8; }}
  }}
  .wrap {{ max-width: 860px; margin: 0 auto; }}
  h1 {{ font-size: 1.6rem; margin: 0 0 .25rem; }}
  .lede {{ color: #64748b; margin: 0 0 2rem; }}
  .site {{ display: block; text-decoration: none; color: inherit;
           background: #fff; border: 1px solid #d8dee7; border-radius: 10px;
           padding: 1.1rem 1.25rem; margin-bottom: 1rem; }}
  .site:hover {{ border-color: #4da3ff; }}
  .site h2 {{ font-size: 1.15rem; margin: 0 0 .15rem; }}
  .site h2 span {{ font-size: .8rem; font-weight: 500; color: #64748b;
                   font-family: ui-monospace, monospace; }}
  .programmes {{ margin: 0 0 .6rem; font-size: .85rem; color: #64748b; }}
  .stats {{ list-style: none; margin: 0; padding: 0;
            display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
            gap: .25rem 1rem; }}
  .stats li {{ display: flex; justify-content: space-between; gap: .5rem;
               font-size: .9rem; }}
  .stats .k {{ color: #64748b; }}
  .stats .v {{ font-variant-numeric: tabular-nums; font-weight: 600; }}
  .window {{ margin: .6rem 0 0; font-size: .82rem; color: #64748b; }}
  .nodata {{ margin: .4rem 0 0; font-size: .9rem; color: #94a3b8; }}
  .go {{ display: inline-block; margin-top: .7rem; font-size: .88rem;
         color: #2563eb; }}
  footer {{ margin-top: 2rem; font-size: .8rem; color: #64748b; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>Airbus Monitoring</h1>
  <p class="lede">ADS-B derived observation of Airbus industrial activity, by site.
     Independent research: not affiliated with or endorsed by Airbus.</p>
  {''.join(rows)}
  <footer>Source: adsb.lol historical archive (ODbL 1.0). Absence of a recorded
     observation does not establish absence of activity.</footer>
</div>
</body>
</html>
'''


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", required=True, help="directory to write index.html into")
    args = ap.parse_args()

    sites = []
    for sid in sc.site_ids():
        site = sc.load_site(sid)
        sites.append({
            "id": site.id,
            "name": site.name,
            "short_name": site.short_name,
            "icao": site.icao,
            "programmes": site.programmes,
            "base_path": site.base_path,
            "stats": site_stats(site),
        })

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "index.html").write_text(build_html(sites))

    ready = [s["id"] for s in sites if s["stats"]]
    print(f"portal: {len(sites)} site(s), with data: {', '.join(ready) or 'none'}")
    print(f"wrote {(out / 'index.html')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
