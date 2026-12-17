#!/usr/bin/env python3
"""Classify every observed aircraft into the Toulouse industrial context.

Reads the daily tiers produced by the ingest loop, builds one persistent
identity record per aircraft, and applies the rules in
config/classification_rules.yaml.

The output is a registry with, for each aircraft:
  * identity (ICAO, registration, type)
  * the callsigns seen and the days observed
  * a category (test_candidate / beluga / airbus_type / other)
  * a confidence level (CONFIRMED / HIGH / PROBABLE / POSSIBLE / UNKNOWN)
  * an explicit evidence list, so no classification is ever silent

Classification is deliberately conservative. An Airbus-built airliner in
ordinary service is NOT an industrial signal, and is reported as `airbus_type`
context rather than as test activity.

Usage:
    python3 scripts/processing/classify_aircraft.py
    python3 scripts/processing/classify_aircraft.py --rules config/classification_rules.yaml
"""
from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from pathlib import Path

# duckdb and polars are declared project dependencies installed in the
# project virtualenv (.venv). They import cleanly at runtime; the workspace
# analyzer resolves from ~/org with the system interpreter and cannot see the
# project venv, so the import-resolution error is suppressed here rather than
# by polluting the workspace root with a global config.
import duckdb  # pyright: ignore[reportMissingImports]
import polars as pl  # pyright: ignore[reportMissingImports]
import yaml
from tiering import add_tier_args, resolve_cutoff

ROOT = Path(__file__).resolve().parents[2]
from siteconfig import active_site  # site-scoped derived paths
_SITE = active_site()

CATEGORIES = ("test_candidate", "beluga", "airbus_type", "other")
CONFIDENCES = ("CONFIRMED", "HIGH", "PROBABLE", "POSSIBLE", "UNKNOWN")

# Columns produced by the aggregation query, in order.
AGG_COLS = (
    "icao", "registration", "actype", "first_ts", "last_ts", "points",
    "local_points", "was_on_ground", "max_alt_ft", "max_gs_kt", "min_dist_km",
    "new_leg_count", "days_observed", "callsigns",
)


def load_rules(path: Path) -> dict:
    try:
        data = yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError) as exc:
        raise SystemExit(f"cannot read rules {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise SystemExit(f"rules file {path} is not a mapping")
    return data


def daily_files(daily_dir: Path, cutoff: str | None = None) -> list[Path]:
    """Daily tier files only.

    The point-tier files share this directory and end in `.points.parquet`;
    including them would double-count every aircraft, so they are excluded.
    With a cutoff (public tier), days dated >= cutoff are excluded so the
    registry reflects only data older than the rolling hidden window.
    """
    files = [p for p in sorted(daily_dir.glob("*.parquet"))
             if ".points." not in p.name
             and (cutoff is None or p.stem < cutoff)]
    return files


def longest_prefix_match(value: str | None,
                         rules: list[dict]) -> tuple[str, str, str] | None:
    """Return (pattern, signal, meaning) for the longest matching prefix."""
    if not value:
        return None
    best: tuple[int, str, str, str] | None = None
    for rule in rules or []:
        pat = str(rule.get("pattern", ""))
        if pat and value.upper().startswith(pat.upper()) and (
                best is None or len(pat) > best[0]):
            best = (len(pat), pat,
                    str(rule.get("signal", "moderate")),
                    str(rule.get("meaning", "")))
    if best is None:
        return None
    return best[1], best[2], best[3]


def classify(reg: dict, rules: dict) -> dict:
    """Classify one aircraft registry record.

    Returns category, confidence, evidence and corroboration.
    """
    registration = reg.get("registration")
    actype = reg.get("actype") or ""
    callsigns = reg.get("callsigns") or []

    evidence: list[str] = []
    strong = 0

    # --- registration evidence ------------------------------------------
    reg_rules = rules.get("registrations") or []
    match = longest_prefix_match(registration, reg_rules)
    if match is not None:
        pat, signal, meaning = match
        evidence.append(f"registration {registration} matches {pat}- ({meaning})")
        if signal == "strong":
            strong += 1
    beluga_corroboration = any(
        r.get("corroborates") == "beluga"
        for r in reg_rules
        if r.get("pattern") and registration
        and str(registration).upper().startswith(str(r["pattern"]).upper())
    )

    # --- callsign evidence ----------------------------------------------
    cs_rules = rules.get("callsigns") or []
    cs_pat = cs_meaning = None
    for cs in callsigns:
        found = longest_prefix_match(cs, cs_rules)
        if found is not None:
            cs_pat, _signal, cs_meaning = found
            break
    if cs_pat:
        evidence.append(f"callsign {cs_pat}* ({cs_meaning})")
        strong += 1
        if any(r.get("corroborates") == "beluga" for r in cs_rules
               if r.get("pattern") == cs_pat):
            beluga_corroboration = True

    # --- type evidence: corroboration only, never sufficient alone -------
    airbus_types = {str(t.get("code", "")): str(t.get("family", ""))
                    for t in (rules.get("airbus_types") or []) if t.get("code")}
    family = airbus_types.get(actype)
    is_airbus_type = family is not None
    if is_airbus_type and family:
        evidence.append(f"aircraft type {actype} is an Airbus {family}")

    # --- Beluga ----------------------------------------------------------
    beluga_cfg = rules.get("beluga") or {}
    beluga_types = {str(t.get("code", "")): str(t.get("meaning", ""))
                    for t in (beluga_cfg.get("types") or []) if t.get("code")}
    ambiguous = {str(t.get("code", "")): str(t.get("meaning", ""))
                 for t in (beluga_cfg.get("ambiguous_types") or []) if t.get("code")}
    corr_patterns = [str(c.get("pattern", ""))
                     for c in (beluga_cfg.get("corroboration_callsigns") or [])
                     if c.get("pattern")]

    is_beluga = False
    if actype in beluga_types:
        is_beluga = True
        evidence.append(f"type {actype} is a Beluga ({beluga_types[actype]})")
    elif actype in ambiguous:
        # A306 covers both ordinary freighters and BelugaST; only count it with
        # an independent strong signal.
        if cs_pat and any(cs_pat.startswith(c) for c in corr_patterns):
            is_beluga = True
            evidence.append(
                f"type {actype} ({ambiguous[actype]}) with {cs_pat}* callsign "
                "treated as Beluga")
        elif beluga_corroboration:
            is_beluga = True
            evidence.append(
                f"type {actype} ({ambiguous[actype]}) with Beluga corroboration")
    if beluga_corroboration and registration and str(registration).upper().startswith("F-GXL"):
        evidence.append("registration is in the verified BelugaXL F-GXL series")

    # --- local activity pattern: weak, corroboration only ----------------
    min_dist = reg.get("min_dist_km")
    points = reg.get("points") or 0
    local = min_dist is not None and float(min_dist) <= 3.0 and points >= 100
    if local:
        evidence.append("repeated activity within 3 km of LFBO across the period")

    # --- confidence ------------------------------------------------------
    if strong >= 2:
        confidence = "CONFIRMED"
    elif strong == 1 and (is_airbus_type or local):
        confidence = "HIGH"
    elif strong == 1:
        confidence = "PROBABLE"
    elif is_airbus_type and local:
        confidence = "POSSIBLE"
    else:
        confidence = "UNKNOWN"

    if is_beluga:
        category = "beluga"
    elif strong >= 1 and is_airbus_type:
        # A manufacturer/test registration or callsign is necessary but NOT
        # sufficient: the airframe must also be an Airbus type. Without the
        # second condition a Daher TBM9 or an ATR with an F-WW- registration was
        # filed as an Airbus test candidate (org-fbw3.31), even though a test
        # registration says nothing about who BUILT the aircraft.
        category = "test_candidate"
    elif strong >= 1:
        # Test-registered, but not an Airbus airframe. Keep it visible and
        # clearly labelled rather than silently discarding the signal.
        category = "test_registration_non_airbus"
    elif is_airbus_type:
        category = "airbus_type"
    else:
        category = "other"

    if not evidence:
        evidence.append("no Airbus-specific signal found")

    # ------------------------------------------------------------------
    # Two INDEPENDENT dimensions (review §2B).
    #
    # `category` above answers one mixed question, so an A350 flying an
    # ordinary airline service and a manufacturer test airframe can land in
    # the same bucket. Industrial indicators must not be inflated by ordinary
    # commercial traffic, so identity ("what the aircraft is") and activity
    # ("what it was seen doing") are now reported separately.
    # ------------------------------------------------------------------
    # --- identity: what the aircraft IS -------------------------------
    if is_beluga:
        identity = "beluga_transport"
    elif strong >= 1 and is_airbus_type:
        # A test/experimental AIRBUS airframe. The type check is required: a
        # test registration alone does not make an ATR or a Daher a test
        # airframe (org-fbw3.31).
        identity = "airbus_test_experimental"
    elif is_airbus_type:
        identity = "airbus_manufactured"
    else:
        identity = "other_unknown"

    # --- activity: what it was SEEN DOING -----------------------------
    # Derived from behaviour, not identity: a test airframe parked for a month
    # is "local_presence", not a test flight.
    from calculate_metrics import looks_like_flight
    if is_beluga and local and looks_like_flight(reg):
        activity = "logistics_movement"
    elif category == "test_candidate" and local and looks_like_flight(reg):
        activity = "candidate_test_flight"
    elif category in ("test_candidate", "beluga"):
        activity = "local_presence"
    elif local:
        # Ordinary traffic that happens to come close: clearly NOT industrial.
        activity = "ordinary_commercial_operation" if not is_airbus_type \
            else "repeated_local_activity"
    elif points > 0:
        activity = "local_presence"
    else:
        activity = "unknown"

    return {
        "category": category,
        "identity": identity,
        "activity": activity,
        "confidence": confidence,
        "evidence": "; ".join(evidence),
        "strong_signals": strong,
        "is_airbus_type": is_airbus_type,
        "local_pattern": local,
    }


def build_registry(files: list[Path], con: duckdb.DuckDBPyConnection) -> list[dict]:
    """Aggregate every daily tier into one record per aircraft."""
    if not files:
        return []
    paths = [str(p) for p in files]
    rows = con.execute("""
        SELECT icao,
               arg_max(registration, date) FILTER (WHERE registration IS NOT NULL),
               arg_max(actype, date) FILTER (WHERE actype IS NOT NULL),
               min(first_ts),
               max(last_ts),
               sum(points),
               sum(local_points),
               bool_or(was_on_ground),
               max(max_alt_ft),
               max(max_gs_kt),
               min(min_dist_km),
               sum(new_leg_count),
               count(*),
               string_agg(DISTINCT callsign, '|' ORDER BY callsign)
        FROM read_parquet(?, union_by_name=true)
        GROUP BY icao ORDER BY icao
    """, [paths]).fetchall()

    out: list[dict] = []
    for row in rows:
        rec = dict(zip(AGG_COLS, row, strict=True))
        cs = rec["callsigns"]
        rec["callsigns"] = [c for c in cs.split("|") if c] if cs else []
        out.append(rec)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--daily-dir", default=str(_SITE.derived / "daily"),
                    help="directory holding the daily tier parquet files")
    ap.add_argument("--rules", default=str(ROOT / "config/classification_rules.yaml"))
    ap.add_argument("--out-dir", default=str(_SITE.derived / "aircraft"))
    add_tier_args(ap)
    args = ap.parse_args()

    cutoff = resolve_cutoff(args)
    rules = load_rules(Path(args.rules))
    files = daily_files(Path(args.daily_dir), cutoff)
    if not files:
        print(f"error: no daily tier files in {args.daily_dir}", file=sys.stderr)
        return 1

    con = duckdb.connect()
    registry = build_registry(files, con)
    print(f"registry: {len(registry)} aircraft from {len(files)} daily files")

    records: list[dict] = []
    for reg in registry:
        records.append({"icao": reg["icao"],
                        "registration": reg["registration"],
                        "actype": reg["actype"],
                        "first_ts": reg["first_ts"],
                        "last_ts": reg["last_ts"],
                        "days_observed": reg["days_observed"],
                        "points": reg["points"],
                        "local_points": reg["local_points"],
                        "new_leg_count": reg["new_leg_count"],
                        "min_dist_km": reg["min_dist_km"],
                        "max_alt_ft": reg["max_alt_ft"],
                        "callsigns": "|".join(reg["callsigns"]),
                        **classify(reg, rules)})

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    df = pl.DataFrame(records)
    df.write_parquet(out_dir / "registry.parquet")
    df.write_csv(out_dir / "registry.csv")

    by_cat: dict[str, int] = defaultdict(int)
    by_conf: dict[str, int] = defaultdict(int)
    for rec in records:
        by_cat[rec["category"]] += 1
        by_conf[rec["confidence"]] += 1

    print("\ncategory breakdown:")
    for cat in CATEGORIES:
        print(f"  {cat:16} {by_cat.get(cat, 0)}")
    print("\nconfidence breakdown:")
    for c in CONFIDENCES:
        print(f"  {c:10} {by_conf.get(c, 0)}")
    print(f"\nwrote {out_dir}/registry.parquet and registry.csv")

    print("\ntop test candidates and Beluga:")
    tests = [r for r in records if r["category"] in ("test_candidate", "beluga")]
    tests.sort(key=lambda r: -r["points"])
    for r in tests[:15]:
        print(f"  {r['icao']} {str(r['registration'] or '-'):8} "
              f"{str(r['actype'] or '-'):5} {r['category']:15} "
              f"{r['confidence']:9} {r['points']:6} pts "
              f"{r['days_observed']}d min={float(r['min_dist_km']):.2f}km")
    return 0


if __name__ == "__main__":
    sys.exit(main())
