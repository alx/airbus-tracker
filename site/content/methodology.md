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

The archive selects aircraft by UTC day using test registrations, manufacturer
callsigns, dedicated Beluga types and exact site, registration and date matches
to serial-numbered first-flight or delivery reports. Aircraft type or proximity alone cannot
qualify an ordinary airliner. Counts cover this industrial sample only.
All fixes for a qualifying aircraft-day are kept together so that ground
activity remains connected to test flights. Mixed-use days can include other
legs. Delivery flights without industrial identifiers may be missed.

## What the numbers count

**Aircraft-day.** One distinct aircraft observed on one UTC day, for the
relevant site and series. An address contributes at most once per day no
matter how many movements it made; a day with no observation contributes
nothing. Aircraft-days are not unique aircraft, not flight legs, and not
sorties.

Four different events are easy to confuse and are never used interchangeably:

- **Candidate test activity** — an observed local circuit pattern that
  *suggests* possible flight testing. It is an inference from ADS-B shape,
  not an Airbus flight-test record, and it can include demonstrations or
  positioning flights.
- **First observation** — the first time an aircraft appears *in the
  available dataset*. It is not a first-ever flight: the airframe may have
  flown elsewhere before, and a late, ground-only first sighting is weaker
  evidence than airborne observations from the start.
- **Verified first flight** — a maiden flight confirmed from external,
  authoritative sources. ADS-B observation alone cannot establish one.
- **Official delivery** — Airbus's published delivery paperwork. A different
  population on a different date basis; see the reference page.

**Missing coverage is not zero.** A day with no release, a receiver gap, or a
sparse period yields *no observation*, not *zero activity*. Nulls and zeroes
are kept distinct throughout the data; an incomplete month or week is
reported as unavailable rather than counted.

**Worldwide figures are context, not a denominator.** Airbus publishes
worldwide orders and deliveries. Those numbers frame the picture; they are
never a detection rate or a denominator for what is observed locally. One
site's observed movements and the worldwide delivery total count different
populations, and no ratio between them is a detection or completion rate.

## Limitations

- ADS-B coverage is incomplete. The absence of a recorded observation does not
  establish the absence of aircraft activity.
- "First observed" means first observed **in the available dataset**, not a
  first-ever flight. An aircraft may have flown elsewhere previously.
- ADS-B observations do not prove aircraft completion, factory output, customer
  delivery, or manufacturing milestones.
- Candidate test flights are observed local flight patterns, not official
  Airbus flight-test records.

## Coverage by site

The three sites do not share a coverage history. Current state:

| Site | Observed span | Status |
|---|---|---|
| Toulouse (LFBO) | 2026-01-01 onward | near-complete year |
| Mirabel (CYMX) | 2026-01-01 onward | full-year archive backfilled |
| Mobile (KBFM) | 2026-01-01 onward | full-year archive backfilled |

Toulouse is the worked example throughout this documentation because it has
the longest continuous record and the densest traffic. Mirabel and Mobile
now cover the full 2026 archive, but they are younger, sparser series; the
end date of each span moves with the daily feed and is not repeated here.
**Sparse or gapped periods at those sites must not be presented as
comparable** to Toulouse, or to their own complete months. The daily feed's date list is the authoritative coverage
record on any given day; the table above is a snapshot, not a promise.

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

## Publication boundary: the seven-day delay

The public tier withholds the most recent data on a rolling basis. The cutoff
is **exclusive** and computed in UTC: public datasets carry only dates
strictly older than `cutoff = (build date − 7 days)`. A day equal to the
cutoff is withheld, not included.

Two different dates must not be confused:

- **Build time** (`generated_at` in the release metadata) — when the build ran.
- **Observed-through date** — the last archive day actually ingested. The
  reporting period ends at the latest successfully published archive day,
  which can lag the build time (during a backfill, for example, or after an
  ingest failure).

### Verifying what a public host actually serves

Both public hosts — [www.girard-davila.net/airframe-flow/](https://www.girard-davila.net/airframe-flow/)
and [alx.github.io/airframe-flow/](https://alx.github.io/airframe-flow/) —
serve the same rolling bundle. For any site:

1. **Edition and provenance:** fetch
   `<host>/airframe-flow/<site>/data/release.json`. It records the tier,
   release id, build time, code commit, coverage statistics, and a SHA-256
   for every published file.
2. **Cutoff compliance:** the newest date in
   `<host>/airframe-flow/<site>/data/daily.json` must be strictly older than
   the cutoff for that build's date.
3. **Coverage:** `data_quality` in the release metadata (days processed,
   coverage percentage) must match the site's expected span.
4. **Agreement:** both hosts should report the same release id and tier.

**If they disagree** — different release ids or tiers between hosts, a newest
date inside the withheld window, or coverage that does not match — treat the
edition as unverified: do not quote figures from it. The operator runbook in
`docs/industrial.md` describes the build-side checks and what to re-run.

**A green deploy is not a data check.** A successful Pages workflow means the
build ran and published; it does not verify the edition, the cutoff, or the
coverage of what was published. Verify the artifacts, not the workflow badge.

## Update frequency

The archive publishes one release per day. The site is regenerated after each
day is ingested; the reporting period always ends at the latest successfully
published archive day.
