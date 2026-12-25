import json
import sys
import unittest
from datetime import UTC, date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/processing"))
from audit_lfbo_ground import REGISTRY, audit, locate, zones_for

DAY = date(2026, 10, 2)
TS = datetime(2026, 10, 2, tzinfo=UTC).timestamp()


def point(seconds, **kwargs):
    return {
        "icao": "abc123",
        "lat": 43.633357,
        "lon": 1.3498071,
        "on_ground": True,
        "stale": False,
        "ts_utc": TS + seconds,
        **kwargs,
    }


class GroundAudit(unittest.TestCase):
    def setUp(self):
        self.registry = json.loads(REGISTRY.read_text())
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root / "2026-10-02.points.parquet"

    def report(self, rows):
        pl.DataFrame(rows).write_parquet(self.path)
        return audit(self.root, self.registry, DAY, DAY)["days"][0]

    def test_registry(self):
        self.assertFalse(zones_for(self.registry, "2026-09-30"))
        zones = zones_for(self.registry, DAY.isoformat())
        self.assertEqual(len(zones), 7)
        self.assertEqual(locate(zones, (1.3498071, 43.633357)), "ziegler")
        self.assertEqual(locate(zones, (1.3592656, 43.6236798)), "bikini")
        self.assertEqual(locate(zones, (1.355191, 43.6510222)), "lagardere")
        self.assertIsNone(locate(zones, (1.3459333, 43.6441139)))
        self.assertIsNone(locate(zones, zones["ziegler"][0][0][0]))
        zones["same"] = zones["ziegler"]
        self.assertIsNone(locate(zones, (1.3498071, 43.633357)))
        self.registry["features"][0]["geometry"]["coordinates"][0].pop()
        with self.assertRaises(ValueError):
            zones_for(self.registry, DAY.isoformat())

    def test_order_dedup_and_long_gap(self):
        report = self.report([point(t) for t in (60, 30, 30, 0, 181, 190)])
        self.assertEqual(report["duplicates"], 1)
        self.assertEqual(report["long_gaps"], 1)
        self.assertEqual(report["zone_fixes"]["ziegler"], 5)
        self.assertEqual(len(report["visits"]), 1)
        self.assertEqual(report["visits"][0]["span_seconds"], 60)
        self.assertEqual(report["visits"][0]["fixes"], 3)

    def test_discontinuities(self):
        for gap in (
            [point(30, on_ground=False)],
            [point(30, stale=True)],
            [point(30, lon=1.38)],
            [point(30), point(30, lon=1.36)],
        ):
            self.assertFalse(self.report([point(0), *gap, point(60)])["visits"])
        self.assertFalse(self.report([point(0), point(59)])["visits"])
        self.assertFalse(self.report([point(0), point(60, icao="other")])["visits"])

    def test_coverage_and_cutoff(self):
        self.assertEqual(self.report([{"icao": "abc123"}])["status"], "missing_fields")
        self.assertEqual(
            self.report([point(1, on_ground=None)])["status"], "no_usable_ground"
        )
        self.assertEqual(self.report([point(-1)])["status"], "empty")
        self.report([point(1), point(86401, icao="future")])
        (self.root / "2026-10-03.points.parquet").write_bytes(b"must not read")
        report = audit(
            self.root, self.registry, date(2026, 10, 1), date(2026, 10, 4), "2026-10-03"
        )
        self.assertEqual(report["coverage"], {"missing": 1, "observed": 1})
        self.assertNotIn("future", json.dumps(report))
        self.assertEqual(report["density"]["features"][0]["properties"]["fixes"], 1)
