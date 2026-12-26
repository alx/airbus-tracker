# LFBO ground coverage and facility calibration

Run on the Toulouse archive host from the repository root. This is a private
diagnostic for all aircraft, including ordinary traffic. It reads one UTC
point file at a time and never changes inventory, the site or the publisher.

```sh
mkdir -p data/derived/ground-audit
.venv/bin/python scripts/processing/audit_lfbo_ground.py \
  --start 2026-10-01 --end 2026-12-24 --tier subscriber \
  > data/derived/ground-audit/report.json
jq '.coverage' data/derived/ground-audit/report.json
jq '.density' data/derived/ground-audit/report.json > data/derived/ground-audit/density.geojson
jq -r '.days[].visits[]? | [.icao,.zone,.first,.last,.fixes,.max_gap] | @tsv' \
  data/derived/ground-audit/report.json
```

The default public mode applies the existing exclusive rolling cutoff before
opening any file. Both modes also reject timestamps outside the named day.
Keep reports outside site directories, releases and Git. The public date
filter alone does not make these detailed reports public products.

## Calibration

Load the density layer and config/geofences/toulouse.geojson in QGIS.
Style the points by fixes. Each point represents a roughly 100 m cell
centred on a local grid. Grid counts include all usable fixes in the LFBO
study rectangle, including those outside the polygons. Repeated positions
can reflect receiver sample rate or a stationary aircraft.

The [French SIA LFBO GMC 01 chart](https://www.sia.aviation-civile.gouv.fr/media/dvd/eAIP_26_NOV_2026/FRANCE/AIRAC-2026-11-26/html/eAIP/Cartes/LFBO/AD_2_LFBO_GMC_01.pdf)
dated 1 October 2026 supplies the area labels. The study polygons approximate
small interior samples. The 14R threshold and true bearing come from
[LFBO AD 2.12](https://www.sia.aviation-civile.gouv.fr/media/dvd/eAIP_26_NOV_2026/FRANCE/AIRAC-2026-11-26/pdf/FR-AD-2.LFBO-fr-FR.pdf).
On a 2048 × 1448 rendering the calibration uses (406,820) to (1420,820)
for 3503 m, bearing 142.90 degrees, and 80700/111100 metres per degree
longitude/latitude. Chart distortion and manual registration error are
unmeasured. Use for research only. Check SIA reuse terms before redistribution.

The registry uses WGS84 longitude then latitude. Use convex counterclockwise
rings, unique active IDs, inclusive date bounds and a new version for edits.
Enabled means eligible for this audit only. Earlier days contribute coverage
without zone assignments. Blagnac 2 is a commercial control.

## Interpretation

- Missing, empty, incomplete-schema and no-usable-ground days remain distinct.
  Counts use ICAO addresses which can change or be reused.
- Fixes must explicitly indicate ground. Stale fixes break visits when the
  source provides the stale field. Inspect daily fields for legacy schemas.
- Exact duplicates collapse. Same-time conflicts, overlaps, edges, invalid
  positions, airborne fixes, midnight and gaps over 120 seconds break visits.
  The 60-second minimum is an initial hypothesis. Span measures first to last
  observation and does not prove continuous presence.
- Examine visits against known test histories and independent dated imagery.
  Check misassignments on nearby taxiways, ordinary airline traffic and
  aircraft with repeated identities. Compare ground coverage and false
  positives against the existing west sectors on held-out days.
- A Bikini visit alone cannot confirm engine testing. A Lagardère or Ziegler
  observation alone cannot establish assembly exit, acceptance or delivery.
  Keep these samples out of commercial forecasts until independently validated.
