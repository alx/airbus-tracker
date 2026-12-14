#!/usr/bin/env bash
# daily-update: incremental daily refresh of the Toulouse Airbus tracker.
#
# Steps (idempotent; log: data/manifests/daily-update.log):
#   1. refresh the adsb.lol release inventory
#   2. compute missing 2026 prod days (upstream release, no local parquet)
#   3. ingest them via the resumable backfill.sh range machinery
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

log "daily-update start (dry-run=$DRY, log=$LOG)"

# --- 1. refresh inventory ---------------------------------------------------
if ! "$PY" scripts/adsblol/discover_releases.py >>"$LOG" 2>&1; then
    log "discover FAILED; inventory not refreshed (retry later)"
    exit 1
fi
log "inventory refreshed"

# --- 2. missing days ---------------------------------------------------------
missing_list() {
    "$PY" - <<'PYEOF'
import json
from pathlib import Path

root = Path(".").resolve()
inv_path = root / "data/manifests/release_inventory.json"
if not inv_path.exists():
    raise SystemExit("no release_inventory.json; run discover first")
inv = json.loads(inv_path.read_text())
days = inv.get("days", {})
have = {p.name[:-len(".parquet")]
        for p in (root / "data/derived/daily").glob("*.parquet")
        if ".points." not in p.name}
for d in sorted(days):
    if d.startswith("2026") and "prod" in days[d].get("pods", {}) \
            and d not in have:
        print(d)
PYEOF
}

MISSING="$(missing_list)" || { log "could not compute missing days"; exit 1; }

if [[ -z "$MISSING" ]]; then
    log "up to date: no missing 2026 prod days"
else
    count="$(printf '%s\n' "$MISSING" | grep -c .)"
    from_d="$(printf '%s\n' "$MISSING" | head -1)"
    to_d="$(printf '%s\n' "$MISSING" | tail -1)"
    log "$count missing day(s) in range $from_d..$to_d (processed days skip)"
    if [[ "$DRY" == "1" ]]; then
        log "dry-run: would ingest $count day(s), then make tiers + validate"
        log "daily-update done (dry-run)"
        exit 0
    fi
    # --- 3. ingest (race guard: never while a backfill or reparse runs) -------
    if pgrep -f "backfill.sh 2026" >/dev/null 2>&1; then
        log "a backfill is running; refusing to race it (exit 3, retry later)"
        exit 3
    fi
    # A reparse re-ingests the same daily parquets this run would touch, so it
    # must exclude a daily update for its whole duration (up to ~46 h).
    if pgrep -f "reparse.sh" >/dev/null 2>&1; then
        log "a reparse is running; refusing to race it (exit 3, retry later)"
        exit 3
    fi
    if ! BACKFILL_LOG="$LOG" "$HERE/backfill.sh" "$from_d" "$to_d" >>"$LOG" 2>&1; then
        log "backfill range returned non-zero; continuing to tier rebuild"
    fi
    after="$(missing_list | grep -c . || true)"
    log "ingest pass complete; still missing: $after day(s)"
    (( after > 0 )) && log "WARNING: $after day(s) still missing (no release, disk guard, or ingest failure); next run retries"
fi

if [[ "$DRY" == "1" ]]; then
    log "dry-run: would run make tiers + make validate (+ deploy)"
    log "daily-update done (dry-run)"
    exit 0
fi

# --- 4. rebuild both tiers ----------------------------------------------------
if ! make tiers >>"$LOG" 2>&1; then
    log "make tiers FAILED"
    exit 1
fi
log "tiers built: dist/public + dist/subscriber"

# --- 5. validate (integrity + no-leak gate) ------------------------------------
if ! make validate >>"$LOG" 2>&1; then
    log "make validate FAILED (integrity or no-leak gate); dist kept for inspection"
    exit 1
fi
log "validate passed"

# --- 6. publish the FULL-data (subscriber) tier as the rolling release asset
#         that deploy.yml fetches at Pages-deploy time. Gating (the lag public
#         tier) is deferred per user 2026-12-11, so the live site serves all
#         data; the public tier is still built + no-leak-gated in step 5 but is
#         not published. Gated by PUBLISH_RELEASE (default 1).
if [[ "${PUBLISH_RELEASE:-1}" == "1" ]]; then
    if ! SRC_BUILD="$ROOT/dist/subscriber" "$HERE/publish_release.sh" >>"$LOG" 2>&1; then
        log "publish release FAILED"
        exit 1
    fi
    log "published FULL-data release asset (deploy.yml deploys it at next run / 05:30 UTC schedule)"
else
    log "PUBLISH_RELEASE=0; builds remain in dist/"
fi

log "daily-update done"
exit 0