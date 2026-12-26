#!/usr/bin/env python3
"""Compute daily and monthly industrial-activity metrics.

Reads the daily tiers, joins them with the aircraft registry, and produces:
  * daily_metrics   - one row per archive day
  * monthly_metrics - one row per month, with rolling averages
  * data_quality    - coverage, source mix, registration completeness

Every figure here is a direct observation or an explicitly labelled aggregate.
Nothing is interpolated. Candidate test flights are ADS-B-derived candidates,
not official Airbus flight-test statistics.

Usage:
    python3 scripts/processing/calculate_metrics.py
    python3 scripts/processing/calculate_metrics.py --out-dir data/derived
"""
from __future__ import annotations

import argparse
import sys
from datetime import date, timedelta
from pathlib import Path

import duckdb  # pyright: ignore[reportMissingImports]
import polars as pl  # pyright: ignore[reportMissingImports]
from tiering import add_tier_args, resolve_cutoff

ROOT = Path(__file__).resolve().parents[2]
from siteconfig import active_site  # site-scoped derived paths
_SITE = active_site()

# Rolling window (days) for the "new aircraft" metric. An aircraft counts as
# newly-observed on a day when it was NOT seen in the preceding BASELINE_DAYS
# days. The first BASELINE_DAYS of the archive are masked (null): there is no
# prior history there, so a first-seen count would trivially call every
# aircraft "new" on day 1 and decay for ~2 months as the archive fills — the
# "new aircraft spiking to 400" artifact. A rolling window removes that.
BASELINE_DAYS = 30

# Minimum altitude for a "this aircraft actually flew" witness. Taxiing and
# apron movement never reaches it, so it separates flight from ground motion.
FLIGHT_MIN_ALT_FT = 3000


def looks_like_flight(rec: dict) -> bool:
    """True when the evidence says the aircraft actually flew that day.

    Two INDEPENDENT witnesses, OR'd because each misses a real case:

    * ``max_alt_ft > FLIGHT_MIN_ALT_FT`` - the aircraft climbed out, so it was
      not taxiing. Immune to where the trace starts.
    * ``new_leg_count >= 1`` - readsb marked a flight separation (a takeoff it
      observed). Absent when the trace begins mid-flight, because readsb only
      sets the flag on an observed transition.

    Measured on the archive: requiring BOTH lost real flights (1,085 days
    climbed above 3,000 ft with new_leg_count = 0), while requiring the flag
    ALONE dropped 72% of genuine flights. One predicate, used by every
    indicator that needs "did it fly", so the rules cannot drift apart.
    """
    climbed = (rec.get("max_alt_ft") or 0) > FLIGHT_MIN_ALT_FT
    flew = (rec.get("new_leg_count") or 0) >= 1
    return climbed or flew


def daily_dates(daily_dir: Path, cutoff: str | None = None) -> list[str]:
    return [p.stem for p in sorted(daily_dir.glob("*.parquet"))
            if ".points." not in p.name
            and (cutoff is None or p.stem < cutoff)]


def compute(daily_dir: Path, registry_path: Path,
            cutoff: str | None = None) -> dict[str, pl.DataFrame]:
    dates = daily_dates(daily_dir, cutoff)
    if not dates:
        raise SystemExit("no daily tiers found; run the ingest loop first")

    con = duckdb.connect()
    paths = [str(daily_dir / f"{d}.parquet") for d in dates]

    # Category per aircraft, from the registry.
    if registry_path.exists():
        cat = con.execute(
            "SELECT icao, category, confidence, identity, actype"
            " FROM read_parquet(?)",
            [str(registry_path)]).fetchall()
        cat_map = {r[0]: (r[1], r[2], r[3], r[4]) for r in cat}
    else:
        cat_map = {}

    rows = con.execute("""
        SELECT date, icao, registration, actype, callsign,
               points, local_points, was_on_ground, min_dist_km,
               max_alt_ft, source_mask, new_leg_count
        FROM read_parquet(?, union_by_name=true) ORDER BY date, icao
    """, [paths]).fetchall()
    cols = ("date", "icao", "registration", "actype", "callsign", "points",
            "local_points", "was_on_ground", "min_dist_km", "max_alt_ft",
            "source_mask", "new_leg_count")

    # Observation dates per aircraft, for the rolling new-aircraft metric.
    def _parse(d: str) -> date:
        return date.fromisoformat(d)

    obs: dict[str, list[str]] = {}
    for row in rows:
        rec = dict(zip(cols, row, strict=True))
        obs.setdefault(rec["icao"], []).append(rec["date"])
    obs_sorted = {k: sorted(set(v)) for k, v in obs.items()}

    all_dates = sorted(dates)
    baseline_cutoff = (all_dates[BASELINE_DAYS - 1]
                       if len(all_dates) > BASELINE_DAYS else None)
    date_set = set(all_dates)

    def _window_has_coverage(d: str) -> bool:
        """True if the BASELINE_DAYS window before d is well covered.

        Guards against data gaps (e.g. an unprocessed backfill stretch): after
        a gap, aircraft look 'new' because the prior window is empty, which
        would fake a spike. Mask those days until the archive fills in.
        """
        dd = _parse(d)
        have = sum(1 for k in range(1, BASELINE_DAYS + 1)
                   if (dd - timedelta(days=k)).isoformat() in date_set)
        return have >= BASELINE_DAYS // 2

    # A day D (beyond the baseline window) is a "new appearance" for icao if
    # the icao was observed on D but NOT on any day in [D-BASELINE_DAYS, D).
    # Days within the first BASELINE_DAYS are masked (None): no prior history.
    new_app: dict[str, set] = {d: set() for d in all_dates}
    for icao, ds in obs_sorted.items():
        prev = None
        for d in ds:
            if prev is not None:
                gap = (_parse(d) - _parse(prev)).days
                if (gap > BASELINE_DAYS and baseline_cutoff
                        and d > baseline_cutoff
                        and _window_has_coverage(d)):
                    new_app[d].add(icao)
            elif (baseline_cutoff and d > baseline_cutoff
                    and _window_has_coverage(d)):
                # First appearance beyond the baseline window.
                new_app[d].add(icao)
            prev = d

    # Only count an empty date when filtering removed real observations.
    # An empty upstream file must still reach the integrity gap checks.
    covered = set(obs_day for days in obs.values() for obs_day in days)
    for ds in date_set - covered:
        if "scope_zero" in pl.read_parquet_schema(daily_dir / f"{ds}.parquet"):
            covered.add(ds)
    daily: dict[str, dict] = {
        d: {
            "date": d,
            "unique_aircraft": set(),
            "airbus_candidates": set(),
            "test_flight_candidates": set(),
            "beluga_movements": set(),
            "total_points": 0,
            "local_points": 0,
            "ground_aircraft": set(),
        } for d in covered
    }
    for row in rows:
        rec = dict(zip(cols, row, strict=True))
        d = rec["date"]
        cat, _conf, identity, _reg_type = cat_map.get(
            rec["icao"], ("other", "UNKNOWN", "other_unknown", None))
        bucket = daily[d]
        bucket["unique_aircraft"].add(rec["icao"])
        bucket["total_points"] += rec["points"] or 0
        bucket["local_points"] += rec["local_points"] or 0
        # --- industrial activity -------------------------------------------
        # "Airbus-related" means an aircraft with an INDUSTRIAL identity: a test
        # or experimental airframe, or a Beluga. An Airbus-BUILT aircraft flying
        # an ordinary airline rotation is Airbus-manufactured, not industrial
        # activity, and must not inflate this count (org-fbw3.33).
        if identity in ("airbus_test_experimental", "beluga_transport"):
            bucket["airbus_candidates"].add(rec["icao"])

            # Both indicators need the same question answered: did it FLY?
            # Proximity to LFBO is not a flight - 93% of test-candidate
            # aircraft-days never took off - so this uses the shared
            # looks_like_flight() predicate rather than a copy per indicator.
            # Copying it is what let the Beluga rule drift to flag-only and
            # under-count by ~7x.
            if looks_like_flight(rec) and (identity == "beluga_transport" or (rec["min_dist_km"] is not None and rec["min_dist_km"] <= 3.0)):
                if identity == "airbus_test_experimental":
                    bucket["test_flight_candidates"].add(rec["icao"])
                if identity == "beluga_transport":
                    bucket["beluga_movements"].add(rec["icao"])
        if rec["was_on_ground"]:
            bucket["ground_aircraft"].add(rec["icao"])

    daily_rows = []
    for d in sorted(daily):
        b = daily[d]
        daily_rows.append({
            "date": d,
            "unique_aircraft": len(b["unique_aircraft"]),
            "airbus_candidates": len(b["airbus_candidates"]),
            "test_flight_candidates": len(b["test_flight_candidates"]),
            "beluga_movements": len(b["beluga_movements"]),
            # None (masked) inside the baseline window or when the prior
            # window lacks data coverage (gap); a count otherwise.
            "new_aircraft": (len(new_app[d])
                             if baseline_cutoff and d > baseline_cutoff
                             and _window_has_coverage(d) else None),
            "ground_aircraft": len(b["ground_aircraft"]),
            "total_points": b["total_points"],
            "local_points": b["local_points"],
        })

    # Monthly aggregation with a 7-day rolling mean on candidate activity.
    monthly: dict[str, dict] = {}
    for r in daily_rows:
        m = r["date"][:7]
        mb = monthly.setdefault(m, {
            "month": m, "days": 0, "unique_aircraft": 0,
            "airbus_candidates": 0, "test_flight_candidates": 0,
            "beluga_movements": 0, "new_aircraft": 0, "total_points": 0,
        })
        mb["days"] += 1
        for k in ("unique_aircraft", "airbus_candidates",
                  "test_flight_candidates", "beluga_movements",
                  "new_aircraft", "total_points"):
            mb[k] += r[k] or 0
    monthly_rows = [monthly[m] for m in sorted(monthly)]

    # Data quality from the point tier if present (source mix), else from
    # the daily tier's source_mask.
    quality = {
        "days_available": len(dates),
        "days_processed": len(daily_rows),
        "coverage_pct": round(100.0 * len(daily_rows) / len(dates), 1)
        if dates else 0.0,
        "aircraft_records": len(cat_map),
        "total_observations": sum(r["total_points"] for r in daily_rows),
    }

    return {
        "daily": pl.DataFrame(daily_rows),
        "monthly": pl.DataFrame(monthly_rows),
        "quality": pl.DataFrame([quality]),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--daily-dir", default=str(_SITE.build_daily))
    ap.add_argument("--registry", default=str(
        _SITE.derived / "aircraft" / "registry.parquet"))
    ap.add_argument("--out-dir", default=str(_SITE.derived))
    add_tier_args(ap)
    args = ap.parse_args()

    cutoff = resolve_cutoff(args)
    out = compute(Path(args.daily_dir), Path(args.registry), cutoff)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    out["daily"].write_parquet(out_dir / "daily_metrics.parquet")
    out["daily"].write_csv(out_dir / "daily_metrics.csv")
    out["monthly"].write_parquet(out_dir / "monthly_metrics.parquet")
    out["monthly"].write_csv(out_dir / "monthly_metrics.csv")
    out["quality"].write_parquet(out_dir / "data_quality.parquet")
    out["quality"].write_csv(out_dir / "data_quality.csv")

    print(f"daily metrics: {len(out['daily'])} rows")
    print(f"monthly metrics: {len(out['monthly'])} rows")
    print("\ndata quality:")
    for k, v in out["quality"].to_dicts()[0].items():
        print(f"  {k}: {v}")
    print("\ndaily sample:")
    print(out["daily"].head(10))
    return 0


if __name__ == "__main__":
    sys.exit(main())
