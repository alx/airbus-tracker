# Delivery pace v1

The portal freezes the first estimate each UTC day in data/reference/forecasts.
Persist that directory between builds and commit issued snapshots when deploying
from ephemeral runners. The CLI `python scripts/processing/outlook.py` previews
a calculation without freezing it. Forecasts cover the following 30 UTC dates.

Append sourced year-to-date commercial aircraft totals to config/delivery-reports.json.
Reports must be published by issue date, cover at least 60 days and end no more than
100 days ago. Projections extend the observed daily average. Site estimates use
60 days of deduplicated trade reports, at least five deliveries and at most
30 days of reporting lag. They estimate future reported deliveries at those sites.
Missing estimates are unknown. Neither series models seasonality, certification
delays or inventory. These baselines are independent of the ADS-B exit model.

## Delivery monitor

The annual pace is guidance multiplied by elapsed calendar days divided by
days in that year. Use the reporting cutoff, including leap days. Gaps are
actual minus expected. A range uses both ends of guidance. The remaining
count is the number still required to reach each annual goal.

Site forecasts settle only after the complete period falls within the trade
feed's declared coverage. Counts describe reports and can miss unreported
aircraft. The simulation uses the latest completed 30 dates and the preceding
60 days, reconstructed with revised records. Keep it separate from issued runs.

Worldwide forecasts need matching worldwide totals. Append records to
config/delivery-actuals.json with maker, start, end, delivered, published
and source (URL). Dates are inclusive ISO dates. A calendar month or YTD
number cannot substitute for a different window. The last matching published
record wins. COMAC, ATR and UAC have no global baseline until sourced coverage
is supplied. The monitor uses independent sources and no subscriber data.
