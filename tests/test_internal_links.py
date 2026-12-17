"""Guard: every internal link must stay under the deployed subpath.

The site is served at https://girard-davila.net/toulouse-airbus-monitoring/
and Hugo's baseURL carries that subpath. A link written as "/data/x.json" or
"/methodology/" resolves to the DOMAIN ROOT instead, so it 404s in production
while working perfectly in a local `hugo server` build (which serves from /).

That is exactly how the /data/ page shipped with links escaping to the root.
The bug is invisible without building against the production baseURL, so this
test builds that way rather than trusting the default.

Run with: make test
"""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_SITE = _ROOT / "site"
# The deployed subpath comes from the site config, so the test follows the
# active site rather than hardcoding Toulouse's old prefix.
def _subpath() -> str:
    import sys as _sys
    _sys.path.insert(0, str(_ROOT / "scripts" / "processing"))
    import siteconfig as _sc
    return _sc.active_site().base_path


SUBPATH = _subpath()
# The portal level above the site: the brand links to it on purpose, so a link
# there is not "escaping to the domain root".
PORTAL = SUBPATH.rstrip("/").rsplit("/", 1)[0] + "/"


def _hugo() -> str | None:
    return shutil.which("hugo")


@unittest.skipIf(_hugo() is None, "hugo not installed")
class TestNoLinksEscapeTheSubpath(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="linkcheck-")
        # Re-resolve and narrow here: the skipIf guard above does not narrow the
        # type for a static checker, so _hugo() is still str | None here.
        hugo = _hugo()
        if hugo is None:  # pragma: no cover - guarded by skipIf
            raise unittest.SkipTest("hugo not installed")
        base = "https://girard-davila.net" + SUBPATH
        proc = subprocess.run(
            [hugo, "--gc", "--minify",
             "--config", "hugo.toml,site-params.toml",
             "--baseURL", base, "--destination", cls.tmp],
            cwd=_SITE, capture_output=True, text=True, timeout=600,
        )
        cls.build_ok = proc.returncode == 0
        cls.stderr = proc.stderr

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_build_succeeds_with_production_baseurl(self):
        """A broken shortcode or relref shows up here, not in production."""
        self.assertTrue(self.build_ok, f"hugo build failed:\n{self.stderr}")

    def test_no_internal_link_escapes_the_subpath(self):
        root = Path(self.tmp)
        pages = list(root.rglob("*.html"))
        self.assertGreater(len(pages), 100, "suspiciously small build")

        bad: dict[str, str] = {}
        for page in pages:
            html = page.read_text(errors="ignore")
            for m in re.finditer(r'href=(["\']?)(/[^"\'> ]+)', html):
                url = m.group(2)
                if (url.startswith("//") or url.startswith(SUBPATH)
                        or url.startswith(PORTAL)):
                    continue
                bad.setdefault(url, page.relative_to(root).as_posix())

        self.assertEqual(
            bad, {},
            "these links resolve to the domain root, not the subpath "
            f"{SUBPATH}: {sorted(bad.items())[:10]}")

    def test_content_markdown_has_no_bare_root_links(self):
        """Catches the source of the bug before a build is even attempted.

        Bare "/path" links in content Markdown cannot respect baseURL. Use the
        relurl shortcode for static assets and relref for content pages.
        """
        offenders = []
        for md in (_ROOT / "site" / "content").glob("*.md"):
            text = md.read_text()
            for m in re.finditer(r"\]\((/[^)\s]*)\)", text):
                offenders.append((md.name, m.group(1)))
        self.assertEqual(offenders, [],
                         f"absolute root links in content: {offenders}")

    def test_layouts_do_not_hardcode_root_links(self):
        """Layouts must use '| relURL' rather than literal '/path' hrefs."""
        offenders = []
        for layout in (_ROOT / "site" / "layouts").rglob("*.html"):
            text = layout.read_text()
            for m in re.finditer(r'href="(/[^"{}]*)', text):
                offenders.append((layout.name, m.group(1)))
        self.assertEqual(offenders, [],
                         f"hardcoded root hrefs in layouts: {offenders}")

    def test_subpath_links_are_actually_present(self):
        """Guards against 'fixing' the crawl by removing all links."""
        html = (Path(self.tmp) / "data" / "index.html").read_text()
        self.assertIn(SUBPATH, html)
        self.assertIn(SUBPATH.rstrip("/") + "/methodology/", html)


if __name__ == "__main__":
    unittest.main()
