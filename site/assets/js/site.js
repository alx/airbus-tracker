/* Toulouse Airbus Industrial Flow Tracker — client-side rendering.
 *
 * The site is fully static. Every figure is fetched from the generated JSON
 * under /data/ and rendered here. No runtime backend, no adsb.lol API at
 * request time. Charts use Chart.js; the map uses Leaflet. Both are vendored
 * locally so the site works without third-party CDNs.
 */
(function () {
  "use strict";

  // Subpath-aware data root: SITE_BASE is injected by head.html from the
  // Hugo baseURL path ("/" in dev, "/airbus-tracker/" in prod).
  var DATA = (window.SITE_BASE || "/") + "data/";
  // Subpath-aware in-site URL resolver. SITE_BASE is "/" in dev and
  // "/airbus-tracker/" in prod; strip any leading slash on the
  // input so both "/aircraft/" and "aircraft/" resolve under BASE.
  var BASE = window.SITE_BASE || "/";
  // Site identity, injected by head.html from config/sites.yaml. Falls back to
  // Toulouse so a dev build without the params file still renders.
  var SITE = window.SITE_META || {
    name: "Toulouse", airportName: "Toulouse-Blagnac", icao: "LFBO",
    lat: 43.6291, lon: 1.3638, radiusKm: 30
  };
  function siteUrl(path) {
    return BASE + String(path == null ? "" : path).replace(/^\//, "");
  }

  // ---------- helpers ----------
  function el(tag, attrs, children) {
    var node = document.createElement(tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (k) {
        if (k === "class") node.className = attrs[k];
        else node.setAttribute(k, attrs[k]);
      });
    }
    (children || []).forEach(function (c) {
      node.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
    });
    return node;
  }

  function fetchJSON(name) {
    return fetch(DATA + name).then(function (r) {
      if (!r.ok) throw new Error(name + " -> HTTP " + r.status);
      return r.json();
    });
  }

  function fmt(n) {
    if (n === null || n === undefined || isNaN(n)) return "—";
    return Number(n).toLocaleString("en-GB");
  }

  function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); }

  // createElement cannot make SVG nodes: they must be created in the SVG
  // namespace or the browser renders nothing. Text goes through
  // createTextNode so no string is ever parsed as markup.
  var SVG_NS = "http://www.w3.org/2000/svg";
  function svg(tag, attrs, text) {
    var node = document.createElementNS(SVG_NS, tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (k) { node.setAttribute(k, attrs[k]); });
    }
    if (text !== undefined && text !== null) node.appendChild(document.createTextNode(String(text)));
    return node;
  }

  // ---------- homepage: partial-data warning ----------
  // The banner self-cancels: when the back-fill completes every day is
  // replayable, and the notice must disappear rather than becoming a permanent
  // stale claim about data that is now complete.
  function renderCoverageWarning() {
    var box = document.getElementById("coverage-warning");
    if (!box) return;
    fetchJSON("replay.json").then(function (r) {
      var c = (r && r.coverage) || {};
      var ready = c.replayable_days;
      var total = c.total_archive_days;
      if (ready === undefined || !total) return;
      if (ready >= total) {
        box.parentNode.removeChild(box);
        return;
      }
      var days = document.getElementById("cw-days");
      var missing = document.getElementById("cw-missing");
      if (days) days.textContent = ready + " of " + total + " days";
      if (missing) missing.textContent = (total - ready) + " days";
    }).catch(function (err) {
      // Leave the static wording in place: the warning is still broadly true and
      // a network error must not silently remove a caveat.
      console.error("coverage warning unavailable:", err);
    });
  }

  // ---------- homepage: hero meta ----------
  function displayDate(iso) {
    return new Date(iso + "T00:00:00Z").toLocaleDateString("en-GB", {day:"numeric", month:"short", year:"numeric", timeZone:"UTC"});
  }

  function renderHeroMeta(indicators) {
    var period = document.getElementById("meta-period");
    var fresh = document.getElementById("meta-fresh");
    var cov = document.getElementById("meta-coverage");
    if (!period) return;
    var rp = (indicators && indicators.reporting_period) || {};
    period.textContent = rp.first_date && rp.last_date
      ? displayDate(rp.first_date) + " – " + displayDate(rp.last_date)
      : "—";
    fresh.textContent = rp.last_date ? displayDate(rp.last_date) : "—";
    if (cov) {
      var d = (indicators && indicators.detail) || {};
      var pct = rp.coverage_pct !== undefined ? rp.coverage_pct : d.coverage_pct;
      var avail = rp.available_days !== undefined ? rp.available_days : d.available_days;
      if (pct === null || pct === undefined) {
        cov.textContent = "—";
      } else if (avail) {
        // Measured against the days that actually exist upstream, not against
        // a fixed 365: a missing release is not a processing gap.
        cov.textContent = pct + "% (" + (rp.days_processed || d.days_processed || 0) +
          " of " + avail + " available days)";
      } else {
        cov.textContent = pct + "%";
      }
    }
  }

  // ---------- homepage: indicator cards ----------
  var CARD_LINKS = {
    unique_aircraft: "/aircraft/",
    airbus_candidates: "/aircraft/",
    new_aircraft: "/aircraft/",
    test_movements: "/test-flights/",
    beluga_movements: "/beluga/"
  };

  function renderCards(indicators) {
    var grid = document.getElementById("indicator-cards");
    if (!grid) return;
    clear(grid);
    var cards = (indicators && indicators.cards) || [];
    if (!cards.length) {
      grid.appendChild(el("p", { class: "loading" }, ["No indicator data yet."]));
      return;
    }
    var labels = { unique_aircraft:"All aircraft", airbus_candidates:"Industrial aircraft",
      new_aircraft:"New sightings", test_movements:"Test aircraft-days", beluga_movements:"Beluga aircraft-days" };
    cards.forEach(function (c) {
      var href = siteUrl(CARD_LINKS[c.key] || "/");
      var card = el("a", { class: "card", title: c.note || "", href: href, role: "listitem" }, [
        el("span", { class: "card-label" }, [labels[c.key] || c.label]),
        el("span", { class: "card-value" }, [fmt(c.value)]),
        el("span", { class: "card-note" }, [c.note || ""])
      ]);
      grid.appendChild(card);
    });
  }

  // ---------- homepage: activity chart ----------
  var chartInstance = null;
  var activeSeries = "airbus_candidates";
  var granularity = "daily";

  function seriesLabel(key) {
    return {
      airbus_candidates: "Industrial aircraft",
      test_flight_candidates: "Test-flight candidates",
      beluga_movements: "Beluga aircraft",
      new_aircraft: "New sightings"
    }[key] || key;
  }

  // ISO-8601 week key (e.g. "2026-W05") for the weekly chart granularity.
  function isoWeekKey(dateStr) {
    var d = new Date(dateStr + "T00:00:00Z");
    var day = d.getUTCDay() || 7;
    d.setUTCDate(d.getUTCDate() + 4 - day);
    var ys = new Date(Date.UTC(d.getUTCFullYear(), 0, 1));
    var wk = Math.ceil((((d - ys) / 86400000) + 1) / 7);
    return d.getUTCFullYear() + "-W" + (wk < 10 ? "0" + wk : wk);
  }

  function buildChartData(daily, monthly, series, gran) {
    if (gran === "monthly" && monthly && monthly.months && monthly.months.length) {
      var mlabels = monthly.months.map(function (m) { return m.month; });
      return {
        labels: mlabels,
        datasets: [{
          label: seriesLabel(series) + " (monthly)",
          data: monthly.months.map(function (m) { return m[series] || 0; }),
          borderColor: "#2957bb",
          backgroundColor: "#5482d3",
          borderWidth: 1
        }]
      };
    }
    if (gran === "weekly" && daily && daily.dates) {
      var wvalues = daily[series] || [];
      var wagg = {};
      var worder = [];
      for (var wi = 0; wi < daily.dates.length; wi++) {
        var wkey = isoWeekKey(daily.dates[wi]);
        if (!(wkey in wagg)) { wagg[wkey] = { sum: 0, n: 0 }; worder.push(wkey); }
        var wv = wvalues[wi];
        if (wv !== null && wv !== undefined) { wagg[wkey].sum += wv; wagg[wkey].n++; }
      }
      worder.sort();
      return {
        labels: worder,
        datasets: [{
          label: seriesLabel(series) + " (weekly)",
          data: worder.map(function (w) { return wagg[w].n > 0 ? wagg[w].sum : null; }),
          borderColor: "#2957bb",
          backgroundColor: "#5482d3",
          borderWidth: 1
        }]
      };
    }
    if (!daily || !daily.dates) return { labels: [], datasets: [] };
    var values = daily[series] || [];
    var rolling = daily[series + "_7d"] || [];
    var datasets = [{
      label: seriesLabel(series),
      data: values,
      borderColor: "#6893d3",
      backgroundColor: "rgba(85,139,220,0.07)",
      borderWidth: 1.15,
      fill: true,
      tension: 0.3,
      pointRadius: 0
    }];
    if (rolling.length) {
      datasets.push({
        label: "7-day average",
        data: rolling,
        borderColor: "#163c8e",
        borderWidth: 2.6,
        fill: false,
        tension: 0.3,
        pointRadius: 0
      });
    }
    return { labels: daily.dates, datasets: datasets };
  }

  function renderChart(daily, monthly) {
    var canvas = document.getElementById("activity-chart");
    if (!canvas || typeof Chart === "undefined") return;
    var data = buildChartData(daily, monthly, activeSeries, granularity);
    var units = document.getElementById("units");
    if (units) {
      var sighting = activeSeries === "new_aircraft";
      units.textContent = (sighting ? "Aircraft newly seen in the past 30 days" :
        activeSeries === "test_flight_candidates" ? "Aircraft showing signs of test activity" :
        activeSeries === "beluga_movements" ? "Beluga freighters observed near " + SITE.name :
        "Test and logistics aircraft observed")
        + (granularity === "daily" ? " per day, with a seven-day average." : ". " + (sighting ? "Sightings" : "Aircraft-days") + " summed by " + (granularity === "weekly" ? "week." : "month."));
    }
    canvas.setAttribute("aria-label", seriesLabel(activeSeries) + " · " + granularity);
    if (chartInstance) { chartInstance.destroy(); chartInstance = null; }
    // Bars for weekly/monthly, line only for daily.
    //
    // The user asked for bars everywhere, and that is what the monthly and
    // weekly views use. Daily is the exception and it is a readability
    // constraint, not a preference: the archive holds ~338 daily points, so one
    // bar per day is about two pixels wide and the chart becomes a solid block.
    // At 48 weekly or 12 monthly buckets a bar is legible, so those switched.
    var denseDaily = granularity === "daily";
    if (denseDaily) {
      // a line needs its fill/tension; a bar ignores both
      data.datasets.forEach(function (d) { d.tension = 0.3; });
    }
    chartInstance = new Chart(canvas.getContext("2d"), {
      type: denseDaily ? "line" : "bar",
      data: data,
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: { align: "start", labels: { boxWidth: 18, boxHeight: 2, color: "#465570", font: { size: 12 } } },
          tooltip: { mode: "index", intersect: false }
        },
        scales: {
          x: { ticks: { color: "#52617a", maxRotation: 0, autoSkip: true, maxTicksLimit: window.innerWidth < 620 ? 4 : 10,
            callback: function (v) {
              var key = this.getLabelForValue(v);
              if (!denseDaily) return key;
              return new Date(key + "T00:00:00Z").toLocaleDateString("en-GB", {day:"numeric", month:"short",timeZone:"UTC"});
            } }, grid: { display: false } },
          y: { beginAtZero: true, ticks: { color: "#64748b" }, grid: { color: "#e7ebf1" } }
        }
      }
    });
  }

  function wireChartControls(daily, monthly) {
    var controls = document.getElementById("chart-controls");
    if (!controls) return;
    controls.querySelectorAll(".chip[data-series]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        controls.querySelectorAll(".chip[data-series]").forEach(function (b) { b.classList.remove("is-active"); b.setAttribute("aria-pressed","false"); });
        btn.classList.add("is-active"); btn.setAttribute("aria-pressed","true");
        activeSeries = btn.getAttribute("data-series");
        renderChart(daily, monthly);
      });
    });
    controls.querySelectorAll('input[name="gran"]').forEach(function (radio) {
      radio.addEventListener("change", function () {
        granularity = radio.value;
        renderChart(daily, monthly);
      });
    });
  }

  // ---------- homepage: event feed ----------
  var EVENT_LABELS = {
    first_observation: "First observed",
    test_flight_candidate: "Test-flight candidate",
    beluga_movement: "Beluga movement",
    repeated_activity: "Repeated activity"
  };

  function renderEvents(events) {
    var feed = document.getElementById("event-feed");
    if (!feed) return;
    clear(feed);
    var list = (events && events.events) || [];
    if (!list.length) {
      feed.appendChild(el("p", { class: "loading" }, ["No events yet."]));
      return;
    }
    list.slice(0, 40).forEach(function (e) {
      var ident = e.registration || e.icao || "—";
      var type = e.event_type || "event";
      var li = el("li", { class: "event" }, [
        el("span", { class: "event-type " + type }, [EVENT_LABELS[type] || type]),
        el("div", { class: "event-main" }, [
          el("div", { class: "event-id" }, [ident + (e.actype ? " · " + e.actype : "")]),
          el("div", { class: "event-meta" }, [(e.date || "") + (e.callsign ? " · " + e.callsign : "")]),
          e.evidence ? el("div", { class: "event-evidence" }, [e.evidence]) : null
        ].filter(Boolean))
      ]);
      feed.appendChild(li);
    });
  }

  // Historical production.json filename is retained for API compatibility.
  function renderProduction() {
    var host = document.getElementById("production-table");
    if (!host) return;
    fetchJSON("production.json").then(function (d) {
      clear(host);
      var period = document.getElementById("production-period");
      if (period) period.textContent = fmt(d.observed_total) + " observed addresses";
      var table = el("table", { class: "data-table" });
      table.appendChild(el("thead", {}, [el("tr", {}, [
        el("th", {}, ["Aircraft type"]), el("th", {}, ["Observed addresses"]), el("th", {}, ["Share"])
      ])]));
      var tbody = el("tbody", {});
      (d.by_type || []).forEach(function (r) {
        tbody.appendChild(el("tr", {}, [
          el("th", { scope: "row" }, [r.actype]),
          el("td", {}, [fmt(r.observed)]), el("td", {}, [r.share_pct + "%"])
        ]));
      });
      tbody.appendChild(el("tr", {}, [
        el("th", { scope: "row" }, ["Total"]),
        el("td", {}, [fmt(d.observed_total)]), el("td", {}, [d.observed_total ? "100%" : "—"])
      ]));
      table.appendChild(tbody);
      host.appendChild(table);
    }).catch(function () {
      clear(host); host.appendChild(el("p", { class: "loading" }, ["First-observed candidate data unavailable."]));
    });
  }

  function renderDeliveryConversion() {
    var host = document.getElementById("conversion-table");
    if (!host) return;
    fetchJSON("industrial.json").then(function (d) {
      clear(host);
      var c = d.delivery_conversion;
      if (!c || !c.available) {
        host.appendChild(el("p", {}, ["No overlapping test and independent delivery evidence is available."]));
        return;
      }
      var period = document.getElementById("conversion-period");
      if (period) period.textContent = c.coverage.from + " – " + c.coverage.to + " UTC";
      host.appendChild(el("p", {}, [
        c.candidates + " observed cohort cases · " + c.identity_matched +
        " matched first-flight identities · " + c.reported_deliveries +
        " independently reported deliveries · " + c.unmatched +
        " without a reported delivery match. Median time to reported delivery among matched deliveries: " +
        (c.median_days === null ? "—" : c.median_days + " days") + "."
      ]));
      host.appendChild(el("p", { class: "section-note" }, [
        "Reference source: ", el("a", {href: c.source}, ["Phil’s Airline Fleet News"]),
        ". Reference reporting ends " + c.coverage.to +
        "; ADS-B archive ends " + c.archive_as_of +
        ". Retrospective evidence, not a real-time forecast."
      ]));
      function makeTable(headers, rows) {
        var table = el("table", {class: "data-table"});
        table.appendChild(el("thead", {}, [el("tr", {}, headers.map(function (h) {return el("th", {}, [h]);}))]));
        var body = el("tbody", {});
        rows.forEach(function (row) {body.appendChild(el("tr", {}, row.map(function (v, i) {
          return el(i ? "td" : "th", i ? {} : {scope: "row"}, [v === null ? "—" : (typeof v === "object" ? v : String(v))]);
        })));});
        table.appendChild(body);
        return table;
      }
      host.appendChild(makeTable(["Follow-up", "Mature cases", "Reported within window", "Documented share (lower bound)"],
        c.windows.map(function (w) {
          return [w.days + " days", w.eligible, w.reported, w.share_pct === null ? null : w.share_pct + "%"];
        })));
      host.appendChild(el("p", {class: "section-note"}, ["Only cases old enough for the full follow-up enter each denominator. Incomplete source coverage can depress the documented share; the remainder is not evidence of failure."]));
      host.appendChild(makeTable(["Programme", "Cases", "Identity matches", "Reported deliveries", "Median days (matched only)"],
        c.programmes.map(function (p) {return [p.family, p.candidates, p.identity_matched, p.reported_deliveries, p.median_days];})));
      if (c.weeks.length) {
        var cohorts = el("details", {}, [el("summary", {}, ["Weekly cohorts and 30-day documented conversion"])]);
        cohorts.appendChild(makeTable(["Week starting", "Cases", "Mature (30d)", "Reported within 30d", "Documented share"],
          c.weeks.slice().reverse().map(function (w) {
            var m = w.windows.find(function (x) {return x.days === 30;});
            return [w.week_start, w.candidates, m.eligible, m.reported, m.share_pct === null ? null : m.share_pct + "%"];
          })));
        host.appendChild(cohorts);
      }
      if (c.matches.length) {
        var details = el("details", {}, [el("summary", {}, ["Inspect matched aircraft and reported deliveries"])]);
        details.appendChild(makeTable(["Programme", "MSN", "Registration", "Observed test", "Reported delivery", "Days", "Evidence"],
          c.matches.map(function (m) {return [m.family, m.msn, m.registration, m.first, m.delivery, m.days,
            el("span", {}, [el("a", {href: m.first_source}, ["First flight"]), " · ", el("a", {href: m.delivery_source}, ["Delivery"])])];})));
        host.appendChild(details);
      }
    }).catch(function () {
      clear(host); host.appendChild(el("p", {}, ["Test-to-delivery evidence unavailable."]));
    });
  }

  // ---------- dashboard: aircraft table ----------
  function aircraftTable(records, opts) {
    opts = opts || {};
    var wrap = el("div", {});
    var bar = el("div", { class: "filter-bar" });
    var search = el("input", { type: "search", placeholder: "Search registration, ICAO, callsign, type…", "aria-label": "Search aircraft" });
    bar.appendChild(search);
    wrap.appendChild(bar);

    var table = el("table", { class: "data-table" });
    var thead = el("thead", {}, [el("tr", {}, [
      el("th", {}, ["Registration"]), el("th", {}, ["ICAO"]), el("th", {}, ["Type"]),
      el("th", {}, ["Callsign"]), el("th", {}, ["Category"]), el("th", {}, ["Confidence"]),
      el("th", {}, ["Days"]), el("th", {}, ["Points"]), el("th", {}, ["Min dist"])
    ])]);
    var tbody = el("tbody", {});
    table.appendChild(thead); table.appendChild(tbody);
    wrap.appendChild(table);

    function rowMatches(r, q) {
      if (!q) return true;
      q = q.toLowerCase();
      return [r.registration, r.icao, r.callsigns, r.actype]
        .some(function (v) { return v && String(v).toLowerCase().indexOf(q) !== -1; });
    }

    function render(q) {
      clear(tbody);
      var shown = 0;
      records.forEach(function (r) {
        if (!rowMatches(r, q)) return;
        if (opts.limit && shown >= opts.limit) return;
        shown++;
        var tr = el("tr", {}, [
          el("td", { class: "mono" }, [r.icao
            ? el("a", { href: siteUrl("/aircraft/" + r.icao + "/") }, [r.registration || r.icao])
            : (r.registration || "—")]),
          el("td", { class: "mono" }, [r.icao || "—"]),
          el("td", {}, [r.actype || "—"]),
          el("td", { class: "mono" }, [r.callsigns || "—"]),
          el("td", {}, [r.category || "—"]),
          el("td", {}, [el("span", { class: "conf conf-" + (r.confidence || "UNKNOWN") }, [r.confidence || "UNKNOWN"])]),
          el("td", {}, [fmt(r.days_observed)]),
          el("td", {}, [fmt(r.points)]),
          el("td", {}, [r.min_dist_km !== null && r.min_dist_km !== undefined ? r.min_dist_km.toFixed(2) + " km" : "—"])
        ]);
        tbody.appendChild(tr);
      });
      if (!shown) tbody.appendChild(el("tr", {}, [el("td", { colspan: "9" }, ["No matching aircraft."])]));
    }

    search.addEventListener("input", function () { render(search.value); });
    render("");
    return wrap;
  }

  // ---------- dashboards per page ----------
  function dashboardActivity() {
    var host = document.getElementById("dashboard");
    Promise.all([fetchJSON("daily.json"), fetchJSON("monthly.json")]).then(function (res) {
      clear(host);
      var daily = res[0], monthly = res[1];
      // reuse the chart wiring by rendering into a fresh canvas
      var box = el("div", { class: "chart-box" });
      var canvas = el("canvas", { id: "activity-chart", role: "img", "aria-label": "Activity chart" });
      box.appendChild(canvas);
      host.appendChild(box);
      var controls = el("div", { class: "chart-controls", id: "chart-controls" });
      ["airbus_candidates", "test_flight_candidates", "beluga_movements", "new_aircraft"]
        .filter(function (s) { return s !== "beluga_movements" || SITE.beluga; })
        .forEach(function (s, i) {
        var b = el("button", { class: "chip" + (i === 0 ? " is-active" : ""), "data-series": s }, [seriesLabel(s)]);
        controls.appendChild(b);
      });
      host.insertBefore(controls, box);
      renderChart(daily, monthly);
      wireChartControls(daily, monthly);
    }).catch(function (err) {
      clear(host); host.appendChild(el("p", { class: "loading" }, ["Could not load activity data: " + err.message]));
    });
  }

  function dashboardTestFlights() {
    var host = document.getElementById("dashboard");
    Promise.all([fetchJSON("aircraft.json"), fetchJSON("daily.json")]).then(function (res) {
      clear(host);
      var records = (res[0].aircraft || []).filter(function (r) {
        return r.category === "test_candidate";
      });
      host.appendChild(el("p", { class: "section-note" }, [
        records.length + " candidate test-flight aircraft in the processed window. " +
        "These are ADS-B-derived candidates, not official Airbus flight-test statistics."
      ]));
      host.appendChild(aircraftTable(records, {}));
    }).catch(function (err) {
      clear(host); host.appendChild(el("p", { class: "loading" }, ["Could not load: " + err.message]));
    });
  }

  function dashboardAircraft() {
    var host = document.getElementById("dashboard");
    fetchJSON("aircraft.json").then(function (res) {
      clear(host);
      var records = res.aircraft || [];
      host.appendChild(el("p", { class: "section-note" }, [
        fmt(records.length) + " aircraft observed. Filter by registration, ICAO hex, type or callsign."
      ]));
      host.appendChild(aircraftTable(records, {}));

      // Comparison lives on the same page, below the directory.
      if (document.getElementById("compare-section") &&
          !document.getElementById("compare-tool")) {
        var section = document.getElementById("compare-section");
        var tool = el("div", { id: "compare-tool" });
        section.appendChild(tool);
        dashboardAircraftCompare();
      }
    }).catch(function (err) {
      clear(host); host.appendChild(el("p", { class: "loading" }, ["Could not load: " + err.message]));
    });
  }

  // ---------- dashboard: compare two aircraft ----------
  // Values come straight from itineraries.json (computed from full-trace O/D).
  // Rendered only on demand: the file is ~2 MB, so it is never fetched unless
  // the visitor actually opens the comparison.
  var COMPARE_FIELDS = [
    ["registration", "Registration"],
    ["actype", "Type"],
    ["category", "Category"],
    ["first_seen", "First local observation"],
    ["last_seen", "Last local observation"],
    ["active_days", "Active days"],
    ["local_days", "Days with " + SITE.name + " presence"],
    ["n_periods", "Lifecycle periods"],
    ["n_departures", "Departures"],
    ["n_arrivals", "Arrivals"],
    ["n_elsewhere", "Airports observed elsewhere"]
  ];

  function runCompare(a, b) {
    var host = document.getElementById("compare-out");
    clear(host);
    if (!a || !b) {
      host.appendChild(el("p", { class: "loading" },
        ["Pick two aircraft to compare."]));
      return;
    }
    var table = el("table", { class: "data-table compare-table" });
    table.appendChild(el("thead", {}, [el("tr", {}, [
      el("th", {}, ["Indicator"]),
      el("th", {}, [a.registration || a.icao]),
      el("th", {}, [b.registration || b.icao])
    ])]));
    var tbody = el("tbody", {});
    COMPARE_FIELDS.forEach(function (f) {
      var va = a[f[0]], vb = b[f[0]];
      function show(v) {
        if (v === null || v === undefined || v === "") return "—";
        return typeof v === "number" ? fmt(v) : String(v);
      }
      var row = el("tr", {}, [
        el("th", { scope: "row" }, [f[1]]),
        el("td", { class: va !== vb ? "cmp-diff" : "" }, [show(va)]),
        el("td", { class: va !== vb ? "cmp-diff" : "" }, [show(vb)])
      ]);
      tbody.appendChild(row);
    });
    table.appendChild(tbody);
    host.appendChild(table);

    // Shared and distinct airports, the most useful qualitative difference.
    function setOf(r) { return (r.observed_elsewhere || []).slice(); }
    var sa = setOf(a), sb = setOf(b);
    var shared = sa.filter(function (x) { return sb.indexOf(x) !== -1; });
    var onlyA = sa.filter(function (x) { return sb.indexOf(x) === -1; });
    var onlyB = sb.filter(function (x) { return sa.indexOf(x) === -1; });
    function chips(label, list) {
      if (!list.length) return null;
      return el("div", { class: "itinerary-block" }, [
        el("h3", { class: "section-sub" }, [label]),
        el("div", { class: "chip-row" }, list.map(function (c) {
          return el("span", { class: "ap-chip" }, [c]);
        }))
      ]);
    }
    [chips("Shared airports", shared),
     chips("Only " + (a.registration || a.icao), onlyA),
     chips("Only " + (b.registration || b.icao), onlyB)
    ].forEach(function (n) { if (n) host.appendChild(n); });
  }

  function dashboardAircraftCompare() {
    var host = document.getElementById("compare-tool");
    if (!host) return;
    function picker(id, label) {
      return el("div", { class: "cmp-pick" }, [
        el("label", { "for": id }, [label]),
        el("input", { id: id, type: "search", placeholder: "Registration or ICAO hex",
                      "aria-label": label, autocomplete: "off" }),
        el("ul", { class: "cmp-results", id: id + "-results" })
      ]);
    }
    host.appendChild(el("p", { class: "section-note" }, [
      "Compare two aircraft on their observed lifecycle. Values are generated from the dataset; " +
      "an airport absent from a list means it was not observed there, not that it never went."
    ]));
    var picks = el("div", { class: "cmp-picks" }, [
      picker("cmp-a", "Aircraft A"),
      picker("cmp-b", "Aircraft B")
    ]);
    host.appendChild(picks);
    var out = el("div", { id: "compare-out" }, [
      el("p", { class: "loading" }, ["Pick two aircraft to compare."])
    ]);
    host.appendChild(out);

    var itineraries = null, chosen = { a: null, b: null };

    function wire(side) {
      var input = document.getElementById("cmp-" + side);
      var results = document.getElementById("cmp-" + side + "-results");
      if (!input) return;
      input.addEventListener("input", function () {
        var q = input.value.trim().toLowerCase();
        clear(results);
        if (!itineraries || q.length < 2) return;
        itineraries.filter(function (r) {
          return (r.registration || "").toLowerCase().indexOf(q) !== -1 ||
                 (r.icao || "").toLowerCase().indexOf(q) !== -1;
        }).slice(0, 8).forEach(function (r) {
          var li = el("li", {}, [
            el("button", { type: "button", class: "cmp-option" }, [
              (r.registration || r.icao) + " · " + (r.actype || "?")
            ])
          ]);
          li.firstChild.addEventListener("click", function () {
            chosen[side] = r;
            input.value = (r.registration || r.icao);
            clear(results);
            runCompare(chosen.a, chosen.b);
          });
          results.appendChild(li);
        });
      });
    }

    fetchJSON("itineraries.json").then(function (res) {
      itineraries = (res && res.aircraft) || [];
      wire("a"); wire("b");
    }).catch(function (err) {
      clear(out);
      out.appendChild(el("p", { class: "loading" },
        ["Could not load itineraries: " + err.message]));
    });
  }

  function dashboardBeluga() {
    var host = document.getElementById("dashboard");
    if (!SITE.beluga) {
      // The /beluga/ page is unlinked on A220 sites; say so instead of
      // rendering an empty zero-traffic dashboard.
      host.appendChild(el("p", { class: "section-note" }, [
        "Beluga logistics are tracked at Toulouse only; this site has no Beluga traffic."
      ]));
      return;
    }
    fetchJSON("aircraft.json").then(function (res) {
      clear(host);
      var records = (res.aircraft || []).filter(function (r) { return r.category === "beluga"; });
      host.appendChild(el("p", { class: "section-note" }, [
        records.length + " Beluga freighter(s) identified. Beluga operations are an industrial " +
        "logistics indicator, not direct evidence of production output."
      ]));
      host.appendChild(aircraftTable(records, {}));
    }).catch(function (err) {
      clear(host); host.appendChild(el("p", { class: "loading" }, ["Could not load: " + err.message]));
    });
  }

  var MAP_COLORS = { test_candidate: "#2957bb", beluga: "#b45412", airbus_type: "#64748b", other: "#3b4a63" };

  // Approximate facility references only. Never used for aircraft classification.
  var CHART = "https://www.sia.aviation-civile.gouv.fr/media/dvd/eAIP_26_NOV_2026/FRANCE/AIRAC-2026-11-26/html/eAIP/Cartes/LFBO/AD_2_LFBO_GMC_01.pdf";
  var AIRPORTS = {
    LFBO: { name: "Toulouse", slug: "toulouse", places: [
      [43.65102, 1.35519, "Lagardère", "A320 family assembly apron", CHART],
      [43.63336, 1.34981, "Ziegler", "Aircraft apron near the delivery centre", CHART],
      [43.62516, 1.34710, "Clément Ader", "Widebody assembly campus", "https://www.airbus.com/sites/g/files/jlcbta136/files/2021-11/Welcome-on-board-France-Sites.pdf#page=4"],
      [43.62368, 1.35927, "Bikini", "Engine run-up area", CHART],
      [43.61892, 1.36082, "Vendée", "Saint-Martin aircraft parking", CHART],
      [43.63168, 1.36865, "Blagnac 2", "Commercial apron", CHART]
    ] },
    KBFM: { name: "Mobile", slug: "mobile", places: [
      [30.63541, -88.07128, "Airbus Mobile", "A220 and A320 family assembly campus", "https://mapcarta.com/W1253447178"],
      [30.64335, -88.06960, "ST Engineering", "Aircraft maintenance and overhaul campus", "https://registryhound.com/epa/entity/110000780414"],
      [30.63531, -88.07706, "Signature", "General aviation services", "https://mapcarta.com/W362683776"]
    ] },
    CYMX: { name: "Mirabel", slug: "mirabel", places: [
      [45.6873, -74.0199, "Airbus Canada", "A220 final assembly campus", "https://pollution-waste.canada.ca/sradapi/v2/npri/Details/ReportPdf?language=4105&npriId=6216&reportYear=2023"],
      [45.67531, -74.04931, "Airbus Atlantic", "Aerostructures and systems integration", "https://mapcarta.com/N6923577079"],
      [45.67775, -74.03218, "Avianor", "Aircraft heavy maintenance", "https://mapcarta.com/W92687398"],
      [45.67649, -74.05619, "Pratt & Whitney", "Engine assembly and flight testing", "https://mapcarta.com/W182100426"]
    ] }
  };

  function dashboardMap() {
    var host = document.getElementById("dashboard");
    clear(host);
    if (typeof L === "undefined") {
      host.textContent = "Map library unavailable.";
      return;
    }
    var airport = AIRPORTS[SITE.icao] || { places: [] };
    var nav = el("nav", { class: "ap-nav", "aria-label": "Airport maps" });
    Object.keys(AIRPORTS).forEach(function (code) {
      var a = AIRPORTS[code];
      var link = el("a", { href: new URL("../" + a.slug + "/map/", new URL(BASE, location.href)).href }, [a.name + " · " + code]);
      if (code === SITE.icao) link.setAttribute("aria-current", "page");
      nav.appendChild(link);
    });
    host.appendChild(nav);
    function control(label, choices) {
      var select = el("select", { "aria-label": label });
      choices.forEach(function (c) { select.add(new Option(c[1], c[0])); });
      return select;
    }
    function button(text, fn) {
      var b = el("button", { type: "button" }, [text]);
      b.onclick = fn;
      return b;
    }
    var day = control("Archive day UTC", []);
    var mode = control("View", [["ground", "Ground movements"], ["flight", "Flight overview"]]);
    var aircraft = control("Aircraft", []);
    var reset = button("Reset view", home);
    var labels = el("input", { type: "checkbox" });
    labels.checked = true;
    var filters = el("div", { class: "map-cats" });
    var categories = Object.keys(MAP_COLORS);
    if (!SITE.beluga) categories.splice(1, 1);
    var checks = categories.map(function (category) {
      var cb = el("input", { type: "checkbox", value: category });
      cb.checked = true;
      cb.onchange = populate;
      filters.appendChild(el("label", { class: "map-cat" }, [cb, category.replace(/_/g, " ")]));
      return cb;
    });
    host.appendChild(el("div", { class: "ap-controls" }, [mode, day, aircraft, reset]));
    host.appendChild(el("div", { class: "ap-controls" }, [filters, el("label", { class: "map-cat" }, [labels, "Facility labels"])]));
    var div = el("div", { id: "dashboard-map" });
    host.appendChild(el("div", { class: "map-box" }, [div]));
    var map = L.map(div, { preferCanvas: true });
    var centre = [SITE.lat, SITE.lon];
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors', maxZoom: 19
    }).addTo(map);
    var traffic = L.layerGroup().addTo(map);
    var marks = L.layerGroup().addTo(map);
    var status = el("p", { class: "section-note", role: "status" }, ["Loading archive…"]);
    var slider = el("input", { type: "range", min: 0, step: 1, "aria-label": "Observed position" });
    var clock = el("output");
    var play = button("Play fixes", toggle);
    var replay = el("div", { class: "ap-controls" }, [play, slider, clock]);
    replay.hidden = true;
    host.appendChild(replay);
    host.appendChild(status);
    var directory = el("div", { class: "ap-places" });
    host.appendChild(directory);
    var pins = [];
    airport.places.forEach(function (place, i) {
      var point = place.slice(0, 2);
      var name = (i + 1) + " · " + place[2];
      var pin = L.marker(point, { title: place[2], icon: L.divIcon({
        className: "ap-pin", iconSize: [24, 24], html: String(i + 1)
      }) }).addTo(marks);
      pin.bindPopup(el("div", {}, [el("strong", {}, [place[2]]), el("p", {}, [place[3] + " · approximate"]),
        el("a", { href: place[4], target: "_blank", rel: "noopener" }, ["Location source"])]));
      pins.push(pin);
      var b = button(name, function () {
        labels.checked = true;
        map.addLayer(marks);
        map.setView(point, 16, { animate: false });
        pin.openPopup();
      });
      b.appendChild(el("span", {}, [place[3]]));
      directory.appendChild(b);
    });
    labels.onchange = function () { if (labels.checked) map.addLayer(marks); else map.removeLayer(marks); };
    function updateLabels() {
      var occupied = pins.map(function (pin) { return map.latLngToContainerPoint(pin.getLatLng()); });
      pins.forEach(function (pin, i) {
        pin.unbindTooltip();
        var pt = map.latLngToContainerPoint(pin.getLatLng());
        var left = pt.x > map.getSize().x / 2;
        var x = pt.x + (left ? -85 : 85);
        if (occupied.some(function (q) { return Math.abs(x - q.x) < (q.label ? 150 : 81) && Math.abs(pt.y - q.y) < 34; })) return;
        occupied.push({ x: x, y: pt.y, label: true });
        pin.bindTooltip(airport.places[i][2], { permanent: true, direction: left ? "left" : "right", offset: [left ? -10 : 10, 0] });
      });
    }
    map.on("moveend", updateLabels);
    function home() {
      if (mode.value === "flight") map.setView(centre, 11, { animate: false });
      else map.fitBounds(airport.places.map(function (p) { return p.slice(0, 2); }).concat([centre]),
                         { padding: [40, 55], maxZoom: 15, animate: false });
    }
    home();
    var geo = null, serial = 0, timer, fixes = [], cursor;
    function utc(seconds) { return new Date(seconds * 1000).toISOString().slice(11, 19) + " UTC"; }
    function stop() { clearInterval(timer); timer = null; play.textContent = "Play fixes"; }
    function seek() {
      var fix = fixes[Number(slider.value)];
      cursor.setLatLng([fix[1], fix[0]]);
      clock.textContent = utc(fix[2]);
      if (!map.getBounds().contains(cursor.getLatLng())) map.panTo(cursor.getLatLng(), { animate: false });
    }
    function toggle() {
      if (timer) { stop(); return; }
      if (+slider.value === fixes.length - 1) slider.value = 0;
      seek();
      play.textContent = "Pause";
      timer = setInterval(function () {
        slider.stepUp();
        seek();
        if (+slider.value >= fixes.length - 1) stop();
      }, 350);
    }
    slider.oninput = function () { stop(); seek(); };
    function allowed(p) {
      return checks.some(function (cb) { return cb.checked && cb.value === (MAP_COLORS[p.category] ? p.category : "other"); });
    }
    function identity(p) { return [p.registration || p.icao, p.actype, p.icao !== p.registration && p.registration ? p.icao : ""].filter(Boolean).join(" · "); }
    function populate() {
      clear(aircraft);
      aircraft.add(new Option("All aircraft", ""));
      aircraft.hidden = mode.value === "flight";
      if (geo && !aircraft.hidden) {
        (geo.ground || []).filter(allowed).sort(function (a,b) { return identity(a).localeCompare(identity(b)); })
          .forEach(function (p) { aircraft.add(new Option(identity(p), p.icao)); });
      }
      draw();
    }
    function draw() {
      stop();
      map.closePopup();
      traffic.clearLayers();
      fixes = [];
      replay.hidden = true;
      if (!geo) return;
      var count = 0;
      if (mode.value === "flight") {
        [5000, 30000].forEach(function (r) { L.circle(centre, {radius:r, weight:1, fillOpacity:0.03}).addTo(traffic); });
        geo.features.forEach(function (f) {
          var p = f.properties;
          if (!allowed(p)) return;
          var line = L.polyline(f.geometry.coordinates.map(function (x) { return [x[1],x[0]]; }),
            {color: MAP_COLORS[p.category] || MAP_COLORS.other, weight: 2}).addTo(traffic);
          line.bindPopup(el("div", {}, [identity(p), el("br"), [p.callsign,p.category,p.confidence,p.points + " fixes",p.distance_km + " km"].join(" · ")]));
          count++;
        });
        status.textContent = count + " flight tracks · 5 and 30 km rings";
        return;
      }
      if (!geo.ground) { status.textContent = "No timed ground layer in this archive. Flight overview is available."; return; }
      geo.ground.forEach(function (p) {
        if (!allowed(p) || (aircraft.value && aircraft.value !== p.icao)) return;
        count++;
        p.paths.forEach(function (path) {
          var coords = path.map(function (x) { return [x[1], x[0]]; });
          var style = {color: MAP_COLORS[p.category] || MAP_COLORS.other, weight: aircraft.value ? 4 : 2.5, opacity: 0.85};
          var line = L.polyline(coords, style).addTo(traffic);
          var dot = L.circleMarker(coords[coords.length - 1], { radius: 4, color: style.color, fillOpacity: 1 }).addTo(traffic);
          function choose() { aircraft.value = p.icao; draw(); }
          [line, dot].forEach(function (item) { item.bindTooltip(el("span", {}, [identity(p) + " · " + utc(path[0][2])])).on("click", choose); });
          if (aircraft.value) path.forEach(function (fix) { fixes.push(fix); });
        });
      });
      status.textContent = count ? count + " aircraft · select a track to replay recorded fixes. Dots mark segment ends." : "No matching ground tracks with at least two fixes.";
      if (fixes.length) {
        replay.hidden = false;
        slider.max = fixes.length - 1;
        slider.value = 0;
        cursor = L.circleMarker(centre, { radius: 7, color: "#fff", fillColor: "#b83214", weight: 2, fillOpacity: 1 }).addTo(traffic);
        map.fitBounds(fixes.map(function (f) { return [f[1],f[0]]; }), { padding: [35,35], maxZoom: 17, animate: false });
        seek();
        status.textContent = aircraft.selectedOptions[0].text + " · " + fixes.length + " displayed fixes · gaps skipped";
      }
    }
    aircraft.onchange = draw;
    mode.onchange = function () {
      checks.forEach(function (cb) { cb.checked = mode.value === "ground" || cb.value === "test_candidate" || cb.value === "beluga"; });
      home();
      populate();
    };
    day.onchange = function () {
      var request = ++serial;
      home();
      geo = null;
      populate();
      status.textContent = "Loading " + day.value + "…";
      fetchJSON("maps/" + day.value + ".geojson").then(function (data) {
        if (request !== serial) return;
        geo = data;
        populate();
      }).catch(function () { if (request === serial) status.textContent = "No tracks available for " + day.value; });
    };
    fetchJSON("maps/index.json").then(function (index) {
      (index.days || []).forEach(function (d) { day.add(new Option(d.date + " UTC", d.date)); });
      if (!day.length) { status.textContent = "No archive days available."; return; }
      day.selectedIndex = day.length - 1;
      day.onchange();
    }).catch(function () { status.textContent = "Archive unavailable. Facility locations are still shown."; });
  }

  function dashboardAnalysis() {
    var host = document.getElementById("dashboard");
    Promise.all([fetchJSON("indicators.json"), fetchJSON("monthly.json")]).then(function (res) {
      clear(host);
      var ind = res[0], monthly = res[1];
      var d = ind.detail || {};
      var months = (monthly.months || []);
      var list = el("div", {});
      var insights = [
        "The processed window covers " + fmt((ind.reporting_period || {}).days_processed) +
          " archive day(s), with " + fmt(d.coverage_pct) + "% coverage of the available releases.",
        fmt(d.test_candidate_aircraft) + " Airbus test candidates and " + fmt(d.beluga_aircraft) +
          " Beluga freighters have been classified.",
        "Cumulative candidate test-flight movements: " + fmt(d.test_movements || d.candidate_movements) + "."
      ];
      if (months.length) {
        var last = months[months.length - 1];
        insights.push("Most recent month (" + last.month + "): " + fmt(last.unique_aircraft) +
          " unique aircraft, " + fmt(last.airbus_candidates) + " Airbus-related.");
      }
      insights.forEach(function (text) {
        list.appendChild(el("p", { class: "section-note" }, [text]));
      });
      host.appendChild(el("p", { class: "section-note" }, [
        "Insights below are generated from the calculated datasets. Where the data does not " +
        "support a claim, none is made."
      ]));
      host.appendChild(list);
    }).catch(function (err) {
      clear(host); host.appendChild(el("p", { class: "loading" }, ["Could not load: " + err.message]));
    });
  }

  // ---------- homepage: activity heatmap (cal-heatmap) ----------
  // ---------- homepage: activity heatmap (custom SVG, replaces cal-heatmap) ----------
  // Full control over the colour scale: quantile buckets so every variable
  // shows visible variation, and a continuous week grid so months join with no
  // gaps. Toggle buttons switch the plotted variable.
  var HEATMAP_RAMP = ["#e1edff", "#bfd7fe", "#91b6f2", "#5686d5", "#2c59b3", "#163577"];
  var HEATMAP_EMPTY = "#e7e8eb";
  var HEATMAP_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  // Beluga freighters serve Toulouse only: hide the Beluga variable on sites
  // whose SITE_META.beluga is false (Mirabel, Mobile).
  var HEATMAP_METRICS = [
    { key: "unique_aircraft", label: "Unique aircraft" },
    { key: "airbus_candidates", label: "Airbus candidates" },
    { key: "test_flight_candidates", label: "Test flights" },
    { key: "beluga_movements", label: "Beluga" },
    { key: "new_aircraft", label: "First observed" }
  ].filter(function (m) { return m.key !== "beluga_movements" || SITE.beluga; });
  var heatmapMetric = "unique_aircraft";

  // Quantile bucket: rank of v among sortedVals mapped to a ramp index. Equal
  // values share a bucket so ties render identically; sparse variables still
  // spread across the ramp instead of collapsing to one flat colour.
  function heatmapBucket(sortedVals, v, rampLen) {
    var n = sortedVals.length;
    if (!n) return 0;
    var lo = 0, hi = n;
    while (lo < hi) {
      var mid = (lo + hi) >> 1;
      if (sortedVals[mid] < v) lo = mid + 1; else hi = mid;
    }
    var b = Math.floor((lo / n) * rampLen);
    return b >= rampLen ? rampLen - 1 : b;
  }

  function renderHeatmap(daily) {
    var host = document.getElementById("activity-heatmap");
    if (!host) return;
    clear(host);
    var dates = daily.dates || [];
    if (!dates.length) {
      host.appendChild(el("p", { class: "loading" }, ["No daily data yet."]));
      return;
    }
    var byDate = {}, values = daily[heatmapMetric] || [], i;
    for (i = 0; i < dates.length; i++) byDate[dates[i]] = values[i];
    var sorted = [];
    for (i = 0; i < values.length; i++) {
      if (values[i] !== null && values[i] !== undefined) sorted.push(values[i]);
    }
    sorted.sort(function (a, b) { return a - b; });
    if (!sorted.length) {
      host.appendChild(el("p", { class: "loading" }, ["No data for this variable yet."]));
      return;
    }
    var minV = sorted[0], maxV = sorted[sorted.length - 1];

    // Week-aligned grid (Monday-first); months flow continuously with no gaps.
    var year = parseInt(String(dates[0]).slice(0, 4), 10) || new Date().getUTCFullYear();
    var jan1 = Date.UTC(year, 0, 1), dec31 = Date.UTC(year, 11, 31);
    var gridStart = jan1 - ((new Date(jan1).getUTCDay() + 6) % 7) * 86400000;
    var weeks = Math.ceil((Math.round((dec31 - gridStart) / 86400000) + 1) / 7);

    var cell = 13, gap = 3, step = cell + gap, labelW = 34, monthH = 20;
    var width = labelW + weeks * step, height = monthH + 7 * step;
    var svgEl = svg("svg", {
      "class": "hm-svg", width: width, height: height,
      viewBox: "0 0 " + width + " " + height,
      xmlns: SVG_NS, role: "img",
      "aria-label": "Daily " + heatmapMetric + " heatmap, " + year
    });

    var dowLabels = { 1: "Mon", 3: "Wed", 5: "Fri" };
    for (var r = 0; r < 7; r++) {
      if (dowLabels[r]) {
        svgEl.appendChild(svg("text", {
          "class": "hm-dow", x: 0, y: monthH + r * step + cell - 3
        }, dowLabels[r]));
      }
    }
    var lastCol = -1;
    for (var m = 0; m < 12; m++) {
      var col = Math.floor((Date.UTC(year, m, 1) - gridStart) / 86400000 / 7);
      if (col >= 0 && col < weeks && col !== lastCol) {
        svgEl.appendChild(svg("text", {
          "class": "hm-month", x: labelW + col * step, y: monthH - 8
        }, HEATMAP_MONTHS[m]));
        lastCol = col;
      }
    }
    for (var d = 0; d < weeks * 7; d++) {
      var iso = new Date(gridStart + d * 86400000).toISOString().slice(0, 10);
      var v = byDate[iso];
      var x = labelW + Math.floor(d / 7) * step, y = monthH + (d % 7) * step;
      var fill = HEATMAP_EMPTY, tip = iso + " · no data";
      if (v !== null && v !== undefined) {
        fill = HEATMAP_RAMP[heatmapBucket(sorted, v, HEATMAP_RAMP.length)];
        tip = iso + " · " + v;
      }
      var rect = svg("rect", {
        x: x, y: y, width: cell, height: cell, rx: 2.5, fill: fill
      });
      rect.appendChild(svg("title", null, tip));
      svgEl.appendChild(rect);
    }
    host.innerHTML = "";
    host.appendChild(svgEl);
    renderHeatmapLegend(minV, maxV);
  }

  function renderHeatmapLegend(minV, maxV) {
    var host = document.getElementById("heatmap-legend");
    if (!host) return;
    clear(host);
    host.appendChild(el("span", { class: "heatmap-leg-label" }, ["less · " + minV]));
    var sw = el("span", { class: "heatmap-swatches" });
    HEATMAP_RAMP.forEach(function (c) {
      sw.appendChild(el("span", { class: "heatmap-swatch", style: "background:" + c }));
    });
    host.appendChild(sw);
    host.appendChild(el("span", { class: "heatmap-leg-label" }, [maxV + " · more"]));
  }

  // Toggle buttons that switch which activity variable the heatmap plots.
  function wireHeatmapControls(daily) {
    var host = document.getElementById("heatmap-controls");
    if (!host) return;
    clear(host);
    HEATMAP_METRICS.forEach(function (metric) {
      var btn = el("button", {
        class: "chip" + (metric.key === heatmapMetric ? " is-active" : ""),
        type: "button",
        "data-metric": metric.key
      }, [metric.label]);
      btn.addEventListener("click", function () {
        if (heatmapMetric === metric.key) return;
        heatmapMetric = metric.key;
        var chips = host.querySelectorAll(".chip");
        for (var i = 0; i < chips.length; i++) chips[i].classList.remove("is-active");
        btn.classList.add("is-active"); btn.setAttribute("aria-pressed","true");
        renderHeatmap(daily);
      });
      host.appendChild(btn);
    });
  }

  // ---------- homepage: analytics charts ----------
  var ANALYTIC_PALETTE = ["#2957bb", "#b45412", "#0e8179", "#a78bfa", "#f472b6", "#fb923c", "#22d3ee", "#465570"];
  var ANALYTIC_GRID = "#e7ebf1";
  var ANALYTIC_TICK = "#64748b";

  function stdScales() {
    return {
      x: { ticks: { color: ANALYTIC_TICK, maxRotation: 0, autoSkip: true }, grid: { color: ANALYTIC_GRID } },
      y: { beginAtZero: true, ticks: { color: ANALYTIC_TICK }, grid: { color: ANALYTIC_GRID } }
    };
  }

  function renderTestDurationsChart(data) {
    var canvas = document.getElementById("chart-test-durations");
    if (!canvas || typeof Chart === "undefined") return;
    var ac = (data.aircraft || []).slice(0, 15);
    new Chart(canvas.getContext("2d"), {
      type: "bar",
      data: {
        labels: ac.map(function (a) { return a.registration || a.icao; }),
        datasets: [{ label: "Active test days", data: ac.map(function (a) { return a.active_days; }), backgroundColor: "#2957bb" }]
      },
      options: {
        indexAxis: "y", responsive: true, maintainAspectRatio: false,
        plugins: { legend: { display: false } },
        scales: {
          x: { beginAtZero: true, ticks: { color: ANALYTIC_TICK }, grid: { color: ANALYTIC_GRID } },
          y: { ticks: { color: "#465570", font: { size: 11 } }, grid: { display: false } }
        }
      }
    });
  }

  function renderTypeMixChart(data) {
    var canvas = document.getElementById("chart-type-mix");
    if (!canvas || typeof Chart === "undefined") return;
    var series = (data.series || []).slice().sort(function (a, b) { return (b.total || 0) - (a.total || 0); }).slice(0, 8);
    var datasets = series.map(function (s, i) {
      var c = ANALYTIC_PALETTE[i % ANALYTIC_PALETTE.length];
      return { label: s.actype, data: s.counts, borderColor: c, backgroundColor: c, borderWidth: 1 };
    });
    new Chart(canvas.getContext("2d"), {
      type: "bar",
      data: { labels: data.months || [], datasets: datasets },
      options: {
        responsive: true, maintainAspectRatio: false,
        interaction: { mode: "index", intersect: false },
        plugins: { legend: { labels: { color: "#465570", font: { size: 11 }, boxWidth: 12 } } },
        scales: stdScales()
      }
    });
  }

  function renderCadenceChart(data) {
    var canvas = document.getElementById("chart-cadence");
    if (!canvas || typeof Chart === "undefined") return;
    var months = data.months || [];
    var surge = {};
    (data.surges || []).forEach(function (s) { surge[s.month] = true; });
    var pointColors = months.map(function (m) { return surge[m] ? "#b45412" : "#2957bb"; });
    new Chart(canvas.getContext("2d"), {
      type: "bar",
      data: { labels: months, datasets: [{ label: "Fleet test-activity days", data: data.fleet_monthly_active_days || [], borderColor: "#2957bb", backgroundColor: pointColors, borderWidth: 1 }] },
      options: {
        responsive: true, maintainAspectRatio: false,
        interaction: { mode: "index", intersect: false },
        plugins: { legend: { display: false } },
        scales: stdScales()
      }
    });
  }

  function renderMonthDictChart(canvasId, label, dict, color, unit) {
    var canvas = document.getElementById(canvasId);
    if (!canvas || typeof Chart === "undefined" || !dict) return;
    var months = Object.keys(dict).sort();
    new Chart(canvas.getContext("2d"), {
      // Bars, not a line: the user asked for bars across the landing page, and
      // these series are monthly counts - a line implies continuity between
      // discrete periods. No fill/tension on bars.
      type: "bar",
      data: { labels: months, datasets: [{ label: label, data: months.map(function (m) { return dict[m]; }), borderColor: color, backgroundColor: color, borderWidth: 1 }] },
      options: {
        responsive: true, maintainAspectRatio: false,
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: { display: false },
          tooltip: {
            callbacks: {
              label: function (ctx) {
                var v = ctx.parsed.y;
                return label + ": " + fmt(v) + (unit || "");
              }
            }
          }
        },
        scales: stdScales()
      }
    });
  }

  function renderNewAirframesChart(data) {
    // "First appearances" fall every month by construction: the population of
    // aircraft flying into Toulouse is finite, so each month has fewer unseen
    // airframes left to discover. Plotting the raw count alone reads as
    // "Toulouse activity collapsed", which is false - the active fleet grows.
    //
    // So the series is the SHARE of that month's active fleet being seen for
    // the first time. A share makes the interpretation explicit: it is a
    // discovery rate over a closed population, not an arrival count.
    var newByMonth = data.monthly_new_arrivals || {};
    var activeByMonth = data.monthly_active_aircraft || {};
    var months = Object.keys(newByMonth).sort();
    var share = {};
    months.forEach(function (m) {
      var a = activeByMonth[m];
      if (a && newByMonth[m] !== undefined) {
        share[m] = Math.round((1000 * newByMonth[m]) / a) / 10;
      }
    });
    renderMonthDictChart(
      "chart-new-airframes",
      "First appearances as % of active fleet",
      share, "#0e8179", "%");
  }

  function renderBelugaChart(data) {
    renderMonthDictChart("chart-beluga", "Beluga observations", data.monthly_activity, "#b45412");
  }

  function renderSortieChart(data) {
    var canvas = document.getElementById("chart-sorties");
    if (!canvas || typeof Chart === "undefined") return;
    var byType = (data.by_actype || []).slice().sort(function (a, b) { return b.n_local_sorties - a.n_local_sorties; }).slice(0, 10);
    new Chart(canvas.getContext("2d"), {
      type: "bar",
      data: {
        labels: byType.map(function (t) { return t.actype; }),
        datasets: [{ label: "Local test sorties", data: byType.map(function (t) { return t.n_local_sorties; }), backgroundColor: "#a78bfa" }]
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        plugins: { legend: { display: false } },
        scales: stdScales()
      }
    });
  }

  function renderAnalytics() {
    Promise.all([
      fetchJSON("test_durations.json"),
      fetchJSON("type_mix.json"),
      fetchJSON("test_cadence.json"),
      fetchJSON("new_airframes.json"),
      fetchJSON("beluga_tracking.json"),
      fetchJSON("sortie_durations.json")
    ]).then(function (res) {
      renderTestDurationsChart(res[0]);
      renderTypeMixChart(res[1]);
      renderCadenceChart(res[2]);
      renderNewAirframesChart(res[3]);
      renderBelugaChart(res[4]);
      renderSortieChart(res[5]);
    }).catch(function (err) {
      console.error("analytics load failed:", err);
    });
  }

  // Lazy-load the analytics: the six JSONs (~2.4 MB) only fetch when the
  // section scrolls into view, keeping the initial homepage load light.
  function initAnalyticsLazy() {
    var section = document.getElementById("analytics-section");
    if (!section) return;
    var loaded = false;
    function load() { if (!loaded) { loaded = true; renderAnalytics(); } }
    if ("IntersectionObserver" in window) {
      var obs = new IntersectionObserver(function (entries) {
        if (entries[0].isIntersecting) { load(); obs.disconnect(); }
      }, { rootMargin: "300px" });
      obs.observe(section);
    } else {
      load();
    }
  }

  var DASHBOARDS = {
    activity: dashboardActivity,
    "test-flights": dashboardTestFlights,
    aircraft: dashboardAircraft,
    beluga: dashboardBeluga,
    map: dashboardMap,
    analysis: dashboardAnalysis
  };

  // ---------- nav toggle ----------
  function wireNav() {
    var more = document.querySelector(".nav-more");
    if (more) {
      document.addEventListener("click", function(e) { if (!more.contains(e.target)) more.open = false; });
      document.addEventListener("keydown", function(e) {
        if (e.key === "Escape" && more.open) { more.open = false; more.querySelector("summary").focus(); }
      });
    }
    var toggle = document.querySelector(".nav-toggle");
    var nav = document.getElementById("site-nav");
    if (toggle && nav) {
      toggle.addEventListener("click", function () {
        var open = nav.classList.toggle("is-open");
        toggle.setAttribute("aria-expanded", open ? "true" : "false");
      });
    }
  }

  // ---------- boot ----------
  function boot() {
    wireNav();
    if (document.getElementById("landing")) return;
    var dash = document.getElementById("dashboard");
    if (dash) {
      var type = dash.getAttribute("data-dashboard");
      var fn = DASHBOARDS[type];
      if (fn) fn();
      return;
    }
    // Full briefing
    initAnalyticsLazy();
    Promise.all([
      fetchJSON("indicators.json"),
      fetchJSON("daily.json"),
      fetchJSON("monthly.json"),
      fetchJSON("events.json")
    ]).then(function (res) {
      var indicators = res[0], daily = res[1], monthly = res[2], events = res[3];
      renderHeroMeta(indicators);
      renderCoverageWarning();
      renderCards(indicators);
      renderProduction();
      renderDeliveryConversion();
      renderChart(daily, monthly);
      wireChartControls(daily, monthly);
      renderEvents(events);
      renderHeatmap(daily);
      wireHeatmapControls(daily);
    }).catch(function (err) {
      console.error("data load failed:", err);
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
