(() => {
  // Calendar windows always end at the archive cutoff, even across gaps.
  function activitySeries(rows, end, key, length) {
    const byDate = new Map(rows.map((r) => [r.date, r]));
    const dateAt = (offset) =>
      new Date(Date.parse(end) + offset * 86400000).toISOString().slice(0, 10);
    return Array.from({ length }, (_, i) => {
      const offset = i + 1 - length;
      const date = dateAt(offset);
      const row = byDate.get(date);
      let reason = null;
      if (row?.coverage !== "full" && !(row?.coverage === "daily" && Object.hasOwn(summaryMeasures, key)))
        reason = row?.coverage === "summary" ? "Summary only" : "Missing";
      else if (!Number.isFinite(row[key])) reason = "Missing";
      else if (key === "entrants") {
        for (let n = 1; n <= 30; n++) {
          if (!["full", "summary"].includes(byDate.get(dateAt(offset - n))?.coverage)) {
            reason = "Insufficient history";
            break;
          }
        }
      }
      return { date, reason, value: reason ? null : row[key], disrupted: row?.disrupted };
    });
  }

  function total(days) {
    return days.length && days.every((d) => d.value != null)
      ? days.reduce((sum, d) => sum + d.value, 0)
      : null;
  }

  const summaryMeasures = {
    test_flight_candidates: "Test candidates",
    airbus_candidates: "Airbus candidates",
    unique_aircraft: "All aircraft",
  };

  function dailyObservations(data) {
    return data.dates.map((date, i) => {
      const row = { date, coverage: "daily" };
      for (const key of Object.keys(summaryMeasures)) row[key] = data[key]?.[i];
      return row;
    });
  }

  if (typeof document === "undefined") {
    module.exports = { activitySeries, total, dailyObservations };
    return;
  }
  const panel = document.querySelector("#pipeline");
  if (!panel) return;
  const status = panel.querySelector("[role=status]");
  const detail = panel.querySelector("#pipe-detail");
  function add(parent, tag, text, cls) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (cls) node.className = cls;
    parent.append(node);
    return node;
  }
  function table(parent, rows, columns) {
    if (!rows.length)
      return add(parent, "p", "No qualifying observations in this window.");
    const table = add(add(parent, "div", null, "pipe-scroll"), "table");
    const header = add(add(table, "thead"), "tr");
    for (const key of columns)
      add(header, "th", key.replaceAll("_", " ")).scope = "col";
    const body = add(table, "tbody");
    for (const item of rows) {
      const row = add(body, "tr");
      for (const key of columns) {
        const val = item[key];
        const td = add(row, "td");
        if (typeof val === "function") val(td);
        else td.textContent = val ?? "—";
      }
    }
  }
  function chart(rows) {
    add(detail, "h3", "Open inventory and aircraft flows");
    const box = add(detail, "div", null, "pipe-plot");
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 960 210");
    svg.setAttribute("role", "img");
    svg.setAttribute(
      "aria-label",
      "Observed open cases, entrants and outbound candidates by day. Missing days break the lines.",
    );
    const max = Math.max(
      1,
      ...rows.flatMap((r) => [r.active, r.entrants, r.exits]),
    );
    for (const [k, label, color] of [
      ["active", "Open", "#2049ac"],
      ["entrants", "Entries", "#087263"],
      ["exits", "Outbound", "#ac5010"],
    ]) {
      add(box, "span", "● " + label).style.color = color;
      const path = document.createElementNS(ns, "path");
      let d = "",
        move = true;
      rows.forEach((r, i) => {
        if (r[k] == null) {
          move = true;
          return;
        }
        d +=
          (move ? "M" : "L") +
          (12 + (936 * i) / Math.max(1, rows.length - 1)) +
          " " +
          (196 - (178 * r[k]) / max) +
          " ";
        move = false;
      });
      path.setAttribute("d", d);
      path.setAttribute("stroke", color);
      path.setAttribute("stroke-width", "3");
      path.setAttribute("fill", "none");
      svg.append(path);
    }
    box.append(svg);
    add(
      box,
      "small",
      rows[0].date +
        " — " +
        rows.at(-1).date +
        " · Daily counts from 0 to " +
        max +
        " · Gaps indicate missing coverage.",
    );
  }
  function directory(data) {
    add(detail, "h3", "Aircraft evidence");
    const tools = add(detail, "div", null, "pipe-tools");
    const search = add(tools, "input");
    search.placeholder = "Registration, ICAO, MSN…";
    search.setAttribute("aria-label", "Search aircraft");
    const selector = add(tools, "select");
    selector.setAttribute("aria-label", "Select cohort");
    for (const text of ["All aircraft", "Open", "Over 30 days", "Watchlist"])
      add(selector, "option", text);
    const list = add(detail, "div"),
      evidence = add(detail, "div");
    let watching = new Set();
    try {
      watching = new Set(
        JSON.parse(localStorage.getItem("lfbo-watch") || "[]"),
      );
    } catch {}
    function render() {
      list.replaceChildren();
      const items = data.aircraft.filter(
        (a) =>
          [true, !a.exit, !a.exit && a.age > 30, watching.has(a.icao)][
            selector.selectedIndex
          ] &&
          [a.registration, a.msn, a.icao, a.family, a.customer]
            .join(" ")
            .toLowerCase()
            .includes(search.value.toLowerCase()),
      );
      table(
        list,
        items.map((a) => ({
          ...a,
          aircraft: (td) => {
            add(td, "button", a.registration || a.icao).onclick = () => {
              evidence.replaceChildren();
              add(evidence, "h3", (a.registration || a.icao) + " · " + a.icao);
              add(
                evidence,
                "p",
                "First local ground evidence " +
                  (a.ground || "unknown") +
                  " · " +
                  (a.seconds / 3600).toFixed(1) +
                  " test hours · " +
                  a.returns +
                  " returns · " +
                  a.confidence,
              );
              add(evidence, "a", "Aircraft history ↗").href =
                panel.dataset.home +
                "aircraft/" +
                encodeURIComponent(a.icao) +
                "/";
              table(evidence, a.events, [
                "date",
                "origin",
                "destination",
                "seconds",
                "quality",
                "leg_id",
              ]);
              evidence.scrollIntoView({ block: "nearest" });
            };
          },
          watch: (td) => {
            add(
              td,
              "button",
              watching.has(a.icao) ? "Remove" : "Watch",
            ).onclick = () => {
              if (watching.has(a.icao)) watching.delete(a.icao);
              else watching.add(a.icao);
              try {
                localStorage.setItem(
                  "lfbo-watch",
                  JSON.stringify([...watching]),
                );
              } catch {}
              render();
            };
          },
        })),
        [
          "aircraft",
          "family",
          "stage",
          "first",
          "age",
          "tests",
          "last",
          "exit",
          "msn",
          "engine",
          "customer",
          "watch",
        ],
      );
    }
    search.oninput = selector.onchange = render;
    render();
    add(
      detail,
      "small",
      "Choose an aircraft for its supporting legs. Your watchlist stays in this browser.",
    );
  }
  function calendar(data) {
    const box = add(detail, "section", null, "pipe-plot");
    box.id = "calendar";
    add(box, "h3", "Industrial working calendar");
    const tools = add(box, "div", null, "pipe-tools");
    const select = add(add(tools, "label", "Measure "), "select");
    for (const [key, name] of Object.entries(data.summary ? summaryMeasures : {
      tests: "Local test circuits",
      inbound: "Beluga arrivals",
      entrants: "New entries",
      exits: "Outbound candidates",
      background: "Other LFBO flights",
    })) add(select, "option", name).value = key;
    const period = add(add(tools, "label", "Compare "), "select");
    for (const n of [7, 28]) add(period, "option", n + " days").value = n;
    const output = add(box, "div");
    output.setAttribute("aria-live", "polite");
    const grid = add(box, "div", null, "pipe-calendar");
    const note = add(box, "p");
    const names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
    function render() {
      const n = Number(period.value);
      const days = activitySeries(data.daily, data.as_of, select.value, 84);
      const current = days.slice(-n), prior = days.slice(-2 * n, -n);
      const a = total(current), b = total(prior);
      output.replaceChildren();
      const cards = add(output, "div", null, "pipe-cards");
      for (const [label, group, value] of [
        ["Latest", current, a], ["Previous", prior, b],
      ]) {
        const card = add(cards, "div");
        add(card, "small", label + " · " + group.filter((d) => !d.reason).length + "/" + n + " usable days");
        add(card, "strong", value ?? "—");
        add(card, "small", group[0].date + " to " + group.at(-1).date);
      }
      const change = add(cards, "div");
      add(change, "small", "Change in count");
      add(change, "strong", a == null || b == null ? "—" : (a > b ? "+" : "") + (a - b));
      add(change, "small", "Requires two complete periods");
      grid.replaceChildren();
      const visible = days.filter((d) => d.date >= data.daily[0].date);
      const peak = Math.max(1, ...visible.map((d) => d.value));
      const weekday = (d) => (new Date(d.date).getUTCDay() + 6) % 7;
      add(grid, "small", "UTC");
      for (const name of names) add(grid, "small", name);
      visible.forEach((d, i) => {
        const day = weekday(d);
        if (!i || !day) {
          add(grid, "small", d.date.slice(5));
          for (let j = 0; j < day; j++) add(grid, "span");
        }
        const symbol = { "Summary only": "S", "Insufficient history": "H" }[d.reason];
        const cell = add(grid, "span", d.reason ? symbol || "—" : d.value);
        cell.title = d.date + " · " + (d.reason || d.value) + (d.disrupted ? " · Disruption flagged" : "");
        cell.setAttribute("aria-label", cell.title);
        if (d.value > 0) cell.style.backgroundColor = "rgba(25, 129, 199," + (0.12 + 0.32 * d.value / peak) + ")";
        if (d.disrupted) cell.className = "pipe-disrupted";
      });
      while (grid.children.length % 8) add(grid, "span");
      add(grid, "small", "Mean");
      names.forEach((name, i) => {
        const group = visible.filter((d) => weekday(d) === i && !d.reason);
        const mean = add(grid, "b", group.length ? (total(group) / group.length).toFixed(1) : "—");
        mean.title = name + " · " + group.length + " usable days";
      });
      note.textContent = "Up to 12 weeks ending " + data.as_of +
        ". Each row starts on the date shown (MM-DD). Brighter blue means more activity. " +
        (data.summary
          ? "0 = none observed, — = missing. Weekday means use available counts only."
          : "0 = none observed, S = summary only, — = missing, H = fewer than 30 preceding covered days. " +
        "Amber underlines flag disruptions. Weekday means include usable days only, including flagged days.");
    }
    select.onchange = period.onchange = render;
    render();
  }

  function show(data) {
    if (panel.dataset.summary === "true" && data.dates?.length) {
      const daily = dailyObservations(data);
      status.textContent = "Daily summaries through " + daily.at(-1).date +
        " UTC. Period totals count aircraft-days. An aircraft seen on two days counts twice. Reception gaps can reduce counts.";
      calendar({ daily, as_of: daily.at(-1).date, summary: true });
      return;
    }
    const r = data.daily?.at(-1);
    if (!r) {
      status.textContent = "No daily observations in this release.";
      return;
    }
    const sum = (key) => total(activitySeries(data.daily, data.as_of, key, 7));
    status.textContent =
      "Through " +
      data.as_of +
      " UTC · " +
      (data.coverage.full || 0) +
      " full-trace days · " +
      (data.coverage.summary || 0) +
      " summary days · Experimental estimates";
    const target = panel.querySelector("#pipe-summary"),
      cards = add(target, "div", null, "pipe-cards");
    for (const [label, value, unit] of [
      ["Open cases", r.active, "Aircraft"],
      ["Over 30 days", r.aged, "Open cases"],
      ["Local test circuits", sum("tests"), "Last 7 days"],
      ["New entries", sum("entrants"), "Last 7 days"],
      ["Outbound", sum("exits"), "Last 7 days"],
      ["Beluga arrivals", sum("inbound"), "Last 7 days"],
      ["Median time", data.durations.p50, "Days to exit"],
    ]) {
      const cell = add(cards, "div");
      add(cell, "small", label);
      add(cell, "strong", value ?? "—");
      add(cell, "small", unit);
    }
    add(
      target,
      "p",
      "Based on observed LFBO test circuits and outbound flights. An exit does not confirm delivery. Weekly totals require seven full-trace days. Each entry day also needs 30 preceding covered days. Dashes indicate insufficient evidence.",
    );
    if (r.coverage !== "full" || data.daily.length < 31)
      add(
        target,
        "p",
        "Limited history or partial reconstruction. Counts may understate activity.",
        "pipe-warn",
      );
    if (!detail) return;
    calendar(data);
    chart(data.daily.slice(-120));
    add(detail, "h3", "Month-end outlook");
    const f = data.nowcast;
    add(
      detail,
      "p",
      f.reason ||
        "Estimated exits for the current cohort: " +
          f.expected +
          " including " +
          f.observed +
          " already observed.",
    );
    const filter = add(detail, "div", null, "pipe-tools");
    const label = add(
      filter,
      "label",
      "Alert when open cases exceed this age in days ",
    );
    const threshold = add(label, "input");
    threshold.type = "number";
    threshold.min = 1;
    threshold.max = 3650;
    threshold.value = "30";
    try {
      threshold.value = localStorage.getItem("lfbo-age") || "30";
    } catch {}
    const warning = add(detail, "p");
    threshold.oninput = () => {
      if (!threshold.value || !threshold.checkValidity()) {
        warning.textContent = "Choose a threshold from 1 to 3650.";
        return;
      }
      try {
        localStorage.setItem("lfbo-age", threshold.value);
      } catch {}
      const matches = data.aircraft.filter(
        (a) => !a.exit && a.age > Number(threshold.value),
      );
      warning.textContent =
        matches.length +
        " open cases over " +
        threshold.value +
        " days. " +
        matches.map((a) => a.registration || a.icao).join(", ");
    };
    threshold.oninput();
    directory(data);
    for (const [label, key, cols] of [
      ["Open cases by age in days", "ageing", ["range", "count"]],
      [
        "Flight tests by family · consecutive 28-day periods",
        "divergence",
        ["family", "current", "prior", "change"],
      ],
      [
        "Beluga routes · median turnaround and days since arrival",
        "supply",
        ["origin", "visits", "last", "gap", "turnaround_min", "interruption"],
      ],
      [
        "Aircraft families",
        "family",
        [
          "name",
          "entrants",
          "active",
          "aged",
          "exits",
          "repeat",
          "median_tests",
          "p50",
          "p75",
          "p90",
        ],
      ],
      [
        "Engine families",
        "engine",
        ["name", "entrants", "active", "aged", "exits", "median_tests"],
      ],
      [
        "Customers",
        "customer",
        ["name", "entrants", "active", "aged", "exits"],
      ],
      [
        "Weekday anomalies",
        "alerts",
        [
          "date",
          "measure",
          "value",
          "baseline",
          "background",
          "background_baseline",
        ],
      ],
      ["Beluga visits", "visits", ["date", "origin", "icao", "turnaround_min"]],
      [
        "Logistics and subsequent entries · correlation of weekly changes",
        "lags",
        ["days", "pairs", "train", "holdout"],
      ],
      [
        "Month-end concentration",
        "monthly",
        [
          "month",
          "days",
          "complete",
          "entrants",
          "exits",
          "final_five_share",
          "year_change",
        ],
      ],
      [
        "Historical simulations · 14th of each month",
        "backtest",
        ["as_of", "expected", "actual", "error", "reason"],
      ],
      ["Registration changes", "changes", ["date", "icao", "before", "after"]],
      [
        "Local tests per day · 14 days around an event",
        "studies",
        ["date", "event", "before", "after", "recovery_days", "source"],
      ],
      [
        "Independent imagery observations",
        "imagery",
        ["date", "parked", "active", "source"],
      ],
    ]) {
      const section = add(detail, "details");
      section.open = key === "family";
      add(section, "summary", label + " (" + data[key].length + ")");
      table(section, data[key], cols);
    }
  }
  fetch(panel.dataset.feed)
    .then((r) => {
      if (!r.ok) throw Error();
      return r.json();
    })
    .then(show)
    .catch(() => {
      status.textContent = "Pipeline estimates unavailable for this release.";
    });
})();
