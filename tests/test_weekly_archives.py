import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from zipfile import ZipFile

from scripts.weekly_archives import build, DAY, TEST, AREA, BELUGA


class Weekly(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.today = date(2026, 12, 28)
        self.public = self.root / "dist/public/toulouse/weekly"
        self.paid = self.root / "dist/weekly-private/toulouse"
        for tier, size in (("public", 35), ("subscriber", 42)):
            p = self.root / "dist" / tier / "toulouse/data"
            p.mkdir(parents=True)
            data = dict(meta={"tier": tier}, dates=[
                (date(2026, 11, 16) + DAY*i).isoformat() for i in range(size)],
                private_notes=["secret"]*size)
            for k, n in [(TEST, 2), (AREA, 100), (BELUGA, 0)]:
                data[k] = [n]*size
            (p / "daily.json").write_text(json.dumps(data))

    def edit(self, fn):
        path = self.public.parent / "data/daily.json"
        data = json.loads(path.read_text())
        fn(data)
        path.write_text(json.dumps(data))

    def test_calendar_boundary_and_payload(self):
        build(self.root, self.today)
        def latest(folder):
            return json.loads((folder / "index.json").read_text())["weeks"][0]
        self.assertEqual(latest(self.public)["monday"], "2026-12-14")
        self.assertEqual(latest(self.paid)["monday"], "2026-12-21")
        with ZipFile(self.public / latest(self.public)["file"]) as z:
            self.assertEqual(set(z.namelist()), {"daily.csv", "summary.json", "LICENSE.txt"})
            self.assertEqual(len(z.read("daily.csv").splitlines()), 8)
            self.assertEqual(json.loads(z.read("summary.json"))["public_from"], "2026-12-28")
            for name in z.namelist():
                self.assertNotIn(b"secret", z.read(name))
        with ZipFile(self.paid / latest(self.paid)["file"]) as z:
            signals = json.loads(z.read("signals.json"))
            self.assertEqual(signals["metrics"][TEST]["prior_four_week_mean"], 14)
            self.assertIsNone(signals["metrics"][BELUGA]["change_pct"])
            self.assertEqual(signals["tests_per_1000_area_days"], 20)
        before = latest(self.public)
        build(self.root, self.today)
        self.assertEqual(before, latest(self.public))

    def test_missing_and_rollover(self):
        self.edit(lambda d: d[TEST].__setitem__(31, None))
        build(self.root, date(2027, 1, 4))
        index = json.loads((self.public / "index.json").read_text())
        self.assertEqual(index["incomplete_week_starts"], ["2026-12-14", "2026-12-21"])
        self.assertFalse((self.public / "toulouse-2026-12-14.zip").exists())

    def test_cutoff_day_rejected_before_public_write(self):
        self.edit(lambda d: d["dates"].__setitem__(-1, "2026-12-21"))
        with self.assertRaises(ValueError):
            build(self.root, self.today)
        self.assertFalse(self.public.exists())

    def test_edition_confusion_rejected(self):
        self.edit(lambda d: d["meta"].update(tier="subscriber"))
        with self.assertRaises(ValueError):
            build(self.root, self.today)

    def test_duplicate_rejected(self):
        self.edit(lambda d: d["dates"].__setitem__(1, d["dates"][0]))
        with self.assertRaises(ValueError):
            build(self.root, self.today)
