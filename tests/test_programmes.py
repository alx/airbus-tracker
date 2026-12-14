import csv
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from scripts.programmes import DAY, analyse, publish_programmes, span


class ProgrammeTests(unittest.TestCase):
    def setUp(self):
        self.end = date(2026, 12, 1)
        self.totals = dict.fromkeys(span(self.end - 119*DAY, 120), 0)
        self.events = {}

    def add(self, ago, address="abc123", code="A359"):
        day = self.end - ago*DAY
        events = self.events.setdefault(str(day), {})
        events[address] = code
        self.totals[day] = len(events)

    def report(self):
        return analyse(self.totals, self.events)

    def test_equal_totals_can_hide_a_narrower_fleet(self):
        self.add(28)
        self.add(29, "abc456")
        self.add(0)
        self.add(27)
        all_tests = self.report()["panels"][0]
        self.assertEqual(all_tests["change"], dict(active=-1, extra=1, total=0))
        self.assertEqual(all_tests["current"]["mean"], 2)

    def test_conflicts_remain_in_total_without_double_count(self):
        self.add(1)
        self.add(0, code="A20N")
        self.add(0, "abc456", "A339")
        panels = self.report()["panels"]
        self.assertEqual(panels[-1]["current"]["total"], 2)
        self.assertEqual(sum(p["current"]["active"] for p in panels[1:]), 2)
        self.assertEqual(sum(p["current"]["total"] for p in panels[1:]), 3)

    def test_28_silent_days_required(self):
        self.add(28)
        self.add(29, "abc456")
        self.add(0)
        self.add(0, "abc456")
        last = self.report()["panels"][0]["cohorts"][-1]
        self.assertEqual(last["starts"], 1)
        self.assertEqual(last["weeks"][0]["state"], "pending")

    def test_followup_relative_to_start_not_calendar_week(self):
        self.add(34)
        for day in (33, 27, 26, 6):
            self.add(day)
        a350 = self.report()["panels"][3]
        cohort = a350["cohorts"][-5]
        self.assertEqual([w["count"] for w in cohort["weeks"]], [1, 1, 0, 1])
        self.assertEqual(a350["mature"], dict(n=1, again=1, pct=100))

    def test_mature_windows_have_equal_exposure(self):
        self.add(83)
        self.add(56, "abc456")
        self.add(55, "abc789")
        self.add(28, "abc987")
        self.add(0, "abc987")
        self.add(27, "abc654")
        fleet = self.report()["panels"][0]
        self.assertEqual(fleet["mature"], dict(n=2, again=1, pct=50))
        self.assertEqual(fleet["previous_mature"], dict(n=2, again=0, pct=0))

    def test_missing_and_unreconciled_days(self):
        self.add(28)
        self.totals[self.end] = 2
        del self.totals[self.end - 80*DAY]
        result = self.report()
        self.assertEqual(len(result["gaps"]), 2)
        fleet = result["panels"][0]
        self.assertIsNone(fleet["current"])
        self.assertEqual(fleet["prior"]["active"], 1)
        self.assertIsNone(fleet["mature"])
        self.assertEqual(fleet["cohorts"][-5]["weeks"][3]["state"], "gap")

    def test_empty_cohort_and_short_archive(self):
        fleet = self.report()["panels"][0]
        self.assertIsNone(fleet["current"]["mean"])
        self.assertEqual(fleet["cohorts"][0]["weeks"][0]["state"], "empty")
        short = analyse({self.end: 0}, {})["panels"][0]
        self.assertIsNone(short["cohorts"][-1]["starts"])
        self.assertIsNone(short["mature"])

    def test_exports(self):
        self.add(0)
        with tempfile.TemporaryDirectory() as root:
            site = Path(root)
            data = site / "static/data"
            data.mkdir(parents=True)
            (site / "data").mkdir()
            publish_programmes(site, self.totals, self.events)
            self.assertEqual(json.loads((data / "programmes.json").read_text()), self.report())
            with (data / "programme-weeks.csv").open() as stream:
                records = list(csv.DictReader(stream))
            self.assertEqual(len(records), 5*13*4)
            self.assertEqual(records[-1]["status"], "pending")
            self.assertEqual(records[-1]["seen_again"], "")

    def test_sightings_exceed_daily_flights(self):
        for i in range(56):
            self.add(i)
            self.add(i, "abc456", "A20N")
            self.totals[self.end - i*DAY] = 1
        report = self.report()
        self.assertEqual(report["usable"], 56)
        self.assertEqual(report["flight_days"], 28)
        self.assertEqual(report["panels"][0]["current"]["total"], 56)
        self.assertEqual(report["panels"][1]["current"]["total"], 28)
        self.assertEqual(len(report["differences"]), 56)
        self.assertEqual(report["gaps"], [])
