---
date: 2026-12-09
title: "Data"
description: "Downloadable datasets: daily and monthly aggregates, aircraft registry, events, and schema."
---

All figures on this site are generated from the files below. They are the same
static files the charts read; no runtime backend is involved.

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
