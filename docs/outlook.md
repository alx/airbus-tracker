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
