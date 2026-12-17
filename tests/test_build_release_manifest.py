"""Tests for scripts/processing/build_release_manifest.py (org-fbw3.20).

The property that matters: a release id must be derived from the DATA, so that
rebuilding without new data does not mint a new version. If that breaks, every
build looks like a new release and "did the data change?" becomes unanswerable.

Run with: make test
"""
import importlib.util
import json
import sys
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]


def _site_static():
    """The active site's static data dir (each site has its own bucket)."""
    import sys as _sys
    _sys.path.insert(0, str(_ROOT / "scripts" / "processing"))
    import siteconfig as _sc
    return _sc.active_site().static_data

OUT = _site_static() / "release.json"

# The script does `from tiering import ...`, which resolves only when it runs from
# scripts/processing/. Put that directory on the path so the test can import it
# the same way the Makefile does, rather than duplicating the logic.
_PROCESSING = _ROOT / "scripts" / "processing"
if str(_PROCESSING) not in sys.path:
    sys.path.insert(0, str(_PROCESSING))


def _load():
    spec = importlib.util.spec_from_file_location(
        "build_release_manifest",
        _PROCESSING / "build_release_manifest.py",
    )
    if spec is None or spec.loader is None:
        raise ImportError("cannot load build_release_manifest")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bm = _load()

BASE = {
    "days_available": 343,
    "days_processed": 341,
    "coverage_pct": 99.4,
    "aircraft_records": 9821,
    "total_observations": 22785760,
}


class TestReleaseIdIsContentDerived(unittest.TestCase):
    def test_same_data_gives_the_same_id(self):
        """Rebuilding unchanged data must not mint a new release."""
        a = bm.release_id(BASE, None)
        b = bm.release_id(dict(BASE), None)
        self.assertEqual(a, b)

    def test_more_processed_days_changes_the_id(self):
        a = bm.release_id(BASE, None)
        b = bm.release_id({**BASE, "days_processed": 342}, None)
        self.assertNotEqual(a, b, "new data must produce a new release id")

    def test_more_aircraft_changes_the_id(self):
        a = bm.release_id(BASE, None)
        b = bm.release_id({**BASE, "aircraft_records": 9822}, None)
        self.assertNotEqual(a, b)

    def test_more_observations_changes_the_id(self):
        a = bm.release_id(BASE, None)
        b = bm.release_id({**BASE, "total_observations": 22785761}, None)
        self.assertNotEqual(a, b)

    def test_different_tier_cutoff_changes_the_id(self):
        """A public build withholds a window, so it is a different release."""
        a = bm.release_id(BASE, None)
        b = bm.release_id(BASE, "2026-12-07")
        self.assertNotEqual(a, b)

    def test_id_is_not_time_or_commit_based(self):
        """Two calls at different moments, same data, must agree - so the id
        cannot incorporate generated_at or the git sha."""
        ids = {bm.release_id(BASE, None) for _ in range(5)}
        self.assertEqual(len(ids), 1)

    def test_id_is_prefixed_and_stable_length(self):
        rid = bm.release_id(BASE, None)
        self.assertTrue(rid.startswith("r"))
        self.assertEqual(len(rid), 13, "r + 12 hex chars")


class TestWrittenManifest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not OUT.exists():
            raise unittest.SkipTest("run build_release_manifest.py first")
        cls.doc = json.loads(OUT.read_text())

    def test_release_and_generated_at_present(self):
        self.assertTrue(self.doc.get("release"))
        self.assertTrue(self.doc.get("generated_at"))
        self.assertTrue(self.doc["release"].startswith("r"))

    def test_every_listed_file_exists_with_a_checksum(self):
        """A manifest pointing at files that are not there is worse than none."""
        for group in ("downloads", "json_feeds"):
            for name, entry in self.doc[group].items():
                self.assertIn("sha256", entry, f"{name} has no checksum")
                self.assertEqual(len(entry["sha256"]), 64)
                local = _site_static() / entry["path"]
                self.assertTrue(local.exists(),
                                f"{name} listed but missing at {local}")

    def test_checksums_match_the_files_on_disk(self):
        import hashlib
        for group in ("downloads", "json_feeds"):
            for name, entry in self.doc[group].items():
                local = _site_static() / entry["path"]
                actual = hashlib.sha256(local.read_bytes()).hexdigest()
                self.assertEqual(entry["sha256"], actual,
                                 f"{name} checksum does not match its file")

    def test_data_quality_is_carried_through(self):
        q = self.doc["data_quality"]
        self.assertGreater(q.get("days_processed", 0), 0)
        self.assertGreater(q.get("aircraft_records", 0), 0)

    def test_licence_is_recorded(self):
        self.assertIn("name", self.doc["licence"])
        self.assertIn("ODbL", self.doc["licence"]["name"])

    def test_api_note_does_not_claim_a_query_api(self):
        """The bead asks for a small read-only API; this project has static
        files. The manifest must say so rather than imply a service exists."""
        note = self.doc["api_note"].lower()
        self.assertIn("no query api", note)
        self.assertIn("static", note)


if __name__ == "__main__":
    unittest.main()
