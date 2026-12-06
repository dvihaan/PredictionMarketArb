// Tests for js/explore-series.js (the explorer's results turned into chart series, opportunity spans, fill marks and trade
// dots):
//     node --test infra/site/test/
// Results are shaped as the browser gives them: BIGINT as BigInt, DECIMAL as Arrow objects, booleans as booleans.
import assert from "node:assert/strict";
import test from "node:test";

import { detailSeries, fillMarks, minuteSeries, opportunitySpans, tradeDots } from "../js/explore-series.js";

const T = Date.UTC(2026, 11, 1, 10);                                      // 2026-12-01 10:00 UTC
const MIN = 60_000;
const P1 = "P_YES+K_NO";
const P2 = "P_NO+K_YES";

// An Arrow DecimalBigNum (DECIMAL) as apache-arrow behaves: String() gives the unscaled digits.
const dec = (digits) => ({ toString: () => digits, toJSON: () => JSON.stringify(digits) });

// ---- detail: the rows read -----------------------------------------------------------------------------------------------

const ROW_COLUMNS = ["ts_ms", "dur_ms", "covered", "suspect", "k_yes_bid", "k_no_bid", "p_yes_bid", "p_no_bid", "gap_pyes_kno_c",
                     "gap_pno_kyes_c", "size_pyes_kno", "size_pno_kyes", "k_age_ms", "p_age_ms"];
const ROW_TYPES = ["Int64", "Int64", "Bool", "Bool", "Float64", "Float64", "Float64", "Float64", "Float64", "Float64", "Float64",
                   "Float64", "Int64", "Int64"];

/** A row of the `rows` read: covered, not suspect, every value present unless changed. */
function quote(startMs, durMs, changes = {}) {
  const row = { ts_ms: BigInt(startMs), dur_ms: BigInt(durMs), covered: true, suspect: false, k_yes_bid: 0.40, k_no_bid: 0.55,
                p_yes_bid: 0.41, p_no_bid: 0.50, gap_pyes_kno_c: 1.0, gap_pno_kyes_c: -2.0, size_pyes_kno: 10, size_pno_kyes: 20,
                k_age_ms: 0n, p_age_ms: 1000n, ...changes };
  return ROW_COLUMNS.map((c) => row[c]);
}
/** A coverage-hole row: not covered, every column after `covered` empty. */
const hole = (startMs, durMs) => quote(startMs, durMs, { ...Object.fromEntries(ROW_COLUMNS.slice(3).map((c) => [c, null])), covered: false });
const rowsResult = (rows) => ({ columns: ROW_COLUMNS, types: ROW_TYPES, rows });

/** Every line of a Series: [name, points]. */
const lines = (s) => [["kalshi.bid", s.kalshi.bid], ["kalshi.ask", s.kalshi.ask], ["poly.bid", s.poly.bid], ["poly.ask", s.poly.ask],
                      [`gaps.${P1}`, s.gaps[P1]], [`gaps.${P2}`, s.gaps[P2]], [`sizes.${P1}`, s.sizes[P1]], [`sizes.${P2}`, s.sizes[P2]]];

test("detailSeries: a hole row breaks every line and is in holes", () => {
  const s = detailSeries(rowsResult([quote(T, 1000), hole(T + 1000, 2000), quote(T + 3000, 1000, { k_yes_bid: 0.45 })]),
                         { direction: "both", includeSuspect: false });
  for (const [name, points] of lines(s)) {
    assert.ok(points.some(([t, v]) => t === T + 1000 && v === null), `${name} breaks at the hole`);
    assert.ok(points.some(([t, v]) => t === T + 3000 && v !== null), `${name} starts again after it`);
    assert.ok(points.every(([t, v]) => v === null || t <= T + 1000 || t >= T + 3000), `${name} draws nothing in the hole`);
  }
  assert.deepEqual(s.holes, [[T + 1000, T + 3000]]);
  assert.deepEqual(s.suspect, []);
});

test("detailSeries: a line is a step through each change, with the last state drawn to its end", () => {
  const s = detailSeries(rowsResult([quote(T, 1000), quote(T + 1000, 500, { p_yes_bid: 0.42 }), quote(T + 1500, 500, { p_yes_bid: 0.42, k_yes_bid: 0.29 })]),
                         { direction: "both", includeSuspect: false });
  assert.deepEqual(s.kalshi.bid, [[T, 40], [T + 1500, 29], [T + 2000, 29]]);
  assert.deepEqual(s.poly.bid, [[T, 41], [T + 1000, 42], [T + 2000, 42]]);
  assert.deepEqual(s.gaps[P1], [[T, 1], [T + 2000, 1]]);
});

test("detailSeries: a suspect row's gap is a break unless suspect rows are included; it is in suspect either way", () => {
  const rows = [quote(T, 1000), quote(T + 1000, 1000, { suspect: true, gap_pyes_kno_c: 5.0, size_pyes_kno: 50, k_yes_bid: 0.10 }),
                quote(T + 2000, 1000)];
  const left = detailSeries(rowsResult(rows), { direction: "both", includeSuspect: false });
  assert.ok(left.gaps[P1].some(([t, v]) => t === T + 1000 && v === null));
  assert.ok(!left.gaps[P1].some(([, v]) => v === 5));
  assert.ok(!left.sizes[P1].some(([, v]) => v === 50));
  assert.ok(left.kalshi.bid.some(([t, v]) => t === T + 1000 && v === 10), "its prices are drawn");
  assert.deepEqual(left.suspect, [[T + 1000, T + 2000]]);
  const shown = detailSeries(rowsResult(rows), { direction: "both", includeSuspect: true });
  assert.ok(shown.gaps[P1].some(([t, v]) => t === T + 1000 && v === 5));
  assert.ok(!shown.gaps[P1].some(([, v]) => v === null));
  assert.deepEqual(shown.suspect, [[T + 1000, T + 2000]]);
});

test("detailSeries: holes and suspect rows next to each other are one stretch; a gap in time breaks the lines", () => {
  const s = detailSeries(rowsResult([hole(T, 1000), hole(T + 1000, 1000), quote(T + 2000, 1000), quote(T + 5000, 1000)]),
                         { direction: "both", includeSuspect: false });
  assert.deepEqual(s.holes, [[T, T + 2000]]);
  assert.deepEqual(s.kalshi.bid, [[T + 2000, 40], [T + 3000, 40], [T + 3000, null], [T + 5000, 40], [T + 6000, 40]]);
});

test("detailSeries: the ask is 100 minus 100 times the NO bid, in cents; the bids are cents", () => {
  const s = detailSeries(rowsResult([quote(T, 1000, { k_no_bid: 0.33, k_yes_bid: 0.29, p_no_bid: 0.57 })]), { direction: "both" });
  assert.equal(s.kalshi.ask[0][1], 67);
  assert.equal(s.kalshi.bid[0][1], 29);
  assert.equal(s.poly.ask[0][1], 43);
  const none = detailSeries(rowsResult([quote(T, 1000, { k_no_bid: null })]), { direction: "both" });
  assert.deepEqual(none.kalshi.ask, []);                                   // no NO bid: no ask
});

test("detailSeries: a direction not chosen is empty", () => {
  const s = detailSeries(rowsResult([quote(T, 1000)]), { direction: P1, includeSuspect: false });
  assert.deepEqual(s.gaps[P2], []);
  assert.deepEqual(s.sizes[P2], []);
  assert.deepEqual(s.gaps[P1], [[T, 1], [T + 1000, 1]]);
  assert.deepEqual(s.sizes[P1], [[T, 10], [T + 1000, 10]]);
});

test("detailSeries reads columns by name", () => {
  const order = [...ROW_COLUMNS].reverse();
  const row = quote(T, 1000);
  const s = detailSeries({ columns: order, types: [...ROW_TYPES].reverse(), rows: [[...row].reverse()] }, { direction: "both" });
  assert.deepEqual(s.kalshi.bid, [[T, 40], [T + 1000, 40]]);
});

// ---- minutes: Q2, the minute prices and the stretches ----------------------------------------------------------------------

const Q2_COLUMNS = ["minute_utc", "covered_s", "max_gap_pyes_kno_c", "max_gap_pno_kyes_c", "size_at_max_pyes_kno", "size_at_max_pno_kyes",
                    "kalshi_price_changes", "poly_price_changes"];
const Q2_TYPES = ["Utf8", "Decimal[18e+1]", "Decimal[18e+2]", "Decimal[18e+2]", "Decimal[18e+0]", "Decimal[18e+0]", "Int64", "Int64"];
const q2Row = (minute, g1, g2) => [minute, dec("600"), g1 === null ? null : dec(g1), g2 === null ? null : dec(g2), dec("10"), dec("20"), 1n, 0n];
const PRICE_COLUMNS = ["minute_utc", "k_yes_bid", "k_no_bid", "p_yes_bid", "p_no_bid"];
const priceRow = (minute, kYes = 0.40) => [minute, kYes, 0.55, 0.41, 0.50];
const STRETCH_COLUMNS = ["kind", "start_ms", "end_ms"];

test("minuteSeries: Q2's gaps and the minute-end prices, one point a minute; a missing minute is a break", () => {
  const q2 = { columns: Q2_COLUMNS, types: Q2_TYPES,
               rows: [q2Row("2026-12-01 10:00", "150", "-200"), q2Row("2026-12-01 10:01", "225", null), q2Row("2026-12-01 10:03", "50", "-100")] };
  const prices = { columns: PRICE_COLUMNS, types: ["Utf8", "Float64", "Float64", "Float64", "Float64"],
                   rows: [priceRow("2026-12-01 10:00"), priceRow("2026-12-01 10:01", 0.42), priceRow("2026-12-01 10:03")] };
  const stretches = { columns: STRETCH_COLUMNS, types: ["Utf8", "Int64", "Int64"],
                      rows: [["hole", BigInt(T + 2 * MIN), BigInt(T + 3 * MIN)], ["suspect", BigInt(T + 3 * MIN + 5000), BigInt(T + 3 * MIN + 9000)]] };
  const s = minuteSeries(q2, prices, stretches, { direction: "both" });
  assert.deepEqual(s.gaps[P1], [[T, 1.5], [T + MIN, 2.25], [T + 2 * MIN, 2.25], [T + 2 * MIN, null], [T + 3 * MIN, 0.5], [T + 4 * MIN, 0.5]]);
  assert.deepEqual(s.gaps[P2], [[T, -2], [T + MIN, -2], [T + MIN, null], [T + 3 * MIN, -1], [T + 4 * MIN, -1]]);
  assert.deepEqual(s.sizes[P1], [[T, 10], [T + 2 * MIN, 10], [T + 2 * MIN, null], [T + 3 * MIN, 10], [T + 4 * MIN, 10]]);
  assert.deepEqual(s.kalshi.bid, [[T, 40], [T + MIN, 42], [T + 2 * MIN, 42], [T + 2 * MIN, null], [T + 3 * MIN, 40], [T + 4 * MIN, 40]]);
  assert.deepEqual(s.kalshi.ask, [[T, 45], [T + 2 * MIN, 45], [T + 2 * MIN, null], [T + 3 * MIN, 45], [T + 4 * MIN, 45]]);
  assert.deepEqual(s.holes, [[T + 2 * MIN, T + 3 * MIN]]);
  assert.deepEqual(s.suspect, [[T + 3 * MIN + 5000, T + 3 * MIN + 9000]]);
});

test("minuteSeries: a direction not chosen is empty", () => {
  const q2 = { columns: Q2_COLUMNS, types: Q2_TYPES, rows: [q2Row("2026-12-01 10:00", "150", "-200")] };
  const prices = { columns: PRICE_COLUMNS, types: ["Utf8", "Float64", "Float64", "Float64", "Float64"], rows: [priceRow("2026-12-01 10:00")] };
  const s = minuteSeries(q2, prices, { columns: STRETCH_COLUMNS, types: [], rows: [] }, { direction: P2 });
  assert.deepEqual(s.gaps[P1], []);
  assert.deepEqual(s.sizes[P1], []);
  assert.deepEqual(s.gaps[P2], [[T, -2], [T + MIN, -2]]);
});

// ---- spans, marks and dots -------------------------------------------------------------------------------------------------

const Q3_COLUMNS = ["start_utc", "end_utc", "date", "pair_id", "direction", "profit"];
const q3 = (rows) => ({ columns: Q3_COLUMNS, types: ["Utf8", "Utf8", "Utf8", "Utf8", "Utf8", "Decimal[18e+2]"], rows });
const FROM = Date.UTC(2026, 10, 24);
const TO = Date.UTC(2026, 10, 25);

test("opportunitySpans: numbered from 1 in time order, clipped to the range; one wholly outside is left out", () => {
  const rows = [
    ["2026-11-24 10:00:00", "2026-11-24 10:05:00", "2026-11-24", "A", P1, dec("150")],
    ["2026-11-23 23:58:00", "2026-11-24 00:03:00", "2026-11-23", "A", P2, dec("20")],
    ["2026-11-24 05:00:00", "2026-11-24 05:01:00", "2026-11-24", "A", P1, dec("30")],
    ["2026-11-23 10:00:00", "2026-11-23 10:05:00", "2026-11-23", "A", P1, dec("40")],
    ["2026-11-24 23:59:00", "2026-11-25 00:02:00", "2026-11-24", "A", P1, dec("50")],
  ];
  const spans = opportunitySpans(q3(rows), { direction: "both", fromMs: FROM, toMs: TO });
  assert.deepEqual(spans.map(({ n, direction, startMs, endMs }) => [n, direction, startMs, endMs]), [
    [1, P2, FROM, Date.UTC(2026, 10, 24, 0, 3)],
    [2, P1, Date.UTC(2026, 10, 24, 5), Date.UTC(2026, 10, 24, 5, 1)],
    [3, P1, Date.UTC(2026, 10, 24, 10), Date.UTC(2026, 10, 24, 10, 5)],
    [4, P1, Date.UTC(2026, 10, 24, 23, 59), TO],
  ]);
  assert.equal(spans[0].row, rows[1]);
  const one = opportunitySpans(q3(rows), { direction: P2, fromMs: FROM, toMs: TO });
  assert.deepEqual(one.map((s) => [s.n, s.direction]), [[1, P2]]);
});

test("fillMarks: each fill at its time read as UTC, with its venue; an uncertain fill stays uncertain", () => {
  const result = { columns: ["fill_utc", "date", "pair_id", "maker_venue", "stale", "uncertain"],
                   types: ["Utf8", "Utf8", "Utf8", "Utf8", "Bool", "Bool"],
                   rows: [["2026-11-24 10:00:00", "2026-11-24", "A", "kalshi", false, false],
                          ["2026-11-24 11:00:00", "2026-11-24", "A", "poly", true, true]] };
  const marks = fillMarks(result);
  assert.deepEqual(marks.map(({ t, venue, uncertain }) => [t, venue, uncertain]),
                   [[Date.UTC(2026, 10, 24, 10), "kalshi", false], [Date.UTC(2026, 10, 24, 11), "poly", true]]);
  assert.equal(marks[1].row, result.rows[1]);
});

test("tradeDots: the venue's time as a Number, the YES price in cents, the size and the taker", () => {
  const result = { columns: ["venue", "ts_ms", "yes_price", "size", "taker"], types: ["Utf8", "Int64", "Float64", "Float64", "Utf8"],
                   rows: [["kalshi", BigInt(T), 0.29, 10, "buy_yes"], ["poly", BigInt(T + 1000), 0.575, 12.37, "sell_yes"]] };
  assert.deepEqual(tradeDots(result), [{ t: T, venue: "kalshi", cents: 29, size: 10, taker: "buy_yes" },
                                       { t: T + 1000, venue: "poly", cents: 57.5, size: 12.37, taker: "sell_yes" }]);
});
