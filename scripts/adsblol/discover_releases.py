#!/usr/bin/env python3
"""Discover adsb.lol 2026 historical releases.

Queries the GitHub releases API for the adsblol/globe_history_2026 repository,
parses release tags into (date, pod, index), and writes a machine-readable
inventory to data/manifests/release_inventory.json.

A daily release is published per pod ("prod", "staging", "mlatonly").  The
pipeline prefers "prod"; the others are fallbacks.  No download happens here.

Usage:
    python3 scripts/adsblol/discover_releases.py
    python3 scripts/adsblol/discover_releases.py --fresh   # ignore local cache

Authentication: uses the `gh` CLI when available (5000 req/h), falls back to
an unauthenticated GitHub token from GITHUB_TOKEN, then to plain HTTP (60/h).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

REPO = "adsblol/globe_history_2026"
API = f"https://api.github.com/repos/{REPO}/releases"
TAG_RE = re.compile(r"^v(?P<year>\d{4})\.(?P<month>\d{2})\.(?P<day>\d{2})"
                    r"-planes-readsb-(?P<pod>[a-z0-9]+)-(?P<index>\d+)$")
POD_PRIORITY = {"prod": 0, "staging": 1, "mlatonly": 2}

# A prod release smaller than this fraction of the median is flagged as
# anomalous (truncated or failed upload). The observed minimum for a healthy
# 2026 prod day is ~1.5 GB; real anomalies sat at 0.27 GB.
MIN_PLAUSIBLE_BYTES = 1_000_000_000


def project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _gh_token() -> str | None:
    """Return a GitHub token from the gh CLI keyring, if present."""
    try:
        out = subprocess.run(["gh", "auth", "token"], capture_output=True,
                             text=True, timeout=15)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except (FileNotFoundError, subprocess.SubprocessError):
        pass
    return os.environ.get("GITHUB_TOKEN") or None


def _https_get(url: str, token: str | None = None) -> tuple[bytes, str]:
    """GET an https URL. Returns (body, Link header).

    Every network call in this module goes through here, which is also the
    only place allowed to open a URL.  Non-https schemes are rejected before
    any socket is opened.
    """
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https":
        raise ValueError(f"refusing non-https URL: {url!r}")
    req = urllib.request.Request(url, headers={  # noqa: S310 - scheme checked above
        "Accept": "application/vnd.github+json",
        "User-Agent": "toulouse-airbus-flow-tracker",
    })
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=60) as r:  # noqa: S310 - https only
        return r.read(), r.headers.get("Link", "")


def fetch_page(page: int, per_page: int, token: str | None) -> tuple[list[dict], bool]:
    """Fetch one page of releases. Returns (releases, has_more)."""
    url = f"{API}?per_page={per_page}&page={page}"
    for attempt in range(5):
        try:
            body, link = _https_get(url, token)
            return json.loads(body), 'rel="next"' in link
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 429):
                # Rate limited: back off. GitHub sends Retry-After sometimes.
                wait = int(exc.headers.get("Retry-After") or 0) or min(60, 5 * (attempt + 1))
                print(f"  rate limited ({exc.code}); sleeping {wait}s", file=sys.stderr)
                time.sleep(wait)
                continue
            raise
    raise RuntimeError(f"exhausted retries fetching {url}")


def _as_int(value: object) -> int:
    """Coerce an API-provided number to int, defaulting to 0."""
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0


def parse_release(rel: dict) -> dict | None:
    m = TAG_RE.match(rel.get("tag_name", ""))
    if not m:
        return None
    assets = rel.get("assets") or []
    try:
        d = date(int(m["year"]), int(m["month"]), int(m["day"]))
        index = int(m["index"])
    except (TypeError, ValueError, KeyError):
        # Unparseable tag or impossible date: skip, never crash the run.
        return None
    return {
        "tag": rel["tag_name"],
        "date": d.isoformat(),
        "pod": m["pod"],
        "index": index,
        "published_at": rel.get("published_at"),
        "total_bytes": sum(_as_int(a.get("size")) for a in assets),
        "assets": [
            {
                "name": a["name"],
                "size": _as_int(a.get("size")),
                "url": a.get("browser_download_url"),
            }
            for a in sorted(assets, key=lambda a: a["name"])
        ],
        "part_count": len(assets),
    }


def build_inventory(releases: list[dict], today: date | None = None) -> dict:
    """Turn a flat release list into a per-date inventory with pod fallbacks."""
    today = today or datetime.utcnow().date()
    by_date: dict[str, dict[str, dict]] = {}
    for rel in releases:
        parsed = parse_release(rel)
        if parsed is None:
            continue
        by_date.setdefault(parsed["date"], {})[parsed["pod"]] = parsed

    days = {}
    for ds in sorted(by_date):
        pods = by_date[ds]
        prod = pods.get("prod")
        sizes = [p["total_bytes"] for p in pods.values()]
        median = sorted(sizes)[len(sizes) // 2] if sizes else 0
        anomaly = None
        if prod and (prod["total_bytes"] < MIN_PLAUSIBLE_BYTES
                     or (median and prod["total_bytes"] < 0.5 * median)):
            anomaly = "undersized"
        fallback = None
        if anomaly or not prod:
            for pod in ("staging", "mlatonly"):
                alt = pods.get(pod)
                # Only accept a fallback that actually has trace data.
                if alt and (alt["total_bytes"] >= MIN_PLAUSIBLE_BYTES or not prod):
                    fallback = pod
                    break
        days[ds] = {
            "date": ds,
            "pods": {k: {"tag": v["tag"], "total_bytes": v["total_bytes"],
                         "published_at": v["published_at"], "assets": v["assets"]}
                     for k, v in pods.items()},
            "preferred_pod": "prod" if prod and not anomaly else (fallback or
                            ("prod" if prod else (sorted(pods)[0] if pods else None))),
            "median_pod_bytes": median,
            "anomaly": anomaly,
            "in_future": date.fromisoformat(ds) >= today,
        }
    return {
        "source": f"github.com/{REPO}",
        "generated_at": datetime.utcnow().replace(microsecond=0).isoformat() + "Z",
        "release_count": len(releases),
        "date_count": len(days),
        "date_range": [min(days), max(days)] if days else None,
        "days": days,
    }


def missing_days(inv: dict, start: date, end: date) -> list[str]:
    have = set(inv["days"])
    out = []
    d = start
    while d <= end:
        if d.isoformat() not in have:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--fresh", action="store_true", help="ignore cached pages")
    ap.add_argument("--allow-missing-repo", action="store_true",
                    help="allow a not-yet-created archive repository without an inventory")
    ap.add_argument("--out", default=None, help="output path for inventory json")
    ap.add_argument("--max-pages", type=int, default=30)
    ap.add_argument("--year", type=int, default=2026)
    args = ap.parse_args()
    global REPO, API
    REPO = f"adsblol/globe_history_{args.year}"
    API = f"https://api.github.com/repos/{REPO}/releases"
    suffix = "" if args.year == 2026 else f"-{args.year}"

    root = project_root()
    out_path = Path(args.out) if args.out else root / f"data/manifests/release_inventory{suffix}.json"
    cache = out_path.parent / f"release_pages{suffix}"
    cache.mkdir(parents=True, exist_ok=True)

    token = _gh_token()
    print(f"discovering releases from {REPO} "
          f"({'authenticated' if token else 'unauthenticated, 60 req/h'})")

    releases: list[dict] = []
    has_more, page = True, 1
    while has_more and page <= args.max_pages:
        page_file = cache / f"page-{page:02d}.json"
        payload = None
        if page_file.exists() and not args.fresh:
            try:
                payload = json.loads(page_file.read_text())
            except (OSError, json.JSONDecodeError) as exc:
                print(f"  ignoring unreadable cache {page_file.name}: {exc}",
                      file=sys.stderr)
                payload = None
        if payload is None:
            try:
                payload, has_more = fetch_page(page, 100, token)
            except urllib.error.HTTPError as exc:
                if (exc.code == 404 and page == 1 and args.allow_missing_repo
                        and not out_path.exists()):
                    print(f"{REPO} not available yet; no inventory written")
                    return 0
                raise
            page_file.write_text(json.dumps(payload))
            print(f"  page {page}: {len(payload)} releases"
                  f"{' (final)' if not has_more else ''}")
        else:
            # Cached page: full pages imply there may be another page.
            has_more = len(payload) >= 100
        releases.extend(payload)
        if not payload:
            break
        page += 1

    inv = build_inventory(releases)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(inv, indent=2))

    year_start, year_end = date(args.year, 1, 1), date(args.year, 12, 31)
    # Only count days up to the last published archive: later days are not
    # missing, the archive simply has not been published yet.
    if inv["date_range"]:
        year_end = min(year_end, date.fromisoformat(inv["date_range"][1]))
    gaps = missing_days(inv, year_start, year_end)
    prod_days = [d for d in inv["days"].values() if "prod" in d["pods"]]
    prod_bytes = sum(d["pods"]["prod"]["total_bytes"] for d in prod_days)
    anomalies = [d["date"] for d in inv["days"].values() if d["anomaly"]]

    print(f"\nreleases: {inv['release_count']}  dates: {inv['date_count']}  "
          f"range: {inv['date_range']}")
    print(f"{args.year} prod days: {len(prod_days)}  total prod bytes: "
          f"{prod_bytes / 1e9:.1f} GB ({prod_bytes / 2**40:.2f} TiB)")
    print(f"{args.year} dates missing a release: {len(gaps)} "
          f"{gaps[:5]}{'...' if len(gaps) > 5 else ''}")
    print(f"anomalous (undersized) prod days: {anomalies}")
    print(f"wrote {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
