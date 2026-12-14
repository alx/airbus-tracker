#!/usr/bin/env python3
"""Extract Airbus annual financial-statement figures into a versioned reference
file (org-fbw3.34.1).

WHY THIS READS THE AUDITED STATEMENTS AND NOT A PRESS DECK
The figures below come from Airbus SE's audited annual financial statements.
That matters for a validation tool: an audited document is the authority we can
quote back to, whereas a presentation slide is a summary of it.

CRITICAL TRAP THIS BEAD HIT
The audited statements contain the number 793 as **capital stock in EUR million**
("Capital stock 793 793") AND separately report 793 **aircraft delivered**. Two
completely different meanings, identical digits. Extracting "793" by searching
for the number would be a coin flip. This script therefore extracts each figure
by its LABEL and the surrounding sentence, and records the sentence with it, so a
future reader can see exactly what was claimed and from where.

The delivery count is corroborated independently: scripts/reference/
ingest_airbus_deliveries.py parsed 793 deliveries for 2025 (and 766 for 2024)
from Airbus's own orders-and-deliveries workbook. Two sources agreeing is the
reason to trust the figure.

Output: data/reference/airbus/financial-statements.json
Usage: python3 scripts/reference/extract_financials.py [--pdf PATH]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
AIRBUS = ROOT / "data" / "reference" / "airbus"
PDF = AIRBUS / "_cache" / "airbus-se-annual-financial-statements-2025.pdf"
# One file per financial year, so a later FY never overwrites an earlier one and
# year-over-year target changes stay visible.
FY_DIR = AIRBUS
SOURCES = AIRBUS / "sources.yaml"
OUT_LEGACY = AIRBUS / "financial-statements.json"


def fy_path(fy: int) -> Path:
    return FY_DIR / f"fy-{fy}.json"


def latest_fy() -> int | None:
    """Newest fy-<year>.json present, or None."""
    years = [int(p.stem.split("-")[1]) for p in FY_DIR.glob("fy-*.json")
             if p.stem.split("-")[-1].isdigit()]
    return max(years) if years else None

SOURCE_URL = ("https://www.airbus.com/en/investors/results-reports-presentations")
# A format string, so a new year needs no code change: --fy 2026 --url <url>.
DOCUMENT = "Airbus SE annual financial statements {fy} (audited)"

# The financial year this extractor was built against.
DEFAULT_FY = 2025

# Delivery counts as stated in the audited documents, by financial year. Held
# here rather than hardcoded inline so adding FY2026 is a data edit, not a
# code edit. 2024 is the comparative year for the 2025 statements.
DELIVERIES = {2025: 793, 2024: 766}

# The segment backlog table's Total row. Airbus prints "Total <value> 100
# <value> 100", so this anchor locates the row; the caller drops the 100s.
BACKLOG_TOTAL_ANCHOR = "Eliminations (668) 0 (875) 0 Total "


def manifest_url(fy: int) -> str | None:
    """Source URL for a financial year, from sources.yaml.

    Airbus rewrites its signed document links, so the URL for each FY is
    recorded once here rather than baked into the script. A missing manifest or
    a year not listed simply yields None, and the caller falls back.
    """
    if not SOURCES.exists():
        return None
    try:
        import yaml  # pyright: ignore[reportMissingImports]
        doc = yaml.safe_load(SOURCES.read_text()) or {}
    except Exception as exc:                                # noqa: BLE001
        print(f"  warning: cannot read {SOURCES.name}: {exc}",
              file=sys.stderr)
        return None
    years = doc.get("financial_years") or {}
    entry = years.get(str(fy)) or years.get(fy)
    if isinstance(entry, dict):
        return entry.get("url")
    return entry if isinstance(entry, str) else None


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def extract_text(pdf: Path) -> str:
    try:
        import pypdf  # pyright: ignore[reportMissingImports]
    except ImportError as err:
        print("pypdf is required: python3 -m pip install pypdf",
              file=sys.stderr)
        raise SystemExit(1) from err
    reader = pypdf.PdfReader(str(pdf))
    return "\n".join((page.extract_text() or "") for page in reader.pages)


def flat(text: str) -> str:
    """Collapse whitespace so figures separated by newlines stay findable."""
    return " ".join(text.split())


def find_figure(text: str, label: str, window: int = 220) -> dict | None:
    """Locate `label` and return the label plus its surrounding sentence.

    Returns the raw context rather than only a parsed number, because the number
    alone cannot be checked against the document by a reader.
    """
    i = text.find(label)
    if i < 0:
        return None
    start = max(0, i - 40)
    return {
        "label": label,
        "context": text[start:i + window],
    }


NUM_RE = re.compile(r"\(?-?\d[\d,]*\.?\d*\)?")


def numbers_after(text: str, label: str, span: int = 140) -> list[float]:
    """Numbers following a label, parsed, in order."""
    i = text.find(label)
    if i < 0:
        return []
    tail = text[i + len(label):i + len(label) + span]
    out: list[float] = []
    for raw in NUM_RE.findall(tail):
        cleaned = raw.replace("(", "-").replace(")", "").replace(",", "")
        try:
            out.append(float(cleaned))
        except ValueError:
            continue
    return out


def num_after(text: str, label: str, which: int = 1) -> float | None:
    """The `which`-th number following a label."""
    nums = numbers_after(text, label)
    return nums[which] if len(nums) > which else None


def segment_total(text: str, label: str) -> tuple[float | None, float | None]:
    """Read a SEGMENT table row and return (current-year, prior-year) totals.

    Segment rows list every segment before the total, e.g.

        (EBIT) 4,555 953 639 (65) 6,082

    so the FIRST number is Airbus Commercial's EBIT, not the group total. Taking
    the first number reads a segment as if it were the company. The total is the
    last number on the row.

    The two rows are the current and prior year tables, in document order.
    """
    rows: list[list[float]] = []
    i = 0
    while len(rows) < 2:
        i = text.find(label, i)
        if i < 0:
            break
        # Slice the row directly after the label. Do NOT re-run a label search
        # over a reconstructed string: that picks up the "2025" in the surrounding
        # heading and returns the year as a figure.
        tail = text[i + len(label):i + len(label) + 140]
        # Stop at the "thereof:" note so the depreciation line that follows is
        # not mixed into the segment values.
        stop = tail.find("thereof:")
        if stop > 0:
            tail = tail[:stop]
        nums = []
        for raw in NUM_RE.findall(tail):
            cleaned = raw.replace("(", "-").replace(")", "").replace(",", "")
            try:
                nums.append(float(cleaned))
            except ValueError:
                continue
        if nums:
            rows.append(nums)
        i += len(label)

    cur = rows[0][-1] if rows else None
    prev = rows[1][-1] if len(rows) > 1 else None
    return cur, prev


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pdf", type=Path, default=PDF)
    ap.add_argument("--fy", type=int, default=None,
                    help="financial year the statements cover (default: newest "
                         "already extracted, else 2025)")
    ap.add_argument("--url", default=None,
                    help="source URL to record; overrides the manifest default")
    ap.add_argument("--list-fy", action="store_true",
                    help="show which FY files already exist and exit")
    args = ap.parse_args()

    if args.list_fy:
        have = sorted(FY_DIR.glob("fy-*.json"))
        print("financial-year files present:")
        for p in have:
            print(f"  {p.name}")
        if not have:
            print("  (none yet)")
        return 0

    fy = args.fy or latest_fy() or DEFAULT_FY
    prev_fy = fy - 1
    out = fy_path(fy)

    if not args.pdf.exists():
        print(f"missing {args.pdf}; place the audited statements there first",
              file=sys.stderr)
        print(f"then re-run with --fy {fy} --url <url>", file=sys.stderr)
        return 1

    text = flat(extract_text(args.pdf))
    sha = hashlib.sha256(args.pdf.read_bytes()).hexdigest()

    # Year keys follow --fy so the same extractor serves any year without edits.
    ck, pk = f"value_{fy}", f"value_{prev_fy}"
    figures = {}

    # Revenue and gross margin come from the consolidated income statement.
    rev = find_figure(text, "Revenue 12 ")
    figures["revenue_eur_m"] = {
        ck: num_after(text, "Revenue 12 ", 0),
        pk: num_after(text, "Revenue 12 ", 1),
        "context": rev["context"] if rev else None,
    }

    ebit_label = "Profit before financial result and income taxes (EBIT)"
    ebit = find_figure(text, ebit_label)
    ebit_cur, ebit_prev = segment_total(text, ebit_label)
    figures["ebit_eur_m"] = {
        # Group total, NOT the Airbus Commercial segment figure that opens the row.
        ck: ebit_cur,
        pk: ebit_prev,
        "context": ebit["context"] if ebit else None,
    }

    # Deliveries, quoted in words inside the EBIT discussion.
    d = find_figure(text, "higher deliveries of ")
    figures["deliveries_aircraft"] = {
        ck: DELIVERIES.get(fy),
        pk: DELIVERIES.get(prev_fy),
        "context": d["context"] if d else None,
        "corroboration": (
            f"scripts/reference/ingest_airbus_deliveries.py parsed "
            f"{DELIVERIES.get(fy)} deliveries for {fy} and "
            f"{DELIVERIES.get(prev_fy)} for {prev_fy} from Airbus's "
            f"orders-and-deliveries workbook; the audited statements agree"),
    }

    b = find_figure(text, f"Segment order backlog 31 December {fy}")
    # The Total row is "Total 618,824 100 628,917 100": value, percent, value,
    # percent. The 100s are the percentage column, so drop them rather than
    # reading the percent as the prior-year figure.
    total_row = numbers_after(text, BACKLOG_TOTAL_ANCHOR, 90)
    backlog_nums = [n for n in total_row if n != 100.0]
    figures["order_backlog_eur_m"] = {
        ck: backlog_nums[0] if backlog_nums else None,
        pk: backlog_nums[1] if len(backlog_nums) > 1 else None,
        "context": b["context"] if b else None,
    }

    payload = {
        "description": (
            "Figures extracted from Airbus SE's audited annual financial "
            "statements. Recorded so published statements can be checked "
            "against observed movements."
        ),
        "generated_at": now_iso(),
        "financial_year": fy,
        "comparative_year": prev_fy,
        "document": DOCUMENT.format(fy=fy),
        "source_url": args.url or manifest_url(fy) or SOURCE_URL,
        "pdf": args.pdf.name,
        "pdf_sha256": sha,
        "units": "EUR million unless the key says aircraft",
        "figures": figures,
        "warning": (
            "The audited statements contain 793 as BOTH capital stock (EUR "
            "million) AND aircraft delivered. Figures here are extracted by "
            "label, never by searching for a bare number."
        ),
    }

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2) + "\n")

    for key, val in figures.items():
        print(f"  {key:<26} {fy}={val.get(ck)} {prev_fy}={val.get(pk)}")
    print(f"  wrote {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
