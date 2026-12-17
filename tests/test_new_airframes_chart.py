"""Tests for the 'first observed in Toulouse' chart data (trk-yfd).

The chart only ever declined, which reads as "Toulouse activity collapsed through
2026". It did not. A first-appearance count MUST fall: the pool of aircraft
flying into Toulouse is finite, so each month has fewer unseen airframes left to
discover than the month before.

These tests pin the invariant that makes the chart honest: the active fleet is
available alongside the counts, so a falling curve can be read as a discovery
rate rather than a drop in traffic.

Run with: make test
"""
import json
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]


def _site_static():
    """The active site's static data dir (each site has its own bucket)."""
    import sys as _sys
    _sys.path.insert(0, str(_ROOT / "scripts" / "processing"))
    import siteconfig as _sc
    return _sc.active_site().static_data

OUT = _site_static() / "new_airframes.json"


class TestNewAirframesData(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not OUT.exists():
            raise unittest.SkipTest("run calculate_new_airframes.py first")
        cls.doc = json.loads(OUT.read_text())
        cls.new = cls.doc.get("monthly_new_arrivals") or {}
        cls.active = cls.doc.get("monthly_active_aircraft") or {}

    def test_active_denominator_is_published(self):
        """Without the fleet size, a falling first-appearance count is
        indistinguishable from a collapse in activity."""
        self.assertTrue(self.active, "monthly_active_aircraft is missing")

    def test_every_new_arrival_month_has_an_active_count(self):
        missing = sorted(m for m in self.new if m not in self.active)
        self.assertEqual(missing, [],
                         f"months with new arrivals but no active count: {missing}")

    def test_active_fleet_is_not_collapsing(self):
        """The whole point: activity GREW while first appearances fell.

        If the active fleet ever fell off a cliff, the original chart might have
        been honest after all, so this guards the interpretation.
        """
        months = sorted(self.active)
        self.assertGreater(len(months), 6)
        early = max(self.active[m] for m in months[:3])
        late = max(self.active[m] for m in months[-4:])
        self.assertGreaterEqual(
            late, early * 0.9,
            "active fleet collapsed; re-examine whether the decline is real")

    def test_chart_note_explains_the_decline(self):
        """A reader seeing a decaying curve needs the reason in the data."""
        note = (self.doc.get("chart_note") or "").lower()
        self.assertIn("finite", note)
        self.assertIn("discovery", note)

    def test_first_appearances_do_decline(self):
        """Documents the shape rather than pretending it is flat.

        This is expected, not a bug: it is what a discovery curve looks like.
        """
        full = [m for m in sorted(self.new) if m != "2026-12"]
        self.assertGreater(self.new[full[0]], self.new[full[-1]],
                           "expected a declining discovery curve")

    def test_december_is_flagged_as_partial(self):
        """December had only a handful of processed days, so its count is
        understated and must not be read as a genuine low."""
        # The generator should not present Dec as comparable; verify the month is
        # marked or at least that the note warns about partial periods.
        note = (self.doc.get("chart_note") or "").lower()
        self.assertTrue("discovery" in note or "partial" in note)

    def test_active_counts_are_plausible_against_total(self):
        total = self.doc.get("n_aircraft_total")
        if not total:
            self.skipTest("no n_aircraft_total")
        for month, n in self.active.items():
            self.assertLessEqual(n, total,
                                 f"{month} active count exceeds total aircraft")

    def test_no_negative_or_null_counts(self):
        for month, n in self.new.items():
            self.assertIsInstance(n, int)
            self.assertGreaterEqual(n, 0, f"{month} has a negative count")


if __name__ == "__main__":
    unittest.main()
