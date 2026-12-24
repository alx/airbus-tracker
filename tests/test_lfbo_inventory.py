import json
import shutil
import sys
import unittest
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/processing"))
from lfbo_inventory import outlook, sector, shift
from publish_industrial import _SITE, publish


class Inventory(unittest.TestCase):
    def test_outlook(self):
        def row(i, day, kind):
            return {
                "site": "toulouse",
                "msn": str(i),
                "registration": f"REG{i}",
                "date": day,
                "text": "A321-200 " + kind,
            }

        news = {
            "generated_at": "2026-03-01T10:00:00Z",
            "coverage": {"from": "2026-01-01", "to": "2026-02-28"},
            "first_flights": [
                row(i, "2026-01-01", "first flight at Toulouse") for i in range(10)
            ]
            + [
                row(20, "2026-02-28", "first flight at Toulouse"),
                row(
                    21,
                    "2026-02-28",
                    "first flight at Mobile and A320 first flight at Toulouse",
                ),
            ],
            "deliveries": [row(i, "2026-01-31", "TLS to BCN") for i in range(6)],
        }
        self.assertIsNone(outlook(news, "2026-03-01", "2026-03-01"))
        result = outlook(news, "2026-03-04", None)
        self.assertEqual(
            (result["pending"], result["scored"], result["expected"]), (5, 1, 0.6)
        )
        news["first_flights"].pop(0)
        self.assertIsNone(outlook(news, "2026-03-04", None)["expected"])

    @unittest.skipUnless(_SITE.icao == "LFBO", "Toulouse only")
    def test_publish(self):
        self.assertIsNone(sector(43.6441139, 1.3459333))
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "data/derived/daily"
            folder.mkdir(parents=True)
            (root / "config").mkdir()
            shutil.copyfile(
                ROOT / "config/classification_rules.yaml",
                root / "config/classification_rules.yaml",
            )
            for i in range(41):
                day = shift("2026-01-01", i)
                t = int(datetime.fromisoformat(day).replace(tzinfo=UTC).timestamp())

                def record(key, boundaries="", day=day, t=t):
                    return {
                        "icao": key,
                        "date": day,
                        "actype": "A359",
                        "registration": "F-WWAB",
                        "callsign": "AIB01AB",
                        "was_on_ground": True,
                        "min_dist_km": 1.0,
                        "points": 200,
                        "local_points": 100,
                        "max_alt_ft": 20000,
                        "first_ts": t,
                        "last_ts": t + 1000,
                        "boundaries": boundaries,
                    }

                rows = [record("prep")]
                if i in (30, 39):
                    rows.append(
                        record(
                            "hold" if i == 30 else "test",
                            f"D,{t},LFBO,FR,1,0;A,{t + 900},LFBO,FR,1,20000",
                        )
                    )
                pl.DataFrame(rows).write_parquet(folder / (day + ".parquet"))

            def point(key, dt):
                return {
                    "icao": key,
                    "ts_utc": t + dt,
                    "lat": 43.635,
                    "lon": 1.346,
                    "on_ground": True,
                }

            points = [point(k, d) for k in ("prep", "hold") for d in (0, 30)]
            path = folder / (day + ".points.parquet")
            pl.DataFrame(points).write_parquet(path)

            def run(cutoff=None):
                publish("public" if cutoff else "subscriber", cutoff, root)
                return json.loads(
                    (root / "site/static/api/v1/aircraft/inventory.json").read_text()
                )

            stock = run()
            self.assertEqual(
                [stock[k] for k in ("preparing", "testing", "holding")], [1, 1, 1]
            )
            self.assertEqual(stock["ages"]["A350"]["8–14"], 1)
            public = run(day)
            self.assertIsNone(public["holding"])
            self.assertEqual(public["unresolved"], 1)
            self.assertEqual(public["point_days"], 0)
            points[1]["ts_utc"] = t + 121
            points[3]["on_ground"] = False
            pl.DataFrame(points).write_parquet(path)
            self.assertEqual(run()["preparing"], 0)
