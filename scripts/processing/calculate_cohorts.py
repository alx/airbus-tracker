#!/usr/bin/env python3
"""Aircraft cohort analysis: group airframes by first-observation month.

Groups aircraft by the month they were first observed locally, then compares what
happened to them afterwards. Reveals patterns that individual maps hide: how many
are seen again, how many keep flying locally, how many turn up outside Toulouse.

WHAT A "COHORT" MEANS HERE
An airframe's cohort is the month of its FIRST observation in this dataset. A
large January cohort and a small December cohort is an artefact of accumulation -
an aircraft first seen in December had fewer remaining days in which to be seen
again - so rates are always compared within a cohort, never across them, and
never as a trend over time.

RIGHT-CENSORING IS HANDLED, NOT IGNORED
"Still active after 30 days" can only be measured for an aircraft whose 30-day
window fits inside the archive. An airframe first seen in December has no 30 days
of archive left, so it is EXCLUDED from that metric and reported as censored
rather than counted as a failure. Counting it as "not active" would make the
newest cohort look like it collapsed, which is exactly backwards.

Output: site/static/data/cohorts.json
Usage: python3 scripts/processing/calculate_cohorts.py --tier subscriber
"""
from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

import polars as pl  # pyright: ignore[reportMissingImports]
from tiering import add_tier_args, is_public_date, resolve_cutoff

ROOT = Path(__file__).resolve().parents[2]
from siteconfig import active_site  # site-scoped data paths
_SITE = active_site()
ITINERARY = _SITE.derived / "aircraft" / "itinerary.parquet"
OUT = ROOT / "site" / "static" / "data" / "cohorts.json"

# Observation horizons, in days after first observation.
HORIZONS = (7, 30)

# Below this, a cohort is too small to characterise its month.
MIN_COHORT_AIRCRAFT = 50


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def load(cutoff: str | None) -> pl.DataFrame:
    """Itinerary rows, withholding recent observations for the public tier."""
    df = pl.read_parquet(ITINERARY)
    if cutoff is not None:
        df = df.filter(
            pl.col("first_seen").map_elements(
                lambda d: is_public_date(d, cutoff), return_dtype=pl.Boolean))
    return df


def build(df: pl.DataFrame) -> dict:
    """Compute cohort metrics. Pure: no I/O, so it is unit-testable."""
    if df.height == 0:
        return {"cohorts": [], "window": None}

    archive_end = df["last_seen"].max()
    end_d = datetime.fromisoformat(archive_end).date()

    # Key the cohort on first_observed (first day in ANY tier), not first_seen.
    # first_seen means "first day with reconstructable O/D", and while the O/D
    # reparse is incomplete that pushes aircraft into a later month: 657 of 5,687
    # (11.6%) differ, and with first_seen every aircraft lands in just 5 months
    # instead of all 12. Cohort assignment needs the day the aircraft was first
    # seen, so first_observed is the correct key.
    d = df.with_columns([
        pl.col("first_observed").str.slice(0, 7).alias("cohort"),
        pl.col("first_observed").str.to_date().alias("cohort_start"),
        pl.col("last_seen").str.to_date(),
    ])

    out = []
    for cohort in sorted(d["cohort"].unique().to_list()):
        c = d.filter(pl.col("cohort") == cohort)
        n = c.height

        row: dict = {
            "cohort": cohort,
            "aircraft": n,
            # Any later observation at all, at any horizon.
            "observed_again_pct": round(
                100.0 * c.filter(pl.col("last_seen") > pl.col("cohort_start")).height
                / n, 1) if n else None,
            "repeated_local_flights_pct": round(
                100.0 * c.filter(pl.col("local_days") >= 2).height / n, 1)
            if n else None,
            "later_seen_outside_pct": round(
                100.0 * c.filter(pl.col("n_elsewhere") >= 1).height / n, 1)
            if n else None,
            "median_active_days": _median(c["active_days"].to_list()),
            "metrics": {},
        }

        # A month is only comparable if the archive covers enough of it to show
        # more than one observation per aircraft. Months whose days carry no O/D
        # contain only aircraft that happened to be seen twice - the rest never
        # enter the itinerary at all - so their survival rate is 100% by
        # construction. Such months are marked, not silently published alongside
        # real cohorts.
        span = (c["last_seen"] - c["cohort_start"]).dt.total_days()
        median_span = float(span.median()) if span.len() else 0.0
        representative = n >= MIN_COHORT_AIRCRAFT
        row["representative"] = representative
        row["median_span_days"] = median_span
        if not representative:
            row["not_representative_reason"] = (
                f"only {n} aircraft (minimum {MIN_COHORT_AIRCRAFT}); too few to "
                f"characterise the month (median span {median_span:.0f} days, "
                "so survival is near-100% by construction)")

        for h in HORIZONS:
            # Measurable only when cohort_start + h still falls inside the archive.
            m = c.filter(pl.col("cohort_start") + pl.duration(days=h)
                         <= pl.lit(end_d))
            censored = n - m.height
            survivors = m.filter(pl.col("last_seen") >= pl.col("cohort_start")
                                 + pl.duration(days=h)).height
            row["metrics"][f"active_after_{h}d"] = {
                "measurable": m.height,
                "censored": censored,
                # None rather than 0 when nothing is measurable: a rate over an
                # empty set is not zero, it is unknown.
                "pct": round(100.0 * survivors / m.height, 1) if m.height else None,
            }
        out.append(row)

    return {
        "window": {"from": df["first_observed"].min(), "to": archive_end},
        "keyed_on": "first_observed",
        "cohorts": out,
    }


def _median(values: list[int]) -> float | None:
    if not values:
        return None
    s = sorted(values)
    mid = len(s) // 2
    return float(s[mid]) if len(s) % 2 else (s[mid - 1] + s[mid]) / 2.0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    add_tier_args(ap)
    args = ap.parse_args()
    cutoff = resolve_cutoff(args)

    df = load(cutoff)
    if df.height == 0:
        print("no itinerary data; run calculate_itinerary.py first")
        return 1

    built = build(df)
    payload = {
        "description": (
            "Airframes grouped by month of first observation, compared on "
            "subsequent activity. Rates are within-cohort only. Cohort sizes are "
            "not a trend: a later cohort had fewer remaining days to be seen."
        ),
        "generated_at": now_iso(),
        "tier": args.tier,
        "window": built["window"],
        "keyed_on": built.get("keyed_on"),
        "horizons_days": list(HORIZONS),
        "cohorts": built["cohorts"],
        "caveats": [
            "'Active after N days' is measured only for aircraft whose N-day "
            "window fits inside the archive. The rest are reported as censored, "
            "not as failures.",
            "Cohort size reflects accumulation of observations over the year, "
            "not the number of aircraft that arrived.",
            "First observed in this dataset is not a first flight. An aircraft "
            "may have flown elsewhere previously.",
            "Rates compare aircraft within one cohort. They must not be read as "
            "a trend across cohorts.",
        ],
    }

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, indent=2) + "\n")

    print(f"cohorts over {built['window']['from']}..{built['window']['to']}")
    for row in built["cohorts"]:
        a7 = row["metrics"]["active_after_7d"]
        a30 = row["metrics"]["active_after_30d"]
        print(f"  {row['cohort']}  n={row['aircraft']:<5} "
              f"7d={a7['pct']}% (censored {a7['censored']})  "
              f"30d={a30['pct']}% (censored {a30['censored']})")
    print(f"  wrote {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
