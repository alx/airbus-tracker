"""Unit tests for scripts/reference/claim_verdicts.py (org-fbw3.34.7).

The point of these tests is the one rule that must never regress: a claim this
project did not observe is NOT thereby false. If that invariant breaks, the tool
starts accusing Airbus of lying about its own numbers.

Run with: make test
"""
import importlib.util
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]


def _load(name):
    spec = importlib.util.spec_from_file_location(
        name, _ROOT / "scripts" / "reference" / (name + ".py")
    )
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load reference module: {name}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cv = _load("claim_verdicts")


def claim(kind: str = "site_linkage", ctype: str = "CAPABILITY",
          site: str | None = "LFBO", **params):
    # site=None means the claim is about something other than a specific site
    # (for example a concentration or a fleet-wide target), so the helper must
    # accept it rather than forcing a bogus LFBO into params.
    p: dict = {"site": site} if site else {}
    p.update(params)
    return {"kind": kind, "claim_type": ctype, "params": p}


class TestSupported(unittest.TestCase):
    def test_enough_observations_supports(self):
        out = cv.evaluate(claim(), {"observed_count": 263, "coverage_days": 30})
        self.assertEqual(out["verdict"], cv.Verdict.SUPPORTED)

    def test_exactly_at_minimum_supports(self):
        out = cv.evaluate(claim(min_sample=5),
                          {"observed_count": 5, "coverage_days": 30})
        self.assertEqual(out["verdict"], cv.Verdict.SUPPORTED)


class TestNotObservable(unittest.TestCase):
    def test_site_outside_coverage_is_never_contradicted(self):
        """The core invariant. Tianjin is outside this dataset's coverage, so
        zero observations there say nothing about Airbus."""
        out = cv.evaluate(claim(site="ZBTJ"),
                          {"observed_count": 0, "coverage_days": 30})
        self.assertEqual(out["verdict"], cv.Verdict.NOT_OBSERVABLE)
        self.assertIn("coverage", out["reason"])

    def test_zero_observed_outside_coverage_cannot_be_contradicted(self):
        # Explicit guard: even with full coverage days, an uncovered site is not
        # evidence against the claim.
        out = cv.evaluate(claim(site="CYMX"),
                          {"observed_count": 0, "coverage_days": 90})
        self.assertEqual(out["verdict"], cv.Verdict.NOT_OBSERVABLE)

    def test_forward_target_is_not_observable(self):
        c = claim(ctype="TARGET", site=None)
        c["params"] = {"target_year": 2028, "rate": 12}
        out = cv.evaluate(c, {"observed_count": 999, "coverage_days": 30})
        self.assertEqual(out["verdict"], cv.Verdict.NOT_OBSERVABLE)
        self.assertIn("target", out["reason"].lower())

    def test_explicitly_unobservable_flag(self):
        c = claim(site=None)
        c["observable"] = False
        out = cv.evaluate(c, {"observed_count": 0})
        self.assertEqual(out["verdict"], cv.Verdict.NOT_OBSERVABLE)

    def test_no_evidence_at_all_is_not_contradicted(self):
        out = cv.evaluate(claim(), {})
        self.assertNotEqual(out["verdict"], cv.Verdict.CONTRADICTED)


class TestInconclusive(unittest.TestCase):
    def test_thin_sample_is_inconclusive_not_contradicted(self):
        out = cv.evaluate(claim(min_sample=10),
                          {"observed_count": 3, "coverage_days": 30})
        self.assertEqual(out["verdict"], cv.Verdict.INCONCLUSIVE)

    def test_zero_without_coverage_is_inconclusive(self):
        # No coverage_days: we never looked, so we cannot claim a conflict.
        out = cv.evaluate(claim(), {"observed_count": 0})
        self.assertEqual(out["verdict"], cv.Verdict.INCONCLUSIVE)

    def test_missing_observed_count_is_inconclusive(self):
        out = cv.evaluate(claim(), {"coverage_days": 30})
        self.assertEqual(out["verdict"], cv.Verdict.INCONCLUSIVE)


class TestContradicted(unittest.TestCase):
    def test_zero_with_positive_coverage_contradicts(self):
        out = cv.evaluate(claim(site="LFBO", min_sample=3),
                          {"observed_count": 0, "coverage_days": 30})
        self.assertEqual(out["verdict"], cv.Verdict.CONTRADICTED)
        self.assertIn("coverage", out["reason"])

    def test_concentration_below_threshold_contradicts(self):
        c = claim(kind="concentration", site=None)
        c["params"] = {"threshold_pct": 50.0}
        out = cv.evaluate(c, {"share_pct": 12.0, "coverage_days": 30})
        self.assertEqual(out["verdict"], cv.Verdict.CONTRADICTED)

    def test_concentration_at_threshold_supports(self):
        c = claim(kind="concentration", site=None)
        c["params"] = {"threshold_pct": 50.0}
        out = cv.evaluate(c, {"share_pct": 50.0, "coverage_days": 30})
        self.assertEqual(out["verdict"], cv.Verdict.SUPPORTED)

    def test_concentration_without_measurement_is_inconclusive(self):
        c = claim(kind="concentration", site=None)
        out = cv.evaluate(c, {"coverage_days": 30})
        self.assertEqual(out["verdict"], cv.Verdict.INCONCLUSIVE)


class TestVerdictExhaustive(unittest.TestCase):
    def test_exactly_four_verdicts(self):
        self.assertEqual(
            sorted(v.value for v in cv.Verdict),
            ["CONTRADICTED", "INCONCLUSIVE", "NOT_OBSERVABLE", "SUPPORTED"])

    def test_verdict_is_a_string_for_json(self):
        out = cv.evaluate(claim(), {"observed_count": 1, "coverage_days": 1})
        self.assertIsInstance(out["verdict"], str)
        self.assertEqual(out["verdict"].value, out["verdict"])

    def test_every_outcome_returns_reason_and_evidence(self):
        cases = [
            (claim(), {"observed_count": 9, "coverage_days": 9}),
            (claim(site="ZBTJ"), {"observed_count": 0}),
            (claim(), {}),
        ]
        for c, ev in cases:
            out = cv.evaluate(c, ev)
            self.assertIn("verdict", out)
            self.assertIn("reason", out)
            self.assertIn("evidence", out)
            self.assertTrue(out["reason"], "every verdict must explain itself")


if __name__ == "__main__":
    unittest.main()
