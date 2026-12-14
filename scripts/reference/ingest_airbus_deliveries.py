#!/usr/bin/env python3
"""Ingest Airbus published orders and deliveries (org-fbw3.34.8).

Source: https://www.airbus.com/en/products-services/commercial-aircraft/orders-and-deliveries
Airbus publishes one workbook per month; the newest is CUMULATIVE for the year
(verified: the November 2026 file spans 2026-01-07 to 2026-11-30 and sums to
709, the published "to date" figure). So the latest month alone carries the
whole current year, and the 'Historical deliveries' sheet carries the annual
programme totals back to 2021.

Why fastexcel and not a hand-rolled zip/XML reader: the workbook's header row is
NOT row 1, and cells are sparse. A positional parse shifts a lone 'E'/'A'/'N'
delivery marker into the wrong variant column and silently miscounts. fastexcel
maps cells by reference and integrates with the polars stack this project
already uses.

Outputs (all under data/reference/airbus/):
  deliveries-<year>.parquet   one row per delivered airframe
  deliveries-annual.json      published programme totals per year
  provenance.json             source url(s), sha256, retrieved_at

Usage: python3 scripts/reference/ingest_airbus_deliveries.py [--year 2026]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import urllib.request
from datetime import UTC, datetime
from itertools import zip_longest
from pathlib import Path

import fastexcel  # pyright: ignore[reportMissingImports]
import polars as pl  # pyright: ignore[reportMissingImports]

ROOT = Path(__file__).resolve().parents[2]
OUT_DIR = ROOT / "data" / "reference" / "airbus"
PAGE = ("https://www.airbus.com/en/products-services/"
        "commercial-aircraft/orders-and-deliveries")

# The workbook layout is Airbus's, not ours, and it changes when they reissue
# it. These constants exist so a layout change fails loudly instead of quietly
# producing a plausible but wrong number.
DELIVERIES_SHEET = "Deliveries"
HISTORICAL_SHEET = "Historical deliveries"
CUSTOMER_COL = "CUSTOMER"
TOTAL_COL = "TOTAL"
DELIVERY_DATE_COL = "Date of delivery"
REGION_COL = "Region"

# Airbus codes region as a single letter. Ship the meaning alongside the code so
# the reference data is readable without the workbook.
REGION_CODES = {
    "A": "Asia-Pacific",
    "E": "Europe",
    "F": "Africa",
    "L": "Latin America and Caribbean",
    "M": "Middle East",
    "N": "North America",
}

# Variant columns are single-cell markers, not counts. A row may deliver two
# aircraft, so markers must NEVER be used to count deliveries.
# Airbus variant naming is wider than "A###-###": it includes 'A319neo',
# 'A320neo', 'A321neo' (neo suffix, no dash) and 'A350-1000' (four digits).
# A stricter pattern silently dropped those columns, which undercounted
# A320family and A350 in the programme rollup while leaving the TOTAL correct
# (the total comes from the TOTAL column, not the markers).
VARIANT_RE = re.compile(r"^A\d{3}(-\d{3,4})?")

# Programme rollup for the per-airframe rows.
PROGRAMME_PREFIXES = {
    "A220": "A220",
    "A319": "A320family", "A320": "A320family", "A321": "A320family",
    "A330": "A330",
    "A350": "A350",
    "A380": "A380",
}


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def fetch(url: str, dest: Path) -> bytes:
    """Download to a file, returning the bytes. Cache on sha256."""
    req = urllib.request.Request(          # noqa: S310
        url, headers={"User-Agent": "toulouse-tracker/1.0"})
    # The URL comes from Airbus's own page and is fixed https, so the scheme is
    # not attacker-controlled.
    # Fixed https URL from Airbus's own page; no user input reaches it.
    with urllib.request.urlopen(          # noqa: S310
        req, timeout=120) as resp:
        raw = resp.read()
    if not raw.startswith(b"PK"):
        # Airbus serves an Incapsula HTML challenge for some assets; a zip/xlsx
        # always starts with the PK local-file signature.
        raise RuntimeError(
            f"{url} did not return a workbook (got {len(raw)} bytes starting "
            f"{raw[:20]!r}) — likely a bot-protection page")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(raw)
    return raw


def discover_workbook_url(page_url: str) -> tuple[str, str]:
    """Return (url, month_label) of the newest monthly workbook on the page.

    Airbus rewrites these signed mediaassets URLs, so they are discovered rather
    than hardcoded. The month label comes from the fileName query parameter.
    """
    req = urllib.request.Request(          # noqa: S310
        page_url, headers={"User-Agent": "toulouse-tracker/1.0"})
    # Fixed https URL; not user-supplied.
    with urllib.request.urlopen(          # noqa: S310
        req, timeout=120) as resp:
        html = resp.read().decode("utf-8", errors="replace")

    found: dict[str, str] = {}
    for m in re.finditer(r"https://mediaassets\.airbus\.com/[^\"'<>]+\.xlsx[^\"'<>]*", html):
        url = m.group(0)
        fm = re.search(r"fileName=([^&\"']+)", url)
        label = fm.group(1) if fm else url.rsplit("/", 1)[-1]
        found.setdefault(label, url)

    if not found:
        raise RuntimeError("no monthly workbook links found on the orders page")

    # The newest month is the cumulative one. Parse the year-month out of the
    # label; if a label is unparseable, fall back to alphabetical order.
    def sort_key(label: str):
        mm = re.search(r"([a-z]+)-(\d{4})", label.lower())
        if mm:
            months = {
                "january": 1, "february": 2, "march": 3, "april": 4,
                "may": 5, "june": 6, "july": 7, "august": 8,
                "september": 9, "october": 10, "november": 11, "december": 12,
            }
            # The pattern pins four digits, so this cannot fail on a match, but
            # guard it anyway: the month name is matched loosely ([a-z]+), and a
            # future label form should not crash the whole run.
            try:
                year = int(mm.group(2))
            except ValueError:
                return (0, 0)
            return (year, months.get(mm.group(1), 0))
        return (0, 0)

    label = max(found, key=sort_key)
    return found[label], label


def find_header_row(sheet: pl.DataFrame) -> int:
    """Locate the header row, which is NOT the first row."""
    for i, row in enumerate(sheet.iter_rows()):
        cells = [str(c).strip().upper() for c in row if c is not None]
        if CUSTOMER_COL in cells:
            return i
    raise RuntimeError(
        f"could not find a '{CUSTOMER_COL}' header in the '{DELIVERIES_SHEET}' sheet — "
        "the workbook layout changed")


def read_deliveries(path: Path) -> tuple[pl.DataFrame, str]:
    """Per-airframe delivery rows. Returns (rows, header_row_label)."""
    wb = fastexcel.read_excel(str(path))
    if DELIVERIES_SHEET not in wb.sheet_names:
        raise RuntimeError(
            f"'{DELIVERIES_SHEET}' sheet missing from {path.name}; "
            f"sheets are: {wb.sheet_names}")

    header = find_header_row(wb.load_sheet_by_name(
        DELIVERIES_SHEET, header_row=None).to_polars())
    df = wb.load_sheet_by_name(DELIVERIES_SHEET, header_row=header).to_polars()
    return df, f"row {header}"


def deliveries_to_rows(df: pl.DataFrame) -> list[dict]:
    """Convert the grid into one record per delivered airframe.

    COUNTING RULE (this is the part that was easy to get wrong): sum the numeric
    TOTAL column. Do NOT sum the variant marker columns. Airbus embeds a summary
    row (CUSTOMER == 'TOTAL') inside the data, and 21 rows in the 2026 file each
    deliver TWO aircraft — markers cannot express that. Measured on the November
    2026 workbook: markers sum to 701 while TOTAL sums to exactly 709, which is
    the published figure.
    """
    cols = df.columns
    variants = [c for c in cols if VARIANT_RE.match(str(c))]
    out: list[dict] = []
    for rec in df.iter_rows(named=True):
        customer = rec.get(CUSTOMER_COL)
        customer = "" if customer is None else str(customer).strip()
        if not customer or customer.upper() == "TOTAL":
            # The embedded summary row is metadata, not a delivery.
            continue
        total = rec.get(TOTAL_COL)
        try:
            count = int(float(total)) if total is not None else 0
        except (TypeError, ValueError):
            count = 0
        if count <= 0:
            continue

        delivered = [v for v in variants
                     if rec.get(v) not in (None, "", "0", 0)]
        programmes = sorted({
            PROGRAMME_PREFIXES.get(v[:4], "other") for v in delivered
        })

        d = rec.get(DELIVERY_DATE_COL)
        d_iso = None
        if d is not None:
            s = str(d)
            m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
            if m:
                d_iso = m.group(0)

        # One airframe per delivered unit; the marker columns tell us which
        # variants, but a multi-unit row cannot always be split, so each unit
        # carries the row's programme set and the unit index.
        for i in range(count):
            out.append({
                "customer": customer,
                "region_code": "" if rec.get(REGION_COL) is None
                else str(rec.get(REGION_COL)).strip(),
                "region": REGION_CODES.get(
                    "" if rec.get(REGION_COL) is None
                    else str(rec.get(REGION_COL)).strip(), None),
                "delivery_date": d_iso,
                "delivery_year": d_iso[:4] if d_iso else None,
                "variants": "|".join(delivered),
                "programme": "|".join(programmes) or None,
                # PROVENANCE, NOT ADDITIVE: this is the parent workbook row's
                # delivered count, repeated on each of the rows it produced. A
                # source row delivering two aircraft yields two records each
                # marked 2, so sum(row_units)=751 while the airframe count is
                # 709. Consumers must count ROWS, never sum this column.
                "source_row_units": count,
                "unit_index": i,
            })
    return out


def read_annual_totals(path: Path) -> dict:
    """Published annual programme totals from the 'Historical deliveries' sheet.

    The sheet is a repeating block layout: a label row naming the columns, then
    a value row. Read it positionally against the label row rather than trusting
    fixed offsets, because Airbus has changed the column set over the years (the
    2021 block has an A380 column that later blocks leave blank).
    """
    wb = fastexcel.read_excel(str(path))
    grid = wb.load_sheet_by_name(HISTORICAL_SHEET, header_row=None).to_polars()
    rows = [list(r) for r in grid.iter_rows()]

    totals: dict[str, dict] = {}
    for i, row in enumerate(rows):
        label = next((str(c) for c in row if c is not None), "")
        m = re.match(r"(\d{4})\s+Annual Deliveries Summary", label.strip())
        if not m or i + 1 >= len(rows):
            continue
        year = m.group(1)
        # ALIGN BY COLUMN INDEX. Do NOT filter empty cells out of either row:
        # the value row has blanks where a programme had no deliveries that year
        # (e.g. no A340, no A380), and dropping them shifts every later value one
        # column left. That misattribution was measured: A220 received 607 (the
        # A320Family figure) and A340 received 793 (the grand total).
        values = rows[i + 1]
        per_programme: dict[str, int] = {}
        for col, name in enumerate(row):
            if col == 0 or name is None:
                continue
            name = str(name).strip()
            if not name:
                continue
            cell = values[col] if col < len(values) else None
            if cell is None or cell == "":
                continue
            try:
                per_programme[name] = int(float(cell))
            except (TypeError, ValueError):
                continue
        total = per_programme.pop("Total", None)
        if total is None:
            # Fall back to the last numeric cell in the value row.
            for cell in reversed(values):
                try:
                    total = int(float(cell))
                    break
                except (TypeError, ValueError):
                    continue
        totals[year] = {"by_programme": per_programme, "total": total}

    if not totals:
        raise RuntimeError(f"could not read any annual totals from {HISTORICAL_SHEET}")
    return totals


def read_summary_total(df: pl.DataFrame) -> int | None:
    """Airbus's own year-to-date total, embedded as a row in the data.

    The 'Deliveries' sheet carries a summary row (CUSTOMER == 'TOTAL') holding
    the published year-to-date count. That is the only figure Airbus publishes
    for the in-progress year, so it is the correct thing to reconcile against:
    it is an independent total, not one we computed ourselves.
    """
    if TOTAL_COL not in df.columns or CUSTOMER_COL not in df.columns:
        return None
    for rec in df.iter_rows(named=True):
        customer = rec.get(CUSTOMER_COL)
        if customer is None:
            continue
        if str(customer).strip().upper() == "TOTAL":
            total = rec.get(TOTAL_COL)
            try:
                return int(float(total))
            except (TypeError, ValueError):
                return None
    return None


def reconcile(per_airframe: list[dict], summary_total: int | None,
              totals: dict) -> None:
    """The parser self-check. A mismatch means misalignment, not a rounding error.

    Reconcile against the workbook's EMBEDDED summary row, which is Airbus's own
    published year-to-date figure. It is the only total covering the years the
    per-airframe rows actually span.

    The annual totals read from 'Historical deliveries' CANNOT serve as the
    self-check: they cover 2006-2025 while the per-airframe rows are the current
    year, so the two sets never overlap. Comparing them would verify nothing,
    and a check that verifies nothing is worse than no check, because it looks
    like assurance while proving nothing. Those totals are carried as published
    reference data instead.
    """
    observed = len(per_airframe)

    if summary_total is None:
        raise RuntimeError(
            "RECONCILIATION IMPOSSIBLE: no embedded summary row found in the "
            "'Deliveries' sheet, so the parsed per-airframe rows cannot be "
            "verified against a published figure. Do not publish.")

    if observed != summary_total:
        raise RuntimeError(
            f"RECONCILIATION FAILED: per-airframe rows sum to {observed} but "
            f"Airbus publishes {summary_total} in its own summary row. The "
            "parser is misaligned; do not publish these numbers.")

    print(f"  reconciled: {observed} per-airframe rows == Airbus published "
          f"{summary_total}")

    # Report historical overlap without pretending it was checked against rows
    # the workbook does not contain.
    row_years = {r["delivery_year"] for r in per_airframe if r["delivery_year"]}
    overlap = sorted(row_years & set(totals))
    for year in overlap:
        pub = totals[year].get("total")
        got = sum(1 for r in per_airframe if r["delivery_year"] == year)
        if pub is not None and got != pub:
            raise RuntimeError(
                f"RECONCILIATION FAILED for {year}: {got} rows vs "
                f"published {pub}")
        print(f"  reconciled {year}: {got} == published {pub}")

    if not overlap:
        latest = sorted(totals)[-1] if totals else "none"
        print(f"  note: annual totals cover 2006..{latest} and do not include "
              f"{sorted(row_years) or 'no parsed year'}, so they are reference "
              "data rather than a parser check")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--year", type=int, default=None,
                    help="keep only deliveries from this year (default: all in file)")
    ap.add_argument("--from-page", default=PAGE,
                    help="orders-and-deliveries page to discover the workbook from")
    args = ap.parse_args()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    cache = OUT_DIR / "_cache"

    print("discovering the newest monthly workbook...")
    url, label = discover_workbook_url(args.from_page)
    print(f"  {label}: {url}")

    raw = fetch(url, cache / Path(url.split("?")[0]).name)
    sha = hashlib.sha256(raw).hexdigest()
    wb_path = cache / f"orders-and-deliveries-{label.replace(' ', '-')}.xlsx"
    wb_path.write_bytes(raw)

    print(f"  downloaded {len(raw):,} bytes, sha256={sha[:16]}...")

    df, header_label = read_deliveries(wb_path)
    print(f"  '{DELIVERIES_SHEET}' grid read with header at {header_label}")

    rows = deliveries_to_rows(df)
    if args.year:
        rows = [r for r in rows if r["delivery_year"] == str(args.year)]
    if not rows:
        print("no delivery rows parsed", file=sys.stderr)
        return 1

    totals = read_annual_totals(wb_path)
    print(f"  annual totals found for {sorted(totals)}")

    # The embedded summary row is the only published figure covering the years
    # the per-airframe rows actually span, so it is what we reconcile against.
    summary_total = read_summary_total(df)
    print(f"  Airbus summary row total: {summary_total}")

    reconcile(rows, summary_total, totals)

    frame = pl.DataFrame(rows)
    out_parquet = OUT_DIR / f"deliveries-{args.year or 'all'}.parquet"
    frame.write_parquet(out_parquet)
    print(f"  wrote {out_parquet.relative_to(ROOT)} ({frame.height} airframes)")

    annual = {
        "source": {
            "page": args.from_page,
            "workbook_url": url,
            "workbook_label": label,
            "sha256": sha,
            "retrieved_at": now_iso(),
            "publisher": "Airbus SE",
            "note": ("Airbus's own published orders and deliveries workbook. "
                     "External reference data, kept separate from this site's "
                     "ADS-B observations."),
        },
        "years": totals,
        "per_airframe_count": len(rows),
    }
    out_json = OUT_DIR / "deliveries-annual.json"
    out_json.write_text(json.dumps(annual, indent=2) + "\n")
    print(f"  wrote {out_json.relative_to(ROOT)}")

    print("\nby programme (per-airframe rows):")
    prog: dict[str, int] = {}
    for r in rows:
        for p in (r["programme"] or "").split("|"):
            if p:
                prog[p] = prog.get(p, 0) + 1
    for p, n in sorted(prog.items(), key=lambda kv: -kv[1]):
        print(f"  {p:14} {n}")
    print(f"  TOTAL           {len(rows)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
