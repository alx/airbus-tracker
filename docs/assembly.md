# Airframe production research

Scope is commercial airliners, including freighters. The
[registry](../config/assembly.json) maps airports to manufacturers and programme
families. Coordinates and approximate field elevations are for screening only.
The existing Airbus portal still uses [active sites](../config/sites.yaml).
A first flight of a model establishes a possible departure field. It does
not establish the route taken by every production aircraft.

| Departure field | Programme evidence and attribution |
|---|---|
| Toulouse LFBO | Existing Airbus site plus [ATR](https://www.atr-aircraft.com/stories/45-years-of-atr/). Never infer manufacturer from French test registration alone. |
| Mobile KBFM and Mirabel CYMX | Existing Airbus sites with archived data. Mobile Downtown is distinct from KMOB. |
| Hamburg EDHI | [Airbus A321XLR](https://flightsafety.airbus.com/2022/09/28/a321xlr-first-flight/), Finkenwerder rather than Hamburg International. |
| Tianjin ZBTJ | [CAAC A320 test](https://www.caac.gov.cn/XWZX/DFDT/200905/t20090519_24699.html). |
| Renton KRNT | [737 MAX](https://boeing.mediaroom.com/2016-01-29-Boeing-Completes-Successful-737-MAX-First-Flight). Boeing Field KBFI is a possible arrival. Do not require a return to origin. |
| Everett KPAE | [777X](https://www.boeing.fr/press-releases/2020/777x-first-flight), [767F](https://www.boeing.com/features/2020/06/767-freighter-celebrating-25-years-of-flight) and [737 MAX](https://www.boeing.com/features/2026/12/first-everett-built-737-max-takes-to-the-skies) from December 2026. Treat earlier 737 matches as background. |
| Charleston KCHS | [Boeing South Carolina 787](https://www.boeing.com/company/global-presence/united-states/south-carolina). |
| São José dos Campos SBSJ | [Embraer E195-E2](https://www.sec.gov/Archives/edgar/data/1355444/000129281417000785/embraer20170329_6k.htm). |
| Shanghai Pudong ZSPD | [C919](https://english.comac.cc/news/latest/202607/31/t20260731_7405788.shtml) and [C909 / ARJ21 production test](https://www.airframer.com/news/release/first-arj21-aircraft-of-pudong-production-line-completes-first-production). Do not assume every historically built ARJ21 departed Pudong. |

## Reception vs detection

[API samples](assembly-samples.json) are aggregate observations from
[adsb.lol](https://www.adsb.lol/docs/open-data/coverage) under ODbL 1.0.
Only successful responses are represented. One rate-limited Shanghai request
was retried later. Each row is a point in time, so do not sum rows to count
aircraft. The sample falls overnight in North America. Zero means no qualifying
position in the sample. It cannot distinguish quiet traffic from poor reception.
Existing archive days at Mobile and Mirabel provide independent historical
evidence of activity. None of the samples measure first-flight recall.

Probe once, or audit a UTC date locally from the repository root using the
project environment. Omit repeated airport flags to scan the entire registry.

```sh
python scripts/processing/assembly.py --probe --airport KRNT --airport KPAE
python scripts/processing/assembly.py --date 2026-12-09 --airport LFBO
# For fields without existing point files, extract the global day once.
python scripts/adsblol/download_archive.py --date 2026-12-09 --extract
python scripts/processing/assembly.py --date 2026-12-09 > observations.jsonl
```

The archive command reuses active point files where available. Otherwise it
runs the existing Rust extractor once per missing field into data/assembly/.
Budget several GB for the shared raw day. This command retains raw files.
A missing day fails the command. Do not publish partial output on failure.

Both paths look for direct ADS-B ground positions within 2 NM and low positions
within 5 NM, between −300 and 1,500 ft relative to field elevation using pressure
altitude. Live positions expire after 30 seconds. The archive excludes stale
points and counts unique addresses per UTC day. A departure proxy needs a
ground observation followed within 120 seconds by a low point at ≥70 knots
and ≥300 ft/min climb. Midnight crossings and sparse tracks can be missed.
An address matching a local type is a review lead only. Revenue flights,
maintenance visits, reused addresses and neighbouring runways can all match.
The registry describes current families and does not reconstruct historical
line openings or variant changes.

Before publishing first-flight counts, compare independent dated airframe
records against weekday archive results over several weeks by programme.
Report matched / known departures, missing days and false positives separately.
Resolve temporary registrations to serial numbers and check earlier activity.
Use runway polygons at adjacent airports. Keep unknown coverage out of
production comparisons and forecasts.

## Six commercial expansion phases

Use `python scripts/processing/assembly.py --phase 1 --date 2026-12-09`
or replace the date option with `--probe`. Phase selection restricts type matches
to the named manufacturer. Reception and departure totals describe all traffic.
Site URLs are served under /airframe-flow/; /airbus-tracker/ redirects to the new paths.

| Phase | Manufacturer | Airports |
|---|---|---|
| 1 | ATR | LFBO |
| 2 | Airbus | EDHI |
| 3 | Boeing | KRNT, KPAE, KCHS |
| 4 | Embraer | SBSJ |
| 5 | Airbus and COMAC | ZBTJ, ZSPD |
| 6 | UAC | UIIR, UHKD, UWKG |

Phase 6 covers the [MC-21](https://eng.yakovlev.ru/products/mc-21/),
[Superjet](https://uacrussia.ru/en/aircraft/lineup/civil/superjet-100/) and
[Tu-214](https://uacrussia.ru/en/aircraft/lineup/civil/tu-214/).
These fields are unsampled. Screen civil type matches only. Certification,
refurbishment and non-commercial operations must be reviewed before attribution.
