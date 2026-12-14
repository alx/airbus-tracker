"""Tests for data/reference/airbus-sites.yaml (org-fbw3.22).

A wrong ICAO code is the most dangerous error this file can contain: the analysis
would silently find zero movements for that site and report "not observed", which
reads as "Airbus is not active there" rather than "the code is a typo". One draft
code pointed at Luton instead of Hawarden.

Run with: make test
"""
import json
import unittest
from pathlib import Path

import yaml  # pyright: ignore[reportMissingImports]

_ROOT = Path(__file__).resolve().parents[1]
SITES = _ROOT / "data" / "reference" / "airbus-sites.yaml"
AIRPORTS = _ROOT / "data" / "reference" / "airports.json"

ROLES = {
    "final_assembly", "section_build", "cabin_paint", "delivery_centre",
    "freighter_convert", "component", "logistics",
}


class TestSiteCatalogue(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = yaml.safe_load(SITES.read_text())
        cls.sites = cls.doc["sites"]
        cls.ref = {a["icao"]: a for a in json.loads(AIRPORTS.read_text())}

    def test_file_present_and_non_empty(self):
        self.assertTrue(SITES.exists())
        self.assertGreater(len(self.sites), 10,
                           "the catalogue should cover the real Airbus footprint")

    def test_ids_are_unique(self):
        ids = [s["id"] for s in self.sites]
        self.assertEqual(len(ids), len(set(ids)), "duplicate site id")

    def test_every_icao_exists_in_the_airport_reference(self):
        """A code that does not resolve means every observation for that site is
        silently dropped."""
        bad = [(s["id"], s["icao"]) for s in self.sites
               if s.get("icao") and s["icao"] not in self.ref]
        self.assertEqual(bad, [],
                         f"ICAO codes absent from airports.json: {bad}")

    def test_site_country_matches_the_airport_country(self):
        """Catches a code pointing at an airport in the wrong country - the
        Broughton/EGGW error, where EGGW is Luton."""
        for s in self.sites:
            code = s.get("icao")
            if not code or code not in self.ref:
                continue
            self.assertEqual(s["country"], self.ref[code]["cc"],
                             f"{s['id']} says {s['country']} but {code} is in "
                             f"{self.ref[code]['cc']}")

    def test_roles_are_known(self):
        for s in self.sites:
            self.assertIn(s["role"], ROLES, f"{s['id']} has unknown role")

    def test_missing_icao_is_null_never_invented(self):
        """Sites without a resolvable airport must use null and say why, rather
        than carrying a guessed code."""
        for s in self.sites:
            if not s.get("icao"):
                self.assertIsNone(s["icao"])
                self.assertTrue(s.get("note"), f"{s['id']} has no explanation")

    def test_every_site_explains_itself(self):
        for s in self.sites:
            self.assertTrue(s.get("note", "").strip(), f"{s['id']} has no note")
            self.assertTrue(s.get("name"), f"{s['id']} has no name")

    def test_only_toulouse_is_observable(self):
        """This dataset covers a 30 km circle around LFBO. Claiming coverage
        elsewhere would turn absence of data into a false finding."""
        observable = {s["id"] for s in self.sites if s.get("observable")}
        for sid in observable:
            site = next(s for s in self.sites if s["id"] == sid)
            self.assertEqual(site["icao"], "LFBO",
                             f"{sid} claims observability outside LFBO")

    def test_observable_sites_are_marked(self):
        self.assertGreaterEqual(
            len([s for s in self.sites if s.get("observable")]), 1,
            "at least the Toulouse site must be observable")

    def test_final_assembly_sites_cover_the_real_footprint(self):
        """A missing FAL means the catalogue cannot describe where aircraft are
        assembled at all."""
        fal = {s["id"] for s in self.sites if s["role"] == "final_assembly"}
        for expected in ("toulouse", "hamburg-finkenwerder", "tianjin",
                         "mobile", "mirabel"):
            self.assertIn(expected, fal, f"missing final-assembly site {expected}")

    def test_seville_is_flagged_as_military(self):
        """Seville builds A400M. A naive reading would count those movements as
        commercial aircraft activity."""
        sev = next(s for s in self.sites if s["id"] == "seville")
        self.assertIn("A400M", sev["programmes"])
        self.assertIn("ilitary", sev["note"] + str(sev["programmes"]))


class TestAssemblyLinks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = yaml.safe_load(SITES.read_text())
        cls.sites = {s["id"]: s for s in cls.doc["sites"]}
        cls.links = cls.doc["assembly_links"]

    def test_links_reference_known_sites(self):
        for link in self.links:
            self.assertIn(link["from"], self.sites, f"unknown from: {link['from']}")
            self.assertIn(link["to"], self.sites, f"unknown to: {link['to']}")

    def test_every_link_explains_its_meaning(self):
        for link in self.links:
            self.assertTrue(link.get("meaning", "").strip(),
                            f"{link['from']}->{link['to']} has no meaning")

    def test_links_do_not_self_reference(self):
        for link in self.links:
            self.assertNotEqual(link["from"], link["to"])

    def test_the_core_assembly_link_is_present(self):
        """Toulouse-Hamburg is the strongest inter-site signal this dataset can
        observe; losing it would gut the analysis."""
        pairs = {(link["from"], link["to"]) for link in self.links}
        self.assertIn(("toulouse", "hamburg-finkenwerder"), pairs)

    def test_military_link_is_annotated_as_not_commercial(self):
        to_seville = [link for link in self.links if link["to"] == "seville"]
        self.assertTrue(to_seville, "the Toulouse-Seville link should be listed")
        self.assertTrue(any("military" in link["meaning"].lower()
                            for link in to_seville),
                        "Seville link must warn it is not a commercial delivery")


if __name__ == "__main__":
    unittest.main()
