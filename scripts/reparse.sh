#!/usr/bin/env bash
# Full historical RE-PROCESS: re-ingest archive days that are already derived.
#
# Why a separate driver? backfill.sh deliberately skips any day whose parquet
# already exists, which is exactly what a re-process must override. This script
# re-downloads each day, re-parses it with the current parser (which now emits
# origin/destination), and swaps the result in only if it validates.
#
# Serial by design: one day peaks near 9.5 GB of transient disk while freeing
# ~5.9 GB after parsing, so two days cannot overlap.
#
# Resumable: completed dates are recorded in a marker file, so a kill, reboot
# or disk-guard stop resumes rather than restarting a ~46 hour run.
#
# Safe: a day's new parquet is written to *.new and only replaces the existing
# one when it looks sane (row counts close to the old day, opens in DuckDB).
# On any doubt the old day is kept and the date is reported as failed.
#
# Usage:
#   ./scripts/reparse.sh 2026-01-01 2026-12-09
#   REPARSE_LOG=/tmp/x.log ./scripts/reparse.sh 2026-06-01 2026-06-30
#   ./scripts/reparse.sh --retry-failed 2026-01-01 2026-12-09
#
# Exit: 0 ok | 1 some days failed | 2 usage

set -uo pipefail

FROM="${1:-}"
TO="${2:-}"
RETRY_FAILED=0
if [[ "${FROM}" == "--retry-failed" ]]; then
    RETRY_FAILED=1
    FROM="${2:-}"
    TO="${3:-}"
fi
if [[ -z "$FROM" || -z "$TO" ]]; then
    echo "usage: $0 [--retry-failed] <from YYYY-MM-DD> <to YYYY-MM-DD>" >&2
    exit 2
fi

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$HERE")"
cd "$ROOT" || exit 2

# Use the project venv: the validation step needs duckdb, which the system
# python3 does not have. `backfill.sh` never imports duckdb, which is why it can
# get away with plain python3; this script must not.
if [[ -z "${PYTHON:-}" && -x "$ROOT/.venv/bin/python3" ]]; then
    PY="$ROOT/.venv/bin/python3"
else
    PY="${PYTHON:-python3}"
fi

# --- site scope --------------------------------------------------------------
# The site is the SITE env var, else config/sites.yaml's default. Its data_dir
# holds this site's manifests and derived data, and its lat/lon/radius are the
# observation circle handed to the parser - so a second airport is configuration
# rather than a fork of this script.
_site="$("$PY" - <<'PYEOF'
import sys
sys.path.insert(0, "scripts/processing")
from siteconfig import active_site
s = active_site()
print(s.data_dir)
print(s.lat)
print(s.lon)
print(s.radius_km)
print(s.icao)
PYEOF
)"
SITE_DATA_DIR="$(printf '%s\n' "$_site" | sed -n 1p)"
SITE_LAT="$(printf '%s\n' "$_site" | sed -n 2p)"
SITE_LON="$(printf '%s\n' "$_site" | sed -n 3p)"
SITE_RADIUS_KM="$(printf '%s\n' "$_site" | sed -n 4p)"
SITE_ICAO="$(printf '%s\n' "$_site" | sed -n 5p)"
if [[ -z "$SITE_DATA_DIR" ]]; then
    echo "reparse: could not resolve the active site from config/sites.yaml" >&2
    exit 2
fi

LOG="${REPARSE_LOG:-$SITE_DATA_DIR/manifests/reparse.log}"
DONE="${REPARSE_DONE:-$SITE_DATA_DIR/manifests/reparse.done}"
FAILED="${REPARSE_FAILED:-$SITE_DATA_DIR/manifests/reparse.failed}"
mkdir -p "$SITE_DATA_DIR/manifests" "$SITE_DATA_DIR/derived/daily"

MIN_FREE_GB="${MIN_FREE_GB:-10}"

# Single-instance guard. Two reparses would download and write the SAME daily
# parquets concurrently, corrupting each other's *.new files and doubling the
# disk peak. This can happen easily: the job may be started by hand, by systemd,
# or left over in its own session (setsid) that systemd cannot see, so a
# `systemctl start` would not know one was already running. An exclusive lock
# keyed on the manifests directory makes the second instance exit cleanly.
LOCK="$SITE_DATA_DIR/manifests/reparse.lock"
exec 9>"$LOCK"
if ! flock -n 9; then
    echo "reparse: another reparse is already running (lock $LOCK); exiting" >&2
    printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
        "reparse: refused to start, another instance holds $LOCK" >> "$LOG"
    exit 0
fi
# The flock above is the ONLY duplicate-instance guard. There used to be a
# second check here using `pgrep -f "reparse.sh <dates>"`, and it was broken in
# a way that made the script refuse to start whenever it was launched from a
# wrapper: `pgrep -f` matches any process whose COMMAND LINE contains the
# pattern, including the shell that launched this script. A launch like
#
#     bash -c 'cd ... && ./scripts/reparse.sh 2026-01-01 2026-12-09'
#
# matches its own parent, so the guard fired against the invocation itself.
# Anchoring the regex only moved the problem: a `bash -c` wrapper still starts
# with an interpreter name. flock is the correct mechanism - it is held by the
# process, not inferred from a command line - so the pgrep check is gone.

log() { printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" | tee -a "$LOG"; }
free_gb() { df -BG --output=avail "$ROOT" | tail -1 | tr -dc '0-9'; }

touch "$DONE" "$FAILED"

if [[ "$RETRY_FAILED" == "1" ]]; then
    # Re-run only dates previously recorded as failed: clear them from the
    # done-set so the normal skip logic retries them.
    if [[ ! -s "$FAILED" ]]; then
        log "reparse: --retry-failed but no failed dates recorded; nothing to do"
        exit 0
    fi
    RETRY_LIST="$(sort -u "$FAILED")"
    : > "$FAILED"
    log "reparse: retrying $(printf '%s\n' "$RETRY_LIST" | grep -c .) failed date(s)"
else
    RETRY_LIST=""
fi

DATES=$("$PY" - "$FROM" "$TO" <<'PYEOF'
import sys
from datetime import date, timedelta
a, b = date.fromisoformat(sys.argv[1]), date.fromisoformat(sys.argv[2])
if b < a:
    sys.exit("to must not be before from")
d = a
while d <= b:
    print(d.isoformat())
    d += timedelta(days=1)
PYEOF
) || exit 2

if [[ "$RETRY_FAILED" == "1" ]]; then
    DATES="$RETRY_LIST"
fi

total=$(printf '%s\n' "$DATES" | grep -c . || true)
i=0; ok=0; skipped=0; failed=0; missing=0

log "reparse start: site $SITE_ICAO ($SITE_LAT,$SITE_LON r=${SITE_RADIUS_KM}km) $FROM -> $TO ($total day(s), min free ${MIN_FREE_GB}G)"

for ds in $DATES; do
    i=$((i + 1))
    daily="$SITE_DATA_DIR/derived/daily/$ds.parquet"
    points="$SITE_DATA_DIR/derived/daily/$ds.points.parquet"

    if grep -qx "$ds" "$DONE" 2>/dev/null; then
        skipped=$((skipped + 1))
        log "[$i/$total] $ds already reparsed, skipping"
        continue
    fi
    if [[ ! -f "$daily" ]]; then
        missing=$((missing + 1))
        log "[$i/$total] $ds has no existing parquet; use backfill.sh for new days"
        continue
    fi

    avail=$(free_gb)
    if (( avail < MIN_FREE_GB )); then
        failed=$((failed + 1))
        echo "$ds" >> "$FAILED"
        log "[$i/$total] $ds SKIPPED: only ${avail}G free (need ${MIN_FREE_GB}G)"
        continue
    fi

    log "[$i/$total] $ds starting (free ${avail}G)"

    # 1. re-download into a scratch directory.
    if ! INGEST_DATE="$ds" "$PY" scripts/adsblol/download_archive.py \
            --date "$ds" --extract --keep-parts >>"$LOG" 2>&1; then
        failed=$((failed + 1)); echo "$ds" >> "$FAILED"
        log "[$i/$total] $ds FAILED: download"
        continue
    fi
    raw_dir="$ROOT/data/raw/adsblol/2026/$ds/extracted"
    if [[ ! -d "$raw_dir" ]]; then
        failed=$((failed + 1)); echo "$ds" >> "$FAILED"
        log "[$i/$total] $ds FAILED: no extracted traces"
        continue
    fi

    # 2. parse to *.new so a failure never touches the good day.
    if ! "$ROOT/rust/trace_parser/target/release/trace_parser" \
            --in "$raw_dir" \
            --out "$points.new" \
            --daily-out "$daily.new" \
            --date "$ds" \
            --lat "$SITE_LAT" --lon "$SITE_LON" --radius-km "$SITE_RADIUS_KM" \
            --airports "$ROOT/data/reference/airports.json" \
            --airport-match-km 8 >>"$LOG" 2>&1; then
        failed=$((failed + 1)); echo "$ds" >> "$FAILED"
        rm -f "$daily.new" "$points.new"
        log "[$i/$total] $ds FAILED: parse"
        # Free the raw archive even on failure: re-downloading is the retry path.
        rm -rf "$ROOT/data/raw/adsblol/2026/$ds"
        continue
    fi

    # 3. validate the replacement before swapping it in.
    verdict=$("$PY" - "$daily" "$daily.new" <<'PYEOF'
import sys
import duckdb

old, new = sys.argv[1], sys.argv[2]
con = duckdb.connect()
try:
    old_n = con.execute("select count(*) from read_parquet(?)", [old]).fetchone()[0]
except Exception as exc:                                    # noqa: BLE001
    print(f"fail: cannot read old parquet: {exc}")
    raise SystemExit(0)
try:
    new_n = con.execute("select count(*) from read_parquet(?)", [new]).fetchone()[0]
    # The new day must carry the O/D columns this re-process exists to add.
    cols = {c[0] for c in con.execute("describe select * from read_parquet(?)", [new]).fetchall()}
except Exception as exc:                                    # noqa: BLE001
    print(f"fail: cannot read new parquet: {exc}")
    raise SystemExit(0)

if "dep_airport" not in cols or "arr_airport" not in cols:
    print("fail: new parquet is missing O/D columns")
elif new_n < max(1, int(old_n * 0.95)):
    print(f"fail: row count dropped from {old_n} to {new_n}")
else:
    print(f"ok: {old_n} -> {new_n} rows, O/D present")
PYEOF
)
    case "$verdict" in
        ok:*)
            mv -f "$daily.new" "$daily"
            mv -f "$points.new" "$points"
            ok=$((ok + 1))
            echo "$ds" >> "$DONE"
            log "[$i/$total] $ds ok (${verdict#ok: }, free $(free_gb)G)"
            ;;
        *)
            failed=$((failed + 1)); echo "$ds" >> "$FAILED"
            rm -f "$daily.new" "$points.new"
            log "[$i/$total] $ds REJECTED, old parquet kept (${verdict#fail: })"
            ;;
    esac

    # 4. free the raw archive (parts + extracted) for this day.
    rm -rf "$ROOT/data/raw/adsblol/2026/$ds"
done

log "reparse done: $ok ok, $skipped skipped, $failed failed, $missing missing, $total total"
if (( failed > 0 )); then
    log "failed dates are in $FAILED; retry with --retry-failed"
    exit 1
fi
exit 0
