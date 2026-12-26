import unittest
from datetime import date

from scripts.processing.outlook import build, local, series, worldwide, DAY


class OutlookTest(unittest.TestCase):
    def test_calendar(self):
        r = build(date(2026, 12, 26))
        self.assertEqual((r["start"], r["end"]), ("2026-12-27", "2027-01-25"))

    def test_no_future_or_old_reports(self):
        row = dict(maker="Boeing", delivered=100, through="2026-11-30", published="2026-12-08")
        self.assertEqual(worldwide([row], date(2026, 12, 7)), [])
        self.assertEqual(worldwide([row], date(2027, 4, 1)), [])
        self.assertEqual(worldwide([row], date(2026, 12, 8))[0]["expected"], 9.0)

    def test_shared_field_and_duplicates(self):
        a = dict(site="toulouse", msn="123", text="ATR 72-600", date="2026-11-30")
        b = dict(a, text="A320-251N")
        self.assertEqual(len(series({"deliveries": [a, a, b]})), 2)

    def test_window(self):
        d = date(2026, 11, 30)
        events = [(d + i * DAY, "mobile", "Airbus") for i in range(-60, 2)]
        self.assertEqual(local(events, d-60*DAY, d, d)[0]["expected"], 30)
        self.assertEqual(local(events, d-58*DAY, d, d), [])
