# Release boundary: which edition a public host may serve

Status: **proposal + gate**. This document and the accompanying validator do
**not** change any production path. Wiring the gate in is a deliberate,
sequenced migration described below, because the edition semantics are an
open product decision and the consumers live in two repositories.

## The finding

The rolling release asset `toulouse-build` (in `alx/girard-davila.net`) is the
single data artifact consumed by **two public hosts**:

| Consumer | Repository | What it does with the asset |
|---|---|---|
| `www.girard-davila.net/airbus-tracker/` | `alx/girard-davila.net` `.github/workflows/deploy.yml` | downloads the asset, extracts it to `public/airbus-tracker/`, deploys |
| `alx.github.io/airbus-tracker/` | `alx/airbus-tracker` `.github/workflows/pages.yml` | downloads the asset, runs `scripts/build_pages.py`, which unpacks it to `dist/pages/` and deploys |

The publisher is `scripts/daily_update.sh` (step 6). It currently uploads
**`dist/subscriber`** — the full-data tier — as the rolling asset, with the
comment that gating (the lagged public tier) is *deferred per a 2026-12-11
decision, so the live site serves all data*. The public tier is still built and
no-leak-gated in step 5, but it is **not** published.

Neither consumer verifies which edition the asset carries. `build_pages.py`
unpacks whatever arrives; `girard-davila.net`'s deploy extracts whatever
arrives. So the edition actually served on a public host depends entirely on
which tier the last publisher run happened to upload — nothing checks it.

This is the mismatch: **a publisher that uploads the subscriber tier into an
asset that two public hosts treat as public.** A source-level finding like this
does not by itself prove what the whole live site serves at any instant; the
verification steps below are how an operator establishes it.

## Offline reproduction

With a synthetic subscriber-edition bundle (no real data):

- `scripts/build_pages.py <bundle>` exits 0 and unpacks it to `dist/pages/` —
  no edition check, no refusal.
- `scripts/validation/validate_public_bundle.py <bundle> --tier public` exits
  1: `REJECT: testsite: tier is 'subscriber', expected 'public'`.

The gate catches what the builder silently accepts.

## Current live state (2026-12-19)

- The rolling asset is the **public** tier (`release r7d66b35fab2b`, generated
  2026-12-17T16:01Z) — a portal-migration re-publish, not a publisher run.
- The next successful `daily_update.sh` run will re-upload the **subscriber**
  tier, changing what the public hosts serve, with no check either way.
- The 2026-12-19 05:00 daily run refused to race the in-progress backfill
  (exit 3) and did not publish.

## What this PR adds

- `scripts/validation/validate_public_bundle.py` — a fail-closed validator.
  It rejects: wrong or unknown tier; missing or malformed `release.json` or
  `api/v1/manifest.json`; tier disagreement between the two metadata
  documents; a missing or unexpected site; an undeterminable cutoff; any
  observed date not strictly older than the cutoff; and any byte-count or
  sha256 mismatch against the recorded inventory. On success it writes a
  **receipt**.
- `tests/test_validate_public_bundle.py` — 19 synthetic accept/reject tests.
  No real (and in particular no subscriber) bundle is used as a fixture.
- This document.

The validator is standalone. It is **not** wired into `build_pages.py`,
`daily_update.sh`, or `girard-davila.net`'s deploy. Until it is, it changes
nothing in production.

## The receipt

On success the validator writes a JSON receipt recording, per site: tier,
release id, code commit, cutoff, observed window, the number of files
verified, and a digest over the verified asset inventory. It is intended to be
recorded at **briefing generation time** (see migration step 5) so a brief can
state which edition it was built from.

What the receipt proves: *these checks passed against this bundle at this
time.* What it does **not** prove, and the receipt says so explicitly:

- that the data is exact (the release id is content-derived, not a guarantee);
- that the bundle is licence-compliant (that is the `LICENSE-DATA.md`
  release gate, a separate concern);
- full-commit provenance (the bundle records only a short SHA today);
- upstream source provenance (the bundle does not yet record its upstream
  source manifests — see migration step 2).

## Required migration (not done here)

Sequenced so nothing public changes until the edition decision is made.

1. **Decide the edition contract.** Either (a) public hosts serve the lagged
   public tier and the asset must be public-tier, or (b) gating stays deferred
   and the asset is explicitly a full-data artifact that public hosts are
   *allowed* to serve in full. Today it is (b) in practice with (a)'s
   metadata, which is the ambiguity. The decision must be recorded before the
   gate is wired in, or the gate will reject the publisher's own output.

2. **Extend the edition metadata (additive, backward-compatible).**
   `build_release_manifest.py` should record in `release.json`: the effective
   `cutoff`, the **full** commit SHA (not only the short one), and an upstream
   source manifest (the archive dates/versions the bundle was built from). The
   validator already reads a `cutoff` field when present and falls back to
   `--cutoff`; the other fields close the receipt's provenance gaps.

3. **Wire the gate into the Pages builder.** After (1) and (2), `build_pages.py`
   should run `validate_public_bundle.py` against the downloaded asset and
   refuse to publish on a non-zero exit. This is the "validate before it
   enters public Pages output" step. It is intentionally not done in this PR.

4. **Mirror the gate in `alx/girard-davila.net` (separate repository — not
   edited here).** That deploy should run the same validator before extracting
   the asset. Because it is a different repo, the migration is: vendor
   `validate_public_bundle.py` (or fetch it at a pinned commit) into that
   workflow, invoke it with `--expected-sites toulouse mirabel mobile --tier
   <contract-edition>` before the `tar -xzf` step, and fail the deploy on a
   non-zero exit. No change to that repository is made by this PR.

5. **Record the receipt at briefing generation.** `generate_briefing.py` (or
   the publish step) should invoke the validator and store the receipt beside
   the briefing, so every published brief can name the edition and inventory
   digest it was built from.

## Post-backfill verification checklist

After the full-year ingest completes, before trusting any public figure:

- [ ] `release.json` on **both** hosts reports the same `release` id and the
      intended `tier`.
- [ ] The newest date in `daily.json` is strictly older than the cutoff for the
      build date (public tier), on both hosts.
- [ ] `data_quality.days_processed` matches the expected span for each site
      (Toulouse ~full year; Mirabel/Mobile gap closed).
- [ ] Every file in the release/manifest inventory re-computes to its recorded
      sha256 (run the validator against the live asset).
- [ ] The receipt's inventory digest matches a fresh validation of the asset.
- [ ] Coverage gaps that remain are labelled as gaps, not zeroes, on the site.
- [ ] A green Pages workflow is treated as "published", never as "correct".