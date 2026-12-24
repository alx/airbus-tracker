"""Regression tests for the shipped reference data, without archive/network calls."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import polars as pl  # pyright: ignore[reportMissingImports]


ROOT = Path(__file__).resolve().parents[1]
NAME = "delivery_reconciliation.json"


class ReferenceReleaseTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        shutil.copy(ROOT / "Makefile", self.root)
        shutil.copytree(ROOT / "config", self.root / "config")
        for group in ("reference", "processing"):
            dest = self.root / "scripts" / group
            dest.mkdir(parents=True)
            for path in (ROOT / "scripts" / group).glob("*.py"):
                shutil.copy(path, dest)
        ref = self.root / "data/reference"
        (ref / "airbus").mkdir(parents=True)
        shutil.copy(ROOT / "data/reference/claims.yaml", ref)
        self.shared = ref / "airbus" / NAME
        self.shared.write_text(json.dumps(self.document("toulouse", "subscriber", None, "2099-01-01")))
        pl.DataFrame({"delivery_date": ["2026-01-16"]}).write_parquet(ref / "airbus/deliveries-all.parquet")

    @staticmethod
    def document(site, tier, cutoff, day):
        return {
            "site": site,
            "tier": tier,
            "cutoff": cutoff,
            "observed_window": {"from": day, "to": day, "days_with_od": 1},
            "totals_in_window": {"published_deliveries": 1, "observed_ferry_outs": 999, "ratio": 999},
        }

    def stage(self, site):
        return self.root / "data/sites" / site / "site-static/data"

    def path(self, site):
        return self.stage(site) / "reference" / NAME

    def coverage(self, site, *days):
        path = self.stage(site).parent / "api/v1/coverage.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(dict.fromkeys(days, "full")))
        derived = "data/derived" if site == "toulouse" else f"data/sites/{site}/derived"
        registry = self.root / derived / "aircraft/registry.parquet"
        registry.parent.mkdir(parents=True, exist_ok=True)
        pl.DataFrame({"icao": ["abc123"], "identity": ["airbus_test_experimental"]}).write_parquet(registry)

    def seed(self, site, day, home, *, row_day=None, address="abc123", arrival="LFPG"):
        derived = "data/derived" if site == "toulouse" else f"data/sites/{site}/derived"
        path = self.root / derived / "legs" / f"{day}.parquet"
        path.parent.mkdir(parents=True, exist_ok=True)
        pl.DataFrame({
            "date": [row_day or day] * 2,
            "icao": [address] * 2,
            "dep_airport": [home] * 2,
            "last_dep_airport": [home] * 2,
            "arr_airport": [arrival] * 2,
            "identity": ["airbus_test_experimental"] * 2,
            "actype": ["A320"] * 2,
        }).write_parquet(path)

    def run_target(self, site, tier, expected=True):
        result = subprocess.run(
            ["make", "reference-reconciliation", f"PY={sys.executable}",
             f"SITE={site}", f"TIER={tier}"],
            cwd=self.root, text=True, capture_output=True,
        )
        self.assertEqual(result.returncode == 0, expected, result.stdout + result.stderr)
        return result

    def assert_no_recon_evidence(self, site):
        payload = json.loads((self.stage(site) / "claim_validation.json").read_text())
        claims = [c for c in payload["claims"] if c["kind"] == "delivery_reconciliation"]
        self.assertTrue(claims)
        for claim in claims:
            self.assertNotIn("observed_count", claim["evidence"], claim)

    def test_subscriber_to_public_clears_same_site_and_ignores_shared_stale_input(self):
        recent = "2099-01-01"
        self.coverage("toulouse", recent)
        self.seed("toulouse", recent, "LFBO")
        self.run_target("toulouse", "subscriber")
        self.assertEqual(json.loads(self.path("toulouse").read_text())["tier"], "subscriber")
        self.run_target("toulouse", "public")
        self.assertFalse(self.path("toulouse").exists())
        self.assertTrue(self.shared.exists())
        self.assert_no_recon_evidence("toulouse")

    def test_generation_failure_leaves_no_previous_site_artifact(self):
        self.coverage("toulouse", "2026-01-03")
        self.seed("toulouse", "2026-01-03", "LFBO")
        self.run_target("toulouse", "subscriber")
        (self.root / "data/reference/airbus/deliveries-all.parquet").unlink()
        self.run_target("toulouse", "public")
        self.assertFalse(self.path("toulouse").exists())
        self.assert_no_recon_evidence("toulouse")

    def test_claims_reject_wrong_site_tier_cutoff_or_window(self):
        cutoff = "2026-01-05"
        self.coverage("toulouse", "2026-01-03")
        self.seed("toulouse", "2026-01-03", "LFBO")
        dest = self.path("toulouse")
        dest.parent.mkdir(parents=True)
        for spec in (("toulouse", "subscriber", cutoff, "2026-01-03"),
                     ("mirabel", "public", cutoff, "2026-01-03"),
                     ("toulouse", "public", "2026-01-06", "2026-01-03"),
                     ("toulouse", "public", cutoff, cutoff)):
            with self.subTest(spec=spec):
                dest.write_text(json.dumps(self.document(*spec)))
                subprocess.run([sys.executable, "scripts/reference/validate_claims.py",
                                "--tier", "public", "--cutoff-date", cutoff], cwd=self.root,
                               env={**os.environ, "SITE": "toulouse"}, check=True,
                               stdout=subprocess.DEVNULL)
                self.assert_no_recon_evidence("toulouse")

    def test_counts_stay_site_specific_and_zero_is_not_missing(self):
        self.coverage("toulouse", "2026-01-03", "2026-01-04")
        self.seed("toulouse", "2026-01-03", "LFBO")
        self.seed("toulouse", "2026-01-04", "LFBO")
        self.run_target("toulouse", "subscriber")
        self.coverage("mirabel", "2026-01-03")
        self.seed("mirabel", "2026-01-03", "CYMX", arrival="CYMX")
        self.run_target("mirabel", "subscriber")
        for site, count in (("toulouse", 2), ("mirabel", 0)):
            out = json.loads(self.path(site).read_text())
            self.assertEqual(out["site"], site)
            self.assertTrue(out["observed_window"]["contiguous"])
            self.assertEqual(out["by_month"][0]["observed_ferry_outs"], count)
            self.assertIsNone(out["by_month"][0]["ratio"])  # partial month is not a comparison

    def test_public_rejects_mismatched_row_date(self):
        self.coverage("toulouse", "2026-01-03")
        self.seed("toulouse", "2026-01-03", "LFBO", row_day="2099-01-01")
        result = self.run_target("toulouse", "public")
        self.assertIn("O/D row dates do not match", result.stderr)
        self.assertFalse(self.path("toulouse").exists())
        self.assert_no_recon_evidence("toulouse")


@unittest.skipUnless(shutil.which("hugo"), "Hugo required")
class ReferenceCopyTest(unittest.TestCase):
    def test_all_sites_keep_official_count_separate_and_show_no_fixed_observations(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for label in ("Toulouse", "Mirabel", "Mobile"):
                with self.subTest(site=label):
                    config = root / "site-params.toml"
                    config.write_text(f'[params]\nsiteName = "{label}"\n')
                    dest = root / label
                    subprocess.run(
                        ["hugo", "--config", f"hugo.toml,{config}", "--destination", str(dest),
                         "--cacheDir", str(root / "cache"), "--noBuildLock"],
                        cwd=ROOT / "site", check=True, capture_output=True, text=True,
                    )
                    html = (dest / "reference/index.html").read_text()
                    self.assertIn("114 commercial aircraft deliveries worldwide", html)
                    self.assertIn("No comparable observation figure is reported", html)
                    self.assertNotIn("55</strong>", html)
                    self.assertNotIn(NAME, html)
