// Tests for js/report-data.js (the daily report's pure parts): the sections, the address, the days, the headlines, the strip's
// values and the fee-change days.
//     node --test infra/site/test/
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { parse } from "../js/library.js";
import {
  FEES_READ, LEFT_OUT, SECTIONS, STRIP_DAYS, dayStatus, defaultDay, feeBasisText, feeChangeDays, headlines, leftOut, lowerHours,
  parseReportHash, reportHash, rowsOfDay, sectionValues, shiftDay, stripDays, stripValues,
} from "../js/report-data.js";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "..");
const query = (id) => parse(fs.readFileSync(path.join(ROOT, "research", "queries", `${id}.sql`), "utf8"), `${id}.sql`);

const DATES = ["2026-11-16", "2026-12-02"];
const WORLD = { dates: DATES, pairs: ["A", "B"], families: [] };

const result = (columns, rows, types = columns.map(() => "Utf8")) => ({ columns, types, rows, engine: "browser", ms: 1, scannedBytes: null, capped: null, download: null });
/** A DECIMAL as DuckDB-WASM gives it: an Arrow object whose text is its unscaled digits ("12.19" at scale 2 is "1219"). */
const dec = (text) => ({ toString: () => text.replace(".", "").replace(/^(-?)0+(?=\d)/, "$1") });

const Q9_COLUMNS = ["date", "venue", "markets", "feed_up_hours", "disconnects", "restarts", "suspect_pct", "suspect_top_pct", "repairs", "trades",
                    "untimed_pct", "complete", "incomplete_reason"];
const Q9_TYPES = ["Utf8", "Utf8", "Int64", "Decimal[18e+2]", "Int64", "Int64", "Decimal[18e+1]", "Decimal[18e+1]", "Int64", "Int64", "Decimal[18e+1]",
                  "Bool", "Utf8"];
const q9Row = (day, venue, hours, complete = true, reason = null) => [day, venue, 50n, dec(hours), 0n, 0n, dec("0.1"), dec("0.0"), 0n, 100n, dec("0.0"),
                                                                      complete, reason];

const Q3_COLUMNS = ["start_utc", "end_utc", "date", "pair_id", "direction", "kalshi_question", "rule_status", "duration_s", "episodes", "days", "profit",
                    "size", "actionable"];
const Q3_TYPES = ["Utf8", "Utf8", "Utf8", "Utf8", "Utf8", "Utf8", "Utf8", "Decimal[18e+1]", "Int64", "Int64", "Decimal[18e+2]", "Decimal[18e+0]", "Bool"];
const q3Row = (day, profit, actionable, n = 0) => [`${day} 10:0${n}:00`, `${day} 10:0${n}:30`, day, "A", "P_YES+K_NO", "Will A?", "read-close",
                                                   dec("30.0"), 1n, 1n, profit === null ? null : dec(profit), dec("100"), actionable];
const Q7B_COLUMNS = ["pair_id", "maker_venue", "kalshi_question", "rule_status", "fills", "contracts", "profit"];
const Q7B_TYPES = ["Utf8", "Utf8", "Utf8", "Utf8", "Int64", "Decimal[18e+2]", "Decimal[18e+2]"];
const q7bRow = (pair, venue, fills, profit) => [pair, venue, "Will A?", "read-close", BigInt(fills), dec("10.00"), dec(profit)];

// ---- the sections, the note, the fee read ------------------------------------------------------------------------------------

test("SECTIONS: Q9, Q3 (by profit, largest first, Explore), Q4 (its own order), Q1 (by max_gap_c, Explore), Q7b and Q7c (by profit)", () => {
  assert.deepEqual(SECTIONS, [
    { qid: "q09_data_quality", sort: null, explore: false },
    { qid: "q03_opportunities", sort: { column: "profit", dir: "desc" }, explore: true },
    { qid: "q04_survival", sort: null, explore: false },
    { qid: "q01_gap_overview", sort: { column: "max_gap_c", dir: "desc" }, explore: true },
    { qid: "q07b_maker_summary", sort: { column: "profit", dir: "desc" }, explore: false },
    { qid: "q07c_maker_baseline", sort: { column: "profit", dir: "desc" }, explore: false },
  ]);
  for (const { qid, sort } of SECTIONS) {
    if (sort) assert.match(query(qid).body, new RegExp(`\\bAS ${sort.column}\\b`), `${qid} has a column ${sort.column}`);
  }
});

test("LEFT_OUT names the questions the report leaves out, and why", () => {
  for (const id of ["Q2", "Q5", "Q6", "Q7a", "Q8", "Q10"]) assert.match(LEFT_OUT, new RegExp(`\\b${id}\\b`), id);
  assert.match(LEFT_OUT, /Athena/);
  assert.match(LEFT_OUT, /explorer/);
});

test("FEES_READ reads the pairs table: the date, the pair and its four fee rates", () => {
  assert.equal(FEES_READ.meta.data, "pairs");
  assert.deepEqual(FEES_READ.params, []);
  for (const column of ["date", "pair_id", "kalshi_fee_rate", "kalshi_maker_fee_rate", "poly_fee_rate", "poly_maker_fee_rate"]) {
    assert.match(FEES_READ.body, new RegExp(`\\b${column}\\b`), column);
  }
  assert.match(FEES_READ.body, /\bFROM pairs\b/);
});

test("sectionValues: From = To = the day; Include incomplete days follows the switch where the question has it (Q9 has not)", () => {
  assert.deepEqual(sectionValues(query("q03_opportunities"), "2026-11-27", "yes"), { from: "2026-11-27", to: "2026-11-27", include_incomplete: "yes" });
  assert.deepEqual(sectionValues(query("q09_data_quality"), "2026-11-27", "yes"), { from: "2026-11-27", to: "2026-11-27" });
});

// ---- the address -------------------------------------------------------------------------------------------------------------

test("parseReportHash: the day and the switch; no day means the default (found later from Q9)", () => {
  assert.deepEqual(parseReportHash("#report", WORLD), { day: null, include_incomplete: "no", dropped: [] });
  assert.deepEqual(parseReportHash("#report/2026-11-27", WORLD), { day: "2026-11-27", include_incomplete: "no", dropped: [] });
  assert.deepEqual(parseReportHash("#report/2026-11-27?include_incomplete=yes", WORLD), { day: "2026-11-27", include_incomplete: "yes", dropped: [] });
});

test("parseReportHash drops a day outside the data, with a notice, and any part it cannot use", () => {
  const outside = parseReportHash("#report/2026-10-01", WORLD);
  assert.equal(outside.day, null);
  assert.equal(outside.dropped.length, 1);
  assert.match(outside.dropped[0], /2026-10-01 is outside the dates with results \(2026-11-16 to 2026-12-02\)/);
  assert.match(parseReportHash("#report/yesterday", WORLD).dropped[0], /not a valid date/);
  const odd = parseReportHash("#report/2026-11-27?include_incomplete=maybe&pair=A", WORLD);
  assert.deepEqual([odd.day, odd.include_incomplete], ["2026-11-27", "no"]);
  assert.equal(odd.dropped.length, 2);
  assert.match(odd.dropped[0], /Include incomplete days: 'maybe' is not one of no, yes/);
  assert.match(odd.dropped[1], /pair is not part of a report address/);
});

test("reportHash: the day, and the switch only when it is on; parseReportHash reads it back", () => {
  assert.equal(reportHash({ day: "2026-11-27", include_incomplete: "no" }), "#report/2026-11-27");
  assert.equal(reportHash({ day: "2026-11-27", include_incomplete: "yes" }), "#report/2026-11-27?include_incomplete=yes");
  assert.equal(reportHash({ day: null, include_incomplete: "no" }), "#report");
  const state = { day: "2026-11-20", include_incomplete: "yes" };
  assert.deepEqual(parseReportHash(reportHash(state), WORLD), { ...state, dropped: [] });
});

// ---- the days ----------------------------------------------------------------------------------------------------------------

test("shiftDay moves a day across months", () => {
  assert.equal(shiftDay("2026-11-30", 1), "2026-12-01");
  assert.equal(shiftDay("2026-12-01", -1), "2026-11-30");
  assert.equal(shiftDay("2026-11-20", -13), "2026-11-07");
});

test("stripDays: the 14 days ending on the day, null before the first data day", () => {
  assert.equal(STRIP_DAYS, 14);
  const days = stripDays("2026-11-20", ["2026-11-16", "2026-12-05"]);
  assert.equal(days.length, 14);
  assert.deepEqual(days.slice(0, 9), Array(9).fill(null));
  assert.deepEqual(days.slice(9), ["2026-11-16", "2026-11-17", "2026-11-18", "2026-11-19", "2026-11-20"]);
  const later = stripDays("2026-12-03", ["2026-11-16", "2026-12-05"]);
  assert.deepEqual([later[0], later.at(-1)], ["2026-11-20", "2026-12-03"]);
  assert.ok(later.every((d) => d !== null));
});

test("dayStatus: a day is complete when Q9 says so on both venues; the reason and each venue's feed_up_hours", () => {
  const status = dayStatus(result(Q9_COLUMNS, [
    q9Row("2026-11-30", "kalshi", "24.00"), q9Row("2026-11-30", "poly", "23.60"),
    q9Row("2026-12-01", "kalshi", "21.00", false, "the recorder was down for 3 hours"), q9Row("2026-12-01", "poly", "24.00"),
  ], Q9_TYPES));
  assert.deepEqual(status.get("2026-11-30"), { complete: true, reason: null, hours: { kalshi: 24, poly: 23.6 } });
  assert.deepEqual(status.get("2026-12-01"), { complete: false, reason: "the recorder was down for 3 hours", hours: { kalshi: 21, poly: 24 } });
  // Athena gives text
  const text = dayStatus(result(Q9_COLUMNS, [["2026-11-30", "kalshi", "50", "24.00", "0", "0", "", "", "0", "0", "", "false", "late file"]],
                                Q9_COLUMNS.map(() => "text")));
  assert.deepEqual(text.get("2026-11-30"), { complete: false, reason: "late file", hours: { kalshi: 24, poly: null } });
});

const status = (entries) => new Map(entries.map(([day, complete, reason = null]) => [day, { complete, reason, hours: { kalshi: 24, poly: 24 } }]));

test("defaultDay: the latest complete day; a newer incomplete day is reported", () => {
  assert.deepEqual(defaultDay(status([["2026-11-30", true], ["2026-12-01", true], ["2026-12-02", false]]), DATES),
                   { day: "2026-12-01", newerIncomplete: "2026-12-02" });
  assert.deepEqual(defaultDay(status([["2026-11-30", true], ["2026-12-01", false], ["2026-12-02", true]]), DATES),
                   { day: "2026-12-02", newerIncomplete: null });
  assert.deepEqual(defaultDay(status([["2026-12-01", false], ["2026-12-02", false]]), DATES), { day: "2026-12-02", newerIncomplete: null });
  assert.deepEqual(defaultDay(new Map(), DATES), { day: "2026-12-02", newerIncomplete: null });
});

test("leftOut: only a day Q9 flags incomplete, and only with the switch off", () => {
  assert.equal(leftOut(false, false), true);
  assert.equal(leftOut(false, true), false);
  assert.equal(leftOut(true, false), false);
  assert.equal(leftOut(null, false), false);
});

// ---- the headlines -----------------------------------------------------------------------------------------------------------

const DAY = "2026-11-27";
const Q3 = result(Q3_COLUMNS, [q3Row(DAY, "4.10", true, 0), q3Row(DAY, "12.19", false, 1), q3Row(DAY, "0.55", null, 2)], Q3_TYPES);
const Q7B = result(Q7B_COLUMNS, [q7bRow("A", "kalshi", 3, "12.19"), q7bRow("A", "poly", 2, "8.12"), q7bRow("B", "kalshi", 5, "7.37")], Q7B_TYPES);
const Q9 = result(Q9_COLUMNS, [q9Row(DAY, "kalshi", "24.00"), q9Row(DAY, "poly", "23.60")], Q9_TYPES);

test("headlines: Q3's rows and those actionable (true only: an empty actionable is not), its largest profit", () => {
  const h = headlines({ q3: Q3, q7b: Q7B, q9: Q9 }, { complete: true, includeIncomplete: false });
  assert.equal(h.opportunities, 3);
  assert.equal(h.actionable, 1);                                                   // true, false, null
  assert.equal(h.largestProfit, 12.19);
});

test("headlines: Q7b's profit and fills summed (in cents: 12.19 + 8.12 + 7.37 is 27.68), Q9's feed_up_hours per venue", () => {
  const h = headlines({ q3: Q3, q7b: Q7B, q9: Q9 }, { complete: true, includeIncomplete: false });
  assert.equal(h.makerProfit, 27.68);
  assert.equal(h.makerFills, 10);
  assert.deepEqual(h.hours, { kalshi: 24, poly: 23.6 });
  assert.equal(h.complete, true);
  assert.equal(lowerHours(h.hours), 23.6);
  assert.equal(lowerHours({ kalshi: null, poly: 20 }), 20);
  assert.equal(lowerHours({ kalshi: null, poly: null }), null);
});

test("headlines: all empty (shown —) for an incomplete day with the switch off; its real numbers with the switch on", () => {
  const off = headlines({ q3: Q3, q7b: Q7B, q9: Q9 }, { complete: false, includeIncomplete: false });
  assert.deepEqual(off, { opportunities: null, actionable: null, largestProfit: null, makerProfit: null, makerFills: null,
                          hours: { kalshi: null, poly: null }, complete: null });
  const on = headlines({ q3: Q3, q7b: Q7B, q9: Q9 }, { complete: false, includeIncomplete: true });
  assert.deepEqual([on.opportunities, on.actionable, on.largestProfit, on.makerProfit, on.makerFills, on.complete], [3, 1, 12.19, 27.68, 10, false]);
});

test("headlines: a day with no rows has 0 opportunities and no largest profit; a result not there yet gives nothing", () => {
  const empty = headlines({ q3: result(Q3_COLUMNS, [], Q3_TYPES), q7b: result(Q7B_COLUMNS, [], Q7B_TYPES) }, { complete: true });
  assert.deepEqual([empty.opportunities, empty.actionable, empty.largestProfit, empty.makerProfit, empty.makerFills], [0, 0, null, 0, 0]);
  const pending = headlines({}, { complete: true });
  assert.deepEqual([pending.opportunities, pending.makerProfit, pending.hours.kalshi], [null, null, null]);
});

// ---- the strip ---------------------------------------------------------------------------------------------------------------

test("stripValues: each day's values are that day's headlines, from Q3 over the strip's days split by date and Q7b run per day", () => {
  const days = ["2026-11-25", "2026-11-26", "2026-11-27"];
  const q3Days = result(Q3_COLUMNS, [q3Row("2026-11-25", "1.00", true), q3Row("2026-11-27", "3.00", true, 1), q3Row("2026-11-27", "2.00", false, 2),
                                     q3Row("2026-11-27", "5.00", null, 3)], Q3_TYPES);
  const q7bByDay = new Map([["2026-11-25", result(Q7B_COLUMNS, [q7bRow("A", "kalshi", 1, "0.40")], Q7B_TYPES)],
                            ["2026-11-27", Q7B]]);
  const q9Days = result(Q9_COLUMNS, days.flatMap((d) => [q9Row(d, "kalshi", "24.00", d !== "2026-11-26", d === "2026-11-26" ? "gap" : null),
                                                         q9Row(d, "poly", "22.50")]), Q9_TYPES);
  const st = dayStatus(q9Days);
  const values = stripValues([null, ...days], { q3: q3Days, q7b: q7bByDay, q9: q9Days }, st, false);
  assert.equal(values[0], null);
  for (const [i, day] of days.entries()) {
    const own = { q3: rowsOfDay(q3Days, day), q7b: q7bByDay.get(day), q9: rowsOfDay(q9Days, day) };
    assert.deepEqual(values[i + 1], headlines(own, { complete: st.get(day).complete, includeIncomplete: false }), day);
  }
  assert.deepEqual(values.slice(1).map((h) => h.opportunities), [1, null, 3]);       // the 26th is incomplete, left out
  assert.deepEqual(values.slice(1).map((h) => h.makerProfit), [0.4, null, 27.68]);
  assert.deepEqual(values.slice(1).map((h) => lowerHours(h.hours)), [22.5, null, 22.5]);
  const on = stripValues(days, { q3: q3Days, q7b: q7bByDay, q9: q9Days }, st, true);
  assert.deepEqual(on.map((h) => h.opportunities), [1, 0, 3]);
});

// ---- the fees ----------------------------------------------------------------------------------------------------------------

const FEE_COLUMNS = ["date", "pair_id", "kalshi_fee_rate", "kalshi_maker_fee_rate", "poly_fee_rate", "poly_maker_fee_rate"];
const fees = (rows) => result(FEE_COLUMNS, rows, ["Utf8", "Utf8", "Float64", "Float64", "Float64", "Float64"]);

test("feeChangeDays: a pair on both a day and the day before with any of its four rates changed; a pair new that day is no change", () => {
  const rows = [];
  for (const day of ["2026-11-19", "2026-11-20", "2026-11-21", "2026-11-22"]) {
    rows.push([day, "A", 0.07, 0, day >= "2026-11-21" ? 0.02 : 0, 0]);
    rows.push([day, "B", 0.07, 0, 0, 0]);
  }
  rows.push(["2026-11-22", "C", 0.07, 0, 0.05, 0]);                                  // new on the 22nd, with other rates
  assert.deepEqual([...feeChangeDays(fees(rows))], ["2026-11-21"]);
  // a pair away for a day and back with other rates: not on the day before, so no change
  const away = fees([["2026-11-19", "A", 0.07, 0, 0, 0], ["2026-11-21", "A", 0.07, 0, 0.02, 0]]);
  assert.deepEqual([...feeChangeDays(away)], []);
  // a maker rate counts too
  const maker = fees([["2026-11-19", "A", 0.07, 0, 0, 0], ["2026-11-20", "A", 0.07, 0.0175, 0, 0]]);
  assert.deepEqual([...feeChangeDays(maker)], ["2026-11-20"]);
});

test("feeBasisText names the latest fee change on or before the day, or says there is none", () => {
  const changes = new Set(["2026-11-21"]);
  assert.match(feeBasisText("2026-11-29", changes), /since 2026-11-21/);
  assert.match(feeBasisText("2026-11-21", changes), /since 2026-11-21/);
  assert.match(feeBasisText("2026-11-20", changes), /before the first fee change in the data \(2026-11-21\)/);
  assert.match(feeBasisText("2026-11-25", new Set(["2026-11-21", "2026-11-28"])), /since 2026-11-21.*2026-11-28/);
  assert.match(feeBasisText("2026-11-25", new Set()), /no fee change/);
});
