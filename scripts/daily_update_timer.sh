#!/usr/bin/env bash
# Timer wrapper for daily_update.sh: runs the pipeline, then alerts on real
# failures only. Exit 3 (backfill race guard) is a quiet skip - the next
# timer fire retries. Exits 0/1 for systemd.
set -uo pipefail

# Derive ROOT from this script's own location rather than hardcoding an
# absolute path. The project moved once already and a hardcoded path silently
# broke the nightly pipeline; this cannot go stale when it moves again.
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WEBHOOK="${TOULOUSE_ALERT_WEBHOOK:-}"

alert() {
    if [[ -n "$WEBHOOK" ]]; then
        /usr/bin/curl -sf -X POST -H 'Content-Type: application/json' \
            -d "{\"content\": \"$1\"}" "$WEBHOOK" >/dev/null 2>&1 \
            || echo "alert delivery failed" >&2
    else
        echo "TOULOUSE_ALERT_WEBHOOK unset; failure not delivered" >&2
    fi
}

cd "$ROOT" || { alert "toulouse daily-update: cannot cd to $ROOT"; exit 1; }
./scripts/daily_update.sh
rc=$?
case "$rc" in
    0) echo "daily-update ok" ;;
    3) echo "daily-update skipped (backfill running; next fire retries)" ;;
    2) alert "toulouse daily-update: usage error"; exit 1 ;;
    *) alert "toulouse daily-update FAILED (exit $rc) - check data/manifests/daily-update.log"; exit 1 ;;
esac
exit 0