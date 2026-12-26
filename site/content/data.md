---
date: 2026-12-09
title: "Data"
description: "Downloadable datasets: daily and monthly aggregates, aircraft registry, events, and schema."
---

All figures on this site are generated from the files below. They are the same
static files the charts read; no runtime backend is involved.

## Industrial briefing

The GitHub Pages build publishes two files derived from the adsb.lol summaries.

- [Rolling history (CSV)]({{< relurl "data/economic-history.csv" >}}) gives the latest and previous totals and their difference for each UTC cutoff, measure and 7-, 28- or 91-day window. Blank values indicate incomplete periods.
- [Current briefing (JSON)]({{< relurl "data/economic-brief.json" >}}) includes the weekly series, comparison periods, aircraft types and changing ICAO addresses. The latest week is compared with the median of the previous 12 weeks when at least eight are complete.

An aircraft-day is one address observed on one UTC date for a given measure.
The industrial airframe count includes ground observations. A percentage change uses the
earlier total as its denominator and is withheld when that total is zero.
The default comparison is 28 days when possible, otherwise seven.

For each date, the number of distinct test addresses in the event file must
match the daily candidate count before the site shows contributors. We split
the change into days contributed by addresses seen only in the later period,
days lost from earlier-only addresses, and the change for addresses observed
in both. We also remove the largest contributor in the direction of the
change from both periods and recalculate the difference. This checks how
dependent the headline is on one address. It cannot resolve reused addresses
or establish production rates. Historical values reflect the latest archive
revision, including backfills.

## Datasets

| File | Contents |
|---|---|
| `downloads/daily_metrics.csv` | One row per processed archive day |
| `downloads/monthly_metrics.csv` | Monthly aggregates |
| `downloads/aircraft_registry.csv` | One row per aircraft, with classification and evidence |
| `downloads/events.csv` | Detected industrial-activity events |
| `downloads/data_quality.csv` | Coverage and data-quality metrics |

## Machine-readable JSON

The site reads `indicators.json`, `daily.json`, `monthly.json`,
`aircraft.json`, `events.json`, `coverage.json`, and `quality.json` from
`/data/`. These are generated at build time from the processed datasets.

## Release versioning

Every dataset is published with a release manifest at
[`/data/release.json`]({{< relurl "/data/release.json" >}}) that records which snapshot you are
looking at, a SHA-256 checksum for each file, the processed window, and the data
quality summary.

The release id is derived from the data itself, not from the build clock or a
commit hash. Rebuilding the same data therefore yields the same id, so an id
change means the data changed. That is what makes it citable: quote the release
id and a reader can tell whether their copy matches yours.

## API

There is no query API. Every JSON feed is a static file regenerated at build
time, so the paths and schemas are stable but nothing is filtered server-side.
If you need a subset, download the file and filter it locally.

## Schema and licence

The aircraft registry, events, and metrics carry the fields documented on the
[methodology]({{< relref "methodology" >}}) page. Derived data is shared under the
**Open Database License (ODbL) 1.0**, as is the source
[adsb.lol](https://www.adsb.lol/docs/open-data/historical) archive.

## Aircraft programme comparisons

Programme counts use distinct candidate addresses per UTC date from the event file.
Sightings may include ground activity. Daily flight totals remain separate.
Version 2 lists excess sightings in differences and excluded dates in gaps.
The weekly CSV names these measures observed_addresses and sighting_days.

The [programme view]({{< relurl "programmes/" >}}) compares consecutive 28-day periods.
[Programme JSON]({{< relurl "data/programmes.json" >}}) includes the type mapping, current addresses, follow-up counts and unverified dates.
The [weekly CSV]({{< relurl "data/programme-weeks.csv" >}}) has one row per programme, week and follow-up interval.
Weekly totals repeat across its four intervals. Select one interval before summing weekly activity.
The all-candidates group includes all other rows. A blank is unavailable, while zero is a measured count.
