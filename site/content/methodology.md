---
date: 2026-12-09
title: "Methodology"
description: "How the data is collected, processed, classified, and what it can and cannot show."
---

> **Independent status.** This is an independent research project. It is not
> affiliated with, endorsed by, or operated by Airbus or {{< param "airportName" >}}
> Airport. All analysis is derived from publicly available ADS-B observations.

## Data source

Aircraft observations come from the **adsb.lol historical archive**
(`globe_history_2026`), a daily worldwide record of ADS-B and MLAT positions.
Each daily release is a multipart tar archive containing one gzip-compressed
JSON trace file per aircraft, plus an aircraft reference database.

The dataset is published under the **Open Database License (ODbL) 1.0**. The
derived database and related outputs are shared under the same licence. This
site does not claim ownership of the original observations.

## Trace format

Each trace file holds an ICAO hex, registration, type, description, a base
timestamp, and an array of position points. Each point carries a relative
timestamp, latitude, longitude, altitude (or `"ground"`), ground speed, track,
a flags bitfield, vertical rate, an optional aircraft-detail object, and a
position source (`adsb_icao`, `mlat`, and others).

## Processing

1. **Discovery** — available daily releases are enumerated from the archive.
2. **Download** — multipart parts are reassembled and verified; downloads are
   resumable.
3. **Parse** — a Rust extractor reads the gzip-compressed traces, applies the
   geographic filter, and keeps only points inside the configured areas.
4. **Daily tier** — points are collapsed to one row per aircraft per day.
5. **Classification** — each aircraft is classified against version-controlled
   rules (see below).
6. **Metrics** — daily and monthly aggregates are computed.

The full 2026 archive is about 1.2 TB; the pipeline processes it one day at a
time and discards each raw archive after parsing, so no machine needs the full
dataset at once.

## Geographic areas

Areas are editable configuration, not hard-coded. The primary area is a
configurable radius around {{< param "airportName" >}} ({{< param "icao" >}}); a wider observation area
and nearby airfields are configured separately so their traffic is not
misattributed to LFBO. Geographic tests use great-circle distance, not
rectangular latitude/longitude bounds.

## Classification

Aircraft are classified from multiple independent signals — registration
prefix, callsign prefix, and aircraft type — combined into a confidence level:

- **CONFIRMED** — two or more independent strong signals.
- **HIGH** — one strong signal plus corroborating context.
- **PROBABLE** — a single strong signal.
- **POSSIBLE** — weak evidence only.
- **UNKNOWN** — insufficient evidence.

Every classification carries an explicit evidence string. An Airbus-built
airliner in ordinary service is reported as context, **not** as industrial
activity.

## Limitations

- ADS-B coverage is incomplete. The absence of a recorded observation does not
  establish the absence of aircraft activity.
- "First observed" means first observed **in the available dataset**, not a
  first-ever flight. An aircraft may have flown elsewhere previously.
- ADS-B observations do not prove aircraft completion, factory output, customer
  delivery, or manufacturing milestones.
- Candidate test flights are observed local flight patterns, not official
  Airbus flight-test records.

## Published figures are kept separate

Airbus publishes its own production targets, delivery counts and backlog. Those
figures live on a separate [reference page]({{< relref "reference" >}}) and are
deliberately kept apart from everything measured on this site.

The reason is that the two kinds of number cannot be compared. This project
counts aircraft observed around {{< param "siteName" >}}; Airbus counts aircraft built. An
observation is a movement, not a production event, so no observed figure here can
confirm or refute a published one.

This site does compare the two in one narrow place: it checks whether the
rhythm of observed ferry-outs tracks Airbus's published delivery rhythm. That
comparison is reported as a statement about **this dataset's coverage**, never as
a verdict on Airbus's numbers, and it is labelled as such wherever it appears.

## Time zone

Every timestamp on this site is **UTC**. Daily figures are grouped by UTC date,
so a "day" means the same thing at every site and stays comparable with the
adsb.lol archive, which is keyed on UTC dates.

This site's local time zone is **{{< param "timezone" >}}**
(UTC{{< param "utcOffsetStandard" >}} in winter, UTC{{< param "utcOffsetDst" >}} in summer).
Local time is only ever shown with its zone, never on its own.

## Update frequency

The archive publishes one release per day. The site is regenerated after each
day is ingested; the reporting period always ends at the latest successfully
published archive day.
