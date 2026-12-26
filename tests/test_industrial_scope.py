"""Regression cases for the fleet retention boundary and legacy builds."""
from dataclasses import replace
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/processing"))
import calculate_metrics
import fleet_sync as fleet
import industrial_scope as scope
import siteconfig

DS = "2026-03-01"


class IndustrialScope(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.site = replace(siteconfig.load_site("toulouse"), data_dir=self.root)
        self.site.daily.mkdir(parents=True)
        self.pair = fleet.paths(self.site.daily, DS)
        self.frame = pl.DataFrame({
            "date": [DS]*5, "icao": ["line", "late", "test", "xl", "delivery"],
            "actype": ["A320", "BCS3", "AT76", "A337", "A359"],
            "registration": ["F-GAAA", "C-FAAA", "F-WWAB", "F-GXXX", "F-GXXX"],
            "callsign": ["AFR123", None, None, None, "DAL100"],
            "points": [2]*5, "local_points": [2]*5, "was_on_ground": [True]*5,
            "min_dist_km": [1.0]*5, "max_alt_ft": [4000]*5,
            "source_mask": [1]*5, "new_leg_count": [1]*5,
            "boundaries": ["[]"]*5,
        })
        fixes = []
        for row in self.frame.iter_rows(named=True):
            for i in range(2):
                cs = "ABK701" if row["icao"] == "late" and i else row["callsign"]
                fixes.append(dict(icao=row["icao"], callsign=cs, actype=row["actype"],
                                  registration=row["registration"], lat=43.63, lon=1.35,
                                  ts_utc=i*60, source="adsb_icao", stale=False, on_ground=i == 0,
                                  alt_ft=i*1200, vrate_fpm=i*500, dist_km=1.0, gs_kt=i*120))
        self.points = pl.DataFrame(fixes)
        self.frame.write_parquet(self.pair[0])
        self.points.write_parquet(self.pair[1])
        labels = patch.object(scope, "dated_registrations", return_value=set())
        labels.start()
        self.addCleanup(labels.stop)

    def test_projection_and_invalidations(self):
        scope.prepare(self.site)
        daily, points = fleet.paths(self.site.build_daily, DS)
        self.assertEqual(pl.read_parquet(daily)["icao"].to_list(), ["late", "test", "xl"])
        self.assertEqual(pl.read_parquet(points).height, 6)
        self.assertEqual(pl.read_parquet(self.pair[0]).height, 5)
        with patch.object(scope, "filter_pair", side_effect=AssertionError("cache miss")):
            scope.prepare(self.site)
        self.points.with_columns(pl.lit("AFR").alias("callsign")).write_parquet(self.pair[1])
        scope.prepare(self.site)
        self.assertEqual(pl.read_parquet(daily)["icao"].to_list(), ["test", "xl"])
        self.pair[0].unlink()
        scope.prepare(self.site)
        self.assertFalse(daily.exists() or points.exists())

    def test_exact_delivery_and_late_summary_callsign(self):
        with patch.object(scope, "dated_registrations", return_value={("LFBO", DS, "F-GXXX")}):
            for site, expected in (("LFBO", True), ("KBFM", False)):
                selected, _ = scope.select(self.frame, None, site)
                self.assertEqual("delivery" in selected["icao"], expected)
        later = self.frame.head(1).with_columns(pl.lit("AFR|AIB001").alias("callsigns"))
        self.assertEqual(scope.select(later, None, "LFBO")[0].height, 1)

    def test_zero_industrial_day_has_coverage(self):
        self.frame.head(1).write_parquet(self.pair[0])
        self.points.head(2).write_parquet(self.pair[1])
        scope.prepare(self.site)
        daily, points = fleet.paths(self.site.build_daily, DS)
        self.assertEqual(fleet.validate((daily, points), "LFBO", DS)["rows"], 0)
        self.assertIn("scope_coverage_full", pl.read_parquet_schema(daily))
        result = calculate_metrics.compute(self.site.build_daily, self.root / "absent")
        self.assertEqual(result["daily"]["unique_aircraft"].to_list(), [0])

    def test_preview_and_compact_preserve_checkpoint(self):
        sites = {"LFBO": (self.site.daily, 30)}
        row = {"preferred_pod": "prod", "pods": {"prod": {"total_bytes": 100}}}
        with patch.multiple(fleet, STORE=self.root / "assembly", MANIFESTS=self.root), \
                patch.object(fleet, "targets", return_value=sites):
            marker = fleet.marker("LFBO", DS)
            fleet.write(marker, dict(signature=fleet.signature("LFBO", 30, row),
                                     sizes=[p.stat().st_size for p in self.pair]))
            scope.compact(False)
            self.assertEqual(pl.read_parquet(self.pair[0]).height, 5)
            scope.compact(True)
            self.assertEqual(pl.read_parquet(self.pair[0]).height, 3)
            self.assertFalse(fleet.pending(DS, row, sites))
            scope.prepare(self.site)
            self.assertTrue(self.pair[1].samefile(fleet.paths(self.site.build_daily, DS)[1]))
            with patch.object(scope, "filter_pair", side_effect=AssertionError("repeat")):
                scope.compact(True)
