"""Offline checks for the callsign-collapse fix and identity overlay (trk-dcq).

The audit (airbus_validation) found A350F MSN701's maiden flight (2026-12-15)
missing from the candidate events. Root cause: the daily tier keeps only the
FIRST non-empty callsign of a day, so an aircraft that taxis under its
registration (FWCGO) and then flies under a test callsign (AIB01GO) loses the
test callsign before the classifier sees it.

These tests pin the two fixes, without touching live data:

* the registry unions callsigns from the point tier (and the optional daily
  ``callsigns`` column) -- a first-wins loss can no longer hide a test call;
* an external identity reference fills a MISSING registration/actype only,
  only inside its effective window, and only with a source + known_on.
  It never overwrites a value already present (registration reuse is human
  review, not a guess) and never broadens unknown-type / F-W registrations.

Run with: make test   (needs .venv: duckdb + polars)
"""
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

import polars as pl  # pyright: ignore[reportMissingImports]

_ROOT = Path(__file__).resolve().parents[1]
_PROCESSING = _ROOT / "scripts" / "processing"
if str(_PROCESSING) not in sys.path:
    sys.path.insert(0, str(_PROCESSING))


def _load(name):
    spec = importlib.util.spec_from_file_location(name, _PROCESSING / (name + ".py"))
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {name}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ca = _load("classify_aircraft")

# A timestamp inside the day; the effective-date window uses the date.
TS = 1797314889.19  # 2026-12-15


def _fact(icao, callsign, date):
    return {
        "date": date,
        "icao": icao,
        "registration": None,
        "actype": None,
        "callsign": callsign,
        "first_ts": TS,
        "last_ts": TS + 3600,
        "points": 100,
        "local_points": 100,
        "was_on_ground": True,
        "max_alt_ft": 100,
        "max_gs_kt": 10.0,
        "min_dist_km": 1.0,
        "new_leg_count": 0,
        "source_mask": 1,
    }


class IdentityOverlayWindow(unittest.TestCase):
    """The overlay is date-effective evidence, not a blanket classification."""

    def test_requires_source_and_known_on(self):
        # A missing file is not an error: the overlay is optional.
        self.assertEqual(ca.load_identity_overlay(
            Path("/nonexistent/identity.json")), [])
        # An entry without source / known_on is rejected outright.
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "identity.json"
            p.write_text('{"aircraft": [{"icao": "3977db", "actype": "A35K"}]}')
            with self.assertRaises(ValueError):
                ca.load_identity_overlay(p)

    def test_applies_inside_window_only(self):
        rec = {"icao": "3977db", "registration": None, "actype": None}
        entry = [{"icao": "3977db", "registration": "F-WCGO", "actype": "A35K",
                  "valid_from": "2026-12-01", "valid_to": "2026-12-31",
                  "known_on": "2026-12-15", "source": "fixture"}]
        ca._apply_identity_overlay(rec, entry, "2026-12-15", "2026-12-15")
        self.assertEqual(rec["registration"], "F-WCGO")
        self.assertEqual(rec["actype"], "A35K")

    def test_not_applied_outside_window(self):
        rec = {"icao": "3977db", "registration": None, "actype": None}
        entry = [{"icao": "3977db", "registration": "F-WCGO", "actype": "A35K",
                  "valid_from": "2026-12-01", "valid_to": "2026-12-31",
                  "known_on": "2026-12-15", "source": "fixture"}]
        ca._apply_identity_overlay(rec, entry, "2026-06-01", "2026-06-01")
        self.assertIsNone(rec["registration"])
        self.assertIsNone(rec["actype"])

    def test_never_overwrites_an_existing_identity(self):
        """A conflicting registration already present must not be replaced."""
        rec = {"icao": "3977db", "registration": "OTHER", "actype": "A20N"}
        entry = [{"icao": "3977db", "registration": "F-WCGO", "actype": "A35K",
                  "valid_from": "2026-12-01", "valid_to": "2026-12-31",
                  "known_on": "2026-12-15", "source": "fixture"}]
        ca._apply_identity_overlay(rec, entry, "2026-12-15", "2026-12-15")
        self.assertEqual(rec["registration"], "OTHER")
        self.assertEqual(rec["actype"], "A20N")


class CallsignUnion(unittest.TestCase):
    """The registry must see every callsign of the day, not just the first."""

    def test_first_wins_callsign_does_not_hide_the_point_callsign(self):
        with tempfile.TemporaryDirectory() as d:
            dd = Path(d)
            daily = pl.DataFrame([
                {"date": "2026-12-15", "icao": "3977db", "registration": None,
                 "actype": None, "callsign": "FWCGO", "first_ts": TS,
                 "last_ts": TS + 3600, "points": 100, "local_points": 100,
                 "was_on_ground": True, "max_alt_ft": 12175, "max_gs_kt": 1.0,
                 "min_dist_km": 0.1, "new_leg_count": 0, "source_mask": 1},
            ])
            # The point tier carries the later test callsign for the same day.
            points = pl.DataFrame([
                {"icao": "3977db", "callsign": "FWCGO", "ts_utc": TS,
                 "lat": 43.6, "lon": 1.3, "alt_ft": 10, "on_ground": True,
                 "gs_kt": 0.0, "track_deg": 0.0, "vrate_fpm": 0.0,
                 "new_leg": False, "stale": False, "source": "adsb_icao",
                 "dist_km": 1.0, "src_file": "f"},
                {"icao": "3977db", "callsign": "AIB01GO", "ts_utc": TS + 600,
                 "lat": 43.6, "lon": 1.3, "alt_ft": 5000, "on_ground": False,
                 "gs_kt": 200.0, "track_deg": 0.0, "vrate_fpm": 1000.0,
                 "new_leg": False, "stale": False, "source": "adsb_icao",
                 "dist_km": 1.0, "src_file": "f"},
            ])
            daily.write_parquet(dd / "2026-12-15.parquet")
            points.write_parquet(dd / "2026-12-15.points.parquet")

            import duckdb
            con = duckdb.connect()
            reg = ca.build_registry([dd / "2026-12-15.parquet"], con)
            self.assertEqual(len(reg), 1)
            self.assertIn("AIB01GO", reg[0]["callsigns"])
            self.assertIn("FWCGO", reg[0]["callsigns"])


if __name__ == "__main__":
    unittest.main()
