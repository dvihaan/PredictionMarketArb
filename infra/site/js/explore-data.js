// The pair explorer's data: its own reads of pair_quotes, trades and pairs; its address; the rules for the range (at most
// MAX_DAYS days, a download under the browser threshold) and for drawing every change or one point a minute; the filter values
// of the questions drawn as layers (Q2, Q3, Q7a); and the explorer address for a row of Q1, Q2, Q3 or Q7a in Guided.
// Pure: no DOM, no fetch. Design: docs/RESEARCH_PAGE_DESIGN.md §8.4 and §8.5.
//
// The reads are written as library questions (a `-- QX1. …` title, `-- param` lines, `{{name}}` blanks) and filled by
// js/library.js `fill`, so their values are checked and quoted exactly as a library question's are:
//
//     const sql = readSql("rows", { pair, from, to, include_incomplete, start_ms, end_ms }, { dates, pairs, families });
//
// They run in the browser only (never on Athena), so DuckDB's own SQL is allowed. Each filters pair_quotes and trades on `date`,
// so the views read only the days in range. Every read over pair_quotes or trades (count, rows, minutePrices, trades,
// stretches) leaves out the days Q9 flags incomplete (daily_quality.complete false), as Q2 does, unless its include_incomplete
// is yes: an incomplete day is out of the whole view unless "Include incomplete days" is on, and `count` counts exactly what
// `rows` returns over the range. tools/wasm/run_explorer.mjs runs them in DuckDB-WASM for tests/test_explorer_reads.py.
//
// The address: "#explorer/<pair>?from=…&to=…" and, only where they are not the defaults, direction, include_suspect and
// include_incomplete (the questions' own names), layers (the layers on, by name, comma-separated: "layers=opportunities,trades";
// "layers=" for none), asked (the longer range a Q1 row asked for, of which the days shown are the last MAX_DAYS:
// "asked=<from>..<to>", only in a link from Q1 that was trimmed) and view (the zoomed window, epoch ms: "view=<start>-<end>"). A
// part that cannot be used is dropped, said in `dropped`, and its default used, as Guided does.

import { estimateBytes, namedTables } from "./data.js";
import { THRESHOLD_BYTES } from "./engines.js";
import { FillError, fill, fillSegments, parse, resolveDefaults } from "./library.js";

/** The most days a view covers, counting both ends. */
export const MAX_DAYS = 7;
/** Every change is drawn when the whole range has at most this many rows of the pair... */
export const DETAIL_ROWS = 50_000;
/** ...or when the visible window is at most this long (2 hours); otherwise one point a minute. */
export const DETAIL_WINDOW_MS = 7_200_000;

const DAY_MS = 86_400_000;
const MIN_MS = 60_000;

// ---- the reads -----------------------------------------------------------------------------------------------------------

const PAIR = "-- param pair: pair | Pair | default:";
const DAYS = "-- param from: date | From | default: last\n-- param to: date | To | default: last";
const INCOMPLETE = "-- param include_incomplete: choice(no, yes) | Include incomplete days | default: no";
/** The filter that leaves out the days flagged incomplete unless include_incomplete is yes, for the table aliased `alias`
 *  (Q2's own). */
const completeDays = (alias) =>
  `({{include_incomplete}} = 'yes' OR ${alias}.date NOT IN (SELECT dq.date FROM daily_quality dq WHERE NOT dq.complete))`;

/** The explorer's six reads, each a Query of js/library.js `parse`. */
export const READS = {
  pairInfo: parse(`-- QX1. The pair's names and its days in the pairs file
-- row: one row: the pair's questions, family, rule status and rule note on its latest day in the pairs file, and the first and
--   last day it is there
-- data: pairs
${PAIR}
SELECT p.kalshi_question, p.poly_question, p.family, p.rule_status, p.rule_note, p.first_day, p.last_day
FROM (SELECT pr.*, min(pr.date) OVER () AS first_day, max(pr.date) OVER () AS last_day,
             row_number() OVER (ORDER BY pr.date DESC) AS latest
      FROM pairs pr
      WHERE pr.pair_id = {{pair}}) p
WHERE p.latest = 1`),

  count: parse(`-- QX2. The pair's rows in the range
-- row: one row: how many pair_quotes rows the pair has from From to To (holes and suspect rows too), the rows \`rows\` reads
--   over the whole range: days flagged incomplete are left out unless included
-- data: pair_quotes, daily_quality
${PAIR}
${DAYS}
${INCOMPLETE}
SELECT count(*) AS rows
FROM pair_quotes q
WHERE q.date BETWEEN {{from}} AND {{to}} AND q.pair_id = {{pair}}
  AND ${completeDays("q")}`),

  rows: parse(`-- QX3. The pair's rows in a window
-- row: one pair_quotes row of the pair that overlaps the window, from Window start up to Window end (epoch ms; by default
--   every row of the range), holes and suspect rows too, in time order; days flagged incomplete are left out unless included
-- data: pair_quotes, daily_quality
${PAIR}
${DAYS}
${INCOMPLETE}
-- param start_ms: number(0, 99999999999999) | Window start (ms) | default: 0
-- param end_ms: number(0, 99999999999999) | Window end (ms) | default: 99999999999999
SELECT q.ts_ms, q.dur_ms, q.covered, q.suspect, q.k_yes_bid, q.k_no_bid, q.p_yes_bid, q.p_no_bid,
       q.gap_pyes_kno_c, q.gap_pno_kyes_c, q.size_pyes_kno, q.size_pno_kyes, q.k_age_ms, q.p_age_ms
FROM pair_quotes q
WHERE q.date BETWEEN {{from}} AND {{to}} AND q.pair_id = {{pair}}
  AND ${completeDays("q")}
  AND q.ts_ms < {{end_ms}} AND q.ts_ms + q.dur_ms > {{start_ms}}
ORDER BY q.ts_ms, q.dur_ms`),

  minutePrices: parse(`-- QX4. The pair's prices at the end of each minute
-- row: one minute (UTC) with recorded time, the minutes Q2 shows: the four bids of the row in effect at the minute's last
--   recorded instant. Suspect rows and incomplete days are left out as Q2 leaves them out
-- data: pair_quotes, daily_quality
${PAIR}
${DAYS}
-- param include_suspect: choice(no, yes) | Include suspect rows | default: no
${INCOMPLETE}
WITH
-- the rows Q2 counts, each with its start in ms of the day (rows never cross midnight)
r AS (
  SELECT q.date, q.ts_ms % 86400000 AS s, q.dur_ms, q.k_yes_bid, q.k_no_bid, q.p_yes_bid, q.p_no_bid
  FROM pair_quotes q
  WHERE q.date BETWEEN {{from}} AND {{to}} AND q.pair_id = {{pair}} AND q.dur_ms > 0
    AND q.covered AND ({{include_suspect}} = 'yes' OR NOT q.suspect)
    AND ${completeDays("q")}),
-- each row once for every minute it overlaps: from the minute it starts in to the minute of its last millisecond
ov AS (SELECT r.*, unnest(range(r.s // 60000, (r.s + r.dur_ms - 1) // 60000 + 1)) AS m FROM r),
-- a pair's rows do not overlap, so in each minute the row that starts last holds the minute's last recorded instant
at_end AS (SELECT ov.* FROM ov QUALIFY row_number() OVER (PARTITION BY ov.date, ov.m ORDER BY ov.s DESC) = 1)
SELECT e.date || ' ' || lpad(CAST(e.m // 60 AS VARCHAR), 2, '0') || ':' || lpad(CAST(e.m % 60 AS VARCHAR), 2, '0') AS minute_utc,
       e.k_yes_bid, e.k_no_bid, e.p_yes_bid, e.p_no_bid
FROM at_end e
ORDER BY minute_utc`),

  trades: parse(`-- QX5. The trades of the pair's two markets
-- row: one trade of the pair's Kalshi market or Polymarket YES token (pairs.kalshi_ticker and pairs.poly_yes_token, from the
--   pair's row on the trade's day), at the venue's own time; days flagged incomplete are left out unless included
-- data: trades, pairs, daily_quality
${PAIR}
${DAYS}
${INCOMPLETE}
SELECT t.venue, t.ts_ms, t.yes_price, t.size, t.taker
FROM trades t
JOIN pairs p ON p.pair_id = {{pair}} AND p.date = t.date
            AND ((t.venue = 'kalshi' AND t.market = p.kalshi_ticker) OR (t.venue = 'poly' AND t.market = p.poly_yes_token))
WHERE t.date BETWEEN {{from}} AND {{to}}
  AND ${completeDays("t")}
ORDER BY t.ts_ms, t.venue, t.trade_id`),

  stretches: parse(`-- QX6. The pair's holes and suspect stretches
-- row: one stretch of the pair's rows of one kind, hole (covered false) or suspect (covered, suspect true): consecutive rows of
--   the kind are one stretch when each starts where the one before it ends (a row with no length is skipped); days flagged
--   incomplete are left out unless included
-- data: pair_quotes, daily_quality
${PAIR}
${DAYS}
${INCOMPLETE}
WITH r AS (
  SELECT CASE WHEN NOT q.covered THEN 'hole' WHEN q.suspect THEN 'suspect' END AS kind, q.ts_ms, q.dur_ms
  FROM pair_quotes q
  WHERE q.date BETWEEN {{from}} AND {{to}} AND q.pair_id = {{pair}} AND q.dur_ms > 0
    AND ${completeDays("q")}),
-- a row starts a stretch unless the row before it is of the same kind and ends where it starts
marked AS (
  SELECT r.*, CASE WHEN lag(r.kind) OVER w = r.kind AND lag(r.ts_ms + r.dur_ms) OVER w = r.ts_ms THEN 0 ELSE 1 END AS starts
  FROM r
  WINDOW w AS (ORDER BY r.ts_ms, r.dur_ms)),
numbered AS (
  SELECT m.*, sum(m.starts) OVER (ORDER BY m.ts_ms, m.dur_ms ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS stretch
  FROM marked m)
SELECT n.kind, min(n.ts_ms) AS start_ms, max(n.ts_ms + n.dur_ms) AS end_ms
FROM numbered n
WHERE n.kind IS NOT NULL
GROUP BY n.kind, n.stretch
ORDER BY start_ms`),
};

/** The SQL of the read `name` with `values` (a FillError for a value that cannot be used). `world` is {dates: [first, last]
 *  day with results, pairs, families}. */
export function readSql(name, values, world) {
  return fill(READS[name], values, world.dates, world.pairs);
}

/** The tables of the questions the explorer runs (their `data:` lines): Q2 on every Draw (the minute view and the zoom strip),
 *  Q3 for the Opportunities layer, Q7a for the Maker fills layer. */
const QUESTION_TABLES = {
  q02_gap_by_minute: ["pair_quotes", "daily_quality"],
  q03_opportunities: ["episodes", "pairs", "daily_quality"],
  q07a_maker_fills: ["maker_fills_live", "pairs", "daily_quality"],
};

/** The tables a Draw reads for `state`: the reads (trades only with their layer), Q2, and the layers' questions. */
function drawnTables(state) {
  const layers = { ...DEFAULT_LAYERS, ...state.layers };
  const reads = Object.entries(READS).filter(([name]) => name !== "trades" || layers.trades).map(([, query]) => query.body);
  const tables = [...reads.flatMap(namedTables), ...QUESTION_TABLES.q02_gap_by_minute];
  if (layers.opportunities) tables.push(...QUESTION_TABLES.q03_opportunities);
  if (layers.fills) tables.push(...QUESTION_TABLES.q07a_maker_fills);
  return [...new Set(tables)];
}

// ---- days and times ------------------------------------------------------------------------------------------------------

const UTC_TEXT = /^([0-9]{4})-([0-9]{2})-([0-9]{2}) ([0-9]{2}):([0-9]{2})(?::([0-9]{2}))?$/;

/** Epoch ms of a UTC time written "yyyy-mm-dd hh:mm" or "yyyy-mm-dd hh:mm:ss" (the tables' and questions' text times), read as
 *  UTC whatever the browser's zone (Date would read it as local time); NaN for any other text. */
export function utcMs(text) {
  const m = UTC_TEXT.exec(typeof text === "string" ? text : "");
  return m ? Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]), Number(m[4]), Number(m[5]), Number(m[6] ?? 0)) : NaN;
}

const dayStart = (day) => utcMs(`${day} 00:00`);
const dayOf = (ms) => new Date(ms).toISOString().slice(0, 10);
const addDays = (day, n) => dayOf(dayStart(day) + n * DAY_MS);
/** How many days from `from` to `to`, counting both. */
const daysCovered = (from, to) => Math.round((dayStart(to) - dayStart(from)) / DAY_MS) + 1;

/** The window `view` ({startMs, endMs}) cut to the days from `from` to `to` (a window can only be inside the days drawn); null
 *  when none of it is in them, or for no window. */
export function viewWithin(view, from, to) {
  if (!view) return null;
  const startMs = Math.max(view.startMs, dayStart(from));
  const endMs = Math.min(view.endMs, dayStart(to) + DAY_MS);
  return startMs < endMs ? { startMs, endMs } : null;
}

// ---- the address ---------------------------------------------------------------------------------------------------------

/** The explorer's filters besides the pair, as a library question declares them: the address's values are checked by `fill`'s
 *  own rules and messages, and the dates default to the latest day ("last"). */
const FILTERS = parse(`-- QX0. The explorer's filters
${DAYS}
-- param direction: choice(both, P_YES+K_NO, P_NO+K_YES) | Direction | default: both
-- param include_suspect: choice(no, yes) | Include suspect rows | default: no
-- param include_incomplete: choice(no, yes) | Include incomplete days | default: no
SELECT 1`);
const SWITCHES = ["direction", "include_suspect", "include_incomplete"];
const SWITCH_DEFAULTS = Object.fromEntries(FILTERS.params.filter((p) => SWITCHES.includes(p.name)).map((p) => [p.name, p.default]));

const LAYERS = ["opportunities", "fills", "trades"];
const DEFAULT_LAYERS = { opportunities: true, fills: true, trades: false };

/** The message about one filter's values that cannot be used, or null (the library's check). */
function problemOf(values, world) {
  const params = FILTERS.params.filter((p) => Object.hasOwn(values, p.name));
  try {
    fillSegments({ params, body: params.map((p) => `{{${p.name}}}`).join(" ") }, values, world.dates, world.pairs, world.families);
    return null;
  } catch (e) {
    if (e instanceof FillError) return e.message;
    throw e;
  }
}

const ADDRESS = /^#?explorer(?:\/([^?]*))?(?:\?(.*))?$/s;
const ASKED = /^([0-9]{4}-[0-9]{2}-[0-9]{2})\.\.([0-9]{4}-[0-9]{2}-[0-9]{2})$/;

/** The range Q1 asked for, {from, to}, from the text of `asked=` ("<from>..<to>"), when the days from `from` to `to` are its last
 *  MAX_DAYS (so it is longer); null when it cannot be used. */
function askedRange(text, from, to) {
  const m = ASKED.exec(text);
  if (!m || dayOf(dayStart(m[1])) !== m[1] || m[2] !== to || !(m[1] < from) || from !== addDays(to, -(MAX_DAYS - 1))) return null;
  return { from: m[1], to: m[2] };
}

/** What an explorer address asks for: {pair, from, to, direction, include_suspect, include_incomplete, layers, view, asked,
 *  dropped}. `pair` is null when there is none (or it is not in the pairs file); the dates default to the latest day with
 *  results; `layers` is {opportunities, fills, trades}; `view` is {startMs, endMs} or null; `asked` is the longer range Q1 asked
 *  for, {from, to}, or null; `dropped` says (in words) each part that could not be used, whose default is used instead: an
 *  unknown pair, a value the library refuses (a date outside the data, a direction that is not one of the three), To before
 *  From, more than MAX_DAYS days, a view outside the days, an asked range whose last MAX_DAYS days are not the days shown, an
 *  unknown name. */
export function parseExplorerHash(hash, world) {
  const defaults = resolveDefaults(FILTERS, world.dates[1], world.dates[0]);
  const state = { pair: null, from: defaults.from, to: defaults.to, ...SWITCH_DEFAULTS, layers: { ...DEFAULT_LAYERS }, view: null,
                  asked: null, dropped: [] };
  const m = ADDRESS.exec(hash ?? "");
  if (!m) return state;
  const decode = (text) => { try { return decodeURIComponent(text); } catch { return null; } };

  const pair = decode(m[1] ?? "");
  if (pair === null) state.dropped.push(`the pair ${m[1]} could not be read`);
  else if (pair !== "") {
    if (new Set(world.pairs).has(pair)) state.pair = pair;
    else state.dropped.push(`the pair "${pair}" is not in the pairs file (in the address)`);
  }

  let view = null;
  let asked = null;
  for (const part of (m[2] ?? "").split("&")) {
    if (part === "") continue;
    const at = part.indexOf("=");
    const name = decode(at < 0 ? part : part.slice(0, at));
    const value = decode(at < 0 ? "" : part.slice(at + 1));
    if (name === null || value === null) {
      state.dropped.push(`${part} could not be read`);
    } else if (name === "from" || name === "to" || SWITCHES.includes(name)) {
      const problem = problemOf({ [name]: value }, world);
      if (problem === null) state[name] = value;
      else state.dropped.push(`${problem} (${name}=${value} in the address)`);
    } else if (name === "layers") {
      const names = value === "" ? [] : value.split(",");
      state.layers = Object.fromEntries(LAYERS.map((layer) => [layer, names.includes(layer)]));
      for (const unknown of names.filter((n) => !LAYERS.includes(n))) state.dropped.push(`there is no layer "${unknown}" (in the address)`);
    } else if (name === "view") {
      const v = /^([0-9]{1,15})-([0-9]{1,15})$/.exec(value);
      view = { text: value, startMs: v ? Number(v[1]) : NaN, endMs: v ? Number(v[2]) : NaN };
    } else if (name === "asked") {
      asked = value;
    } else if (name !== "") {
      state.dropped.push(`${name} is not part of an explorer address`);
    }
  }

  const days = daysCovered(state.from, state.to);
  const order = problemOf({ from: state.from, to: state.to }, world);
  if (order !== null || days > MAX_DAYS) {
    state.dropped.push(order !== null ? `${order} (in the address)`
      : `From ${state.from} to To ${state.to} is ${days} days; the explorer shows at most ${MAX_DAYS} (in the address)`);
    state.from = defaults.from;
    state.to = defaults.to;
  }

  if (view !== null) {
    state.view = viewWithin(view, state.from, state.to);
    if (state.view === null) state.dropped.push(`view=${view.text} is not a window inside ${state.from} to ${state.to} (in the address)`);
  }
  if (asked !== null) {
    state.asked = askedRange(asked, state.from, state.to);
    if (state.asked === null) {
      state.dropped.push(`asked=${asked} is not a range of more than ${MAX_DAYS} days whose last ${MAX_DAYS} are ${state.from} to ` +
                         `${state.to} (in the address)`);
    }
  }
  return state;
}

/** A value as the address writes it: encodeURIComponent's, with commas left as they are (they are allowed in an address). */
const encode = (value) => encodeURIComponent(value).replaceAll("%2C", ",");

/** The address of `state` (parseExplorerHash's shape): `from` and `to` always, every other value only when it is not the
 *  default. */
export function explorerHash(state) {
  const parts = [`from=${encode(state.from)}`, `to=${encode(state.to)}`];
  for (const name of SWITCHES) {
    if (state[name] !== undefined && state[name] !== SWITCH_DEFAULTS[name]) parts.push(`${name}=${encode(state[name])}`);
  }
  const layers = { ...DEFAULT_LAYERS, ...state.layers };
  if (LAYERS.some((layer) => Boolean(layers[layer]) !== DEFAULT_LAYERS[layer])) {
    parts.push(`layers=${LAYERS.filter((layer) => layers[layer]).join(",")}`);
  }
  if (state.asked) parts.push(`asked=${encode(state.asked.from)}..${encode(state.asked.to)}`);
  if (state.view) parts.push(`view=${Math.round(state.view.startMs)}-${Math.round(state.view.endMs)}`);
  return `#explorer${state.pair ? "/" + encode(state.pair) : ""}?${parts.join("&")}`;
}

// ---- the range and the detail rule ---------------------------------------------------------------------------------------

/** Why the explorer cannot draw `state`'s days, or null: more than MAX_DAYS days, or a download (js/data.js `estimateBytes`
 *  over the tables of the reads and of the layers that are on) above the browser threshold. Both messages start "Choose fewer
 *  days": the explorer never moves to Athena. */
export function rangeProblem(state, manifest) {
  const days = daysCovered(state.from, state.to);
  if (days > MAX_DAYS) {
    return `Choose fewer days: the explorer shows at most ${MAX_DAYS} days at a time, and ${state.from} to ${state.to} is ${days}.`;
  }
  const bytes = estimateBytes(manifest, drawnTables(state), state.from, state.to);
  if (bytes > THRESHOLD_BYTES) {
    return `Choose fewer days: these days would download about ${Math.round(bytes / 1e6)} MB, ` +
           `more than the ${Math.round(THRESHOLD_BYTES / 1e6)} MB your browser can take.`;
  }
  return null;
}

/** Whether to draw every change (true) or one point a minute: every change when the whole range has at most DETAIL_ROWS rows of
 *  the pair, or when the visible window is at most DETAIL_WINDOW_MS long. */
export function useDetail({ totalRows, windowMs }) {
  return totalRows <= DETAIL_ROWS || windowMs <= DETAIL_WINDOW_MS;
}

// ---- the layers ----------------------------------------------------------------------------------------------------------

/** The filter values of the questions the explorer draws, for `state`; every other filter stays at its default (Q3's 1k budget,
 *  Q7a's pessimistic model and 1000 ms). Q3 starts the day before From (never before `dates[0]`, the first day with results):
 *  it lists an opportunity under the day it started, and one that started the day before can run into the range. */
export function layerValues(state, dates) {
  const { pair, from, to, include_suspect, include_incomplete } = state;
  const before = addDays(from, -1);
  return {
    q02_gap_by_minute: { pair, from, to, include_suspect, include_incomplete },
    q03_opportunities: { pair, from: before < dates[0] ? dates[0] : before, to, include_incomplete },
    q07a_maker_fills: { pair, from, to, include_incomplete },
  };
}

// ---- the row links -------------------------------------------------------------------------------------------------------

/** The state of a window [startMs, endMs): its days (cut to the days with results and to MAX_DAYS from its first) and the view,
 *  cut to those days. */
function windowed(base, startMs, endMs, dates) {
  let from = dayOf(startMs);
  if (from < dates[0]) from = dates[0];
  if (from > dates[1]) from = dates[1];
  let to = dayOf(endMs - 1);
  if (to > dates[1]) to = dates[1];
  if (to < from) to = from;
  if (daysCovered(from, to) > MAX_DAYS) to = addDays(from, MAX_DAYS - 1);
  return { ...base, from, to, view: viewWithin({ startMs, endMs }, from, to) };
}

/** The explorer address for a row of a question's result (`columns` and `row`, as the results table holds them), with the
 *  question's filter `values`; null for a question other than Q1, Q2, Q3 and Q7a, or a row without its pair or time:
 *   - Q1: the question's From and To, the last MAX_DAYS days of them (when that trims them, the range it asked for goes in the
 *     address as `asked`, for the explorer's status line to say), with its direction and switches;
 *   - Q2: the minute, from 30 minutes before it to 30 minutes after it (the pair is the question's);
 *   - Q3: the opportunity in its direction, from 5 minutes before `start_utc` to 5 minutes after `end_utc`;
 *   - Q7a: the fill, from 5 minutes before `fill_utc` to 5 minutes after.
 *  `dates` is [first, last] day with results: a window's days are cut to them. */
export function exploreLink(qid, columns, row, values, dates) {
  const cell = (name) => {
    const j = columns.indexOf(name);
    return j < 0 || row[j] === null || row[j] === undefined ? null : String(row[j]);
  };
  const base = { include_incomplete: values.include_incomplete, layers: DEFAULT_LAYERS };
  let state = null;
  if (qid === "q01_gap_overview") {
    if (!values.from || !values.to) return null;
    const trimmed = addDays(values.to, -(MAX_DAYS - 1));
    const cut = values.from < trimmed;
    state = { ...base, pair: cell("pair_id"), from: cut ? trimmed : values.from, to: values.to, view: null,
              asked: cut ? { from: values.from, to: values.to } : null, direction: values.direction, include_suspect: values.include_suspect };
  } else if (qid === "q02_gap_by_minute") {
    const t = utcMs(cell("minute_utc"));
    if (Number.isNaN(t)) return null;
    const own = { ...base, pair: values.pair ?? null, include_suspect: values.include_suspect };
    state = windowed(own, t - 30 * MIN_MS, t + MIN_MS + 30 * MIN_MS, dates);                     // the minute is [t, t + 1 min)
  } else if (qid === "q03_opportunities") {
    const start = utcMs(cell("start_utc"));
    const end = utcMs(cell("end_utc"));
    if (Number.isNaN(start) || Number.isNaN(end)) return null;
    state = windowed({ ...base, pair: cell("pair_id"), direction: cell("direction") ?? undefined }, start - 5 * MIN_MS,
                     end + 5 * MIN_MS, dates);
  } else if (qid === "q07a_maker_fills") {
    const t = utcMs(cell("fill_utc"));
    if (Number.isNaN(t)) return null;
    state = windowed({ ...base, pair: cell("pair_id") }, t - 5 * MIN_MS, t + 5 * MIN_MS, dates);
  }
  return state && state.pair ? explorerHash(state) : null;
}
