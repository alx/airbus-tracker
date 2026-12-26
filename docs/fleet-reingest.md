# Airframe Flow · publisher agent handoff

The implementation covers all six phases in config/assembly.json and reuses
Toulouse, Mobile and Mirabel. There are 13 distinct airport centres, including
the Airbus and ATR shared airport. The ten additional centres are research
inputs. They do not inherit Airbus classification rules or enter public metrics.

## Run on the persistent publisher after the PR stack lands

Use the repository root, the existing virtual environment, a working Rust toolchain
through mise, and the same release access used by the daily updater. Retain the
existing data tree. No deletion of old Airbus data or remote publication is needed.
The discovery dry run refreshes release inventory without ingesting or deploying.

```bash
set -euo pipefail
export PYTHON="$PWD/.venv/bin/python3"
make daily-update-dry
make fleet-ready
```

For dates outside the daily discovery years, refresh each older inventory first
with `"$PYTHON" scripts/adsblol/discover_releases.py --year 2026 --fresh` using
the appropriate year. The default range is January 1, 2026 through yesterday UTC.
FROM and TO are inclusive. READY_FOR_REINGEST means the configured phases,
release metadata, disk guard and parser executable passed preflight. It cannot
guarantee remote downloads or cumulative free space. ALREADY_COMPLETE means
verify without downloading. A nonzero exit means report the blocker.

A full year can transfer roughly 1.2 TB. Each missing date is downloaded
once per attempt and parsed separately for each missing airport. First run
one day and measure elapsed time and retained disk growth before continuing.

```bash
make fleet-backfill LIMIT=1
du -sh data/assembly
"$PYTHON" - <<'PY'
import json
from pathlib import Path
root = Path("data/assembly")
r = json.loads((root / "sync.json").read_text())
print(len(r["airports"]), r["releases"], len(r["outstanding"]))
for report in json.loads((root / "probabilities.json").read_text())["reports"]:
    rows = report["aircraft"]
    print(report["through"], len(rows), sum(x["probability_30d"] is not None for x in rows))
PY
```

Continue with `make fleet-backfill LIMIT=7` in batches between scheduled refreshes,
then `make fleet-verify`. Repeat until verification exits zero. For uninterrupted
maintenance windows `make fleet-backfill` runs the whole remaining queue.
Use the same FROM and TO on every command if restricting scope. The shared
backfill lock is nonblocking. If busy, retry after the current job finishes.
Avoid overlapping legacy site-specific reparses. Daily refreshes process recent
and late releases, published-site gaps and repairs before one older backlog day.
Failures stop the refresh before publication. Keep the existing daily timer.

## Evidence to return

Report date range, eligible releases, pending airport-days from
data/assembly/sync.json, disk remaining and the forecast counts above.
Verification checks release fingerprints, completion records and file sizes.
It covers dates with a production release only. Call out upstream gaps,
fallback pods and anomalous days separately. Check per-airport receipts in
data/assembly/checks for point counts, ground observations and departures.
Zero points can be a valid parse but never establish good reception.
Older Airbus pairs are decoded and adopted with adopted=true. Their original
release revision is unknown. A changed release or missing output triggers repair.
A hard interruption may leave an isolated stage directory. Inspect it before
resuming if disk space is tight.

## Aircraft probabilities

Private data/assembly/probabilities.json estimates the probability of a reported
delivery within 30 days of each reference coverage cutoff. The report date is
explicit and may lag ingestion. Inputs are the existing trade feed and optional
non-overlapping files under data/assembly/labels/*.json with the same coverage,
generated_at, source, first_flights and deliveries fields. For added sites use
ICAO as site and the exact registry programme, MSN, date and test_registration.
Supply both event series for each cohort in a single document.

Only serial-numbered first flights with a unique matching departure address,
registration, programme, day and airport qualify. Peers must have flown at the
same field in the same programme, remained open at the current aircraft age,
and had a full subsequent 30 days of follow-up. At least ten peers are needed.
The estimate is (deliveries + 1) / (peers + 2). Null means insufficient support.
A missing trade report can be mistaken for an undelivered aircraft. The model
is experimental and requires prospective validation. Do not publish individual
scores or treat type matches as proof of production.

## Running between publisher updates

After preflight, let the old external loop finish its current batch and retire it
before starting this replacement. Benchmark one representative date first.
Historical Make targets default to two simultaneous parser processes sharing
one extraction. Use WORKERS=1 for serial operation or try up to 4 after checking
peak memory. The daily script still defaults to one worker.

```bash
time make fleet-backfill LIMIT=1 WORKERS=2
make fleet-loop WORKERS=2 >>data/assembly/backfill-loop.log 2>&1
make fleet-verify
```

The loop fixes its date range at startup. It checks for daily_update.sh with
pgrep and releases backfill.lock after each date, including the sync and model
refresh. Busy locks retry after 30 seconds. Other failures stop the loop.
Restart the same command after resolving the error. A partial date downloads
again but only missing or stale airports are parsed. Each validated airport
gets a separate checkpoint, including successful siblings of a failed parse.

The loop checks the 05:00 and 13:00 UTC schedule every minute while waiting.
It budgets the 90th percentile of the last 20 successful runs in this process
with a 27-minute minimum until three samples and a 15-minute minimum thereafter.
It reserves eight extra minutes before each fire and waits two minutes after
to allow the publisher to start. Keep these times aligned with the timer.
This is an estimate. A slow download or parse can still cause a skipped daily
run. Check the publisher log after overruns. No active day is forcibly killed.
