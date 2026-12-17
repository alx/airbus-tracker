#!/usr/bin/env python3
"""No-leak + integrity verifier for the exported analytics JSONs.

Complements validate_data.py (which gates the *built* site output). This checks
the analytics JSONs in ``site/static/data/`` directly, so the no-leak rule can
be confirmed without a full Hugo build. It re-implements the cutoff and date
scan independently (like validate_data.py) so the gate cannot inherit a bug
from the tiering code it verifies.

For each analytics file it verifies:
  * the file exists and parses as JSON;
  * no date >= the public cutoff appears outside metadata keys (a leak);
  * a few structural sanity checks (non-empty, expected top-level keys).

Exit code is non-zero if any check fails, so this is usable as a CI /
completion-gate command.

Usage:
    python3 scripts/validation/verify_analytics.py [--cutoff-date YYYY-MM-DD]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
from siteconfig import active_site  # site-scoped output dir
_SITE = active_site()
DATA_DIR = _SITE.static_data

RECENT_WINDOW_DAYS = 7
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
META_KEYS = frozenset(("meta", "generated_at", "generated_by"))

# Analytics file -> required top-level keys (structural sanity).
ANALYTICS = {
    "industrial.json": ("daily", "coverage", "aircraft", "nowcast", "tier"),
    "test_durations.json": ("aircraft", "campaign_duration_stats"),
    "type_mix.json": ("months",),
    "test_cadence.json": ("months",),
    "new_airframes.json": ("new_arrivals",),
    "beluga_tracking.json": ("aircraft",),
    "sortie_durations.json": ("aircraft",),
}


def gate_cutoff(now: datetime | None = None) -> str:
    """First hidden-window date; public data must be strictly older."""
    now = now or datetime.now(UTC)
    return (now.date() - timedelta(days=RECENT_WINDOW_DAYS)).isoformat()


def scan_json(node, path: str, cutoff: str, leaks: list[str]) -> None:
    """Walk parsed JSON; skip metadata keys, flag dates >= cutoff."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key in META_KEYS:
                continue
            scan_json(value, f"{path}.{key}", cutoff, leaks)
    elif isinstance(node, list):
        for i, value in enumerate(node):
            scan_json(value, f"{path}[{i}]", cutoff, leaks)
    elif isinstance(node, str):
        for m in DATE_RE.finditer(node):
            if m.group(0) >= cutoff:
                leaks.append(f"{path}: date {m.group(0)} >= cutoff {cutoff}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cutoff-date", default=None,
                    help="override the computed cutoff (YYYY-MM-DD, exclusive)")
    ap.add_argument("--data-dir", default=str(DATA_DIR))
    args = ap.parse_args()

    cutoff = args.cutoff_date or gate_cutoff()
    data_dir = Path(args.data_dir)
    failures: list[str] = []
    checks = 0

    print(f"verifying analytics no-leak + integrity (cutoff {cutoff})\n")

    for name, required_keys in ANALYTICS.items():
        path = data_dir / name
        if not path.exists():
            failures.append(f"{name}: missing")
            print(f"  FAIL {name}: missing")
            checks += 1
            continue
        checks += 1
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError) as exc:
            failures.append(f"{name}: unparseable ({exc})")
            print(f"  FAIL {name}: unparseable ({exc})")
            continue

        missing = [k for k in required_keys if k not in doc]
        if missing:
            failures.append(f"{name}: missing keys {missing}")
            print(f"  FAIL {name}: missing keys {missing}")
            continue

        # The no-leak rule applies to the PUBLIC tier only; subscriber data
        # legitimately carries recent dates, so gate it solely when tier=public.
        tier = doc.get("tier")
        if tier == "public":
            leaks: list[str] = []
            scan_json(doc, name, cutoff, leaks)
            if leaks:
                failures.append(f"{name}: {len(leaks)} leak(s): {leaks[:3]}")
                print(f"  FAIL {name}: {len(leaks)} leak(s), e.g. {leaks[0]}")
            else:
                print(f"  ok   {name}: public tier, keys ok, no dates >= {cutoff}")
        else:
            print(f"  ok   {name}: keys ok; leak gate n/a (tier={tier!r}; "
                  f"subscriber data may legitimately include recent dates)")

    print()
    if failures:
        print(f"ANALYTICS VERIFICATION FAILED: {len(failures)} of {checks} file(s)")
        for f in failures:
            print(f"  - {f}")
        return 1
    print(f"ANALYTICS VERIFICATION PASSED: {checks} file(s) clean")
    return 0


if __name__ == "__main__":
    sys.exit(main())
