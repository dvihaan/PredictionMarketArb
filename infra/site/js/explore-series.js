// The pair explorer's results turned into what the charts draw: price and gap lines, hole and suspect stretches, opportunity
// spans, fill marks and trade dots. Pure: no DOM, no ECharts. Design: docs/RESEARCH_PAGE_DESIGN.md §8.4.
//
// A Point is [ms, number|null]; null is a break in the line. A line is a step line (ECharts `step: "end"`): a point where a value
// starts, and where the line stops, a point at the end of the last value and then a break, so a hole, a left-out suspect row or
// a minute with no recorded time is never drawn as a price or as "no gap". A Series is
//     {kalshi: {bid, ask}, poly: {bid, ask}, gaps: {"P_YES+K_NO", "P_NO+K_YES"}, sizes: {same keys}, holes, suspect}
// with each line a list of Points (prices in cents: the bid is 100 x the YES bid, the ask 100 - 100 x the NO bid, both rounded to
// 0.01; the line of a direction that is not chosen is []), and `holes` and `suspect` lists of [startMs, endMs].
//
// Results are js/engines.js's {columns, types, rows}; columns are read by name. A BIGINT (a BigInt in the browser) or a DECIMAL
// (an Arrow object) is turned into a Number with js/results.js `formatValue`, so a value means what the results table shows.

import { utcMs } from "./explore-data.js";
import { formatValue } from "./results.js";

const P1 = "P_YES+K_NO";
const P2 = "P_NO+K_YES";
const MIN_MS = 60_000;

// ---- reading results -----------------------------------------------------------------------------------------------------

/** The position of the column `name` in `result`; an error when it has none. */
function indexOf(result, name) {
  const j = result.columns.indexOf(name);
  if (j < 0) throw new Error(`the result has no column ${name}`);
  return j;
}

/** A function giving a row's value of the column `name` as it is. */
const valueAt = (result, name) => {
  const j = indexOf(result, name);
  return (row) => row[j];
};

/** A function giving a row's value of the column `name` as a Number, null for an empty value. */
const numberAt = (result, name) => {
  const j = indexOf(result, name);
  const type = result.types?.[j] ?? "";
  return (row) => {
    const v = row[j];
    if (v === null || v === undefined) return null;
    if (typeof v === "number") return v;
    if (typeof v === "bigint") return Number(v);
    const text = formatValue(v, type);
    return text === "" ? null : Number(text);
  };
};

/** A function giving whether a row's value of the column `name` is true (an empty value is not). */
const flagAt = (result, name) => {
  const j = indexOf(result, name);
  return (row) => row[j] === true || row[j] === "true";
};

const round2 = (x) => Math.round(x * 100) / 100;
const bidCents = (yesBid) => (yesBid === null ? null : round2(100 * yesBid));
const askCents = (noBid) => (noBid === null ? null : round2(100 - 100 * noBid));

// ---- lines and stretches -------------------------------------------------------------------------------------------------

/** The Points of a step line through `states` ({t, d, v}: the value v from t for d ms, null for none), in time order. A state
 *  that goes on the line before it (same value, starting where it ends) adds no point. Where the line stops (a null value, a
 *  state that does not start where the one before it ended, the last state) it gets a point at its end and then a break. */
function stepLine(states) {
  const points = [];
  let open = null;                                        // {end, v} of the value the line is drawing; null: no line
  for (const { t, d, v } of states) {
    if (open !== null && v === open.v && t === open.end) {
      open.end = t + d;
      continue;
    }
    if (open !== null && (v === null || t !== open.end)) {
      points.push([open.end, open.v], [open.end, null]);
      open = null;
    }
    if (v !== null) {
      points.push([t, v]);
      open = { end: t + d, v };
    }
  }
  if (open !== null) points.push([open.end, open.v]);
  return points;
}

/** [[startMs, endMs]] of `spans` ([start, end] in time order), each run of spans that touch merged into one. */
function merged(spans) {
  const out = [];
  for (const [start, end] of spans) {
    const last = out.at(-1);
    if (last && start === last[1]) last[1] = end;
    else out.push([start, end]);
  }
  return out;
}

/** The Series of `states` (in time order, {t, d, prices: {kYes, kNo, pYes, pNo}, gaps: [g1, g2], sizes: [s1, s2]}, null where a
 *  state has no such value) for `direction` ("both", or one of the two). */
function seriesOf(states, direction, holes, suspect) {
  const line = (pick) => stepLine(states.map((s) => ({ t: s.t, d: s.d, v: pick(s) })));
  const chosen = (key) => direction === undefined || direction === "both" || direction === key;
  const pair = (i) => (chosen(i === 0 ? P1 : P2) ? [line((s) => s.gaps[i]), line((s) => s.sizes[i])] : [[], []]);
  const [g1, s1] = pair(0);
  const [g2, s2] = pair(1);
  return {
    kalshi: { bid: line((s) => bidCents(s.prices.kYes)), ask: line((s) => askCents(s.prices.kNo)) },
    poly: { bid: line((s) => bidCents(s.prices.pYes)), ask: line((s) => askCents(s.prices.pNo)) },
    gaps: { [P1]: g1, [P2]: g2 },
    sizes: { [P1]: s1, [P2]: s2 },
    holes,
    suspect,
  };
}

const NO_PRICES = { kYes: null, kNo: null, pYes: null, pNo: null };

/** The prices of a row of a result with the four bid columns. */
function pricesAt(result) {
  const [kYes, kNo, pYes, pNo] = ["k_yes_bid", "k_no_bid", "p_yes_bid", "p_no_bid"].map((c) => numberAt(result, c));
  return (row) => ({ kYes: kYes(row), kNo: kNo(row), pYes: pYes(row), pNo: pNo(row) });
}

// ---- the two views -------------------------------------------------------------------------------------------------------

/** Every change: the Series of the `rows` read (js/explore-data.js READS.rows, in time order). A hole row (`covered` false) breaks
 *  every line and is in `holes`; a suspect row's gaps and sizes are breaks unless `includeSuspect`, and it is in `suspect` either
 *  way (its prices are drawn). */
export function detailSeries(result, { direction = "both", includeSuspect = false } = {}) {
  const [ts, dur] = [numberAt(result, "ts_ms"), numberAt(result, "dur_ms")];
  const [covered, suspect] = [flagAt(result, "covered"), flagAt(result, "suspect")];
  const prices = pricesAt(result);
  const gapsAt = ["gap_pyes_kno_c", "gap_pno_kyes_c"].map((c) => numberAt(result, c));
  const sizesAt = ["size_pyes_kno", "size_pno_kyes"].map((c) => numberAt(result, c));
  const states = [];
  const holes = [];
  const suspects = [];
  for (const row of result.rows) {
    const t = ts(row);
    const d = dur(row);
    if (!covered(row)) {
      holes.push([t, t + d]);
      states.push({ t, d, prices: NO_PRICES, gaps: [null, null], sizes: [null, null] });
      continue;
    }
    const doubtful = suspect(row);
    if (doubtful) suspects.push([t, t + d]);
    const counted = !doubtful || includeSuspect;
    states.push({ t, d, prices: prices(row), gaps: gapsAt.map((g) => (counted ? g(row) : null)),
                  sizes: sizesAt.map((s) => (counted ? s(row) : null)) });
  }
  return seriesOf(states, direction, merged(holes), merged(suspects));
}

/** One point a minute: the gaps and sizes are Q2's (its largest gap in each direction per minute, and the size there), the prices
 *  the minute-end prices (READS.minutePrices), `holes` and `suspect` the stretches (READS.stretches). A minute that Q2 leaves out
 *  (no recorded time) is a break. */
export function minuteSeries(q2Result, pricesResult, stretchesResult, { direction = "both" } = {}) {
  const minuteOf = (result) => {
    const minute = valueAt(result, "minute_utc");
    return (row) => utcMs(minute(row));
  };
  const q2Minute = minuteOf(q2Result);
  const gapsAt = ["max_gap_pyes_kno_c", "max_gap_pno_kyes_c"].map((c) => numberAt(q2Result, c));
  const sizesAt = ["size_at_max_pyes_kno", "size_at_max_pno_kyes"].map((c) => numberAt(q2Result, c));
  const gapStates = q2Result.rows.map((row) => ({ t: q2Minute(row), d: MIN_MS, prices: NO_PRICES, gaps: gapsAt.map((g) => g(row)),
                                                  sizes: sizesAt.map((s) => s(row)) }));
  const priceMinute = minuteOf(pricesResult);
  const prices = pricesAt(pricesResult);
  const priceStates = pricesResult.rows.map((row) => ({ t: priceMinute(row), d: MIN_MS, prices: prices(row), gaps: [null, null],
                                                        sizes: [null, null] }));
  const [kind, start, end] = [valueAt(stretchesResult, "kind"), numberAt(stretchesResult, "start_ms"), numberAt(stretchesResult, "end_ms")];
  const spans = (wanted) => stretchesResult.rows.filter((row) => kind(row) === wanted).map((row) => [start(row), end(row)]);
  const fromPrices = seriesOf(priceStates, "both", spans("hole"), spans("suspect"));
  const fromQ2 = seriesOf(gapStates, direction, [], []);
  return { ...fromPrices, gaps: fromQ2.gaps, sizes: fromQ2.sizes };
}

// ---- the layers ----------------------------------------------------------------------------------------------------------

/** The Q3 opportunities of `direction` ("both", or one of the two) that overlap [fromMs, toMs), from `start_utc` to `end_utc`
 *  (read as UTC), clipped to it, in time order and numbered from 1: [{n, direction, startMs, endMs, row}]. Q3 is asked from the
 *  day before From (js/explore-data.js `layerValues`), so one that started before the range is here, cut at its start. */
export function opportunitySpans(q3Result, { direction = "both", fromMs, toMs }) {
  const [start, end, dir] = [valueAt(q3Result, "start_utc"), valueAt(q3Result, "end_utc"), valueAt(q3Result, "direction")];
  const found = [];
  for (const row of q3Result.rows) {
    const d = dir(row);
    if (direction !== "both" && d !== direction) continue;
    const s = utcMs(start(row));
    const e = Math.max(s, utcMs(end(row)) || s);                  // an empty end: the opportunity is its start
    if (Number.isNaN(s) || !(s < toMs && (s >= fromMs || e > fromMs))) continue;
    found.push({ s, direction: d, startMs: Math.max(s, fromMs), endMs: Math.min(e, toMs), row });
  }
  found.sort((a, b) => a.s - b.s);                                // stable: equal starts keep Q3's order
  return found.map(({ direction: d, startMs, endMs, row }, i) => ({ n: i + 1, direction: d, startMs, endMs, row }));
}

/** The Q7a fills as marks: [{t, venue, uncertain, row}], `t` its `fill_utc` read as UTC, `venue` the resting venue. */
export function fillMarks(q7aResult) {
  const [fill, venue, uncertain] = [valueAt(q7aResult, "fill_utc"), valueAt(q7aResult, "maker_venue"), flagAt(q7aResult, "uncertain")];
  return q7aResult.rows.map((row) => ({ t: utcMs(fill(row)), venue: venue(row), uncertain: uncertain(row), row }));
}

/** The trades read (READS.trades) as dots: [{t, venue, cents, size, taker}], at the venue's own time, the YES price in cents. */
export function tradeDots(tradesResult) {
  const [venue, taker] = [valueAt(tradesResult, "venue"), valueAt(tradesResult, "taker")];
  const [ts, price, size] = [numberAt(tradesResult, "ts_ms"), numberAt(tradesResult, "yes_price"), numberAt(tradesResult, "size")];
  return tradesResult.rows.map((row) => ({ t: ts(row), venue: venue(row), cents: bidCents(price(row)), size: size(row), taker: taker(row) }));
}
