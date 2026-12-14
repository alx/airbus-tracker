"""Tests for scripts/reference/validate_claims.py (org-fbw3.34.5).

The tool's job is to test published claims against observations. Its most
important property is what it must NOT do: turn an absence of observation into a
refutation. These tests pin that down.

Run with: make test
"""
import importlib.util
import unittest
from pathlib import Path

import polars as pl  # pyright: ignore[reportMissingImports]

_ROOT = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location(
        "validate_claims",
        _ROOT / "scripts" / "reference" / "validate_claims.py",
    )
    if spec is None or spec.loader is None:
        raise ImportError("cannot load validate_claims")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


vc = _load()


def od_frame(rows):
    """rows: (date, icao, dep, arr, last_dep)"""
    return pl.DataFrame(rows, schema=["date", "icao", "dep_airport",
                                      "arr_airport", "last_dep_airport"],
                        orient="row")


def claim(kind, site=None, **params):
    p = {}
    if site:
        p["site"] = site
    p.update(params)
    return {"kind": kind, "params": p, "claim_type": "CAPABILITY"}


class TestConcentrationDenominator(unittest.TestCase):
    """The denominator must be real flight legs, not position observations."""

    def test_stayed_put_rows_are_not_counted_as_legs(self):
        """A row where dep == arr means the airframe sat at one airport. Counting
        those as flights would swamp the denominator and distort the share."""
        od = od_frame([
            ("2026-01-01", "a1", "LFBO", "LEMD", "LFBO"),   # a real leg
            ("2026-01-02", "a2", "UUEE", "UUEE", "UUEE"),   # stayed put
            ("2026-01-03", "a3", "LFLL", "LFLL", "LFLL"),   # stayed put
        ])
        ev = vc.evidence_for(claim("concentration", threshold_pct=50.0), od, set())
        self.assertEqual(ev["observed_count"], 1,
                         "only the dep != arr row is a flight leg")

    def test_share_uses_legs_touching_home_over_all_legs(self):
        od = od_frame([
            ("2026-01-01", "a1", "LFBO", "LEMD", "LFBO"),
            ("2026-01-02", "a2", "LFBO", "EDDF", "LFBO"),
            ("2026-01-03", "a3", "UUEE", "EBBR", "UUEE"),
            ("2026-01-04", "a4", "LFLL", "LSGG", "LFLL"),
        ])
        ev = vc.evidence_for(claim("concentration", threshold_pct=50.0), od, set())
        self.assertEqual(ev["legs_touching_home_site"], 2)
        self.assertEqual(ev["legs_outside_home_site"], 2)
        self.assertEqual(ev["share_pct"], 50.0)

    def test_no_legs_yields_no_share_rather_than_a_fake_zero(self):
        od = od_frame([("2026-01-01", "a1", "LFBO", "LFBO", "LFBO")])
        ev = vc.evidence_for(claim("concentration", threshold_pct=50.0), od, set())
        self.assertIsNone(ev["share_pct"])
        self.assertIn("concentration_unmeasurable", ev)


class TestSiteLinkage(unittest.TestCase):
    def test_counts_both_directions(self):
        od = od_frame([
            ("2026-01-01", "a1", "LFBO", "LEMD", "LFBO"),   # outbound
            ("2026-01-02", "a2", "LEMD", "LFBO", "LFBO"),   # inbound leg
        ])
        ev = vc.evidence_for(claim("site_linkage", site="LEMD"), od, set())
        self.assertGreater(ev["observed_count"], 0)
        self.assertEqual(ev["site"], "LEMD")

    def test_site_is_upper_cased_so_lowercase_params_still_match(self):
        od = od_frame([("2026-01-01", "a1", "LFBO", "lemd", "LFBO")])
        ev = vc.evidence_for(claim("site_linkage", site="LEMD"), od, set())
        self.assertEqual(ev["site"], "LEMD")


class TestNeverConvertsObservationToARate(unittest.TestCase):
    """The tool must not imply production. It reports movements only."""

    def test_evidence_carries_no_rate_or_production_field(self):
        od = od_frame([("2026-01-01", "a1", "LFBO", "LEMD", "LFBO")])
        ev = vc.evidence_for(claim("site_linkage", site="LEMD"), od, set())
        for key in ev:
            self.assertNotIn("rate", key.lower())
            self.assertNotIn("production", key.lower())


class TestEmptyData(unittest.TestCase):
    def test_no_data_gives_zero_coverage_not_a_verdict_of_false(self):
        ev = vc.evidence_for(claim("site_linkage", site="LEMD"),
                             pl.DataFrame(), set())
        self.assertEqual(ev["coverage_days"], 0)
        self.assertNotIn("observed_count", ev)

    def test_coverage_days_counts_distinct_dates(self):
        od = od_frame([
            ("2026-01-01", "a1", "LFBO", "LEMD", "LFBO"),
            ("2026-01-01", "a2", "LFBO", "EDDF", "LFBO"),
            ("2026-01-02", "a3", "LFBO", "EGBB", "LFBO"),
        ])
        ev = vc.evidence_for(claim("site_linkage", site="LEMD"), od, set())
        self.assertEqual(ev["coverage_days"], 2)


if __name__ == "__main__":
    unittest.main()
