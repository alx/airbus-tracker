"""Render the production template even when reconciliation withholds a window."""
import json
import shutil
import subprocess
import tempfile
import unittest
from datetime import date
from pathlib import Path

from scripts.programmes import DAY, analyse, span

SITE = Path(__file__).resolve().parents[1] / "site"


@unittest.skipUnless(shutil.which("hugo"), "Hugo is required to exercise the page template")
class ProgrammeRenderTests(unittest.TestCase):
    def test_incomplete_latest_window(self):
        end = date(2026, 12, 1)
        totals = dict.fromkeys(span(end - 55 * DAY, 56), 0)
        totals[end] = 1  # Daily count has no matching event.
        report = analyse(totals, {})
        self.assertIsNone(report["panels"][0]["current"])
        with tempfile.TemporaryDirectory() as root:
            site = Path(root)
            for path in ("layouts/_default/programmes.html", "content/programmes.md",
                         "assets/css/programmes.css"):
                (site / path).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(SITE / path, site / path)
            (site / "layouts/_default/baseof.html").write_text('{{ block "main" . }}{{ end }}')
            (site / "hugo.toml").write_text('baseURL = "https://example.org/"')
            (site / "data").mkdir()
            (site / "data/programmes.json").write_text(json.dumps(report))
            run = subprocess.run(["hugo"], cwd=site, capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            page = (site / "public/programmes/index.html").read_text()
            self.assertIn("Incomplete window", page)
            self.assertIn("55/56 days", page)
            self.assertNotIn("<no value>", page)
