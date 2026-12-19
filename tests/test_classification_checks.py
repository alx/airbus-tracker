"""Offline classification checks (trk-p5b).

These keep the derived-event evidence honest without touching live data:

* ``looks_like_flight`` — the single "did it fly" predicate every indicator
  shares. A ground-only day (no climb above FLIGHT_MIN_ALT_FT and no observed
  takeoff) must NOT count as a flight; either airborne witness must. This is
  the "ground-only first sighting vs airborne evidence" gate.
* ``build_events`` — a ground-only first sighting yields ``first_observation``
  only (never a flight event); the same airframe's later airborne day yields
  ``test_flight_candidate``.

Known gap, documented rather than fixed here: the classifier deliberately emits
no ``maiden_flight``/``first_flight`` event. ADS-B cannot verify a true maiden
flight — the airframe may have flown elsewhere previously — so ``first_observation``
is an observation, not a first-flight claim (see calculate_cohorts caveats and
docs/methodology). Separating a *later development flight* from a *maiden
flight* would need a new classification plus registry evidence; that is a
product decision, out of scope for a bounded offline check.

Run with: make test   (needs .venv: duckdb + polars)
"""
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

import polars as pl  # pyright: ignore[reportMissingImports]

_ROOT = Path(__file__).resolve().parents[1]
_PROCESSING = _ROOT / "scripts" / "processing"
# detect_events/calculate_metrics import sibling modules (siteconfig, tiering)
# by bare name, so the processing dir must be importable at load time.
if str(_PROCESSING) not in sys.path:
    sys.path.insert(0, str(_PROCESSING))


def _load(name):
    """Load a processing module by file path (it lives outside the package path)."""
    spec = importlib.util.spec_from_file_location(name, _PROCESSING / (name + ".py"))
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {name}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cm = _load("calculate_metrics")
de = _load("detect_events")

looks_like_flight = cm.looks_like_flight
FLIGHT_MIN_ALT_FT = cm.FLIGHT_MIN_ALT_FT


def _daily_tier(tmp: Path, date: str, icao: str, *, max_alt_ft: int,
                new_leg_count: int, min_dist_km: float,
                was_on_ground: bool) -> None:
    """Write one synthetic daily tier with the columns build_events reads."""
    pl.DataFrame({
        "date": [date],
        "icao": [icao],
        "registration": ["F-TEST1"],
        "actype": ["A350-1000ULR"],
        "callsign": ["AIB819"],
        "first_ts": [f"{date}T08:00:00Z"],
        "last_ts": [f"{date}T09:00:00Z"],
        "points": [120],
        "local_points": [120],
        "was_on_ground": [was_on_ground],
        "max_alt_ft": [max_alt_ft],
        "min_dist_km": [min_dist_km],
        "new_leg_count": [new_leg_count],
    }).write_parquet(tmp / f"{date}.parquet")


class TestLooksLikeFlight(unittest.TestCase):
    """The ground-only vs airborne-evidence gate, in isolation."""

    def test_ground_only_is_not_a_flight(self):
        self.assertFalse(looks_like_flight({"max_alt_ft": 0, "new_leg_count": 0}))

    def test_taxiing_below_threshold_is_not_a_flight(self):
        self.assertFalse(looks_like_flight(
            {"max_alt_ft": FLIGHT_MIN_ALT_FT - 1, "new_leg_count": 0}))

    def test_exactly_threshold_is_not_a_climb(self):
        # strictly-greater: == FLIGHT_MIN_ALT_FT with no leg is still ground-only
        self.assertFalse(looks_like_flight(
            {"max_alt_ft": FLIGHT_MIN_ALT_FT, "new_leg_count": 0}))

    def test_missing_evidence_is_not_a_flight(self):
        # absent witnesses default to 0 -> fail safe to "not a flight"
        self.assertFalse(looks_like_flight({}))
        self.assertFalse(looks_like_flight(
            {"max_alt_ft": None, "new_leg_count": None}))

    def test_climb_alone_is_a_flight(self):
        # climbed out but readsb saw no takeoff (trace began mid-air)
        self.assertTrue(looks_like_flight(
            {"max_alt_ft": FLIGHT_MIN_ALT_FT + 1, "new_leg_count": 0}))

    def test_takeoff_flag_alone_is_a_flight(self):
        # readsb marked the separation even though max_alt_ft is low/absent
        self.assertTrue(looks_like_flight({"max_alt_ft": 0, "new_leg_count": 1}))


class TestGroundOnlyFirstSighting(unittest.TestCase):
    """build_events must not turn a ground-only first sighting into a flight."""

    REGISTRY = {
        "aaa111": {"category": "test_candidate", "confidence": "HIGH",
                   "evidence": "on Airbus test register",
                   "registration": "F-TEST1", "actype": "A350-1000ULR"},
    }

    def _events(self, days):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            for date, kw in days:
                _daily_tier(tmp, date, "aaa111", **kw)
            return de.build_events(tmp, self.REGISTRY, cutoff=None)

    def test_ground_only_first_day_is_observation_not_flight(self):
        events = self._events([
            ("2026-01-01", {"max_alt_ft": 0, "new_leg_count": 0,
                            "min_dist_km": 0.5, "was_on_ground": True}),
        ])
        types = {e["event_type"] for e in events}
        self.assertIn("first_observation", types)
        self.assertNotIn("test_flight_candidate", types)  # ground-only != flight

    def test_later_airborne_day_becomes_flight_candidate(self):
        events = self._events([
            ("2026-01-01", {"max_alt_ft": 0, "new_leg_count": 0,
                            "min_dist_km": 0.5, "was_on_ground": True}),
            ("2026-01-03", {"max_alt_ft": 8000, "new_leg_count": 1,
                            "min_dist_km": 0.5, "was_on_ground": False}),
        ])
        by_day: dict[str, set] = {}
        for e in events:
            by_day.setdefault(e["date"], set()).add(e["event_type"])
        # first observation stays on the ground-only day...
        self.assertIn("first_observation", by_day["2026-01-01"])
        self.assertNotIn("test_flight_candidate", by_day["2026-01-01"])
        # ...and the airborne day is the flight candidate (plus a repeat).
        self.assertIn("test_flight_candidate", by_day["2026-01-03"])
        self.assertIn("repeated_activity", by_day["2026-01-03"])


if __name__ == "__main__":
    unittest.main()