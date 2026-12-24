import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/processing"))
from flight_legs import reconstruct
from industrial import analyze, distribution, forecast, shift
from publish_industrial import publish
from calculate_metrics import compute
from detect_events import build_events

DAY = "2026-03-01"
CIRCUIT = "D,100,LFBO,FR,1,-1;A,3600,LFBO,FR,1,19000"
EXIT = "D,4200,LFBO,FR,1,-1;A,9000,LEMD,ES,1,31000"


def row(d=DAY, b=CIRCUIT, icao="abc123"):
    return {
        "date": d,
        "icao": icao,
        "actype": "A359",
        "registration": "F-WWAA",
        "callsign": "AIB123",
        "boundaries": b,
        "identity": "airbus_test_experimental",
        "family": "A350",
        "confidence": "HIGH",
        "was_on_ground": True,
        "min_dist_km": 1.0,
        "max_alt_ft": 19000,
        "new_leg_count": 1,
        "local_points": 100,
        "points": 120,
        "source_mask": 1,
        "first_ts": 100.0,
        "last_ts": 9000.0,
        "max_gs_kt": 405.0,
    }


def fixture(root):
    folder = root / "data/derived/daily"
    folder.mkdir(parents=True, exist_ok=True)
    (root / "config").mkdir(exist_ok=True)
    shutil.copyfile(
        ROOT / "config/classification_rules.yaml",
        root / "config/classification_rules.yaml",
    )
    for n in range(-31, 3):
        d = shift(DAY, n)
        records = [
            dict(
                row(d, "", "111111"),
                registration="D-ABCD",
                callsign="DLH123",
                actype="A320",
            )
        ]
        if n >= 0:
            records.append(row(d, EXIT if n == 2 else CIRCUIT))
        pl.DataFrame(records).write_parquet(folder / (d + ".parquet"))


class TestIndustrial(unittest.TestCase):
    def test_multiple_legs(self):
        flights = list(
            reconstruct(
                [
                    row(
                        b=EXIT
                        + ";D,10000,LEMD,ES,1,-1;A,14000,LFBO,FR,1,30000;D,15000,LFBO,FR,1,-1;A,18300,EDDH,DE,1,23000"
                    )
                ]
            )
        )
        self.assertEqual([x["arr_airport"] for x in flights], ["LEMD", "LFBO", "EDDH"])
        self.assertEqual(len({x["leg_id"] for x in flights}), 3)

    def test_midnight_and_missing_airport(self):
        flights = list(
            reconstruct(
                [
                    row(b="D,86200,LFBO,FR,1,-1"),
                    row(shift(DAY, 1), "D,86401,,,-1,-1;A,89000,LEMD,ES,1,20000"),
                ]
            )
        )
        self.assertEqual([x["duration_seconds"] for x in flights], [2800])
        flights = list(
            reconstruct(
                [
                    row(
                        b="D,100,LFBO,FR,1,-1;A,1000,,,-1,5000;D,2000,,,-1,-1;A,3000,LEMD,ES,1,9000"
                    )
                ]
            )
        )
        self.assertTrue(all(x["quality"] == "partial" for x in flights))

    def test_old_ambiguous_day(self):
        r = dict(
            row(b=None),
            dep_ts=30,
            dep_airport="LFBO",
            arr_ts=800,
            arr_airport="EDDH",
            last_dep_ts=900,
            last_dep_airport="LFBO",
        )
        self.assertFalse(any(x["quality"] != "partial" for x in reconstruct([r])))

    def test_cohort(self):
        c = {shift(DAY, n): "full" for n in range(-30, 4)}
        records = [
            row(),
            row(shift(DAY, 1), EXIT),
            row(shift(DAY, 2), "D,101,LEMD,ES,1,-1;A,900,LFBO,FR,1,30000"),
        ]
        movements = {r["date"]: list(reconstruct([r])) for r in records}
        result = analyze(c, movements, records)
        self.assertEqual([r["active"] for r in result["daily"][-4:]], [1, 0, 1, 1])
        self.assertEqual(result["aircraft"][0]["returns"], 1)
        c.pop(shift(DAY, -4))
        self.assertFalse(analyze(c, movements, records)["aircraft"])

    def test_censoring_and_suppression(self):
        self.assertEqual(distribution([(2, True), (4, None), (6, None)])["p50"], None)
        self.assertEqual(distribution([(2, None), (3, True), (5, True)])["p50"], 3)
        self.assertIsNone(forecast(DAY, [], {})["expected"])
        c = {shift(DAY, -i): "full" for i in range(60)}
        self.assertEqual(
            forecast(DAY, [{"age": 5, "exit": DAY}] * 21, c)["expected"], 21
        )

    def test_cutoff_and_vintages(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixture(root)
            full = publish("subscriber", None, root)
            self.assertEqual(full["aircraft"][0]["tests"], 2)
            self.assertEqual(full["daily"][-1]["exits"], 1)
            for _ in range(2):
                result = publish("public", shift(DAY, 2), root)
            self.assertEqual(result["daily"][-1]["active"], 1)
            api = root / "site/static/api/v1"
            self.assertFalse((api / "movements/2026-03-03.parquet").exists())
            self.assertEqual(
                len(json.loads((api / "forecasts/vintages.json").read_text())), 1
            )
            self.assertTrue(
                all(
                    "2026-03-03" not in p.read_text()
                    for p in (root / "site").rglob("*.json")
                )
            )

    def test_delivery_conversion_feed_and_public_cutoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixture(root)
            ref = root / "data/reference/phils/deliveries.json"
            ref.parent.mkdir(parents=True)
            ref.write_text(json.dumps({
                "coverage": {"from": DAY, "to": shift(DAY, 2)},
                "first_flights": [{
                    "site": "toulouse", "date": DAY, "registration": "D-ABCD",
                    "msn": "800",
                    "text": "Airline A350-941 D-ABCD (800) made its first flight at Toulouse (TLS) as F-WWAA.",
                }],
                "deliveries": [{
                    "site": "toulouse", "date": shift(DAY, 2),
                    "registration": "D-ABCD", "msn": "800", "to": "FRA",
                    "text": "Airline A350-941 D-ABCD (800) TLS to FRA",
                }],
            }))
            full = publish("subscriber", None, root)
            self.assertEqual(full["delivery_conversion"]["reported_deliveries"], 1)
            feed = root / "site/static/api/v1/indicators/delivery-conversion.json"
            self.assertEqual(json.loads(feed.read_text()), full["delivery_conversion"])
            public = publish("public", shift(DAY, 2), root)
            self.assertEqual(public["delivery_conversion"]["reported_deliveries"], 0)
            self.assertNotIn(shift(DAY, 2), feed.read_text())

    def test_logistics_separation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "daily"
            data.mkdir()
            registry = {
                "icao": "abc123",
                "category": "beluga",
                "confidence": "HIGH",
                "identity": "beluga_transport",
                "actype": "A337",
            }
            path = root / "registry.parquet"
            pl.DataFrame([registry]).write_parquet(path)
            pl.DataFrame(
                [dict(row(), actype="A337", registration="F-GXLA", callsign="BGA111")]
            ).write_parquet(data / (DAY + ".parquet"))
            result = compute(data, path)
            metrics = next(iter(result.values())).to_dicts()[0]
            self.assertEqual(
                (metrics["test_flight_candidates"], metrics["beluga_movements"]), (0, 1)
            )
            self.assertNotIn(
                "test_flight_candidate", str(build_events(data, {"abc123": registry}))
            )

    def test_reference_identity_link_requires_known_date(self):
        coverage = {shift(DAY, n): "full" for n in range(-31, 3)}
        other = shift(DAY, 1)
        records = [row(), row(other, EXIT, "def456")]
        moves = {r["date"]: list(reconstruct([r])) for r in records}
        refs = [
            {
                "icao": x,
                "airframe_id": "case1",
                "msn": "fixture",
                "source": "fixture",
                "known_on": DAY,
            }
            for x in ("abc123", "def456")
        ]
        result = analyze(coverage, moves, records, refs)
        self.assertEqual(result["aircraft"][0]["exit"], other)
        refs[1]["known_on"] = shift(DAY, 5)
        self.assertIsNone(
            analyze(coverage, moves, records, refs)["aircraft"][0]["exit"]
        )
        refs[0]["role"] = "development"
        self.assertFalse(analyze(coverage, moves, records, refs)["aircraft"])

    def test_calendar_and_independent_inventory(self):
        from publish_industrial import research

        context = {
            DAY: {"event": "fixture", "satellite_count": 15, "source": "fixture"}
        }
        rows = [
            {
                "date": shift(DAY, i),
                "coverage": "full",
                "active": 8,
                "tests": 2,
                "disrupted": False,
                "entrants": 1,
                "exits": 1,
            }
            for i in range(-15, 31)
        ]
        months, events, imagery = research(rows, context)
        self.assertEqual(events[0]["recovery_days"], 1)
        self.assertEqual(imagery[0]["parked"], 15)
        self.assertEqual(months[-1]["final_five_share"], round(5 / 31, 3))

    def test_inventory_spans_archive_years(self):
        from export_site_data import build_coverage

        data = {
            k: {"pods": {"prod": {}}}
            for k in ["2025-12-30", "2026-01-01", "2026-01-02"]
        }
        coverage = build_coverage({"days": data}, "2026-01-02")
        self.assertEqual(coverage["prod_count"], 2)
        self.assertEqual(coverage["prod_2026_dates"], 1)
        self.assertEqual(coverage["date_range"], ["2025-12-30", "2026-01-01"])

    def test_unavailable_day_is_not_zero(self):
        report = analyze({DAY: "unavailable"}, {}, [])
        self.assertIsNone(report["daily"][0]["tests"])
        self.assertIsNone(report["daily"][0]["active"])
