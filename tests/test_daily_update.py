"""Offline regression tests for the actual daily-update entry point."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class TestDailyUpdate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.scripts = self.root / "scripts"
        self.scripts.mkdir()
        (self.scripts / "adsblol").mkdir()
        (self.root / "bin").mkdir()
        (self.root / "data/derived/daily").mkdir(parents=True)
        shutil.copy2(ROOT / "scripts/daily_update.sh", self.scripts)
        shutil.copy2(ROOT / "scripts/adsblol/discover_releases.py",
                     self.scripts / "adsblol/discover_impl.py")
        # Run real discovery and cache handling, stubbing only GitHub I/O.
        (self.scripts / "adsblol/discover_releases.py").write_text("""
import json
import os
from urllib.error import HTTPError

import discover_impl


def fetch(url, token):
    with open(os.environ["FEED"], encoding="utf-8") as fixture:
        releases = json.load(fixture)
    year = url.split("globe_history_", 1)[1][:4]
    if year not in releases:
        raise HTTPError(url, 404, "Not Found", {}, None)
    return json.dumps(releases[year]).encode(), ""


discover_impl._https_get = fetch
discover_impl._gh_token = lambda: None
raise SystemExit(discover_impl.main())
""")
        self.executable("bin/date", """#!/bin/bash
if [[ "$*" == "-u +%F" ]]; then echo "$TODAY"; else /usr/bin/date "$@"; fi
""")
        self.executable("bin/make", '#!/bin/bash\necho "$*" >>"$MAKE_CALLS"\n')
        self.executable("bin/pgrep", '#!/bin/bash\nexit "${PGREP_EXIT:-1}"\n')
        self.executable("scripts/backfill.sh", """#!/bin/bash
set -eu
[ "$1" = "$2" ]
echo "$1" >>"$BACKFILLED"
touch "data/derived/daily/$1.parquet"
""")
        self.env = {
            **os.environ,
            "PATH": f"{self.root / 'bin'}:{os.environ['PATH']}",
            "PYTHON": sys.executable,
            "PUBLISH_RELEASE": "0",
            "WEEKLY_ARCHIVES": "0",
            "FEED": str(self.root / "feed.json"),
            "BACKFILLED": str(self.root / "backfilled"),
            "MAKE_CALLS": str(self.root / "make-calls"),
        }
        (self.root / "data/derived/daily/2026-12-30.parquet").touch()

    def executable(self, name, content):
        path = self.root / name
        path.write_text(content)
        path.chmod(0o755)

    @staticmethod
    def release(day, pod="prod"):
        return {
            "tag_name": f"v{day.replace('-', '.')}-planes-readsb-{pod}-0",
            "assets": [],
        }

    def feed(self, **releases):
        Path(self.env["FEED"]).write_text(json.dumps(releases))

    def run_update(self, today, *args, expected=0, **env):
        run = subprocess.run(
            [str(self.scripts / "daily_update.sh"), *args],
            env={**self.env, "TODAY": today, **env}, cwd=self.root,
            capture_output=True, text=True, timeout=15,
        )
        log = (self.root / "data/manifests/daily-update.log").read_text()
        self.assertEqual(run.returncode, expected, run.stderr + log)
        return run.stdout, log

    def test_rollover_refreshes_cached_december_and_ingests_exact_prod_days(self):
        self.feed(**{"2026": [self.release("2026-12-30")]})
        self.run_update("2026-12-31", "--dry-run")
        self.feed(**{
            "2026": [self.release("2026-12-30"), self.release("2026-12-31")],
            "2027": [self.release("2027-01-01"), self.release("2027-01-02", "staging"),
                     self.release("2027-01-03")],
        })
        stdout, _ = self.run_update("2027-01-05", "--dry-run")
        self.assertIn("3 missing prod day(s): 2026-12-31 2027-01-01 2027-01-03", stdout)
        self.assertFalse(Path(self.env["BACKFILLED"]).exists())
        self.assertFalse(Path(self.env["MAKE_CALLS"]).exists())

        self.run_update("2027-01-05")
        self.assertEqual(Path(self.env["BACKFILLED"]).read_text().splitlines(),
                         ["2026-12-31", "2027-01-01", "2027-01-03"])
        self.assertEqual(Path(self.env["MAKE_CALLS"]).read_text().splitlines(),
                         ["tiers", "validate"])
        stdout, _ = self.run_update("2027-01-05", "--dry-run")
        self.assertIn("no missing prod days in 2026 2027", stdout)

    def test_fleet_queue_runs_even_when_published_site_exists(self):
        self.feed(**{"2026": [self.release("2026-12-30")]})
        processing = self.scripts / "processing"
        processing.mkdir()
        (processing / "fleet_sync.py").write_text("""
import sys
from pathlib import Path
Path('fleet-call').write_text(' '.join(sys.argv[1:]))
sys.exit(1 if '--apply' in sys.argv else 0)
""")
        self.run_update("2026-12-31", "--dry-run")
        self.assertEqual((self.root / "fleet-call").read_text(), "--daily")
        self.run_update("2026-12-31", expected=1)
        self.assertEqual((self.root / "fleet-call").read_text(), "--daily --apply")
        self.run_update("2026-12-31", expected=1, DAILY_WORKERS="2")
        self.assertEqual((self.root / "fleet-call").read_text(), "--daily --apply --workers 2")
        self.assertFalse(Path(self.env["MAKE_CALLS"]).exists())

    def test_weekly_mode_fails_closed_and_selects_public(self):
        self.feed(**{"2026": [self.release("2026-12-30")]})
        self.executable("scripts/publish_release.sh",
                        '#!/bin/bash\necho "$SRC_BUILD" > published\n')
        self.run_update("2026-12-31", expected=1,
                        WEEKLY_ARCHIVES="1", PUBLISH_RELEASE="1")
        self.assertFalse((self.root / "published").exists())
        (self.scripts / "weekly_archives.py").write_text("pass")
        self.run_update("2026-12-31",
                        WEEKLY_ARCHIVES="1", PUBLISH_RELEASE="1")
        self.assertEqual((self.root / "published").read_text().strip(),
                         str(self.root / "dist/public"))

    def test_pending_january_does_not_block_late_december(self):
        self.feed(**{"2026": [self.release("2026-12-31")]})
        stdout, log = self.run_update("2027-01-02", "--dry-run")
        self.assertIn("1 missing prod day(s): 2026-12-31", stdout)
        self.assertIn("not available yet; no inventory written", log)
        self.assertFalse((self.root / "data/manifests/release_inventory-2027.json").exists())
        self.run_update("2027-01-15", "--dry-run", expected=1)

    def test_missing_repository_does_not_overwrite_existing_inventory(self):
        self.feed(**{"2026": [], "2027": [self.release("2027-01-01")]})
        self.run_update("2027-01-02", "--dry-run")
        inventory = self.root / "data/manifests/release_inventory-2027.json"
        previous = inventory.read_bytes()
        self.feed(**{"2026": []})
        self.run_update("2027-01-03", "--dry-run", expected=1)
        self.assertEqual(inventory.read_bytes(), previous)

    def test_busy_ingest_refuses_to_mutate_on_rollover(self):
        self.feed(**{"2026": [], "2027": [self.release("2027-01-01")]})
        stdout, _ = self.run_update("2027-01-02", expected=3, PGREP_EXIT="0")
        self.assertIn("refusing to race", stdout)
        self.assertFalse(Path(self.env["BACKFILLED"]).exists())
        self.assertFalse(Path(self.env["MAKE_CALLS"]).exists())


if __name__ == "__main__":
    unittest.main()
