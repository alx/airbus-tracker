#!/usr/bin/env python3
"""Reconcile published Airbus deliveries against observed ferry-outs (.34.9).

This is the owner's validation goal in its strongest form: take Airbus's own
per-aircraft delivery records and compare them with what this dataset actually
observed leaving Toulouse.

WHAT IT MEASURES
An "observed ferry-out" is a day where a test/experimental airframe's last
departure was from LFBO and its arrival was a different airport, i.e. the
evidence says it left Toulouse for somewhere else. Airbus publishes deliveries
by date. Both are aggregated by month and compared.

WHAT IT CANNOT PROVE (stated in the output, not just here)
* It cannot identify a specific delivered aircraft. The dataset has no MSN, and
  a ferry-out may be a positioning flight, a repaint, a customer demo or a
  test sortie. Aggregate consistency only.
* Unmatched published deliveries mean "not observed", NEVER "not delivered".
  ADS-B coverage is incomplete and only movements inside the 30 km circle are
  visible, so a delivered aircraft can simply never appear here.
* Airbus's delivery paperwork date is not the flight date. A +/- SLIP_DAYS
  tolerance is applied; without it, ordinary timing would look like a mismatch.

Output: the active site's static data/reference/delivery_reconciliation.json
Usage: python3 scripts/reference/reconcile_deliveries.py
"""
from __future__ import annotations

import argparse
import glob
import importlib.util
import json
import sys
import tempfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import polars as pl  # pyright: ignore[reportMissingImports]

ROOT = Path(__file__).resolve().parents[2]


# Load tiering by path: a late import after sys.path mutation is an E402
# violation, and the path hack leaves static analysis unable to resolve it.
def _load_sibling(name: str, subdir: str):
    spec = importlib.util.spec_from_file_location(
        name, ROOT / "scripts" / subdir / f"{name}.py")
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {name}")
    module = importlib.util.module_from_spec(spec)
    # Register before exec_module: dataclasses looks the module up in
    # sys.modules, so a module using @dataclass (and
    # "from __future__ import annotations") fails to load without this.
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_tiering = _load_sibling("tiering", "processing")
add_tier_args = _tiering.add_tier_args
is_public_date = _tiering.is_public_date
resolve_cutoff = _tiering.resolve_cutoff

_siteconfig = _load_sibling("siteconfig", "processing")
_site = _siteconfig.active_site()
HOME = _site.icao

PHILS = ROOT / "data" / "reference" / "phils" / "deliveries.json"


def _phils_deliveries():
    """Phil's Airline Fleet News FAL deliveries, by month. Trade-press
    context, kept apart from the ADS-B observed ferry-outs and the published
    Airbus figures: a different source measuring a different event."""
    if not PHILS.is_file():
        return None
    try:
        import json as _json
        doc = _json.loads(PHILS.read_text())
    except (OSError, ValueError):
        return None
    return doc.get("deliveries_by_month")

DAILY = _site.derived / "legs"
AIRBUS = ROOT / "data" / "reference" / "airbus"
REGISTRY = _site.derived / "aircraft" / "registry.parquet"
OUT = _site.static_data / "reference" / "delivery_reconciliation.json"
# Airbus papers a delivery on a date that need not be the flight date.
SLIP_DAYS = 7
# Identities that plausibly ferry aircraft out of Toulouse.
INDUSTRIAL_IDENTITY = ("airbus_test_experimental",)


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def od_files(cutoff: str | None = None) -> list[str]:
    """Daily-tier files that actually carry the O/D columns.

    Two filters matter here. The naive daily/*.parquet glob silently includes
    *.points.parquet (which inflates counts by ~500x), and while a reparse is in
    flight only some days have O/D at all.
    """
    out: list[str] = []
    unreadable: list[str] = []
    coverage = json.loads((_site.static_root / "api" / "v1" / "coverage.json").read_text())
    for path in sorted(glob.glob(str(DAILY / "*.parquet"))):
        if ".points." in path:
            continue
        # A public-tier build must not read the withheld recent window.
        if not is_public_date(Path(path).name[:10], cutoff):
            continue
        # Read the schema with polars rather than building a DESCRIBE statement:
        # a path interpolated into SQL is an injection surface, and there is no
        # reason to use SQL to list columns.
        try:
            names = pl.read_parquet(path).collect_schema().names()
        except Exception as exc:                                # noqa: BLE001
            # A day we cannot read must never be counted as "no ferry-outs seen";
            # surface it so the coverage figure stays honest.
            print(f"  warning: cannot read {Path(path).name}: {exc}",
                  file=sys.stderr)
            unreadable.append(path)
            continue
        if "dep_airport" in names and coverage.get(Path(path).stem) == "full":
            out.append(path)
    if unreadable:
        print(f"  note: {len(unreadable)} day file(s) could not be read and are "
              f"EXCLUDED from coverage", file=sys.stderr)
    return out


# Columns needed from the daily tier; read explicitly so a schema change is
# visible rather than silently widening the result.
OD_COLS = [
    "date", "icao", "last_dep_airport", "last_dep_country",
    "arr_airport", "arr_country", "identity", "actype",
]


def load_observed(files: list[str]) -> pl.DataFrame:
    """Ferry-out candidates: last departure at LFBO, arrival elsewhere.

    polars reads the file list directly, so no SQL is built and no path or
    airport code is interpolated into a query string.
    """
    if not files:
        return pl.DataFrame()

    frames = []
    for path in files:
        schema = pl.read_parquet(path).collect_schema()
        cols = [c for c in OD_COLS if c in schema.names()]
        if "last_dep_airport" not in cols:
            continue
        frame = pl.read_parquet(path).select(cols)
        day = Path(path).name[:10]
        if "date" not in cols or frame.filter(
            pl.col("date").cast(pl.String).ne_missing(day)
        ).height:
            raise ValueError(f"O/D row dates do not match {Path(path).name}")
        # Older days predate the O/D columns entirely; pad rather than drop so
        # a partial reparse still contributes the days it does cover.
        missing = [c for c in OD_COLS if c not in cols]
        if missing:
            frame = frame.with_columns([pl.lit(None).alias(c) for c in missing])
        frames.append(frame.select(OD_COLS))
    if not frames:
        return pl.DataFrame()

    df = pl.concat(frames, how="diagonal_relaxed")
    return df.filter(
        (pl.col("last_dep_airport") == HOME)
        & pl.col("arr_airport").is_not_null()
        & (pl.col("arr_airport") != HOME)
    )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    add_tier_args(ap)
    ap.add_argument("--slip-days", type=int, default=SLIP_DAYS,
                    help=f"+/- tolerance between paper and flight dates "
                         f"(default {SLIP_DAYS})")
    args = ap.parse_args()
    cutoff = resolve_cutoff(args)
    # Never leave an older artifact behind, even if an input read fails.
    OUT.unlink(missing_ok=True)

    files = od_files(cutoff)
    if not files:
        print("no days carry O/D data yet; run the reparse first",
              file=__import__("sys").stderr)
        return 1
    window = {Path(f).name[:10] for f in files}
    lo, hi = min(window), max(window)

    obs = load_observed(files)

    # Only industrial identities are ferry candidates: an airline A320 leaving
    # Toulouse is not delivering an aircraft.
    if obs.height:
        obs = obs.filter(pl.col("identity").is_in(list(INDUSTRIAL_IDENTITY))
                         & ~pl.col("actype").is_in(["A337", "A3ST", "BLG"])).unique(["date","icao"])
    if args.slip_days < 0:
        ap.error("slip-days must be non-negative")
    observed_dates = [date.fromisoformat(d) for d in obs["date"]] if obs.height else []

    observed_by_month: dict[str, int] = {}
    if obs.height:
        for row in obs.group_by(pl.col("date").str.slice(0, 7)).len().iter_rows():
            observed_by_month[row[0]] = row[1]

    deliv_path = AIRBUS / "deliveries-all.parquet"
    if not deliv_path.exists():
        print("run ingest_airbus_deliveries.py first", file=__import__("sys").stderr)
        return 1
    deliv = pl.read_parquet(deliv_path)
    published_by_month: dict[str, int] = {}
    for row in (deliv.group_by(pl.col("delivery_date").str.slice(0, 7)).len()
                .iter_rows()):
        published_by_month[row[0]] = row[1]

    months = sorted(set(published_by_month) | set(observed_by_month))

    # Two coverage facts decide whether a month can support a comparison at all.
    # Reporting a ratio where either is missing would state a number the data
    # cannot support.
    #
    # 1. Airbus's workbook ends 30 Nov 2026, so December has no published
    #    deliveries. That is a SOURCE limit, not a finding: an observed
    #    ferry-out in December cannot be compared with anything.
    deliv_lo = deliv["delivery_date"].min()
    deliv_hi = deliv["delivery_date"].max()

    # 2. A month with only part of its days reparsed understates the observed
    #    count. April has 9 of 30 days, which is why its ratio reads 0.09 against
    #    ~0.5 in the complete months — the ratio is a coverage artefact, not a
    #    drop in ferry-outs.
    od_by_month: dict[str, int] = {}
    for d in window:
        od_by_month[d[:7]] = od_by_month.get(d[:7], 0) + 1

    def days_in_month(month: str) -> int:
        y, mo = int(month[:4]), int(month[5:7])
        nxt = date(y + 1, 1, 1) if mo == 12 else date(y, mo + 1, 1)
        return (nxt - date(y, mo, 1)).days

    covered = sorted(od_by_month)
    rows = []
    for m in months:
        in_window = m in covered
        # Test OVERLAP, not containment: the workbook starts on 7 Jan, so a
        # "first day inside the range" test wrongly excludes January even though
        # the workbook carries its deliveries. Compare month span against span.
        m_start = f"{m}-01"
        m_end = f"{m}-{days_in_month(m):02d}"
        in_source = m_start <= deliv_hi and m_end >= deliv_lo
        days = od_by_month.get(m, 0)
        complete = in_window and days >= days_in_month(m)
        pub = published_by_month.get(m, 0)
        obs_n = observed_by_month.get(m, 0)
        comparable = in_window and in_source and complete and bool(pub)
        if comparable:
            ratio = round(obs_n / pub, 3)
            note = None
        elif not in_window:
            ratio, note = None, "outside the observed window"
        elif not in_source:
            ratio, note = None, "outside the Airbus workbook range"
        elif not complete:
            ratio, note = None, f"only {days} of {days_in_month(m)} days reparsed"
        else:
            ratio, note = None, "no published deliveries to compare against"

        rows.append({
            "month": m,
            "in_observed_window": in_window,
            # A month the Airbus workbook does not cover cannot be compared, so
            # its published count is null rather than 0.
            "published_deliveries": pub if in_source else None,
            "observed_ferry_outs": obs_n if in_window else None,
            "observed_in_expanded_window": sum(
                date.fromisoformat(m_start) - timedelta(days=args.slip_days) <= d
                <= date.fromisoformat(m_end) + timedelta(days=args.slip_days)
                for d in observed_dates) if in_window else None,
            "observed_days": days if in_window else None,
            "coverage_complete": complete,
            "ratio": ratio,
            "ratio_note": note,
        })

    # Totals count only months that can support the comparison, so the headline
    # ratio is never diluted by partial months or by a month the source lacks.
    usable_rows = [r for r in rows
                   if r["ratio"] is not None]
    total_pub = sum(r["published_deliveries"] for r in usable_rows)
    total_obs = sum(r["observed_ferry_outs"] for r in usable_rows)

    payload = {
        "description": (
            "Airbus worldwide deliveries and candidate outbound aircraft-days "
            f"at {HOME}. These are different measures."
        ),
        "generated_at": now_iso(),
        "site": _site.id,
        "tier": args.tier,
        "cutoff": cutoff,
        "observed_window": {
            "from": lo, "to": hi, "days_with_od": len(window),
            "contiguous": len(window) == (date.fromisoformat(hi) - date.fromisoformat(lo)).days + 1,
        },
        "published_source_range": {"from": deliv_lo, "to": deliv_hi},
        "slip_days": args.slip_days,
        "industrial_identities": list(INDUSTRIAL_IDENTITY),
        "totals_in_window": {
            "published_deliveries": total_pub,
            "observed_ferry_outs": total_obs,
            "ratio": round(total_obs / total_pub, 3) if total_pub else None,
        },
        "by_month": rows,
        "caveats": [
            "This CANNOT identify a specific delivered aircraft. The dataset "
            "carries no MSN, and a ferry-out may be a positioning flight, a "
            "repaint, a customer demo or a test sortie.",
            "Unmatched published deliveries mean 'not observed', never "
            "'not delivered'. ADS-B coverage is incomplete.",
            "Only movements inside the 30 km circle are visible, so long-haul "
            "departures lose their destination and some ferry-outs are missed "
            "entirely.",
            "Airbus's delivery paperwork date is not necessarily the flight "
            f"date; expanded counts include +/-{args.slip_days} days and can overlap. Ratios compare a single site with worldwide figures, never detection rates.",
            "Months outside the observed window are reported as null, not zero: "
            "an absence there is a data gap, not a finding.",
            "Months are only compared when BOTH sides are complete: inside the "
            "observed window AND covered by the Airbus workbook. A partially "
            "reparsed month understates the observed count and its ratio is "
            "suppressed rather than published.",
            "The legacy observed_ferry_outs fields count candidate outbound "
            "aircraft-days (one per ICAO address and UTC date), not unique "
            "aircraft or flight legs.",
        ],
    }

    pd = _phils_deliveries()
    if pd:
        payload["phils_deliveries"] = {
            "description": (
                "FAL deliveries recorded by Phil's Airline Fleet News (trade "
                "press), by month and site. Trade-press context; not an ADS-B "
                "measurement, not Airbus published figures, and not "
                "comparable with the observed ferry-outs above."
            ),
            "source": "philsairlinefleetnews.co.uk",
            "by_month": pd,
        }

    OUT.parent.mkdir(parents=True, exist_ok=True)
    # Publish only a fully written artifact; keep the temporary file outside
    # the Hugo static tree contents after any failure.
    with tempfile.TemporaryDirectory(dir=_site.static_root.parent) as tmp:
        staged = Path(tmp) / OUT.name
        staged.write_text(json.dumps(payload, indent=2) + "\n")
        staged.replace(OUT)

    print(f"reconciliation window {lo}..{hi} ({len(files)} days with O/D)")
    print(f"  published deliveries : {total_pub}")
    print(f"  observed ferry-outs  : {total_obs}")
    if total_pub:
        print(f"  ratio                : {total_obs / total_pub:.1%}")
    print(f"  wrote {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
