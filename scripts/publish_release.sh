#!/usr/bin/env bash
# publish_release.sh: publish the toulouse public-tier build to
# alx/girard-davila.net as a rolling GitHub release asset. deploy.yml fetches
# this asset at Pages-deploy time and places it at
# public/toulouse-airbus-monitoring/ (the site deploys via Actions from main;
# gh-pages is not served).
#
# Env overrides:
#   GIRARD_REPO            repo slug (default alx/girard-davila.net)
#   SRC_BUILD              build to publish (default $ROOT/dist/public)
#   TOULOUSE_RELEASE_TAG   rolling release tag (default toulouse-build)
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$HERE")"
REPO="${GIRARD_REPO:-alx/girard-davila.net}"
SRC="${SRC_BUILD:-$ROOT/dist/public}"
TAG="${TOULOUSE_RELEASE_TAG:-toulouse-build}"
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