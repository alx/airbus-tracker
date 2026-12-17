#!/usr/bin/env python3
"""Per-day movement replay: O/D legs and airport-to-airport flows (org-fbw3.17).

For a chosen day, shows every reconstructed departure/arrival leg plus the
airport-to-airport flows on that date.

THE COVERAGE GUARD, which is the point of this script
Only days carrying reconstructed O/D can be replayed. While the reparse is in
progress that is a subset of the archive, so the output carries the explicit list
of replayable days and a reason for every unavailable one. A day selector that
silently returns "no movements" for a day that was never processed would present
a data gap as an absence of activity - the same mistake this project avoids for
unobserved airports.

Output: site/static/data/replay.json
Usage: python3 scripts/processing/calculate_replay.py --tier subscriber
"""
from __future__ import annotations

import argparse
import glob
import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import polars as pl  # pyright: ignore[reportMissingImports]
from tiering import add_tier_args, is_public_date, resolve_cutoff

ROOT = Path(__file__).resolve().parents[2]
from siteconfig import active_site
_SITE = active_site()
HOME = _SITE.icao
DAILY = _SITE.derived / "daily"
AIRPORTS = ROOT / "data" / "reference" / "airports.json"
OUT = ROOT / "site" / "static" / "data" / "replay.json"

# The home site comes from config/sites.yaml (SITE env var, else the
# configured default), so this script is not tied to Toulouse.
# Flows below this are dropped from the per-day list to keep the file small; the
# legs themselves are all retained.
MIN_FLOW = 1


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def day_files() -> list[Path]:
    return [Path(p) for p in sorted(glob.glob(str(DAILY / "*.parquet")))
            if ".points." not in p]


def has_od(path: Path) -> bool:
    """Does this day carry the O/D columns at all?"""
    try:
        return "dep_airport" in pl.read_parquet(path).collect_schema().names()
    except Exception as exc:                                  # noqa: BLE001
        print(f"  warning: cannot read {path.name}: {exc}")
        return False


def replayable_days(
        cutoff: str | None,
    ) -> tuple[list[Path], list[dict], int]:
    """Split the archive into days that can be replayed and days that cannot.

    Every excluded day gets a reason, so the interface can explain itself rather
    than appearing to hold no activity.
    """
    ready: list[Path] = []
    blocked: list[dict] = []
    withheld_count = 0
    coverage = json.loads((ROOT / "site/static/api/v1/coverage.json").read_text())
    for path in day_files():
        day = path.name[:10]
        if not is_public_date(day, cutoff):
            # Do NOT record the date. A public build must not enumerate the
            # withheld window; naming those days IS the leak. The count is kept
            # so coverage stays honest without disclosing which days are hidden.
            withheld_count += 1
            continue
        if coverage.get(day) in ("summary", "full"):
            ready.append(DAILY.parent / "legs" / path.name)
        else:
            blocked.append({"date": day,
                            "reason": "no usable origin/destination evidence for "
                                      "this day (upstream release incomplete)"})
    return ready, blocked, withheld_count


def airport_names() -> dict[str, str]:
    try:
        rows = json.loads(AIRPORTS.read_text())
    except (OSError, json.JSONDecodeError):
        return {}
    return {r.get("icao"): r.get("name") for r in rows if r.get("icao")}


def build_day(path: Path, names: dict[str, str]) -> dict:
    """Legs and flows for one day. Pure apart from the single parquet read."""
    df = pl.read_parquet(path)
    cols = [c for c in ("date", "icao", "actype", "dep_airport", "arr_airport",
                        "dep_ts", "arr_ts") if c in df.columns]
    df = df.select(cols)
    legs = df.filter(
        pl.col("dep_airport").is_not_null()
        & pl.col("arr_airport").is_not_null()
        # dep == arr is NOT a flight: the airframe stayed put at one airport and
        # this row is a position observation. Counting those as legs inflates the
        # replay with self-loops (86% of one sample day) and makes every flow
        # pair meaningless.
        & (pl.col("dep_airport") != pl.col("arr_airport")))

    rows = []
    for r in legs.iter_rows(named=True):
        rows.append({
            "icao": r.get("icao"),
            "type": r.get("actype"),
            "from": r.get("dep_airport"),
            "to": r.get("arr_airport"),
            "dep_ts": r.get("dep_ts"),
            "arr_ts": r.get("arr_ts"),
        })
    rows.sort(key=lambda x: (x["dep_ts"] or 0))

    counts = Counter((r["from"], r["to"]) for r in rows)
    flows = [
        {"from": f, "to": t, "count": n,
         "from_name": names.get(f), "to_name": names.get(t)}
        for (f, t), n in counts.items() if n >= MIN_FLOW
    ]
    flows.sort(key=lambda x: -x["count"])

    return {
        "date": path.name[:10],
        "legs": rows,
        "flows": flows,
        "aircraft": len({r["icao"] for r in rows}),
        "touching_toulouse": sum(1 for r in rows
                                 if r["from"] == HOME or r["to"] == HOME),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    add_tier_args(ap)
    args = ap.parse_args()
    cutoff = resolve_cutoff(args)

    ready, blocked, withheld = replayable_days(cutoff)

    names = airport_names()
    days = [build_day(p, names) for p in ready]
    total_legs = sum(len(d["legs"]) for d in days)

    payload = {
        "description": (
            "Per-day replay of reconstructed O/D legs and airport-to-airport "
            "flows. Only days that carry O/D can be replayed; every other day is "
            "listed as unavailable with a reason."
        ),
        "generated_at": now_iso(),
        "tier": args.tier,
        "coverage": {
            "replayable_days": len(ready),
            "blocked_days": len(blocked),
            "withheld_days": withheld,
            "total_archive_days": len(ready) + len(blocked) + withheld,
            "percent_replayable": round(
                100.0 * len(ready) / (len(ready) + len(blocked)), 1)
            if ready else 0.0,
            "first": days[0]["date"] if days else None,
            "last": days[-1]["date"] if days else None,
        },
        "total_legs": total_legs,
        "replayable": [d["date"] for d in days],
        "blocked": blocked,
        "days": days,
        "caveats": [
            "A day absent from 'replayable' has not been processed yet. That is "
            "a data gap, NOT an absence of aircraft activity.",
            "Full-trace boundaries are retained for aircraft observed in the LFBO area. "
            "Summary days can omit movements. Unknown endpoints are excluded.",
        ],
    }

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, indent=2) + "\n")

    cov = payload["coverage"]
    print(f"replayable days: {cov['replayable_days']} of "
          f"{cov['total_archive_days']} ({cov['percent_replayable']}%)")
    print(f"  legs: {total_legs}")
    print(f"  wrote {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
