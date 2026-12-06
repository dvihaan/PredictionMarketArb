// The daily report's data: its sections, its address, its days, the headline numbers taken from the sections, the 14-day
// strip's values and the days the fee rates changed. Pure: no DOM, no fetch; js/report.js draws it. Design:
// docs/RESEARCH_PAGE_DESIGN.md §8.4 ("Daily report") and §8.5 ("The 14-day strip").
//
// Every number is a library question's, read from its result as the results table shows it (js/results.js `formatValue`, so a
// DECIMAL from the browser and Athena's text read alike). A day Q9 flags incomplete is left out by the questions unless their
// "Include incomplete days" is yes, and the report follows them: its headlines are then all empty (shown "—", never 0).
//
// The address: "#report/<day>", with "?include_incomplete=yes" when the switch is on (the questions' own name); "#report" alone
// opens the latest complete day. A part that cannot be used is dropped, said in `dropped`, and its default used, as Guided does.

import { FillError, fillSegments, parse } from "./library.js";
import { formatValue } from "./results.js";

/** The days of the strip, the chosen day the last of them. */
export const STRIP_DAYS = 14;

/** The report's sections, in order: each a library question run for the day, `sort` the column its table starts sorted by (null
 *  keeps the question's own order), `explore` whether its rows link to the pair explorer. */
export const SECTIONS = [
  { qid: "q09_data_quality", sort: null, explore: false },
  { qid: "q03_opportunities", sort: { column: "profit", dir: "desc" }, explore: true },
  { qid: "q04_survival", sort: null, explore: false },
  { qid: "q01_gap_overview", sort: { column: "max_gap_c", dir: "desc" }, explore: true },
  { qid: "q07b_maker_summary", sort: { column: "profit", dir: "desc" }, explore: false },
  { qid: "q07c_maker_baseline", sort: { column: "profit", dir: "desc" }, explore: false },
];

/** The note at the bottom of the report: the questions it leaves out, and why. */
export const LEFT_OUT = "Not in this report: Q2, which is one pair's minutes (it is the pair explorer's data); Q5 and Q6, deep dives on how " +
  "old the quotes are and on which venue moves first (Q6 runs on Athena only); Q7a, one row per maker fill (its totals are Q7b); Q8, " +
  "market activity, which runs on Athena only; and Q10, the pairs list. Each section above is its question run with From and To on " +
  "this day and its other filters at their defaults, Include incomplete days following the switch: open a question in Guided for " +
  "other days or filters.";

/** The fee rates of every pair on every day in the pairs file (the line naming the day's fee rates, the strip's fee-change marks). */
export const FEES_READ = parse(`-- QR1. The fee rates of every pair on every day
-- row: one pair on one day in the pairs file: its taker and maker fee rates on each venue
-- data: pairs
SELECT p.date, p.pair_id, p.kalshi_fee_rate, p.kalshi_maker_fee_rate, p.poly_fee_rate, p.poly_maker_fee_rate
FROM pairs p
ORDER BY p.date, p.pair_id`);
const FEE_RATES = ["kalshi_fee_rate", "kalshi_maker_fee_rate", "poly_fee_rate", "poly_maker_fee_rate"];

/** The filter values of a section's question `query` for `day`: From and To the day, and include_incomplete ("no" or "yes", the
 *  switch) where the question has that filter (Q9 has not: it always shows the incomplete days). Every other filter keeps its
 *  default. */
export function sectionValues(query, day, include_incomplete) {
  const values = { from: day, to: day };
  if (query.params.some((p) => p.name === "include_incomplete")) values.include_incomplete = include_incomplete;
  return values;
}

// ---- days ----------------------------------------------------------------------------------------------------------------

const DAY_MS = 86_400_000;
const dayMs = (day) => Date.UTC(Number(day.slice(0, 4)), Number(day.slice(5, 7)) - 1, Number(day.slice(8, 10)));

/** The day `n` days after `day` (before it for a negative `n`), "yyyy-mm-dd". */
export function shiftDay(day, n) {
  return new Date(dayMs(day) + n * DAY_MS).toISOString().slice(0, 10);
}

/** The STRIP_DAYS days ending on `day`, oldest first; a day before `dates[0]` (the first day with results) is null. */
export function stripDays(day, dates) {
  return Array.from({ length: STRIP_DAYS }, (_, i) => shiftDay(day, i - (STRIP_DAYS - 1))).map((d) => (d < dates[0] ? null : d));
}

// ---- the address ---------------------------------------------------------------------------------------------------------

/** The report's day and switch, declared as a library question's filters: the address's values are checked by `fill`'s own rules
 *  and messages. */
const FILTERS = parse(`-- QR0. The report's day and switch
-- param day: date | Day | default: last
-- param include_incomplete: choice(no, yes) | Include incomplete days | default: no
SELECT 1`);

/** The library's message about the value of filter `name`, or null. */
function problemOf(name, value, world) {
  const params = FILTERS.params.filter((p) => p.name === name);
  try {
    fillSegments({ params, body: `{{${name}}}` }, { [name]: value }, world.dates, world.pairs, world.families);
    return null;
  } catch (e) {
    if (e instanceof FillError) return e.message;
    throw e;
  }
}

const ADDRESS = /^#?report(?:\/([^?]*))?(?:\?(.*))?$/s;

/** What a report address asks for: {day, include_incomplete, dropped}. `day` is null when the address names none (the latest
 *  complete day is shown: `defaultDay`) or one that cannot be used (a date outside the data); `include_incomplete` is "no" or
 *  "yes"; `dropped` says (in words) each part that could not be used. `world` is {dates, pairs, families}. */
export function parseReportHash(hash, world) {
  const state = { day: null, include_incomplete: "no", dropped: [] };
  const m = ADDRESS.exec(hash ?? "");
  if (!m) return state;
  const decode = (text) => { try { return decodeURIComponent(text); } catch { return null; } };
  const day = decode(m[1] ?? "");
  if (day === null) state.dropped.push(`the day ${m[1]} could not be read`);
  else if (day !== "") {
    const problem = problemOf("day", day, world);
    if (problem === null) state.day = day;
    else state.dropped.push(`${problem} (in the address)`);
  }
  for (const part of (m[2] ?? "").split("&")) {
    if (part === "") continue;
    const at = part.indexOf("=");
    const name = decode(at < 0 ? part : part.slice(0, at));
    const value = decode(at < 0 ? "" : part.slice(at + 1));
    if (name === null || value === null) {
      state.dropped.push(`${part} could not be read`);
    } else if (name === "include_incomplete") {
      const problem = problemOf(name, value, world);
      if (problem === null) state.include_incomplete = value;
      else state.dropped.push(`${problem} (${name}=${value} in the address)`);
    } else if (name !== "") {
      state.dropped.push(`${name} is not part of a report address`);
    }
  }
  return state;
}

/** The address of a report: its day (none: "#report") and the switch only when it is on. */
export function reportHash({ day, include_incomplete }) {
  return `#report${day ? "/" + encodeURIComponent(day) : ""}${include_incomplete === "yes" ? "?include_incomplete=yes" : ""}`;
}

// ---- reading results -----------------------------------------------------------------------------------------------------

/** The text of the cell of `row` in column `j` of `result`, as the results table shows it ("" for an empty one). */
const textOf = (result, row, j) => (j < 0 ? "" : formatValue(row[j], result.types?.[j]));
/** A value of a BOOLEAN column: true, false (the browser's booleans, Athena's text) or null. */
const boolOf = (v) => (v === true || v === "true" ? true : v === false || v === "false" ? false : null);
/** A number as text ("12.19") in whole cents, null when empty or not a number. */
const centsOf = (text) => {
  if (text.trim() === "") return null;
  const n = Number(text);
  return Number.isFinite(n) ? Math.round(n * 100) : null;
};
const numberOf = (text) => (text.trim() === "" || !Number.isFinite(Number(text)) ? null : Number(text));
/** The texts of column `name` of `result`, one per row. */
const texts = (result, name) => {
  const j = result.columns.indexOf(name);
  return result.rows.map((row) => textOf(result, row, j));
};

/** `result` with only its rows whose `date` is `day`. */
export function rowsOfDay(result, day) {
  const j = result.columns.indexOf("date");
  return { ...result, rows: result.rows.filter((row) => textOf(result, row, j) === day) };
}

// ---- days complete or not ------------------------------------------------------------------------------------------------

/** What Q9's result says of each day: Map of day to {complete, reason, hours: {kalshi, poly}}. A day is complete when Q9 says so
 *  on both venues; `reason` is the incomplete venues' `incomplete_reason` (distinct ones joined, null for none); `hours` each
 *  venue's `feed_up_hours` (null when Q9 has no row or no value for it). */
export function dayStatus(q9) {
  const [d, v, c, r, h] = ["date", "venue", "complete", "incomplete_reason", "feed_up_hours"].map((n) => q9.columns.indexOf(n));
  const days = new Map();
  for (const row of q9.rows) {
    const day = textOf(q9, row, d);
    if (!days.has(day)) days.set(day, { complete: true, reasons: [], hours: { kalshi: null, poly: null } });
    const s = days.get(day);
    const venue = textOf(q9, row, v);
    if (venue === "kalshi" || venue === "poly") s.hours[venue] = numberOf(textOf(q9, row, h));
    if (boolOf(row[c]) === false) {
      s.complete = false;
      const reason = textOf(q9, row, r).trim();
      if (reason !== "" && !s.reasons.includes(reason)) s.reasons.push(reason);
    }
  }
  return new Map([...days].map(([day, s]) => [day, { complete: s.complete, reason: s.reasons.length ? s.reasons.join("; ") : null, hours: s.hours }]));
}

/** The day the report opens on without one in its address: {day, newerIncomplete}, `day` the latest complete day of `status`
 *  (`dayStatus`'s) within `dates` ([first, last] day with results), and `newerIncomplete` the latest day when it is newer than that
 *  (so incomplete), else null. With no complete day, the latest day (the last of `dates` when Q9 gave none). */
export function defaultDay(status, dates) {
  const days = [...status.keys()].filter((d) => dates[0] <= d && d <= dates[1]).sort();
  const complete = days.filter((d) => status.get(d).complete);
  const day = complete.at(-1) ?? days.at(-1) ?? dates[1];
  const latest = days.at(-1);
  return { day, newerIncomplete: complete.length > 0 && latest > day ? latest : null };
}

/** Whether the questions leave a day out: Q9 flags it incomplete (`complete` false; null is not known) and Include incomplete days
 *  is off. */
export function leftOut(complete, includeIncomplete) {
  return complete === false && !includeIncomplete;
}

// ---- the headlines -------------------------------------------------------------------------------------------------------

/** The headline numbers of a day, each taken from a section's result: {opportunities, actionable, largestProfit, makerProfit,
 *  makerFills, hours: {kalshi, poly}, complete}.
 *   - opportunities: Q3's rows; actionable: those whose `actionable` is true (an empty one is not); largestProfit: the largest
 *     `profit` (null with none);
 *   - makerProfit and makerFills: the sums of Q7b's `profit` (added in cents, so 0.01 exact) and `fills`;
 *   - hours: each venue's `feed_up_hours` in Q9's result for the day; complete: `complete` as given (Q9's, `dayStatus`).
 *  A result not given (not there yet) leaves its numbers null. Every value is null for a day the questions leave out (`leftOut`). */
export function headlines({ q3, q7b, q9 } = {}, { complete = null, includeIncomplete = false } = {}) {
  const none = { opportunities: null, actionable: null, largestProfit: null, makerProfit: null, makerFills: null,
                 hours: { kalshi: null, poly: null }, complete: null };
  if (leftOut(complete, includeIncomplete)) return none;
  const out = { ...none, hours: { ...none.hours }, complete };
  if (q3) {
    const j = q3.columns.indexOf("actionable");
    out.opportunities = q3.rows.length;
    out.actionable = j < 0 ? 0 : q3.rows.filter((row) => boolOf(row[j]) === true).length;
    const profits = texts(q3, "profit").map(centsOf).filter((c) => c !== null);
    out.largestProfit = profits.length > 0 ? Math.max(...profits) / 100 : null;
  }
  if (q7b) {
    out.makerProfit = texts(q7b, "profit").map(centsOf).reduce((sum, c) => sum + (c ?? 0), 0) / 100;
    out.makerFills = texts(q7b, "fills").map(numberOf).reduce((sum, n) => sum + (n ?? 0), 0);
  }
  if (q9) {
    const venues = texts(q9, "venue");
    const hours = texts(q9, "feed_up_hours");
    venues.forEach((venue, i) => { if (venue === "kalshi" || venue === "poly") out.hours[venue] = numberOf(hours[i]); });
  }
  return out;
}

/** The lower of the two venues' feed hours (the strip's bar), null when neither is known. */
export function lowerHours(hours) {
  const known = [hours.kalshi, hours.poly].filter((h) => h !== null && h !== undefined);
  return known.length > 0 ? Math.min(...known) : null;
}

/** The strip's values: for each of `days` (`stripDays`'), null for a day before the data, else that day's `headlines` made from
 *  that day's rows, as its own report makes them: `q3` is Q3's result over the strip's days (Q3 lists an opportunity under the day
 *  it started and applies the dates to that day, so its rows of a day are what a run for that day gives), `q7b` a Map of day to
 *  Q7b's result for that day (it sums over its dates, so each day is a run of its own), `q9` Q9's result over the days (one row per
 *  day and venue). `status` is `dayStatus`'s; `includeIncomplete` the switch. */
export function stripValues(days, { q3, q7b, q9 }, status, includeIncomplete) {
  return days.map((day) => (day === null ? null : headlines(
    { q3: q3 ? rowsOfDay(q3, day) : undefined, q7b: q7b?.get(day), q9: q9 ? rowsOfDay(q9, day) : undefined },
    { complete: status.get(day)?.complete ?? null, includeIncomplete })));
}

// ---- the fee rates -------------------------------------------------------------------------------------------------------

/** The days a fee rate changed (`FEES_READ`'s result): a day when a pair present on both it and the day before has any of its four
 *  rates (taker and maker, on either venue) different from the day before. A pair new that day is no change. */
export function feeChangeDays(fees) {
  const [d, p] = ["date", "pair_id"].map((n) => fees.columns.indexOf(n));
  const rates = FEE_RATES.map((n) => fees.columns.indexOf(n));
  const pairs = new Map();                                             // pair -> Map of day -> its rates as one text
  for (const row of fees.rows) {
    const pair = textOf(fees, row, p);
    if (!pairs.has(pair)) pairs.set(pair, new Map());
    pairs.get(pair).set(textOf(fees, row, d), JSON.stringify(rates.map((j) => textOf(fees, row, j))));
  }
  const changes = new Set();
  for (const days of pairs.values()) {
    for (const [day, key] of days) {
      const before = days.get(shiftDay(day, -1));
      if (before !== undefined && before !== key) changes.add(day);
    }
  }
  return new Set([...changes].sort());
}

/** The line naming the fee rates of `day`: the latest fee change (`feeChangeDays`) on or before it, or that there is none. */
export function feeBasisText(day, changes) {
  const sorted = [...changes].sort();
  const since = sorted.filter((d) => d <= day).at(-1);
  const next = sorted.find((d) => d > day);
  if (since === undefined) {
    return next === undefined ? "fee rates of this day: the same on every day of the data (no fee change in the pairs file)"
                              : `fee rates of this day: those before the first fee change in the data (${next})`;
  }
  return next === undefined ? `fee rates of this day: the current ones, in effect since ${since}`
                            : `fee rates of this day: those in effect since ${since} (they changed again on ${next})`;
}
