"""Tests for the fail-closed public-bundle validator.

Every fixture here is synthetic — built in a temp directory from scratch. No
real (and in particular no subscriber) bundle is used as a fixture, so the
suite never depends on, or ships, full-data content. The point is the gate's
behaviour: accept a well-formed public edition, reject everything else, and
record a receipt that states what it does *not* prove.
"""
import hashlib
import importlib.util
import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location(
        "validate_public_bundle",
        _ROOT / "scripts" / "validation" / "validate_public_bundle.py")
    if spec is None or spec.loader is None:
        raise ImportError("cannot load validate_public_bundle")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_v = _load()


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


_METRICS = b"date,x\n2026-11-28,1\n"
_FEEDS = b'{"hello":"world"}\n'
_SUMMARY = b'{"s":1}\n'


def make_files(site="testsite", tier="public", cutoff="2026-12-01",
               dates=("2026-11-28", "2026-11-29", "2026-11-30"),
               include_cutoff=True):
    """A minimal, internally consistent synthetic public bundle."""
    release = {
        "tier": tier,
        "release": "rTEST123",
        "code_commit": "abc1234",
        "downloads": {"metrics.csv": {"path": "downloads/metrics.csv",
                                       "bytes": len(_METRICS),
                                       "sha256": _sha(_METRICS)}},
        "json_feeds": {"feeds.json": {"path": "feeds.json",
                                       "bytes": len(_FEEDS),
                                       "sha256": _sha(_FEEDS)}},
    }
    if include_cutoff:
        release["cutoff"] = cutoff
    manifest = {"tier": tier,
                "as_of": dates[-1] if dates else None,
                "sha256": {"summary.json": _sha(_SUMMARY)}}
    return {
        f"{site}/data/downloads/metrics.csv": _METRICS,
        f"{site}/data/feeds.json": _FEEDS,
        f"{site}/data/daily.json": json.dumps({"dates": list(dates)}).encode(),
        f"{site}/data/release.json": json.dumps(release).encode(),
        f"{site}/api/v1/manifest.json": json.dumps(manifest).encode(),
        f"{site}/api/v1/summary.json": _SUMMARY,
        "index.html": b"<html>portal</html>",
    }


def write_bundle(files: dict, path: Path, traversal: bool = False):
    with tarfile.open(path, "w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        if traversal:
            info = tarfile.TarInfo("../evil.txt")
            info.size = 2
            tar.addfile(info, io.BytesIO(b"hi"))


class ValidatorTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def run_validator(self, files, *, expected=("testsite",), tier="public",
                      cutoff=None, receipt=None, traversal=False):
        bundle = self.tmp / "b.tar.gz"
        write_bundle(files, bundle, traversal=traversal)
        argv = [str(bundle), "--expected-sites", *expected, "--tier", tier]
        if cutoff is not None:
            argv += ["--cutoff", cutoff]
        if receipt is not None:
            argv += ["--receipt", str(receipt)]
        return _v.main(argv)

    # --- acceptance ------------------------------------------------------

    def test_accepts_well_formed_public_bundle(self):
        receipt_path = self.tmp / "receipt.json"
        code = self.run_validator(make_files(), receipt=receipt_path)
        self.assertEqual(code, 0)
        receipt = json.loads(receipt_path.read_text())
        site = receipt["sites"]["testsite"]
        self.assertEqual(site["tier"], "public")
        self.assertEqual(site["release"], "rTEST123")
        self.assertEqual(site["code_commit"], "abc1234")
        self.assertEqual(site["cutoff"], "2026-12-01")
        self.assertEqual(site["observed_window"],
                         {"from": "2026-11-28", "to": "2026-11-30"})
        self.assertEqual(site["files_verified"], 3)
        self.assertEqual(receipt["expected_tier"], "public")
        self.assertRegex(receipt["inventory_digest"], r"^[0-9a-f]{64}$")

    def test_accepts_with_cutoff_argument(self):
        # release.json carries no cutoff field; the argument supplies it.
        code = self.run_validator(make_files(include_cutoff=False),
                                  cutoff="2026-12-01")
        self.assertEqual(code, 0)

    def test_receipt_states_what_it_does_not_prove(self):
        receipt_path = self.tmp / "receipt.json"
        self.run_validator(make_files(), receipt=receipt_path)
        receipt = json.loads(receipt_path.read_text())
        notes = " ".join(receipt["not_proven"])
        self.assertIn("does not prove the data is exact", notes)
        self.assertIn("not a licence-compliance attestation", notes)

    # --- rejection: edition metadata ------------------------------------

    def test_rejects_subscriber_tier(self):
        self.assertEqual(self.run_validator(make_files(tier="subscriber")), 1)

    def test_rejects_unknown_tier(self):
        self.assertEqual(self.run_validator(make_files(tier="staging")), 1)

    def test_rejects_missing_release_json(self):
        files = make_files()
        del files["testsite/data/release.json"]
        self.assertEqual(self.run_validator(files), 1)

    def test_rejects_malformed_release_json(self):
        files = make_files()
        files["testsite/data/release.json"] = b"{not json"
        self.assertEqual(self.run_validator(files), 1)

    def test_rejects_missing_manifest(self):
        files = make_files()
        del files["testsite/api/v1/manifest.json"]
        self.assertEqual(self.run_validator(files), 1)

    def test_rejects_malformed_manifest(self):
        files = make_files()
        files["testsite/api/v1/manifest.json"] = b"nope"
        self.assertEqual(self.run_validator(files), 1)

    def test_rejects_tier_disagreement_between_documents(self):
        files = make_files()  # release tier public
        manifest = json.loads(files["testsite/api/v1/manifest.json"])
        manifest["tier"] = "subscriber"
        files["testsite/api/v1/manifest.json"] = json.dumps(manifest).encode()
        self.assertEqual(self.run_validator(files), 1)

    # --- rejection: cutoff compliance ------------------------------------

    def test_rejects_cutoff_violation(self):
        # A date equal to the cutoff must be withheld (exclusive).
        dates = ("2026-11-28", "2026-12-01")
        self.assertEqual(
            self.run_validator(make_files(cutoff="2026-12-01", dates=dates)),
            1)

    def test_rejects_without_any_cutoff(self):
        # No cutoff field and no argument: edition unverifiable -> fail closed.
        self.assertEqual(
            self.run_validator(make_files(include_cutoff=False)), 1)

    def test_rejects_empty_date_series(self):
        self.assertEqual(
            self.run_validator(make_files(dates=())), 1)

    # --- rejection: bytes -------------------------------------------------

    def test_rejects_byte_mismatch(self):
        files = make_files()
        files["testsite/data/downloads/metrics.csv"] = b"date,x\nTAMPERED,9\n"
        self.assertEqual(self.run_validator(files), 1)

    def test_rejects_missing_listed_file(self):
        files = make_files()
        del files["testsite/data/feeds.json"]  # still listed in release.json
        self.assertEqual(self.run_validator(files), 1)

    def test_rejects_missing_manifest_listed_file(self):
        files = make_files()
        del files["testsite/api/v1/summary.json"]
        self.assertEqual(self.run_validator(files), 1)

    # --- rejection: site set and archive safety --------------------------

    def test_rejects_unexpected_site(self):
        files = make_files()
        files["anothersite/data/release.json"] = json.dumps(
            {"tier": "public"}).encode()
        self.assertEqual(self.run_validator(files), 1)

    def test_rejects_missing_expected_site(self):
        self.assertEqual(
            self.run_validator(make_files(), expected=("testsite", "ghost")),
            1)

    def test_rejects_path_traversal_member(self):
        self.assertEqual(self.run_validator(make_files(), traversal=True), 1)


if __name__ == "__main__":
    unittest.main()