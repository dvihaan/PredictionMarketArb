// The pair explorer: one pair's prices on both venues and the gap after fees over time, with the evidence on them (Q3's
// opportunities, Q7a's maker fills, trades, coverage holes and suspect rows). The pair list (by family, with a search box) in
// #rail; the pair's heading, the controls, the legend, the status line and the chart in #main; the row of a clicked opportunity
// or fill in #panel. Design: docs/RESEARCH_PAGE_DESIGN.md §8.4 (what the researcher sees) and §8.5 (how it works).
//
// The chart (ECharts, js/charts.js) is three panels on one UTC time axis: (1) each venue's best YES bid and ask as a band, with
// trades as dots; (2) the gap after fees of the chosen directions, with a zero line, and each Q3 opportunity shaded across
// panels 1 and 2 and numbered; (3) a lane of maker fills by resting venue. Under them, the zoom strip: the whole range as Q2's
// largest gap per minute, with a window to drag; dragging or the wheel on the panels zooms too (at phone width or on a touch
// screen a swipe over the panels scrolls the page instead, and the strip zooms). Coverage holes are hatched grey and suspect rows
// hatched red in every panel, always. Every change is drawn when the visible window is 2 hours or less or the range has at most
// DETAIL_ROWS rows of the pair, else one point a minute (js/explore-data.js `useDetail`); zooming in that far reads every row of
// the window. The price and gap axes fit what is in view, on the first draw and on every settled zoom (`fittedAxes`).
//
// Every number comes from a library question (Q2, Q3, Q7a, Q9, filled and run as Guided runs them: js/questions.js) or from the
// explorer's own reads (js/explore-data.js READS), all in the browser, never on Athena. A Draw takes one ctx.runner token for
// all its reads, so a newer Draw, zoom or mode drops what an older one still brings. The address holds the whole view
// (js/explore-data.js `explorerHash`); a part of it that cannot be used is dropped, with a notice, as in Guided.
//
// Everything before "the screens" is pure (no DOM): Node tests it, and the view, in infra/site/test/explorer.test.mjs.

import { chartColors, hatch, loadECharts } from "./charts.js";
import { estimateBytes, namedTables } from "./data.js";
import { el } from "./dom.js";
import {
  DETAIL_ROWS, MAX_DAYS, READS, explorerHash, layerValues, parseExplorerHash, rangeProblem, readSql, useDetail, utcMs, viewWithin,
} from "./explore-data.js";
import { detailSeries, fillMarks, minuteSeries, opportunitySpans, tradeDots } from "./explore-series.js";
import { hashFor, openInSql, queryFailedText, sizeText } from "./guided.js";
import { FillError, resolveDefaults } from "./library.js";
import { questionRun, runQuestion } from "./questions.js";
import { formatValue } from "./results.js";

const Q2 = "q02_gap_by_minute";
const Q3 = "q03_opportunities";
const Q7A = "q07a_maker_fills";
const Q9 = "q09_data_quality";
const P1 = "P_YES+K_NO";
const P2 = "P_NO+K_YES";
const DIRECTIONS = ["both", P1, P2];
const DAY_MS = 86_400_000;
const MIN_MS = 60_000;

/** How long after the last zoom the window is read and put in the address (Safari allows 100 address changes in 30 seconds). */
export const SETTLE_MS = 250;

// ---- the pair list -------------------------------------------------------------------------------------------------------

/** The family as the list shows it: "Taiwan mayors" for "taiwan_mayors", "No family" for none. */
export function familyName(family) {
  if (!family) return "No family";
  const words = family.replaceAll("_", " ");
  return words[0].toUpperCase() + words.slice(1);
}

/** [{name, pairs}]: `pairs` by family (`familyOf`: Map of pair to family), the groups in the order of their names, each group's
 *  pairs in the order given. With `search`, only the pairs whose id, or whose family's id or name, holds it (any case). */
export function groupPairs(pairs, familyOf, search = "") {
  const wanted = search.trim().toLowerCase();
  const groups = new Map();
  for (const pair of pairs) {
    const family = familyOf?.get(pair) ?? null;
    const name = familyName(family);
    if (wanted !== "" && ![pair, name, family ?? ""].some((text) => text.toLowerCase().includes(wanted))) continue;
    if (!groups.has(name)) groups.set(name, { name, pairs: [] });
    groups.get(name).pairs.push(pair);
  }
  return [...groups.values()].sort((a, b) => a.name.localeCompare(b.name));
}

// ---- step lines ----------------------------------------------------------------------------------------------------------

/** The last index below `n` whose time (`timeAt(i)`, in order) is at or before `t`; -1 when there is none. */
function lastAtOrBefore(n, timeAt, t) {
  let lo = 0;
  let hi = n;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (timeAt(mid) <= t) lo = mid + 1;
    else hi = mid;
  }
  return lo - 1;
}

/** The value of a step line (js/explore-series.js: a point where a value starts, a break as null) at time `t`; null in a break,
 *  before the line starts and from its last point on (the end of its last value). */
export function valueAt(line, t) {
  const i = lastAtOrBefore(line.length, (k) => line[k][0], t);
  return i < 0 || i === line.length - 1 ? null : line[i][1];
}

/** The band between two step lines `low` and `high` (a venue's bid and ask): one polygon for each stretch where both have a value,
 *  [{start, end, min, max, points}], `points` the step-shaped low edge forward and the high edge back, as [t, cents]. */
export function bandPolygons(low, high) {
  const times = [...new Set([...low, ...high].map((p) => p[0]))].sort((a, b) => a - b);
  const polygons = [];
  let steps = [];
  const close = () => {
    if (steps.length > 0) polygons.push(polygonOf(steps));
    steps = [];
  };
  for (let k = 0; k + 1 < times.length; k++) {
    const lo = valueAt(low, times[k]);
    const hi = valueAt(high, times[k]);
    if (lo === null || hi === null) {
      close();
      continue;
    }
    const last = steps.at(-1);
    if (last && last.lo === lo && last.hi === hi) last.end = times[k + 1];
    else steps.push({ start: times[k], end: times[k + 1], lo, hi });
  }
  close();
  return polygons;
}

/** The polygon of a run of touching steps ({start, end, lo, hi}). */
function polygonOf(steps) {
  const points = [];
  const add = (t, y) => {
    const p = points.at(-1);
    if (!p || p[0] !== t || p[1] !== y) points.push([t, y]);
  };
  for (const s of steps) { add(s.start, s.lo); add(s.end, s.lo); }
  for (let i = steps.length - 1; i >= 0; i--) { add(steps[i].end, steps[i].hi); add(steps[i].start, steps[i].hi); }
  let min = Infinity;
  let max = -Infinity;
  for (const s of steps) { min = Math.min(min, s.lo, s.hi); max = Math.max(max, s.lo, s.hi); }
  return { start: steps[0].start, end: steps.at(-1).end, min, max, points };
}

/** Whether any of `spans` ([start, end]) overlaps [start, end). */
const overlaps = (spans, start, end) => spans.some(([s, e]) => s < end && start < e);
const within = (spans, t) => spans.some(([s, e]) => s <= t && t < e);

// ---- what a Draw reads ---------------------------------------------------------------------------------------------------

/** A run the user has left (a newer Draw, zoom or mode took the runner): nothing more is read or drawn. */
class Stale extends Error {}

/** A result with no rows: the minute-end prices where they are not read (every change is drawn from the rows). */
const NO_PRICES = { columns: ["minute_utc", "k_yes_bid", "k_no_bid", "p_yes_bid", "p_no_bid"], types: [], rows: [] };

const dayStart = (day) => utcMs(`${day} 00:00`);

/** [start, end] of the window [startMs, endMs) with its own length added on both sides (so a small pan stays drawn), inside the
 *  range. */
function padded({ startMs, endMs }, fromMs, toMs) {
  const w = endMs - startMs;
  return [Math.max(fromMs, Math.floor(startMs - w)), Math.min(toMs, Math.ceil(endMs + w))];
}

const windowValues = ([start, end]) => ({ start_ms: String(Math.floor(start)), end_ms: String(Math.ceil(end)) });

/** What a Draw of `values` reads, in order; `run(read, values)` and `ask(question, values)` give each Result (they throw Stale
 *  once the user has moved on), `info` is the pair's row when an earlier Draw has read it. The pair's row and count first: with no
 *  rows there is nothing more to read but Q9, which names the days left out as incomplete. */
async function readAll(values, dates, { run, ask, info }) {
  const { pair, from, to, include_suspect, include_incomplete, layers, view } = values;
  const base = { pair, from, to, include_incomplete };
  const got = { info: info ?? rowObject(await run("pairInfo", { pair })) };
  const counted = await run("count", base);
  got.total = Number(counted.rows[0]?.[0] ?? 0);
  got.q9 = await ask(Q9, { from, to });
  if (got.total === 0) return { ...got, empty: true };
  const asked = layerValues(values, dates);
  got.q2 = await ask(Q2, asked[Q2]);
  got.stretches = await run("stretches", base);
  const fromMs = dayStart(from);
  const toMs = dayStart(to) + DAY_MS;
  if (useDetail({ totalRows: got.total, windowMs: toMs - fromMs })) {
    got.rows = await run("rows", base);                                   // the whole range, every change
  } else {
    got.prices = await run("minutePrices", { ...base, include_suspect });
    if (view && useDetail({ totalRows: got.total, windowMs: view.endMs - view.startMs })) {
      got.window = padded(view, fromMs, toMs);
      got.rows = await run("rows", { ...base, ...windowValues(got.window) });
    }
  }
  if (layers.opportunities) got.q3 = await ask(Q3, asked[Q3]);
  if (layers.fills) got.q7a = await ask(Q7A, asked[Q7A]);
  if (layers.trades) got.trades = await run("trades", base);
  return got;
}

/** The first row of `result` as {column: text}, null when it has none. */
function rowObject(result) {
  const row = result.rows[0];
  return row ? Object.fromEntries(result.columns.map((c, j) => [c, formatValue(row[j], result.types?.[j])])) : null;
}

/** The text of `row`'s column `name` in `result`. */
function cellText(result, row, name) {
  const j = result.columns.indexOf(name);
  return j < 0 ? "" : formatValue(row[j], result.types?.[j]);
}

/** The days Q9 says are incomplete (on either venue), in order. */
function incompleteDays(q9) {
  const [day, complete] = ["date", "complete"].map((c) => q9.columns.indexOf(c));
  const days = q9.rows.filter((r) => r[complete] === false || r[complete] === "false").map((r) => formatValue(r[day], q9.types?.[day]));
  return [...new Set(days)].sort();
}

/** {ts, dur, kAge, pAge} of the rows read, for the price ages under the cursor. */
function rowIndex(result) {
  const column = (name) => {
    const j = result.columns.indexOf(name);
    return result.rows.map((r) => (r[j] === null || r[j] === undefined ? null : Number(r[j])));
  };
  return { ts: column("ts_ms"), dur: column("dur_ms"), kAge: column("k_age_ms"), pAge: column("p_age_ms") };
}

/** What the chart shows for a Draw's reads `got` of `values`: the series on screen (every change, or one point a minute), the
 *  minute view kept for zooming out, the hatching, the strip, the layers and the facts the status line names. */
function buildModel(got, values, bytes) {
  const fromMs = dayStart(values.from);
  const toMs = dayStart(values.to) + DAY_MS;
  const { direction } = values;
  const minute = minuteSeries(got.q2, got.prices ?? NO_PRICES, got.stretches, { direction });
  const detail = got.rows ? detailSeries(got.rows, { direction, includeSuspect: values.include_suspect === "yes" }) : null;
  const opps = got.q3 ? opportunitySpans(got.q3, { direction, fromMs, toMs })
    .map((s) => ({ ...s, suspect: overlaps(minute.suspect, s.startMs, s.endMs) })) : [];
  const fills = got.q7a ? fillMarks(got.q7a).map((f) => ({ ...f, suspect: within(minute.suspect, f.t) })) : [];
  return {
    values, total: got.total, bytes, fromMs, toMs, view: values.view,
    wholeDetail: !got.prices, minute: got.prices ? minute : null, series: detail ?? minute, detail: detail !== null,
    window: got.window ?? null, rowIndex: got.rows ? rowIndex(got.rows) : null,
    holes: minute.holes, suspect: minute.suspect, strip: minute.gaps,
    opps, fills, fillsBy: { kalshi: fills.filter((f) => f.venue === "kalshi"), poly: fills.filter((f) => f.venue === "poly") },
    trades: got.trades ? tradeDots(got.trades) : null, incomplete: incompleteDays(got.q9), q3: got.q3 ?? null, q7a: got.q7a ?? null,
  };
}

// ---- words ---------------------------------------------------------------------------------------------------------------

const count = (n) => n.toLocaleString("en-US");
const utcText = (ms) => new Date(ms).toISOString().replace("T", " ").slice(0, 19);
const rangeText = ({ from, to }) => (from === to ? from : `${from} to ${to}`);
const listText = (days) => (days.length < 3 ? days.join(" and ") : `${days.slice(0, -1).join(", ")} and ${days.at(-1)}`);

/** "2026-11-28 10:04–12:13 UTC", a window's times (the end's day only when it differs). */
function windowText([start, end]) {
  const a = utcText(start).slice(0, 16);
  const b = utcText(end).slice(0, 16);
  return `${a}–${a.slice(0, 10) === b.slice(0, 10) ? b.slice(11) : b} UTC`;
}

/** What the status line says of the days Q9 flags incomplete in the range (empty when there are none). */
function incompleteText(days, values) {
  if (days.length === 0) return "";
  if (values.include_incomplete === "yes") return ` Drawn although incomplete (Q9), as Include incomplete days is on: ${listText(days)}.`;
  return ` Left out as incomplete (Q9), as in the questions: ${listText(days)}; turn on Include incomplete days to draw ` +
         `${days.length === 1 ? "it" : "them"}.`;
}

/** What the status line says of a link from Q1 that showed only the last MAX_DAYS days of its range (empty for any other view). */
function askedText({ asked }) {
  return asked ? ` Q1 asked for ${asked.from} to ${asked.to}: the explorer shows its last ${MAX_DAYS} days.` : "";
}

/** The status line for the chart on screen: which view is on (every change, every change in a window, one point a minute), the
 *  incomplete days, the range a link from Q1 asked for, and where it ran. */
function statusText(model) {
  const range = rangeText(model.values);
  const rows = `${count(model.total)} rows of this pair`;
  let text;
  if (model.wholeDetail) text = `${range}: every change is drawn (${rows}).`;
  else if (model.detail) {
    const shown = model.view ? [model.view.startMs, model.view.endMs] : model.window;
    text = `${windowText(shown)}: every change is drawn in this window. Zoomed out past 2 hours, ${range} is drawn one point a minute (${rows}).`;
  }
  else {
    text = `${range}: one point a minute, as Q2 (${rows}, more than the ${count(DETAIL_ROWS)} drawn one by one). Zoom to 2 hours or ` +
           "less to see every change.";
  }
  return `${text}${incompleteText(model.incomplete, model.values)}${askedText(model.values)} · Your browser · reads ${sizeText(model.bytes)}`;
}

const cents = (v) => (v === null ? "—" : v.toFixed(2));
const signedCents = (v) => `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(2)}¢`;
const seconds = (ms) => (ms === null || ms === undefined ? "—" : `${(ms / 1000).toFixed(1)} s`);
const chosen = (direction) => (direction === "both" ? [P1, P2] : [direction]);

/** The readout under the cursor at time `t`, as [label, value] lines: the time, each venue's bid and ask, each chosen direction's
 *  gap and size, and in detail view each venue's price age. In minute view the prices are those at the minute's end and the
 *  gap is Q2's largest in the minute. A hole says "Not recorded"; a suspect row says whether its gap is drawn. */
function readout(model, t) {
  const minuteView = !model.detail;
  const at = minuteView ? Math.floor(t / MIN_MS) * MIN_MS : t;
  const lines = [["Time", minuteView ? `${utcText(at).slice(0, 16)} UTC (the minute)` : `${utcText(t)} UTC`]];
  if (within(model.holes, t)) return [...lines, ["", "Not recorded (a coverage hole)"]];
  const s = model.series;
  for (const [label, venue] of [["Kalshi YES", "kalshi"], ["Polymarket YES", "poly"]]) {
    const bid = valueAt(s[venue].bid, at);
    const ask = valueAt(s[venue].ask, at);
    lines.push([minuteView ? `${label} at the minute's end` : label, bid === null && ask === null ? "—" : `${cents(bid)} / ${cents(ask)}¢`]);
  }
  for (const direction of chosen(model.values.direction)) {
    const gap = valueAt(s.gaps[direction], at);
    const size = valueAt(s.sizes[direction], at);
    lines.push([minuteView ? `Largest gap ${direction} (Q2)` : `Gap ${direction}`,
                gap === null ? "—" : `${signedCents(gap)}${size === null ? "" : `, size ${count(Math.round(size))}`}`]);
  }
  if (!minuteView && model.rowIndex) {
    const { ts, dur, kAge, pAge } = model.rowIndex;
    const i = lastAtOrBefore(ts.length, (k) => ts[k], t);
    const found = i >= 0 && t < ts[i] + dur[i];
    lines.push(["Kalshi price age", seconds(found ? kAge[i] : null)], ["Polymarket price age", seconds(found ? pAge[i] : null)]);
  }
  if (within(model.suspect, t)) {
    lines.push(["", model.values.include_suspect === "yes" ? "Suspect row (drawn, as Include suspect rows is on)"
                                                         : "Suspect row: its gap is not drawn (Include suspect rows is off)"]);
  }
  return lines;
}

// ---- the chart -----------------------------------------------------------------------------------------------------------

/** Where the panels sit (px): the three panels, then the zoom strip, all `left` and `right` of the chart's edges. */
const LAYOUT = { left: 56, right: 18, prices: { top: 30, height: 168 }, gaps: { top: 232, height: 116 }, fills: { top: 380, height: 24 },
                 strip: { top: 452, height: 34 } };
const GRIDS = [LAYOUT.prices, LAYOUT.gaps, LAYOUT.fills, LAYOUT.strip];
/** Gaps below this many cents leave the gap panel at its floor: the panel is about the gaps near and above zero. */
const GAP_FLOOR = -20;
const GAP_TITLE = "Gap after fees (¢)";
/** The gap panel's title, which says so when gaps in view are below the floor (`cut`). */
const gapTitle = (cut) => (cut ? `${GAP_TITLE} · below −${-GAP_FLOOR}¢ not shown` : GAP_TITLE);
/** Where the panels must leave a swipe to the page: a phone's width (the page's breakpoint) or a touch screen. */
const TOUCH_MEDIA = "(max-width: 800px), (pointer: coarse)";

/** {lo, hi} of the values the step `lines` draw in the window [start, end) (the one in effect at `start` and each that starts
 *  before `end`) and of the numbers `more`; null when there are none. */
function extentIn(lines, start, end, more = []) {
  let lo = Infinity;
  let hi = -Infinity;
  const see = (v) => {
    if (v === null) return;
    lo = Math.min(lo, v);
    hi = Math.max(hi, v);
  };
  for (const line of lines) {
    const i = lastAtOrBefore(line.length, (k) => line[k][0], start);
    if (i >= 0 && i < line.length - 1) see(line[i][1]);                  // the line's last point ends it: no value from there
    for (let k = i + 1; k < line.length && line[k][0] < end; k++) see(line[k][1]);
  }
  for (const v of more) see(v);
  return lo <= hi ? { lo, hi } : null;
}

/** The bounds of panels 1 and 2 for what is in view (`model.view`, else the whole range), from the lowest to the highest value
 *  drawn there (prices and the trades' dots; the chosen gaps), a little beyond and in whole cents: {prices: {min, max}, gaps: {min,
 *  max, cut}}. The gap panel always holds zero and never goes below GAP_FLOOR (`cut` says a gap in view is lower). The price
 *  bounds are null (ECharts chooses) when nothing is drawn in view. */
function fittedAxes(model) {
  const [start, end] = model.view ? [model.view.startMs, model.view.endMs] : [model.fromMs, model.toMs];
  const s = model.series;
  const dots = (model.trades ?? []).filter((d) => d.cents !== null && start <= d.t && d.t < end).map((d) => d.cents);
  const prices = extentIn([s.kalshi.bid, s.kalshi.ask, s.poly.bid, s.poly.ask], start, end, dots);
  const gaps = extentIn([s.gaps[P1], s.gaps[P2]], start, end);
  const room = ({ lo, hi }) => Math.max(0.25, (hi - lo) * 0.05);         // a line at the very edge of a panel is hard to see
  const shown = gaps && { lo: Math.max(gaps.lo, GAP_FLOOR), hi: Math.max(gaps.hi, GAP_FLOOR) };
  return {
    prices: prices ? { min: Math.floor(prices.lo - room(prices)), max: Math.ceil(prices.hi + room(prices)) } : { min: null, max: null },
    gaps: shown ? { min: Math.min(Math.max(GAP_FLOOR, Math.floor(shown.lo - room(shown))), -1), max: Math.max(Math.ceil(shown.hi + room(shown)), 1),
                    cut: gaps.lo < GAP_FLOOR }
      : { min: -1, max: 1, cut: false },
  };
}

/** The part of the chart's option that fits panels 1 and 2 to what is in view: their y axes and the gap panel's title. */
function axesOption(model) {
  const { prices, gaps } = fittedAxes(model);
  return { yAxis: [{ id: "y-prices", min: prices.min, max: prices.max }, { id: "y-gaps", min: gaps.min, max: gaps.max }],
           title: [{ id: "t-gaps", text: gapTitle(gaps.cut) }] };
}

/** A custom series of spans (each data item [start, end, ...extra, NaN]: the NaN keeps the y axis's extent to the lines), each
 *  drawn by `shape(api, rect, dataIndex)` over the whole height of grid `grid`. */
function spanSeries(id, grid, data, shape, extra = {}) {
  return {
    id, type: "custom", xAxisIndex: grid, yAxisIndex: grid, clip: true, data, animation: false,
    encode: { x: [0, 1], y: data[0] ? data[0].length - 1 : 2 },
    renderItem: (params, api) => {
      const x0 = api.coord([api.value(0), 0])[0];
      const x1 = api.coord([api.value(1), 0])[0];
      const { y, height } = params.coordSys;
      return shape(api, { x: x0, y, width: Math.max(2, x1 - x0), height }, params.dataIndex);
    },
    ...extra,
  };
}

/** The series of panels 1 and 2 for the series on screen (`model.series`): the two bands, the four price lines, the gap lines and
 *  the gap panel's zero line (a line of its own over the whole range, so it is there whichever directions are drawn). A zoom that
 *  changes the series on screen sends these again (merged by id). */
function panelSeries(model, colors) {
  const s = model.series;
  const line = (id, data, grid, color, extra = {}) => ({
    id, type: "line", xAxisIndex: grid, yAxisIndex: grid, data, step: "end", showSymbol: false, connectNulls: false, z: 3,
    lineStyle: { width: grid === 0 ? 1 : 1.5, color }, itemStyle: { color }, emphasis: { disabled: true }, animation: false, ...extra,
  });
  const band = (id, polygons, color) => ({
    id, type: "custom", xAxisIndex: 0, yAxisIndex: 0, clip: true, silent: true, z: 2, animation: false,
    data: polygons.map((p, i) => [p.start, p.end, p.min, p.max, i]), encode: { x: [0, 1], y: [2, 3] },
    renderItem: (params, api) => ({ type: "polygon", shape: { points: polygons[api.value(4)].points.map((p) => api.coord(p)) },
                                    style: { fill: color, opacity: 0.22 } }),
  });
  return [
    band("band-kalshi", bandPolygons(s.kalshi.bid, s.kalshi.ask), colors.kalshi),
    band("band-poly", bandPolygons(s.poly.bid, s.poly.ask), colors.poly),
    line("kalshi-bid", s.kalshi.bid, 0, colors.kalshi), line("kalshi-ask", s.kalshi.ask, 0, colors.kalshi),
    line("poly-bid", s.poly.bid, 0, colors.poly), line("poly-ask", s.poly.ask, 0, colors.poly),
    line(`gap-${P1}`, s.gaps[P1], 1, colors.dir1), line(`gap-${P2}`, s.gaps[P2], 1, colors.dir2),
    line("gap-zero", [[model.fromMs, 0], [model.toMs, 0]], 1, colors.muted,
         { step: false, z: 2, silent: true, tooltip: { show: false }, lineStyle: { color: colors.muted, type: "dashed", width: 1 } }),
  ];
}

/** The layers and the hatching: opportunities shaded and numbered in panels 1 and 2 (dashed red round one in a suspect stretch),
 *  fills in panel 3 by resting venue (ringed red in a suspect stretch), trades as dots in panel 1, holes and suspect rows hatched
 *  in all three. */
function layerSeries(model, colors) {
  const opps = model.opps.map((o) => [o.startMs, o.endMs, o.n, o.suspect ? 1 : 0, NaN]);
  const shade = (labelled) => (api, rect, i) => {
    const suspect = model.opps[i].suspect;
    const area = { type: "rect", shape: rect, style: { fill: colors.opp, opacity: 0.16, stroke: suspect ? colors.suspect : null,
                                                        lineWidth: suspect ? 1 : 0, lineDash: suspect ? [3, 2] : null } };
    if (!labelled) return area;
    const text = { type: "text", style: { text: `${model.opps[i].n}${suspect ? " !" : ""}`, x: rect.x + 2, y: rect.y + 2,
                                         fill: suspect ? colors.suspect : colors.opp, font: "bold 11px system-ui, sans-serif" } };
    return { type: "group", children: [area, text] };
  };
  const spans = [...model.suspect.map(([s, e]) => [s, e, 1, NaN]), ...model.holes.map(([s, e]) => [s, e, 0, NaN])].sort((a, b) => a[0] - b[0]);
  const hatching = (grid) => spanSeries(`hatch-${grid}`, grid, spans, (api, rect, i) => {
    const color = spans[i][2] === 1 ? colors.suspect : colors.hole;
    return { type: "rect", shape: rect, style: { fill: "transparent", decal: hatch(color) } };
  }, { silent: true, z: 4 });
  const fills = (venue) => ({
    id: `fills-${venue}`, type: "scatter", xAxisIndex: 2, yAxisIndex: 2, symbol: "triangle", symbolSize: 11, z: 5, cursor: "pointer",
    itemStyle: { color: colors[venue] }, animation: false,
    data: model.fillsBy[venue].map((f) => ({ value: [f.t, 0],
                                             ...(f.suspect ? { itemStyle: { borderColor: colors.suspect, borderWidth: 2 } } : {}) })),
  });
  const trades = (venue) => ({
    id: `trades-${venue}`, type: "scatter", xAxisIndex: 0, yAxisIndex: 0, z: 5, silent: true, animation: false,
    itemStyle: { color: colors[venue], opacity: 0.75 }, symbolSize: (v) => 4 + Math.min(10, 2 * Math.log10(1 + (v[2] ?? 0))),
    data: model.trades.filter((d) => d.venue === venue).map((d) => ({ value: [d.t, d.cents, d.size] })),
  });
  return [
    spanSeries("opps-prices", 0, opps, shade(false), { z: 1, cursor: "pointer" }),
    spanSeries("opps-gaps", 1, opps, shade(true), { z: 1, cursor: "pointer" }),
    hatching(0), hatching(1), hatching(2),
    fills("kalshi"), fills("poly"),
    ...(model.trades ? [trades("kalshi"), trades("poly")] : []),
  ];
}

/** The zoom strip's lines: Q2's largest gap per minute in each chosen direction, over the whole range. */
function stripSeries(model, colors) {
  return [[P1, colors.dir1], [P2, colors.dir2]].map(([direction, color]) => ({
    id: `strip-${direction}`, type: "line", xAxisIndex: 3, yAxisIndex: 3, data: model.strip[direction], step: "end", showSymbol: false,
    silent: true, lineStyle: { width: 0.8, color }, animation: false,
  }));
}

/** The readout under the cursor as an element of `doc` (ECharts shows it as the tooltip). */
function readoutBox(doc, lines) {
  return el(doc, "div", { className: "xreadout" }, ...lines.map(([label, value]) =>
    el(doc, "div", {}, el(doc, "span", { className: "muted" }, label), el(doc, "span", {}, value))));
}

/** The ECharts option of the whole chart for `model`, coloured with `colors` (js/charts.js `chartColors`); `doc` makes the readout.
 *  With `touch` (a phone's width or a touch screen) a swipe over the panels is left to the page: only the strip and a pinch zoom. */
function chartOption(model, colors, doc, { touch = false } = {}) {
  const text = { color: colors.muted, fontSize: 11 };
  const fit = fittedAxes(model);
  const titles = [["t-prices", "Best YES bid and ask (¢)", 8], ["t-gaps", gapTitle(fit.gaps.cut), 210], ["t-fills", "Maker fills (Q7a)", 358],
                  ["t-strip", "Whole range: Q2's largest gap per minute; drag the window to zoom", 430]];
  const zoom = model.view ? { startValue: model.view.startMs, endValue: model.view.endMs } : { start: 0, end: 100 };
  return {
    animation: false, useUTC: true, backgroundColor: "transparent", textStyle: { fontFamily: "system-ui, -apple-system, sans-serif" },
    title: titles.map(([id, title, top]) => ({ id, text: title, top, left: LAYOUT.left - 4,
                                               textStyle: { fontSize: 12, fontWeight: 600, color: colors.fg } })),
    grid: GRIDS.map(({ top, height }) => ({ top, height, left: LAYOUT.left, right: LAYOUT.right })),
    xAxis: GRIDS.map((_, i) => ({
      type: "time", gridIndex: i, min: model.fromMs, max: model.toMs,
      axisLabel: { show: i >= 2, ...text, hideOverlap: true, formatter: { day: "{MMM} {d}", hour: "{HH}:{mm}", minute: "{HH}:{mm}" } },
      axisTick: { show: i >= 2 }, axisLine: { lineStyle: { color: colors.line } },
      splitLine: { show: i < 3, lineStyle: { color: colors.line, opacity: 0.6 } },
      ...(i === 3 ? { axisPointer: { show: false, triggerTooltip: false } } : {}),
    })),
    yAxis: [
      { id: "y-prices", type: "value", gridIndex: 0, scale: true, min: fit.prices.min, max: fit.prices.max, axisLabel: text,
        splitLine: { lineStyle: { color: colors.line, opacity: 0.6 } } },
      { id: "y-gaps", type: "value", gridIndex: 1, min: fit.gaps.min, max: fit.gaps.max, axisLabel: text,
        splitLine: { lineStyle: { color: colors.line, opacity: 0.6 } } },
      { id: "y-fills", type: "value", gridIndex: 2, min: -1, max: 1, show: false },
      { id: "y-strip", type: "value", gridIndex: 3, scale: true, show: false },
    ],
    dataZoom: [
      { type: "inside", xAxisIndex: [0, 1, 2], filterMode: "none", moveOnMouseMove: !touch, preventDefaultMouseMove: !touch, ...zoom },
      { type: "slider", xAxisIndex: [0, 1, 2], filterMode: "none", ...zoom, left: LAYOUT.left, right: LAYOUT.right, top: LAYOUT.strip.top,
        height: LAYOUT.strip.height, showDataShadow: false, borderColor: colors.line, textStyle: text },
    ],
    axisPointer: { link: [{ xAxisIndex: [0, 1, 2] }] },
    tooltip: {
      trigger: "axis", confine: true, axisPointer: { type: "line", lineStyle: { color: colors.muted } }, backgroundColor: colors.bg,
      borderColor: colors.line, textStyle: { color: colors.fg },
      formatter: (params) => readoutBox(doc, readout(model, Number((Array.isArray(params) ? params[0] : params)?.axisValue))),
    },
    series: [...panelSeries(model, colors), ...layerSeries(model, colors), ...stripSeries(model, colors)],
  };
}

// ---- the screens ---------------------------------------------------------------------------------------------------------

const SUSPECT_NOTE = (what, question) => `This ${what} is in a suspect stretch (hatched red): ${question} has no suspect filter, so it is ` +
                                         "shown, but the book there may be wrong.";

/** The pair list in `rail`: a search box, then each family (a button that opens and closes it, with its number of pairs) and its
 *  pairs as links (`hrefFor(pair)`). The pair on screen is marked and its family open; while searching every family shown is
 *  open. Its `refresh()` brings the links up to date with the controls. */
function buildRail(doc, rail, ctx, current, hrefFor) {
  const search = el(doc, "input", { type: "search", placeholder: "Find a pair or family", className: "xsearch", "data-check": "pair-search" });
  search.setAttribute("aria-label", "Find a pair or family");
  const list = el(doc, "div", { className: "xpairs" });
  let links = [];
  const pairLink = (pair) => {
    const a = el(doc, "a", { className: pair === current ? "xpair on" : "xpair", href: hrefFor(pair), title: pair }, pair);
    if (pair === current) a.setAttribute("aria-current", "page");
    links.push(a);
    return a;
  };
  const group = ({ name, pairs }, open) => {
    const arrow = (on) => `${on ? "▾" : "▸"} ${name}`;
    const label = el(doc, "span", {}, arrow(open));
    const button = el(doc, "button", { type: "button", className: "xfam", "aria-expanded": String(open) }, label,
                      el(doc, "span", { className: "muted" }, String(pairs.length)));
    const items = el(doc, "div", { className: "xgroup", hidden: !open }, ...pairs.map(pairLink));
    button.addEventListener("click", () => {
      const opening = items.hidden;
      items.hidden = !opening;
      label.textContent = arrow(opening);
      button.setAttribute("aria-expanded", String(opening));
    });
    return [button, items];
  };
  const draw = () => {
    links = [];
    const searching = search.value.trim() !== "";
    const groups = groupPairs(ctx.pairs, ctx.familyOf, search.value);
    list.replaceChildren(...(groups.length === 0 ? [el(doc, "p", { className: "muted xnone" }, "No pair matches.")]
      : groups.flatMap((g) => group(g, searching || g.pairs.includes(current)))));
  };
  search.addEventListener("input", draw);
  draw();
  rail.replaceChildren(search, list);
  return { refresh: () => { for (const a of links) a.href = hrefFor(a.textContent); } };
}

/** The legend over the chart for the layers on: a swatch for each thing drawn, and which clock each layer uses. */
function buildLegend(doc, layers) {
  const item = (cls, text) => el(doc, "span", {}, el(doc, "i", { className: `xsw ${cls}` }), text);
  return [
    item("kal", "Kalshi YES bid–ask"), item("poly", "Polymarket YES bid–ask"), item("dir1", `Gap ${P1}`), item("dir2", `Gap ${P2}`),
    ...(layers.opportunities ? [item("opp", "Opportunity (Q3, 1k budget), numbered")] : []),
    ...(layers.fills ? [el(doc, "span", {}, "▲ Maker fill (Q7a, pessimistic, 1000 ms), by resting venue")] : []),
    ...(layers.trades ? [el(doc, "span", {}, "● Trade, sized by contracts")] : []),
    item("hole", "Not recorded"), item("suspect", "Suspect"),
    el(doc, "span", { className: "xclock" }, "Times are UTC. Prices, gaps and opportunities are at our receive time; maker fills when the " +
       "filling trade reached us; trades at the venue's own time (Polymarket's is to the second, and its trades reach us minutes " +
       "late, so their receive time would mislead)."),
  ];
}

let leave = null;                                          // tears down the explorer on screen: its chart, timers and listeners

/** The pair explorer, mounted by js/app.js into the frame (#rail, #main, #panel) for the address `location.hash`. `echarts` is the
 *  ECharts module, or a promise of it (a test's fake); without it js/charts.js `loadECharts` loads it (with `load` as its import,
 *  a test's fake), and a Draw after a failed load tries again. */
export function mountExplorer(root, ctx, { echarts, load } = {}) {
  leave?.();
  const doc = root.ownerDocument;
  const [rail, main, panel] = ["#rail", "#main", "#panel"].map((selector) => root.querySelector(selector));
  const world = { dates: ctx.dates, pairs: ctx.pairs, families: ctx.families };
  const { dropped, ...parsed } = parseExplorerHash(globalThis.location?.hash ?? "", world);
  const state = { ...parsed, layers: { ...parsed.layers } };
  const timers = new Map();
  let chart = null;
  let observer = null;
  const onLeave = () => { if (ctx.mode !== "explorer") leave?.(); };
  globalThis.addEventListener?.("hashchange", onLeave);
  leave = () => {
    for (const timer of timers.values()) clearTimeout(timer);
    observer?.disconnect();
    chart?.dispose();
    chart = null;
    globalThis.removeEventListener?.("hashchange", onLeave);
    leave = null;
  };
  const later = (key, work) => {
    clearTimeout(timers.get(key));
    timers.set(key, setTimeout(() => { timers.delete(key); work(); }, SETTLE_MS));
  };

  const hrefFor = (pair) => explorerHash({ ...state, pair, view: null, asked: null });
  const railView = buildRail(doc, rail, ctx, state.pair, hrefFor);
  const keepAddress = () => {
    ctx.navigate(explorerHash(state), { replace: true });
    railView.refresh();
  };
  const notice = dropped.length === 0 ? [] : [el(doc, "p", { className: "notice", role: "status", "data-check": "notice" },
    `Some of what this address asked for could not be used, so the defaults are shown: ${dropped.join("; ")}.`)];
  if (!state.pair) {
    main.replaceChildren(...notice, el(doc, "p", { className: "muted xmsg", "data-check": "message" }, "Pick a pair on the left."));
    keepAddress();
    return;
  }
  let library = null;                                        // the promise of ECharts, started now so a Draw finds it loaded
  let libraryFailed = false;
  /** ECharts, as `library` brings it; after a failed load, a new try. */
  const needLibrary = () => {
    if (library === null || libraryFailed) {
      const attempt = Promise.resolve(echarts ?? loadECharts({ load }));
      library = attempt;
      libraryFailed = false;
      attempt.catch(() => { if (library === attempt) libraryFailed = true; });   // a failed load is said when a Draw needs it
    }
    return library;
  };
  needLibrary();

  // The heading
  const heading = el(doc, "div", { className: "xhead", "data-check": "heading" });
  const showHeading = (info) => {
    const family = info?.family || ctx.familyOf?.get(state.pair) || null;
    const badges = [el(doc, "span", { className: "xbadge" }, familyName(family)),
                    ...(info?.rule_status ? [el(doc, "span", { className: info.rule_status === "read-close" ? "xbadge" : "xbadge warn",
                                                                title: "Rule status" }, info.rule_status)] : [])];
    const question = (venue, text) => el(doc, "div", { className: "xq" }, el(doc, "span", { className: "muted" }, `${venue}: `), text || "—");
    heading.replaceChildren(el(doc, "div", { className: "row" }, el(doc, "h2", { className: "gtitle" }, state.pair), ...badges),
      ...(info ? [question("Kalshi", info.kalshi_question), question("Polymarket", info.poly_question)] : []),
      ...(info?.rule_note ? [el(doc, "div", { className: "muted xq" }, `Rule note: ${info.rule_note}`)] : []));
  };
  showHeading(null);

  // The controls, labelled with the filters' own labels (the reads declare them as the questions do, as Guided's form shows them)
  const labelOf = (read, name) => READS[read].params.find((p) => p.name === name).label;
  const dateInput = (name, label) => {
    const input = el(doc, "input", { type: "date", id: `x-${name}`, min: ctx.dates[0], max: ctx.dates[1], value: state[name], "data-check": name });
    input.addEventListener("change", () => {
      state[name] = input.value;
      state.view = null;                                     // a window of the old days means nothing in the new ones
      state.asked = null;                                    // nor are they the last days of what a Q1 row asked for
      changed();
    });
    return [el(doc, "label", { htmlFor: input.id }, label), input];
  };
  const directionButtons = DIRECTIONS.map((direction) => {
    const button = el(doc, "button", { type: "button" }, direction);
    button.setAttribute("aria-pressed", String(direction === state.direction));
    button.addEventListener("click", () => {
      state.direction = direction;
      for (const b of directionButtons) b.setAttribute("aria-pressed", String(b === button));
      changed();
    });
    return button;
  });
  const checkbox = (name, label, on, set) => {
    const box = el(doc, "input", { type: "checkbox", checked: on, "data-check": name });
    box.addEventListener("change", () => {
      set(box.checked);
      changed();
    });
    return el(doc, "label", { className: "xchk" }, box, label);
  };
  const filterBox = (name, label) => checkbox(name, label, state[name] === "yes", (on) => { state[name] = on ? "yes" : "no"; });
  const layer = (name, label) => checkbox(`layer-${name}`, label, state.layers[name], (on) => { state.layers[name] = on; });
  const drawButton = el(doc, "button", { type: "button", className: "primary", "data-check": "draw" }, "Draw");
  drawButton.addEventListener("click", () => { draw().catch(drawFailed); });
  const controls = el(doc, "div", { className: "xcontrols" },
    el(doc, "div", { className: "row" }, ...dateInput("from", labelOf("count", "from")), ...dateInput("to", labelOf("count", "to")),
       el(doc, "label", {}, "Direction"),
       el(doc, "span", { className: "seg", role: "group", "aria-label": "Direction", "data-check": "direction" }, ...directionButtons),
       filterBox("include_suspect", labelOf("minutePrices", "include_suspect")),
       filterBox("include_incomplete", labelOf("count", "include_incomplete"))),
    el(doc, "div", { className: "row" }, el(doc, "span", { className: "muted" }, "Layers:"),
       layer("opportunities", "Opportunities (Q3, 1k budget)"), layer("fills", "Maker fills (Q7a, pessimistic, 1000 ms)"),
       layer("trades", "Trades"), el(doc, "span", { className: "grow" }), drawButton));

  const legend = el(doc, "div", { className: "xlegend", "data-check": "legend" }, ...buildLegend(doc, state.layers));
  const status = el(doc, "p", { className: "muted gstatus", role: "status", "data-check": "status" });
  const message = el(doc, "p", { className: "xmsg", hidden: true, "data-check": "message" });
  const host = el(doc, "div", { className: "xchart", hidden: true, "data-check": "chart" });
  main.replaceChildren(...notice, heading, controls, legend, status, message, host);

  const setStatus = (text, bad = false) => {
    status.textContent = text;
    status.className = bad ? "bad gstatus" : "muted gstatus";
  };
  const showMessage = (text, bad) => {
    message.textContent = text;
    message.className = bad ? "bad xmsg" : "xmsg";
    message.hidden = false;
    host.hidden = true;
    panel.hidden = true;
  };

  let info = null;                                           // the pair's row in the pairs file, once read
  let model = null;                                          // what the chart shows
  let colors = null;
  let drawing = null;                                        // the token of the Draw on its way

  const settings = (v) => JSON.stringify([v.from, v.to, v.direction, v.include_suspect, v.include_incomplete, v.layers]);
  /** The status line for the chart on screen, or that the controls have changed since it was drawn (the chart dimmed). */
  const showStatus = () => {
    const old = settings(state) !== settings(model.values);
    host.classList.toggle("stale", old);
    setStatus(old ? "The controls changed since this chart: Draw again to update it." : statusText(model));
  };
  function changed() {
    keepAddress();
    if (model !== null && message.hidden) showStatus();
  }

  /** Why the controls cannot be drawn (the library's message for a date, then `rangeProblem`), or null. */
  const rangeError = (values) => {
    try {
      readSql("count", { pair: values.pair, from: values.from, to: values.to, include_incomplete: values.include_incomplete }, world);
    } catch (e) {
      if (e instanceof FillError) return e.message;
      throw e;
    }
    return rangeProblem(values, ctx.manifest);
  };

  /** A Draw of the controls as they are. The window zoomed is cut to the days drawn (one zoomed on a dimmed chart of other days is
   *  dropped). A failure it does not say itself (one in `rangeError`, say) rejects it, and its callers say it with `drawFailed`. */
  async function draw() {
    clearTimeout(timers.get("zoom"));
    const values = { ...state, layers: { ...state.layers } };
    values.view = viewWithin(values.view, values.from, values.to);
    const token = ctx.runner.next();                         // a Draw still on its way is dropped, whatever this one does
    drawing = token;
    try {
      const problem = rangeError(values);
      if (problem !== null) {
        showMessage(problem, true);
        setStatus("");
        return;
      }
      await drawWith(values, () => !ctx.runner.isCurrent(token));
    } finally {
      if (drawing === token) drawing = null;
    }
  }

  /** Says in the view why a Draw failed where nothing else did. */
  function drawFailed(e) {
    showMessage(`The chart could not be drawn: ${e?.message ?? e}`, true);
    setStatus("");
  }

  /** One Draw of `values`: every read under one token (`stale()` says it has been replaced), then the chart. */
  async function drawWith(values, stale) {
    const tables = new Set();                                // the tables the views read, for the status line's size
    const run = async (name, vals) => {
      if (stale()) throw new Stale();
      const sql = readSql(name, vals, world);
      const names = namedTables(sql);
      for (const t of names) tables.add(t);
      const out = await ctx.browser.runWith(ctx.manifest, names, values.from, values.to, sql, { stale });
      if (out === undefined || stale()) throw new Stale();
      return out;
    };
    const ask = async (qid, vals) => {
      if (stale()) throw new Stale();
      for (const t of questionRun(ctx, qid, vals, { engine: "browser" }).choice.tables) tables.add(t);
      const out = await runQuestion(ctx, qid, vals, { engine: "browser", stale });
      if (out === undefined || stale()) throw new Stale();
      return out;
    };
    host.classList.add("stale");
    setStatus("Reading the pair's data in your browser…");
    let got;
    try {
      got = await readAll(values, ctx.dates, { run, ask, info });
    } catch (e) {
      if (!(e instanceof Stale) && !stale()) {
        showMessage(queryFailedText(e, "browser", "Try fewer days."), true);
        setStatus("");
      }
      return;
    }
    info = got.info;
    showHeading(info);
    if (got.empty) {
      const days = info ? ` The pair is in the pairs file from ${info.first_day} to ${info.last_day}.` : "";
      const left = incompleteText(incompleteDays(got.q9), values);
      showMessage(`No recorded prices for this pair in these days (${rangeText(values)}).${days}${left}`, false);
      setStatus("");
      return;
    }
    let echartsModule;
    try {
      echartsModule = await needLibrary();
    } catch (e) {
      if (!stale()) {
        showMessage(`${e?.message ?? e}. The explorer cannot draw without it; Guided and SQL modes still work.`, true);
        setStatus("");
      }
      return;
    }
    if (stale()) return;
    try {
      render(buildModel(got, values, estimateBytes(ctx.manifest, [...tables], values.from, values.to)), echartsModule);
    } catch (e) {
      showMessage(`The chart could not be drawn: ${e?.message ?? e}`, true);
      setStatus("");
    }
  }

  /** Draws `next` on the chart, and keeps the address's window to the chart's (a zoom made while the Draw was on its way is gone). */
  function render(next, echartsModule) {
    model = next;
    state.view = viewWithin(model.view, state.from, state.to);
    keepAddress();
    message.hidden = true;
    host.hidden = false;
    host.classList.remove("stale");
    panel.hidden = true;
    legend.replaceChildren(...buildLegend(doc, model.values.layers));
    colors = chartColors(doc);
    if (chart === null) {
      chart = echartsModule.init(host, null, { renderer: "canvas" });
      chart.on("click", clicked);
      chart.on("datazoom", zoomed);
      if (globalThis.ResizeObserver) {
        observer = new ResizeObserver(() => chart?.resize());
        observer.observe(host);
      }
    } else {
      chart.resize();
    }
    const touch = Boolean(globalThis.matchMedia?.(TOUCH_MEDIA)?.matches);
    chart.setOption(chartOption(model, colors, doc, { touch }), { notMerge: true });
    showStatus();
  }

  // The side panel
  const defaultsOf = (qid) => resolveDefaults(ctx.library.queries.get(qid), ctx.dates[1], ctx.dates[0]);
  function showRow({ title, about, warning, qid, result, row }) {
    const day = cellText(result, row, "date");
    const values = { pair: state.pair, from: day, to: day, include_incomplete: model.values.include_incomplete };
    const close = el(doc, "button", { type: "button", className: "close", title: "Close" }, "×");
    close.setAttribute("aria-label", "Close");
    close.addEventListener("click", () => { panel.hidden = true; });
    const guided = el(doc, "a", { href: hashFor(qid, values, defaultsOf(qid)), "data-check": "open-guided" },
                      `Open in Guided: ${qid === Q3 ? "Q3" : "Q7a"} for this pair and ${day}`);
    const toSql = el(doc, "button", { type: "button", className: "linkbtn", "data-check": "open-sql" }, "Open in SQL mode");
    toSql.addEventListener("click", () => openInSql(ctx, questionRun(ctx, qid, values, { engine: "browser" }).sql, { from: day, to: day }, null));
    const rows = result.columns.flatMap((name, j) => [el(doc, "dt", {}, name), el(doc, "dd", {}, formatValue(row[j], result.types?.[j]) || "—")]);
    panel.replaceChildren(el(doc, "div", { className: "qpanel" },
      el(doc, "div", { className: "head" }, el(doc, "h4", {}, title), close),
      el(doc, "p", { className: "muted" }, about),
      ...(warning ? [el(doc, "p", { className: "notice" }, warning)] : []),
      el(doc, "dl", { className: "xkv" }, ...rows),
      el(doc, "div", { className: "acts" }, guided, toSql)));
    panel.hidden = false;
  }

  function clicked(params) {
    if (model === null || params?.componentType !== "series") return;
    const id = String(params.seriesId ?? "");
    if (id.startsWith("opps-")) {
      const span = model.opps[params.dataIndex];
      if (!span) return;
      showRow({ title: `Opportunity ${span.n} of ${model.opps.length}`, qid: Q3, result: model.q3, row: span.row,
                about: "Clicked on the chart: its row of Q3 (Opportunities), with the question's default budget of 1k.",
                warning: span.suspect ? SUSPECT_NOTE("opportunity", "Q3") : null });
    } else if (id.startsWith("fills-")) {
      const fill = model.fillsBy[id.slice("fills-".length)]?.[params.dataIndex];
      if (!fill) return;
      showRow({ title: `Maker fill ${model.fills.indexOf(fill) + 1} of ${model.fills.length}`, qid: Q7A, result: model.q7a, row: fill.row,
                about: "Clicked on the chart: its row of Q7a (Maker fills), with the question's defaults: pessimistic, 1000 ms.",
                warning: fill.suspect ? SUSPECT_NOTE("fill", "Q7a") : null });
    }
  }

  // Zooming: the window goes in the address and the axes fit it; at 2 hours or less (and a range drawn one point a minute) its rows
  // are read
  function zoomed(event) {
    if (model === null) return;
    const z = event?.batch?.[0] ?? event ?? {};
    const span = model.toMs - model.fromMs;
    const start = z.startValue ?? (z.start === undefined ? null : model.fromMs + (z.start / 100) * span);
    const end = z.endValue ?? (z.end === undefined ? null : model.fromMs + (z.end / 100) * span);
    if (start === null || end === null) return;
    state.view = start <= model.fromMs && end >= model.toMs ? null : { startMs: Math.round(start), endMs: Math.round(end) };
    model.view = state.view;
    later("address", keepAddress);
    later("zoom", () => {
      if (chart !== null) chart.setOption(axesOption(model));
      showWindow(start, end);
    });
  }

  const redrawPanels = () => {
    chart.setOption({ series: panelSeries(model, colors), ...axesOption(model) });
    showStatus();
  };

  /** What the settled window [start, end) needs: the minute view past 2 hours, every change within them (its rows read unless
   *  they are on screen). Each call takes the runner first, so a window read still on its way (for an older zoom) is dropped
   *  whichever way this one goes. Not while a Draw is on its way: the Draw draws what it reads. */
  async function showWindow(start, end) {
    if (model === null || model.wholeDetail || drawing !== null || chart === null) return;
    const shown = model;
    const token = ctx.runner.next();
    const stale = () => !ctx.runner.isCurrent(token) || model !== shown;
    if (!useDetail({ totalRows: model.total, windowMs: end - start })) {
      if (model.detail) {
        Object.assign(model, { series: model.minute, detail: false, window: null, rowIndex: null });
        redrawPanels();
      } else {
        showStatus();
      }
      return;
    }
    if (model.detail && model.window[0] <= start && end <= model.window[1]) {           // its rows are on screen already
      showStatus();
      return;
    }
    const window = padded({ startMs: start, endMs: end }, model.fromMs, model.toMs);
    const v = model.values;
    setStatus("Reading every change in this window…");
    try {
      const sql = readSql("rows", { pair: v.pair, from: v.from, to: v.to, include_incomplete: v.include_incomplete, ...windowValues(window) }, world);
      const rows = await ctx.browser.runWith(ctx.manifest, namedTables(sql), v.from, v.to, sql, { stale });
      if (rows === undefined || stale()) return;
      Object.assign(model, { series: detailSeries(rows, { direction: v.direction, includeSuspect: v.include_suspect === "yes" }), detail: true,
                             window, rowIndex: rowIndex(rows) });
      redrawPanels();
    } catch (e) {
      if (!stale()) setStatus(queryFailedText(e, "browser", "Zoom in further."), true);
    }
  }

  keepAddress();
  draw().catch(drawFailed);
}
