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
# Env overrides:
#   GIRARD_REPO            repo slug (default alx/girard-davila.net)
#   SRC_BUILD              build to publish (default $ROOT/dist/public)
#   TOULOUSE_RELEASE_TAG   rolling release tag (default toulouse-build)
#   DEPLOY_WORKFLOW        workflow name to dispatch (default "Deploy to GitHub Pages")
#   NO_DEPLOY=1            upload only, skip the deploy dispatch
#   DEPLOY_TIMEOUT         seconds to wait for the deploy (default 600)
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$HERE")"
REPO="${GIRARD_REPO:-alx/girard-davila.net}"
SRC="${SRC_BUILD:-$ROOT/dist/public}"
TAG="${TOULOUSE_RELEASE_TAG:-toulouse-build}"
WORKFLOW="${DEPLOY_WORKFLOW:-Deploy to GitHub Pages}"
ASSET="toulouse-airbus-monitoring.tar.gz"
STAGE="$(mktemp -d)"

[[ -d "$SRC" ]] || { echo "publish: missing build $SRC (run make tier-public)" >&2; exit 1; }
command -v gh >/dev/null || { echo "publish: gh CLI required" >&2; exit 1; }

echo "publish: tarring $SRC"
tar -czf "$STAGE/$ASSET" -C "$SRC" .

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
    echo "publish: NO_DEPLOY=1; asset uploaded but the deploy was NOT dispatched."
    echo "publish: the live site still serves the PREVIOUS build until deploy.yml runs."
    exit 0
fi

# --- dispatch the deploy -----------------------------------------------------
# Record the newest run id before dispatching, so the wait below cannot attach
# to an older completed run and report success for the wrong build.
previous="$(gh run list --repo "$REPO" --workflow "$WORKFLOW" --limit 1 \
            --json databaseId --jq '.[0].databaseId // 0' 2>/dev/null || echo 0)"

echo "publish: dispatching '$WORKFLOW' on $REPO"
gh workflow run "$WORKFLOW" --repo "$REPO" --ref main

run_id=""
for _ in $(seq 1 30); do
    sleep 4
    run_id="$(gh run list --repo "$REPO" --workflow "$WORKFLOW" --limit 1 \
                --json databaseId --jq '.[0].databaseId // 0' 2>/dev/null || echo 0)"
    [[ -n "$run_id" && "$run_id" != "0" && "$run_id" != "$previous" ]] && break
    run_id=""
done

if [[ -z "$run_id" ]]; then
    echo "publish: asset uploaded, but could not confirm a new deploy run started." >&2
    echo "publish: check: gh run list --repo $REPO --workflow '$WORKFLOW'" >&2
    exit 1
fi

echo "publish: waiting for deploy run $run_id (up to ${DEPLOY_TIMEOUT:-600}s)"
if gh run watch "$run_id" --repo "$REPO" --exit-status \
        --interval 10 >/dev/null 2>&1; then
    echo "publish: deploy $run_id succeeded; live site updated."
else
    echo "publish: deploy $run_id FAILED (or timed out). The asset is uploaded" >&2
    echo "publish: but the live site may still serve the previous build. Inspect:" >&2
    echo "publish:   gh run view $run_id --repo $REPO --log-failed" >&2
    exit 1
fi