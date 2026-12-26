"""Site configuration for the Airbus Monitoring tracker.

One module so the pipeline stops hardcoding Toulouse. Every script that used
``HOME = "LFBO"`` or ``ROOT / "data" / "derived"`` reads from here instead, and
adding a location becomes a data edit in config/sites.yaml.

WHY THE DATA ROOT IS PER SITE
Each site owns its own tree (``data_dir``) so two airports can never overwrite
each other's derived data. Site-independent reference data - the airport
catalogue and the Airbus financial statements - stays shared in
data/reference/, because it does not belong to any one airport.

TIMEZONE
Every stored timestamp is UTC epoch seconds. ``Site.timezone`` is the IANA name
used ONLY to present local time to a reader; daily buckets stay UTC-based so a
"day" means the same thing at every site and stays comparable with the adsb.lol
archive, which is keyed on UTC dates. ``utc_offset_standard`` / ``utc_offset_dst``
are recorded for labelling local times without guessing.

Selecting a site: the ``SITE`` environment variable, else ``default_site`` from
the config file.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml  # pyright: ignore[reportMissingImports]

ROOT = Path(__file__).resolve().parents[2]
SITES_FILE = ROOT / "config" / "sites.yaml"
SHARED_REFERENCE = ROOT / "data" / "reference"


@dataclass(frozen=True)
class Site:
    """One observed airport and where its data lives."""

    id: str
    name: str
    short_name: str
    icao: str
    lat: float
    lon: float
    radius_km: float
    timezone: str
    utc_offset_standard: str
    utc_offset_dst: str
    programmes: tuple[str, ...]
    beluga: bool
    data_dir: Path
    base_path: str
    active: bool

    # --- paths -------------------------------------------------------------
    @property
    def derived(self) -> Path:
        return self.data_dir / "derived"

    @property
    def daily(self) -> Path:
        """Per-day summary tier parquet files."""
        return self.derived / "daily"

    @property
    def build_daily(self) -> Path:
        """Make builds use the filtered view. Standalone fixtures may supply raw inputs."""
        view = self.derived / "industrial-daily"
        return view if os.getenv("INDUSTRIAL_BUILD") == "1" or view.exists() else self.daily

    @property
    def legs(self) -> Path:
        return self.derived / "legs"

    @property
    def manifests(self) -> Path:
        return self.data_dir / "manifests"

    @property
    def static_root(self) -> Path:
        """The site's own static bucket, served at the site's base path.

        EVERY site gets its own tree, Toulouse included: no site is the
        special case that lives in site/static/data. That keeps one rule for
        all of them and makes it impossible for one site's build to overwrite
        another's published files. data/ and api/ both live under here.

        site/static keeps only the shared theme assets (css, js, vendor, img).
        """
        return ROOT / "data" / "sites" / self.id / "site-static"

    @property
    def static_data(self) -> Path:
        """Where this site's generated site JSON lives."""
        return self.static_root / "data"

    @property
    def hugo_data(self) -> Path:
        """Per-site Hugo data directory (economy.json, programmes.json).

        Hugo's dataDir is one path, not a list, so each site gets its own:
        otherwise the last site to run economic-brief would overwrite the
        numbers the other site's homepage renders.
        """
        return ROOT / "data" / "sites" / self.id / "hugo-data"

    @property
    def reference(self) -> Path:
        """Site-specific reference data (e.g. its own airport traffic)."""
        return self.data_dir / "reference"

    # --- time --------------------------------------------------------------
    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def utc_offset_label(self, dst: bool = False) -> str:
        """The recorded UTC offset, for labelling a local time."""
        return self.utc_offset_dst if dst else self.utc_offset_standard

    def __str__(self) -> str:  # pragma: no cover - convenience
        return f"{self.id} ({self.icao})"


def _num(raw: dict, key: str, site_id: str, default: float | None = None) -> float:
    """Read a numeric config field, naming the site and key if it is not one.

    A bare float() on a malformed value raises "could not convert string to
    float", which says nothing about WHICH site or field is wrong.
    """
    value = raw.get(key, default)
    if value is None:
        raise ValueError(
            f"site {site_id!r}: missing required numeric field {key!r}")
    try:
        return float(value)
    except (TypeError, ValueError) as err:
        raise ValueError(
            f"site {site_id!r}: {key!r} must be a number, got {value!r}") from err


@lru_cache(maxsize=1)
def _raw_sites() -> dict:
    if not SITES_FILE.exists():
        raise FileNotFoundError(
            f"missing {SITES_FILE}: the pipeline needs a site configuration")
    doc = yaml.safe_load(SITES_FILE.read_text()) or {}
    if not isinstance(doc, dict) or not isinstance(doc.get("sites"), dict):
        raise ValueError(
            f"{SITES_FILE}: expected a mapping with a 'sites' mapping")
    return doc


def site_ids() -> list[str]:
    return sorted(_raw_sites().get("sites", {}))


def load_site(site_id: str) -> Site:
    """Load one site by id, with its data_dir resolved to an absolute path."""
    raw = _raw_sites().get("sites", {}).get(site_id)
    if raw is None:
        raise KeyError(
            f"unknown site {site_id!r}; known: {', '.join(site_ids())}")
    data_dir = Path(raw["data_dir"])
    if not data_dir.is_absolute():
        data_dir = ROOT / data_dir
    return Site(
        id=site_id,
        name=raw["name"],
        short_name=raw.get("short_name", raw["name"]),
        icao=raw["icao"],
        lat=_num(raw, "lat", site_id),
        lon=_num(raw, "lon", site_id),
        radius_km=_num(raw, "radius_km", site_id, 30.0),
        timezone=raw["timezone"],
        utc_offset_standard=raw["utc_offset_standard"],
        utc_offset_dst=raw.get("utc_offset_dst", raw["utc_offset_standard"]),
        programmes=tuple(raw.get("programmes", ())),
        beluga=bool(raw.get("beluga", False)),
        data_dir=data_dir,
        base_path=raw.get("base_path", "/"),
        active=bool(raw.get("active", True)),
    )


def active_site_id() -> str:
    """The site this process is working on: $SITE, else the configured default."""
    return os.environ.get("SITE") or _raw_sites().get("default_site", "toulouse")


@lru_cache(maxsize=8)
def active_site() -> Site:
    return load_site(active_site_id())
