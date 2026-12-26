"""Generate tier-scoped LFBO feeds. Preserve build vintages outside Hugo."""

import argparse
import hashlib
import json
import shutil
from collections import defaultdict
from datetime import UTC, datetime
from statistics import mean

import polars as pl
from flight_legs import ROOT, build
from industrial import analyze, parse, shift
from delivery_conversion import conversion
from lfbo_inventory import inventory_snapshot, outlook
from siteconfig import active_site
from tiering import add_tier_args, resolve_cutoff

_SITE = active_site()


def dump(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(obj, sort_keys=True, allow_nan=False, separators=(",", ":")) + "\n"
    )


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def research(rows, context):
    groups = defaultdict(list)
    for r in rows:
        groups[r["date"][:7]].append(r)
    months, studies, imagery = [], [], []
    indexed = {r["date"]: r for r in rows if r["coverage"] == "full"}
    for m, group in groups.items():
        valid = [r for r in group if r["date"] in indexed]
        working = [
            r for r in valid if parse(r["date"]).weekday() < 5 and not r["disrupted"]
        ]
        total = sum(r["exits"] for r in valid)
        complete = (
            len(valid) == len(group)
            and group[0]["date"].endswith("-01")
            and shift(group[-1]["date"], 1)[:7] != m
        )
        months.append(
            {
                "month": m,
                "days": len(valid),
                "complete": complete,
                "exits": total if valid else None,
                "entrants": sum(r["entrants"] for r in valid) if valid else None,
                "final_five_share": round(
                    sum(r["exits"] for r in working[-5:]) / total, 3
                )
                if total and complete
                else None,
            }
        )
    for day, c in sorted(context.items()):
        if day not in indexed:
            continue
        if c.get("event"):
            before, after = [
                [
                    indexed[shift(day, sign * n)]["tests"]
                    for n in range(1, 15)
                    if shift(day, sign * n) in indexed
                ]
                for sign in (-1, 1)
            ]
            studies.append(
                {
                    "date": day,
                    "event": c["event"],
                    "before": mean(before) if len(before) == 14 else None,
                    "after": mean(after) if len(after) == 14 else None,
                    "source": c.get("source"),
                    "recovery_days": next(
                        (
                            n
                            for n in range(1, 15)
                            if shift(day, n) in indexed
                            and indexed[shift(day, n)]["tests"] >= mean(before)
                        ),
                        None,
                    )
                    if len(before) == 14 and sum(before)
                    else None,
                }
            )
        if c.get("satellite_count") is not None and c.get("source"):
            imagery.append(
                {
                    "date": day,
                    "parked": c["satellite_count"],
                    "active": indexed[day]["active"],
                    "source": c["source"],
                }
            )
    return months, studies, imagery


def publish(tier, cutoff, root=ROOT):
    coverage, legs, history = build(cutoff, root)
    ref = root / "data/reference/industrial.json"
    cfg = json.loads(ref.read_text()) if ref.exists() else {}
    context = {
        k: v
        for k, v in cfg.get("calendar", {}).items()
        if k in coverage and v.get("known_on", k) <= max(coverage)
    }
    result = analyze(coverage, legs, history, cfg.get("aircraft", []), context)
    result["monthly"], result["studies"], result["imagery"] = research(
        result["daily"], context
    )
    prior = {m["month"]: m for m in result["monthly"] if m["complete"]}
    for m in result["monthly"]:
        key = str(int(m["month"][:4]) - 1) + m["month"][4:]
        m["year_change"] = (
            m["entrants"] - prior[key]["entrants"]
            if key in prior and m["complete"]
            else None
        )
    result["tier"] = tier
    result["methodology"] = "lfbo-1"
    delivery_ref = root / "data/reference/phils/deliveries.json"
    reference = json.loads(delivery_ref.read_text()) if delivery_ref.exists() else {}
    result["delivery_conversion"] = conversion(
        result["aircraft"], reference, result["as_of"],
        _SITE.id if root == ROOT else "toulouse",
    )
    result["attribution"] = "Derived from adsb.lol historical archives, ODbL 1.0"
    end = result["as_of"]
    # Same rule: the repo root follows the active site; a test fixture root
    # keeps the plain root-relative layout.
    if root == ROOT:
        derived, static = _SITE.derived, _SITE.static_root
    else:
        derived, static = root / "data/derived", root / "site/static"
    api = static / "api/v1"
    for folder in (
        api / "movements",
        api / "aircraft",
        api / "forecasts",
        api / "indicators",
    ):
        folder.mkdir(parents=True, exist_ok=True)
    for path in (api / "movements").glob("????-??-??.parquet"):
        if path.stem not in coverage:
            path.unlink()
    for day in coverage:
        shutil.copyfile(
            derived / "legs" / (day + ".parquet"),
            api / "movements" / (day + ".parquet"),
        )
    pl.DataFrame(history, infer_schema_length=None).write_parquet(
        api / "aircraft/identity-history.parquet"
    )
    latest = result["daily"][-1]
    result["briefing"] = {
        "date": end,
        "metrics": latest,
        "alerts": [x for x in result["alerts"] if x["date"] == end],
        "aged": [
            a["icao"] for a in result["aircraft"] if a["age"] > 30 and not a["exit"]
        ],
    }
    for key in ("daily", "monthly", "family"):
        frame = (
            pl.DataFrame(result[key], infer_schema_length=None)
            if result[key]
            else pl.DataFrame(schema={"name": pl.String})
        )
        frame.write_csv(api / "indicators" / (key + ".csv"))
    dump(api / "coverage.json", coverage)
    dump(api / "indicators/delivery-conversion.json", result["delivery_conversion"])
    dump(
        api / "methodology.json",
        {
            "version": result["methodology"],
            "timezone": "UTC",
            "lookback_days": 30,
            "minimum_circuit_seconds": 300,
            "aged_after_days": 30,
            "flight_leg_date": "departure archive day, or observation day for unpaired arrivals",
            "scope": "LFBO candidates. No confirmation of production or delivery from ADS-B alone.",
        },
    )
    pl.DataFrame(result["daily"], infer_schema_length=None).write_parquet(
        api / "indicators/daily.parquet"
    )
    if result["aircraft"]:
        pl.DataFrame(result["aircraft"], infer_schema_length=None).write_parquet(
            api / "aircraft/lifecycle.parquet"
        )
    else:
        (api / "aircraft/lifecycle.parquet").unlink(missing_ok=True)
    dump(api / "aircraft/lifecycle.json", result["aircraft"])
    if _SITE.icao == "LFBO":
        stock = inventory_snapshot(
            result, coverage, legs, history, cfg.get("aircraft", []),
            _SITE.build_daily if root == ROOT else derived / "daily"
        )
        news = root / "data/reference/phils/deliveries.json"
        stock["outlook"] = (
            outlook(json.loads(news.read_text()), end, cutoff)
            if news.exists()
            else None
        )
        stock["tier"] = tier
        stock["attribution"] = result["attribution"]
        dump(api / "aircraft/inventory.json", stock)
        if root == ROOT:
            dump(
                _SITE.hugo_data / "inventory.json",
                {k: v for k, v in stock.items() if k != "aircraft"},
            )
    dump(api / "alerts.json", result["alerts"])
    dump(api / "briefing.json", result["briefing"])
    dump(static / "data/industrial.json", result)
    archive = derived / "industrial-vintages" / tier
    archive.mkdir(parents=True, exist_ok=True)
    files = {
        str(p.relative_to(api)): digest(p)
        for p in sorted(api.rglob("*"))
        if p.is_file()
        and p.name not in ("manifest.json", "vintages.json", "revisions.json")
    }
    files["../../data/industrial.json"] = digest(static / "data/industrial.json")
    revision = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
    snapshot = archive / (end + "-" + revision + ".json")
    # Store immutable content-addressed artifacts once, including revised legs.
    objects = archive / "objects"
    objects.mkdir(exist_ok=True)
    for name, checksum in files.items():
        dest = objects / checksum
        if not dest.exists():
            tmp = dest.with_suffix(".tmp")
            shutil.copyfile(api / name, tmp)
            tmp.replace(dest)
    if not snapshot.exists():
        dump(
            snapshot,
            {
                "revision": revision,
                "generated_at": datetime.now(UTC).isoformat(),
                "forecast": result["nowcast"],
                "daily": latest,
                "files": files,
            },
        )
    vintages = [
        json.loads(p.read_text())
        for p in sorted(archive.glob("*.json"))
        if p.name[:10] <= end
    ]
    vintages.sort(key=lambda x: x["generated_at"])
    dump(
        api / "forecasts/vintages.json",
        [{k: v for k, v in x.items() if k != "files"} for x in vintages],
    )
    prev = {}
    changes = []
    for v in vintages:
        changes.append(
            {
                "revision": v["revision"],
                "as_of": v["forecast"]["as_of"],
                "changed": sorted(
                    k
                    for k in set(prev) | set(v["files"])
                    if prev.get(k) != v["files"].get(k)
                ),
            }
        )
        prev = v["files"]
    dump(api / "revisions.json", changes)
    dump(
        api / "manifest.json",
        {
            "revision": revision,
            "as_of": end,
            "tier": tier,
            "sha256": files,
            "methodology": result["methodology"],
            "attribution": result["attribution"],
        },
    )
    return result


if __name__ == "__main__":
    args = add_tier_args(argparse.ArgumentParser(description=__doc__)).parse_args()
    print("Industrial data through", publish(args.tier, resolve_cutoff(args))["as_of"])
