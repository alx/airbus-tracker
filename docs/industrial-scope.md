# Industrial aircraft retention

The unit of selection is an ICAO address on one UTC date at one airport.
An ordinary airline appearance the following day does not inherit eligibility.
A qualifying day keeps the summary and all its fixes, including taxiing before
the first test callsign. A day with only unrelated aircraft counts as zero.
The source coverage flags still describe the pre-filter movement evidence.

Selection uses strong registration and callsign prefixes in
`config/classification_rules.yaml`, dedicated Beluga types, additional
site-specific candidate prefixes in `scripts/processing/industrial_scope.py`,
and exact date, registration and site matches from serial-numbered delivery
and first-flight feeds. These are candidate signals. Prefixes can overlap
with unrelated operations, mixed days can include other legs, and unlabelled
airframes or customer ferries can be missed. Aircraft type alone does not
qualify a passenger jet. Review candidate coverage by site before compaction,
especially for manufacturers with sparse labels. Late evidence may require
re-ingesting a previously reduced day from the original archive.

## Publisher transition

1. Build with `make tiers` and run `make validate`. The first run projects
   historical inputs into a private `derived/industrial-daily` directory per
   published site. This needs some temporary extra space. The view reuses
   unchanged inputs and hard-links already filtered pairs on the same
   filesystem. Both editions still apply their normal date cutoffs.
2. While the publisher and backfill are idle, run `make industrial-preview`.
   It validates one filtered pair at a time and prints cumulative logical bytes
   saved. Unmarked, size-mismatched and already reduced pairs are skipped.
   This estimate excludes generated website assets and filesystem overhead.
3. **Optional irreversible step.** After verifying a backup or archive access,
   run `make industrial-compact` in a maintenance window. It takes the fleet
   lock and replaces eligible pairs across all configured sites, updating
   the checkpoint last. If interrupted, check `make fleet-verify` and repair
   any incomplete dates through the normal fleet queue before resuming.
4. Rebuild and validate both tiers. Compare disk usage with `du -sh data dist`.
   Existing immutable API vintages, unrelated caches and external backups
   are untouched. Changes in historical counts reflect the narrower sample.

Normal fleet parses reduce staged files before promotion. Source downloads,
extraction and initial Rust trace scans still cover the global archive.
The savings apply to retained data, downstream processing and generated assets.
