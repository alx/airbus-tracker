import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/processing"))
from delivery_conversion import conversion


def first(msn="12345", reg="D-ABCD", test="F-WWAA", d="2026-09-10", site="toulouse", typ="A321-251NX"):
    return {"date": d, "site": site, "registration": reg, "msn": msn,
            "text": f"Airline (AAA) {typ} {reg} ({msn}) made its first flight at Toulouse (TLS) as {test}."}


def delivery(msn="12345", reg="D-ABCD", d="2026-09-24", site="toulouse", typ="A321-251NX"):
    return {"date": d, "site": site, "registration": reg, "msn": msn,
            "to": "FRA", "text": f"Airline (AAA) {typ} {reg} ({msn}) TLS to FRA"}


def case(icao="abc123", reg="F-WWAA", d="2026-09-10", typ="A21N", **extra):
    return {"icao": icao, "first": d, "registration": reg, "actype": typ, **extra}


def ref(firsts=None, deliveries=None):
    return {"coverage": {"from": "2026-09-01", "to": "2026-12-12"},
            "first_flights": [first()] if firsts is None else firsts,
            "deliveries": [delivery()] if deliveries is None else deliveries}


class TestDeliveryConversion(unittest.TestCase):
    def run_report(self, cases, reference=None, as_of="2026-12-22"):
        return conversion(cases, ref() if reference is None else reference, as_of, "toulouse")

    def test_exact_msn_chain_and_denominator(self):
        r = self.run_report([case(), case("other", "F-WWBB")])
        self.assertEqual((r["candidates"], r["identity_matched"], r["reported_deliveries"], r["unmatched"]), (2, 1, 1, 1))
        self.assertEqual(r["median_days"], 14)
        self.assertEqual(r["windows"][0], {"days": 14, "eligible": 2, "reported": 1, "share_pct": 50.0})
        self.assertEqual(r["matches"][0]["msn"], "12345")
        self.assertEqual(r["programmes"][0]["reported_deliveries"], 1)
        self.assertEqual(r["weeks"][0]["week_start"], "2026-09-07")

    def test_cutoff_and_maturity(self):
        r = self.run_report([case()], as_of="2026-09-20")
        self.assertEqual(r["coverage"]["to"], "2026-09-20")
        self.assertEqual(r["identity_matched"], 1)
        self.assertEqual(r["reported_deliveries"], 0)
        self.assertIsNone(r["windows"][0]["share_pct"])
        self.assertNotIn("2026-09-24", str(r))

    def test_stale_reference_and_recent_case(self):
        r = self.run_report([case(d="2026-12-11"), case("future", d="2026-12-13")])
        self.assertEqual(r["candidates"], 1)
        self.assertEqual(r["windows"][1]["eligible"], 0)
        self.assertIsNone(r["windows"][1]["share_pct"])

    def test_reused_registration_and_type_collision(self):
        r = self.run_report([case(d="2026-09-11"), case("other", typ="A359")])
        self.assertEqual(r["identity_matched"], 0)
        self.assertEqual(r["reported_deliveries"], 0)

    def test_conflicts_and_duplicate_cases(self):
        r = self.run_report([case(), case("other")])
        self.assertEqual(r["identity_matched"], 0)
        r = self.run_report([case()], ref([first(), first(msn="12346")]))
        self.assertEqual(r["identity_matched"], 0)
        r = self.run_report([case()], ref(deliveries=[delivery(), delivery(d="2026-09-25")]))
        self.assertEqual(r["reported_deliveries"], 0)

    def test_duplicate_reports_deduplicated(self):
        r = self.run_report([case()], ref([first(), first()], [delivery(), delivery()]))
        self.assertEqual(r["reported_deliveries"], 1)

    def test_registration_mismatch_and_wrong_site(self):
        for report in [delivery(reg="D-XXXX"), delivery(site="mobile"),
                       delivery(d="2026-09-01"), delivery(typ="A350-941")]:
            with self.subTest(report=report):
                self.assertEqual(self.run_report([case()], ref(deliveries=[report]))["reported_deliveries"], 0)

    def test_exclude_non_supported_and_development(self):
        r = self.run_report([case(typ="A388"), case("dev", role="development")])
        self.assertEqual(r["candidates"], 0)
        self.assertFalse(self.run_report([case()], {})["available"])

    def test_only_mature_deliveries_enter_window_numerator(self):
        r = self.run_report([case()], as_of="2026-10-01")
        self.assertEqual(r["windows"][0]["reported"], 1)
        self.assertEqual(r["windows"][1]["reported"], 0)
        self.assertEqual(r["windows"][1]["eligible"], 0)
        self.assertIsNone(r["windows"][1]["share_pct"])
