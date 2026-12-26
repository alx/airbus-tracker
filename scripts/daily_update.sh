#!/usr/bin/env bash
# daily-update: incremental daily refresh of the Toulouse Airbus tracker.
#
# Steps (idempotent; log: data/manifests/daily-update.log):
#   1. refresh the adsb.lol release inventory
#   2. compute missing prod days in the current and previous archive years (upstream release, no local parquet)
#   3. ingest them via backfill.sh, serially
#   4. rebuild BOTH tiers (make tiers) - the public cutoff rolls forward
#      daily even when no new archive day lands
#   5. make validate (integrity + no-leak gate on dist/public)
#   6. publish via deploy_dist.sh when SERVE_DIR is set
#
# Safety: a non-dry run exits 3 while a backfill is in progress (no racing
# the same daily parquets). Dry-run never ingests; safe any time.
#
# Usage: ./scripts/daily_update.sh [--dry-run]
# Exit: 0 ok | 1 failure | 2 usage | 3 backfill race guard

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$HERE")"
cd "$ROOT" || exit 2

DRY=0
case "${1:-}" in
    --dry-run) DRY=1 ;;
    "") ;;
    *) echo "usage: $0 [--dry-run]" >&2; exit 2 ;;
esac

LOG="${DAILY_LOG:-$ROOT/data/manifests/daily-update.log}"
mkdir -p "$ROOT/data/manifests"
PY="${PYTHON:-python3}"
log() { printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" | tee -a "$LOG"; }

phase_start=$SECONDS
timing() {
    log "timing phase=$1 elapsed_s=$((SECONDS - phase_start))"
    phase_start=$SECONDS
}

log "daily-update start (dry-run=$DRY, log=$LOG)"

# --- 1. refresh inventory ---------------------------------------------------
# Keep checking the previous archive for delayed releases across the UTC
# boundary. Refresh the moving release pages rather than replaying old cache.
today="$(date -u +%F)" || exit 1
year="${today:0:4}"
years=("$year")
if (( year > 2026 )); then
    years=("$((year - 1))" "$year")
fi
optional_year=
if (( year > 2026 )) && [[ "${today:5}" < "01-15" ]]; then
    optional_year="$year"
fi
for archive_year in "${years[@]}"; do
    args=(--year "$archive_year" --fresh)
    if [[ "$archive_year" == "$optional_year" ]]; then
        args+=(--allow-missing-repo)
    fi
    if ! "$PY" scripts/adsblol/discover_releases.py "${args[@]}" >>"$LOG" 2>&1; then
        log "discover FAILED for $archive_year (retry later)"
        exit 1
    fi
    log "archive checked: $archive_year"
done

timing discovery

# --- 2. missing days ---------------------------------------------------------
# A day is missing when ANY configured site lacks its parquet: the adsb.lol
# release is global and every site's circle is parsed from the same file.
# The old check looked only at the default site's data/derived/daily, so once
# the default caught up, secondary sites were silently stranded behind
# (Mirabel/Mobile stuck at 2026-12-16 while Toulouse ran to 2026-12-19).
# siteconfig needs yaml, so use the pipeline venv when present.
SITE_PY="$ROOT/.venv/bin/python3"
[[ -x "$SITE_PY" ]] || SITE_PY="$PY"

# The full publisher checkout uses the assembly registry. Keep the legacy
# inventory path for standalone deployments without the processing package.
if [[ -d scripts/processing || -f config/assembly.json ]]; then
    fleet_args=(--daily)
    if [[ "$DRY" == "0" ]]; then
        if pgrep -f '^([^ ]*/)?bash [^ ]*(backfill|reparse)[.]sh( |$)' >/dev/null 2>&1; then
            log "a backfill or reparse is running; refusing to race it"
            exit 3
        fi
        fleet_args+=(--apply)
        if [[ -n "${DAILY_WORKERS:-}" ]]; then
            fleet_args+=(--workers "$DAILY_WORKERS")
        fi
    fi
    "$SITE_PY" scripts/processing/fleet_sync.py "${fleet_args[@]}" 2>&1 | tee -a "$LOG"
    fleet_rc=${PIPESTATUS[0]}
    if [[ "$fleet_rc" -eq 3 ]]; then
        log "fleet sync busy (another backfill holds the lock); skipping this refresh"
        exit 3
    fi
    if [[ "$fleet_rc" -ne 0 ]]; then
        log "fleet sync failed; stopping before build and publication"
        exit 1
    fi
else
missing_list() {
    "$SITE_PY" - "$optional_year" "${years[@]}" <<'PYEOF'
import json
import sys
from pathlib import Path

optional_year, *years = sys.argv[1:]
manifests = Path("data/manifests")
try:
    sys.path.insert(0, "scripts/processing")
    from siteconfig import site_ids, load_site
    site_daily = [load_site(sid).daily for sid in site_ids()]
except (ImportError, FileNotFoundError, ValueError):
    # No site config in this tree (minimal fixture, or a broken checkout):
    # fall back to the default site's daily dir - the pre-multisite check.
    # Production always has config/sites.yaml, so this never fires there.
    print("missing_list: site config unavailable; checking the default "
          "site only", file=sys.stderr)
    site_daily = [Path("data/derived/daily")]
for year in years:
    suffix = "" if year == "2026" else f"-{year}"
    inv_path = manifests / f"release_inventory{suffix}.json"
    try:
        inv = json.loads(inv_path.read_text())
    except FileNotFoundError:
        if year == optional_year:
            continue
        raise
    for ds, entry in sorted(inv["days"].items()):
        if (ds.startswith(f"{year}-") and "prod" in entry.get("pods", {})
                and not all((d / f"{ds}.parquet").is_file()
                            for d in site_daily)):
            print(ds)
PYEOF
}

MISSING="$(missing_list)" || { log "could not compute missing days"; exit 1; }

if [[ -z "$MISSING" ]]; then
    log "up to date: no missing prod days in ${years[*]}"
else
    mapfile -t missing_days <<<"$MISSING"
    log "${#missing_days[@]} missing prod day(s): ${missing_days[*]}"
    if [[ "$DRY" == "1" ]]; then
        log "dry-run: would ingest ${#missing_days[@]} day(s), then make tiers + validate"
        log "daily-update done (dry-run)"
        exit 0
    fi
    # --- 3. ingest (race guard: never while a backfill or reparse runs) -------
    # Match the actual script command, not the shell wrapper that launched it.
    if pgrep -f '^([^ ]*/)?bash [^ ]*backfill[.]sh( |$)' >/dev/null 2>&1; then
        log "a backfill is running; refusing to race it (exit 3, retry later)"
        exit 3
    fi
    if pgrep -f '^([^ ]*/)?bash [^ ]*reparse[.]sh( |$)' >/dev/null 2>&1; then
        log "a reparse is running; refusing to race it (exit 3, retry later)"
        exit 3
    fi
    # Pass exact eligible days. A range spanning the boundary could include
    # dates the provider hasn't released or days with only a staging pod.
    # SITE=all: one download per day feeds every site's circle (the archive
    # is global; only the 30 km filter differs). A site-only run would leave
    # the secondary sites behind again even with the fix above.
    for ds in "${missing_days[@]}"; do
        if ! SITE=all BACKFILL_LOG="$LOG" "$HERE/backfill.sh" "$ds" "$ds" >>"$LOG" 2>&1; then
            log "backfill for $ds returned non-zero; continuing"
        fi
    done
    remaining="$(missing_list)" || { log "could not recheck missing days"; exit 1; }
    if [[ -n "$remaining" ]]; then
        log "WARNING: still missing prod day(s); next run retries: ${remaining//$'\n'/ }"
    fi
fi

fi

if [[ "$DRY" == "1" ]]; then
    log "dry-run: would run make tiers + make validate (+ deploy)"
    log "daily-update done (dry-run)"
    exit 0
fi

timing ingestion

# --- 4. rebuild both tiers ----------------------------------------------------
if ! make tiers >>"$LOG" 2>&1; then
    log "make tiers FAILED"
    exit 1
fi
timing tiers
log "tiers built: dist/public + dist/subscriber"

# The tier build refreshes the dated reference feed. Score against that
# snapshot and keep aircraft-level estimates outside both publication trees.
if [[ -f config/assembly.json ]]; then
    if ! "$SITE_PY" scripts/processing/aircraft_probability.py >>"$LOG" 2>&1; then
        log "aircraft probability refresh failed"
        exit 1
    fi
fi

timing probabilities

# --- 5. validate (integrity + no-leak gate) ------------------------------------
if ! make validate >>"$LOG" 2>&1; then
    log "make validate FAILED (integrity or no-leak gate); dist kept for inspection"
    exit 1
fi
timing validation
log "validate passed"

# --- 6. Optional delayed public release. Never fall back on failure.
case "${WEEKLY_ARCHIVES:-0}" in
    0) edition=subscriber ;; # legacy full-data publication
    1)
        edition=public
        "$PY" scripts/weekly_archives.py >>"$LOG" 2>&1 || {
            log "weekly archives FAILED; publication stopped"; exit 1;
        }
        ;;
    *) log "WEEKLY_ARCHIVES must be 0 or 1"; exit 2 ;;
esac
if [[ "${PUBLISH_RELEASE:-1}" == "1" ]]; then
    if ! SRC_BUILD="$ROOT/dist/$edition" WEEKLY_ARCHIVES="${WEEKLY_ARCHIVES:-0}" "$HERE/publish_release.sh" >>"$LOG" 2>&1; then
        log "publish release FAILED"
        exit 1
    fi
    timing publication
    log "published $edition release asset and dispatched Pages deploys"
else
    log "PUBLISH_RELEASE=0; builds remain in dist/"
fi

log "daily-update done"
