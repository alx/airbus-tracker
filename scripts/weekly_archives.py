"""Build separate weekly download catalogues from already tiered site builds."""
import csv
import hashlib
import io
import json
import shutil
import tempfile
import zipfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DAY = timedelta(days=1)
WEEK = 7 * DAY
TEST = "test_flight_candidates"
AREA = "unique_aircraft"
BELUGA = "beluga_movements"
NOTICE = """Contains information from the adsb.lol historical archive.
https://www.adsb.lol/docs/open-data/historical
Derived observations are shared under ODbL 1.0.
https://opendatacommons.org/licenses/odbl/1-0/
Counts are distinct ICAO addresses per UTC day, summed as aircraft-days.
Test candidates are inferred. Activity cannot establish production or deliveries.
Area observations include ground activity. Missing comparisons are null.
"""


def encode(obj):
    return (json.dumps(obj, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def observations(data, tier, today, site):
    if data["meta"]["tier"] != tier:
        raise ValueError(f"{site}: wrong input edition")
    keys = [TEST, AREA] + ([BELUGA] if site == "toulouse" else [])
    dates = data["dates"]
    if not dates or any(len(data[key]) != len(dates) for key in keys):
        raise ValueError(f"{site}: missing or misaligned series")
    rows = {}
    cutoff = today - WEEK if tier == "public" else today
    for i, stamp in enumerate(dates):
        d = date.fromisoformat(stamp)
        if d in rows or stamp != d.isoformat() or d >= cutoff:
            raise ValueError(f"{site}: duplicate, invalid or embargoed date {stamp}")
        values = {k: data[k][i] for k in keys}
        if any(v is not None and (type(v) is not int or v < 0) for v in values.values()):
            raise ValueError(f"{site}: invalid count on {stamp}")
        if None not in values.values():
            rows[d] = values
        else:
            rows[d] = None
    return rows


def totals(rows, monday):
    days = [rows.get(monday + i * DAY) for i in range(7)]
    if not all(days):
        return None
    return {key: sum(row[key] for row in days) for key in days[0]}


def signals(rows, monday, current):
    previous = [totals(rows, monday - i * WEEK) for i in range(1, 5)]
    def change(value, base):
        return round(100 * (value / base - 1), 2) if base else None

    metrics = {}
    for key, value in current.items():
        prior = previous[0][key] if previous[0] else None
        mean = sum(w[key] for w in previous) / 4 if all(previous) else None
        metrics[key] = dict(prior=prior, change_pct=change(value, prior),
                            prior_four_week_mean=mean, vs_mean_pct=change(value, mean))
    return dict(metrics=metrics, tests_per_1000_area_days=(
        round(1000 * current[TEST] / current[AREA], 3) if current[AREA] else None))


def package(rows, monday, site, tier, counts):
    end = monday + WEEK
    summary = dict(schema=1, site=site, tier=tier, unit="aircraft-days",
                   start=monday.isoformat(), through=(end - DAY).isoformat(),
                   public_from=(end + WEEK).isoformat(), totals=counts)
    stream = io.StringIO()
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(["date_utc", *counts])
    for i in range(7):
        d = monday + i * DAY
        writer.writerow([d.isoformat(), *(rows[d][key] for key in counts)])
    files = {"daily.csv": stream.getvalue().encode(), "summary.json": encode(summary),
             "LICENSE.txt": NOTICE.encode()}
    if tier == "subscriber":
        files["signals.json"] = encode(signals(rows, monday, counts))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        for name, payload in sorted(files.items()):
            z.writestr(zipfile.ZipInfo(name), payload, compress_type=zipfile.ZIP_DEFLATED)
    return buffer.getvalue()


def build(root, today):
    # Fixed disjoint destinations. Never copy a subscriber tree into a website.
    dist = root / "dist"
    if dist.is_symlink():
        raise ValueError("dist must be a local directory")
    sites = sorted(p.parent.parent.name for p in (dist / "public").glob("*/data/daily.json"))
    if not sites or any(not s.isascii() or not s.isalnum() for s in sites):
        raise ValueError("no valid public site inventory")
    private = dist / "weekly-private"
    outputs = {}
    with tempfile.TemporaryDirectory(dir=dist) as temp:
        for tier in ("public", "subscriber"):
            tree = dist / tier
            if tree.is_symlink() or sorted(p.parent.parent.name for p in tree.glob("*/data/daily.json")) != sites:
                raise ValueError("site inventories differ or edition is a symlink")
            for site in sites:
                source = tree / site / "data/daily.json"
                if source.resolve() != source.absolute():
                    raise ValueError("linked source directory")
                rows = observations(json.loads(source.read_text()), tier, today, site)
                target = tree / site / "weekly" if tier == "public" else private / site
                if target.is_symlink() or target.parent.is_symlink():
                    raise ValueError("linked archive destination")
                stage = Path(temp) / tier / site
                stage.mkdir(parents=True)
                entries, gaps = [], []
                monday = min(rows) + DAY * (-min(rows).weekday() % 7)
                limit = today - WEEK if tier == "public" else today
                while monday + WEEK <= limit:
                    counts = totals(rows, monday)
                    if counts is None:
                        gaps.append(monday.isoformat())
                    else:
                        data = package(rows, monday, site, tier, counts)
                        name = f"{site}-{monday.isoformat()}.zip"
                        (stage / name).write_bytes(data)
                        entries.append(dict(file=name, monday=monday.isoformat(),
                                            sha256=hashlib.sha256(data).hexdigest()))
                    monday += WEEK
                entries.reverse()
                index = dict(schema=1, site=site, tier=tier, weeks=entries,
                             incomplete_week_starts=gaps)
                (stage / "index.json").write_bytes(encode(index))
                links = "".join(f'<li><a href="{e["file"]}">Week of {e["monday"]} UTC · ZIP</a></li>'
                                for e in entries)
                (stage / "index.html").write_text(
                    '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
                    f'<title>{site} weekly archives</title><h1>{site.title()} weekly archives</h1>'
                    f'<p>{tier.title()} · Monday–Sunday UTC · complete weeks only. '
                    'Public downloads follow seven days after the week closes.</p>'
                    '<a href="index.json">JSON catalogue with SHA-256 checksums and gaps</a>'
                    f'<ul>{links}</ul><p>{NOTICE}</p>')
                outputs[target] = stage
        for target, stage in outputs.items():
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                if not (target / "index.json").is_file():
                    raise ValueError(f"refusing to replace unmanaged directory {target}")
                shutil.rmtree(target)
            stage.rename(target)
            print(target, len(list(target.glob("*.zip"))), "weeks")


if __name__ == "__main__":
    build(ROOT, datetime.now(UTC).date())
