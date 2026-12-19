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

Summarised from the official licence text, sections 4.3, 4.4(c), 4.6 and 4.7
in particular. This is a plain-language summary for orientation, **not legal
advice and not a claim of legal clearance**.

- **Attribution (§§4.1–4.3).** Attribute the source as above and keep the
  notice with any copy. Creating a *Produced Work* (a chart, an article, a
  visualisation) from the data does not by itself require the full database
  notice — but if you **publicly use** that Produced Work, you must include a
  notice reasonably calculated to make people aware that content was obtained
  from the database and that it is available under ODbL (§4.3).
- **Share-alike (§4.4).** A Derivative Database you publicly use must be
  offered under ODbL, a later similar version, or a compatible licence.
  Extracting or re-using the whole or a substantial part of the contents into
  a new database is a Derivative Database (§4.4(b)).
- **Produced Works pull the database in (§4.4(c)).** If a Produced Work
  created from a Derivative Database is publicly used, the Derivative Database
  is treated as publicly used and must comply with share-alike. Public use of
  a chart or article derived from this data can therefore require the
  underlying database to be offered under ODbL as well.
- **Machine-readable offer (§4.6).** If you publicly use a Derivative Database
  or a Produced Work from one, you must offer recipients a machine-readable
  copy of the entire Derivative Database (or of the file describing the
  alterations), at no more than a reasonable production cost for physical
  distributions and **free of charge over the internet**.
- **No restrictive measures (§4.7).** You may not impose terms or technological
  measures that alter or restrict the licence or the rights it grants. Putting
  the database behind a password or an authenticated environment is allowed
  (§4.7(c)) provided it does not restrict the licence or those rights.

### Release gate for derived data

Before anything derived from the observation data is published from this
project, an operator must be able to confirm all of the following. This is an
operational checklist, not legal advice:

1. The ODbL attribution notice above travels with the data.
2. Any Derivative Database is offered under ODbL (or a compatible licence),
   with a machine-readable copy available at no charge over the internet
   (§§4.4, 4.6).
3. No technological measure or extra term restricts the ODbL rights (§4.7).
4. Third-party Airbus and airport figures stay clearly separated and are not
   relicensed (section 3 below).
5. The edition boundary holds: a public host serves only the tier intended
   for it, verified against the release metadata rather than assumed (see the
   methodology page and `docs/industrial.md`).

## 3. Not covered by either

Figures reproduced from Airbus's own publications — audited financial
statements, orders-and-deliveries workbooks, production-rate statements — and
Toulouse-Blagnac airport traffic releases are **third-party published figures**.
They are reproduced for reference and attribution purposes only, remain the
property of their publishers, and are not relicensed here. See
`data/reference/airbus/sources.yaml` for the document each figure came from.

The code licence (MIT) never applies to these figures, and the ODbL does not
cover them either: they sit outside both licences and their reuse is governed
by their publishers' terms.

## Independence

This is an independent research project. It is not affiliated with, endorsed
by, or operated by Airbus or Toulouse-Blagnac Airport. All observation data is
derived from publicly available ADS-B broadcasts. Nothing in this repository is
official Airbus production data, and observed movements must never be read as
production or delivery figures.