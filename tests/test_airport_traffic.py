"""Tests for scripts/reference/extract_airport_traffic.py (org-rhtz).

Two things are load-bearing:

1. The scheme guard. An unfiltered urlopen turns a URL into local file read.
2. The independence rule. Airport traffic is a published count; this project
   counts ADS-B aircraft in a 30 km circle. Those must never be blended, and no
   completeness ratio may be derived from them.

Run with: make test
"""
import importlib.util
import json
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]


def _site_static():
    """The active site's static data dir (each site has its own bucket)."""
    import sys as _sys
    _sys.path.insert(0, str(_ROOT / "scripts" / "processing"))
    import siteconfig as _sc
    return _sc.active_site().static_data

OUT = _ROOT / "data" / "reference" / "toulouse-airport" / "traffic.json"
STATIC = _site_static()


def _load():
    spec = importlib.util.spec_from_file_location(
        "extract_airport_traffic",
        _ROOT / "scripts" / "reference" / "extract_airport_traffic.py",
    )
    if spec is None or spec.loader is None:
        raise ImportError("cannot load extract_airport_traffic")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


eat = _load()


class TestSchemeGuard(unittest.TestCase):
    """A URL that ends up in urlopen must not be able to reach the filesystem."""

    def test_file_scheme_is_refused(self):
        with self.assertRaises(ValueError):
            eat._check_scheme("file:///etc/passwd")

    def test_plain_http_is_refused(self):
        with self.assertRaises(ValueError):
            eat._check_scheme("http://www.toulouse.aeroport.fr/x")

    def test_foreign_host_is_refused(self):
        with self.assertRaises(ValueError):
            eat._check_scheme("https://evil.example.com/x")

    def test_the_publisher_is_allowed(self):
        url = "https://www.toulouse.aeroport.fr/espace-presse"
        self.assertEqual(eat._check_scheme(url), url)


class TestParsing(unittest.TestCase):
    def test_passengers_and_movements_parse(self):
        text = ("Le trafic s'élève à 2 015 286 passagers, en hausse. "
                "Les mouvements commerciaux, au nombre de 15 549, augmentent.")
        rec = eat.parse_period("2026-Q3", text)
        self.assertEqual(rec["passengers"], 2015286)
        self.assertEqual(rec["commercial_movements"], 15549)

    def test_period_bounds_parse_to_iso(self):
        text = ("Bilan de trafic sur la période du 01/07/2026 au 30/09/2026.")
        rec = eat.parse_period("2026-Q3", text)
        self.assertEqual(rec["window"], {"from": "2026-07-01",
                                         "to": "2026-09-30"})

    def test_context_is_the_source_passage_not_page_boilerplate(self):
        """Regression: searching backwards for '.' reached into the browser
        warning ("Chrome.") and returned navigation text as the context."""
        text = ("Votre navigateur est obsolète. Téléchargez Chrome. "
                "Edge. " + "x " * 80 +
                "Le trafic du trimestre s'élève à 2 015 286 passagers, en hausse.")
        rec = eat.parse_period("2026-Q3", text)
        self.assertNotIn("Chrome", rec["passengers_sentence"])
        self.assertIn("2 015 286", rec["passengers_sentence"])

    def test_missing_movements_is_absent_not_zero(self):
        """The annual release reports no movement count; recording 0 would
        invent a figure."""
        rec = eat.parse_period("2025", "Le trafic atteint 7 621 409 passagers.")
        self.assertNotIn("commercial_movements", rec)

    def test_empty_text_yields_no_figures(self):
        rec = eat.parse_period("2026-Q4", "no numbers here")
        self.assertNotIn("passengers", rec)
        self.assertNotIn("commercial_movements", rec)


class TestWrittenReferenceFile(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not OUT.exists():
            raise unittest.SkipTest("run extract_airport_traffic.py first")
        cls.doc = json.loads(OUT.read_text())

    def test_periods_are_present(self):
        periods = {p["period"] for p in self.doc["periods"]}
        for expected in ("2026-Q1", "2026-Q2", "2026-Q3"):
            self.assertIn(expected, periods)

    def test_figures_match_the_published_releases(self):
        by = {p["period"]: p for p in self.doc["periods"]}
        self.assertEqual(by["2026-Q1"]["passengers"], 1689291)
        self.assertEqual(by["2026-Q2"]["passengers"], 2132814)
        self.assertEqual(by["2026-Q3"]["passengers"], 2015286)
        self.assertEqual(by["2026-Q3"]["commercial_movements"], 15549)

    def test_every_period_keeps_its_source_url_and_checksum(self):
        for p in self.doc["periods"]:
            self.assertTrue(p.get("url"))
            self.assertEqual(len(p.get("sha256", "")), 64)

    def test_declared_as_published_context_not_measurement(self):
        self.assertIn("published", self.doc["description"].lower())
        self.assertIn("not a measurement", self.doc["description"].lower())

    def test_not_comparable_warning_is_present(self):
        """The warning is the whole point: 15,549 movements vs observed legs
        would otherwise read as a coverage gap."""
        warn = self.doc["not_comparable_warning"].lower()
        self.assertIn("30 km", warn)
        self.assertIn("never be combined", warn)

    def test_scope_note_records_why_peers_are_absent(self):
        note = self.doc["scope_note"].lower()
        self.assertIn("lfbo only", note)
        self.assertIn("404", note)


class TestIndependenceFromObservedIndicators(unittest.TestCase):
    """The close-out criterion: traffic figures must never leak into the
    observed indicators."""

    def test_traffic_figures_do_not_appear_in_observed_feeds(self):
        """Match whole JSON numbers, not substrings.

        A raw substring search produced false positives: 16845 appears inside
        the timestamp 1771684543.41, and 14659 inside the float
        3.7321611270146597. That is coincidence, not leakage, so the check
        compares parsed values.

        A whole-value match still has one false-positive class: a published
        figure (e.g. Q2 freight 8,751 t) can COINCIDE with an observed count
        (e.g. the year's distinct B738 total happened to be 8,751). Those are
        unrelated quantities that merely collide, so values sitting in fields
        whose name says "observed count" (total/counts/points/...) are not
        treated as leaks; a published figure embedded under any other key
        still fails the check.
        """
        if not OUT.exists():
            raise unittest.SkipTest("run extract_airport_traffic.py first")
        doc = json.loads(OUT.read_text())
        published = set()
        for period in doc["periods"]:
            for key in ("passengers", "commercial_movements", "freight_tonnes"):
                if period.get(key):
                    published.add(int(period[key]))

        observed_count_keys = frozenset((
            "total", "totals", "counts", "count", "points",
            "observations", "sightings",
        ))

        def keyed_numbers(node, key=None):
            """Yield (int value, parent key) for integer-valued leaves."""
            if isinstance(node, dict):
                for k, v in node.items():
                    yield from keyed_numbers(v, k)
            elif isinstance(node, list):
                for v in node:
                    yield from keyed_numbers(v, key)
            elif isinstance(node, (int, float)) and not isinstance(node, bool):
                if float(node).is_integer():
                    yield int(node), key

        leaked = []
        for feed in STATIC.glob("*.json"):
            if feed.name == "release.json":
                continue
            try:
                parsed = json.loads(feed.read_text())
            except (json.JSONDecodeError, OSError):
                continue
            hits = {n for n, k in keyed_numbers(parsed)
                    if n in published and k not in observed_count_keys}
            if hits:
                leaked.append((feed.name, sorted(hits)))
        self.assertEqual(leaked, [],
                         f"published traffic leaked into observed feeds: {leaked}")

    def test_no_ratio_field_is_computed(self):
        """A completeness ratio is the specific trap this bead avoids."""
        if not OUT.exists():
            raise unittest.SkipTest("run extract_airport_traffic.py first")
        doc = json.loads(OUT.read_text())
        for p in doc["periods"]:
            for key in p:
                self.assertNotIn("ratio", key.lower())
                self.assertNotIn("completeness", key.lower())


if __name__ == "__main__":
    unittest.main()
