import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/reference"))
from extract_phils_fleetnews import first_flight_rows, summarise
from enrich_phils import match_first_flights


class FirstFlightTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        posts = json.loads((ROOT / "data/reference/phils/fleetnews.json").read_text())["posts"]
        cls.summary = summarise(posts)

    def find(self, date, msn):
        rows = [r for r in self.summary["first_flights"]
                if r["date"] == date and r["msn"] == msn]
        self.assertEqual(len(rows), 1, (date, msn, rows))
        return rows[0]

    def test_sites_and_multiple_clauses(self):
        for date, msn, site, reg, test_reg in [
            ("2026-10-02", "55487", "mirabel", "C-FPBQ", None),
            ("2026-10-08", "55496", "mobile", "C-GPQR", None),
            ("2026-12-02", "55518", "mobile", "C-GIXY", None),
            ("2026-12-09", "55474", "mirabel", "C-FHGK", None),
            ("2026-12-09", "13487", "toulouse", "C-GXEA", "F-WWSH"),
            ("2026-12-08", "13442", "mobile", "N14577", "F-WZLJ"),
            ("2026-09-09", "13460", "toulouse", None, "F-WWBU"),
        ]:
            with self.subTest(date=date, msn=msn):
                row = self.find(date, msn)
                self.assertEqual((row["site"], row["registration"], row["test_registration"]),
                                 (site, reg, test_reg))
                self.assertTrue(row["source_url"].startswith("https://philsairlinefleetnews.co.uk/"))

    def test_plural_clauses(self):
        for date, msn, reg, alias in [
            ("2026-09-28", "50086", "C-FOYA", None),
            ("2026-09-28", "55484", "C-FOYE", None),
            ("2026-10-16", "13265", "CC-DOB", "F-WZMF"),
            ("2026-10-16", "13392", "CC-DOD", "F-WZMY"),
            ("2026-12-01", "13657", "B-KKS", "F-WWSU"),
            ("2026-12-01", "13693", "B-KKT", "F-WWAL"),
        ]:
            row = self.find(date, msn)
            self.assertEqual((row["registration"], row["test_registration"]), (reg, alias))

    def test_match_and_abstention(self):
        registry = [
            {"icao": "a", "registration": "C-GPQR"},
            {"icao": "b", "registration": "D-AVZS"},
            {"icao": "c", "registration": "C-FHGK"},
            {"icao": "d", "registration": "F-WWSH"},
        ]
        out = match_first_flights(self.summary, registry)
        self.assertNotIn("a", out)  # reused test registration; different MSNs
        self.assertNotIn("b", out)  # Hamburg, not the Mirabel aircraft
        self.assertEqual(out["c"]["site"], "mirabel")
        self.assertEqual(out["d"]["site"], "toulouse")
        self.assertEqual(out["d"]["matched_on"], "F-WWSH")
        ambiguous = registry + [{"icao": "e", "registration": "C-FHGK"}]
        out = match_first_flights(self.summary, ambiguous)
        self.assertNotIn("c", out)
        self.assertNotIn("e", out)

    def test_legacy_rows_fail_closed(self):
        legacy = {"first_flights": [{"date": "2026-12-09", "site": "toulouse",
                   "registration": "C-FHGK", "text": "old paragraph as D-AVZS"}]}
        self.assertEqual(match_first_flights(legacy, [{"icao": "b", "registration": "D-AVZS"}]), {})

    def test_committed_summary_reproducible(self):
        checked_in = json.loads((ROOT / "data/reference/phils/deliveries.json").read_text())
        generated = dict(self.summary)
        generated.pop("generated_at", None)
        checked_in.pop("generated_at", None)
        self.assertEqual(generated, checked_in)

    def test_export_retains_provenance(self):
        sys.path.insert(0, str(ROOT / "scripts/processing"))
        from export_site_data import build_aircraft_directory
        registry = [{"icao": "c", "registration": "C-FHGK"}]
        out = match_first_flights(self.summary, registry)
        record = build_aircraft_directory(registry, out)["aircraft"][0]["first_flight"]
        self.assertEqual(record["msn"], "55474")
        self.assertEqual(record["source_url"], self.find("2026-12-09", "55474")["source_url"])
        stale = {"c": {"date": "2026-12-09", "site": "toulouse", "source": "legacy"}}
        self.assertNotIn("first_flight", build_aircraft_directory(registry, stale)["aircraft"][0])

    def test_plural_does_not_inherit_earlier_ferry_subject(self):
        post = {"date": "2026-01-01", "url": "https://example.test/article"}
        entry = {"text": "Airline ferried A320 N123AA (12345) from XFW to BFM "
                         "and A220 C-FOYA (50086) and A220 C-FOYE (55484) "
                         "made their first flights at Mirabel (YMX)."}
        self.assertEqual([r["msn"] for r in first_flight_rows(post, entry)],
                         ["50086", "55484"])
