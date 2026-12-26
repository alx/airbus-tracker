"""Toulouse Airbus Industrial Flow Tracker — first AEL specification.

Four facets for a static-site + data pipeline that observes aircraft activity
around Toulouse-Blagnac (LFBO) and publishes it as a client-side rendered Hugo
site. The pipeline is a per-day serial ETL over a ~1.2 TB public ADS-B archive;
the site is a set of static pages that fetch generated JSON at runtime.

The load-bearing contracts here are the ones a future edit can silently break:
the rolling public-tier cutoff (data that must NOT reach the public build),
the UTC day boundary (every site shares it), and the ODbL/licence boundary
(derived data inherits the source licence).
"""

import ael
import ael.impl
import ael.ref

# ---------------------------------------------------------------------------
# Intent
# ---------------------------------------------------------------------------

ael.Requirement("observe_lfbo_industrial_flow") {
    title = "Observe industrial flow around Toulouse-Blagnac"
    statement = "The system turns public ADS-B archives into published signals of aircraft activity around LFBO: test-flight candidates, Airbus-type traffic, and Beluga freighter movements."
}

ael.Requirement("multi_site_portal") {
    title = "Serve several assembly sites from one pipeline"
    statement = "One codebase observes several Airbus sites (Toulouse, Mirabel, Mobile) without forking the pipeline: adding a location is a data edit to config/sites.yaml, not a code change."
}

ael.Requirement("honest_boundary") {
    title = "Never claim what the data does not support"
    statement = "Published signals are described as inferred observations, never as official Airbus production data or confirmed flight-test rosters."
}

ael.Constraint("serial_ingest_memory") {
    title = "Ingestion is serial and bounded"
    category = "resource"
    scope = [ref.component("ingest"), ref.component("archive_discovery")]
    statement = "The full-year archive is ~1.2 TB, so days are processed serially and each day's raw archive is deleted immediately after parsing; peak disk use stays near 6 GB/day."
}

ael.Constraint("no_runtime_cdn") {
    title = "No runtime CDN dependencies"
    category = "compatibility"
    scope = [ref.component("site_build")]
    statement = "Chart.js and Leaflet are vendored locally; the site must render with no third-party runtime fetch."
}

ael.Invariant("odbl_share_alike") {
    title = "Derived data stays ODbL"
    category = "consistency"
    scope = [ref.component("reference_data"), ref.component("site_export")]
    statement = "Aggregates, registry, events and exported JSON/CSV derive from the adsb.lol globe_history archive and are published under ODbL 1.0; only the code is MIT."
}

ael.Invariant("public_tier_excludes_recent_window") {
    title = "Public builds withhold the rolling recent window"
    category = "security"
    scope = [
        ref.component("tiering"),
        ref.component("site_export"),
        ref.component("validation"),
    ]
    statement = "No public artifact carries a date inside the withheld window: every exported date is strictly older than the cutoff."
    assumes = [ref.assumption("cutoff_is_lexicographic")]
}

ael.Invariant("utc_day_boundary") {
    title = "A day is a UTC day at every site"
    category = "consistency"
    scope = [
        ref.component("site_config"),
        ref.component("ingest"),
        ref.component("site_export"),
    ]
    statement = "Stored timestamps are UTC and daily buckets are UTC-based at every site, so a day means the same span everywhere and stays comparable with the UTC-keyed source archive."
}

ael.Invariant("site_data_isolation") {
    title = "Two sites never overwrite each other's derived data"
    category = "safety"
    scope = [ref.component("site_config")]
    statement = "Each site's derived data lives under its own data_dir, so no two sites can overwrite each other's tiers, registry or exports."
}

ael.Invariant("raw_archive_freed_after_parse") {
    title = "Raw archive is released once a day is parsed"
    category = "budget"
    scope = [ref.component("ingest")]
    statement = "A day's raw archive is deleted once that day's tiers are written, so peak disk use stays near 6 GB/day rather than the ~1.2 TB of a full year."
}

# ---------------------------------------------------------------------------
# Architecture
# ---------------------------------------------------------------------------

ael.Component("archive_discovery") {
    title = "Archive discovery and download"
    statement = "Enumerates which release dates the publisher actually offers and downloads one day's archive at a time."
    uses = [ael.Use(ref.component("ingest")) { purpose = "Hands each downloaded archive to the per-day parser" }]
    satisfies = [ref.requirement("observe_lfbo_industrial_flow")]
    preserves = [ref.invariant("raw_archive_freed_after_parse")]
}

ael.Component("ingest") {
    title = "Per-day ingest"
    statement = "Parses one day's raw trace archive into the two derived tiers and then frees the raw archive."
    uses = [
        ael.Use(ref.component("trace_parser")) { purpose = "Parses the gzip-in-JSON trace file inside the geofence" },
        ael.Use(ref.component("site_config")) { purpose = "Resolves the target site's derived-data tree" },
    ]
    satisfies = [ref.requirement("observe_lfbo_industrial_flow")]
    preserves = [ref.invariant("raw_archive_freed_after_parse")]
}

ael.Component("trace_parser") {
    title = "Rust trace parser"
    statement = "Parses readsb trace JSON (gzip-inside-.json) with a hand-rolled cursor, applies the LFBO geofence during parse, and writes the point and daily tiers."
    runtime = "subprocess_cli"
    satisfies = [ref.requirement("observe_lfbo_industrial_flow")]
}

ael.Component("site_config") {
    title = "Site configuration"
    statement = "Reads config/sites.yaml and resolves each site's derived, reference and static trees, so every stage agrees on where a site's data lives."
    satisfies = [ref.requirement("multi_site_portal")]
    preserves = [ref.invariant("utc_day_boundary"), ref.invariant("site_data_isolation")]
}

ael.Component("classification") {
    title = "Aircraft classification"
    statement = "Joins daily tiers against config/classification_rules.yaml into a per-aircraft registry with category, confidence and evidence."
    uses = [
        ael.Use(ref.component("site_config")) { purpose = "Reads the classification rules and the site's daily tier" },
        ael.Use(ref.component("tiering")) { purpose = "Restricts classification to dates the tier allows" },
    ]
    satisfies = [ref.requirement("observe_lfbo_industrial_flow")]
}

ael.Component("industrial") {
    title = "Industrial analytics"
    statement = "Turns the registry into cohorts, age profiles, itineraries, test cadence and signals — the evidence behind the pipeline page."
    uses = [
        ael.Use(ref.component("classification")) { purpose = "Consumes the classified aircraft registry" },
        ael.Use(ref.component("site_config")) { purpose = "Reads the site's derived tree" },
    ]
    satisfies = [ref.requirement("observe_lfbo_industrial_flow")]
}

ael.Component("tiering") {
    title = "Public/subscriber tier split"
    statement = "Computes the rolling cutoff and decides which dates belong in the public build versus the subscriber build."
    satisfies = [ref.requirement("multi_site_portal")]
    preserves = [ref.invariant("public_tier_excludes_recent_window")]
}

ael.Component("site_export") {
    title = "Static site export"
    statement = "Writes the generated JSON, per-day trajectory GeoJSON and per-aircraft detail pages that the Hugo build consumes."
    uses = [
        ael.Use(ref.component("classification")) { purpose = "Reads the registry and events to export" },
        ael.Use(ref.component("industrial")) { purpose = "Reads the industrial analytics for the pipeline view" },
        ael.Use(ref.component("tiering")) { purpose = "Filters every export to the requested tier" },
        ael.Use(ref.component("site_config")) { purpose = "Writes into the site's static tree" },
    ]
    satisfies = [ref.requirement("observe_lfbo_industrial_flow")]
    preserves = [
        ref.invariant("public_tier_excludes_recent_window"),
        ref.invariant("utc_day_boundary"),
    ]
}

ael.Component("site_build") {
    title = "Hugo site build"
    statement = "Emits the static HTML from templates and the exported data, rendering client-side from JSON with locally vendored assets."
    uses = [
        ael.Use(ref.component("site_export")) { purpose = "Consumes the generated JSON and detail pages" },
        ael.Use(ref.component("portal")) { purpose = "Consumes the multi-site portal index" },
    ]
    satisfies = [ref.requirement("multi_site_portal")]
}

ael.Component("portal") {
    title = "Airbus Monitoring portal"
    statement = "Builds the multi-location landing page and per-site sub-sites from one layout, carrying each site's headline signals."
    uses = [
        ael.Use(ref.component("site_config")) { purpose = "Enumerates the configured sites" },
        ael.Use(ref.component("industrial")) { purpose = "Carries each site's 7-day signal window" },
    ]
    satisfies = [ref.requirement("multi_site_portal")]
}

ael.Component("reference_data") {
    title = "Reference data ingestion"
    statement = "Pulls Airbus-published reference material (deliveries, financials, airport traffic) into data/reference with provenance, and reconciles it against the observed fleet."
    uses = [
        ael.Use(ref.component("validation")) { purpose = "Claims are checked against the observed data before publication" },
    ]
    satisfies = [ref.requirement("honest_boundary")]
    preserves = [ref.invariant("odbl_share_alike")]
}

ael.Component("validation") {
    title = "Validation gates"
    statement = "Runs the integrity gates over the built output, including the no-leak gate that re-derives the cutoff independently of tiering."
    preserves = [ref.invariant("public_tier_excludes_recent_window")]
}

ael.Component("briefing") {
    title = "Briefing and programme digests"
    statement = "Builds the weekly intelligence briefing and the programme-breadth digest from already-computed datasets. It deliberately sends nothing: the owner reads the digest."
    uses = [
        ael.Use(ref.component("industrial")) { purpose = "Reads the computed analytics the digest summarises" },
        ael.Use(ref.component("site_config")) { purpose = "Reads the site's derived tree" },
    ]
    satisfies = [ref.requirement("honest_boundary")]
}

ael.Interface("site_data_json") {
    title = "Generated site JSON"
    mechanism = "format"
    statement = "The JSON documents under data/ that the client-side site fetches: indicators, daily, monthly, aircraft, events, coverage and quality."
    preserves = [ref.invariant("public_tier_excludes_recent_window")]
}

ael.Interface("daily_tier") {
    title = "Daily tier parquet"
    mechanism = "format"
    statement = "One row per aircraft per day (~26 KB/day), the accumulated unit the year loop builds and every downstream stage reads."
}

ael.State(ref.component("ingest"), "daily_tier_store") {
    title = "Daily tier store"
    form = "store"
    persistence = "disk"
    access = "shared_read"
    concurrency = "append_only"
    statement = "data/derived/daily/<date>.parquet — accumulated one row per aircraft per day."
    preserves = [ref.invariant("utc_day_boundary")]
}

ael.State(ref.component("ingest"), "point_tier_store") {
    title = "Point tier store"
    form = "store"
    persistence = "disk"
    access = "shared_read"
    concurrency = "append_only"
    derived_from = ref.component("ingest").state("daily_tier_store")
    statement = "data/derived/daily/<date>.points.parquet — positions inside the geofence; disposable, not needed long-term."
}

ael.State(ref.component("classification"), "registry") {
    title = "Aircraft registry"
    form = "model"
    persistence = "disk"
    access = "shared_read"
    statement = "data/derived/aircraft/registry.parquet — per-aircraft category, confidence and evidence."
}

ael.State(ref.component("industrial"), "analytics") {
    title = "Industrial analytics"
    form = "model"
    persistence = "disk"
    access = "shared_read"
    derived_from = ref.component("classification").state("registry")
    statement = "Derived industrial analytics: cohorts, age profiles, itineraries, cadence and signals."
}

ael.Config(ref.component("tiering"), "public_cutoff") {
    title = "Public tier cutoff"
    set_at = "boot"
    statement = "The first date of the withheld window. Public builds carry dates strictly older than it; a null cutoff means the subscriber tier carries everything."
}

# ---------------------------------------------------------------------------
# Behavior
# ---------------------------------------------------------------------------

ael.Operation(ref.component("archive_discovery"), "discover") {
    statement = "Enumerate the release dates the publisher actually serves, and report which are pending."
    title = "Discover available archive dates"
    effects = ["io", "blocking"]
    post = ["Only dates the publisher actually serves are enumerated; a not-yet-created new-year archive is pending rather than an error."]
    satisfies = [ref.requirement("observe_lfbo_industrial_flow")]
}

ael.Operation(ref.component("ingest"), "ingest_one") {
    statement = "Parse one day's raw archive into both derived tiers, then free the raw archive."
    title = "Ingest one day"
    effects = ["io", "blocking"]
    reads = [ref.component("ingest").state("daily_tier_store")]
    writes = [ref.component("ingest").state("daily_tier_store"), ref.component("ingest").state("point_tier_store")]
    pre = ["The raw archive for the date has been downloaded and is readable."]
    post = ["Both tiers exist for the date; the raw archive has been deleted; the day is idempotently re-runnable."]
    calls = [ref.component("trace_parser").operation("parse")]
    preserves = [ref.invariant("raw_archive_freed_after_parse")]
}

ael.Operation(ref.component("trace_parser"), "parse") {
    statement = "Parse a raw trace archive inside the LFBO geofence and write the kept positions."
    title = "Parse a raw trace archive"
    effects = ["io", "blocking"]
    post = ["Only positions inside the LFBO geofence are kept; the kept-point set equals an independent implementation's (set equality, not just counts)."]
}

ael.Operation(ref.component("classification"), "build_registry") {
    statement = "Classify every aircraft in the accumulated daily tiers into the registry."
    title = "Build the aircraft registry"
    effects = ["io", "blocking"]
    reads = [ref.component("ingest").state("daily_tier_store")]
    writes = [ref.component("classification").state("registry")]
    post = ["Every aircraft in the daily tiers has a category, a confidence and an evidence string."]
}

ael.Operation(ref.component("site_export"), "export") {
    statement = "Write the generated JSON, trajectory GeoJSON and aircraft detail pages for the requested tier."
    title = "Export the static site data"
    interface = ref.interface("site_data_json")
    effects = ["io", "blocking"]
    reads = [
        ref.component("classification").state("registry"),
        ref.component("industrial").state("analytics"),
        ref.component("ingest").state("daily_tier_store"),
    ]
    pre = ["The registry and analytics are current for the ingested days."]
    post = ["Every exported document carries only dates the requested tier permits; map days past the cutoff are pruned."]
    preserves = [ref.invariant("public_tier_excludes_recent_window")]
}

ael.Operation(ref.component("industrial"), "analyze") {
    title = "Analyze the industrial flow"
    statement = "Derive cohorts, age profiles, itineraries, cadence and signals from the classified registry."
    effects = ["io", "blocking"]
    reads = [ref.component("classification").state("registry")]
    writes = [ref.component("industrial").state("analytics")]
    post = ["The analytics cover every day present in the registry, with the evidence for each signal attached."]
}

ael.Operation(ref.component("site_build"), "build") {
    title = "Build the static site"
    statement = "Emit the static HTML from templates and the exported data."
    effects = ["io", "blocking"]
    post = ["The build succeeds only when the exported data and templates are consistent; no page references a missing asset."]
}

ael.Operation(ref.component("validation"), "validate") {
    statement = "Run the integrity gates over the built output and fail on a leak."
    title = "Run integrity gates"
    effects = ["io", "blocking"]
    post = ["The build fails the gate when any public artifact carries a date inside the withheld window."]
    preserves = [ref.invariant("public_tier_excludes_recent_window")]
}

ael.Flow("daily_ingest") {
    title = "Daily ingest"
    statement = "Discover the available archive dates and ingest each one serially, freeing the raw archive after every day."
    mode = "pipeline"
    steps = [
        ael.Step(ref.component("archive_discovery").operation("discover")) { action = "Enumerate which dates the publisher serves." },
        ael.Step(ref.component("ingest").operation("ingest_one")) { action = "Parse one day's archive into both tiers, then free the raw archive." },
    ]
    effects = ["io", "blocking"]
    satisfies = [ref.requirement("observe_lfbo_industrial_flow")]
    preserves = [ref.invariant("raw_archive_freed_after_parse")]
}

ael.Flow("aggregate_and_publish") {
    title = "Aggregate and publish"
    statement = "Classify the accumulated days, derive the industrial analytics, export the site data, build the HTML, and refuse to publish on a leak."
    mode = "pipeline"
    steps = [
        ael.Step(ref.component("classification").operation("build_registry")) { action = "Classify every aircraft in the accumulated daily tiers." },
        ael.Step(ref.component("industrial").operation("analyze")) { action = "Derive cohorts, age, itineraries and signals from the registry." },
        ael.Step(ref.component("site_export").operation("export")) { action = "Write the site JSON, GeoJSON and detail pages for the tier." },
        ael.Step(ref.component("site_build").operation("build")) { action = "Emit the static HTML." },
        ael.Step(ref.component("validation").operation("validate")) { action = "Refuse to publish if a public artifact leaks the recent window." },
    ]
    effects = ["io", "blocking"]
    satisfies = [ref.requirement("observe_lfbo_industrial_flow")]
    preserves = [
        ref.invariant("public_tier_excludes_recent_window"),
        ref.invariant("utc_day_boundary"),
    ]
}

# ---------------------------------------------------------------------------
# Reasoning
# ---------------------------------------------------------------------------

ael.Assumption("cutoff_is_lexicographic") {
    title = "ISO dates compare correctly as strings"
    status = "active"
    statement = "Every tier filter is a lexicographic string comparison, which is correct for zero-padded ISO dates but would silently invert if a date were ever stored unpadded or in another format."
    if_broken = "A date stored unpadded or in a non-ISO format would compare wrong, so the cutoff would withhold the wrong span: recent data could reach the public build, or old data could vanish from it."
}

ael.Decision("public_tier_is_physical") {
    title = "The public tier is filtered at build, not at render"
    statement = "Withheld data is excluded from the exported artifacts themselves, so the public site has no recent dates to hide."
    rationale = "A render-time filter would still ship the data to the browser, where it is visible in the network tab; the subscriber value depends on the data actually being absent."
    governs = [
        ref.component("tiering"),
        ref.component("site_export"),
        ref.component("validation"),
    ]
    rejected_alternatives = {
        hide_in_js = "The bytes still reach the browser, so the tier would be cosmetic.",
        separate_archive = "Two archives would double the ~1.2 TB ingest cost for a distinction the cutoff already encodes.",
    }
    motivated_by = [ref.invariant("public_tier_excludes_recent_window")]
    assumes = [ref.assumption("cutoff_is_lexicographic")]
}

ael.Decision("gate_reimplements_cutoff") {
    title = "The no-leak gate re-derives the cutoff independently"
    statement = "scripts/validation/validate_data.py computes its own cutoff rather than importing tiering.compute_cutoff."
    rationale = "A security gate that inherits its expected value from the code it verifies would pass on a bug in that code; independence is the point of the gate."
    governs = [ref.component("validation")]
    rejected_alternatives = {
        import_from_tiering = "A shared bug in the cutoff would make both the producer and the gate agree on the wrong date, and the gate would pass.",
    }
    motivated_by = [ref.invariant("public_tier_excludes_recent_window")]
}

ael.Decision("serial_ingest") {
    title = "Ingestion is serial, with the raw archive freed per day"
    statement = "Days are processed one at a time and each raw archive is deleted immediately after parsing."
    rationale = "The full-year archive is ~1.2 TB; parallel ingest would need storage the pipeline does not have. Serial ingest with immediate release keeps peak use near 6 GB/day."
    governs = [ref.component("ingest"), ref.component("archive_discovery")]
    rejected_alternatives = {
        parallel_ingest = "Multiplies peak disk and memory use by the day-count for no wall-clock benefit on a single host.",
        retain_raw_archive = "Retaining a year of raw archives is ~1.2 TB and buys nothing: the daily tier is the accumulated unit and is reproducible from the archive.",
    }
    motivated_by = [ref.constraint("serial_ingest_memory")]
}

ael.Decision("sites_are_data_not_code") {
    title = "Adding a site is a data edit"
    statement = "Sites are entries in config/sites.yaml; the pipeline and site build read that file rather than branching on a location."
    rationale = "Mirabel and Mobile were added without forking the pipeline; a code fork per site would have made every fix a multi-site fix."
    governs = [ref.component("site_config"), ref.component("portal")]
    rejected_alternatives = {
        fork_per_site = "Duplicated the pipeline and every bug fix would have to be repeated per site.",
    }
    motivated_by = [ref.requirement("multi_site_portal")]
}

ael.Decision("utc_days_everywhere") {
    title = "Days are UTC at every site"
    statement = "Stored timestamps are UTC and daily buckets stay UTC-based, even though a site may be presented in local time."
    rationale = "A local day boundary would make two sites' 'days' mean different spans, breaking comparability and the archive's own UTC-keyed dates."
    governs = [ref.component("site_config"), ref.component("ingest"), ref.component("site_export")]
    rejected_alternatives = {
        local_day_buckets = "A site at UTC+8 would roll its day 8 hours before the archive's UTC day, so counts would not line up across sites or with the source archive.",
    }
    motivated_by = [ref.invariant("utc_day_boundary")]
}

# ---------------------------------------------------------------------------
# Bindings
# ---------------------------------------------------------------------------

impl.Bind(ref.component("archive_discovery")) {
    owns = [impl.glob("scripts/adsblol/**")]
}

impl.Bind(ref.component("ingest")) {
    owns = [
        impl.glob("scripts/processing/ingest_day.py"),
        impl.glob("scripts/processing/fleet_sync.py"),
    ]
}

impl.Bind(ref.component("trace_parser")) {
    owns = [impl.glob("rust/trace_parser/**")]
}

impl.Bind(ref.component("site_config")) {
    owns = [
        impl.glob("scripts/processing/siteconfig.py"),
        impl.glob("config/sites.yaml"),
    ]
}

impl.Bind(ref.component("classification")) {
    owns = [
        impl.glob("scripts/processing/classify_aircraft.py"),
        impl.glob("scripts/processing/detect_events.py"),
        impl.glob("config/classification_rules.yaml"),
    ]
}

impl.Bind(ref.component("industrial")) {
    owns = [
        impl.glob("scripts/processing/calculate_*.py"),
        impl.glob("scripts/processing/industrial.py"),
        impl.glob("scripts/processing/flight_legs.py"),
        impl.glob("scripts/processing/delivery_conversion.py"),
        impl.glob("scripts/processing/lfbo_inventory.py"),
        impl.glob("scripts/processing/assembly.py"),
        impl.glob("scripts/processing/industrial_scope.py"),
        impl.glob("scripts/processing/aircraft_probability.py"),
        impl.glob("scripts/processing/audit_lfbo_ground.py"),
        impl.glob("scripts/processing/outlook.py"),
        impl.glob("scripts/processing/scorecard.py"),
    ]
}

impl.Bind(ref.component("tiering")) {
    owns = [impl.glob("scripts/processing/tiering.py")]
}

impl.Bind(ref.component("site_export")) {
    owns = [
        impl.glob("scripts/processing/export_site_data.py"),
        impl.glob("scripts/processing/export_trajectories.py"),
        impl.glob("scripts/processing/generate_aircraft_pages.py"),
        impl.glob("scripts/processing/write_site_params.py"),
        impl.glob("scripts/processing/build_release_manifest.py"),
        impl.glob("scripts/weekly_archives.py"),
    ]
}

impl.Bind(ref.component("site_build")) {
    owns = [
        impl.glob("site/layouts/**"),
        impl.glob("site/assets/**"),
        impl.glob("site/static/**"),
        impl.glob("scripts/build_pages.py"),
    ]
}

impl.Bind(ref.component("portal")) {
    owns = [impl.glob("scripts/processing/build_portal.py")]
}

impl.Bind(ref.component("reference_data")) {
    owns = [impl.glob("scripts/reference/**")]
}

impl.Bind(ref.component("briefing")) {
    owns = [
        impl.glob("scripts/economic_brief.py"),
        impl.glob("scripts/programmes.py"),
        impl.glob("scripts/processing/generate_briefing.py"),
    ]
}

impl.Bind(ref.component("site_export")) {
    owns = [impl.glob("scripts/processing/publish_industrial.py")]
}

impl.Bind(ref.component("validation")) {
    owns = [impl.glob("scripts/validation/**")]
}

impl.Bind(ref.invariant("public_tier_excludes_recent_window")) {
    verified_by = [
        impl.symbol("TestComputeCutoff::test_cutoff_is_seven_days_back", file="tests/test_tiering.py"),
        impl.symbol("TestIsPublicDate::test_cutoff_day_itself_is_withheld", file="tests/test_tiering.py"),
        impl.symbol("TestIsPublicDate::test_recent_day_is_withheld", file="tests/test_tiering.py"),
        impl.symbol("TestFilterDates::test_filters_recent_window", file="tests/test_tiering.py"),
        impl.symbol("TestScanBuildForLeaks::test_json_date_leak_detected", file="tests/test_no_leak.py"),
        impl.symbol("TestScanBuildForLeaks::test_cutoff_day_itself_is_a_leak", file="tests/test_no_leak.py"),
    ]
    unverified = [impl.Gap {
        reason = "The gate proves the cutoff is computed and that a synthetic leak is detected, but no test yet proves a real published build cannot contain a recent date end-to-end."
    }]
}

impl.Bind(ref.invariant("utc_day_boundary")) {
    verified_by = [impl.symbol("TestSiteShowsItsZone::test_dates_are_rendered_in_utc", file="tests/test_timezone.py")]
}

impl.Bind(ref.invariant("site_data_isolation")) {
    verified_by = [impl.symbol("TestSiteConfig::test_every_site_has_its_own_tree", file="tests/test_siteconfig.py")]
}

impl.Bind(ref.invariant("raw_archive_freed_after_parse")) {
    verified_by = [impl.symbol("TestDailyUpdate::executable", file="tests/test_daily_update.py")]
    unverified = [impl.Gap {
        reason = "Tests cover the archive-rollover path; no test asserts the raw file is actually unlinked after a parse."
    }]
}

impl.Bind(ref.interface("site_data_json")) {
    verified_by = [impl.symbol("TestNoLinksEscapeTheSubpath::test_build_succeeds_with_production_baseurl", file="tests/test_internal_links.py")]
}

impl.Bind(ref.component("industrial")) {
    verified_by = [impl.symbol("TestIndustrial::test_cohort", file="tests/test_industrial_pipeline.py")]
}

impl.Bind(ref.component("reference_data")) {
    verified_by = [
        impl.symbol("TestBacklogParsing::test_percentage_column_is_not_read_as_a_value", file="tests/test_extract_financials.py"),
        impl.symbol("TestParsing::test_context_is_the_source_passage_not_page_boilerplate", file="tests/test_airport_traffic.py"),
    ]
}

impl.Bind(ref.component("site_export").operation("export")) {
    unverified = [impl.Gap {
        reason = "No test asserts the exported JSON respects the cutoff across every document; only the built tree is scanned."
    }]
}
