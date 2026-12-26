from datetime import date
import unittest

import polars as pl

from scripts.processing.assembly import AIRPORTS, audit, programmes, snapshot
from scripts.processing.siteconfig import load_site, site_ids


class AssemblyTest(unittest.TestCase):
    def test_existing_centres_and_families(self):
        for sid in site_ids():
            site = load_site(sid)
            entry = AIRPORTS[site.icao]
            self.assertEqual((entry["lat"], entry["lon"]), (site.lat, site.lon))
        for site in AIRPORTS.values():
            self.assertTrue(programmes(site))
        self.assertIn("B38M", programmes(AIRPORTS["KPAE"]))
        self.assertIn("B38M", programmes(AIRPORTS["KRNT"]))
        self.assertNotIn("B38M", programmes(AIRPORTS["KPAE"], date(2026, 11, 30)))
        self.assertNotIn("KBFI", AIRPORTS)

    def test_freshness_source_distance_and_elevation(self):
        obj = dict(type="adsb_icao", seen_pos=1, dst=1, alt_baro="ground")
        data = dict(now=1000, msg="No error", ac=[
            obj, dict(obj, dst=4), dict(obj, seen_pos=56), dict(obj, type="mlat"),
            dict(obj, t="TWR"), dict(obj, alt_baro=3100), dict(obj, alt_baro=4900)])
        row = snapshot(AIRPORTS["SBSJ"], data)
        self.assertEqual((row["ground"], row["low"]), (1, 1))
        with self.assertRaises(ValueError):
            snapshot(AIRPORTS["SBSJ"], {"msg": "error"})

    def test_shared_field_excludes_stale_distant_arrivals_and_long_gaps(self):
        ground = dict(icao="a", ts_utc=1, actype="AT76", dist_km=1, on_ground=True,
                      source="adsb_icao", stale=False, alt_ft=None, gs_kt=20, vrate_fpm=0)
        climb = dict(ground, ts_utc=30, on_ground=False, alt_ft=900, gs_kt=140, vrate_fpm=700)
        rows = [ground, climb, dict(climb, ts_utc=35)]
        for addr, change in [("b", dict(actype="A359")), ("c", dict(stale=True)),
                             ("d", dict(ts_utc=130)), ("e", dict(vrate_fpm=-500)),
                             ("f", dict(source="mlat")), ("g", dict(actype="B738"))]:
            rows.extend([dict(ground, icao=addr), dict(climb, icao=addr, **change)])
        rows.extend([dict(ground, icao="h", dist_km=8), dict(climb, icao="h")])
        result = audit(AIRPORTS["LFBO"], pl.DataFrame(rows[::-1]))
        self.assertEqual(result["departures"], 3)
        self.assertEqual([x["manufacturer"] for x in result["type_matches"]], ["ATR", "Airbus"])

    def test_expansion(self):
        from scripts.processing.assembly import selection
        phases = [selection(str(i), None) for i in range(1, 7)]
        self.assertEqual(phases[0], {"LFBO": "ATR"})
        self.assertEqual(set(phases[-1]), {"UIIR", "UHKD", "UWKG"})
        for phase in phases:
            for code, maker in phase.items():
                self.assertIn(maker, AIRPORTS[code]["lines"])
