#!/usr/bin/env bash
# publish_release.sh: publish the toulouse build to alx/girard-davila.net as a
# rolling GitHub release asset, then TRIGGER THE DEPLOY.
#
# deploy.yml fetches this asset at Pages-deploy time and places it at
# public/toulouse-airbus-monitoring/ (the site deploys via Actions from main;
# gh-pages is not served).
#
# Uploading the asset alone does NOT publish anything: the workflow runs on a
# 05:30 UTC schedule or a manual dispatch. A publish without a dispatch sits
# undeployed until the next scheduled run, which is exactly how one build sat
# stale for 16 hours. So the dispatch is part of publishing, not a separate
# step someone has to remember.
#
# TWO consumers read this asset and serve TWO Pages sites, so BOTH must be
# dispatched: alx/girard-davila.net (deploy.yml -> public/airbus-tracker/)
# and alx/airbus-tracker (pages.yml/build_pages.py -> GitHub Pages). The
# tracker's own 05:37 schedule is a backstop, not a guarantee - a scheduled
# run can be skipped by the provider, which left github.io a day behind
# gd.net on 2026-12-22.
#
# Env overrides:
#   GIRARD_REPO            repo slug (default alx/girard-davila.net)
#   SRC_BUILD              build to publish (default $ROOT/dist/public)
#   TOULOUSE_RELEASE_TAG   rolling release tag (default toulouse-build)
#   DEPLOY_WORKFLOW        workflow name to dispatch (default "Deploy to GitHub Pages")
#   TRACKER_REPO           second consumer repo (default alx/airbus-tracker)
#   TRACKER_WORKFLOW       its workflow name (default "Deploy LFBO tracker")
#   NO_DEPLOY=1            upload only, skip the deploy dispatches
#   DEPLOY_TIMEOUT         seconds to wait for each deploy (default 600)
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$HERE")"
REPO="${GIRARD_REPO:-alx/girard-davila.net}"
TRACKER_REPO="${TRACKER_REPO:-alx/airbus-tracker}"
SRC="${SRC_BUILD:-$ROOT/dist/public}"
TAG="${TOULOUSE_RELEASE_TAG:-toulouse-build}"
WORKFLOW="${DEPLOY_WORKFLOW:-Deploy to GitHub Pages}"
TRACKER_WORKFLOW="${TRACKER_WORKFLOW:-Deploy LFBO tracker}"
ASSET="toulouse-airbus-monitoring.tar.gz"
STAGE="$(mktemp -d)"

[[ -d "$SRC" ]] || { echo "publish: missing build $SRC (run make tier-public)" >&2; exit 1; }
command -v gh >/dev/null || { echo "publish: gh CLI required" >&2; exit 1; }

echo "publish: tarring $SRC"
tar -czf "$STAGE/$ASSET" -C "$SRC" .

# Verify the actual upload before either public host can consume it.
if [[ "${WEEKLY_ARCHIVES:-0}" == "1" ]]; then
    cutoff="$(date -u -d '7 days ago' +%F)"
    "${PYTHON:-$ROOT/.venv/bin/python3}" "$HERE/validation/validate_public_bundle.py" \
        "$STAGE/$ASSET" --tier public --cutoff "$cutoff"
fi

# Rolling release: create once (tag anchored at main), then replace the asset.
if ! gh release view "$TAG" --repo "$REPO" >/dev/null 2>&1; then
    gh release create "$TAG" --repo "$REPO" --target main \
        --title "Toulouse tracker build (rolling)" \
        --notes "Rolling asset consumed by deploy.yml; updated by the scheduled daily pipeline. Do not delete."
fi
gh release upload "$TAG" "$STAGE/$ASSET" --repo "$REPO" --clobber

echo "publish: $ASSET -> $REPO@$TAG ($(du -h "$STAGE/$ASSET" | cut -f1))"
rm -rf "$STAGE"

if [[ "${NO_DEPLOY:-0}" == "1" ]]; then
    echo "publish: NO_DEPLOY=1; asset uploaded but NO deploy was dispatched."
    echo "publish: both live sites still serve the PREVIOUS build until their"
    echo "publish: workflows run (dispatch each, or wait for the schedules)."
    exit 0
fi

# --- dispatch the deploys -----------------------------------------------------
# Record each repo's newest run id BEFORE dispatching, so the waits cannot
# attach to an older completed run and report success for the wrong build.
# Dispatch both first, then wait: a failure on one site must not prevent the
# other site's dispatch.
previous_gd="$(gh run list --repo "$REPO" --workflow "$WORKFLOW" --limit 1 \
               --json databaseId --jq '.[0].databaseId // 0' 2>/dev/null || echo 0)"
previous_tracker="$(gh run list --repo "$TRACKER_REPO" --workflow "$TRACKER_WORKFLOW" --limit 1 \
               --json databaseId --jq '.[0].databaseId // 0' 2>/dev/null || echo 0)"

echo "publish: dispatching '$WORKFLOW' on $REPO"
gh workflow run "$WORKFLOW" --repo "$REPO" --ref main

echo "publish: dispatching '$TRACKER_WORKFLOW' on $TRACKER_REPO"
gh workflow run "$TRACKER_WORKFLOW" --repo "$TRACKER_REPO" --ref main

wait_deploy() {
    local repo="$1" workflow="$2" previous="$3" label="$4"
    local run_id="" _
    for _ in $(seq 1 30); do
        sleep 4
        run_id="$(gh run list --repo "$repo" --workflow "$workflow" --limit 1 \
                    --json databaseId --jq '.[0].databaseId // 0' 2>/dev/null || echo 0)"
        [[ -n "$run_id" && "$run_id" != "0" && "$run_id" != "$previous" ]] && break
        run_id=""
    done
    if [[ -z "$run_id" ]]; then
        echo "publish: $label: could not confirm a new deploy run started." >&2
        echo "publish: check: gh run list --repo $repo --workflow '$workflow'" >&2
        return 1
    fi
    echo "publish: $label waiting for deploy run $run_id (up to ${DEPLOY_TIMEOUT:-600}s)"
    if gh run watch "$run_id" --repo "$repo" --exit-status \
            --interval 10 >/dev/null 2>&1; then
        echo "publish: $label deploy $run_id succeeded; live site updated."
        return 0
    fi
    echo "publish: $label deploy $run_id FAILED (or timed out). The asset is" >&2
    echo "publish: uploaded but that site may still serve the previous build." >&2
    echo "publish:   gh run view $run_id --repo $repo --log-failed" >&2
    return 1
}

rc=0
wait_deploy "$REPO" "$WORKFLOW" "$previous_gd" "girard-davila.net" || rc=1
wait_deploy "$TRACKER_REPO" "$TRACKER_WORKFLOW" "$previous_tracker" "github.io" || rc=1
exit "$rc"
