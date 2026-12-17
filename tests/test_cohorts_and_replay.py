"""Tests for org-fbw3.16 (cohorts) and org-fbw3.17 (per-day replay).

Two properties are load-bearing and both exist to stop a data gap being read as
an absence of activity:

* first_observed must be the first day in ANY tier, distinct from first_seen
  (first day with reconstructed O/D).
* Every day that cannot be replayed must carry a reason.

Run with: make test
"""
import importlib.util
import json
import sys
import unittest
from pathlib import Path

import polars as pl  # pyright: ignore[reportMissingImports]

_ROOT = Path(__file__).resolve().parents[1]


def _site_static():
    """The active site's static data dir (each site has its own bucket)."""
    import sys as _sys
    _sys.path.insert(0, str(_ROOT / "scripts" / "processing"))
    import siteconfig as _sc
    return _sc.active_site().static_data

_PROCESSING = _ROOT / "scripts" / "processing"
if str(_PROCESSING) not in sys.path:
    sys.path.insert(0, str(_PROCESSING))

ITINERARY = _ROOT / "data" / "derived" / "aircraft" / "itinerary.parquet"
COHORTS = _site_static() / "cohorts.json"
REPLAY = _site_static() / "replay.json"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, _PROCESSING / (name + ".py"))
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {name}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestFirstObservedField(unittest.TestCase):
    """org-fbw3.16 depends on this column existing and being correct."""

    @classmethod
    def setUpClass(cls):
        if not ITINERARY.exists():
            raise unittest.SkipTest("run calculate_itinerary.py first")
        cls.df = pl.read_parquet(ITINERARY)

    def test_column_exists(self):
        self.assertIn("first_observed", self.df.columns)

    def test_first_seen_is_retained(self):
        """first_seen still means 'first day with O/D' for itinerary use, so
        adding first_observed must not replace it."""
        self.assertIn("first_seen", self.df.columns)

    def test_first_observed_is_never_later_than_first_seen(self):
        """A day without O/D can only move the observation EARLIER. If
        first_observed were later, the field would be meaningless."""
        bad = self.df.filter(pl.col("first_observed") > pl.col("first_seen"))
        self.assertEqual(bad.height, 0,
                         f"{bad.height} rows where first_observed > first_seen")

    def test_first_observed_never_exceeds_last_seen(self):
        bad = self.df.filter(pl.col("first_observed") > pl.col("last_seen"))
        self.assertEqual(bad.height, 0)

    def test_field_is_populated(self):
        self.assertEqual(self.df["first_observed"].null_count(), 0)


class TestCohortOutput(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not COHORTS.exists():
            raise unittest.SkipTest("run calculate_cohorts.py first")
        cls.doc = json.loads(COHORTS.read_text())

    def test_keyed_on_first_observed(self):
        """Keying on first_seen put every aircraft into 5 months instead of 12,
        because most days lack O/D."""
        self.assertEqual(self.doc["keyed_on"], "first_observed")

    def test_thin_cohorts_are_flagged_not_silently_published(self):
        """Mid-year months contain only aircraft seen twice, so their survival
        rate is 100% by construction."""
        for c in self.doc["cohorts"]:
            if c["aircraft"] < 50:
                self.assertFalse(c["representative"],
                                 f"{c['cohort']} has {c['aircraft']} aircraft "
                                 "but is marked representative")
                self.assertIn("not_representative_reason", c)

    def test_representative_cohorts_have_real_samples(self):
        for c in self.doc["cohorts"]:
            if c["representative"]:
                self.assertGreaterEqual(c["aircraft"], 50)

    def test_censoring_is_reported_separately_from_failure(self):
        """A December cohort has no 30-day window left; that must appear as
        censored, never as a 0% survival."""
        for c in self.doc["cohorts"]:
            m = c["metrics"]["active_after_30d"]
            if m["measurable"] == 0:
                self.assertIsNone(m["pct"],
                                  f"{c['cohort']} reports a rate over no data")
                self.assertGreater(m["censored"], 0)

    def test_rates_are_within_cohort_only(self):
        for c in self.doc["cohorts"]:
            for key, m in c["metrics"].items():
                self.assertEqual(m["measurable"] + m["censored"],
                                 c["aircraft"],
                                 f"{c['cohort']} {key} does not account for "
                                 "every aircraft in the cohort")


class TestReplayCoverageGuard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not REPLAY.exists():
            raise unittest.SkipTest("run calculate_replay.py first")
        cls.doc = json.loads(REPLAY.read_text())

    def test_every_blocked_day_has_a_reason(self):
        """The guard exists so a day selector cannot look empty by accident."""
        for b in self.doc["blocked"]:
            self.assertTrue(b.get("reason"), f"{b.get('date')} has no reason")

    def test_coverage_counts_add_up(self):
        cov = self.doc["coverage"]
        # Three categories, not two: withheld days are counted but never named,
        # because naming them would publish the window the tier exists to hide.
        self.assertEqual(
            cov["replayable_days"] + cov["blocked_days"] + cov["withheld_days"],
            cov["total_archive_days"])

    def test_withheld_days_are_never_named(self):
        """A public build must not enumerate the withheld window: the dates
        themselves are the leak. Only the count may appear."""
        cov = self.doc["coverage"]
        if not cov.get("withheld_days"):
            self.skipTest("subscriber tier withholds nothing")
        named = [b for b in self.doc["blocked"]
                 if b.get("reason", "").lower().startswith("withheld")]
        self.assertEqual(named, [],
                         "withheld days must not be listed by date")

    def test_replayable_days_carry_legs_and_flows(self):
        for day in self.doc["days"][:5]:
            self.assertIn("legs", day)
            self.assertIn("flows", day)
            self.assertIn("date", day)

    def test_legs_exclude_stayed_put_rows(self):
        """dep == arr is a position observation, not a flight."""
        for day in self.doc["days"][:5]:
            for leg in day["legs"]:
                self.assertNotEqual(leg["from"], leg["to"],
                                    f"{day['date']}: {leg['icao']} dep == arr")

    def test_caveat_states_gap_is_not_absence(self):
        joined = " ".join(self.doc["caveats"]).lower()
        self.assertIn("not an absence of aircraft activity", joined)

    def test_replayable_includes_exactly_the_built_days(self):
        self.assertEqual(self.doc["replayable"],
                         [d["date"] for d in self.doc["days"]])


if __name__ == "__main__":
    unittest.main()
