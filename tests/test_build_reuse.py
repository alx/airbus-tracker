"""Offline checks for repeated site and tier builds."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/processing"))
sys.path.insert(0, str(ROOT / "scripts/validation"))
sys.path.insert(0, str(ROOT / "scripts/reference"))
import export_trajectories as maps
import extract_phils_fleetnews as news
import validate_data as gate


class BuildReuse(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_reference_throttle_only_on_network(self):
        with patch.object(news, "CACHE", self.root), patch.object(news.time, "sleep") as sleep, \
                patch.object(news.urllib.request, "urlopen") as request:
            request.return_value.__enter__.return_value.read.return_value = b"example"
            for _ in range(2):
                self.assertEqual(news.fetch(news.BASE, "post.html"), "example")
            sleep.assert_called_once()
            request.assert_called_once()

    def test_bundle_scanned_once_including_portal_and_escaped_dates(self):
        (self.root / "portal.json").write_text(r'{"date":"2026\u002d06-01"}')
        (self.root / "map.geojson").write_text('{"coordinates":[1,2]}')
        with patch.object(sys, "argv", ["validate", "--build-dir", str(self.root),
                                       "--cutoff-date", "2026-06-01"]), \
                patch.object(gate, "_validate_site", return_value=gate.Report()) as check, \
                patch.object(gate, "scan_build_for_leaks", wraps=gate.scan_build_for_leaks) as scan:
            self.assertEqual(gate.main(), 1)
            self.assertEqual(check.call_count, len(gate.site_ids()))
            scan.assert_called_once()
        (self.root / "portal.json").write_text('{"meta":{"date":"2026-06-01"}}')
        self.assertEqual(gate.scan_build_for_leaks(self.root, "2026-06-01"), [])

    def test_map_reuse_matches_clean_public_build(self):
        from dataclasses import replace
        site = replace(maps._SITE, data_dir=self.root)
        out = self.root / "maps"
        site.daily.mkdir(parents=True)
        reg = self.root / "registry.parquet"
        points = pl.DataFrame(dict(icao=["a"]*2, registration=["X"]*2, actype=["AT76"]*2,
                                   callsign=["AB"]*2, ts_utc=[1767225600, 1767225630],
                                   lat=[site.lat]*2, lon=[site.lon, site.lon + .001],
                                   on_ground=[True]*2, new_leg=[False]*2))
        source = site.daily / "2026-01-01.points.parquet"
        points.write_parquet(source)
        points.write_parquet(site.daily / "2026-01-02.points.parquet")
        dest = out / "2026-01-01.geojson"

        def run(*options):
            args = ["maps", "--registry", str(reg), "--out-dir", str(out), *options]
            with patch.object(maps, "_SITE", site), patch.object(sys, "argv", args):
                self.assertEqual(maps.main(), 0)
            return {f.name: f.read_bytes() for f in out.iterdir()}

        pl.DataFrame(dict(icao=["a"], category=["private"], confidence=["HIGH"])).write_parquet(reg)
        run("--tier", "subscriber", "--reuse")
        self.assertTrue(json.loads(dest.read_bytes())["ground"])
        reg.unlink()
        public = ("--tier", "public", "--cutoff-date", "2026-01-02")
        with patch.object(maps, "build_day", side_effect=AssertionError("cache miss")):
            warm = run(*public, "--reuse")
        self.assertNotIn("2026-01-02.geojson", warm)
        self.assertNotIn(b"private", warm[dest.name])
        self.assertEqual(warm, run(*public))
        dest.write_text("corrupt")
        self.assertEqual(warm, run(*public, "--reuse"))
        points.with_columns(pl.lit("changed").alias("registration")).write_parquet(source)
        self.assertIn(b"changed", run(*public, "--reuse")[dest.name])
