/* Aircraft detail renderer — static/js/detail.js.
   Self-contained (no Chart.js / Leaflet / site.js). Reads the embedded JSON in
   #ac-data and renders identity, classification, evidence, activity stats and
   the event timeline into #detail. */
(function () {
  "use strict";

  function el(tag, attrs, children) {
    var node = document.createElement(tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (k) {
        if (k === "class") node.className = attrs[k];
        else node.setAttribute(k, attrs[k]);
      });
    }
    (children || []).forEach(function (c) {
      if (c === null || c === undefined) return;
      node.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
    });
    return node;
  }

  function fmt(n) {
    if (n === null || n === undefined || n === "") return "—";
    return Number(n).toLocaleString("en-GB");
  }

  function dt(ts) {
    if (!ts) return "—";
    try {
      return new Date(ts * 1000).toISOString().replace("T", " ").slice(0, 16) + "Z";
    } catch {
      return String(ts);
    }
  }

  function stat(k, v) {
    return el("div", { class: "stat" }, [
      el("div", { class: "k" }, [k]),
      el("div", { class: "v" }, [v])
    ]);
  }

  var TYPE_LABEL = {
    test_flight_candidate: "Test-flight candidate",
    beluga_movement: "Beluga movement",
    repeated_activity: "Repeated activity",
    first_observation: "First observation"
  };

  function render() {
    var host = document.getElementById("detail");
    var dataEl = document.getElementById("ac-data");
    if (!host) return;
    var data;
    try {
      data = JSON.parse(dataEl.textContent);
    } catch {
      host.appendChild(el("p", { class: "empty" }, ["Could not parse aircraft data."]));
      return;
    }
    var a = data.aircraft || {};
    var events = data.events || [];

    // --- header ---
    var header = el("div", { class: "ad-header" });
    header.appendChild(el("h1", { class: "ad-title" }, [
      el("span", { class: "ad-reg" }, [a.registration || a.icao || "Unknown"]),
      a.actype ? el("span", { class: "ad-type" }, [a.actype]) : null
    ]));
    header.appendChild(el("div", { class: "ad-badges" }, [
      el("span", { class: "badge badge-cat" }, [(a.category || "other").replace(/_/g, " ")]),
      el("span", { class: "badge badge-conf-" + (a.confidence || "UNKNOWN") }, [a.confidence || "UNKNOWN"])
    ]));
    var calls = (a.callsigns || "").split("|").filter(Boolean).slice(0, 6).join(", ");
    header.appendChild(el("div", { class: "ad-hex" }, [
      "ICAO " + (a.icao || "?") + (calls ? " · " + calls : "")
    ]));
    // Trade-press first flight (Phil's Airline Fleet News), when matched.
    if (a.first_flight && a.first_flight.date) {
      header.appendChild(el("div", { class: "ad-firstflight" }, [
        "First flight ",
        el("strong", {}, [a.first_flight.date]),
        (a.first_flight.site ? " · " + a.first_flight.site : ""),
        " (trade press: " + (a.first_flight.source || "") + ")"
      ]));
    }
    host.appendChild(header);

    // --- evidence ---
    if (a.evidence) {
      host.appendChild(el("div", { class: "evidence" }, [
        el("strong", {}, ["Classification evidence: "]),
        document.createTextNode(a.evidence)
      ]));
    }

    // --- activity stats ---
    host.appendChild(el("div", { class: "stats" }, [
      stat("First seen", dt(a.first_ts)),
      stat("Last seen", dt(a.last_ts)),
      stat("Days observed", fmt(a.days_observed)),
      stat("Total points", fmt(a.points)),
      stat("Local points", fmt(a.local_points)),
      stat("Min distance", a.min_dist_km != null ? a.min_dist_km.toFixed(2) + " km" : "—"),
      stat("Max altitude", a.max_alt_ft != null ? fmt(a.max_alt_ft) + " ft" : "—")
    ]));

    // --- lifecycle ---
    // Built from the per-aircraft itinerary (computed from full-trace O/D, so
    // destinations outside Toulouse are real observations, not guesses).
    var itin = data.itinerary;
    if (itin) {
      host.appendChild(el("h2", { class: "section-title" },
        ["Lifecycle and routes"]));

      host.appendChild(el("div", { class: "stats" }, [
        stat("First observed", itin.first_seen || "—"),
        stat("Last observed", itin.last_seen || "—"),
        stat("Active days", fmt(itin.active_days)),
        stat("Lifecycle periods", fmt(itin.n_periods)),
        stat("Departures", fmt(itin.n_departures)),
        stat("Arrivals", fmt(itin.n_arrivals)),
        stat("Airports elsewhere", fmt(itin.n_elsewhere))
      ]));

      // Periods: contiguous spans of activity, split by a configurable gap.
      if (itin.periods && itin.periods.length) {
        var pul = el("ul", { class: "timeline" });
        itin.periods.forEach(function (per) {
          pul.appendChild(el("li", {}, [
            el("div", { class: "t-date" }, [per.start + (per.end !== per.start ? " → " + per.end : "")]),
            el("div", { class: "t-type" }, ["Active period"]),
            el("div", { class: "t-meta" }, [per.days + " active day" + (per.days === 1 ? "" : "s")])
          ]));
        });
        host.appendChild(el("div", { class: "itinerary-block" }, [
          el("h3", { class: "section-sub" }, ["Activity periods"]),
          pul
        ]));
      }

      // Routes: departures and arrivals, most frequent first.
      function airportList(title, obj) {
        var keys = Object.keys(obj || {});
        if (!keys.length) return null;
        var ul2 = el("ul", { class: "airport-list" });
        keys.sort(function (x, y) { return obj[y] - obj[x]; }).slice(0, 12).forEach(function (code) {
          ul2.appendChild(el("li", {}, [
            el("span", { class: "ap-code" }, [code]),
            el("span", { class: "ap-n" }, [obj[code] + "×"])
          ]));
        });
        return el("div", { class: "itinerary-block" }, [
          el("h3", { class: "section-sub" }, [title]),
          ul2
        ]);
      }

      var routes = el("div", { class: "routes-grid" });
      var deps = airportList("Departed from", itin.departure_airports);
      var arrs = airportList("Arrived at", itin.arrival_airports);
      if (deps) routes.appendChild(deps);
      if (arrs) routes.appendChild(arrs);
      if (deps || arrs) host.appendChild(routes);

      // Observations outside Toulouse: the lifecycle element ordinary trackers
      // cannot provide. A missing airport means "not observed", not "never went".
      if (itin.observed_elsewhere && itin.observed_elsewhere.length) {
        host.appendChild(el("div", { class: "itinerary-block" }, [
          el("h3", { class: "section-sub" }, ["Observed elsewhere"]),
          el("p", { class: "itin-note" }, [
            "Airports this aircraft was seen at outside Toulouse. ADS-B coverage " +
            "is incomplete, so an absent airport means it was not observed, not that it never went there."
          ]),
          el("div", { class: "chip-row" }, itin.observed_elsewhere.map(function (code) {
            return el("span", { class: "ap-chip" }, [code]);
          }))
        ]));
      }

      if (itin.callsigns && itin.callsigns.length) {
        host.appendChild(el("div", { class: "itinerary-block" }, [
          el("h3", { class: "section-sub" }, ["Callsigns observed"]),
          el("div", { class: "chip-row" }, itin.callsigns.map(function (cs) {
            return el("span", { class: "ap-chip" }, [cs]);
          }))
        ]));
      }
    }

    // --- event timeline ---
    host.appendChild(el("h2", { class: "section-title" },
      ["Event timeline (" + events.length + ")"]));
    if (!events.length) {
      host.appendChild(el("p", { class: "empty" }, [
        "No events recorded for this aircraft in the processed window."
      ]));
    } else {
      var ul = el("ul", { class: "timeline" });
      events.slice().sort(function (x, y) {
        return (y.date || "").localeCompare(x.date || "");
      }).forEach(function (ev) {
        ul.appendChild(el("li", {}, [
          el("div", { class: "t-date" }, [ev.date || ""]),
          el("div", { class: "t-type t-type-" + (ev.type || "") },
            [TYPE_LABEL[ev.type] || ev.type || "event"]),
          el("div", { class: "t-meta" }, [
            (ev.callsign ? ev.callsign + " · " : "") + fmt(ev.points) + " pts" +
            (ev.min_dist_km != null ? " · " + ev.min_dist_km.toFixed(2) + " km" : "")
          ])
        ]));
      });
      host.appendChild(ul);
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", render);
  } else {
    render();
  }
})();
