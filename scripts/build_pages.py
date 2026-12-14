"""Build the Pages site with current templates and a published LFBO data snapshot."""
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from economic_brief import publish
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://alx.github.io/toulouse-airbus-tracker/"
DEST = ROOT / "dist/pages"


def extract(archive, static):
    # Ignore all bundled HTML, templates and scripts. In particular, data/index.html
    # belongs to the old hostname and would shadow the new Hugo data page.
    with tarfile.open(archive, "r|gz") as src:
        for member in src:
            path = PurePosixPath(member.name)
            if not member.isfile() or path.is_absolute() or ".." in path.parts:
                continue
            if path.parts[:1] not in (("data",), ("api",)):
                continue
            if path.suffix not in {".json", ".geojson", ".parquet", ".csv", ".yaml", ".yml"}:
                continue
            target = static / path
            target.parent.mkdir(parents=True, exist_ok=True)
            with src.extractfile(member) as file, target.open("wb") as out:
                shutil.copyfileobj(file, out)
    data = static / "data"
    for filename, key in (("daily", "dates"), ("indicators", "cards"),
                          ("monthly", "months"), ("aircraft", "aircraft")):
        values = json.loads((data / (filename + ".json")).read_text())[key]
        if not values:
            raise ValueError(f"Empty {filename} dataset")
    if any(not re.fullmatch(r"[a-zA-Z0-9~-]+", row["icao"]) for row in values):
        raise ValueError("Invalid address in aircraft dataset")


def main(archive):
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        def ignore(folder, names):
            if Path(folder) == ROOT / "site/static":
                return {"aircraft", "data", "api", "aircraft-sitemap.xml", "CNAME"}
            return {".hugo_build.lock", "resources", "public"}

        shutil.copytree(ROOT / "site", work / "site", ignore=ignore)
        static = work / "site/static"
        extract(archive, static)
        publish(work / "site")
        events = work / "data/derived/events"
        events.mkdir(parents=True)
        shutil.copyfile(static / "data/downloads/events.csv", events / "events.csv")
        generator = work / "scripts/processing/generate_aircraft_pages.py"
        generator.parent.mkdir(parents=True)
        shutil.copyfile(ROOT / "scripts/processing" / generator.name, generator)
        subprocess.run([sys.executable, generator], check=True,
                       env={**os.environ, "TOULOUSE_SITE_URL": BASE})
        subprocess.run(["hugo", "--minify", "--baseURL", BASE, "--destination", str(DEST),
                        "--cleanDestinationDir"], cwd=work / "site", check=True)
    for page in ("index.html", "data/index.html", "aircraft/index.html", "pipeline/index.html", "programmes/index.html"):
        if BASE not in (DEST / page).read_text():
            raise ValueError(f"Unexpected base URL in {page}")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
