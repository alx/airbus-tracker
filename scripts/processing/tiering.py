#!/usr/bin/env python3
"""Rolling public/subscriber tier split (epic org-n8x6, issue org-ga7u).

The public site must physically exclude the most recent data: the hidden
window is the rolling [today-7d, today] span (UTC), so public datasets carry
only dates strictly older than the cutoff (date < cutoff) and the subscriber
build carries everything. ISO dates compare correctly as strings, so every
filter is a lexicographic comparison.

Cutoff semantics: exactly the last 7 days of archive data are withheld from
the public tier. Today's cell sits inside the window but holds no archive
data yet, so the public hidden zone covers 7 populated days and rolls
forward each day as new releases land.
"""
from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta

RECENT_WINDOW_DAYS = 7


def compute_cutoff(now: datetime | None = None) -> str:
    """First date of the hidden window (UTC). Public data must be < cutoff."""
    now = now or datetime.now(UTC)
    return (now.date() - timedelta(days=RECENT_WINDOW_DAYS)).isoformat()


def is_public_date(date_str: str | None, cutoff: str | None) -> bool:
    """True when date_str belongs in the public build.

    cutoff None means the subscriber tier: everything is public.
    """
    if cutoff is None:
        return True
    return bool(date_str) and date_str < cutoff


def filter_dates(dates, cutoff: str | None) -> list:
    """Keep only dates that belong in the public tier."""
    if cutoff is None:
        return list(dates)
    return [d for d in dates if is_public_date(d, cutoff)]


def add_tier_args(ap: argparse.ArgumentParser) -> argparse.ArgumentParser:
    """Add --tier/--cutoff-date to a script's argument parser."""
    ap.add_argument(
        "--tier", choices=("public", "subscriber"), default="subscriber",
        help=(f"public: withhold the rolling recent {RECENT_WINDOW_DAYS}-day "
              "window; subscriber: full data (default)"))
    ap.add_argument(
        "--cutoff-date", default=None, metavar="YYYY-MM-DD",
        help="override the computed cutoff (public tier withholds dates >= this)")
    return ap


def resolve_cutoff(args) -> str | None:
    """None = subscriber tier (full data); otherwise the cutoff date string."""
    if getattr(args, "cutoff_date", None):
        return args.cutoff_date
    if getattr(args, "tier", "subscriber") == "public":
        return compute_cutoff()
    return None
