"""Unit tests for the no-leak gate in scripts/validation/validate_data.py.

The gate re-implements the cutoff independently of tiering.py on purpose (a
security gate must not inherit a bug from the code it verifies); these tests
pin that independent behaviour. Issue org-an13.
"""
import importlib.util
import json
import unittest
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

_ROOT = Path(__file__).resolve().parents[1]


def _load(name, subdir):
    spec = importlib.util.spec_from_file_location(
        name, _ROOT / "scripts" / subdir / (name + ".py"))
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {name}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_v = _load("validate_data", "validation")


class TestGateCutoff(unittest.TestCase):
    def test_cutoff_is_seven_days_back(self):
        now = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
        self.assertEqual(_v.gate_cutoff(now), "2026-12-04")

    def test_cutoff_crosses_month_boundary(self):
        now = datetime(2026, 3, 3, tzinfo=UTC)
        self.assertEqual(_v.gate_cutoff(now), "2026-02-24")


class TestScanBuildForLeaks(unittest.TestCase):
    CUTOFF = "2026-12-04"

    def _write(self, tmp: Path, rel: str, content: str) -> None:
        p = tmp / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")

    def test_clean_build_passes(self):
        with TemporaryDirectory() as td:
            tmp = Path(td)
            self._write(tmp, "daily.json", json.dumps({
                "dates": ["2026-12-01", "2026-12-03"],
                "unique_aircraft": [10, 12],
                "meta": {"tier": "public", "cutoff": self.CUTOFF,
                         "generated_at": "2026-12-11T00:00:00Z"},
            }))
            self._write(tmp, "downloads/daily_metrics.csv",
                        "date,unique_aircraft\n2026-12-01,10\n2026-12-03,12\n")
            self.assertEqual(_v.scan_build_for_leaks(tmp, self.CUTOFF), [])

    def test_json_date_leak_detected(self):
        with TemporaryDirectory() as td:
            tmp = Path(td)
            self._write(tmp, "daily.json",
                        json.dumps({"dates": ["2026-12-01", "2026-12-05"]}))
            leaks = _v.scan_build_for_leaks(tmp, self.CUTOFF)
            self.assertEqual(len(leaks), 1)
            self.assertIn("2026-12-05", leaks[0])
            self.assertIn("daily.json", leaks[0])

    def test_cutoff_day_itself_is_a_leak(self):
        with TemporaryDirectory() as td:
            tmp = Path(td)
            self._write(tmp, "events.json",
                        json.dumps({"events": [{"date": "2026-12-04"}]}))
            self.assertEqual(len(_v.scan_build_for_leaks(tmp, self.CUTOFF)), 1)

    def test_meta_and_generated_at_keys_are_skipped(self):
        with TemporaryDirectory() as td:
            tmp = Path(td)
            self._write(tmp, "coverage.json", json.dumps({
                "generated_at": "2026-12-10T22:50:19Z",
                "meta": {"cutoff": self.CUTOFF,
                         "generated_at": "2026-12-11T09:00:00Z"},
                "dates": ["2026-12-01"],
            }))
            self.assertEqual(_v.scan_build_for_leaks(tmp, self.CUTOFF), [])

    def test_top_level_cutoff_key_is_skipped(self):
        # delivery_reconciliation.json carries the withholding boundary as a
        # top-level "cutoff" field; it is metadata, not an observation date.
        with TemporaryDirectory() as td:
            tmp = Path(td)
            self._write(tmp, "reference/delivery_reconciliation.json", json.dumps({
                "generated_at": "2026-12-11T09:00:00Z",
                "tier": "public",
                "cutoff": self.CUTOFF,
                "by_month": [{"month": "2026-11", "published": 12}],
            }))
            self.assertEqual(_v.scan_build_for_leaks(tmp, self.CUTOFF), [])

    def test_future_forecast_date_is_not_a_leak(self):
        # A forecast window can run past today; the archive has no future
        # observations, so a date after today cannot leak the withheld window.
        with TemporaryDirectory() as td:
            tmp = Path(td)
            self._write(tmp, "index.html",
                        "<p>2026-12-27 to 2027-01-25 UTC</p>")
            self.assertEqual(_v.scan_build_for_leaks(tmp, self.CUTOFF), [])

    def test_today_is_still_a_leak(self):
        with TemporaryDirectory() as td:
            tmp = Path(td)
            self._write(tmp, "daily.json",
                        json.dumps({"dates": ["2026-12-11"]}))
            self.assertEqual(len(_v.scan_build_for_leaks(tmp, self.CUTOFF)), 1)

    def test_csv_leak_detected(self):
        with TemporaryDirectory() as td:
            tmp = Path(td)
            self._write(tmp, "downloads/events.csv",
                        "date,icao\n2026-12-03,abc123\n2026-12-09,def456\n")
            leaks = _v.scan_build_for_leaks(tmp, self.CUTOFF)
            self.assertEqual(len(leaks), 1)
            self.assertIn("2026-12-09", leaks[0])

    def test_html_embedded_leak_detected(self):
        with TemporaryDirectory() as td:
            tmp = Path(td)
            self._write(tmp, "aircraft/abc123/index.html",
                        '<script type="application/json">'
                        '{"events":[{"date":"2026-12-08"}]}</script>')
            self.assertEqual(len(_v.scan_build_for_leaks(tmp, self.CUTOFF)), 1)

    def test_sitemap_is_not_scanned(self):
        with TemporaryDirectory() as td:
            tmp = Path(td)
            self._write(tmp, "sitemap.xml",
                        "<url><lastmod>2026-12-10</lastmod></url>")
            self.assertEqual(_v.scan_build_for_leaks(tmp, self.CUTOFF), [])

    def test_malformed_json_is_not_a_leak(self):
        with TemporaryDirectory() as td:
            tmp = Path(td)
            self._write(tmp, "broken.json", "{not json 2026-12-09")
            self.assertEqual(_v.scan_build_for_leaks(tmp, self.CUTOFF), [])


if __name__ == "__main__":
    unittest.main()
