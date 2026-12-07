// Tests for js/explorer.js (the pair explorer): the pure helpers, and the view mounted on a small fake DOM (test/fakedom.mjs)
// with a fake browser that answers each read and question, and a fake ECharts that records what it is given.
//     node --test infra/site/test/
// The reads themselves run in DuckDB-WASM in tests/test_explorer_reads.py; the questions use the real files of research/queries/.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { Runner } from "../js/engines.js";
import { DETAIL_WINDOW_MS, explorerHash } from "../js/explore-data.js";
import { SETTLE_MS, bandPolygons, familyName, groupPairs, mountExplorer, valueAt } from "../js/explorer.js";
import { hashFor } from "../js/guided.js";
import { parse, resolveDefaults } from "../js/library.js";
import { all, byCheck, fakeFrame, flush, withText } from "./fakedom.mjs";

process.env.TZ = "America/New_York";                         // the times are UTC whatever the machine's zone

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "..");
const QUERIES = path.join(ROOT, "research", "queries");

/** What the page loads: the parsed queries of research/queries/ and an index of them. */
function realLibrary() {
  const parsed = [];
  for (const file of fs.readdirSync(QUERIES).filter((n) => n.endsWith(".sql")).sort()) {
    const q = parse(fs.readFileSync(path.join(QUERIES, file), "utf8"), file);
    parsed.push({ q, entry: { id: q.id, file, title: q.title, short: q.meta.short, group: q.meta.group } });
  }
  return { index: { queries: parsed.map((p) => p.entry) }, queries: new Map(parsed.map((p) => [p.q.id, p.q])) };
}
const library = realLibrary();

const DATES = ["2026-11-16", "2026-12-02"];
const PAIR = "KXTAIPEIMAYOR-26NOV28-CWAN";
const PAIRS = [PAIR, "KXOSCARPIC-27-ART", "KXOSCARACTO-27-ANT", "KXTIME-26-ZOH", "KXLONE-1"];
const FAMILY_OF = new Map([[PAIR, "taiwan_mayors"], ["KXOSCARPIC-27-ART", "oscars"], ["KXOSCARACTO-27-ANT", "oscars"],
                           ["KXTIME-26-ZOH", "time_poy"], ["KXLONE-1", null]]);
const FAMILIES = ["oscars", "taiwan_mayors", "time_poy"];
const DAY = "2026-11-28";
const T0 = Date.UTC(2026, 10, 28);
const at = (h, m, s = 0) => T0 + ((h * 60 + m) * 60 + s) * 1000;
const LAYERS = { opportunities: true, fills: true, trades: false };
const SWITCHES = { direction: "both", include_suspect: "no", include_incomplete: "no" };

// ---- the pure helpers ----------------------------------------------------------------------------------------------------

test("familyName: the family as the list shows it", () => {
  assert.equal(familyName("taiwan_mayors"), "Taiwan mayors");
  assert.equal(familyName("oscars"), "Oscars");
  assert.equal(familyName(null), "No family");
  assert.equal(familyName(""), "No family");
});

test("groupPairs: the pairs by family, in the order of the families' names; a search keeps the pairs or families it matches", () => {
  const groups = groupPairs(PAIRS, FAMILY_OF, "");
  assert.deepEqual(groups.map((g) => [g.name, g.pairs]), [
    ["No family", ["KXLONE-1"]], ["Oscars", ["KXOSCARPIC-27-ART", "KXOSCARACTO-27-ANT"]], ["Taiwan mayors", [PAIR]], ["Time poy", ["KXTIME-26-ZOH"]]]);
  assert.deepEqual(groupPairs(PAIRS, FAMILY_OF, "acto").map((g) => [g.name, g.pairs]), [["Oscars", ["KXOSCARACTO-27-ANT"]]]);
  assert.deepEqual(groupPairs(PAIRS, FAMILY_OF, "TAIWAN").map((g) => [g.name, g.pairs]), [["Taiwan mayors", [PAIR]]]);   // the family's name
  assert.deepEqual(groupPairs(PAIRS, FAMILY_OF, "nothing like it"), []);
});

test("valueAt: a step line's value at a time; a break, the line's end and before its start have none", () => {
  const line = [[0, 10], [5, 12], [8, 12], [8, null], [10, 20], [12, 20]];
  const got = [-1, 0, 4.9, 5, 7, 8, 9, 10, 11, 12, 13].map((t) => valueAt(line, t));
  assert.deepEqual(got, [null, 10, 10, 12, 12, null, null, 20, 20, null, null]);
  assert.equal(valueAt([], 3), null);
});

test("bandPolygons: the band between two step lines, one polygon for each stretch where both have a value", () => {
  const low = [[0, 10], [5, 11], [10, 11]];
  const high = [[0, 12], [10, 12]];
  assert.deepEqual(bandPolygons(low, high), [
    { start: 0, end: 10, min: 10, max: 12, points: [[0, 10], [5, 10], [5, 11], [10, 11], [10, 12], [5, 12], [0, 12]] }]);
  // a break in either line splits the band; where one line has no value there is none
  const broken = bandPolygons([[0, 10], [4, 10], [4, null], [6, 10], [10, 10]], [[0, 12], [8, 12]]);
  assert.deepEqual(broken.map((p) => [p.start, p.end]), [[0, 4], [6, 8]]);
  assert.deepEqual(bandPolygons([], high), []);
});

// ---- the view: fakes -------------------------------------------------------------------------------------------------------

const result = (columns, rows, types = columns.map(() => "Utf8")) => ({ columns, types, rows, engine: "browser", ms: 5, scannedBytes: null, capped: null, download: null });

const INFO = result(["kalshi_question", "poly_question", "family", "rule_status", "rule_note", "first_day", "last_day"],
  [["Will Chiang Wan-an win the 2026 Taipei mayoral election?", "Will Chiang Wan-an win the next Taipei Mayor election?", "taiwan_mayors",
    "template-read", "Rule read for New Taipei.", "2026-11-16", "2026-11-28"]]);
const count = (n) => result(["rows"], [[BigInt(n)]], ["Int64"]);
const Q9_COLUMNS = ["date", "venue", "markets", "feed_up_hours", "disconnects", "restarts", "suspect_pct", "suspect_top_pct", "repairs", "trades",
                    "untimed_pct", "complete", "incomplete_reason"];
const q9 = (days, incomplete = []) => result(Q9_COLUMNS, days.flatMap((d) => ["kalshi", "poly"].map((v) => {
  const bad = incomplete.includes(d) && v === "kalshi";
  return [d, v, 50, 24, 0, 0, 0.1, 0, 0, 100, 0, !bad, bad ? "the recorder was down" : null];
})));
const Q2 = result(["minute_utc", "covered_s", "max_gap_pyes_kno_c", "max_gap_pno_kyes_c", "size_at_max_pyes_kno", "size_at_max_pno_kyes",
                   "kalshi_price_changes", "poly_price_changes"],
  [[`${DAY} 10:04`, 60, 2.6, -7.4, 380, 100, 1n, 1n], [`${DAY} 10:06`, 60, 1.2, -6, 200, 50, 0n, 1n]],
  ["Utf8", "Float64", "Float64", "Float64", "Float64", "Float64", "Int64", "Int64"]);
const STRETCHES = result(["kind", "start_ms", "end_ms"],
  [["suspect", BigInt(at(10, 4, 30)), BigInt(at(10, 5))], ["hole", BigInt(at(10, 5)), BigInt(at(10, 6))]], ["Utf8", "Int64", "Int64"]);
const ROW_COLUMNS = ["ts_ms", "dur_ms", "covered", "suspect", "k_yes_bid", "k_no_bid", "p_yes_bid", "p_no_bid", "gap_pyes_kno_c", "gap_pno_kyes_c",
                     "size_pyes_kno", "size_pno_kyes", "k_age_ms", "p_age_ms"];
const ROW_TYPES = ["Int64", "Int64", "Bool", "Bool", "Float64", "Float64", "Float64", "Float64", "Float64", "Float64", "Float64", "Float64", "Int64", "Int64"];
const ROWS = result(ROW_COLUMNS, [
  [BigInt(at(10, 4)), 30000n, true, false, 0.66, 0.33, 0.61, 0.38, 2.6, -7.4, 380, 100, 300n, 4100n],
  [BigInt(at(10, 4, 30)), 30000n, true, true, 0.66, 0.33, 0.6, 0.38, 3.6, -8.4, 400, 90, 30300n, 1000n],
  [BigInt(at(10, 5)), 60000n, false, false, null, null, null, null, null, null, null, null, null, null],
  [BigInt(at(10, 6)), 600000n, true, false, 0.65, 0.34, 0.62, 0.37, 1.2, -6, 200, 50, 0n, 0n],
], ROW_TYPES);
const PRICES = result(["minute_utc", "k_yes_bid", "k_no_bid", "p_yes_bid", "p_no_bid"],
  [[`${DAY} 10:04`, 0.66, 0.33, 0.6, 0.38], [`${DAY} 10:06`, 0.65, 0.34, 0.62, 0.37]], ["Utf8", "Float64", "Float64", "Float64", "Float64"]);
const Q3_COLUMNS = ["start_utc", "end_utc", "date", "pair_id", "direction", "kalshi_question", "rule_status", "duration_s", "episodes", "days",
                    "profit", "size", "capital_kalshi", "capital_poly", "total_return_pct", "tbill_pct", "excess_pct", "peak_profit", "end_reason",
                    "actionable"];
const Q3 = result(Q3_COLUMNS, [
  [`${DAY} 10:04:41`, `${DAY} 10:07:33`, DAY, PAIR, "P_YES+K_NO", "Will Chiang Wan-an win?", "template-read", 172, 2n, 1n, 14.76, 410, 250.1, 152.3,
   40.5, 4.1, 36.4, 15.2, "gap closed", false],
  [`${DAY} 12:00:00`, `${DAY} 12:01:00`, DAY, PAIR, "P_NO+K_YES", "Will Chiang Wan-an win?", "template-read", 60, 1n, 1n, 3.1, 90, 50, 40,
   12, 4.1, 7.9, 3.1, "gap closed", null],
]);
const Q7A_COLUMNS = ["fill_utc", "date", "pair_id", "kalshi_question", "rule_status", "maker_venue", "side", "kind", "price", "size", "quoted_edge_c",
                     "realized_edge_c", "profit", "capital", "annualized_pct", "markout_1s_c", "markout_10s_c", "markout_60s_c", "stale", "uncertain"];
const Q7A = result(Q7A_COLUMNS, [
  [`${DAY} 10:10:00`, DAY, PAIR, "Will Chiang Wan-an win?", "template-read", "kalshi", "yes", "touch", 0.66, 25, 1.5, 1.2, 0.3, 16.5, 12, -0.5, -1, -2,
   false, false],
  [`${DAY} 10:04:45`, DAY, PAIR, "Will Chiang Wan-an win?", "template-read", "poly", "no", "through", 0.33, 10, 1.1, 0.9, 0.09, 6.7, 9, 0, 0, 0,
   false, true],
]);
const TRADES = result(["venue", "ts_ms", "yes_price", "size", "taker"], [["kalshi", BigInt(at(10, 4, 10)), 0.66, 12, "yes"]],
                      ["Utf8", "Int64", "Float64", "Float64", "Utf8"]);

/** Which read or question a SQL text is (each has words the others lack). */
const KINDS = [["pairInfo", /\bfirst_day\b/], ["count", /count\(\*\) AS rows/], ["rows", /SELECT q\.ts_ms, q\.dur_ms, q\.covered/],
               ["minutePrices", /\bat_end AS\b/], ["trades", /FROM trades t\b/], ["stretches", /'hole'/], ["q02", /max_gap_pyes_kno_c/],
               ["q09", /incomplete_reason/], ["q07a", /FROM maker_fills_live/], ["q03", /FROM episodes e\b/]];
const kindOf = (sql) => KINDS.find(([, re]) => re.test(sql))?.[0] ?? assert.fail(`a SQL text the test does not know: ${sql.slice(0, 80)}`);

const DEFAULT_ANSWERS = { pairInfo: INFO, count: count(20_000), q09: q9([DAY]), q02: Q2, stretches: STRETCHES, rows: ROWS, minutePrices: PRICES,
                          q03: Q3, q07a: Q7A, trades: TRADES };

/** Answers held back until `open()`; afterwards everything answers at once. */
function makeGate() {
  let opened = false;
  const waiting = [];
  return { wait: () => (opened ? Promise.resolve() : new Promise((resolve) => waiting.push(resolve))),
           open() { opened = true; for (const resolve of waiting.splice(0)) resolve(); } };
}

/** An ECharts that records each chart's options and keeps its event handlers. */
function fakeECharts() {
  const charts = [];
  return {
    charts,
    init(host) {
      const chart = { host, options: [], handlers: {}, disposed: false, resized: 0,
                      setOption(option, how) { this.options.push({ option, how }); },
                      on(name, fn) { this.handlers[name] = fn; },
                      resize() { this.resized += 1; },
                      dispose() { this.disposed = true; } };
      charts.push(chart);
      return chart;
    },
  };
}

/** The explorer mounted on a fake frame at address `hash`, with a fake browser answering `answers` over the defaults. With a `gate`
 *  the answers wait for it (`hold(gate)` sets one for the reads after the mount); `honourStale` false makes the browser answer a
 *  run the page has left (the page must drop it). `manifest` replaces the empty data index; `load` is ECharts' import, given to
 *  js/charts.js `loadECharts` (instead of the fake `echarts`). */
async function mounted({ hash = `#explorer/${PAIR}?from=${DAY}&to=${DAY}`, answers = {}, gate = null, honourStale = true, echarts, manifest,
                         load } = {}) {
  globalThis.location = { hash };
  const calls = [];
  let held = gate;
  const browser = {
    async runWith(manifest, tables, from, to, sql, { stale } = {}) {
      const kind = kindOf(sql);
      calls.push({ kind, sql, tables, from, to, stale });
      if (held) await held.wait();
      if (honourStale && stale?.()) return undefined;
      return { ...DEFAULT_ANSWERS, ...answers }[kind];
    },
  };
  const navigations = [];
  const opened = [];
  const ctx = { manifest: manifest ?? { tables: {} }, library, dates: DATES, pairs: PAIRS, families: FAMILIES, familyOf: FAMILY_OF, browser,
                runner: new Runner(), fetch: () => assert.fail("the explorer never uses Athena"), mode: "explorer",
                navigate: (target, options) => navigations.push([target, options]), openInSql: (...args) => opened.push(args) };
  const fake = fakeECharts();
  const frame = fakeFrame();
  mountExplorer(frame.frame, ctx, load ? { load } : { echarts: echarts ?? fake });
  await flush();
  return { ...frame, ctx, calls, navigations, opened, fake, chart: () => fake.charts[0], kinds: () => calls.map((c) => c.kind),
           hold: (next) => { held = next; } };
}

const lastOption = (view) => view.chart().options.at(-1).option;
/** The setOption calls that sent series: the first draw's, and each zoom's that changed what is drawn (a settled zoom also sends
 *  the axes alone). */
const seriesOptions = (view) => view.chart().options.filter(({ option }) => option.series);
const seriesOf = (option, id) => option.series.find((s) => s.id === id) ?? assert.fail(`no series ${id}`);
const statusText = (view) => byCheck(view.main, "status").textContent;
const setValue = (control, value) => { control.value = value; control.dispatch("change"); };
const setChecked = (control, on) => { control.checked = on; control.dispatch("change"); };
/** Whether `node` and every element around it is shown. */
const shown = (node) => { for (let n = node; n; n = n.parent) if (n.hidden) return false; return true; };
/** The rows of the default answer with `change(row)` made to each (a copy). */
const rowsWith = (change) => ({ ...ROWS, rows: ROWS.rows.map((row) => change([...row])) });
/** The price and gap axes and the gap panel's title as the chart has them now: the last full option, with the changes of every
 *  setOption after it merged in by id. */
function axesNow(view) {
  const axes = new Map();
  const titles = new Map();
  for (const { option, how } of view.chart().options) {
    if (how?.notMerge) { axes.clear(); titles.clear(); }
    for (const axis of option.yAxis ?? []) axes.set(axis.id, { ...axes.get(axis.id), ...axis });
    for (const title of option.title ?? []) titles.set(title.id, { ...titles.get(title.id), ...title });
  }
  return { prices: axes.get("y-prices"), gaps: axes.get("y-gaps"), gapTitle: titles.get("t-gaps")?.text };
}
/** Fails unless the axis `axis` is in whole cents and holds every value of `values`, with less than 2¢ to spare either side. */
function assertFits(axis, values, what) {
  const [lo, hi] = [Math.min(...values), Math.max(...values)];
  assert.ok(Number.isInteger(axis.min) && Number.isInteger(axis.max), `${what}: ${axis.min} to ${axis.max} in whole cents`);
  assert.ok(axis.min <= lo && axis.min > lo - 2, `${what}: min ${axis.min} fits ${lo}`);
  assert.ok(axis.max >= hi && axis.max < hi + 2, `${what}: max ${axis.max} fits ${hi}`);
}
/** Catches the promise rejections nobody handles while `body` runs; fails if there were any. */
async function noUnhandledRejection(body) {
  const unhandled = [];
  const listen = (e) => unhandled.push(e);
  process.on("unhandledRejection", listen);
  try {
    await body();
    await flush();
  } finally {
    process.off("unhandledRejection", listen);
  }
  assert.deepEqual(unhandled, []);
}

// ---- the view ----------------------------------------------------------------------------------------------------------------

test("no pair: #main says to pick one on the left, the list is there, and nothing is read", async () => {
  const view = await mounted({ hash: "#explorer" });
  assert.match(view.main.textContent, /Pick a pair on the left/);
  assert.equal(view.calls.length, 0);
  assert.equal(view.fake.charts.length, 0);
  assert.equal(all(view.rail, (n) => n.tagName === "A").length, PAIRS.length);
});

test("the list: pairs by family with a search box; the pair on screen is marked and its family open; each links to its explorer", async () => {
  const view = await mounted();
  const search = byCheck(view.rail, "pair-search");
  assert.equal(search.placeholder, "Find a pair or family");
  const families = all(view.rail, (n) => n.tagName === "BUTTON" && n.classList.contains("xfam"));
  assert.deepEqual(families.map((b) => b.children.map((c) => c.textContent)),
                   [["▸ No family", "1"], ["▸ Oscars", "2"], ["▾ Taiwan mayors", "1"], ["▸ Time poy", "1"]]);   // the pair's family is open
  const current = all(view.rail, (n) => n.tagName === "A" && n.getAttribute("aria-current") === "page");
  assert.deepEqual(current.map((a) => a.textContent), [PAIR]);
  const oscar = withText(view.rail, "a", "KXOSCARPIC-27-ART")[0];
  assert.equal(oscar.href, explorerHash({ pair: "KXOSCARPIC-27-ART", from: DAY, to: DAY, ...SWITCHES, layers: LAYERS, view: null }));
  setValue(search, "acto");
  search.dispatch("input");
  assert.deepEqual(all(view.rail, (n) => n.tagName === "A" && shown(n)).map((a) => a.textContent), ["KXOSCARACTO-27-ANT"]);
});

test("the heading: the pair, both venues' questions, the family, the rule status and the rule note", async () => {
  const view = await mounted();
  const heading = byCheck(view.main, "heading").textContent;
  for (const part of [PAIR, "Kalshi", "Will Chiang Wan-an win the 2026 Taipei mayoral election?", "Polymarket",
                      "Will Chiang Wan-an win the next Taipei Mayor election?", "Taiwan mayors", "template-read", "Rule read for New Taipei."]) {
    assert.ok(heading.includes(part), part);
  }
});

test("the controls use the questions' words and defaults: the latest day, both directions, the switches off, Trades off", async () => {
  const view = await mounted({ hash: `#explorer/${PAIR}` });
  const labels = all(view.main, (n) => n.tagName === "LABEL").map((l) => l.textContent);
  for (const word of ["From", "To", "Direction", "Include suspect rows", "Include incomplete days", "Opportunities (Q3, 1k budget)",
                      "Maker fills (Q7a, pessimistic, 1000 ms)", "Trades"]) {
    assert.ok(labels.includes(word), `${word} in ${labels}`);
  }
  assert.deepEqual([byCheck(view.main, "from").value, byCheck(view.main, "to").value], [DATES[1], DATES[1]]);
  assert.deepEqual(byCheck(view.main, "direction").children.map((b) => [b.textContent, b.getAttribute("aria-pressed")]),
                   [["both", "true"], ["P_YES+K_NO", "false"], ["P_NO+K_YES", "false"]]);
  assert.deepEqual(["include_suspect", "include_incomplete", "layer-opportunities", "layer-fills", "layer-trades"].map((n) => byCheck(view.main, n).checked),
                   [false, false, true, true, false]);
});

test("Include suspect rows on: the suspect row's gap is drawn, still hatched, and the questions get the switch", async () => {
  const view = await mounted({ hash: `#explorer/${PAIR}?from=${DAY}&to=${DAY}&include_suspect=yes` });
  const option = lastOption(view);
  assert.deepEqual(seriesOf(option, "gap-P_YES+K_NO").data.slice(0, 2), [[at(10, 4), 2.6], [at(10, 4, 30), 3.6]]);
  assert.deepEqual(seriesOf(option, "hatch-1").data.map((d) => d[2]), [1, 0]);
  assert.match(view.calls.find((c) => c.kind === "q02").sql, /'yes' = 'yes' OR NOT/);
});

test("no rows in range: 'No recorded prices for this pair in these days', with the pair's first and last day in the pairs file", async () => {
  const view = await mounted({ answers: { count: count(0) } });
  const message = byCheck(view.main, "message");
  assert.match(message.textContent, /No recorded prices for this pair in these days/);
  assert.match(message.textContent, /2026-11-16/);
  assert.match(message.textContent, /2026-11-28/);
  assert.ok(!view.kinds().includes("q02") && !view.kinds().includes("rows"), "nothing more is read");
  assert.equal(view.fake.charts.length, 0);
});

test("an address of 8 days: the parts are dropped with a notice and the view opens on the defaults", async () => {
  const view = await mounted({ hash: `#explorer/${PAIR}?from=2026-11-20&to=2026-11-27` });
  assert.match(byCheck(view.main, "notice").textContent, /could not be used.*at most 7/);
  assert.equal(byCheck(view.main, "from").value, DATES[1]);
  assert.equal(byCheck(view.main, "to").value, DATES[1]);
  assert.equal(view.navigations[0][0], explorerHash({ pair: PAIR, from: DATES[1], to: DATES[1], ...SWITCHES, layers: LAYERS, view: null }));
});

test("8 days chosen in the controls: 'Choose fewer days' and no read is run", async () => {
  const view = await mounted();
  const before = view.calls.length;
  setValue(byCheck(view.main, "from"), "2026-11-21");
  byCheck(view.main, "draw").click();
  await flush();
  assert.match(byCheck(view.main, "message").textContent, /^Choose fewer days/);
  assert.equal(view.calls.length, before);
});

test("From after To in the controls: the library's message, and no read is run", async () => {
  const view = await mounted();
  const before = view.calls.length;
  setValue(byCheck(view.main, "from"), "2026-11-29");
  byCheck(view.main, "draw").click();
  await flush();
  assert.match(byCheck(view.main, "message").textContent, /From: 2026-11-29 is after To \(2026-11-28\)/);
  assert.equal(view.calls.length, before);
});

test("20,000 rows: every change is drawn, from the rows of the whole range, and the status line says so", async () => {
  const view = await mounted();
  assert.match(statusText(view), /every change is drawn/);
  assert.match(statusText(view), /20,000 rows/);
  const rows = view.calls.filter((c) => c.kind === "rows");
  assert.equal(rows.length, 1);
  assert.match(rows[0].sql, /ts_ms < 99999999999999\b/);                                    // the whole range, no window
  assert.ok(!view.kinds().includes("minutePrices"));
  assert.ok(view.kinds().includes("q02"), "Q2 draws the zoom strip");
  for (const c of view.calls) assert.equal(typeof c.stale, "function", `${c.kind} runs with the draw's stale check`);
});

test("60,000 rows over 3 days: one point a minute, from Q2 and the minute-end prices; an incomplete day is named", async () => {
  const days = ["2026-11-24", "2026-11-25", "2026-11-26"];
  const view = await mounted({ hash: `#explorer/${PAIR}?from=2026-11-24&to=2026-11-26`, answers: { count: count(60_000), q09: q9(days, ["2026-11-25"]) } });
  assert.match(statusText(view), /one point a minute/);
  assert.match(statusText(view), /2026-11-25/);
  assert.match(statusText(view), /Include incomplete days/);
  assert.ok(view.kinds().includes("minutePrices"));
  assert.ok(!view.kinds().includes("rows"));
});

test("the chart: three panels on one UTC time axis over the range, the zoom strip, and holes and suspect rows always hatched", async () => {
  const view = await mounted();
  assert.equal(view.fake.charts.length, 1);
  const { option, how } = view.chart().options[0];
  assert.deepEqual(how, { notMerge: true });
  assert.equal(option.useUTC, true);
  assert.equal(option.grid.length, 4);
  for (const axis of option.xAxis) {
    assert.equal(axis.type, "time");
    assert.deepEqual([axis.min, axis.max], [T0, T0 + 86_400_000]);
  }
  for (const zoom of option.dataZoom) assert.deepEqual(zoom.xAxisIndex, [0, 1, 2]);
  assert.deepEqual(option.dataZoom.map((z) => z.type).sort(), ["inside", "slider"]);
  for (const grid of [0, 1, 2]) {
    const hatching = seriesOf(option, `hatch-${grid}`);
    assert.deepEqual(hatching.data.map((d) => d.slice(0, 3)), [[at(10, 4, 30), at(10, 5), 1], [at(10, 5), at(10, 6), 0]]);   // 1: suspect, 0: hole
  }
  // the price lines break at the hole; the suspect row's gap is not drawn (Include suspect rows is off)
  assert.deepEqual(seriesOf(option, "kalshi-bid").data.slice(0, 3), [[at(10, 4), 66], [at(10, 5), 66], [at(10, 5), null]]);
  assert.deepEqual(seriesOf(option, "gap-P_YES+K_NO").data.slice(0, 3), [[at(10, 4), 2.6], [at(10, 4, 30), 2.6], [at(10, 4, 30), null]]);
  assert.ok(seriesOf(option, "strip-P_YES+K_NO").data.length > 0, "the strip draws Q2's largest gap per minute");
});

test("the readout under the cursor: the time, both venues' bid and ask, each direction's gap and size, and the price ages", async () => {
  const view = await mounted();
  const readout = lastOption(view).tooltip.formatter([{ axisValue: at(10, 4, 10) }]);
  const text = readout.textContent;
  for (const part of ["10:04:10", "Kalshi YES", "66.00 / 67.00¢", "Polymarket YES", "61.00 / 62.00¢", "Gap P_YES+K_NO", "+2.60¢", "size 380",
                      "Gap P_NO+K_YES", "−7.40¢", "Kalshi price age", "0.3 s", "Polymarket price age", "4.1 s"]) {
    assert.ok(text.includes(part), `${part} in ${text}`);
  }
  assert.match(lastOption(view).tooltip.formatter([{ axisValue: at(10, 5, 30) }]).textContent, /Not recorded/);
});

test("clicking opportunity 1: its Q3 row in the side panel, Open in Guided (Q3, the pair and its day), Open in SQL mode, and the 1k budget", async () => {
  const view = await mounted();
  assert.equal(view.panel.hidden, true);
  view.chart().handlers.click({ componentType: "series", seriesId: "opps-gaps", dataIndex: 0 });
  assert.equal(view.panel.hidden, false);
  const text = view.panel.textContent;
  for (const part of ["Opportunity 1 of 2", `${DAY} 10:04:41`, `${DAY} 10:07:33`, "P_YES+K_NO", "14.76", "410", "1k"]) assert.ok(text.includes(part), part);
  const q3 = library.queries.get("q03_opportunities");
  assert.equal(byCheck(view.panel, "open-guided").href, hashFor("q03_opportunities", { pair: PAIR, from: DAY, to: DAY }, resolveDefaults(q3, DATES[1], DATES[0])));
  byCheck(view.panel, "open-sql").click();
  assert.equal(view.opened.length, 1);
  assert.match(view.opened[0][0], /FROM episodes e\b/);
  assert.match(view.opened[0][0], /'KXTAIPEIMAYOR-26NOV28-CWAN'/);
  assert.deepEqual(view.opened[0][1], { from: DAY, to: DAY });
});

test("clicking a fill: its Q7a row, a link to Q7a in Guided, and Q7a's settings", async () => {
  const view = await mounted();
  const option = lastOption(view);
  const kalshi = seriesOf(option, "fills-kalshi");
  assert.equal(kalshi.data.length, 1);
  view.chart().handlers.click({ componentType: "series", seriesId: "fills-kalshi", dataIndex: 0 });
  const text = view.panel.textContent;
  for (const part of [`${DAY} 10:10:00`, "kalshi", "touch", "16.5", "pessimistic", "1000 ms"]) assert.ok(text.includes(part), part);
  const q7a = library.queries.get("q07a_maker_fills");
  assert.equal(byCheck(view.panel, "open-guided").href, hashFor("q07a_maker_fills", { pair: PAIR, from: DAY, to: DAY }, resolveDefaults(q7a, DATES[1], DATES[0])));
});

test("an opportunity or a fill inside a suspect stretch is still drawn, with a mark, and the panel says why", async () => {
  const view = await mounted();
  const option = lastOption(view);
  const opps = seriesOf(option, "opps-gaps").data;
  assert.equal(opps.length, 2);
  assert.deepEqual(opps.map((d) => d[3]), [1, 0]);                                   // the first overlaps the suspect stretch 10:04:30-10:05
  const poly = seriesOf(option, "fills-poly").data;
  assert.equal(poly.length, 1);
  assert.ok(poly[0].itemStyle?.borderWidth > 0, "the fill at 10:04:45 is marked");
  assert.equal(seriesOf(option, "fills-kalshi").data[0].itemStyle, undefined);
  view.chart().handlers.click({ componentType: "series", seriesId: "opps-prices", dataIndex: 0 });
  assert.match(view.panel.textContent, /suspect stretch/);
  view.chart().handlers.click({ componentType: "series", seriesId: "opps-gaps", dataIndex: 1 });
  assert.doesNotMatch(view.panel.textContent, /suspect stretch/);
});

test("a second Draw while the first's reads are pending: only the second's options reach setOption", async () => {
  const gate = makeGate();
  const view = await mounted({ gate, honourStale: false });
  assert.deepEqual(view.kinds(), ["pairInfo"]);                                       // the first Draw waits for its first read
  withText(byCheck(view.main, "direction"), "button", "P_YES+K_NO")[0].click();
  byCheck(view.main, "draw").click();
  await flush();
  gate.open();
  await flush(10);
  assert.equal(view.fake.charts.length, 1);
  assert.equal(view.chart().options.length, 1);
  const option = view.chart().options[0].option;
  assert.ok(seriesOf(option, "gap-P_YES+K_NO").data.length > 0);
  assert.deepEqual(seriesOf(option, "gap-P_NO+K_YES").data, []);                      // the second Draw's direction
  assert.equal(view.kinds().filter((k) => k === "count").length, 1, "the first Draw read nothing after it was replaced");
});

test("changing a control updates the address with explorerHash, without a new history entry", async () => {
  const view = await mounted();
  const state = { pair: PAIR, from: DAY, to: DAY, ...SWITCHES, layers: { ...LAYERS }, view: null };
  assert.deepEqual(view.navigations.at(-1), [explorerHash(state), { replace: true }]);
  withText(byCheck(view.main, "direction"), "button", "P_NO+K_YES")[0].click();
  state.direction = "P_NO+K_YES";
  assert.deepEqual(view.navigations.at(-1), [explorerHash(state), { replace: true }]);
  setChecked(byCheck(view.main, "layer-trades"), true);
  state.layers.trades = true;
  assert.deepEqual(view.navigations.at(-1), [explorerHash(state), { replace: true }]);
  setChecked(byCheck(view.main, "include_suspect"), true);
  state.include_suspect = "yes";
  assert.deepEqual(view.navigations.at(-1), [explorerHash(state), { replace: true }]);
  setValue(byCheck(view.main, "from"), "2026-11-27");
  state.from = "2026-11-27";
  assert.deepEqual(view.navigations.at(-1), [explorerHash(state), { replace: true }]);
  assert.match(statusText(view), /Draw again/);
});

test("the Trades layer draws each trade at the venue's time, and the legend says which clock each layer uses", async () => {
  const view = await mounted({ hash: `#explorer/${PAIR}?from=${DAY}&to=${DAY}&layers=opportunities,fills,trades` });
  assert.ok(view.kinds().includes("trades"));
  assert.deepEqual(seriesOf(lastOption(view), "trades-kalshi").data.map((d) => d.value.slice(0, 2)), [[at(10, 4, 10), 66]]);
  const legend = byCheck(view.main, "legend").textContent;
  assert.match(legend, /receive time/);
  assert.match(legend, /venue's own time/);
  assert.match(legend, /pessimistic, 1000 ms/);
  assert.match(legend, /Not recorded/);
  assert.match(legend, /Suspect/);
});

test("a failed ECharts load says so in #main", async () => {
  const failed = Promise.reject(new Error("ECharts could not be loaded: offline"));
  const view = await mounted({ echarts: failed });
  assert.match(byCheck(view.main, "message").textContent, /ECharts could not be loaded: offline/);
  assert.match(byCheck(view.main, "message").textContent, /Guided and SQL/);
});

test("zooming to 2 hours or less on a minute view reads every row of the window, keeps the window in the address, and says so", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const view = await mounted({ hash: `#explorer/${PAIR}?from=2026-11-24&to=2026-11-26`, answers: { count: count(60_000), q09: q9(["2026-11-24", "2026-11-25", "2026-11-26"]) } });
  assert.match(statusText(view), /one point a minute/);
  const start = Date.UTC(2026, 10, 24);
  const span = 3 * 86_400_000;
  view.chart().handlers.datazoom({ batch: [{ start: 50, end: 51 }] });               // 43 minutes
  t.mock.timers.tick(SETTLE_MS);
  await flush();
  const rows = view.calls.filter((c) => c.kind === "rows");
  assert.equal(rows.length, 1);
  const window = /ts_ms < (\d+) AND q\.ts_ms \+ q\.dur_ms > (\d+)/.exec(rows[0].sql);
  const [endMs, startMs] = [Number(window[1]), Number(window[2])];
  assert.ok(startMs <= start + 0.5 * span && endMs >= start + 0.51 * span && endMs - startMs <= 3 * DETAIL_WINDOW_MS, "the window, padded");
  assert.match(statusText(view), /every change is drawn/);
  const drawn = seriesOptions(view);
  assert.equal(drawn.length, 2);
  assert.notDeepEqual(drawn[1].how, { notMerge: true });                              // the zoom stays where it is
  const viewPart = /view=(\d+)-(\d+)/.exec(view.navigations.at(-1)[0]);
  assert.ok(viewPart, "the window is in the address");
  assert.equal(Number(viewPart[1]), Math.round(start + 0.5 * span));
});

/** A 3-day range drawn one point a minute, zoomed in to 43 minutes with that window's rows held back, then zoomed to `out`
 *  ({start, end} in % of the range) before they arrive. */
async function zoomOutBeforeTheRowsArrive(t, out) {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const days = ["2026-11-24", "2026-11-25", "2026-11-26"];
  const view = await mounted({ hash: `#explorer/${PAIR}?from=2026-11-24&to=2026-11-26`, answers: { count: count(60_000), q09: q9(days) },
                               honourStale: false });
  const gate = makeGate();
  view.hold(gate);
  view.chart().handlers.datazoom({ batch: [{ start: 50, end: 51 }] });
  t.mock.timers.tick(SETTLE_MS);
  await flush();
  assert.equal(view.calls.filter((c) => c.kind === "rows").length, 1, "the window's rows are on their way");
  view.chart().handlers.datazoom(out);
  t.mock.timers.tick(SETTLE_MS);
  await flush();
  gate.open();
  await flush();
  return view;
}

test("zooming out past 2 hours before a window's rows arrive: they are dropped, and the minute view stays", async (t) => {
  const view = await zoomOutBeforeTheRowsArrive(t, { batch: [{ start: 0, end: 50 }] });           // 36 hours
  assert.equal(seriesOptions(view).length, 1, "no series sent again: the window's detail never reaches the chart");
  assert.match(statusText(view), /one point a minute/);
  assert.doesNotMatch(statusText(view), /Reading every change/);
  assert.match(view.navigations.at(-1)[0], /view=\d+-\d+/);
});

test("zooming back to the whole range before a window's rows arrive: they are dropped, and the address has no window", async (t) => {
  const view = await zoomOutBeforeTheRowsArrive(t, { start: 0, end: 100 });
  assert.equal(seriesOptions(view).length, 1, "no series sent again: the window's detail never reaches the chart");
  assert.match(statusText(view), /one point a minute/);
  assert.doesNotMatch(view.navigations.at(-1)[0], /view=/);
});

test("a window zoomed on a dimmed chart before Draw draws other days: the Draw leaves it out, draws the new days whole, and the address follows", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const days = ["2026-11-24", "2026-11-25", "2026-11-26"];
  const view = await mounted({ hash: `#explorer/${PAIR}?from=2026-11-24&to=2026-11-26`, answers: { count: count(60_000), q09: q9(days) } });
  setValue(byCheck(view.main, "from"), "2026-11-20");
  setValue(byCheck(view.main, "to"), "2026-11-22");
  view.chart().handlers.datazoom({ batch: [{ start: 50, end: 51 }] });               // 2026-11-25 12:00-12:43, on the dimmed chart
  t.mock.timers.tick(SETTLE_MS);
  await flush();
  const before = view.calls.length;
  byCheck(view.main, "draw").click();
  await flush(10);
  assert.ok(!view.calls.slice(before).some((c) => c.kind === "rows"), "no window read: the three new days are drawn one point a minute");
  const option = lastOption(view);
  assert.deepEqual([option.xAxis[0].min, option.xAxis[0].max], [Date.UTC(2026, 10, 20), Date.UTC(2026, 10, 23)]);
  for (const zoom of option.dataZoom) assert.deepEqual([zoom.start, zoom.end, zoom.startValue, zoom.endValue], [0, 100, undefined, undefined]);
  assert.match(statusText(view), /^2026-11-20 to 2026-11-22: one point a minute/);
  assert.doesNotMatch(view.navigations.at(-1)[0], /view=/);
});

test("a zoom while a newer Draw is on its way: the Draw draws what it read, and the address follows the chart, not the zoom", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const days = ["2026-11-24", "2026-11-25", "2026-11-26"];
  const view = await mounted({ hash: `#explorer/${PAIR}?from=2026-11-24&to=2026-11-26`, answers: { count: count(60_000), q09: q9(days) } });
  const gate = makeGate();
  view.hold(gate);
  byCheck(view.main, "draw").click();
  await flush();
  view.chart().handlers.datazoom({ batch: [{ start: 50, end: 51 }] });
  t.mock.timers.tick(SETTLE_MS);
  await flush();
  assert.match(view.navigations.at(-1)[0], /view=\d+-\d+/, "the zoom went into the address");
  gate.open();
  await flush(10);
  for (const zoom of lastOption(view).dataZoom) assert.deepEqual([zoom.start, zoom.end], [0, 100]);
  assert.match(statusText(view), /one point a minute/);
  assert.doesNotMatch(view.navigations.at(-1)[0], /view=/);
});

test("from Q1's longer range: the status line says what Q1 asked and that its last 7 days are shown; other days or pairs say nothing of it", async () => {
  const view = await mounted({ hash: `#explorer/${PAIR}?from=2026-11-26&to=2026-12-02&asked=2026-11-16..2026-12-02` });
  assert.match(statusText(view), /Q1 asked for 2026-11-16 to 2026-12-02: the explorer shows its last 7 days\./);
  assert.match(view.navigations.at(-1)[0], /&asked=2026-11-16\.\.2026-12-02$/, "kept in the address");
  assert.doesNotMatch(withText(view.rail, "a", "KXOSCARPIC-27-ART")[0].href, /asked=/);
  setValue(byCheck(view.main, "from"), "2026-11-28");
  assert.doesNotMatch(view.navigations.at(-1)[0], /asked=/);
  byCheck(view.main, "draw").click();
  await flush(10);
  assert.match(statusText(view), /^2026-11-28 to 2026-12-02: every change is drawn/);
  assert.doesNotMatch(statusText(view), /Q1 asked/);
});

test("a Draw that fails before it reads anything says why in #main, on the first Draw and on a later one, with no unhandled rejection", async () => {
  await noUnhandledRejection(async () => {
    const manifest = { get tables() { throw new Error("the data index is broken"); } };
    const view = await mounted({ manifest });
    assert.match(byCheck(view.main, "message").textContent, /the data index is broken/);
    byCheck(view.main, "message").textContent = "";
    byCheck(view.main, "draw").click();
    await flush();
    assert.match(byCheck(view.main, "message").textContent, /the data index is broken/);
    assert.equal(view.calls.length, 0);
  });
});

test("the price and gap axes fit the points in view, in whole cents: the whole range, a settled zoom, and the first draw of a zoomed address", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const view = await mounted();
  assertFits(axesNow(view).prices, [66, 65, 67, 66, 61, 60, 62, 62, 63], "prices, the whole day");    // the suspect row's prices are drawn
  assertFits(axesNow(view).gaps, [2.6, 1.2, -7.4, -6], "gaps, the whole day");                     // its gaps are not
  view.chart().handlers.datazoom({ batch: [{ startValue: at(10, 6), endValue: at(10, 16) }] });
  assert.equal(view.chart().options.length, 1, "nothing changes before the zoom settles");
  t.mock.timers.tick(SETTLE_MS);
  await flush();
  assertFits(axesNow(view).prices, [65, 66, 62, 63], "prices, 10:06 to 10:16");
  assertFits(axesNow(view).gaps, [1.2, -6], "gaps, 10:06 to 10:16");
  const zoomed = await mounted({ hash: `#explorer/${PAIR}?from=${DAY}&to=${DAY}&view=${at(10, 6)}-${at(10, 16)}` });
  assertFits(axesNow(zoomed).prices, [65, 66, 62, 63], "prices, a zoomed address");
  assertFits(axesNow(zoomed).gaps, [1.2, -6], "gaps, a zoomed address");
  const near = await mounted({ hash: `#explorer/${PAIR}?from=${DAY}&to=${DAY}&view=${at(10, 6)}-${at(10, 7)}`,
                               answers: { rows: rowsWith((row) => (row[0] === BigInt(at(10, 6)) ? [...row.slice(0, 8), 0.2, 0.1, ...row.slice(10)] : row)) } });
  assert.ok(axesNow(near).gaps.min <= -1 && axesNow(near).gaps.max >= 1, "zero stays in view on the gap panel");
});

test("the gap panel stops at −20¢, and its title says so only when lower gaps in view are cut off", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const plain = await mounted();
  assert.equal(axesNow(plain).gapTitle, "Gap after fees (¢)");
  const low = rowsWith((row) => (row[0] === BigInt(at(10, 4)) ? [...row.slice(0, 9), -35, ...row.slice(10)] : row));   // P_NO+K_YES at −35¢
  const view = await mounted({ answers: { rows: low } });
  assert.equal(axesNow(view).gapTitle, "Gap after fees (¢) · below −20¢ not shown");
  assert.equal(axesNow(view).gaps.min, -20);
  view.chart().handlers.datazoom({ batch: [{ startValue: at(10, 6), endValue: at(10, 16) }] });
  t.mock.timers.tick(SETTLE_MS);
  await flush();
  assert.equal(axesNow(view).gapTitle, "Gap after fees (¢)");
  assert.ok(axesNow(view).gaps.min > -20);
  const exactly = await mounted({ answers: { rows: rowsWith((row) => (row[0] === BigInt(at(10, 4)) ? [...row.slice(0, 9), -20, ...row.slice(10)] : row)) } });
  assert.equal(axesNow(exactly).gapTitle, "Gap after fees (¢)", "−20¢ itself is shown");
});

test("the gap panel's zero line is drawn whatever the direction", async () => {
  for (const direction of ["both", "P_YES+K_NO", "P_NO+K_YES"]) {
    const view = await mounted({ hash: explorerHash({ pair: PAIR, from: DAY, to: DAY, ...SWITCHES, direction, layers: LAYERS, view: null }) });
    const option = lastOption(view);
    const zero = seriesOf(option, "gap-zero");
    assert.deepEqual([zero.xAxisIndex, zero.yAxisIndex], [1, 1], direction);
    assert.deepEqual(zero.data, [[T0, 0], [T0 + 86_400_000, 0]], direction);
    for (const id of ["gap-P_YES+K_NO", "gap-P_NO+K_YES"]) assert.equal(seriesOf(option, id).markLine, undefined, `${direction}: not on ${id}`);
  }
});

test("at phone width or on a touch screen a swipe over the panels scrolls the page (the inside zoom neither pans nor holds it); the strip still zooms", async () => {
  const media = globalThis.matchMedia;
  const queries = [];
  try {
    globalThis.matchMedia = (query) => { queries.push(query); return { matches: true }; };
    const phone = await mounted();
    const zooms = (view) => Object.fromEntries(lastOption(view).dataZoom.map((z) => [z.type, z]));
    assert.deepEqual(queries, ["(max-width: 800px), (pointer: coarse)"]);
    assert.equal(zooms(phone).inside.moveOnMouseMove, false);
    assert.equal(zooms(phone).inside.preventDefaultMouseMove, false);
    assert.ok(!("disabled" in zooms(phone).inside) && !("disabled" in zooms(phone).slider), "both still zoom");
    globalThis.matchMedia = () => ({ matches: false });
    const desk = await mounted();
    assert.equal(zooms(desk).inside.moveOnMouseMove, true);
    assert.equal(zooms(desk).inside.preventDefaultMouseMove, true);
  } finally {
    globalThis.matchMedia = media;
  }
});

test("a failed ECharts load is tried again on the next Draw (the first Draw tries again after the load started on opening failed)", async () => {
  let attempts = 0;
  const fake = fakeECharts();
  const load = async () => {
    attempts += 1;
    if (attempts <= 2) throw new Error("offline");
    return fake;
  };
  const view = await mounted({ load });
  assert.equal(attempts, 2, "the load on opening, then the first Draw's");
  assert.match(byCheck(view.main, "message").textContent, /ECharts could not be loaded: offline/);
  byCheck(view.main, "draw").click();
  await flush(10);
  assert.equal(attempts, 3);
  assert.equal(fake.charts.length, 1);
  assert.equal(byCheck(view.main, "message").hidden, true);
  assert.match(statusText(view), /every change is drawn/);
});
