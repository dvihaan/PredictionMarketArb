// Tests for js/report.js (the daily report), mounted on a small fake DOM (test/fakedom.mjs) with a fake browser that answers each
// question for the days its SQL names, and a fake ECharts that records what it is given.
//     node --test infra/site/test/
// The questions are the real files of research/queries/; their numbers here are made up.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { questionNumber } from "../js/details.js";
import { Runner } from "../js/engines.js";
import { hashFor } from "../js/guided.js";
import { parse } from "../js/library.js";
import { LEFT_OUT, SECTIONS, shiftDay } from "../js/report-data.js";
import { mountReport } from "../js/report.js";
import { all, byCheck, fakeFrame, flush, withText } from "./fakedom.mjs";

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
const DAYS = [];
for (let d = DATES[0]; d <= DATES[1]; d = shiftDay(d, 1)) DAYS.push(d);
const INCOMPLETE = new Map([["2026-11-18", "the recorder was down for 3 hours"], ["2026-12-02", "the day is still being recorded"]]);
const PAIRS = ["A", "B"];

// ---- the fake data -------------------------------------------------------------------------------------------------------------

const result = (columns, rows, types = columns.map(() => "Utf8")) => ({ columns, types, rows, engine: "browser", ms: 5, scannedBytes: null, capped: null, download: null });
/** A DECIMAL as DuckDB-WASM gives it: an Arrow object whose text is its unscaled digits. */
const dec = (text) => ({ toString: () => text.replace(".", "").replace(/^(-?)0+(?=\d)/, "$1") });
const dom = (day) => Number(day.slice(8));
/** How many opportunities the fake Q3 has on a day, and their profits (the largest is not the first). */
const oppCount = (day) => (dom(day) % 3) + 1;
const PROFITS = ["2.25", "9.50", "4.00"];
const ACTIONABLE = [true, null, false];

const Q9_COLUMNS = ["date", "venue", "markets", "feed_up_hours", "disconnects", "restarts", "suspect_pct", "suspect_top_pct", "repairs", "trades",
                    "untimed_pct", "complete", "incomplete_reason"];
const Q9_TYPES = ["Utf8", "Utf8", "Int64", "Decimal[18e+2]", "Int64", "Int64", "Decimal[18e+1]", "Decimal[18e+1]", "Int64", "Int64", "Decimal[18e+1]",
                  "Bool", "Utf8"];
const Q3_COLUMNS = ["start_utc", "end_utc", "date", "pair_id", "direction", "kalshi_question", "rule_status", "duration_s", "episodes", "days", "profit",
                    "size", "actionable"];
const Q3_TYPES = ["Utf8", "Utf8", "Utf8", "Utf8", "Utf8", "Utf8", "Utf8", "Decimal[18e+1]", "Int64", "Int64", "Decimal[18e+2]", "Decimal[18e+0]", "Bool"];
const Q7B_COLUMNS = ["pair_id", "maker_venue", "kalshi_question", "rule_status", "fills", "contracts", "profit"];
const Q7B_TYPES = ["Utf8", "Utf8", "Utf8", "Utf8", "Int64", "Decimal[18e+2]", "Decimal[18e+2]"];
const Q1_COLUMNS = ["pair_id", "kalshi_question", "family", "rule_status", "hours_covered", "positive_pct", "tradable_pct", "max_gap_c", "typical_size",
                    "suspect_pct"];
const Q1_TYPES = ["Utf8", "Utf8", "Utf8", "Utf8", "Decimal[18e+2]", "Decimal[18e+1]", "Decimal[18e+1]", "Decimal[18e+2]", "Decimal[18e+0]", "Decimal[18e+1]"];
const FEE_COLUMNS = ["date", "pair_id", "kalshi_fee_rate", "kalshi_maker_fee_rate", "poly_fee_rate", "poly_maker_fee_rate"];

const RANGE = /BETWEEN '([0-9]{4}-[0-9]{2}-[0-9]{2})' AND '([0-9]{4}-[0-9]{2}-[0-9]{2})'/;
/** Which question or read a SQL text is (each has words the others lack; Q4 reads episodes too, so it comes before Q3). */
const KINDS = [["fees", /kalshi_maker_fee_rate/], ["q09", /incomplete_reason/], ["q04", /still_50ms_pct/], ["q01", /tradable_pct/],
               ["q07b", /markout_0s_c/], ["q07c", /FROM maker_fills_baseline/], ["q03", /FROM episodes e\b/]];
const kindOf = (sql) => KINDS.find(([, re]) => re.test(sql))?.[0] ?? assert.fail(`a SQL text the test does not know: ${sql.slice(0, 80)}`);

/** The fake answer to `sql`: a question leaves out the days flagged incomplete (`incomplete`, a Map of day to Q9's reason) unless
 *  its include_incomplete is yes, as the questions do (Q9 always shows them). */
function answer(kind, sql, incomplete = INCOMPLETE) {
  const [, from, to] = RANGE.exec(sql) ?? [null, DATES[0], DATES[1]];
  const days = DAYS.filter((d) => from <= d && d <= to);
  const kept = days.filter((d) => /'yes' = 'yes' OR/.test(sql) || !incomplete.has(d));
  switch (kind) {
    case "q09":
      return result(Q9_COLUMNS, days.flatMap((d) => ["kalshi", "poly"].map((venue) => {
        const bad = incomplete.has(d) && venue === "kalshi";
        return [d, venue, 50n, dec(venue === "poly" ? "23.60" : bad ? "21.00" : "24.00"), 0n, 0n, dec("0.1"), dec("0.0"), 0n, 100n, dec("0.0"), !bad,
                bad ? incomplete.get(d) : null];
      })), Q9_TYPES);
    case "q03":
      return result(Q3_COLUMNS, kept.flatMap((d) => Array.from({ length: oppCount(d) }, (_, i) =>
        [`${d} 1${i}:00:00`, `${d} 1${i}:00:30`, d, i === 1 ? "B" : "A", "P_YES+K_NO", "Will it?", "read-close", dec("30.0"), 1n, 1n, dec(PROFITS[i]),
         dec("100"), ACTIONABLE[i]])), Q3_TYPES);
    case "q07b":
      return result(Q7B_COLUMNS, kept.flatMap((d) => [["A", "kalshi", "Will A?", "read-close", 2n, dec("20.00"), dec("1.10")],
                                                      ["B", "poly", "Will B?", "read-close", 3n, dec("30.00"), dec(`${dom(d)}.05`)]]), Q7B_TYPES);
    case "q04":
      return result(["pair_id", "kalshi_question", "rule_status", "opportunities"], kept.map(() => ["A", "Will A?", "read-close", 2n]),
                    ["Utf8", "Utf8", "Utf8", "Int64"]);
    case "q01":
      return result(Q1_COLUMNS, kept.length === 0 ? [] : [["A", "Will A?", "oscars", "read-close", dec("24.00"), dec("3.1"), dec("1.0"), dec("1.20"), dec("100"), dec("0.0")],
                                                          ["B", "Will B?", "oscars", "read-close", dec("24.00"), dec("1.4"), dec("0.5"), dec("4.10"), dec("50"), dec("0.0")]], Q1_TYPES);
    case "q07c":
      return result(["pair_id", "model", "maker_venue", "fills", "profit"], kept.map(() => ["A", "queue", "kalshi", 1n, dec("0.50")]),
                    ["Utf8", "Utf8", "Utf8", "Int64", "Decimal[18e+2]"]);
    case "fees":
      return result(FEE_COLUMNS, DAYS.flatMap((d) => [[d, "A", 0.07, 0, d >= "2026-11-21" ? 0.02 : 0, 0], [d, "B", 0.07, 0, 0, 0]]),
                    ["Utf8", "Utf8", "Float64", "Float64", "Float64", "Float64"]);
    default:
      return assert.fail(kind);
  }
}

/** Holds back the answers to the runs `holds(call)` names: `release(pick)` lets through those held that `pick(call, i)` names (`i`
 *  their order), `open()` all of them and every later one. */
function makeGate(holds) {
  let opened = false;
  let waiting = [];
  return {
    wait: (call) => (opened || !holds(call) ? Promise.resolve() : new Promise((resolve) => waiting.push({ call, resolve }))),
    release(pick) {
      const go = waiting.filter((w, i) => pick(w.call, i));
      waiting = waiting.filter((w) => !go.includes(w));
      for (const w of go) w.resolve();
    },
    open() { opened = true; for (const w of waiting.splice(0)) w.resolve(); },
  };
}
const holdKinds = (...kinds) => (call) => kinds.includes(call.kind);

/** An ECharts that records each chart's options and keeps its event handlers. */
function fakeECharts() {
  const charts = [];
  return {
    charts,
    init(host) {
      const chart = { host, options: [], handlers: {}, disposed: false,
                      setOption(option, how) { this.options.push({ option, how }); },
                      on(name, fn) { this.handlers[name] = fn; },
                      resize() {},
                      dispose() { this.disposed = true; } };
      charts.push(chart);
      return chart;
    },
  };
}

/** The report mounted on a fake frame at address `hash`. `fail` maps a kind to the error its run throws; with a `gate` its kinds
 *  wait for it; `honourStale` false makes the browser answer a run the page has left (the page must drop it); `incomplete` replaces
 *  the days Q9 flags incomplete; `load` is ECharts' import, given to js/charts.js `loadECharts` (instead of the fake `echarts`). */
async function mounted({ hash = "#report/2026-11-29", fail = {}, gate = null, honourStale = true, echarts, incomplete = INCOMPLETE, load } = {}) {
  globalThis.location = { hash };
  const calls = [];
  const browser = {
    async runWith(manifest, tables, from, to, sql, { stale } = {}) {
      const kind = kindOf(sql);
      const range = RANGE.exec(sql)?.slice(1) ?? null;
      const call = { kind, sql, range, stale };
      calls.push(call);
      if (gate) await gate.wait(call);
      if (honourStale && stale?.()) return undefined;
      if (fail[kind]) throw fail[kind];
      return answer(kind, sql, incomplete);
    },
  };
  const navigations = [];
  const ctx = { manifest: { tables: {} }, library, dates: DATES, pairs: PAIRS, families: ["oscars"], familyOf: new Map(), browser,
                runner: new Runner(), fetch: () => assert.fail("one day runs in the browser"), mode: "report",
                navigate: (target, options) => navigations.push([target, options]) };
  const fake = fakeECharts();
  const frame = fakeFrame();
  const mount = () => mountReport(frame.frame, ctx, load ? { load } : { echarts: echarts ?? fake });
  mount();
  await flush(10);
  return {
    ...frame, ctx, calls, navigations, fake,
    /** What js/app.js does when the address changes to another report: a new token, the areas emptied, the report mounted. */
    async go(next) {
      globalThis.location = { hash: next };
      ctx.runner.next();
      for (const area of [frame.rail, frame.main, frame.panel]) area.replaceChildren();
      mount();
      await flush(10);
    },
  };
}

const sections = (view) => all(view.main, (n) => n.tagName === "SECTION" && (n.attributes["data-check"] ?? "").startsWith("section-"));
const section = (view, qid) => byCheck(view.main, `section-${qid}`);
const tile = (view, name) => byCheck(view.main, `tile-${name}`);
const tileValue = (view, name) => tile(view, name).querySelector(".v").textContent;
/** The text of each row of a section's table, cell by cell (the link column too). */
const tableRows = (node) => all(node, (n) => n.tagName === "TBODY").flatMap((b) => b.children.map((tr) => tr.children.map((td) => td.textContent)));
const barsOf = (chart) => chart.options.at(-1).option.series.find((s) => s.type === "bar");
const marksOf = (chart) => chart.options.at(-1).option.series.find((s) => s.type === "custom");
/** The ranges of Q9's runs over several days (the report's own, to know which days are complete; not its section's, for the day). */
const statusRuns = (view) => view.calls.filter((c) => c.kind === "q09" && c.range[0] !== c.range[1]).map((c) => c.range);

// ---- the view ----------------------------------------------------------------------------------------------------------------

test("no day in the address: the latest complete day, kept in the address; a line says the newer day is incomplete and links to it", async () => {
  const view = await mounted({ hash: "#report" });
  assert.deepEqual(view.navigations.find(([, options]) => options?.replace), ["#report/2026-12-01", { replace: true }]);
  assert.equal(byCheck(view.main, "day").value, "2026-12-01");
  const newer = byCheck(view.main, "newer-incomplete");
  assert.match(newer.textContent, /2026-12-02/);
  assert.match(newer.textContent, /the day is still being recorded/);
  assert.equal(newer.querySelector("a").href, "#report/2026-12-02");
  // Q9 over the last 14 days finds the day, then over the 13 days before it as well, for its strip
  assert.deepEqual(statusRuns(view), [["2026-11-19", "2026-12-02"], ["2026-11-18", "2026-12-02"]]);
});

test("a day in the address: Q9 runs once, from 13 days before the day (never before the first day) to the last day", async () => {
  assert.deepEqual(statusRuns(await mounted({ hash: "#report/2026-12-01" })), [["2026-11-18", "2026-12-02"]]);
  assert.deepEqual(statusRuns(await mounted({ hash: "#report/2026-11-20" })), [["2026-11-16", "2026-12-02"]]);
});

test("no complete day in the last 14: Q9 over every day finds the latest complete one, and is not run again for its strip", async () => {
  const incomplete = new Map(DAYS.filter((d) => d >= "2026-11-19").map((d) => [d, "the recorder was down"]));
  const view = await mounted({ hash: "#report", incomplete });
  assert.deepEqual(statusRuns(view), [["2026-11-19", "2026-12-02"], ["2026-11-16", "2026-12-02"]]);
  assert.equal(byCheck(view.main, "day").value, "2026-11-18");
  assert.equal(byCheck(view.main, "newer-incomplete").querySelector("a").href, "#report/2026-12-02");
  assert.deepEqual(barsOf(view.fake.charts[3]).data.slice(11).map((b) => b.value), [23.6, 23.6, 23.6],
                   "the strip's feed hours (2026-11-16 to 2026-11-18) come from Q9 over its days");
});

test("the six sections in order, each with its title, its asks line, its engine line, Open in Guided and its results", async () => {
  const day = "2026-11-29";
  const view = await mounted();
  assert.deepEqual(sections(view).map((s) => s.attributes["data-check"]), SECTIONS.map((s) => `section-${s.qid}`));
  const titles = ["Data quality · Q9", "Opportunities · Q3", "Survival · Q4", "Gap overview · Q1", "Maker results · Q7b", "Baseline models · Q7c"];
  for (const [i, { qid }] of SECTIONS.entries()) {
    const node = section(view, qid);
    const query = library.queries.get(qid);
    assert.equal(node.querySelector("h3").textContent, titles[i]);
    assert.equal(titles[i], `${query.meta.short} · ${questionNumber(query.title)}`);
    assert.ok(node.textContent.includes(query.meta.asks), `${qid}'s asks line`);
    assert.match(node.querySelector(".engine").textContent, /Your browser/);
    assert.equal(byCheck(node, "open-guided").href, hashFor(qid, { from: day, to: day }));
    assert.ok(byCheck(node, "results-count"), `${qid} has its results`);
  }
  for (const kind of ["q04", "q01", "q07c"]) {
    assert.deepEqual(view.calls.filter((c) => c.kind === kind).map((c) => c.range), [[day, day]], `${kind} runs for the day only`);
  }
});

test("Q3's rows start sorted by profit, largest first, and carry Explore ▸; Q1's too, by max_gap_c; Q9's have none", async () => {
  const view = await mounted();
  const q3 = section(view, "q03_opportunities");
  const rows = tableRows(q3);
  const profit = Q3_COLUMNS.indexOf("profit");
  assert.deepEqual(rows.map((r) => r[profit]), ["9.50", "4.00", "2.25"]);
  const links = all(q3, (n) => n.attributes["data-check"] === "row-link");
  assert.equal(links.length, 3);
  for (const a of links) {
    assert.equal(a.textContent, "Explore ▸");
    assert.match(a.href, /^#explorer\/[AB]\?from=2026-11-29&to=2026-11-29&direction=P_YES%2BK_NO&view=\d+-\d+$/);
  }
  const q1 = section(view, "q01_gap_overview");
  assert.deepEqual(tableRows(q1).map((r) => r[0]), ["B", "A"]);
  assert.deepEqual(all(q1, (n) => n.attributes["data-check"] === "row-link").map((a) => a.href),
                   ["#explorer/B?from=2026-11-29&to=2026-11-29", "#explorer/A?from=2026-11-29&to=2026-11-29"]);
  assert.equal(all(section(view, "q09_data_quality"), (n) => n.attributes["data-check"] === "row-link").length, 0);
});

test("the four tiles are taken from the sections: Q3's rows and actionable, its largest profit, Q7b's profit and fills, Q9's hours", async () => {
  const view = await mounted();
  assert.equal(tileValue(view, "opportunities"), "3");
  assert.match(tile(view, "opportunities").textContent, /actionable: 1\b/);
  assert.equal(tileValue(view, "profit"), "$9.50");
  assert.equal(tileValue(view, "maker"), "$30.15");                                    // 1.10 + 29.05
  assert.match(tile(view, "maker").textContent, /fills: 5\b/);
  assert.match(tile(view, "profit").textContent, /\(Q3, 1k budget\)/);                     // the settings the sections run with
  assert.match(tile(view, "maker").textContent, /\(pessimistic, 1000 ms\)/);
  assert.equal(tileValue(view, "hours"), "24.00 · 23.60 h");
  assert.match(tile(view, "hours").textContent, /complete: yes/);
});

test("an incomplete day with the switch off: a banner with Q9's reason pointing to the switch, and — in every tile", async () => {
  const view = await mounted({ hash: "#report/2026-11-18" });
  const banner = byCheck(view.main, "banner");
  assert.match(banner.textContent, /incomplete/);
  assert.match(banner.textContent, /the recorder was down for 3 hours/);
  assert.match(banner.textContent, /Include incomplete days/);
  assert.match(banner.textContent, /so the sections other than Q9 \(which lists every day\), the tiles and this day's bars show nothing for it/);
  assert.ok(tableRows(section(view, "q09_data_quality")).length > 0, "Q9's section lists the day");
  for (const name of ["opportunities", "profit", "maker", "hours"]) assert.equal(tileValue(view, name), "—", name);
  assert.equal(tableRows(section(view, "q03_opportunities")).length, 0, "the questions leave the day out");
  byCheck(banner, "turn-on").click();
  assert.deepEqual(view.navigations.at(-1), ["#report/2026-11-18?include_incomplete=yes", undefined]);
});

test("an incomplete day with the switch on: its real numbers, every question run with include_incomplete yes, its bars hatched", async () => {
  const view = await mounted({ hash: "#report/2026-11-18?include_incomplete=yes" });
  assert.equal(byCheck(view.main, "include_incomplete").checked, true);
  assert.match(byCheck(view.main, "banner").textContent, /shown/);
  assert.equal(tileValue(view, "opportunities"), String(oppCount("2026-11-18")));
  assert.match(tile(view, "hours").textContent, /complete: no/);
  for (const c of view.calls.filter((c) => ["q03", "q04", "q01", "q07b", "q07c"].includes(c.kind))) assert.match(c.sql, /'yes' = 'yes' OR/, c.kind);
  const bar = barsOf(view.fake.charts[0]).data.at(-1);
  assert.equal(bar.value, oppCount("2026-11-18"));
  assert.ok(bar.itemStyle.decal, "drawn hatched");
});

test("the strip: four bar charts over the 14 days, each day's bar that day's headline; the incomplete day a placeholder; the fee change marked", async () => {
  const view = await mounted();
  assert.equal(view.fake.charts.length, 4);
  const days = DAYS.slice(0, 14);                                                     // 2026-11-16 to 2026-11-29
  const [opps, actionable, maker, hours] = view.fake.charts.map(barsOf);
  days.forEach((d, i) => {
    if (INCOMPLETE.has(d)) return;
    assert.equal(opps.data[i].value, oppCount(d), d);
    assert.equal(actionable.data[i].value, 1, d);
    assert.equal(maker.data[i].value, Math.round((1.1 + dom(d) + 0.05) * 100) / 100, d);
    assert.equal(hours.data[i].value, 23.6, d);
  });
  const placeholder = opps.data[2];                                                   // 2026-11-18
  assert.ok(placeholder.itemStyle.decal, "hatched");
  assert.equal(placeholder.value, Math.max(...opps.data.filter((_, i) => i !== 2).map((b) => b.value)), "a full-height placeholder, no number of its own");
  const tip = view.fake.charts[0].options.at(-1).option.tooltip.formatter({ componentType: "series", seriesType: "bar", dataIndex: 2 });
  assert.match(tip.textContent, /the recorder was down for 3 hours/);
  assert.deepEqual(marksOf(view.fake.charts[0]).data, [[5]]);                         // 2026-11-21
  // Q3 once over the strip's days; Q7b once a day (not the incomplete day; the day's own run is its section's)
  assert.deepEqual(view.calls.filter((c) => c.kind === "q03").map((c) => c.range), [["2026-11-29", "2026-11-29"], ["2026-11-16", "2026-11-29"]]);
  const q7b = view.calls.filter((c) => c.kind === "q07b");
  assert.equal(q7b.length, 13);
  assert.equal(new Set(q7b.map((c) => c.sql)).size, 13);
});

test("clicking a strip bar for 2026-11-27 opens that day", async () => {
  const view = await mounted();
  view.fake.charts[0].handlers.click({ componentType: "series", seriesType: "bar", dataIndex: 11 });
  assert.deepEqual(view.navigations.at(-1), ["#report/2026-11-27", undefined]);
  const on = await mounted({ hash: "#report/2026-11-29?include_incomplete=yes" });
  on.fake.charts[3].handlers.click({ componentType: "series", seriesType: "bar", dataIndex: 11 });
  assert.deepEqual(on.navigations.at(-1), ["#report/2026-11-27?include_incomplete=yes", undefined]);
});

test("the day control: ◂ and ▸ open the day before and after (▸ off on the last day), the date and the switch open theirs", async () => {
  const view = await mounted();
  byCheck(view.main, "prev-day").click();
  assert.deepEqual(view.navigations.at(-1), ["#report/2026-11-28", undefined]);
  byCheck(view.main, "next-day").click();
  assert.deepEqual(view.navigations.at(-1), ["#report/2026-11-30", undefined]);
  const input = byCheck(view.main, "day");
  input.value = "2026-11-20";
  input.dispatch("change");
  assert.deepEqual(view.navigations.at(-1), ["#report/2026-11-20", undefined]);
  const box = byCheck(view.main, "include_incomplete");
  box.checked = true;
  box.dispatch("change");
  assert.deepEqual(view.navigations.at(-1), ["#report/2026-11-29?include_incomplete=yes", undefined]);
  assert.match(byCheck(view.main, "fee-basis").textContent, /since 2026-11-21/);
  const last = await mounted({ hash: "#report/2026-12-02" });
  assert.equal(byCheck(last.main, "next-day").disabled, true);
  assert.equal(byCheck(last.main, "prev-day").disabled, false);
});

test("#rail lists the parts of the report", async () => {
  const view = await mounted();
  assert.match(view.rail.textContent, /On this day/);
  assert.deepEqual(all(view.rail, (n) => n.tagName === "BUTTON").map((b) => b.textContent),
                   ["Last 14 days", "Headlines", "Data quality · Q9", "Opportunities · Q3", "Survival · Q4", "Gap overview · Q1", "Maker results · Q7b",
                    "Baseline models · Q7c"]);
});

test("moving to another day while sections are pending draws none of the old day's sections", async () => {
  const gate = makeGate(holdKinds("q03"));
  const view = await mounted({ hash: "#report/2026-12-01", gate, honourStale: false });
  assert.ok(view.calls.some((c) => c.kind === "q03" && c.range[0] === "2026-12-01"), "the old day's Q3 is on its way");
  await view.go("#report/2026-11-25");
  gate.open();
  await flush(20);
  assert.deepEqual(sections(view).map((s) => s.attributes["data-check"]), SECTIONS.map((s) => `section-${s.qid}`));
  const q3 = tableRows(section(view, "q03_opportunities"));
  assert.equal(q3.length, oppCount("2026-11-25"));
  for (const row of q3) assert.equal(row[Q3_COLUMNS.indexOf("date")], "2026-11-25");
  assert.doesNotMatch(view.main.textContent, /2026-12-01 1\d:00/, "no row of the old day");
  assert.equal(byCheck(view.main, "day").value, "2026-11-25");
  assert.ok(!view.calls.some((c) => c.kind === "q04" && c.range[0] === "2026-12-01"), "the old day ran nothing after it was left");
  assert.equal(view.fake.charts.length, 4, "only the new day's strip");
});

test("the older day's Q9 over its days arriving after the newer day is drawn changes nothing: not the page, not the address", async () => {
  const statusRead = (c) => c.kind === "q09" && c.range[0] !== c.range[1];
  const gate = makeGate((c) => statusRead(c) || c.kind === "q03");
  const view = await mounted({ hash: "#report/2026-12-01", gate, honourStale: false });
  await view.go("#report/2026-11-25");
  assert.equal(view.calls.filter(statusRead).length, 2, "both days wait for Q9");
  gate.release((c, i) => i === 1);                                                  // the newer day's first
  await flush(10);
  assert.equal(byCheck(view.main, "day").value, "2026-11-25");
  gate.open();                                                                      // then the older day's, late
  await flush(20);
  assert.equal(byCheck(view.main, "day").value, "2026-11-25");
  assert.equal(withText(view.main, "h3", "Opportunities · Q3").length, 1);
  assert.deepEqual(view.navigations.filter(([, options]) => options?.replace).map(([target]) => target), ["#report/2026-11-25"]);
  assert.equal(view.calls.filter((c) => c.kind === "fees").length, 1, "the older day read nothing after its Q9");
  assert.equal(view.fake.charts.length, 4);
});

test("a failed ECharts load after the page is drawn is said in the strip at once, the sections still running", async () => {
  let reject;
  const late = new Promise((_, no) => { reject = no; });
  const gate = makeGate(holdKinds("q03"));
  const view = await mounted({ echarts: late, gate });
  const message = () => byCheck(byCheck(view.main, "strip"), "strip-message").textContent;
  assert.doesNotMatch(message(), /ECharts/);
  reject(new Error("ECharts could not be loaded: offline"));
  await flush();
  assert.match(message(), /ECharts could not be loaded: offline/);
  gate.open();
  await flush(20);
  assert.ok(byCheck(section(view, "q07c_maker_baseline"), "results-count"));
  assert.match(message(), /ECharts could not be loaded: offline/);
  assert.equal(view.fake.charts.length, 0);
});

test("a section whose question fails says so, and the next sections still run", async () => {
  const unhandled = [];
  const listen = (e) => unhandled.push(e);
  process.on("unhandledRejection", listen);
  try {
    const view = await mounted({ fail: { q04: new Error("Binder Error: no such column") } });
    assert.match(section(view, "q04_survival").textContent, /The query failed: Binder Error: no such column/);
    assert.ok(byCheck(section(view, "q01_gap_overview"), "results-count"));
    assert.ok(byCheck(section(view, "q07c_maker_baseline"), "results-count"));
    assert.equal(view.fake.charts.length, 4);
    await flush();
  } finally {
    process.off("unhandledRejection", listen);
  }
  assert.deepEqual(unhandled, []);
});

test("a failed ECharts load is said in the strip at once; the sections, which need no ECharts, still come", async () => {
  const unhandled = [];
  const listen = (e) => unhandled.push(e);
  process.on("unhandledRejection", listen);
  try {
    const gate = makeGate(holdKinds("q03"));
    const failed = Promise.reject(new Error("ECharts could not be loaded: offline"));
    const view = await mounted({ echarts: failed, gate });
    const message = () => byCheck(byCheck(view.main, "strip"), "strip-message").textContent;
    assert.match(message(), /ECharts could not be loaded: offline/, "said while the sections are still running");
    gate.open();
    await flush(20);
    assert.ok(byCheck(section(view, "q07c_maker_baseline"), "results-count"));
    assert.match(message(), /ECharts could not be loaded: offline/);
    assert.equal(tileValue(view, "opportunities"), "3");
  } finally {
    process.off("unhandledRejection", listen);
  }
  assert.deepEqual(unhandled, []);
});

test("the note on the questions left out is at the bottom", async () => {
  const view = await mounted();
  const last = view.main.children.at(-1);
  assert.equal(last.attributes["data-check"], "left-out");
  assert.equal(last.textContent, LEFT_OUT);
});

test("an address with a day outside the data: dropped with a notice, and the default day shown", async () => {
  const view = await mounted({ hash: "#report/2026-10-01" });
  assert.match(byCheck(view.main, "notice").textContent, /could not be used.*2026-10-01 is outside the dates with results/);
  assert.equal(byCheck(view.main, "day").value, "2026-12-01");
  assert.equal(withText(view.main, "h3", "Opportunities · Q3").length, 1);
});

test("a failed ECharts load is tried again by the next showing of the report (another day, or the switch)", async () => {
  let attempts = 0;
  const fake = fakeECharts();
  const load = async () => {
    attempts += 1;
    if (attempts === 1) throw new Error("offline");
    return fake;
  };
  const view = await mounted({ load });
  assert.match(byCheck(byCheck(view.main, "strip"), "strip-message").textContent, /ECharts could not be loaded: offline/);
  await view.go("#report/2026-11-28");
  assert.equal(attempts, 2);
  assert.equal(fake.charts.length, 4);
  assert.equal(byCheck(byCheck(view.main, "strip"), "strip-message").hidden, true);
});
