---
date: 2026-12-14
title: "Reference: Airbus published figures"
description: "Airbus's own published production targets, deliveries and backlog, kept separate from everything this site observes."
---

> **These are Airbus's published figures, not measurements by this site.**
> This project observes aircraft around {{< param "siteName" >}} with ADS-B. It does not know how
> many aircraft Airbus built. Nothing on this page is a measurement, and no
> observed movement on any other page of this site should be read as confirming,
> contradicting, or implying a production rate. The tables below are reproduced
> so the reference layer is citable and checkable, and they are deliberately kept
> apart from the observed indicators.

## What this page is for

An ADS-B tracker can count aircraft. It cannot count aircraft built. Keeping the
published numbers on their own page, with their own source and retrieval date,
means a reader can tell the two apart at a glance, and means this project can
cite Airbus's figures without ever implying it verified them.

Where this project has compared the two, the comparison is reported as an
observation about *our own coverage*, never as a verdict on Airbus. See
[observed vs published](#observed-versus-published) below.

## Published delivery targets

Rates Airbus has stated publicly. These are intentions about future output.

| Programme | Published rate | Target | Qualifier |
|---|---|---|---|
| A220 | 13 / month | 2028 | Ramp-up still paced by Spirit AeroSystems integration and supply/demand |
| A320 Family | 75 / month | ongoing | 70–75 by end 2027, then stabilise at 75; engine supplier tensions |
| A330 | 5 / month | 2029 | |
| A350 | 12 / month | 2028 | |

A target cannot be confirmed or refuted by observing aircraft. If a rate is not
met, or is met early, this dataset has no way of knowing.

## Deliveries

From Airbus's audited annual financial statements.

| Year | Commercial aircraft delivered |
|---|---|
| 2025 | 793 |
| 2024 | 766 |

The 2025 figure appears twice in the audited statements with two different
meanings — once as **capital stock of €793 million** and once as **793 aircraft
delivered**. They are unrelated numbers that happen to share digits. This project
extracts every figure by its label, never by searching for a number, precisely
because of that collision.

## Financial position

From the audited annual financial statements, in € million.

| Measure | 2025 | 2024 |
|---|---|---|
| Revenue | 73,420 | 69,230 |
| EBIT | 6,082 | 5,304 |
| Order backlog | 618,824 | 628,917 |

Backlog by segment at 31 December 2025, in € million: Airbus 539,693; Airbus
Helicopters 29,028; Airbus Defence and Space 50,771; eliminations (668).

## Observed versus published

This project compared Airbus's published 2026 deliveries with the aircraft it
observed leaving {{< param "siteName" >}}. The result is a statement about **this dataset's
coverage**, not about Airbus's numbers.

**From Airbus.** The company reports that it delivered **114** commercial
aircraft in January, February and March 2026.

**From this project.** Our archive records **55** aircraft leaving {{< param "siteName" >}} for
another airport in the same three months, on days that were processed.

These are two separate statements, not two halves of one figure. They come from
different sources measuring different things, so this page keeps them apart and
does not combine them.

The observed figure covers 1 January – 31 March 2026, and the observation area is
a 30 km circle around {{< param "airportName" >}}. Only movements inside that circle are
visible.

Some deliveries never leave {{< param "siteName" >}} at all. A ferry-out may instead be a
positioning flight, a repaint, a customer demo or a test sortie. An aircraft that
was delivered can simply never appear in this archive. The three months shown are
the only ones where both sides are complete; partial months are excluded rather
than counted as zero, because a partial month would look like a shortfall that
is really just missing data.

An observed movement is not a production event. Nothing here should be read as a
build rate, and nothing here confirms or refutes any published figure.

The full comparison, with its per-month detail and caveats, is published as
machine-readable data:

- [`delivery_reconciliation.json`]({{< relurl "/data/reference/delivery_reconciliation.json" >}}) — per-month
  comparison and caveats
- [`fy-2025.json`]({{< relurl "/data/reference/fy-2025.json" >}}) — the extracted
  audited figures, each with the sentence it came from
- [`deliveries-annual.json`]({{< relurl "/data/reference/deliveries-annual.json" >}}) — annual totals by programme
- [`claim_validation.json`]({{< relurl "/data/claim_validation.json" >}}) — every claim, its verdict, and the
  evidence behind it
- [`claims.yaml`]({{< relurl "/data/reference/claims.yaml" >}}) — the register itself, so the predicates can be
  read rather than trusted
- [`sources.yaml`]({{< relurl "/data/reference/sources.yaml" >}}) — the known source document per financial year

## Airport traffic (published, not measured)

{{< param "airportName" >}} publishes its own traffic figures. They are reproduced here as
**context only**. They are not a measurement by this site and are deliberately
kept away from every observed indicator.

| Period | Passengers | Commercial movements |
|---|---|---|
| 2026 Q1 | 1,689,291 | 14,659 |
| 2026 Q2 | 2,132,814 | 16,845 |
| 2026 Q3 | 2,015,286 | 15,549 |
| 2025 (annual) | 7,621,409 | not reported |

**These numbers are not comparable with anything else on this site.** The airport
counts every commercial movement. This project counts ADS-B-equipped aircraft
inside a 30 km circle, on days that carry a reconstructed origin and destination.
Different quantity, different source, different denominator.

Do not subtract one from the other, and do not read a difference as a coverage
gap. A reader comparing 15,549 airport movements with a few thousand observed legs
would conclude this dataset is far less complete than it is: the two counts are
not measuring the same event.

Only {{< param "siteName" >}} is covered here. Peer Airbus sites publish no reachable
machine-readable traffic data: Hamburg and AENA returned 404, the French open-data
portal holds no aviation-traffic datasets, and the DGAC traffic pages returned
404. The source is French; the original sentence is retained with each extracted
figure in the machine-readable file.

## FAL deliveries and first flights (trade press)

Phil's Airline Fleet News, a daily fleet bulletin, records customer
deliveries ("New Deliveries": origin airport to customer base) and first
flights ("made its first flight at Toulouse (TLS)") by date. Extracted for
2026-09-01 to 2026-12-12 only — the site starts in September 2026, so there
is no earlier coverage. **Trade-press context, not a measurement by this
site, and not comparable with the ADS-B series above.**

| Month | Toulouse deliveries | Mobile deliveries | Mirabel deliveries | FAL first flights |
|---|---|---|---|---|
| 2026-09 | 26 | 11 | 4 | 46 |
| 2026-10 | 30 | 13 | 7 | 49 |
| 2026-11 | 29 | 12 | 7 | 60 |
| 2026-12 | 18 | 4 | 5 | 34 |

- [`phils/deliveries.json`]({{< relurl "/data/reference/phils/deliveries.json" >}}) — FAL deliveries
  and first flights, with date, airline, registration, MSN and destination

## Sources

| Document | Used for | Retrieved |
|---|---|---|
| Airbus SE annual financial statements 2025 (audited) | Revenue, EBIT, deliveries, backlog | 14 December 2026 |
| Airbus orders and deliveries, November 2026 workbook | Per-aircraft delivery rows and annual totals | 14 December 2026 |
| Airbus production rates statements | Published target rates above | 14 December 2026 |
| {{< param "airportName" >}} press releases | Airport traffic figures above | 14 December 2026 |

Figures are reproduced from Airbus's own publications. Where this project has
parsed a source, the parsing script and its extracted values are included in the
downloadable data so the extraction can be checked rather than trusted.

## Related

- [Methodology]({{< relref "methodology" >}}) — why the reference layer exists
  and why it is kept separate from the observed indicators.
- [Data]({{< relref "data" >}}) — downloadable files, including the extracted
  reference figures.
