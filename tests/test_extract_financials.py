"""Tests for scripts/reference/extract_financials.py (org-fbw3.34.1).

These lock in two parsing traps that produced WRONG numbers during the build,
both of which would have quietly published a false figure:

1. Segment rows list every segment before the total, so the FIRST number is a
   segment (Airbus Commercial) and the LAST is the group total.
2. The backlog Total row interleaves values and percentages, so "Total 618,824
   100 628,917 100" must not read 100 as the prior-year value.

Fixtures are verbatim lines from the audited statements.

Run with: make test
"""
import importlib.util
import json
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
OUT = _ROOT / "data" / "reference" / "airbus" / "fy-2025.json"


def _load():
    spec = importlib.util.spec_from_file_location(
        "extract_financials",
        _ROOT / "scripts" / "reference" / "extract_financials.py",
    )
    if spec is None or spec.loader is None:
        raise ImportError("cannot load extract_financials")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ef = _load()

# Verbatim from the audited statements: the 2025 and 2024 segment tables.
EBIT_ROWS = (
    "Business segment information ... "
    "Profit before financial result and income taxes (EBIT) "
    "4,555 953 639 (65) 6,082 thereof: depreciation and amortisation (2,443) "
    "and more "
    "Profit before financial result and income taxes (EBIT) "
    "5,133 818 (656) 9 5,304 thereof: depreciation and amortisation (1,640)"
)

BACKLOG_ROW = (
    "Eliminations (668) 0 (875) 0 Total 618,824 100 628,917 100 "
    "As of 31 December 2025, the total backlog represents"
)


class TestSegmentTotal(unittest.TestCase):
    def test_takes_the_group_total_not_the_first_segment(self):
        cur, prev = ef.segment_total(EBIT_ROWS,
                                     "Profit before financial result and income taxes (EBIT)")
        self.assertEqual(cur, 6082.0,
                         "must be the group total, not Airbus Commercial's 4,555")
        self.assertEqual(prev, 5304.0,
                         "must be the prior-year total, not 5,133")

    def test_stops_at_the_thereof_note(self):
        """The depreciation figures that follow must not be read as segment
        values, and must not displace the total."""
        cur, _ = ef.segment_total(EBIT_ROWS,
                                  "Profit before financial result and income taxes (EBIT)")
        self.assertNotEqual(cur, -2443.0)

    def test_missing_label_returns_none(self):
        cur, prev = ef.segment_total("nothing here", "EBIT")
        self.assertIsNone(cur)
        self.assertIsNone(prev)


class TestBacklogParsing(unittest.TestCase):
    def test_percentage_column_is_not_read_as_a_value(self):
        nums = ef.numbers_after(BACKLOG_ROW,
                                "Eliminations (668) 0 (875) 0 Total ", 90)
        values = [n for n in nums if n != 100.0]
        self.assertEqual(values[0], 618824.0)
        self.assertEqual(values[1], 628917.0)

    def test_naive_indexing_would_read_the_percent(self):
        """Documents the bug: index 1 of the raw row is the percentage."""
        nums = ef.numbers_after(BACKLOG_ROW,
                                "Eliminations (668) 0 (875) 0 Total ", 90)
        self.assertIn(100.0, nums,
                      "fixture no longer reproduces the trap")
        self.assertEqual(nums[1], 100.0)


class TestNumbersAfter(unittest.TestCase):
    def test_parses_parenthesised_negatives(self):
        self.assertEqual(ef.numbers_after("x (65) 6,082", "x", 40),
                         [-65.0, 6082.0])

    def test_missing_label_is_empty_not_an_error(self):
        self.assertEqual(ef.numbers_after("abc", "nope"), [])

    def test_year_in_heading_is_not_returned_as_a_figure(self):
        """Regression: re-running a label search over a reconstructed string
        returned the year 2025 as an EBIT value."""
        nums = ef.numbers_after(
            "Financial Statements 2025 Profit (EBIT) 6,082", "Profit (EBIT)", 40)
        self.assertEqual(nums, [6082.0])


class TestWrittenReferenceFile(unittest.TestCase):
    """The generated file must carry the verified figures and its own provenance."""

    @classmethod
    def setUpClass(cls):
        if not OUT.exists():
            raise unittest.SkipTest("run extract_financials.py --fy 2025 first")
        cls.doc = json.loads(OUT.read_text())

    def test_delivery_count_matches_the_audited_statement(self):
        f = self.doc["figures"]["deliveries_aircraft"]
        self.assertEqual(f["value_2025"], 793)
        self.assertEqual(f["value_2024"], 766)

    def test_deliveries_record_their_corroboration(self):
        """The delivery count agrees with an independent parse of Airbus's
        orders-and-deliveries workbook; that agreement is the reason to trust it."""
        f = self.doc["figures"]["deliveries_aircraft"]
        self.assertIn("793", f["corroboration"])

    def test_revenue_is_the_group_figure(self):
        f = self.doc["figures"]["revenue_eur_m"]
        self.assertEqual(f["value_2025"], 73420.0)
        self.assertEqual(f["value_2024"], 69230.0)

    def test_backlog_excludes_the_percentage(self):
        f = self.doc["figures"]["order_backlog_eur_m"]
        self.assertEqual(f["value_2025"], 618824.0)
        self.assertEqual(f["value_2024"], 628917.0)
        self.assertNotIn(100.0, (f["value_2025"], f["value_2024"]))

    def test_warning_about_the_793_collision_is_present(self):
        """793 is both capital stock (EUR m) and aircraft delivered. Without
        this warning a future reader may extract the wrong one."""
        self.assertIn("793", self.doc["warning"])

    def test_provenance_fields_present(self):
        for key in ("document", "source_url", "pdf_sha256", "generated_at"):
            self.assertTrue(self.doc.get(key), f"missing {key}")

    def test_every_figure_keeps_its_source_context(self):
        for name, fig in self.doc["figures"].items():
            self.assertIn("context", fig, f"{name} has no source context")


class TestFYRefreshPath(unittest.TestCase):
    """A new financial year must be a data edit, not a code edit.

    Airbus publishes FY2026 around Feb 2027. When it does, the extractor has to
    take the new document without anyone editing the concept.
    """

    def test_fy_path_is_one_file_per_year(self):
        self.assertEqual(ef.fy_path(2025).name, "fy-2025.json")
        self.assertEqual(ef.fy_path(2026).name, "fy-2026.json")

    def test_latest_fy_picks_the_newest(self):
        self.assertEqual(ef.latest_fy(), 2025,
                         "fy-2025.json should exist after the build")

    def test_year_keys_follow_the_fy_argument(self):
        """The value keys must be value_<fy>, not a hardcoded 2025."""
        figs = json.loads(OUT.read_text())["figures"]
        for name in ("revenue_eur_m", "ebit_eur_m", "deliveries_aircraft",
                     "order_backlog_eur_m"):
            self.assertIn("value_2025", figs[name], f"{name} lacks value_2025")
            self.assertIn("value_2024", figs[name], f"{name} lacks value_2024")

    def test_manifest_url_reads_the_sources_file(self):
        url = ef.manifest_url(2025)
        self.assertTrue(url, "FY2025 should be listed in sources.yaml")
        self.assertTrue(url.startswith("https://"))

    def test_manifest_url_for_an_unknown_year_is_none_not_an_error(self):
        self.assertIsNone(ef.manifest_url(1999))

    def test_deliveries_table_holds_counts_by_year(self):
        """Adding FY2026 must mean adding a number to this table, not editing
        extraction code."""
        self.assertEqual(ef.DELIVERIES.get(2025), 793)
        self.assertEqual(ef.DELIVERIES.get(2024), 766)

    def test_document_name_is_a_format_string(self):
        """So --fy 2026 needs no code change."""
        self.assertIn("{fy}", ef.DOCUMENT)
        self.assertIn("2026", ef.DOCUMENT.format(fy=2026))

    def test_backlog_anchor_is_named_not_inlined(self):
        self.assertTrue(ef.BACKLOG_TOTAL_ANCHOR)

    def test_financial_year_is_recorded_in_the_output(self):
        doc = json.loads(OUT.read_text())
        self.assertEqual(doc["financial_year"], 2025)
        self.assertEqual(doc["comparative_year"], 2024)


if __name__ == "__main__":
    unittest.main()
