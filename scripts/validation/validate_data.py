#!/usr/bin/env python3
"""Validate the integrity of the processed Toulouse dataset.

Checks, and exits non-zero on any failure:
  * at least one daily tier exists and is readable
  * the aircraft registry loads and carries the expected columns
  * every daily tier has a matching row in the daily metrics
  * event aircraft resolve to registry entries
  * a short data-quality summary

This is a data-integrity gate, not a correctness proof: it catches missing,
corrupt, or inconsistent generated files before the site is rebuilt.

Usage:
    python3 scripts/validation/validate_data.py
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "processing"))
from siteconfig import active_site, load_site, site_ids  # noqa: E402  site-scoped paths
_SITE = active_site()

REQUIRED_REGISTRY_COLS = {
    "icao", "registration", "actype", "category", "confidence",
    "evidence", "first_ts", "last_ts", "days_observed", "points",
}


def _days_without_release(inventory_path: Path) -> set[str]:
    """Dates with no upstream release, so no metrics can ever exist.

    Reads the adsb.lol release inventory. A day absent from it (or present
    without a 'prod' pod) cannot be ingested, so validation must not report it
    as a pipeline gap. Returns an empty set when the inventory is unavailable,
    which keeps the stricter behaviour rather than silently excusing gaps.
    """
    try:
        inv = json.loads(inventory_path.read_text())
    except (OSError, json.JSONDecodeError):
        return set()
    days = inv.get("days", {})
    if not isinstance(days, dict) or not days:
        return set()
    import datetime as _dt
    lo = _dt.date.fromisoformat(min(days))
    hi = _dt.date.fromisoformat(max(days))
    missing: set[str] = set()
    d = lo
    while d <= hi:
        iso = d.isoformat()
        entry = days.get(iso)
        if not entry or "prod" not in entry.get("pods", {}):
            missing.add(iso)
        d += _dt.timedelta(days=1)
    return missing


def _anomaly_days(inventory_path: Path) -> set[str]:
    """Dates whose upstream release carries an anomaly flag.

    2026-05-05 is the case that matters: its prod release is 274 MB where a
    normal prod day is ~3.1 GB, it is flagged 'undersized', and ingesting it
    yields ZERO observations. That is an upstream data problem - re-running the
    pipeline cannot fix it - so it must not be reported as a pipeline gap.

    Returns an empty set when the inventory is unavailable, keeping the stricter
    behaviour rather than silently excusing gaps.
    """
    try:
        inv = json.loads(inventory_path.read_text())
    except (OSError, json.JSONDecodeError):
        return set()
    days = inv.get("days", {})
    if not isinstance(days, dict):
        return set()
    return {iso for iso, e in days.items()
            if isinstance(e, dict) and e.get("anomaly")}


def _upstream_gap_dates(manifests: Path,
                        uncovered: set[str]) -> tuple[set[str], set[str]]:
    """Read the relevant per-year inventories without bridging unknown years."""
    inventories = [
        manifests / ("release_inventory.json" if year == "2026"
                     else f"release_inventory-{year}.json")
        for year in sorted({ds[:4] for ds in uncovered})
    ]
    return (set().union(*map(_days_without_release, inventories)),
            set().union(*map(_anomaly_days, inventories)))


def _backfill_running() -> bool:
    """True when a backfill holds its lock.

    While one runs, days arrive faster than the aggregate computes metrics, so
    the newest day can have a daily tier with no metrics yet. That is a lag,
    not a lost day - reported separately rather than failing the gate.
    """
    lock = ROOT / "data" / "manifests" / "backfill.lock"
    if not lock.exists():
        return False
    import fcntl
    try:
        with lock.open("r+") as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return True          # held by the running backfill
            fcntl.flock(fh, fcntl.LOCK_UN)
            return False
    except OSError:
        return False


def classify_gaps(
    uncovered: set[str],
    coverage_cutoff: str,
    no_release: set[str],
    anomalous: set[str],
    empty_tiers: set[str],
) -> tuple[list[str], list[str], list[str], int]:
    """Split uncovered days into the categories validation reports.

    Pure so the discriminating property is testable without a database:

    * no_release    - no upstream release, so nothing could be ingested
    * upstream_empty- release present but anomalous AND the tier is empty
    * real_gaps     - everything else, INCLUDING a day with a healthy release
                      that yielded zero rows
    * withheld      - recent days beyond the cutoff, expected to lack metrics

    The `real_gaps` case is the one that must never be excused: an empty tier
    whose release looks healthy means the pipeline lost data.
    """
    unreleased = sorted(d for d in uncovered
                        if d < coverage_cutoff and d in no_release)
    candidates = sorted(d for d in uncovered
                        if d < coverage_cutoff and d not in no_release)
    upstream_empty = sorted(set(empty_tiers) & anomalous)
    # Exclude ONLY the days excused by an anomalous release. Subtracting every
    # empty tier here would excuse an empty tier with a HEALTHY release too,
    # which is precisely the vacuous gate: the pipeline could lose a day and
    # validation would still pass.
    excused = set(upstream_empty)
    real_gaps = sorted(d for d in candidates if d not in excused)
    withheld = (len(uncovered) - len(real_gaps) - len(unreleased)
                - len(upstream_empty))
    return unreleased, upstream_empty, real_gaps, withheld


def _empty_tier_days(con, daily_dir: Path, candidates: list[str]) -> set[str]:
    """Which candidate days ingested to zero rows.

    Only called for the handful of days already flagged as uncovered, so the
    cost is trivial. A day that ingested nothing cannot produce metrics, but
    whether that is acceptable depends on WHY - see _anomaly_days.
    """
    empty: set[str] = set()
    unreadable: list[str] = []
    for day in candidates:
        path = daily_dir / f"{day}.parquet"
        if not path.exists():
            continue
        try:
            n = con.execute("SELECT count(*) FROM read_parquet(?)",
                            [str(path)]).fetchone()[0]
        except Exception as exc:                              # noqa: BLE001
            # A file we cannot read is NOT proven empty, so it must stay a real
            # gap. Excusing it here would hide a genuine pipeline failure behind
            # an unreadable file.
            print(f"  note: cannot read {path.name}: {exc}; treating as a gap",
                  file=sys.stderr)
            unreadable.append(day)
            continue
        if n == 0:
            empty.add(day)
    if unreadable:
        print(f"  note: {len(unreadable)} unreadable day(s) NOT excused: "
              f"{', '.join(unreadable)}", file=sys.stderr)
    return empty


class Report:
    def __init__(self) -> None:
        self.failures: list[str] = []
        self.checks = 0

    def ok(self, msg: str) -> None:
        self.checks += 1
        print(f"  ok   {msg}")

    def fail(self, msg: str) -> None:
        self.checks += 1
        self.failures.append(msg)
        print(f"  FAIL {msg}")

    def check(self, cond: bool, ok_msg: str, fail_msg: str) -> None:
        if cond:
            self.ok(ok_msg)
        else:
            self.fail(fail_msg)


def _validate_site(site, args, con) -> Report:
    """Run the checks for ONE site and return its Report."""
    derived = Path(args.derived_dir) if args.derived_dir else site.derived
    r = Report()

    print(f"validating {site.id} ({site.icao})\n")

    # 1. daily tiers
    daily_dir = derived / "daily"
    daily_files = [p for p in sorted(daily_dir.glob("*.parquet"))
                   if ".points." not in p.name] if daily_dir.exists() else []
    r.check(len(daily_files) > 0,
            f"{len(daily_files)} daily tier file(s) present",
            "no daily tier files found (run the ingest loop first)")
    if not daily_files:
        return r

    # 2. registry
    reg_path = derived / "aircraft/registry.parquet"
    if not reg_path.exists():
        r.fail("aircraft registry missing (run classify_aircraft.py)")
        return r
    reg_cols = {row[0] for row in
                con.execute("DESCRIBE SELECT * FROM read_parquet(?)",
                            [str(reg_path)]).fetchall()}
    missing = REQUIRED_REGISTRY_COLS - reg_cols
    r.check(not missing,
            f"registry has all {len(REQUIRED_REGISTRY_COLS)} required columns",
            f"registry missing columns: {sorted(missing)}")
    n_aircraft = con.execute(
        "SELECT count(*) FROM read_parquet(?)", [str(reg_path)]).fetchone()[0]
    r.check(n_aircraft > 0, f"registry holds {n_aircraft} aircraft",
            "registry is empty")

    # 3. daily metrics coverage matches the daily tiers
    metrics_path = derived / "daily_metrics.parquet"
    if not metrics_path.exists():
        r.fail("daily_metrics missing (run calculate_metrics.py)")
        return r
    metric_dates = {row[0] for row in con.execute(
        "SELECT date FROM read_parquet(?)", [str(metrics_path)]).fetchall()}
    tier_dates = {p.stem for p in daily_files}
    uncovered = tier_dates - metric_dates
    # Under the public tier metrics intentionally stop at the cutoff, so
    # recent daily tiers are expected to lack metric rows; only uncovered
    # days older than the cutoff are real gaps.
    coverage_cutoff = args.cutoff_date or gate_cutoff()
    # A day with no upstream release can never produce metrics, so it is not a
    # pipeline gap. Without this, one day missing from the archive would fail
    # validation forever with no action available.
    # A day whose upstream release is flagged anomalous can ingest to zero
    # observations, so no metrics can exist either. That is an upstream data
    # problem, not a pipeline gap: re-running cannot fix it. It is reported
    # separately rather than silently passed, and ONLY when the tier is genuinely
    # empty - a day with a healthy release that yields nothing still fails, which
    # is what keeps this gate worth having.
    no_release, anomalous = _upstream_gap_dates(
        ROOT / "data" / "manifests", uncovered)
    empty = _empty_tier_days(con, daily_dir, sorted(uncovered))
    unreleased, upstream_empty, real_gaps, withheld = classify_gaps(
        uncovered, coverage_cutoff, no_release, anomalous, empty)
    if unreleased:
        r.ok(f"{len(unreleased)} day(s) have no upstream release, so no "
             f"metrics are possible: {', '.join(unreleased)}")
    if upstream_empty:
        r.ok(f"{len(upstream_empty)} day(s) ingested zero observations from an "
             f"anomalous upstream release, so no metrics are possible: "
             f"{', '.join(upstream_empty)}")
    if withheld:
        r.ok(f"{withheld} recent day(s) withheld from metrics by design "
             f"(>= {coverage_cutoff})")
    # A running backfill ingests days faster than the aggregate computes their
    # metrics, so an uncovered day is a lag rather than a lost day while one
    # runs. Reported, not failed - the gate goes strict again once the backfill
    # stops and the next aggregate has run. (A date comparison against the last
    # metric does not work: a site can hold an isolated later day, e.g. a probe
    # day in December, while the backfill is still filling January.)
    if real_gaps and _backfill_running():
        r.ok(f"{len(real_gaps)} day(s) await the next aggregate (a backfill is "
             f"running): {', '.join(real_gaps)}")
        real_gaps = []
    r.check(not real_gaps,
            f"all {len(tier_dates)} daily tiers have metrics",
            f"daily tiers without metrics: {real_gaps}")

    # 4. events resolve to the registry
    events_path = derived / "events/events.parquet"
    if events_path.exists():
        orphan = con.execute("""
            SELECT count(*) FROM read_parquet(?) e
            WHERE NOT EXISTS (
                SELECT 1 FROM read_parquet(?) a WHERE a.icao = e.icao)
        """, [str(events_path), str(reg_path)]).fetchone()[0]
        r.check(orphan == 0,
                "every event resolves to a registry aircraft",
                f"{orphan} event(s) reference unknown aircraft")
    else:
        r.ok("no events file yet (optional)")

    # 5. data-quality summary
    q_path = derived / "data_quality.parquet"
    if q_path.exists():
        q = con.execute("SELECT * FROM read_parquet(?)",
                        [str(q_path)]).fetchall()
        qcols = [d[0] for d in con.description]
        row = dict(zip(qcols, q[0], strict=True)) if q else {}
        r.ok("data quality: " + ", ".join(f"{k}={v}" for k, v in row.items()))
    else:
        r.ok("no data_quality file yet (optional)")

    # 6. no-leak gate on the public build (issue org-an13)
    build_dir = Path(args.build_dir)
    if not build_dir.exists():
        r.ok(f"no public build at {build_dir} yet; leak gate skipped "
             "(run make tier-public)")
    else:
        # The build is the multi-site bundle: the site sits in its own
        # subfolder (toulouse/, mirabel/, ...). Fall back to the old root
        # layout when the site folder is absent.
        site_dir = build_dir / site.id
        daily_json = site_dir / "data" / "daily.json"
        if not daily_json.exists():
            daily_json = build_dir / "data" / "daily.json"
        meta = {}
        if daily_json.exists():
            try:
                meta = json.loads(daily_json.read_text()).get("meta", {})
            except (ValueError, OSError) as exc:
                print(f"  warn cannot read build meta: {exc}")
        tier = meta.get("tier") if isinstance(meta, dict) else None
        r.check(tier == "public",
                "build declares tier=public",
                f"build daily.json meta.tier is {tier!r}, expected 'public' "
                "- wrong variant in the build dir?")
        sub_dir = Path(args.subscriber_dir)
        sub_daily = sub_dir / site.id / "data" / "daily.json"
        if not sub_daily.exists():
            sub_daily = sub_dir / "data" / "daily.json"
        if daily_json.exists() and sub_daily.exists():
            try:
                pub_keys = set(json.loads(daily_json.read_text()))
                sub_keys = set(json.loads(sub_daily.read_text()))
                r.check(pub_keys == sub_keys,
                        "public/subscriber daily.json schema parity",
                        f"schema drift: public-only={sorted(pub_keys - sub_keys)} "
                        f"subscriber-only={sorted(sub_keys - pub_keys)}")
            except (ValueError, OSError) as exc:
                r.fail(f"schema parity check error: {exc}")

    return r


def main() -> int:
    # Lazy import: the no-leak gate is unit-testable without duckdb installed.
    import duckdb  # pyright: ignore[reportMissingImports]

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--site", default=None,
                    help="validate one site (default: every configured site)")
    ap.add_argument("--derived-dir", default=None,
                    help="override the derived dir (single-site use)")
    ap.add_argument("--build-dir", default=str(ROOT / "dist/public"),
                    help="public build output to gate for recent-window leaks")
    ap.add_argument("--subscriber-dir", default=str(ROOT / "dist/subscriber"),
                    help="subscriber build output, for the schema-parity check")
    ap.add_argument("--cutoff-date", default=None,
                    help="override the computed cutoff (YYYY-MM-DD, exclusive)")
    args = ap.parse_args()

    con = duckdb.connect()
    sites = ([load_site(args.site)] if args.site
             else [load_site(sid) for sid in site_ids()])

    checks = 0
    failures: list[str] = []
    for site in sites:
        r = _validate_site(site, args, con)
        checks += r.checks
        failures += [f"[{site.id}] {f}" for f in r.failures]

    # The portal and all site folders share one public bundle. Scan it once
    # even with --site, keeping the per-site metadata and parity checks above.
    build_dir = Path(args.build_dir)
    if build_dir.exists():
        cutoff = args.cutoff_date or gate_cutoff()
        leaks = scan_build_for_leaks(build_dir, cutoff)
        checks += 1
        if leaks:
            failures.append(f"LEAK: {len(leaks)} recent-window date(s): {leaks[:5]}")
        else:
            print(f"no-leak gate: nothing dated >= {cutoff} in the public build")

    print()
    if failures:
        print(f"VALIDATION FAILED: {len(failures)} of {checks} check(s) failed")
        for f in failures:
            print(f"  - {f}")
        return 1
    print(f"VALIDATION PASSED: {checks} check(s) across {len(sites)} site(s)")
    return 0


# ---- no-leak gate (issue org-an13) ----------------------------------------
# The gate deliberately does NOT import tiering.py: a security gate must not
# inherit a bug from the code it verifies, so cutoff and date scan are
# re-implemented here independently. Public data must be strictly older than
# (today UTC - RECENT_WINDOW_DAYS); any YYYY-MM-DD at/after the cutoff in a
# scanned data file is a leak.
RECENT_WINDOW_DAYS = 7
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
META_KEYS = frozenset((
    "meta", "generated_at", "generated_by",
    # Provenance: when a published source was fetched or issued. These dates
    # describe the SOURCE DOCUMENT, not observations in the archive, so they
    # cannot leak the withheld window.
    "retrieved", "retrieved_at", "published", "published_fr", "issued",
    "generated_on", "queried_at", "fetched_at",
    # The withholding boundary itself: the first hidden-window date. It is the
    # cutoff, not an observation, so it must not be reported as a leak.
    "cutoff",
))
SCAN_SUFFIXES = frozenset((".json", ".geojson", ".csv", ".html"))


def gate_cutoff(now: datetime | None = None) -> str:
    """First hidden-window date; public data must be strictly older."""
    now = now or datetime.now(UTC)
    return (now.date() - timedelta(days=RECENT_WINDOW_DAYS)).isoformat()


def _in_withheld_window(value: str, cutoff: str) -> bool:
    """True when ``value`` is a date in the withheld window.

    The window runs from the cutoff through today UTC. Dates after today
    cannot be archive observations (the archive is keyed on past UTC days),
    so a forecast window or other future-dated metadata cannot leak it.
    """
    today = (date.fromisoformat(cutoff) + timedelta(days=RECENT_WINDOW_DAYS)).isoformat()
    return cutoff <= value <= today


def _scan_json(node, path: str, cutoff: str, leaks: list[str]) -> None:
    """Walk parsed JSON; skip metadata keys, flag dates in the withheld window."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key in META_KEYS:
                continue
            # A list that exists ONLY to say what is withheld must be skipped:
            # its whole purpose is to enumerate the hidden dates, so scanning it
            # reports the withholding as a leak.
            if key in ("blocked", "withheld", "withheld_days"):
                continue
            _scan_json(value, f"{path}.{key}", cutoff, leaks)
    elif isinstance(node, list):
        for i, value in enumerate(node):
            _scan_json(value, f"{path}[{i}]", cutoff, leaks)
    elif isinstance(node, str):
        for m in DATE_RE.finditer(node):
            if _in_withheld_window(m.group(0), cutoff):
                leaks.append(f"{path}: date {m.group(0)} >= cutoff {cutoff}")


def scan_build_for_leaks(build_dir: Path, cutoff: str,
                         max_report: int = 10) -> list[str]:
    """Leak descriptions for data files dated >= cutoff.

    Scans .json/.geojson (parsed; metadata keys skipped), .csv and .html
    (raw text). sitemap.xml is not scanned: lastmod reflects page mtimes,
    not dataset content.
    """
    leaks: list[str] = []
    for f in sorted(build_dir.rglob("*")):
        if not f.is_file() or f.suffix.lower() not in SCAN_SUFFIXES:
            continue
        rel = f.relative_to(build_dir).as_posix()
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if f.suffix.lower() in (".json", ".geojson"):
            # Escapes can encode digits or hyphens. Always decode those files.
            # Ordinary trajectory coordinates contain no date candidates.
            if "\\" not in text and not DATE_RE.search(text):
                continue
            try:
                _scan_json(json.loads(text), rel, cutoff, leaks)
            except ValueError:
                continue  # malformed JSON is an integrity issue, not a leak
        else:
            for m in DATE_RE.finditer(text):
                if _in_withheld_window(m.group(0), cutoff):
                    leaks.append(
                        f"{rel}: date {m.group(0)} >= cutoff {cutoff}")
        if len(leaks) >= max_report:
            break
    return leaks


if __name__ == "__main__":
    sys.exit(main())
