import unittest
from datetime import date

from scripts.processing.scorecard import pace, compare


class ScorecardTest(unittest.TestCase):
    def setUp(self):
        item = dict(maker="Airbus", expected=10)
        self.issue = dict(issued="2026-12-26", start="2026-12-27", end="2027-01-25",
                          global_rows=[item], sites=[dict(item, site="mobile")])
        self.full = (date(2026, 12, 27), date(2027, 1, 25))
        self.today = date(2027, 1, 26)

    def test_partial_and_zero(self):
        for coverage in [None, (self.full[0], date(2027, 1, 24))]:
            self.assertIsNone(compare(self.issue, [], coverage, [], self.today)["rows"][1]["gap"])
        rows = compare(self.issue, [], self.full, [], self.today)["rows"]
        self.assertIsNone(rows[0]["gap"])
        self.assertEqual(rows[1]["gap"], -10)

    def test_scope_and_dates(self):
        actual = dict(maker="Airbus", start="2026-12-27", end="2027-01-25",
                      delivered=14, published="2027-01-26", source="https://example.org")
        for change in (dict(maker="ATR"), dict(start="2026-12-28"), dict(published="2027-02-01")):
            rows = compare(self.issue, [], self.full, [dict(actual, **change)], self.today)["rows"]
            self.assertIsNone(rows[0]["actual"])
        rows = compare(self.issue, [], self.full, [actual], self.today)["rows"]
        self.assertEqual(rows[0]["gap"], 4)

    def test_guidance(self):
        row = dict(maker="OEM", delivered=40, through="2024-07-01", source="source")
        self.assertEqual(pace(row)["gap"], [])
        result = pace(dict(row, target=[80, 90]))
        self.assertEqual(result["gap"], [-5, 0])
        self.assertEqual(result["remaining"], [40, 50])
