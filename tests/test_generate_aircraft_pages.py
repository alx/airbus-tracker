"""Unit tests for scripts/processing/generate_aircraft_pages.py pure helpers.

Run with: make test   (or  python3 -m unittest discover -s tests -v)
The generator module is loaded by file path (it lives outside the package path).
"""
import importlib.util
import sys
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_PROCESSING = _ROOT / "scripts" / "processing"
# generate_aircraft_pages imports sibling modules (siteconfig) by bare name,
# so the processing dir must be importable before we load it by file path.
if str(_PROCESSING) not in sys.path:
    sys.path.insert(0, str(_PROCESSING))


def _load(name):
    spec = importlib.util.spec_from_file_location(
        name, _ROOT / "scripts" / "processing" / (name + ".py")
    )
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load processing module: {name}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_ga = _load("generate_aircraft_pages")
compact_events = _ga.compact_events
_num = _ga._num
esc = _ga.esc


class TestNum(unittest.TestCase):
    def test_int(self):
        self.assertEqual(_num("123", int), 123)

    def test_float(self):
        self.assertAlmostEqual(_num("1.5", float), 1.5)

    def test_whitespace_stripped(self):
        self.assertEqual(_num("  42  ", int), 42)

    def test_invalid_returns_none(self):
        self.assertIsNone(_num("abc", int))
        self.assertIsNone(_num(None, int))
        self.assertIsNone(_num("", float))


class TestCompactEvents(unittest.TestCase):
    def test_basic(self):
        rows = [{
            "date": "2026-12-08",
            "event_type": "test_flight_candidate",
            "callsign": "AIB819",
            "points": "1500",
            "min_dist_km": "0.14",
        }]
        out = compact_events(rows)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["date"], "2026-12-08")
        self.assertEqual(out[0]["type"], "test_flight_candidate")
        self.assertEqual(out[0]["callsign"], "AIB819")
        self.assertEqual(out[0]["points"], 1500)
        self.assertAlmostEqual(out[0]["min_dist_km"], 0.14)

    def test_missing_numeric_defaults(self):
        rows = [{"date": "2026-12-08", "event_type": "x",
                 "callsign": "", "points": "", "min_dist_km": ""}]
        out = compact_events(rows)
        self.assertEqual(out[0]["points"], 0)
        self.assertIsNone(out[0]["min_dist_km"])


class TestEsc(unittest.TestCase):
    def test_escapes_specials(self):
        self.assertEqual(esc("<b>&</b>"), "&lt;b&gt;&amp;&lt;/b&gt;")

    def test_plain_unchanged(self):
        self.assertEqual(esc("F-WZNZ"), "F-WZNZ")


class TestTemplateMetadata(unittest.TestCase):
    """The page template must carry absolute canonical/social metadata.

    These pages are generated, not Hugo content, so nothing else adds this.
    9k+ pages shipped with no canonical or OG tags, leaving them effectively
    unindexable; this guards against losing the metadata again.
    """

    def test_has_canonical_placeholder(self):
        self.assertIn("__CANONICAL__", _ga.SHELL)
        self.assertIn('rel="canonical"', _ga.SHELL)

    def test_has_description_and_og(self):
        self.assertIn("__DESC__", _ga.SHELL)
        for tag in ('property="og:url"', 'property="og:image"',
                    'property="og:title"', 'name="robots"'):
            self.assertIn(tag, _ga.SHELL)

    def test_site_url_is_absolute_and_trimmed(self):
        self.assertTrue(_ga.SITE_URL.startswith("http"))
        self.assertFalse(_ga.SITE_URL.endswith("/"))

    def test_placeholders_are_all_substituted(self):
        # A placeholder left unreplaced would leak '__DESC__' into the page.
        import inspect
        src = inspect.getsource(_ga.main)
        for token in ("__TITLE__", "__DESC__", "__CANONICAL__",
                      "__HEX__", "__DATA__"):
            self.assertIn(f'.replace("{token}"', src,
                          f"{token} is never substituted")


class TestNewsletterForm(unittest.TestCase):
    """Offline structural checks for the daily-digest signup form (trk-66s).

    The form POSTs to Formspree. These verify its contract offline — so a
    template edit cannot silently drop the email field, the spam honeypot,
    the routing fields, or the unsubscribe/provenance note. No network call,
    no live submission. See docs/newsletter-test-plan.md for what can only be
    verified against a live Formspree endpoint.
    """

    def test_posts_to_formspree_over_post(self):
        self.assertIn('action="https://formspree.io/f/xjyrwwdg"', _ga.SHELL)
        self.assertIn('method="POST"', _ga.SHELL)

    def test_email_field_is_typed_and_required(self):
        # `required` must sit on the same input as name="email".
        self.assertRegex(_ga.SHELL, r'name="email"[^>]*required')
        self.assertIn('type="email"', _ga.SHELL)

    def test_honeypot_present_and_hidden_from_users(self):
        # _gotcha must exist AND be hidden, or spam control silently breaks.
        self.assertIn('name="_gotcha"', _ga.SHELL)
        self.assertRegex(_ga.SHELL, r'name="_gotcha"[^>]*aria-hidden="true"')
        self.assertRegex(_ga.SHELL, r'name="_gotcha"[^>]*tabindex="-1"')

    def test_hidden_routing_fields_present(self):
        self.assertRegex(_ga.SHELL, r'type="hidden"[^>]*name="_subject"')
        self.assertRegex(_ga.SHELL, r'type="hidden"[^>]*name="source"')

    def test_consent_and_unsubscribe_note_present(self):
        # Consent is conveyed by the note (the current form has no checkbox);
        # it must state the unsubscribe path and the ADS-B provenance.
        self.assertIn("Unsubscribe", _ga.SHELL)
        self.assertIn("ADS-B-derived", _ga.SHELL)


if __name__ == "__main__":
    unittest.main()
