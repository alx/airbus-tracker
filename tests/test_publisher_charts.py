"""Reproduce the external publisher's chart build, not only hosted Pages."""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://www.girard-davila.net/toulouse-airbus-monitoring/"


def run(*args, cwd=ROOT):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True,
                          text=True, timeout=30).stdout


@unittest.skipUnless(shutil.which("make"), "make required")
class PublisherChartTests(unittest.TestCase):
    def test_tier_exports_generate_brief_before_hugo(self):
        """Per tier: export, then the brief, then the site build, then the portal.

        The plan now has TWO hugo builds per tier (the site, then the portal),
        so split by tier rather than by --destination.
        """
        plan = run("make", "-n", "tiers", f"PY={sys.executable}")
        # Each tier now loops over every configured site, so split the plan at
        # the first export of each tier rather than by --destination.
        pub = plan.index("scripts/processing/export_site_data.py --tier public")
        sub = plan.index("scripts/processing/export_site_data.py --tier subscriber")
        for tier, chunk in (("public", plan[pub:sub]), ("subscriber", plan[sub:])):
            export = chunk.index(f"export_site_data.py --tier {tier}")
            brief = chunk.index('scripts/economic_brief.py "site"')
            hugo = chunk.index("hugo --gc --minify")
            portal = chunk.index("portal-params.toml")
            self.assertLess(export, brief)
            self.assertLess(brief, hugo)
            self.assertLess(hugo, portal)

    @unittest.skipUnless(shutil.which("hugo"), "Hugo required")
    def test_custom_domain_homepage_and_reports_from_each_tiers_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp) / "site"
            shutil.copytree(ROOT / "site", site, ignore=shutil.ignore_patterns(
                "public", "resources", ".hugo_build.lock"))
            static = site / "static/data"
            (static / "downloads").mkdir(parents=True, exist_ok=True)
            dates = [str(date(2026, 9, 1) + timedelta(days=i)) for i in range(98)]
            for tier, n in (("public", 91), ("subscriber", 98)):
                with self.subTest(tier=tier):
                    counts = [2] * 91 + [3] * 7
                    daily = dict(dates=dates[:n], test_flight_candidates=counts[:n],
                                 beluga_movements=[1] * n, unique_aircraft=[4] * n)
                    (static / "daily.json").write_text(json.dumps(daily))
                    header = "date,icao,actype,event_type\n"
                    events = "".join(
                        f"{d},abc00{i},A20N,test_flight_candidate\n"
                        for d, count in zip(dates[:n], counts) for i in range(count)
                    )
                    (static / "downloads/events.csv").write_text(header + events)
                    run("make", "economic-brief", f"PY={sys.executable}", f"SITE_DIR={site}")
                    dest = Path(tmp) / tier
                    run("hugo", "--minify", "--baseURL", BASE, "--destination", str(dest),
                        cwd=site)
                    home = (dest / "index.html").read_text()
                    briefing = (dest / "briefing/index.html").read_text()
                    self.assertEqual(home.count("title=\"Week ending "), 26)
                    self.assertIn(f"<strong>{sum(counts[n-7:n])}</strong>", home)
                    self.assertIn("id=activity-chart", briefing)
                    self.assertIn("/toulouse-airbus-monitoring/vendor/chart.umd.min.js",
                                  briefing)
                    report = json.loads((dest / "data/economic-brief.json").read_text())
                    programmes = json.loads((dest / "data/programmes.json").read_text())
                    self.assertEqual(report["as_of"], dates[n-1])
                    self.assertEqual(programmes["through"], dates[n-1])
                    if tier == "public":
                        for path in ("index.html", "briefing/index.html",
                                     "data/economic-brief.json", "data/programmes.json",
                                     "data/economic-history.csv", "data/programme-weeks.csv"):
                            rendered = (dest / path).read_text()
                            for withheld in dates[n:]:
                                self.assertNotIn(withheld, rendered)
