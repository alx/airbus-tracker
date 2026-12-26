# Toulouse Airbus Industrial Flow Tracker
#
# Pipeline: discover -> download -> ingest (one day at a time) -> aggregate ->
# export -> site. The raw archive is ~1.2 TB for the full year, so ingestion is
# deliberately serial and each day's raw archive is deleted after parsing.
#
# Processing scripts need the project virtualenv (duckdb/polars). The ingest
# and download scripts are stdlib-only but run fine under the same interpreter.

PY      := .venv/bin/python3
HUGO    := hugo
SITE_DIR := site
DATA    := data

.PHONY: help venv all discover download ingest backfill aggregate export economic-brief reference-reconciliation trajectories aircraft-pages site serve validate test clean tier-public tier-subscriber tiers daily-update daily-update-dry

help:
	@echo "Toulouse Airbus Industrial Flow Tracker"
	@echo ""
	@echo "  make discover YEAR=2026       enumerate releases for an archive year"
	@echo "  make download DATE=YYYY-MM-DD download one archive day"
	@echo "  make ingest   DATE=YYYY-MM-DD download + parse one day, free the raw archive"
	@echo "  make backfill FROM=YYYY-MM-DD TO=YYYY-MM-DD  process a date range (serial)"
	@echo "  make aggregate                classify aircraft + detect events + metrics"
	@echo "  make export                   aggregate industrial observations and export site data"
	@echo "  make aircraft-pages           regenerate /aircraft/<hex>/ detail pages only"
	@echo "  make test                     run the Python test suite"
	@echo "  make site                     build the Hugo site"
	@echo "  make serve                    serve the site (hugo server, :1314)"
	@echo "  make validate                 check data integrity"
	@echo "  make all                      aggregate + export + site"
	@echo "  make tier-public              public build (last 7 days withheld) -> dist/public"
	@echo "  make tier-subscriber          subscriber build (full data) -> dist/subscriber"
	@echo "  make tiers                    both tier builds, sequentially"
	@echo "  make daily-update             incremental refresh: new days + tiers + validate + deploy"
	@echo "  make daily-update-dry         discover + report only (never ingests)"
	@echo ""
	@echo "Requires .venv (uv venv .venv && uv pip install duckdb polars pyarrow pyyaml fastexcel)."

venv:
	@$(PY) -c "import duckdb, polars, fastexcel" 2>/dev/null \
		|| (echo "venv missing or incomplete; run: uv venv .venv && uv pip install duckdb polars pyarrow pyyaml" && exit 1)

all: aggregate export site

discover:
	$(PY) scripts/adsblol/discover_releases.py --year $(or $(YEAR),2026)

download:
	@test -n "$(DATE)" || { echo "usage: make download DATE=YYYY-MM-DD"; exit 2; }
	$(PY) scripts/adsblol/download_archive.py --date $(DATE) --extract

ingest:
	@test -n "$(DATE)" || { echo "usage: make ingest DATE=YYYY-MM-DD"; exit 2; }
	$(PY) scripts/processing/ingest_day.py --date $(DATE)

backfill:
	@test -n "$(FROM)" && test -n "$(TO)" || { echo "usage: make backfill FROM=YYYY-MM-DD TO=YYYY-MM-DD"; exit 2; }
	./scripts/backfill.sh $(FROM) $(TO)

# TIER=subscriber (default) exports full data; TIER=public withholds the
# rolling recent 7-day window. Gating builds use the tier-* targets below.
TIER ?= subscriber

# Production baseURL for tier builds (gh-pages subpath deploy, org-9k3c).
# Per-site base URL, from config/sites.yaml (SITE env selects the site).
SITE_BASE_PATH := $(shell $(PY) -c "import sys; sys.path.insert(0, 'scripts/processing'); from siteconfig import active_site; print(active_site().base_path)")
SITE_ID := $(shell $(PY) -c "import sys; sys.path.insert(0, 'scripts/processing'); from siteconfig import active_site; print(active_site().id)")
# Every configured site, so a tier build covers all of them and not just the
# active one.
SITE_IDS := $(shell $(PY) -c "import sys; sys.path.insert(0, 'scripts/processing'); from siteconfig import site_ids; print(' '.join(site_ids()))")
SITE_STATIC_DATA := $(shell $(PY) -c "import sys; sys.path.insert(0, 'scripts/processing'); from siteconfig import active_site; print(active_site().static_data)")
PROD_BASE_URL ?= https://girard-davila.net$(SITE_BASE_PATH)
PORTAL_BASE_URL ?= https://girard-davila.net/airframe-flow/

# Keep ingestion on the original paths. Only build consumers use the view.
.PHONY: industrial-inputs industrial-preview industrial-compact
aggregate export trajectories: export INDUSTRIAL_BUILD=1
industrial-inputs: venv
	$(PY) scripts/processing/industrial_scope.py --prepare

industrial-preview:
	$(PY) scripts/processing/industrial_scope.py

industrial-compact:
	$(PY) scripts/processing/industrial_scope.py --apply

aggregate: industrial-inputs
	$(PY) scripts/processing/classify_aircraft.py --tier $(TIER)
	$(PY) scripts/processing/detect_events.py --tier $(TIER)
	$(PY) scripts/processing/calculate_metrics.py --tier $(TIER)

# Global sources are independent of SITE and TIER. Recursive exports in a
# tier build consume the same snapshot. Standalone exports still refresh it.
.PHONY: shared-references
shared-references:
	-$(PY) scripts/reference/extract_phils_fleetnews.py

.NOTPARALLEL: export
export: aggregate trajectories $(if $(REFERENCES_READY),,shared-references)
	@test -n "$(SITE_STATIC_DATA)"
	@rm -f "$(SITE_STATIC_DATA)"/background.json "$(SITE_STATIC_DATA)"/movements.json \
	  "$(SITE_STATIC_DATA)"/cohorts.json "$(SITE_STATIC_DATA)"/production.json \
	  "$(SITE_STATIC_DATA)"/replay.json "$(SITE_STATIC_DATA)"/reference/traffic.json
	$(PY) scripts/processing/publish_industrial.py --tier $(TIER)
	$(PY) scripts/processing/export_site_data.py --tier $(TIER)
	$(PY) scripts/processing/calculate_test_durations.py --tier $(TIER)
	$(PY) scripts/processing/calculate_type_mix.py --tier $(TIER)
	$(PY) scripts/processing/calculate_test_cadence.py --tier $(TIER)
	$(PY) scripts/processing/calculate_new_airframes.py --tier $(TIER)
	$(PY) scripts/processing/calculate_production.py --tier $(TIER)
	-$(PY) scripts/reference/enrich_phils.py
	$(PY) scripts/processing/calculate_beluga.py --tier $(TIER)
	$(PY) scripts/processing/calculate_sortie_durations.py --tier $(TIER)
	$(PY) scripts/processing/calculate_itinerary.py --tier $(TIER)
	$(PY) scripts/processing/calculate_routes.py --tier $(TIER)
	$(PY) scripts/processing/calculate_anomalies.py --tier $(TIER)
	$(PY) scripts/processing/generate_briefing.py --days 7
	$(MAKE) reference-reconciliation
	-$(PY) scripts/processing/calculate_cohorts.py --tier $(TIER)
	@# Publish the reference-layer JSON so the /reference/ page links resolve.
	@mkdir -p $(SITE_STATIC_DATA)/reference
	-cp -f data/reference/airbus/fy-*.json $(SITE_STATIC_DATA)/reference/
	-cp -f data/reference/airbus/sources.yaml $(SITE_STATIC_DATA)/reference/
	@mkdir -p $(SITE_STATIC_DATA)/reference/phils
	-cp -f data/reference/phils/deliveries.json $(SITE_STATIC_DATA)/reference/phils/
	-cp -f data/reference/airbus/deliveries-annual.json $(SITE_STATIC_DATA)/reference/
	-cp -f data/reference/claims.yaml $(SITE_STATIC_DATA)/reference/
	$(PY) scripts/processing/generate_aircraft_pages.py
	$(MAKE) economic-brief
	$(PY) scripts/processing/build_release_manifest.py --tier $(TIER)

# Clear generated files before optional work; never recover a previous
# subscriber or different-site result when generation fails.
reference-reconciliation:
	@rm -f "$(SITE_STATIC_DATA)/reference/delivery_reconciliation.json" "$(SITE_STATIC_DATA)/claim_validation.json"
	-$(PY) scripts/reference/reconcile_deliveries.py --tier $(TIER)
	-$(PY) scripts/reference/validate_claims.py --tier $(TIER)

# The hosted Pages builder calls the same generator on its imported snapshot.
# Each tier must run it after its own export so the public build stays lagged.
economic-brief:
	$(PY) scripts/economic_brief.py "$(SITE_DIR)"

trajectories: industrial-inputs
	$(PY) scripts/processing/export_trajectories.py --reuse --tier $(TIER)

aircraft-pages: venv
	$(PY) scripts/processing/generate_aircraft_pages.py

test: venv
	$(PY) -m unittest discover -s tests -v

site: site-params
	cd $(SITE_DIR) && $(HUGO) --gc --minify --config hugo.toml,site-params.toml

# Per-site Hugo params (title, timezone, airport label, coords) generated from
# config/sites.yaml, so a second airport is configuration rather than a fork.
# The file is gitignored: it is generated per build, like the data JSON.
site-params: venv
	$(PY) scripts/processing/write_site_params.py

# Gating builds (epic org-n8x6): each tier runs the full aggregate+export
# chain with its own cutoff, then builds to dist/<tier>. Sequential only -
# the derived dir and static tree are shared between the two passes.
# Build ONE site (the active SITE) into dist/<tier>/<site>/.
build-site: site-params
	@cd $(SITE_DIR) && $(HUGO) --gc --minify --config hugo.toml,site-params.toml --baseURL "$(PROD_BASE_URL)" --destination ../dist/$(TIER)/$(SITE_ID)

tier-public: shared-references
	@for s in $(SITE_IDS); do \
	  $(MAKE) export REFERENCES_READY=1 TIER=public SITE=$$s || exit 1; \
	done
	@rm -rf dist/public
	@for s in $(SITE_IDS); do $(MAKE) build-site TIER=public SITE=$$s || exit 1; done
	@$(PY) scripts/processing/build_portal.py
	@cd $(SITE_DIR) && $(HUGO) --gc --minify --config hugo.toml,portal-params.toml --contentDir portal-content --baseURL "$(PORTAL_BASE_URL)" --destination ../dist/public

tier-subscriber: shared-references
	@for s in $(SITE_IDS); do \
	  $(MAKE) export REFERENCES_READY=1 TIER=subscriber SITE=$$s || exit 1; \
	done
	@rm -rf dist/subscriber
	@for s in $(SITE_IDS); do $(MAKE) build-site TIER=subscriber SITE=$$s || exit 1; done
	@$(PY) scripts/processing/build_portal.py
	@cd $(SITE_DIR) && $(HUGO) --gc --minify --config hugo.toml,portal-params.toml --contentDir portal-content --baseURL "$(PORTAL_BASE_URL)" --destination ../dist/subscriber

.NOTPARALLEL: tiers
tiers: tier-public tier-subscriber

daily-update:
	./scripts/daily_update.sh

daily-update-dry:
	./scripts/daily_update.sh --dry-run

serve: site-params
	cd $(SITE_DIR) && $(HUGO) server --bind 0.0.0.0 --port 1314 --config hugo.toml,site-params.toml

validate: venv
	$(PY) scripts/validation/validate_data.py

verify-analytics: venv
	$(PY) scripts/validation/verify_analytics.py

clean:
	rm -rf $(SITE_DIR)/public $(SITE_DIR)/resources

# Airframe Flow publisher commands. Historical runs never publish.
FLEET := $(PY) scripts/processing/fleet_sync.py
FLEET_RANGE = $(if $(FROM),--from $(FROM)) $(if $(TO),--to $(TO))
WORKERS ?= 2
.PHONY: fleet-ready fleet-backfill fleet-loop fleet-verify
fleet-ready:
	$(FLEET) $(FLEET_RANGE) --preflight

fleet-backfill:
	$(FLEET) $(FLEET_RANGE) --apply --workers $(WORKERS) $(if $(LIMIT),--limit $(LIMIT))

fleet-loop:
	$(FLEET) $(FLEET_RANGE) --apply --loop --workers $(WORKERS)

fleet-verify:
	$(FLEET) $(FLEET_RANGE) --verify
