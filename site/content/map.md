---
date: 2026-12-09
title: "Map"
description: "Interactive geographic view of aircraft activity around the airport."
dashboard: map
---

The map plots aircraft trajectories exported from the point tier — one
simplified GeoJSON track set per archive day. Use the **day selector** to move
between processed days and the **category checkboxes** to filter the traffic.

- **Test candidates** (blue) and **Beluga** (amber) are shown by default — the
  industrial-flow signals. **Airbus types** and **other** aircraft are off by
  default to keep the view legible; enable them for the full picture.
- The 5 km and 30 km observation zones around {{< param "airportName" >}} ({{< param "icao" >}}) are drawn
  as circles. Click any track for its registration, type, callsign, category,
  point count and distance.

Each track is Douglas-Peucker simplified (~40 m tolerance) and capped per
flight, so the browser loads a few hundred kilobytes per day instead of the raw
point tier. These are ADS-B-derived tracks, not official flight data; the
simplification drops sub-40 m detail and is meant for visualising movement
patterns, not surveying.
