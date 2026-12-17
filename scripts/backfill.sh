#!/usr/bin/env bash
# Backfill driver: ingest a list of archive days one at a time, serially.
#
# Serial is deliberate. A single day needs ~6 GB of transient disk (multipart
# parts + assembled tar + extracted traces) against ~16 GB free, so two days
# cannot overlap. Each day is processed and its raw archive deleted before the
# next begins.
#
# Resumable: any day whose daily parquet already exists is skipped, so the
# script can be killed and re-run safely. A date with no release is skipped
# with a note rather than failing the run.
#
# Usage:
#   ./scripts/backfill.sh 2026-11-25 2026-12-09
#   ./scripts/backfill.sh 2026-06-01 2026-06-30
#   BACKFILL_LOG=/tmp/x.log ./scripts/backfill.sh 2026-11-25 2026-12-09

set -uo pipefail

FROM="${1:-}"
TO="${2:-}"
if [[ -z "$FROM" || -z "$TO" ]]; then
    echo "usage: $0 <from YYYY-MM-DD> <to YYYY-MM-DD>" >&2
    exit 2
fi

PY="${PYTHON:-python3}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$HERE")"
cd "$ROOT" || exit 2

# Site scope: SITE env var, else config/sites.yaml's default. SITE=all means
# "every configured site from ONE download per day" - the adsb.lol release is
# the same global archive for every airport, and only the 30 km circle differs,
# so downloading it once per site is pure waste.
ALL_SITES=0
[[ "${SITE:-}" == "all" ]] && ALL_SITES=1

_site="$("$PY" - <<'PYEOF'
import os, sys
sys.path.insert(0, "scripts/processing")
from siteconfig import active_site, site_ids, load_site
if os.environ.get("SITE") == "all":
    print(os.path.join("data", "manifests"))   # shared log location
    print("ALL")
    for sid in site_ids():
        print(load_site(sid).derived)
else:
    s = active_site()
    print(s.data_dir)
    print(s.icao)
PYEOF
)"
SITE_DATA_DIR="$(printf '%s\n' "$_site" | sed -n 1p)"
SITE_ICAO="$(printf '%s\n' "$_site" | sed -n 2p)"
SITE_DERIVED_LIST="$(printf '%s\n' "$_site" | sed -n '3,$p')"
if [[ -z "$SITE_DATA_DIR" ]]; then
    echo "backfill: could not resolve the active site from config/sites.yaml" >&2
    exit 2
fi
[[ "$ALL_SITES" == "1" ]] && SITE_DATA_DIR="$ROOT/data"

LOG="${BACKFILL_LOG:-$SITE_DATA_DIR/manifests/backfill.log}"
mkdir -p "$SITE_DATA_DIR/manifests" "$SITE_DATA_DIR/derived/daily"

# Single-instance guard. Two backfills would download and write the SAME daily
# parquets concurrently and corrupt each other. flock is held by the process,
# so it is the reliable guard (a pgrep on the command line matches the wrapper
# that launched the script - see reparse.sh for that trap).
LOCK="$SITE_DATA_DIR/manifests/backfill.lock"
exec 9>"$LOCK"
if ! flock -n 9; then
    echo "backfill: another backfill is already running (lock $LOCK); exiting" >&2
    printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
        "backfill: refused to start, another instance holds $LOCK" >> "$LOG"
    exit 0
fi

# Minimum free space before attempting a day. A day peaks near 6 GB.
MIN_FREE_GB="${MIN_FREE_GB:-10}"

log() { printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" | tee -a "$LOG"; }

free_gb() { df -BG --output=avail "$ROOT" | tail -1 | tr -dc '0-9'; }

log "backfill start: site $SITE_ICAO $FROM -> $TO (min free ${MIN_FREE_GB}G, log $LOG)"

# Build the date list without depending on GNU date arithmetic alone.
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

total=$(printf '%s\n' "$DATES" | grep -c . || true)
i=0
ok=0; skipped=0; failed=0

for ds in $DATES; do
    i=$((i + 1))
    daily="$SITE_DATA_DIR/derived/daily/$ds.parquet"

    if [[ "$ALL_SITES" == "1" ]]; then
        have_all=1
        while IFS= read -r d; do
            [[ -z "$d" ]] && continue
            [[ -f "$d/daily/$ds.parquet" ]] || have_all=0
        done <<< "$SITE_DERIVED_LIST"
        if [[ "$have_all" == "1" ]]; then
            skipped=$((skipped + 1))
            log "[$i/$total] $ds already ingested for every site, skipping"
            continue
        fi
    elif [[ -f "$daily" ]]; then
        skipped=$((skipped + 1))
        log "[$i/$total] $ds already ingested, skipping"
        continue
    fi

    avail=$(free_gb)
    if (( avail < MIN_FREE_GB )); then
        failed=$((failed + 1))
        log "[$i/$total] $ds SKIPPED: only ${avail}G free (need ${MIN_FREE_GB}G)"
        continue
    fi

    log "[$i/$total] $ds starting (free ${avail}G)"
    ingest_args=(--date "$ds")
    [[ "$ALL_SITES" == "1" ]] && ingest_args+=(--all-sites)
    if "$PY" scripts/processing/ingest_day.py "${ingest_args[@]}" >>"$LOG" 2>&1; then
        if [[ "$ALL_SITES" == "1" ]] || [[ -f "$daily" ]]; then
            ok=$((ok + 1))
            log "[$i/$total] $ds ok ($( [[ "$ALL_SITES" == "1" ]] && echo "all sites" || du -h "$daily" | cut -f1 ) daily tier, free $(free_gb)G)"
        else
            failed=$((failed + 1))
            log "[$i/$total] $ds FAILED: no daily parquet produced"
        fi
    else
        failed=$((failed + 1))
        log "[$i/$total] $ds FAILED: ingest_day returned non-zero"
    fi
done

log "backfill done: $ok ok, $skipped skipped, $failed failed, $total total"
