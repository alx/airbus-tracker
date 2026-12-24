# LFBO industrial pipeline

The dashboard follows an observed cohort of test candidates. A case begins with a qualifying local circuit and closes on an observed departure to another airport. A later Toulouse movement reopens it. This produces a proxy for post-first-test inventory. It misses aircraft without suitable ADS-B observations and can include demonstrations or positioning flights.

## Build and migration

Run `make aggregate` then `make export` and `make site` for the default build. For the two standard builds, run `make tiers` sequentially, then `make validate` and `make verify-analytics`. They share generated directories. Publication, authentication and email delivery are separate from the build. Both builds contain the same types of files and the public build applies its date cutoff. Files served by a static host are accessible to anyone who can reach them.

The parser requires the airport index at `data/reference/airports.json`. New daily Parquet files retain takeoff and landing boundaries from full traces before clipping. The export produces `data/derived/legs/YYYY-MM-DD.parquet`. Legacy daily summaries lack intermediate movements. An ambiguous day produces separate partial endpoints, never a route from a last departure to an earlier landing. Re-ingestion is the only way to recover discarded observations.

For a small migration trial with the original archive available, run the following from the repository root. The force option replaces derived data for the requested date and follows the existing raw archive cleanup policy. Back up any irreplaceable inputs first.

```sh
make discover YEAR=2026
.venv/bin/python3 scripts/processing/ingest_day.py --date 2026-03-01 --force
make tiers
make validate
make verify-analytics
```

For another compatible archive year, use `make discover YEAR=2025` and the existing date-range backfill command. Discovery caches inventories per year. Check release format, airport index, dates and storage before large backfills. Existing backfill skips days present on disk. A complete historical rebuild can require terabytes of transfers.

## Definitions and limitations

- Archive days use UTC. Arrival times can fall on the following day. The departure date owns the leg. An overnight continuation needs adjacent archived days, a known origin and chronological timestamps less than 24 hours apart. Missing endpoints, ground samples older than 15 minutes at departure and airport distances over 8 km limit matching. Only aircraft with local observations enter the daily tier. A landing after midnight outside coverage can remain unknown.
- Full coverage describes boundary capture capability. It does not certify receiver uptime. Summary, unavailable and missing days carry different evidence. Missing observations cannot establish that an aircraft stayed on the ground. Daily legacy indicators count distinct aircraft-days. The new flight tables count individual legs.
- Entry requires a test identity on that day, a local LFBO circuit of at least five minutes, 30 prior consecutive archive days with routing data, and no earlier observed local movement for that address. The first 30 days are a warm-up. Exclude known development aircraft using dated references. Identity history retains the daily registration, address, callsign and type. Daily metadata can miss within-day changes.
- An exit is an inferred outbound event. A return reopens the case. Gross exit events can exceed unique exited aircraft. Reconciliation counts unique test aircraft per outbound day on full-trace dates. Expanded date windows can overlap and are separate from calendar-month ratios. Worldwide published deliveries and LFBO outbound candidates have different populations.
- The age distribution uses open cases. The duration percentiles use Kaplan–Meier estimates with open cases censored at the end of observation. A missing percentile means survival never crossed that threshold. Counts over 30 days and inactivity over 14 days are screening heuristics.
- The experimental forecast adds observed cohort exits this month to conditional exit probabilities for currently open cases. It pools families and uses the empirical exit hazard by age. It excludes future entrants, does not model returns and cannot predict official deliveries. It requires 60 consecutive full days, at least 20 exits and sufficient follow-up. The 14th-of-month backtest uses chronological observations and current processing rules. Historical source revisions can affect simulations. Build vintages preserve actual model runs, which can differ from public release dates.
- Alerts compare full days with at least six matching weekdays in the previous twelve weeks, excluding supplied disruptions. The threshold is the greater of three movements or 4.45 median absolute deviations. The background count is a diagnostic. Lag correlations use seven-day differences, a chronological two-thirds split and at least 30 pairs per sample. They are exploratory and do not establish causation. The final-five share uses the last five observed working days of complete months. Event recovery measures the first observed day back at the prior 14-day mean within 14 days.
- A Beluga interruption flag needs five observed intervals and an uninterrupted recent window. Silence must exceed both three days and twice the median interval. Turnaround is the time to the next observed departure under 24 hours. An airport pair does not reveal the cargo.

## Optional curated inputs

Supply a JSON object at `data/reference/industrial.json`. The following example is fictitious. Use records with verified provenance and publication rights. Omit unknown attributes. Dates use YYYY-MM-DD. A shared `airframe_id` can link a new address to an existing cohort case once the mapping is known. It does not retroactively link earlier observations. A confirmation annotation does not rewrite the observed-movement series.

```json
{
  "aircraft": [
    {
      "icao": "abcdef",
      "airframe_id": "example-1",
      "known_on": "2026-03-10",
      "valid_from": "2026-02-01",
      "valid_until": "2026-05-01",
      "source": "https://example.org/verified-record",
      "role": "production",
      "msn": "example",
      "variant": "example",
      "customer": "example",
      "engine": "example"
    }
  ],
  "calendar": {
    "2026-03-11": {
      "known_on": "2026-03-11",
      "event": "Example disruption",
      "closure": true,
      "adverse_weather": false,
      "satellite_count": 12,
      "source": "https://example.org/observation"
    }
  }
}
```

Use role `development` to exclude a known development aircraft from entry. Other optional fields include `confirmed_on` and `delivery_registration`. A satellite count is a supplied observation of parked aircraft with a different population from the test cohort. No imagery classification or automatic registry matching runs during export.

## Feeds and revisions

The dashboard reads `data/industrial.json`. Consumers can start with `api/v1/manifest.json`, resolve file keys relative to its URL and verify SHA-256 digests. Download only changed daily movement partitions. Other endpoints include `indicators/daily.csv`, `indicators/monthly.csv`, `indicators/family.csv`, `aircraft/identity-history.parquet`, `aircraft/lifecycle.json`, `alerts.json`, `briefing.json`, `revisions.json` and `forecasts/vintages.json`. Lifecycle Parquet is produced when there are cases.

Keep `data/derived/industrial-vintages/<tier>` on persistent storage between builds. Each revision maps file paths to immutable objects under `objects/<sha256>`. Deduplication limits daily partition storage. Budget disk space for changing aggregate files. The deployed history lists revisions and forecasts. Original objects remain on the build host. The watchlist and custom ageing threshold use local browser storage. Nothing is emailed automatically.

ADS-B data derives from adsb.lol under ODbL 1.0. See the repository data licence for attribution and third-party figures.

## Release verification

A successful workflow run only proves the build published; it proves nothing
about the edition of data served. Before quoting figures or republishing
derived data, verify the artifacts on each public host:

1. `<host>/airbus-tracker/<site>/data/release.json` — `tier` must be
   `public` for the public hosts; note the `release` id, `generated_at`,
   `code_commit` and `data_quality`.
2. `<host>/airbus-tracker/<site>/data/daily.json` — the newest date must be
   strictly older than the cutoff for the build date (build date − 7 days,
   exclusive, UTC).
3. Both hosts must report the same release id and tier.
4. The `sha256` values in the release metadata cover every published download
   and JSON feed; recompute the digests before redistribution (the ODbL
   machine-readable offer — see `LICENSE-DATA.md`).

The publisher (`scripts/daily_update.sh`) currently uploads the subscriber
(full-data) tier as the rolling asset, with gating deferred per a 2026-12-11
decision; the public tier is built and no-leak-gated but not published. The
edition actually served therefore depends on which tier the last publisher
run uploaded, and the Pages builder publishes whatever bundle arrives. Until
the edition boundary is enforced at publish time, verify the served tier on
the hosts rather than assuming it.

If the hosts disagree, or the served tier is not the intended one: treat the
data as unverified, do not quote figures, check
`data/manifests/daily-update.log` on the build host, and re-ingest or
re-publish as needed.

## Working calendar

The pipeline page reads the last 84 UTC dates through the industrial feed cutoff.
The comparison uses consecutive 7- or 28-day windows ending at that cutoff.
The cards show absolute changes in observed event counts. Each total requires a
finite count on every full-trace day in the window and no gaps or summary days.
For entries, each date must also have 30 preceding days of full or summary
coverage, matching the cohort eligibility rule. An earlier gap can still affect
which aircraft are known to the tracker.

Weekday means use the visible eligible dates, including observed zeroes and
flagged disruptions. The heat scale is relative to the selected measure's
visible maximum. Calendar activity alone cannot establish factory hours,
a production stoppage or a delivery. Run the checks with
`node --test tests/calendar.test.js`.

When the release lacks industrial.json, the calendar uses daily.json instead.
Only daily aircraft counts are available in this mode. Period totals count
aircraft-days, so an address can contribute once per day. Each date must have
a numeric observation. Summary coverage cannot establish individual flight legs.

## Test-to-delivery evidence (retrospective)

The briefing and `api/v1/indicators/delivery-conversion.json` reconcile eligible observed local-test cohorts with the existing Phil's Airline Fleet News first-flight and delivery records. These reports are independent of ADS-B, but are not official Airbus handovers. A candidate identity is matched only on site, programme, exact observed start date, and an explicitly reported test or customer registration. The reported customer registration, programme and manufacturer serial number must then match a delivery row at that site on or after the observed test. Duplicate or conflicting identities are withheld, not guessed. The date restriction protects against recycled test registrations; it intentionally sacrifices recall. No departure, silence or return is treated as proof of delivery.

Only cases starting inside the source/ADS-B overlap are included. 14-, 30- and 60-day denominators require the entire follow-up to fit within that overlap. Reported shares are lower bounds on documented conversions in this observed cohort, not estimated fleet production/delivery rates. Unknown or absent reference rows are not negative evidence; reference reporting can omit or misdate flights. Median elapsed days include only matched reported deliveries, so are subject to reporting and selection bias. All dates in the exported evidence are bounded by the edition's as-of date; the source is a current revised snapshot, not historically archived knowledge. The machine-readable feed retains the source URL and matched MSN, date and registration; older source snapshots without per-post URLs link to the publisher homepage; aggregate and per-aircraft fields reconcile. On missing references, the panel states unavailability. The old production.json filename remains for compatibility; the displayed first-observed candidate aircraft count is simply distinct addresses classified as test candidates, grouped by first archive sighting (not necessarily a test date). Legacy extrapolation fields are not displayed.
