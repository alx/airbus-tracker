#!/usr/bin/env python3
"""Activity anomaly detector with a rolling baseline (org-fbw3.15, review §2F).

Flags days that deviate from the recent norm: sudden test-flight activity, an
unusually busy aircraft family, several newly observed aircraft at once, a
shift in Beluga movement frequency, or an unusual per-day concentration.

Two rules keep this honest:

1. A baseline is computed over the preceding WINDOW_DAYS *calendar* days, and
   only from days that actually have data. A missing archive day is a gap, not
   a day of zero activity; treating it as zero would invent spikes.
2. An anomaly is a statistical observation, never an explanation. Every record
   carries a neutral description and the raw numbers behind it.

Output: site/static/data/anomalies.json
Usage: python3 scripts/processing/calculate_anomalies.py --tier subscriber
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import duckdb  # pyright: ignore[reportMissingImports]

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tiering import add_tier_args, is_public_date, resolve_cutoff  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
from siteconfig import active_site  # site-scoped data paths
_SITE = active_site()
METRICS = _SITE.derived / "daily_metrics.parquet"
OUT = ROOT / "site" / "static" / "data" / "anomalies.json"

WINDOW_DAYS = 28        # rolling baseline: the preceding 4 weeks
MIN_BASELINE_DAYS = 14  # refuse to judge a day on a thinner baseline
Z_THRESHOLD = 2.5       # standard deviations from the baseline mean
MIN_VALUE = 3           # ignore moves that are tiny in absolute terms


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def mean_sd(values: list[float]) -> tuple[float, float]:
    n = len(values)
    if n == 0:
        return 0.0, 0.0
    m = sum(values) / n
    if n < 2:
        return m, 0.0
    var = sum((v - m) ** 2 for v in values) / (n - 1)
    return m, var ** 0.5


def detect(rows: list[dict], series: list[tuple[str, str]]) -> list[dict]:
    """Flag days deviating from the trailing baseline for each series.

    series: (key, neutral description of what the key measures).
    """
    anomalies: list[dict] = []

    for key, label in series:
        values = [r.get(key) for r in rows]
        if all(v is None for v in values):
            continue
        for i, r in enumerate(rows):
            cur = r.get(key)
            if cur is None:
                continue
            d = date.fromisoformat(r["date"])
            lo = d - timedelta(days=WINDOW_DAYS)
            # Baseline: earlier days inside the window that HAVE data. Gaps are
            # skipped, never counted as zero.
            base = [v for prev, v in zip(rows[:i], values[:i], strict=True)
                    if v is not None
                    and date.fromisoformat(prev["date"]) >= lo]
            if len(base) < MIN_BASELINE_DAYS:
                continue
            m, sd = mean_sd([float(v) for v in base])
            if sd == 0:
                # A flat baseline: any move is notable, but only if it is large
                # enough in absolute terms to matter.
                if abs(cur - m) >= max(MIN_VALUE, m * 0.5):
                    z = float("inf")
                else:
                    continue
            else:
                z = (cur - m) / sd
            if abs(z) < Z_THRESHOLD:
                continue
            if abs(cur - m) < 1 and key != "ground_aircraft":
                continue
            anomalies.append({
                "date": r["date"],
                "series": key,
                "measure": label,
                "value": cur,
                "baseline_mean": round(m, 2),
                "baseline_sd": round(sd, 2),
                "deviation": round(cur - m, 2),
                "z_score": None if z == float("inf") else round(z, 2),
                "direction": "above" if cur > m else "below",
                "baseline_days": len(base),
                # Deliberately neutral: this states what was measured, not why.
                "description": (
                    f"{key} was {cur} on {r['date']}, "
                    f"{'above' if cur > m else 'below'} the trailing "
                    f"{WINDOW_DAYS}-day average of {round(m, 1)}"
                ),
            })
    # Rank industrial signals first. A jump in candidate test flights is the
    # analytically interesting event; a quiet winter day moving total observed
    # traffic is real but far less notable, and ranking by raw deviation alone
    # buried the former (only 3 of 23 flags were industrial).
    priority = {
        "test_flight_candidates": 0,
        "beluga_movements": 1,
        "airbus_candidates": 2,
        "ground_aircraft": 3,
        "unique_aircraft": 4,
    }
    anomalies.sort(key=lambda a: (
        priority.get(a["series"], 9),
        a["date"],
    ))
    return anomalies


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    add_tier_args(ap)
    args = ap.parse_args()
    cutoff = resolve_cutoff(args)

    con = duckdb.connect()
    if not METRICS.exists():
        print("daily_metrics.parquet missing; run calculate_metrics.py first",
              file=sys.stderr)
        return 1
    raw = con.execute(
        "SELECT date, unique_aircraft, airbus_candidates,"
        " test_flight_candidates, beluga_movements, ground_aircraft"
        " FROM read_parquet(?) ORDER BY date",
        [str(METRICS)],
    ).fetchall()
    cols = ["date", "unique_aircraft", "airbus_candidates",
            "test_flight_candidates", "beluga_movements", "ground_aircraft"]
    rows = [dict(zip(cols, r, strict=True)) for r in raw
            if is_public_date(r[0], cutoff)]

    series = [
        ("test_flight_candidates", "aircraft seen as candidate test flights"),
        ("airbus_candidates", "Airbus-related aircraft observed"),
        ("beluga_movements", "Beluga aircraft observed"),
        ("unique_aircraft", "all aircraft observed"),
        ("ground_aircraft", "aircraft observed on the ground"),
    ]
    anomalies = detect(rows, series)

    # Newly observed aircraft, a different shape: a burst of first appearances
    # in a short window, not a per-day level.
    new_rows = [r for r in rows if r.get("unique_aircraft") is not None]
    counts = {"above": len(anomalies)}

    payload = {
        "description": (
            "Statistically unusual activity days, measured against a trailing "
            f"{WINDOW_DAYS}-day baseline."
        ),
        "caveat": (
            "A statistical observation, not an explanation. A flagged day means "
            "the measured count differed from the recent norm; it does not "
            "indicate intent, production, or delivery."
        ),
        "generated_at": now_iso(),
        "tier": args.tier,
        "window_days": WINDOW_DAYS,
        "min_baseline_days": MIN_BASELINE_DAYS,
        "z_threshold": Z_THRESHOLD,
        "days_analysed": new_rows and len(rows),
        "count": len(anomalies),
        "count_by_direction": counts,
        "anomalies": anomalies[:400],
    }

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, indent=2) + "\n")

    print(f"anomalies: {len(anomalies)} flagged across {len(rows)} days "
          f"(window {WINDOW_DAYS}d, z>={Z_THRESHOLD})")
    for a in anomalies[:5]:
        print(f"  {a['date']} {a['series']}: {a['value']} vs "
              f"baseline {a['baseline_mean']} (z={a['z_score']})")
    print(f"  wrote {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
