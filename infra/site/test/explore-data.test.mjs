// Tests for js/explore-data.js (the pair explorer's data: its reads, its address, the range and detail rules, the layers'
// filter values and the row links from Guided):
//     node --test infra/site/test/
// The reads themselves run in DuckDB-WASM in tests/test_explorer_reads.py (tools/wasm/run_explorer.mjs).
import assert from "node:assert/strict";
import test from "node:test";

import {
  DETAIL_ROWS, DETAIL_WINDOW_MS, MAX_DAYS, READS, exploreLink, explorerHash, layerValues, parseExplorerHash, rangeProblem, readSql,
  useDetail, utcMs, viewWithin,
} from "../js/explore-data.js";

// The times are read as UTC whatever the machine's zone: these tests run in New York's.
process.env.TZ = "America/New_York";

const DATES = ["2026-11-16", "2026-12-02"];
const PAIR = "KXTIME-26-ZOH";
const world = { dates: DATES, pairs: [PAIR, "KXOSCARPIC-27-ART"], families: ["oscars", "time"] };
const parseFor = (hash) => parseExplorerHash(hash, world);
const MIN = 60_000;

// ---- the constants -------------------------------------------------------------------------------------------------------

test("the limits: 7 days, 50,000 rows, 2 hours", () => {
  assert.equal(MAX_DAYS, 7);
  assert.equal(DETAIL_ROWS, 50_000);
  assert.equal(DETAIL_WINDOW_MS, 7_200_000);
});

// ---- utcMs ---------------------------------------------------------------------------------------------------------------

test("utcMs reads the tables' times as UTC, to the second or to the minute, in any time zone", () => {
  assert.equal(new Date(2026, 10, 29).getTimezoneOffset(), 300);          // the zone is in force: local time is 5 h behind
  assert.notEqual(new Date("2026-11-29 00:17:17").getTime(), Date.UTC(2026, 10, 29, 0, 17, 17));   // Date alone reads it as local
  assert.equal(utcMs("2026-11-29 00:17:17"), Date.UTC(2026, 10, 29, 0, 17, 17));
  assert.equal(utcMs("2026-11-29 00:17"), Date.UTC(2026, 10, 29, 0, 17));
  assert.ok(Number.isNaN(utcMs("2026-11-29")));
  assert.ok(Number.isNaN(utcMs(null)));
});

// ---- the reads -----------------------------------------------------------------------------------------------------------

test("READS: the six reads, each a header-format query", () => {
  assert.deepEqual(Object.keys(READS).sort(), ["count", "minutePrices", "pairInfo", "rows", "stretches", "trades"]);
  for (const [name, query] of Object.entries(READS)) {
    assert.match(query.title, /^QX[0-9]+\. /, name);
    assert.ok(query.params.some((p) => p.name === "pair" && p.kind === "pair" && p.default === ""), `${name} needs a pair`);
    assert.match(query.body, /^(WITH|SELECT)\b/, name);
    assert.doesNotMatch(query.body, /;/, name);
  }
});

test("every read fills for a known pair; those over pair_quotes and trades filter on date", () => {
  const given = { pair: PAIR, from: "2026-11-24", to: "2026-11-25" };
  for (const [name, query] of Object.entries(READS)) {
    const values = Object.fromEntries(Object.entries(given).filter(([key]) => query.params.some((p) => p.name === key)));
    const sql = readSql(name, values, world);
    assert.match(sql, /'KXTIME-26-ZOH'/, name);
    assert.doesNotMatch(sql, /\{\{/, name);
    if (name === "pairInfo") {
      assert.match(sql, /\bpairs\b/);                                       // the small table, over every day
      continue;
    }
    assert.match(sql, /\bdate BETWEEN '2026-11-24' AND '2026-11-25'/, name);
  }
});

test("rows: the window is a filter, and by default every row of the range", () => {
  const sql = readSql("rows", { pair: PAIR, from: "2026-11-24", to: "2026-11-24", start_ms: 1796000000000, end_ms: 1796000060000 }, world);
  assert.match(sql, /ts_ms < 1796000060000\b/);
  assert.match(sql, /ts_ms \+ q\.dur_ms > 1796000000000\b/);
  const all = readSql("rows", { pair: PAIR, from: "2026-11-24", to: "2026-11-24" }, world);
  assert.match(all, /ts_ms < 99999999999999\b/);
  assert.match(all, /ts_ms \+ q\.dur_ms > 0\b/);
});

test("minutePrices takes Q2's suspect switch, and a read refuses 'all' for the pair", () => {
  const sql = readSql("minutePrices", { pair: PAIR, from: "2026-11-24", to: "2026-11-24", include_suspect: "yes" }, world);
  assert.match(sql, /'yes' = 'yes' OR NOT q\.suspect/);
  assert.match(readSql("minutePrices", { pair: PAIR, from: "2026-11-24", to: "2026-11-24" }, world), /'no' = 'yes' OR NOT q\.suspect/);
  assert.throws(() => readSql("count", { pair: "all", from: "2026-11-24", to: "2026-11-24" }, world), /'all' is not allowed/);
});

test("every read over pair_quotes or trades leaves out incomplete days unless include_incomplete is yes", () => {
  const leftOut = (answer) =>
    new RegExp(`\\('${answer}' = 'yes' OR [a-z]+\\.date NOT IN \\(SELECT dq\\.date FROM daily_quality dq WHERE NOT dq\\.complete\\)\\)`);
  const days = { pair: PAIR, from: "2026-11-24", to: "2026-11-25" };
  for (const name of ["count", "rows", "minutePrices", "trades", "stretches"]) {
    const param = READS[name].params.find((p) => p.name === "include_incomplete");
    assert.deepEqual([param?.kind, param?.choices, param?.default, param?.label], ["choice", ["no", "yes"], "no", "Include incomplete days"], name);
    assert.match(readSql(name, days, world), leftOut("no"), `${name}: left out by default`);
    assert.match(readSql(name, { ...days, include_incomplete: "no" }, world), leftOut("no"), name);
    assert.match(readSql(name, { ...days, include_incomplete: "yes" }, world), leftOut("yes"), `${name}: kept with yes`);
    assert.match(READS[name].meta.data, /\bdaily_quality\b/, name);
  }
  assert.ok(!READS.pairInfo.params.some((p) => p.name === "include_incomplete"));
});

// ---- the address ---------------------------------------------------------------------------------------------------------

test("parseExplorerHash: an empty address is no pair, the latest day and the defaults", () => {
  assert.deepEqual(parseFor("#explorer"), {
    pair: null, from: "2026-12-02", to: "2026-12-02", direction: "both", include_suspect: "no", include_incomplete: "no",
    layers: { opportunities: true, fills: true, trades: false }, view: null, asked: null, dropped: [],
  });
  assert.equal(parseFor("").pair, null);
});

test("parseExplorerHash drops an unknown pair, with a note", () => {
  const parsed = parseFor("#explorer/NOPE?from=2026-11-25&to=2026-11-26");
  assert.equal(parsed.pair, null);
  assert.equal(parsed.dropped.length, 1);
  assert.match(parsed.dropped[0], /NOPE/);
  assert.equal(parsed.from, "2026-11-25");
  assert.equal(parsed.to, "2026-11-26");
});

test("parseExplorerHash drops a date outside the data, with a note, and uses the latest day", () => {
  const parsed = parseFor(`#explorer/${PAIR}?from=2026-12-09&to=2026-12-02`);
  assert.equal(parsed.pair, PAIR);
  assert.equal(parsed.dropped.length, 1);
  assert.match(parsed.dropped[0], /From: 2026-12-09 is outside the dates with results \(2026-11-16 to 2026-12-02\)/);
  assert.equal(parsed.from, "2026-12-02");
  assert.equal(parsed.to, "2026-12-02");
});

test("parseExplorerHash drops To before From, with a note, and uses the defaults", () => {
  const parsed = parseFor(`#explorer/${PAIR}?from=2026-11-26&to=2026-11-25`);
  assert.equal(parsed.dropped.length, 1);
  assert.match(parsed.dropped[0], /2026-11-26 is after To \(2026-11-25\)/);
  assert.deepEqual([parsed.from, parsed.to], ["2026-12-02", "2026-12-02"]);
});

test("parseExplorerHash drops an 8-day range, with a note, and uses the defaults", () => {
  const parsed = parseFor(`#explorer/${PAIR}?from=2026-11-20&to=2026-11-27`);
  assert.equal(parsed.dropped.length, 1);
  assert.match(parsed.dropped[0], /8 days/);
  assert.deepEqual([parsed.from, parsed.to], ["2026-12-02", "2026-12-02"]);
  assert.deepEqual(parseFor(`#explorer/${PAIR}?from=2026-11-20&to=2026-11-26`).dropped, []);   // 7 days is fine
});

test("parseExplorerHash drops other values it cannot use, each with a note", () => {
  const parsed = parseFor(`#explorer/${PAIR}?from=2026-11-25&to=2026-11-25&direction=up&layers=fills,maps&view=9-3&zoom=2`);
  assert.equal(parsed.direction, "both");
  assert.deepEqual(parsed.layers, { opportunities: false, fills: true, trades: false });
  assert.equal(parsed.view, null);
  assert.equal(parsed.dropped.length, 4);
  assert.match(parsed.dropped.join("; "), /Direction: 'up' is not one of both, P_YES\+K_NO, P_NO\+K_YES/);
  assert.match(parsed.dropped.join("; "), /maps/);
  assert.match(parsed.dropped.join("; "), /view=9-3/);
  assert.match(parsed.dropped.join("; "), /zoom/);
});

test("explorerHash(parseExplorerHash(h)) is h for a full address", () => {
  const view = `${Date.UTC(2026, 10, 25, 10)}-${Date.UTC(2026, 10, 25, 12)}`;
  const hash = `#explorer/${PAIR}?from=2026-11-24&to=2026-11-26&direction=P_YES%2BK_NO&include_suspect=yes&include_incomplete=yes` +
               `&layers=opportunities,trades&view=${view}`;
  const parsed = parseFor(hash);
  assert.deepEqual(parsed.dropped, []);
  assert.deepEqual(parsed.view, { startMs: Date.UTC(2026, 10, 25, 10), endMs: Date.UTC(2026, 10, 25, 12) });
  assert.equal(explorerHash(parsed), hash);
});

test("viewWithin: a window cut to the days drawn; null when none of it is in them, or for no window", () => {
  const view = { startMs: Date.UTC(2026, 10, 24, 22), endMs: Date.UTC(2026, 10, 25, 2) };
  assert.deepEqual(viewWithin(view, "2026-11-24", "2026-11-25"), view);
  assert.deepEqual(viewWithin(view, "2026-11-25", "2026-11-26"), { startMs: Date.UTC(2026, 10, 25), endMs: view.endMs });
  assert.deepEqual(viewWithin(view, "2026-11-23", "2026-11-24"), { startMs: view.startMs, endMs: Date.UTC(2026, 10, 25) });
  assert.equal(viewWithin(view, "2026-11-20", "2026-11-22"), null);
  assert.equal(viewWithin({ startMs: Date.UTC(2026, 10, 25, 12), endMs: Date.UTC(2026, 10, 25, 13) }, "2026-11-26", "2026-11-26"), null);
  assert.equal(viewWithin(null, "2026-11-24", "2026-11-25"), null);
});

test("the range Q1 asked for (asked=<from>..<to>) is kept through the address when the days shown are its last 7", () => {
  const hash = `#explorer/${PAIR}?from=2026-11-26&to=2026-12-02&asked=2026-11-16..2026-12-02`;
  const parsed = parseFor(hash);
  assert.deepEqual(parsed.dropped, []);
  assert.deepEqual(parsed.asked, { from: "2026-11-16", to: "2026-12-02" });
  assert.equal(explorerHash(parsed), hash);
});

test("parseExplorerHash drops an asked range it cannot use, with a note: not two dates, or not one whose last 7 days are shown", () => {
  for (const asked of ["2026-11-16", "2026-11-16..2026-11-31", "2026-02-30..2026-12-02", "2026-11-16..2026-12-01", "2026-11-27..2026-12-02",
                       "2026-11-26..2026-12-02"]) {
    const parsed = parseFor(`#explorer/${PAIR}?from=2026-11-26&to=2026-12-02&asked=${asked}`);
    assert.equal(parsed.asked, null, asked);
    assert.equal(parsed.dropped.length, 1, asked);
    assert.match(parsed.dropped[0], new RegExp(`asked=${asked.replaceAll(".", "\\.")} `), asked);
    assert.deepEqual([parsed.from, parsed.to], ["2026-11-26", "2026-12-02"], "the days stay");
  }
  // the address's To dropped (outside the data): what Q1 asked no longer ends on the days shown
  const parsed = parseFor(`#explorer/${PAIR}?from=2026-11-26&to=2026-12-09&asked=2026-11-16..2026-12-09`);
  assert.equal(parsed.asked, null);
  assert.equal(parsed.dropped.length, 2);
  assert.match(parsed.dropped[1], /^asked=2026-11-16\.\.2026-12-09 /);
});

test("explorerHash writes the dates always and the rest only when it is not the default", () => {
  assert.equal(explorerHash(parseFor(`#explorer/${PAIR}`)), `#explorer/${PAIR}?from=2026-12-02&to=2026-12-02`);
  assert.equal(explorerHash(parseFor("#explorer")), "#explorer?from=2026-12-02&to=2026-12-02");
  assert.equal(explorerHash({ ...parseFor(`#explorer/${PAIR}`), layers: { opportunities: false, fills: false, trades: false } }),
               `#explorer/${PAIR}?from=2026-12-02&to=2026-12-02&layers=`);
  assert.deepEqual(parseFor(`#explorer/${PAIR}?from=2026-12-02&to=2026-12-02&layers=`).layers, { opportunities: false, fills: false, trades: false });
});

// ---- the range and the detail rule ---------------------------------------------------------------------------------------

const result = (table, date, bytes) => ({ key: `curated/results/${table}/date=${date}/part.parquet`, date, bytes });
const dayList = (from, n) => Array.from({ length: n }, (_, i) => new Date(Date.parse(from) + i * 86_400_000).toISOString().slice(0, 10));
const manifestOf = (perDay, tradesPerDay = 200_000) => {
  const days = dayList("2026-11-16", 17);
  return {
    tables: {
      "results/pair_quotes": days.map((d) => result("pair_quotes", d, perDay)),
      "results/pairs": days.map((d) => result("pairs", d, 20_000)),
      "results/daily_quality": days.map((d) => result("daily_quality", d, 5_000)),
      "results/episodes": days.map((d) => result("episodes", d, 30_000)),
      "results/maker_fills_live": days.map((d) => result("maker_fills_live", d, 30_000)),
      trades: days.map((d) => ({ key: `curated/trades/venue=kalshi/date=${d}/part.parquet`, date: d, bytes: tradesPerDay })),
    },
  };
};
const state = (from, to, layers = { opportunities: true, fills: true, trades: false }) =>
  ({ pair: PAIR, from, to, direction: "both", include_suspect: "no", include_incomplete: "no", layers, view: null });

test("rangeProblem: at most 7 days counting both ends", () => {
  const manifest = manifestOf(2_700_000);
  assert.match(rangeProblem(state("2026-11-20", "2026-11-27"), manifest), /^Choose fewer days/);
  assert.equal(rangeProblem(state("2026-11-20", "2026-11-26"), manifest), null);
  assert.equal(rangeProblem(state("2026-11-26", "2026-11-26"), manifest), null);
});

test("rangeProblem: the download of the tables the reads and layers name must stay under the threshold", () => {
  assert.match(rangeProblem(state("2026-11-25", "2026-11-26"), manifestOf(30_000_000)), /^Choose fewer days/);   // 60 MB of pair_quotes
  assert.equal(rangeProblem(state("2026-11-25", "2026-11-25"), manifestOf(30_000_000)), null);
  // trades count only when their layer is on
  const busyTrades = manifestOf(2_000_000, 20_000_000);
  assert.equal(rangeProblem(state("2026-11-24", "2026-11-26"), busyTrades), null);
  assert.match(rangeProblem(state("2026-11-24", "2026-11-26", { opportunities: true, fills: true, trades: true }), busyTrades), /^Choose fewer days/);
});

test("useDetail: every change for at most 50,000 rows, or for a window of at most 2 hours", () => {
  assert.equal(useDetail({ totalRows: 50_000, windowMs: 1e9 }), true);
  assert.equal(useDetail({ totalRows: 50_001, windowMs: 7_200_000 }), true);
  assert.equal(useDetail({ totalRows: 50_001, windowMs: 7_200_001 }), false);
});

// ---- the layers ----------------------------------------------------------------------------------------------------------

test("layerValues: the explorer's filters for Q2, Q3 and Q7a; Q3 from the day before From, never before the first day", () => {
  const values = layerValues({ ...state("2026-11-24", "2026-11-25"), include_suspect: "yes", include_incomplete: "yes" }, DATES);
  assert.deepEqual(values.q02_gap_by_minute, { pair: PAIR, from: "2026-11-24", to: "2026-11-25", include_suspect: "yes", include_incomplete: "yes" });
  assert.deepEqual(values.q03_opportunities, { pair: PAIR, from: "2026-11-23", to: "2026-11-25", include_incomplete: "yes" });
  assert.deepEqual(values.q07a_maker_fills, { pair: PAIR, from: "2026-11-24", to: "2026-11-25", include_incomplete: "yes" });
  assert.equal(layerValues(state("2026-11-16", "2026-11-17"), DATES).q03_opportunities.from, "2026-11-16");
  assert.equal(layerValues(state("2026-12-01", "2026-12-01"), DATES).q03_opportunities.from, "2026-11-30");   // across a month end too
});

// ---- the row links -------------------------------------------------------------------------------------------------------

const Q3_COLUMNS = ["start_utc", "end_utc", "date", "pair_id", "direction", "kalshi_question", "profit"];

test("exploreLink for Q3: from 5 minutes before the start to 5 minutes after the end, in the row's direction", () => {
  const row = ["2026-11-29 10:04:41", "2026-11-29 10:07:33", "2026-11-29", PAIR, "P_NO+K_YES", "Will it?", "1.50"];
  const link = exploreLink("q03_opportunities", Q3_COLUMNS, row, { from: "2026-11-23", to: "2026-11-29", include_incomplete: "no" }, DATES);
  const view = `${Date.UTC(2026, 10, 29, 9, 59, 41)}-${Date.UTC(2026, 10, 29, 10, 12, 33)}`;
  assert.equal(link, `#explorer/${PAIR}?from=2026-11-29&to=2026-11-29&direction=P_NO%2BK_YES&view=${view}`);
  assert.deepEqual(parseFor(link).dropped, []);
});

test("exploreLink: a window across midnight covers both days; one before the first day is cut to it", () => {
  const row = ["2026-11-29 00:02:00", "2026-11-29 00:03:00", "2026-11-29", PAIR, "P_YES+K_NO", "Will it?", "1.50"];
  const link = exploreLink("q03_opportunities", Q3_COLUMNS, row, {}, DATES);
  assert.equal(link, `#explorer/${PAIR}?from=2026-11-28&to=2026-11-29&direction=P_YES%2BK_NO` +
                     `&view=${Date.UTC(2026, 10, 28, 23, 57)}-${Date.UTC(2026, 10, 29, 0, 8)}`);
  const first = ["2026-11-16 00:02:00", "2026-11-16 00:03:00", "2026-11-16", PAIR, "P_YES+K_NO", "Will it?", "1.50"];
  const parsed = parseFor(exploreLink("q03_opportunities", Q3_COLUMNS, first, {}, DATES));
  assert.deepEqual([parsed.from, parsed.to, parsed.dropped], ["2026-11-16", "2026-11-16", []]);
  assert.deepEqual(parsed.view, { startMs: Date.UTC(2026, 10, 16), endMs: Date.UTC(2026, 10, 16, 0, 8) });
});

test("exploreLink for Q1: the question's From and To, trimmed to the last 7 days (the range it asked for carried), with its switches", () => {
  const values = { from: "2026-11-16", to: "2026-12-02", rule_status: "all", family: "all", direction: "P_YES+K_NO", min_gap_c: "0",
                   include_suspect: "yes", include_incomplete: "no" };
  const link = exploreLink("q01_gap_overview", ["pair_id", "family", "max_gap_c"], [PAIR, "time", "4.50"], values, DATES);
  assert.equal(link, `#explorer/${PAIR}?from=2026-11-26&to=2026-12-02&direction=P_YES%2BK_NO&include_suspect=yes&asked=2026-11-16..2026-12-02`);
  assert.deepEqual(parseFor(link).dropped, []);
  // 7 days or fewer: nothing trimmed, nothing to say
  const short = exploreLink("q01_gap_overview", ["pair_id"], [PAIR], { ...values, from: "2026-11-30" }, DATES);
  assert.equal(short, `#explorer/${PAIR}?from=2026-11-30&to=2026-12-02&direction=P_YES%2BK_NO&include_suspect=yes`);
  const seven = exploreLink("q01_gap_overview", ["pair_id"], [PAIR], { ...values, from: "2026-11-26" }, DATES);
  assert.doesNotMatch(seven, /asked=/);
});

test("exploreLink for Q2: the minute, 30 minutes either side; the pair is the question's", () => {
  const values = { pair: PAIR, from: "2026-11-29", to: "2026-11-29", include_suspect: "no", include_incomplete: "yes" };
  const link = exploreLink("q02_gap_by_minute", ["minute_utc", "covered_s"], ["2026-11-29 10:04", "60.0"], values, DATES);
  assert.equal(link, `#explorer/${PAIR}?from=2026-11-29&to=2026-11-29&include_incomplete=yes` +
                     `&view=${Date.UTC(2026, 10, 29, 9, 34)}-${Date.UTC(2026, 10, 29, 10, 35)}`);
});

test("exploreLink for Q7a: the fill, 5 minutes either side", () => {
  const link = exploreLink("q07a_maker_fills", ["fill_utc", "date", "pair_id", "maker_venue"],
                           ["2026-11-29 10:04:41", "2026-11-29", PAIR, "kalshi"], { from: "2026-11-23", to: "2026-11-29" }, DATES);
  assert.equal(link, `#explorer/${PAIR}?from=2026-11-29&to=2026-11-29` +
                     `&view=${Date.UTC(2026, 10, 29, 9, 59, 41)}-${Date.UTC(2026, 10, 29, 10, 9, 41)}`);
});

test("exploreLink: null for any other question, and for a row without its pair or time", () => {
  assert.equal(exploreLink("q09_data_quality", ["date", "venue"], ["2026-11-29", "kalshi"], {}, DATES), null);
  assert.equal(exploreLink("q03_opportunities", Q3_COLUMNS, [null, null, "2026-11-29", PAIR, "P_YES+K_NO", "", ""], {}, DATES), null);
  assert.equal(exploreLink("q02_gap_by_minute", ["minute_utc"], ["2026-11-29 10:04"], {}, DATES), null);
});
