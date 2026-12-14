# Licences

This repository carries **two** licences, because it contains two different
kinds of thing. They are not interchangeable.

## 1. Code — MIT

All source code — the ingest and processing pipeline (`scripts/`), the Rust
trace parser (`rust/`), the Hugo site (`site/`), the tests (`tests/`) and the
build tooling — is licensed under the **MIT License**. The full text is in
[`LICENSE`](LICENSE).

In short: use it, modify it, redistribute it, commercially or not, provided you
keep the copyright notice.

## 2. Derived data — ODbL 1.0

The observation data this project produces — daily aggregates, aircraft
registry, events, itineraries, O/D movements, and the exported JSON/CSV under
`site/static/data/` — is a **Derivative Database** of the adsb.lol historical
archive, and is therefore licensed under the
**[Open Database License (ODbL) v1.0](https://opendatacommons.org/licenses/odbl/1-0/)**.

This is not a choice. It is the licence the source data is published under,
and it propagates to databases derived from it.

### Required attribution

> Contains information from the **adsb.lol historical archive**
> (`globe_history_2026`), which is made available under the
> **Open Database License (ODbL) v1.0**.
>
> https://www.adsb.lol/docs/open-data/historical

### What ODbL requires if you reuse the data

- **Attribute** the source as above, and keep this notice with any copy.
- **Share alike**: if you publicly distribute a derivative *database*, it must
  also be offered under ODbL.
- **Keep open**: if you redistribute the database in a modified form, you may
  not apply technological measures that restrict its use.
- Producing a *work* from the data (a chart, an article, a visualisation) does
  not trigger share-alike — only distributing a derived *database* does.

## 3. Not covered by either

Figures reproduced from Airbus's own publications — audited financial
statements, orders-and-deliveries workbooks, production-rate statements — and
Toulouse-Blagnac airport traffic releases are **third-party published figures**.
They are reproduced for reference and attribution purposes only, remain the
property of their publishers, and are not relicensed here. See
`data/reference/airbus/sources.yaml` for the document each figure came from.

## Independence

This is an independent research project. It is not affiliated with, endorsed
by, or operated by Airbus or Toulouse-Blagnac Airport. All observation data is
derived from publicly available ADS-B broadcasts. Nothing in this repository is
official Airbus production data, and observed movements must never be read as
production or delivery figures.
