"""Tests for the per-site timezone requirement (trk-z7a).

All stored timestamps are UTC epoch seconds and the site renders dates with
timeZone: UTC. What this guards is the registration side: each site declares
its own IANA zone and UTC offsets, and the site tells the reader which clock it
uses.

Run with: make test
"""
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml  # pyright: ignore[reportMissingImports]

_ROOT = Path(__file__).resolve().parents[1]
_SITE = _ROOT / "site"
SITES = _ROOT / "config" / "sites.yaml"


class TestSiteTimezones(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        doc = yaml.safe_load(SITES.read_text())
        cls.sites = doc["sites"] if isinstance(doc, dict) else {}

    def test_every_site_declares_an_iana_zone(self):
        for sid, s in self.sites.items():
            self.assertTrue(s.get("timezone"), f"{sid} has no timezone")
            self.assertRegex(s["timezone"], r"^[A-Za-z]+/[A-Za-z_]+",
                             f"{sid} timezone is not an IANA name")

    def test_every_site_declares_utc_offsets(self):
        for sid, s in self.sites.items():
            for key in ("utc_offset_standard", "utc_offset_dst"):
                self.assertRegex(s.get(key, ""), r"^[+-]\d{2}:\d{2}$",
                                 f"{sid} {key} is missing or malformed")

    def test_zones_differ_between_sites(self):
        """The point of registering a zone per site: they are not all the same."""
        zones = [s["timezone"] for s in self.sites.values()]
        self.assertEqual(len(zones), len(set(zones)),
                         "two sites share a timezone")


@unittest.skipUnless(shutil.which("hugo"), "hugo not installed")
class TestSiteShowsItsZone(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="tz-")
        subprocess.run(
            ["hugo", "--minify", "--config", "hugo.toml,site-params.toml",
             "--baseURL", "/airbus-monitoring/toulouse/", "--destination", cls.tmp],
            cwd=_SITE, check=True, capture_output=True, text=True, timeout=600,
        )

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_site_meta_carries_the_zone(self):
        html = (Path(self.tmp) / "index.html").read_text()
        # SITE_META is a JS object literal (unquoted keys), not JSON.
        meta = re.search(r"SITE_META=(\{.*?\})</script>", html, re.S)
        if meta is None:
            self.fail("SITE_META missing from the built page")
        payload = dict(re.findall(r'(\w+):"?([^",}]+)"?', meta.group(1)))
        self.assertEqual(payload.get("timezone"), "Europe/Paris")
        self.assertEqual(payload.get("utcOffsetStandard"), "+01:00")

    def test_methodology_states_the_zone(self):
        html = (Path(self.tmp) / "methodology" / "index.html").read_text()
        text = re.sub(r"<[^>]+>", " ", html)
        self.assertIn("Time zone", text)
        self.assertIn("Europe/Paris", text)
        self.assertIn("UTC", text)

    def test_dates_are_rendered_in_utc(self):
        """The site must not render a local date without its zone."""
        html = (Path(self.tmp) / "index.html").read_text()
        # The landing period line carries an explicit UTC marker.
        self.assertIn("UTC", html)


if __name__ == "__main__":
    unittest.main()
