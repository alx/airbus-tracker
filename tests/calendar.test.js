const test = require("node:test");
const assert = require("node:assert/strict");
const { activitySeries, total } = require("../site/static/js/pipeline.js");

const rows = Array.from({ length: 90 }, (_, i) => ({
  date: new Date(Date.UTC(2026, 0, i + 1)).toISOString().slice(0, 10),
  coverage: "full", tests: i < 62 ? 0 : 2, entrants: 1,
}));
const end = rows.at(-1).date;

test("consecutive 28-day periods preserve measured zero", () => {
  const days = activitySeries(rows, end, "tests", 56);
  assert.equal(total(days.slice(0, 28)), 0);
  assert.equal(total(days.slice(28)), 56);
  assert.equal(days.at(-1).date, end);
});

test("missing and partial days cannot shift or inflate a weekly total", () => {
  for (const change of [null, { coverage: "summary" }, { tests: null }]) {
    const input = rows.slice();
    input.splice(-2, 1, ...(change ? [{ ...rows.at(-2), ...change }] : []));
    const days = activitySeries(input, end, "tests", 7);
    assert.equal(days.at(-2).date, rows.at(-2).date);
    assert.equal(total(days), null);
  }
});

test("entry eligibility follows the 30-day observation rule", () => {
  const days = activitySeries(rows, end, "entrants", 90);
  assert.equal(days[29].value, null);
  assert.equal(days[30].value, 1);
  const input = rows.slice();
  input[59] = { ...input[59], coverage: "summary" };
  assert.equal(total(activitySeries(input, end, "entrants", 1)), 1);
  input.splice(59, 1);
  assert.equal(total(activitySeries(input, end, "entrants", 1)), null);
});

test("daily snapshots distinguish aircraft-days from flight legs", () => {
  const { dailyObservations } = require("../site/static/js/pipeline.js");
  const daily = dailyObservations({
    dates: rows.slice(-3).map((r) => r.date),
    test_flight_candidates: [1, 0, 1],
    unique_aircraft: [2, null, 2],
  });
  assert.equal(total(activitySeries(daily, end, "test_flight_candidates", 3)), 2);
  assert.equal(total(activitySeries(daily, end, "unique_aircraft", 3)), null);
  assert.equal(total(activitySeries(daily, end, "tests", 3)), null);
});
