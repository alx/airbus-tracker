"""Unit tests for scripts/processing/tiering.py (issue org-ga7u export split).

Run with: make test
"""
import importlib.util
import unittest
from datetime import UTC, datetime
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]


def _load(name):
    spec = importlib.util.spec_from_file_location(
        name, _ROOT / "scripts" / "processing" / (name + ".py")
    )
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load processing module: {name}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_t = _load("tiering")


class TestComputeCutoff(unittest.TestCase):
    def test_cutoff_is_seven_days_back(self):
        now = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
        self.assertEqual(_t.compute_cutoff(now), "2026-12-04")

    def test_cutoff_crosses_month_boundary(self):
        now = datetime(2026, 3, 3, tzinfo=UTC)
        self.assertEqual(_t.compute_cutoff(now), "2026-02-24")

    def test_cutoff_uses_utc_date_not_local(self):
        # 23:30 UTC on the 11th is still the 11th in UTC.
        now = datetime(2026, 12, 11, 23, 30, tzinfo=UTC)
        self.assertEqual(_t.compute_cutoff(now), "2026-12-04")


class TestIsPublicDate(unittest.TestCase):
    def test_no_cutoff_means_everything_public(self):
        self.assertTrue(_t.is_public_date("2026-12-10", None))

    def test_before_cutoff_is_public(self):
        self.assertTrue(_t.is_public_date("2026-12-03", "2026-12-04"))

    def test_cutoff_day_itself_is_withheld(self):
        self.assertFalse(_t.is_public_date("2026-12-04", "2026-12-04"))

    def test_recent_day_is_withheld(self):
        self.assertFalse(_t.is_public_date("2026-12-10", "2026-12-04"))

    def test_missing_date_is_not_public(self):
        self.assertFalse(_t.is_public_date(None, "2026-12-04"))
        self.assertFalse(_t.is_public_date("", "2026-12-04"))


class TestFilterDates(unittest.TestCase):
    def test_filters_recent_window(self):
        dates = ["2026-12-01", "2026-12-03", "2026-12-04", "2026-12-10"]
        self.assertEqual(_t.filter_dates(dates, "2026-12-04"),
                         ["2026-12-01", "2026-12-03"])

    def test_none_cutoff_keeps_all(self):
        dates = ["2026-12-01", "2026-12-10"]
        self.assertEqual(_t.filter_dates(dates, None), dates)

    def test_empty_input(self):
        self.assertEqual(_t.filter_dates([], "2026-12-04"), [])


class TestResolveCutoff(unittest.TestCase):
    class _Args:
        def __init__(self, tier, cutoff_date=None):
            self.tier = tier
            self.cutoff_date = cutoff_date

    def test_subscriber_gets_no_cutoff(self):
        self.assertIsNone(_t.resolve_cutoff(self._Args("subscriber")))

    def test_public_gets_computed_cutoff(self):
        cutoff = _t.resolve_cutoff(self._Args("public"))
        self.assertRegex(cutoff, r"^\d{4}-\d{2}-\d{2}$")
        # Relative to now, not a hardcoded date: the old assertLess(cutoff,
        # "2026-12-11") went stale the moment the calendar passed it.
        from datetime import timedelta
        expected = (datetime.now(UTC).date()
                    - timedelta(days=_t.RECENT_WINDOW_DAYS)).isoformat()
        self.assertEqual(cutoff, expected)

    def test_explicit_override_wins(self):
        self.assertEqual(
            _t.resolve_cutoff(self._Args("public", "2026-06-01")),
            "2026-06-01")

    def test_missing_attrs_default_to_subscriber(self):
        class Empty:
            pass
        self.assertIsNone(_t.resolve_cutoff(Empty()))


if __name__ == "__main__":
    unittest.main()
