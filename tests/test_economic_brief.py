import csv
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from scripts.economic_brief import AREA, BELUGA, TEST, brief, dates, event_index, index_daily, publish


class BriefTests(unittest.TestCase):
    def setUp(self):
        self.days = dates(date(2026, 3, 5), 182)
        self.rows = {day: {TEST: 0, AREA: 100, BELUGA: 1} for day in self.days}
        self.events = {}

    def add(self, i, address, code="A359"):
        day = self.days[i]
        self.rows[day][TEST] += 1
        self.events.setdefault(str(day), {})[address] = code

    def latest(self):
        return brief(self.rows, self.events)["windows"][0]

    def test_change_decomposes_and_survives_removal(self):
        self.add(-8, "aaaaaa")
        self.add(-8, "bbbbbb")
        for i in [-1, -2, -3]:
            self.add(i, "aaaaaa")
            self.add(i, "cccccc", "A20N")
        window = self.latest()
        fleet = window["fleet"]
        self.assertEqual((fleet["gained"], fleet["repeat"], fleet["lost"]), (3, 2, -1))
        self.assertEqual(sum(t["delta"] for t in fleet["types"]), 4)
        self.assertTrue(fleet["sensitivity"]["persists"])
        self.assertEqual(fleet["sensitivity"]["residual"], 1)
        self.assertEqual(window["metrics"][0]["pct"], 200)

    def test_single_address_and_zero_base(self):
        self.add(-1, "aaaaaa")
        window = self.latest()
        self.assertFalse(window["fleet"]["sensitivity"]["persists"])
        self.assertIsNone(window["metrics"][0]["pct"])
        self.assertEqual(window["share"], [0, 1.43])

    def test_decline_reverses_without_one_address(self):
        self.add(-8, "aaaaaa")
        self.add(-9, "aaaaaa")
        self.add(-1, "bbbbbb")
        risk = self.latest()["fleet"]["sensitivity"]
        self.assertEqual((risk["icao"], risk["residual"], risk["persists"]), ("aaaaaa", 1, False))

    def test_gap_preserves_cutoff_and_zero(self):
        del self.rows[self.days[-2]]
        report = brief(self.rows, self.events)
        window = report["windows"][0]
        self.assertEqual(window["end"], "2026-03-05")
        self.assertIsNone(window["metrics"][0]["current"])
        self.assertEqual(window["metrics"][0]["prior"], 0)
        self.assertNotIn("fleet", window)
        self.assertEqual(report["median"], 0)

    def test_missing_logistics_does_not_hide_testing(self):
        self.rows[self.days[-2]][BELUGA] = None
        self.assertNotIn("logistics", self.latest())
        self.assertEqual(self.latest()["fleet"]["current"], 0)

    def test_mismatch_and_duplicate_events(self):
        self.add(-1, "aaaaaa")
        self.events.clear()
        self.assertIsNone(self.latest()["fleet"])
        row = dict(event_type="test_flight_candidate", date=str(self.days[-1]),
                   icao="AAAAAA", actype="A359")
        self.events = event_index([row, row, dict(row, actype="A320"), dict(row, icao="../")])
        self.assertEqual(self.latest()["fleet"]["types"][0]["code"], "Unknown")

    def test_short_series_and_duplicates(self):
        stamp = str(self.days[-1])
        with self.assertRaises(ValueError):
            index_daily({"dates": [stamp, stamp]})
        rows = index_daily({"dates": [stamp], TEST: [0]})
        self.assertIsNone(brief(rows, {})["median"])

    def test_export_matches_history(self):
        with tempfile.TemporaryDirectory() as root:
            data = Path(root) / "static/data"
            (data / "downloads").mkdir(parents=True)
            (data / "downloads/events.csv").write_text("event_type,date,icao,actype\n")
            (data / "daily.json").write_text(json.dumps({
                "dates": list(map(str, self.days)), TEST: [0]*182,
                AREA: [100]*182, BELUGA: [1]*182}))
            publish(Path(root))
            result = json.loads((data / "economic-brief.json").read_text())
            self.assertEqual(result["default"], 28)
            with (data / "economic-history.csv").open() as stream:
                history = list(csv.DictReader(stream))
            self.assertEqual(len(history), 182*9)
            self.assertEqual(history[0]["current"], "")
            self.assertEqual(history[-1]["current"], "9100")
            self.assertEqual(history[-1]["delta"], "0")
