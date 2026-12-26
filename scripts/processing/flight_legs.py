"""Normalize full-trace boundaries and older daily summaries into one leg schema."""

from collections import defaultdict
from datetime import date
from hashlib import sha256
from pathlib import Path

import polars as pl
from classify_aircraft import classify, daily_files, load_rules

ROOT = Path(__file__).resolve().parents[2]
# The home site comes from config/sites.yaml (SITE env var, else the
# configured default), so this script is not tied to Toulouse.
from siteconfig import active_site  # noqa: E402
HOME = active_site().icao
_SITE = active_site()
FIELDS = {
    k: pl.String
    for k in [
        "leg_id",
        "date",
        "icao",
        "registration",
        "actype",
        "callsign",
        "identity",
        "family",
        "confidence",
        "dep_airport",
        "dep_country",
        "arr_airport",
        "arr_country",
        "last_dep_airport",
        "last_dep_country",
        "quality",
    ]
}
FIELDS.update(
    {
        k: pl.Float64
        for k in [
            "dep_ts",
            "arr_ts",
            "dep_dist_km",
            "arr_dist_km",
            "last_dep_ts",
            "duration_seconds",
            "max_alt_ft",
        ]
    }
)
FIELDS.update(
    dep_in_region=pl.Boolean, arr_in_region=pl.Boolean, ground_airports=pl.Int32
)


def boundaries(row):
    """Yield (kind, time, airport, country, distance, peak). Never invent missing times."""
    raw = row.get("boundaries")
    if raw is not None:
        if raw == "unavailable":
            return []
        events = set()
        for item in filter(None, raw.split(";")):
            kind, ts, code, country, distance, peak = item.split(",")
            events.add((kind, float(ts), code, country, float(distance), float(peak)))
        return sorted(events, key=lambda x: (x[1], x[0], x[2:]))
    # Daily fields retain only first landing and first/last origin. Refuse
    # to pair across ambiguous sequences, even when both airports are known.
    events = []
    for prefix in ("dep", "arr", "last_dep"):
        ts = row.get(prefix + "_ts")
        if ts is None or (prefix == "last_dep" and ts == row.get("dep_ts")):
            continue
        events.append(
            (
                "A" if prefix == "arr" else "D",
                ts,
                row.get(prefix + "_airport") or "",
                row.get(prefix + "_country") or "",
                row.get(prefix + "_dist_km"),
                -1,
            )
        )
    return sorted(events, key=lambda e: e[1])


def leg(row, dep, arr, quality):
    result = {
        k: row.get(k)
        for k in (
            "date",
            "icao",
            "registration",
            "actype",
            "callsign",
            "identity",
            "family",
            "confidence",
        )
    }
    result["quality"] = quality
    for side, event in (("dep", dep), ("arr", arr)):
        _, ts, code, cc, dist, _peak = event or (None, None, "", "", None, -1)
        if dist is not None and not 0 <= dist <= 8:
            code = ""
        result.update(
            {
                side + "_airport": code or None,
                side + "_country": cc if code else None,
                side + "_dist_km": dist if code else None,
                side + "_ts": ts if code else None,
                side + "_in_region": code == HOME,
            }
        )
    for key in ("airport", "country", "ts"):
        result["last_dep_" + key] = result["dep_" + key]
    result["ground_airports"] = len(
        {result["dep_airport"], result["arr_airport"]} - {None}
    )
    result["max_alt_ft"] = arr[5] if arr and arr[5] >= 0 else None
    if result["dep_ts"] is not None and result["arr_ts"] is not None:
        result["duration_seconds"] = result["arr_ts"] - result["dep_ts"]
    else:
        result["quality"] = "partial"
        result["duration_seconds"] = None
    key = [
        result[k]
        for k in ("icao", "date", "dep_ts", "arr_ts", "dep_airport", "arr_airport")
    ]
    result["leg_id"] = sha256(str(key).encode()).hexdigest()[:20]
    return result


def reconstruct(rows):
    pending = {}
    for row in rows:
        key = row["icao"]
        legacy = row.get("boundaries") is None
        events = boundaries(row)
        if legacy and len(events) > 2:
            for e in events:
                yield leg(
                    row,
                    e if e[0] == "D" else None,
                    e if e[0] == "A" else None,
                    "partial",
                )
            continue
        for e in events:
            prev = pending.pop(key, None)
            if prev:
                old, origin = prev
                gap = e[1] - origin[1]
                adjacent = (
                    date.fromisoformat(row["date"]) - date.fromisoformat(old["date"])
                ).days
                if (
                    e[0] == "D"
                    and not e[2]
                    and adjacent == 1
                    and 0 < gap < 86400
                    and not legacy
                    and old.get("boundaries") is not None
                ):
                    # Trace resumes airborne on the following UTC date.
                    pending[key] = prev
                    continue
                if (
                    e[0] == "A"
                    and 0 < gap < 86400
                    and (
                        adjacent == 0
                        or (
                            adjacent == 1
                            and not legacy
                            and old.get("boundaries") is not None
                        )
                    )
                ):
                    yield leg(old, origin, e, "summary" if legacy else "paired")
                    continue
                yield leg(old, origin, None, "partial")
            if e[0] == "D":
                pending[key] = (row, e)
            else:
                yield leg(row, None, e, "partial")
    for row, origin in pending.values():
        yield leg(row, origin, None, "partial")


def build(cutoff, root=ROOT):
    # For the repo root the active site decides (a second airport has its own
    # derived tree); an explicit other root is a test fixture using the plain
    # root-relative layout.
    source = (_SITE.build_daily) if root == ROOT else (root / "data/derived/daily")
    files = daily_files(source, cutoff)
    rules = load_rules(root / "config/classification_rules.yaml")
    families = {r["code"]: r["family"] for r in rules["airbus_types"]}
    coverage, rows, history = {}, [], []
    for path in files:
        df = pl.read_parquet(path)
        level = "summary" if "dep_airport" in df.columns else "unavailable"
        if level == "summary" and not any(
            df[c].count() for c in ("dep_airport", "arr_airport") if c in df.columns
        ):
            level = "unavailable"
        if "boundaries" in df.columns:
            level = (
                "full"
                if df.height and "unavailable" not in df["boundaries"]
                else "unavailable"
            )
        # A filtered day can be empty even with full source coverage.
        for value in ("full", "summary", "unavailable"):
            if "scope_coverage_" + value in df.columns:
                level = value
        coverage[path.stem] = level
        for r in df.sort("icao").iter_rows(named=True):
            if r["date"] != path.stem:
                raise ValueError(f"archive date mismatch in {path}")
            r["callsigns"] = (r.get("callsigns") or "").split("|") + [r.get("callsign") or ""]
            classification = classify(r, rules)
            r.update(
                identity=classification["identity"],
                confidence=classification["confidence"],
                family=families.get(r.get("actype"), "Unknown"),
            )
            history.append(
                {
                    k: r.get(k)
                    for k in (
                        "date",
                        "icao",
                        "registration",
                        "actype",
                        "callsign",
                        "identity",
                        "family",
                        "was_on_ground",
                        "min_dist_km",
                    )
                }
            )
            if level != "unavailable":
                rows.append(r)
    by_day = defaultdict(list)
    for r in reconstruct(rows):
        if r["ground_airports"]:
            by_day[r["date"]].append(r)
    folder = source.parent / "legs"
    folder.mkdir(exist_ok=True)
    for path in folder.glob("????-??-??.parquet"):
        if path.stem not in coverage:
            path.unlink()
    for day in coverage:
        frame = pl.DataFrame(by_day[day], schema=FIELDS).sort(
            ["icao", "dep_ts", "arr_ts"]
        )
        frame.write_parquet(folder / (day + ".tmp"))
        (folder / (day + ".tmp")).replace(folder / (day + ".parquet"))
    return coverage, by_day, history
