"""Build the Pages site with current templates and a published LFBO data snapshot."""
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://alx.github.io/toulouse-airbus-tracker/"
DEST = ROOT / "dist/pages"
SITE = "toulouse"


def extract(archive, bucket):
    """Pull the Toulouse data out of the rolling bundle into the site bucket.

    The asset is the multi-site bundle: the portal at its root plus one
    subfolder per site. This builder makes the Toulouse-only Pages copy, so it
    reads the ``toulouse/`` subtree (a root-level data/ or api/ is still
    accepted, for an older asset).

    Bundled HTML is ignored: data/index.html belongs to the old hostname and
    would shadow the new Hugo data page.
    """
    with tarfile.open(archive, "r|gz") as src:
        for member in src:
            path = PurePosixPath(member.name)
            if not member.isfile() or path.is_absolute() or ".." in path.parts:
                continue
            parts = path.parts
            if parts[:2] == (SITE, "data") or parts[:2] == (SITE, "api"):
                rel = PurePosixPath(*parts[1:])          # strip the site folder
            elif parts[:1] in (("data",), ("api",)):
                rel = path
            else:
                continue
            if rel.suffix not in {".json", ".geojson", ".parquet", ".csv", ".yaml", ".yml"}:
                continue
            target = bucket / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            stream = src.extractfile(member)
            if stream is None:
                continue
            with stream, target.open("wb") as out:
                shutil.copyfileobj(stream, out)

    data = bucket / "data"
    for filename, key in (("daily", "dates"), ("indicators", "cards"),
                          ("monthly", "months"), ("aircraft", "aircraft")):
        try:
            values = json.loads((data / (filename + ".json")).read_text())[key]
        except (OSError, ValueError, KeyError) as exc:
            raise ValueError(f"cannot read {filename}.json from the bundle: {exc}") from exc
        if not values:
            raise ValueError(f"Empty {filename} dataset")
    if any(not re.fullmatch(r"[a-zA-Z0-9~-]+", row["icao"]) for row in values):
        raise ValueError("Invalid address in aircraft dataset")


def stage_scripts(work):
    """Lay out the scripts and config the generators need in the temp root.

    The generators resolve everything from their own location, so the temp
    work dir has to look like the repo for SITE=toulouse.
    """
    (work / "config").mkdir(parents=True)
    shutil.copyfile(ROOT / "config/sites.yaml", work / "config/sites.yaml")
    (work / "scripts/processing").mkdir(parents=True)
    for name in ("siteconfig.py", "write_site_params.py", "generate_aircraft_pages.py"):
        shutil.copyfile(ROOT / "scripts/processing" / name,
                        work / "scripts/processing" / name)
    for name in ("economic_brief.py", "programmes.py"):
        shutil.copyfile(ROOT / "scripts" / name, work / "scripts" / name)


def main(archive):
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        def ignore(folder, names):
            if Path(folder) == ROOT / "site/static":
                return {"aircraft", "data", "api", "aircraft-sitemap.xml", "CNAME"}
            return {".hugo_build.lock", "resources", "public"}

        stage_scripts(work)
        shutil.copytree(ROOT / "site", work / "site", ignore=ignore)

        # Every site keeps its own bucket; the Toulouse one is what this
        # builder publishes.
        bucket = work / "data/sites" / SITE / "site-static"
        extract(archive, bucket)

        env = {**os.environ, "SITE": SITE, "TOULOUSE_SITE_URL": BASE}
        subprocess.run([sys.executable, str(work / "scripts/economic_brief.py"), "site"],
                       check=True, cwd=work, env=env)

        events = work / "data/derived/events"
        events.mkdir(parents=True)
        shutil.copyfile(bucket / "data/downloads/events.csv", events / "events.csv")

        # Per-site Hugo params: staticDir points at the bucket, dataDir at the
        # site's own economy/programmes files.
        subprocess.run([sys.executable, str(work / "scripts/processing/write_site_params.py")],
                       check=True, env=env)
        subprocess.run([sys.executable, str(work / "scripts/processing/generate_aircraft_pages.py")],
                       check=True, env=env)
        subprocess.run(["hugo", "--minify", "--config", "hugo.toml,site-params.toml",
                        "--baseURL", BASE, "--destination", str(DEST),
                        "--cleanDestinationDir"], cwd=work / "site", check=True)
    for page in ("index.html", "data/index.html", "aircraft/index.html", "pipeline/index.html", "programmes/index.html"):
        if BASE not in (DEST / page).read_text():
            raise ValueError(f"Unexpected base URL in {page}")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
