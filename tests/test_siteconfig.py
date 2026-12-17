"""Tests for config/sites.yaml and scripts/processing/siteconfig.py.

The point of this module is that adding an airport is a config edit, not a code
fork. Two properties matter most:

1. Toulouse's resolved paths are EXACTLY what they were before the refactor.
   If data_dir drifts, the pipeline silently reads or writes the wrong tree.
2. A second site's data root is distinct, so two sites cannot overwrite each
   other's derived data.

Run with: make test
"""
import importlib.util
import sys
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_PROCESSING = _ROOT / "scripts" / "processing"
if str(_PROCESSING) not in sys.path:
    sys.path.insert(0, str(_PROCESSING))


def _load():
    spec = importlib.util.spec_from_file_location(
        "siteconfig", _PROCESSING / "siteconfig.py")
    if spec is None or spec.loader is None:
        raise ImportError("cannot load siteconfig")
    module = importlib.util.module_from_spec(spec)
    sys.modules["siteconfig"] = module
    spec.loader.exec_module(module)
    return module


sc = _load()


class TestSiteConfig(unittest.TestCase):
    def test_toulouse_is_the_default(self):
        self.assertEqual(sc.active_site_id(), "toulouse")

    def test_all_sites_are_declared(self):
        """The A220 is assembled at exactly two sites; both must be tracked."""
        ids = sc.site_ids()
        for expected in ("toulouse", "mirabel", "mobile"):
            self.assertIn(expected, ids)

    def test_toulouse_paths_are_unchanged(self):
        """The refactor must be a no-op for Toulouse: same data tree as before."""
        t = sc.load_site("toulouse")
        self.assertEqual(t.derived, _ROOT / "data" / "derived")
        self.assertEqual(t.daily, _ROOT / "data" / "derived" / "daily")
        self.assertEqual(t.manifests, _ROOT / "data" / "manifests")

    def test_every_site_has_its_own_tree(self):
        """Sites must not share a derived tree or they overwrite each other."""
        trees = [sc.load_site(s).data_dir for s in sc.site_ids()]
        self.assertEqual(len(trees), len(set(trees)),
                         "two sites share a data_dir")

    def test_each_site_registers_its_own_timezone(self):
        """User requirement: every location registers its own UTC zone."""
        t = sc.load_site("toulouse")
        m = sc.load_site("mirabel")
        mo = sc.load_site("mobile")
        self.assertEqual(t.timezone, "Europe/Paris")
        self.assertEqual(m.timezone, "America/Toronto")
        self.assertEqual(mo.timezone, "America/Chicago")
        self.assertEqual(len({t.timezone, m.timezone, mo.timezone}), 3)
        # offsets are recorded for labelling local times
        for site in (t, m, sc.load_site("mobile")):
            self.assertRegex(site.utc_offset_standard, r"^[+-]\d{2}:\d{2}$")
            self.assertRegex(site.utc_offset_dst, r"^[+-]\d{2}:\d{2}$")

    def test_iana_name_resolves(self):
        for sid in sc.site_ids():
            site = sc.load_site(sid)
            self.assertIsNotNone(site.tz)  # ZoneInfo raises if unknown

    def test_unknown_site_lists_the_known_ones(self):
        with self.assertRaises(KeyError) as ctx:
            sc.load_site("atlantis")
        self.assertIn("toulouse", str(ctx.exception))

    def test_site_carries_the_observation_circle(self):
        t = sc.load_site("toulouse")
        self.assertEqual(t.icao, "LFBO")
        self.assertAlmostEqual(t.lat, 43.6291, places=3)
        self.assertAlmostEqual(t.lon, 1.3638, places=3)
        self.assertEqual(t.radius_km, 30.0)

    def test_site_env_var_selects_the_site(self):
        """SITE=mirabel must switch the active site, so one pipeline serves both."""
        import os
        old = os.environ.get("SITE")
        try:
            os.environ["SITE"] = "mirabel"
            sc.active_site.cache_clear()
            self.assertEqual(sc.active_site().icao, "CYMX")
        finally:
            if old is None:
                os.environ.pop("SITE", None)
            else:
                os.environ["SITE"] = old
            sc.active_site.cache_clear()

    def test_numeric_fields_are_validated_with_context(self):
        """A malformed config must say WHICH site and field is wrong."""
        with self.assertRaises(ValueError) as ctx:
            sc._num({"lat": "nope"}, "lat", "toulouse")
        msg = str(ctx.exception)
        self.assertIn("toulouse", msg)
        self.assertIn("lat", msg)


if __name__ == "__main__":
    unittest.main()
