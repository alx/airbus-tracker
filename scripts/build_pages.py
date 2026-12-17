"""Publish the rolling multi-site bundle as the GitHub Pages site.

The rolling release asset (``toulouse-airbus-monitoring.tar.gz``) is a
pre-built multi-site bundle produced by ``make tier-public``: the portal at its
root plus one subfolder per site (``toulouse/``, ``mirabel/``, ``mobile/``).
Its internal links are root-relative (``/airbus-tracker/...``), so they resolve
correctly under the Pages project path ``https://alx.github.io/airbus-tracker/``
-- the repo name *is* the subpath, exactly as on girard-davila.net.

So this builder only unpacks the bundle into ``dist/pages/``; there is no Hugo
rebuild. The bundle is already built by the pipeline, and rebuilding it here
would duplicate that work and risk drifting from the published data.

Usage: python scripts/build_pages.py <bundle.tar.gz>
"""
import shutil
import sys
import tarfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT / "dist/pages"


def main(archive):
    """Unpack the bundle into dist/pages/, refusing unsafe member paths."""
    if DEST.exists():
        shutil.rmtree(DEST)
    DEST.mkdir(parents=True)

    with tarfile.open(archive, "r|gz") as src:
        for member in src:
            # Normalise away the leading "./" tar members carry; reject
            # absolute paths and any ".." traversal out of the destination.
            path = PurePosixPath(member.name)
            if not member.isfile() or path.is_absolute() or ".." in path.parts:
                continue
            target = DEST.joinpath(*path.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            stream = src.extractfile(member)
            if stream is None:
                continue
            with stream, target.open("wb") as out:
                shutil.copyfileobj(stream, out)

    # The portal must be at the root; a bundle without it is not publishable.
    if not (DEST / "index.html").is_file():
        raise ValueError("bundle has no portal index.html at its root")
    pages = sum(1 for _ in DEST.rglob("*.html"))
    sites = sorted(p.name for p in DEST.iterdir() if p.is_dir())
    print(f"published bundle to {DEST}: {pages} html pages, dirs: {sites}")


if __name__ == "__main__":
    main(Path(sys.argv[1]))