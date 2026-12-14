"""Tests for scripts/validation/validate_data.py gap classification.

The gate excuses days that cannot produce metrics. The danger of that is making
the gate vacuous: if an empty tier were excused merely for being empty, the
pipeline could silently lose a day of data and validation would still pass.

These tests pin the discriminating property.

Run with: make test
"""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location(
        "validate_data",
        _ROOT / "scripts" / "validation" / "validate_data.py",
    )
    if spec is None or spec.loader is None:
        raise ImportError("cannot load validate_data")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


vd = _load()

CUTOFF = "2026-06-01"


class TestClassifyGaps(unittest.TestCase):
    def test_empty_tier_with_healthy_release_is_still_a_real_gap(self):
        """THE critical property. An empty tier whose release looks fine means
        the pipeline lost data, and must fail validation."""
        unreleased, upstream_empty, real_gaps, _ = vd.classify_gaps(
            uncovered={"2026-05-05"},
            coverage_cutoff=CUTOFF,
            no_release=set(),
            anomalous=set(),          # healthy release
            empty_tiers={"2026-05-05"},
        )
        self.assertEqual(real_gaps, ["2026-05-05"],
                         "an empty tier with a healthy release must NOT be "
                         "excused - that is the gate becoming vacuous")
        self.assertEqual(upstream_empty, [])

    def test_empty_tier_with_anomalous_release_is_excused(self):
        unreleased, upstream_empty, real_gaps, _ = vd.classify_gaps(
            uncovered={"2026-05-05"},
            coverage_cutoff=CUTOFF,
            no_release=set(),
            anomalous={"2026-05-05"},
            empty_tiers={"2026-05-05"},
        )
        self.assertEqual(upstream_empty, ["2026-05-05"])
        self.assertEqual(real_gaps, [])

    def test_anomalous_but_NOT_empty_is_a_real_gap(self):
        """An anomaly flag alone must not excuse a day: if the tier has data and
        still has no metrics, that is a pipeline problem."""
        unreleased, upstream_empty, real_gaps, _ = vd.classify_gaps(
            uncovered={"2026-05-05"},
            coverage_cutoff=CUTOFF,
            no_release=set(),
            anomalous={"2026-05-05"},
            empty_tiers=set(),        # tier has rows
        )
        self.assertEqual(real_gaps, ["2026-05-05"])
        self.assertEqual(upstream_empty, [])

    def test_no_release_day_is_not_a_pipeline_gap(self):
        unreleased, upstream_empty, real_gaps, _ = vd.classify_gaps(
            uncovered={"2026-05-06"},
            coverage_cutoff=CUTOFF,
            no_release={"2026-05-06"},
            anomalous=set(),
            empty_tiers={"2026-05-06"},
        )
        self.assertEqual(unreleased, ["2026-05-06"])
        self.assertEqual(real_gaps, [])

    def test_recent_days_beyond_cutoff_are_withheld(self):
        _, _, real_gaps, withheld = vd.classify_gaps(
            uncovered={"2026-12-08"},
            coverage_cutoff=CUTOFF,
            no_release=set(),
            anomalous=set(),
            empty_tiers=set(),
        )
        self.assertEqual(real_gaps, [])
        self.assertEqual(withheld, 1)

    def test_mixed_day_set_is_classified_correctly(self):
        uncovered = {"2026-05-05", "2026-05-06", "2026-05-07", "2026-12-08"}
        unreleased, upstream_empty, real_gaps, withheld = vd.classify_gaps(
            uncovered=uncovered,
            coverage_cutoff=CUTOFF,
            no_release={"2026-05-06"},
            anomalous={"2026-05-05"},
            empty_tiers={"2026-05-05", "2026-05-06", "2026-05-07"},
        )
        self.assertEqual(unreleased, ["2026-05-06"])
        self.assertEqual(upstream_empty, ["2026-05-05"])
        self.assertEqual(real_gaps, ["2026-05-07"],
                         "05-07 has a healthy release but an empty tier")
        self.assertEqual(withheld, 1)

    def test_categories_never_double_count_a_day(self):
        """A day must land in exactly one category, or the withheld arithmetic
        silently drifts."""
        uncovered = {"2026-05-05", "2026-05-06", "2026-12-08"}
        unreleased, upstream_empty, real_gaps, withheld = vd.classify_gaps(
            uncovered=uncovered,
            coverage_cutoff=CUTOFF,
            no_release={"2026-05-06"},
            anomalous={"2026-05-05"},
            empty_tiers={"2026-05-05", "2026-05-06"},
        )
        all_named = set(unreleased) | set(upstream_empty) | set(real_gaps)
        self.assertEqual(len(all_named), len(unreleased) + len(upstream_empty)
                         + len(real_gaps), "a day appears twice")
        self.assertEqual(len(all_named) + withheld, len(uncovered))


class TestAnomalyDays(unittest.TestCase):
    def test_reads_anomaly_flags_from_the_inventory(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "inv.json"
            p.write_text(json.dumps({"days": {
                "2026-05-04": {"anomaly": None},
                "2026-05-05": {"anomaly": "undersized"},
            }}))
            self.assertEqual(vd._anomaly_days(p), {"2026-05-05"})

    def test_missing_inventory_keeps_the_strict_behaviour(self):
        """An unreadable inventory must not excuse anything."""
        self.assertEqual(vd._anomaly_days(Path("/nonexistent/inv.json")), set())

    def test_malformed_inventory_excuses_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "inv.json"
            p.write_text("{not json")
            self.assertEqual(vd._anomaly_days(p), set())


class TestMultiYearInventory(unittest.TestCase):
    def test_uses_each_years_flags_and_keeps_unknown_year_strict(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifests = Path(tmp)
            (manifests / "release_inventory.json").write_text(json.dumps({
                "days": {"2026-12-31": {"pods": {}, "anomaly": None}},
            }))
            (manifests / "release_inventory-2027.json").write_text(json.dumps({
                "days": {"2027-01-01": {"pods": {"prod": {}},
                                        "anomaly": "undersized"}},
            }))
            uncovered = {"2026-12-31", "2027-01-01", "2028-01-01"}
            no_release, anomalous = vd._upstream_gap_dates(manifests, uncovered)
            self.assertEqual(no_release, {"2026-12-31"})
            self.assertEqual(anomalous, {"2027-01-01"})
            self.assertEqual(vd.classify_gaps(
                uncovered, "2028-02-01", no_release, anomalous,
                {"2027-01-01", "2028-01-01"},
            ), (["2026-12-31"], ["2027-01-01"], ["2028-01-01"], 0))


if __name__ == "__main__":
    unittest.main()
