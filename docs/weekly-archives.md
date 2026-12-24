# Weekly downloads and paid access

## Offer

Keep the public dashboard, methodology, data-quality notes and historical downloads free. In delayed mode the existing public site rolls daily with seven days withheld. Its weekly ZIPs open at 00:00 UTC seven days after the week closes, on the next successful build. A Monday 14–Sunday 20 December 2026 week closes on 21 December and becomes public on 28 December. The subscriber archive is eligible on 21 December, subject to source availability. A late feed can shorten the actual lead.

The subscriber pilot offers earlier access, machine-readable comparisons, analyst interpretation and support. Start with aerospace suppliers and aviation researchers. Measure whether readers use the lead time and return weekly before setting prices. Treat “alpha” as a hypothesis. Save dated snapshots and test whether changes in candidate counts add information beyond seasonal baselines and already published deliveries. Report the sample, forecast error and revisions before making predictive claims.

## Generate and inspect locally

After both tiers are built, run from the project root:

    python3 scripts/weekly_archives.py

For a complete publisher rehearsal without upload or dispatch:

    WEEKLY_ARCHIVES=1 PUBLISH_RELEASE=0 ./scripts/daily_update.sh

The latter updates inventories, ingests missing days and rebuilds both editions. Use the publisher environment with project dependencies. Each site gets its own catalogue:

- dist/public/<site>/weekly/ contains a browsable index.html, index.json with SHA-256 checksums and omitted week starts, and ZIPs named <site>-YYYY-MM-DD.zip by Monday. The deployed path is /airbus-tracker/<site>/weekly/.
- dist/weekly-private/<site>/ contains the separate subscriber catalogue. Keep this directory and dist/subscriber outside any public server, CDN origin, Pages artifact and public release. The private directory name alone provides no access control.
- Each ZIP contains daily.csv, summary.json and LICENSE.txt. The subscriber ZIP adds signals.json with previous-week and four-week comparisons and candidate test aircraft-days per 1,000 area aircraft-days. No raw tracks, identity records, third-party stories or prospective delivery matches are bundled.
- Counts are aircraft-days. Blank comparisons are JSON null when inputs are missing or a denominator is zero. Beluga applies only at Toulouse. Each week needs all seven days of usable counts. The first partial calendar week is omitted. Regeneration replaces managed catalogues from current inputs, so backfills can change checksums. Retain each first-published vintage privately for backtesting.

## Rollout

1. Rehearse locally. Compare both catalogues and inspect archive contents. Run the existing public-bundle and no-leak checks. Audit other surfaces including raw GitHub history, public release assets, aircraft pages, reference files, maps and API snapshots. Previously published full data cannot be recalled. The bundle validator checks listed files and dates, not every embedded value.
2. Keep WEEKLY_ARCHIVES=1 in the publisher service environment for delayed publication. With PUBLISH_RELEASE enabled the normal job validates the tarball before upload and sends only dist/public to both hosts. Check the release tier, latest UTC date, ZIP checksums and catalogue on both deployed hosts. The legacy default still publishes full data. Before onboarding customers, retire that default and manual full-data publication paths. On failure suspend uploads with PUBLISH_RELEASE=0 and restore a verified public bundle. Do not revert to full publication.
3. Put subscriber ZIPs in private object storage. Authenticate each request, check subscription status server-side, issue short-lived signed URLs and prevent public caching. Test anonymous, expired, cancelled and active accounts. Reconcile cancellations and renewals via verified billing webhooks. This PR provides local assets only. It does not configure storage, payments, authentication or email.
4. Add independently reconciled delivery cohorts, programme-specific delays and analyst alerts after checking identity accuracy, reference permissions and point-in-time evidence. Keep unmatched cases explicit. Track drift and delivery evidence coverage by programme.

Follow [the repository data licence](../LICENSE-DATA.md). Retain attribution, ODbL rights and the corresponding machine-readable database offer for recipients with each edition. Review that offer before selling access. Sell timeliness, service and analysis without promising exclusive ownership or restricting redistribution of covered data.
