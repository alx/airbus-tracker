"""Tests for data/reference/claims.yaml (org-fbw3.34.6).

The register is only useful if it cannot silently drift: a claim missing its
observability note, or a TARGET typed as an ACHIEVEMENT, would let the tool score
a forward intention as a failure.

Run with: make test
"""
import importlib.util
import unittest
from pathlib import Path

import yaml  # pyright: ignore[reportMissingImports]

_ROOT = Path(__file__).resolve().parents[1]
CLAIMS = _ROOT / "data" / "reference" / "claims.yaml"


def _load_module(name, subdir):
    spec = importlib.util.spec_from_file_location(
        name, _ROOT / subdir / (name + ".py")
    )
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {name}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cv = _load_module("claim_verdicts", "scripts/reference")


class TestRegisterShape(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = yaml.safe_load(CLAIMS.read_text())
        cls.claims = cls.doc["claims"]

    def test_file_exists_and_is_non_empty(self):
        self.assertTrue(CLAIMS.exists(), f"missing {CLAIMS}")
        self.assertGreater(len(self.claims), 0)

    def test_schema_version_present(self):
        self.assertIn("schema_version", self.doc)

    def test_ids_are_unique(self):
        ids = [c["id"] for c in self.claims]
        self.assertEqual(len(ids), len(set(ids)), "duplicate claim id")

    def test_every_claim_has_required_fields(self):
        required = {"id", "statement", "source", "claim_type", "kind",
                    "observable"}
        for c in self.claims:
            missing = required - set(c)
            self.assertFalse(missing, f"{c.get('id')} missing {missing}")

    def test_claim_type_is_known(self):
        allowed = {"ACHIEVEMENT", "TARGET", "CAPABILITY"}
        for c in self.claims:
            self.assertIn(c["claim_type"], allowed,
                          f"{c['id']} has unknown claim_type")

    def test_kind_is_known(self):
        allowed = {"site_linkage", "site_activity", "route_persistence",
                   "concentration", "delivery_reconciliation"}
        for c in self.claims:
            self.assertIn(c["kind"], allowed, f"{c['id']} has unknown kind")

    def test_unobservable_claims_explain_themselves(self):
        """A claim we cannot test MUST carry a reason, or the output would
        silently say "unverified" with no explanation."""
        for c in self.claims:
            if c["observable"] is False:
                self.assertTrue(c.get("observable_note"),
                                f"{c['id']} is unobservable but has no note")

    def test_every_claim_has_a_source(self):
        for c in self.claims:
            self.assertTrue(c.get("source"), f"{c['id']} has no source")


class TestRegisterSemantics(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.claims = yaml.safe_load(CLAIMS.read_text())["claims"]

    def test_targets_are_never_observable(self):
        """A forward target cannot be confirmed or refuted by observations."""
        for c in self.claims:
            if c["claim_type"] == "TARGET":
                self.assertFalse(c["observable"],
                                 f"{c['id']} is a TARGET but marked observable")
                self.assertEqual(
                    cv.evaluate(c, {"observed_count": 0, "coverage_days": 30})
                    ["verdict"], cv.Verdict.NOT_OBSERVABLE,
                    f"{c['id']} scored as observable")

    def test_out_of_coverage_sites_are_not_observable(self):
        """Only LFBO is inside the 30 km circle."""
        for c in self.claims:
            site = (c.get("params") or {}).get("site")
            if site and site.upper() != "LFBO":
                self.assertFalse(c["observable"],
                                 f"{c['id']} names uncovered site {site}")
                self.assertEqual(
                    cv.evaluate(c, {"observed_count": 0, "coverage_days": 30})
                    ["verdict"], cv.Verdict.NOT_OBSERVABLE,
                    f"{c['id']} on {site} scored as observable")

    def test_lfbo_claims_are_observable(self):
        observable = [c for c in self.claims
                      if c["observable"] and c["claim_type"] != "TARGET"]
        self.assertGreater(len(observable), 0,
                           "register has nothing this project can test")

    def test_no_claim_can_be_contradicted_by_zero_coverage(self):
        """The invariant, applied to every claim in the register."""
        for c in self.claims:
            out = cv.evaluate(c, {"observed_count": 0, "coverage_days": 0})
            self.assertNotIn(out["verdict"], (cv.Verdict.CONTRADICTED,
                                              cv.Verdict.SUPPORTED),
                             f"{c['id']} scored on empty coverage")


if __name__ == "__main__":
    unittest.main()
