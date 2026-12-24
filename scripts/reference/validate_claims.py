#!/usr/bin/env python3
"""Claim validation tool (org-fbw3.34.5).

Tests published Airbus statements against what this project actually observed,
and reports a verdict per claim. This is the owner's stated goal: not displaying
Airbus's figures, but testing them against real-world data.

WHAT IT MUST NEVER DO
* Never convert observed flights into an implied build rate. An observation is a
  movement, not production.
* Never say a claim is FALSE because we did not see it. Absence of observation is
  not absence of activity. NOT_OBSERVABLE is a first-class verdict.
* Always print the window, the observation area, and the coverage caveat.

Output: site/static/data/claim_validation.json
Usage: python3 scripts/reference/validate_claims.py
"""
from __future__ import annotations

import argparse
import glob
import importlib.util
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import polars as pl  # pyright: ignore[reportMissingImports]
import yaml  # pyright: ignore[reportMissingImports]

# parents[2], not parents[1]: this file sits at scripts/reference/, so
# parents[1] resolves to scripts/ and every data path below silently breaks.
ROOT = Path(__file__).resolve().parents[2]
# Load the sibling modules by path rather than mutating sys.path and importing
# afterwards: a late import is an E402 violation and the path hack makes static
# analysis unable to resolve the names at all.
def _load_sibling(name: str, subdir: str = "reference"):
    path = ROOT / "scripts" / subdir / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    # Register before exec_module: dataclasses looks the module up in
    # sys.modules, so a module using @dataclass (and
    # "from __future__ import annotations") fails to load without this.
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cv = _load_sibling("claim_verdicts")
_tiering = _load_sibling("tiering", "processing")
add_tier_args = _tiering.add_tier_args
is_public_date = _tiering.is_public_date
resolve_cutoff = _tiering.resolve_cutoff

_siteconfig = _load_sibling("siteconfig", "processing")
_site = _siteconfig.active_site()
HOME = _site.icao

DAILY = _site.derived / "legs"
REGISTRY = _site.derived / "aircraft" / "registry.parquet"
CLAIMS = ROOT / "data" / "reference" / "claims.yaml"
OUT = _site.static_data / "claim_validation.json"
OBS_AREA = f"{int(_site.radius_km)} km circle around {_site.name} ({_site.icao})"
TEST_IDENTITY = "airbus_test_experimental"


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def od_files(cutoff: str | None = None) -> list[str]:
    """Days that actually carry the O/D columns.

    The naive daily/*.parquet glob silently includes *.points.parquet, which
    inflates movement counts by roughly 500x, so it is excluded explicitly.

    A public-tier build must not read the withheld recent window: without this
    the claim evidence carried dates from inside it, which the no-leak gate
    correctly flagged.
    """
    out: list[str] = []
    unreadable: list[str] = []
    for path in sorted(glob.glob(str(DAILY / "*.parquet"))):
        if ".points." in path:
            continue
        if not is_public_date(Path(path).name[:10], cutoff):
            continue
        try:
            names = pl.read_parquet(path).collect_schema().names()
        except Exception as exc:                                # noqa: BLE001
            # A day we cannot read must never count as "no evidence": it would
            # silently shrink coverage and could turn a supported claim into an
            # inconclusive one.
            print(f"  warning: cannot read {Path(path).name}: {exc}",
                  file=sys.stderr)
            unreadable.append(path)
            continue
        if "dep_airport" in names:
            out.append(path)
    if unreadable:
        print(f"  note: {len(unreadable)} day file(s) EXCLUDED from coverage",
              file=sys.stderr)
    return out


def load_od(files: list[str]) -> pl.DataFrame:
    cols = ["date", "icao", "dep_airport", "arr_airport",
            "last_dep_airport", "arr_country", "identity"]
    frames = []
    for path in files:
        names = pl.read_parquet(path).collect_schema().names()
        have = [c for c in cols if c in names]
        if "dep_airport" not in have:
            continue
        frame = pl.read_parquet(path).select(have)
        missing = [c for c in cols if c not in have]
        if missing:
            frame = frame.with_columns([pl.lit(None).alias(c) for c in missing])
        # Do not let a row from another date bypass the file-date tier gate.
        frames.append(frame.select(cols).filter(
            pl.col("date").cast(pl.String) == Path(path).name[:10]
        ))
    if not frames:
        return pl.DataFrame()
    return pl.concat(frames, how="diagonal_relaxed")


def test_icause(files: list[str]) -> set[str]:
    reg = pl.read_parquet(REGISTRY)
    return set(reg.filter(pl.col("identity") == TEST_IDENTITY)["icao"].to_list())


def evidence_for(
    claim: dict, od: pl.DataFrame, tests: set[str], *, tier: str = "subscriber",
    cutoff: str | None = None,
) -> dict:
    """Collect the numbers behind one claim. Never infers a verdict here."""
    params = claim.get("params") or {}
    site = (params.get("site") or "").upper()
    kind = claim.get("kind")
    days = od["date"].n_unique() if od.height else 0

    ev: dict = {"coverage_days": days}

    if not od.height:
        return ev

    if kind == "site_linkage" and site:
        inbound = od.filter(
            (pl.col("dep_airport") == site) & (pl.col("arr_airport") == HOME))
        outbound = od.filter(
            (pl.col("dep_airport") == HOME) & (pl.col("arr_airport") == site))
        n = inbound.height + outbound.height
        ev.update({
            "site": site,
            "observed_count": n,
            "inbound_legs": inbound.height,
            "outbound_legs": outbound.height,
            "distinct_days": pl.concat([inbound, outbound])["date"].n_unique(),
        })

    elif kind == "site_activity" and site:
        touching = od.filter(
            (pl.col("dep_airport") == HOME) | (pl.col("arr_airport") == HOME))
        ev.update({"site": site,
                   "observed_count": touching.filter(
                       pl.col("identity") == TEST_IDENTITY if "identity" in touching.columns
                       else pl.col("icao").is_in(list(tests))).height})

    elif kind == "concentration":
        # The denominator must be actual FLIGHT LEGS, where dep != arr. Rows
        # where dep == arr are "the airframe stayed put at one airport": an
        # observation of position, not a flight. They outnumber real legs
        # (33,626 vs 14,004 in the current window) and would swamp any share.
        #
        # The dataset is NOT Toulouse-only: test airframes are tracked across
        # hundreds of airports, so a share against all legs is meaningful.
        legs = od.filter(
            pl.col("dep_airport").is_not_null()
            & pl.col("arr_airport").is_not_null()
            & (pl.col("dep_airport") != pl.col("arr_airport")))
        touching = legs.filter(
            (pl.col("dep_airport") == HOME) | (pl.col("arr_airport") == HOME))
        ev["observed_count"] = legs.height
        ev["legs_touching_home_site"] = touching.height
        ev["legs_outside_home_site"] = legs.height - touching.height
        if legs.height == 0:
            ev["share_pct"] = None
            ev["concentration_unmeasurable"] = "no flight legs observed"
        else:
            ev["share_pct"] = round(
                100.0 * touching.height / legs.height, 2)

    elif kind == "delivery_reconciliation":
        recon = _site.static_data / "reference" / "delivery_reconciliation.json"
        if recon.exists():
            try:
                doc = json.loads(recon.read_text())
            except (json.JSONDecodeError, OSError) as exc:
                # A corrupt reconciliation file must not crash the run, but it
                # also must not pass as "no evidence": say so instead.
                print(f"  warning: unreadable {recon.name}: {exc}",
                      file=sys.stderr)
                ev["reconciliation_error"] = str(exc)
                return ev
            if not isinstance(doc, dict):
                return ev
            window = doc.get("observed_window")
            if (
                doc.get("site") != _site.id
                or doc.get("tier") != tier
                or "cutoff" not in doc
                or doc["cutoff"] != cutoff
                or not isinstance(window, dict)
                or not isinstance(window.get("to"), str)
                or not is_public_date(window["to"], cutoff)
            ):
                return ev
            tot = doc.get("totals_in_window")
            if not isinstance(tot, dict) or tot.get("ratio") is None:
                return ev
            ev.update({
                "observed_count": tot.get("observed_ferry_outs"),
                "published_deliveries": tot.get("published_deliveries"),
                "ratio": tot.get("ratio"),
                "window": doc.get("observed_window"),
            })
    return ev


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--claims", type=Path, default=CLAIMS)
    add_tier_args(ap)
    args = ap.parse_args()
    cutoff = resolve_cutoff(args)
    OUT.unlink(missing_ok=True)

    files = od_files(cutoff)
    od = load_od(files)
    tests = test_icause(files)

    doc = yaml.safe_load(args.claims.read_text())
    claims = doc.get("claims", [])

    results = []
    for claim in claims:
        ev = evidence_for(claim, od, tests, tier=args.tier, cutoff=cutoff)
        out = cv.evaluate(claim, ev, covered=HOME)
        results.append({
            "id": claim["id"],
            "statement": claim["statement"],
            "source": claim.get("source"),
            "claim_type": claim.get("claim_type"),
            "kind": claim.get("kind"),
            "verdict": out["verdict"],
            "reason": out["reason"],
            "evidence": ev,
        })

    tally: dict[str, int] = {}
    for r in results:
        tally[r["verdict"]] = tally.get(r["verdict"], 0) + 1

    window = {"from": None, "to": None, "days": len(files)}
    if files:
        names = sorted(Path(f).name[:10] for f in files)
        window["from"], window["to"] = names[0], names[-1]

    payload = {
        "description": (
            "Published Airbus statements tested against observed movements. "
            "Aggregate evidence only; never an implied production rate."
        ),
        "generated_at": now_iso(),
        "tier": args.tier,
        "observation_window": window,
        "observation_area": OBS_AREA,
        "tally": tally,
        "claims": results,
        "caveats": [
            "A NOT_OBSERVABLE verdict means this dataset cannot test the claim. "
            "It is NOT a refutation.",
            "Unobserved does not mean undelivered: ADS-B coverage is incomplete.",
            "Only movements inside the observation area are visible.",
            "Observed movements are not a production rate and must never be "
            "presented as one.",
        ],
    }

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, indent=2) + "\n")

    print(f"validated {len(results)} claims "
          f"({window['from']}..{window['to']}, {len(files)} days with O/D)")
    for verdict, n in sorted(tally.items()):
        print(f"  {verdict:<15} {n}")
    print(f"  wrote {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
