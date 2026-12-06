// Guided mode: pick one of the library's questions in the list on the left, set its filters, see the SQL that will run (the
// filled values marked), run it and read the table. Layout A of the mockups: the list in #rail, the question, its filters
// beside the SQL, the engine line and the results in #main.
//
// The address is the question, its dates and the other filters that differ from their defaults: "#guided/q01_gap_overview?
// from=2026-11-20&to=2026-12-02&min_gap_c=5", "#guided/all" for the All questions page. The page keeps it up to date (without
// a new history entry), and opens an address from outside (a link, Back) with `parseHash`: a question or a value it cannot
// use is dropped, said so on the page, and the defaults are used.
//
// Everything before "the screens" is pure (no DOM), so Node tests it (infra/site/test/guided.test.mjs).

import { askInPlainEnglish } from "./assistant.js";
import { estimateBytes, namedTables } from "./data.js";
import { cardModel, mountDetails, questionNumber, renderAllQuestions } from "./details.js";
import { copyOnClick, el } from "./dom.js";
import { pickEngine, runAthena } from "./engines.js";
import { exploreLink } from "./explore-data.js";
import { FillError, fillSegments, resolveDefaults } from "./library.js";
import { renderResults } from "./results.js";

// ---- the list ------------------------------------------------------------------------------------------------------------

/** The groups of the list, in the order of the page; a group the page does not know goes after them. */
export const GROUP_ORDER = ["Taker gaps", "Quotes", "Maker", "Activity and data"];

/** [{group, items: [{id, short, title}]}] of the index's questions (js/library.js `loadLibrary`'s `index`), in the index's order. */
export function groupQueries(index) {
  const groups = new Map(GROUP_ORDER.map((group) => [group, []]));
  for (const { id, short, title, group } of index.queries) {
    if (!groups.has(group)) groups.set(group, []);
    groups.get(group).push({ id, short, title });
  }
  return [...groups].filter(([, items]) => items.length > 0).map(([group, items]) => ({ group, items }));
}

/** The text of a question in the list: "Q4 Survival". */
export function railLabel(item) {
  return `${questionNumber(item.title)} ${item.short}`;
}

// ---- the address ---------------------------------------------------------------------------------------------------------

export const ALL_QUESTIONS_HASH = "#guided/all";

/** The address of a question with its filters: `from` and `to` whenever `values` has them (the dates a default stands for move with
 *  each new day, so a link must name them to reproduce a result), every other value only when it differs from `defaults` (all of
 *  them when there are none). */
export function hashFor(qid, values = {}, defaults = {}) {
  const written = Object.entries(values).filter(([name, value]) =>
    name === "from" || name === "to" || !(Object.hasOwn(defaults, name) && defaults[name] === value));
  const query = written.map(([name, value]) => `${encodeURIComponent(name)}=${encodeURIComponent(value)}`).join("&");
  return `#guided/${qid}${query === "" ? "" : "?" + query}`;
}

/** The message about a filter value that cannot be used, or null. Asks the library, so the rules are the ones `fill` applies. */
function valueProblem(param, value, dates, pairs, families) {
  try {
    fillSegments({ params: [param], body: `{{${param.name}}}` }, { [param.name]: value }, dates, pairs, families);
    return null;
  } catch (e) {
    if (e instanceof FillError) return e.message;
    throw e;
  }
}

const ADDRESS = /^#?(guided|sql)?(?:\/([^?]*))?(?:\?(.*))?$/s;
const decode = decodeURIComponent;

/** What an address asks for: {mode: "guided" | "sql", page: "question" | "all", qid, values, dropped}. `values` are the filter
 *  values of the address that can be used; `dropped` says (in words) which parts could not be: an unknown question (Q1 is then
 *  opened, with none of the address's filters), a filter the question does not have, a value that is no longer valid (a pair
 *  that has left the list, a date outside the data, text where a number goes). `library` is `loadLibrary`'s result. */
export function parseHash(hash, library, dates, pairs, families) {
  const m = ADDRESS.exec(hash ?? "");
  const mode = m?.[1] ?? "guided";
  const none = { mode, page: "question", qid: null, values: {}, dropped: [] };
  if (mode === "sql") return none;
  let id = m?.[2] ?? "";
  try { id = decode(id); } catch { /* an id that cannot be read is an id that is not there */ }
  if (id === "all") return { ...none, page: "all" };
  const first = library.index.queries[0]?.id ?? null;
  if (id !== "" && !library.queries.has(id)) {
    return { ...none, qid: first, dropped: [`question "${id}" is not in the library`] };
  }
  const qid = id === "" ? first : id;
  const query = library.queries.get(qid);
  const values = {};
  const dropped = [];
  for (const part of (m?.[3] ?? "").split("&")) {
    if (part === "") continue;
    const at = part.indexOf("=");
    const rawName = at < 0 ? part : part.slice(0, at);
    const rawValue = at < 0 ? "" : part.slice(at + 1);
    let name;
    let value;
    try {
      name = decode(rawName);
      value = decode(rawValue);
    } catch {
      dropped.push(`${rawName}=${rawValue} could not be read`);
      continue;
    }
    if (name === "") continue;
    const param = query.params.find((p) => p.name === name);
    if (!param) {
      dropped.push(`${name} is not a filter of ${questionNumber(query.title)}`);
      continue;
    }
    const problem = valueProblem(param, value, dates, pairs, families);
    if (problem === null) values[name] = value;
    else {
      delete values[name];
      dropped.push(`${problem} (${name}=${value} in the address)`);
    }
  }
  return { ...none, qid, values, dropped };
}

// ---- the filter form -----------------------------------------------------------------------------------------------------

const option = (value, label = value) => ({ value, label });

/** What the form shows for each filter of `query`: {name, label, type} and by type min and max (a date's are the first and last
 *  day with data, a number's its limits) and step, or `options` [{value, label}] for choice, pair and family. A pair or family
 *  list offers "all" only when the filter's default is all; one with no default starts at "Choose a pair…" (a value is required). */
export function fieldSpecs(query, { dates, pairs, families }) {
  return query.params.map((p) => {
    const base = { name: p.name, label: p.label };
    if (p.kind === "date") return { ...base, type: "date", min: dates[0], max: dates[1] };
    if (p.kind === "number") return { ...base, type: "number", min: p.lo, max: p.hi, step: "any" };
    if (p.kind === "choice") return { ...base, type: "choice", options: p.choices.map((c) => option(c)) };
    if (p.kind === "pair" || p.kind === "family") {
      const lead = p.default === "all" ? [option("all")] : p.default === "" ? [option("", `Choose a ${p.kind}…`)] : [];
      return { ...base, type: p.kind, options: [...lead, ...(p.kind === "pair" ? pairs : families).map((v) => option(v))] };
    }
    return { ...base, type: "text" };
  });
}

// ---- the SQL that will run -----------------------------------------------------------------------------------------------

const BLANK = { date: "choose a date", number: "enter a number" };

/** What the SQL shows where a required pair or family filter has no value yet. */
export const CHOOSE = { pair: "‹choose a pair›", family: "‹choose a family›" };

/** {segments, sql, error} for the filters as the form holds them (`values`: every filter's value as text). `segments` are
 *  js/library.js `fillSegments`' pieces ({text, param}: `param` names the filter a piece fills, null for the query's own text)
 *  and `sql` is exactly `fill`'s text; or `error` is the message about the filter that cannot be used, with no SQL. A required
 *  pair or family filter that has no value yet (Q2's pair) is the one case with both: `error` says the value is required, `sql` is
 *  null (nothing can run), and `segments` show the query with a `blank` piece ({text: "‹choose a pair›", param, blank: true}) where
 *  the value goes, so long as every other filter can be used (another problem is shown as it is, with no SQL). */
export function liveSql(query, values, { dates, pairs, families }) {
  const failed = (error) => ({ segments: null, sql: null, error });
  const send = {};
  const unchosen = [];                                     // required pair and family filters with no value yet
  for (const p of query.params) {
    if (!Object.hasOwn(values, p.name)) continue;
    const value = String(values[p.name]);
    if (value.trim() === "" && p.kind in BLANK) return failed(`${p.label}: ${BLANK[p.kind]}`);
    if (value === "" && p.default === "" && (p.kind === "pair" || p.kind === "family")) {
      unchosen.push(p);
      continue;
    }
    send[p.name] = value;
  }
  try {
    if (unchosen.length > 0) {
      // The other filters are checked as the library checks them; each unchosen one stands as a text filter (its value is never
      // used: its piece is the blank). No pair is picked for the user.
      const blanks = new Set(unchosen.map((p) => p.name));
      const shadow = { ...query, params: query.params.map((p) => (blanks.has(p.name) ? { ...p, kind: "text", default: "" } : p)) };
      const kinds = new Map(unchosen.map((p) => [p.name, p.kind]));
      const segments = fillSegments(shadow, send, dates, pairs, families)
        .map((s) => (blanks.has(s.param) ? { text: CHOOSE[kinds.get(s.param)], param: s.param, blank: true } : s));
      return { segments, sql: null, error: `${unchosen[0].label}: a value is required` };
    }
    const segments = fillSegments(query, send, dates, pairs, families);
    return { segments, sql: segments.map((s) => s.text).join(""), error: null };
  } catch (e) {
    if (e instanceof FillError) return failed(e.message);
    throw e;
  }
}

/** Whether Run, Copy, "Open in SQL mode" and "Ask in plain English" can be used for `liveSql`'s answer: only with SQL that can run
 *  (not while a required filter waits for its value, though its SQL is shown). */
export function canRun(live) {
  return live.sql !== null;
}

// ---- where it will run ---------------------------------------------------------------------------------------------------

/** {tables, from, to, bytes, auto, engine, forced} for `sql` with the filters `values`: the tables it names, the days of its own
 *  From and To (the large tables are read over those only; a question without them reads every day), the bytes the browser would
 *  download, the engine Auto picks, the engine that will run and `forced`, the user's choice ("browser", "athena" or null for
 *  Auto), which stays until the user picks Auto, also where it is what Auto would pick. `entry` is the question's line of the
 *  index (its engine note). */
export function engineChoice({ manifest, query, entry, sql, values, forced }) {
  const tables = namedTables(sql);
  const dated = (name) => (query.params.some((p) => p.name === name && p.kind === "date") ? values[name] : undefined);
  const from = dated("from");
  const to = dated("to");
  const bytes = estimateBytes(manifest, tables, from, to);
  return { tables, from, to, bytes, ...pickEngine({ bytes, note: entry?.engine_note, forced }) };
}

/** "under 1 MB", "about 6 MB", "about 1.2 GB". */
export function sizeText(bytes) {
  if (bytes < 500_000) return "under 1 MB";
  if (bytes < 999_500_000) return `about ${Math.round(bytes / 1e6)} MB`;
  const gb = bytes / 1e9;
  return `about ${gb < 9.95 ? gb.toFixed(1) : Math.round(gb)} GB`;
}

/** The engine line under the filters, {text, switchTo, switchText, autoText}: where it will run and why, the switch to the other
 *  engine, and (only once the user has chosen one) the way back to Auto. */
export function engineText(choice, entry) {
  const reads = `reads ${sizeText(choice.bytes)}`;
  const autoText = choice.forced ? "back to automatic" : null;
  if (choice.engine === "browser") {
    return { text: `Your browser · ${reads}${choice.forced ? " (your choice)" : ""}`, switchTo: "athena", switchText: "use Athena", autoText };
  }
  const why = choice.forced ? "your choice" : entry?.engine_note === "athena" ? "this question is too heavy for the browser" : `${reads}, too much for the browser`;
  return { text: `Athena · ${why}`, switchTo: "browser", switchText: "use your browser", autoText };
}

// ---- the run: token, abort, stale ------------------------------------------------------------------------------------------

export const CHANGED_NOTE = "The filters changed since this result: Run again to update it.";

/** Whether two sets of filter values are the same. */
export function sameValues(a, b) {
  const names = new Set([...Object.keys(a), ...Object.keys(b)]);
  return [...names].every((name) => a[name] === b[name]);
}

/** The run of one question on screen, without the DOM: which result may be drawn, and when the table on screen is out of date.
 *  `runner` is the page's Runner (js/engines.js): a run takes a token, and a result is drawn only while the token is current, so
 *  another question or mode (which takes a new token) or a newer run drops it. Each run owns an AbortController whose signal goes
 *  to the work (Athena cancels its query on it). `ui` is {setStatus(text), setStale(on), draw(result), clear(), failed(error),
 *  running(on)}; `watch(guard)` starts listening for the address changing (it calls `guard`) and returns the function that stops;
 *  `changedNote` is what the status line says while the table on screen was made with other values (SQL mode words it its own way).
 *
 *    session.start(values, work)    work({signal, stale, guard, status}) gives the Result (it may return early when `stale()`)
 *    session.edited(values)         the filters changed: a table made with other values is marked, with a note
 *    session.cancel()               aborts the run, drops what comes later, clears the table, says "Cancelled."
 *
 *  `start` resolves to {outcome: "done" | "stale" | "failed", error?}: "stale" means nothing was drawn (replaced, cancelled, or the
 *  user moved on). The table is judged against the filters as they are when it arrives, so one edited during a long run is marked. */
export function createRunSession({ runner, ui, watch = () => () => {}, changedNote = CHANGED_NOTE }) {
  let active = null;                                      // the run in progress: {token, controller}
  let drawn = false;                                      // a result is on screen
  let shown = null;                                       // the values it was made with
  let now = {};                                           // the values the filters hold
  let noted = false;                                      // the status line says the filters changed

  /** Marks the table on screen when the filters are not the ones it was made with; not while a run is on its way (the table is
   *  dimmed, and judged when the run arrives). */
  const mark = () => {
    if (!drawn || active !== null) return;
    const old = !sameValues(shown, now);
    ui.setStale(old);
    if (old) {
      ui.setStatus(changedNote);
      noted = true;
    } else if (noted) {
      ui.setStatus("");
      noted = false;
    }
  };

  return {
    get running() { return active !== null; },

    edited(values) {
      now = { ...values };
      mark();
    },

    async start(values, work) {
      active?.controller.abort();                         // a new Run replaces the one still going
      const controller = new AbortController();
      const mine = { token: runner.next(), controller };
      active = mine;
      const ran = { ...values };                          // as they are now: the page goes on changing the object it passes
      now = { ...ran };
      noted = false;
      const stale = () => !runner.isCurrent(mine.token);  // the user has moved on: another run, another question, another mode
      const guard = () => { if (stale()) controller.abort(); };
      const unwatch = watch(guard);
      ui.setStale(true);
      ui.running(true);
      try {
        const result = await work({ signal: controller.signal, stale, guard, status: (text) => { if (!stale()) ui.setStatus(text); } });
        if (stale()) return { outcome: "stale" };
        active = null;
        drawn = true;
        shown = ran;
        ui.draw(result);
        ui.setStatus("");
        mark();
        return { outcome: "done" };
      } catch (error) {
        if (stale() || controller.signal.aborted) return { outcome: "stale" };
        active = null;
        drawn = false;
        ui.clear();
        ui.failed(error);
        return { outcome: "failed", error };
      } finally {
        unwatch();
        if (active === mine) active = null;
        ui.running(active !== null);
      }
    },

    cancel() {
      if (active === null) return false;
      active.controller.abort();
      runner.next();                                      // whatever the browser still gives back is dropped
      active = null;
      drawn = false;
      ui.clear();
      ui.setStatus("Cancelled.");
      ui.running(false);
      return true;
    },
  };
}

/** The work of one run, for `createRunSession`'s `start`: the Result of `sql` on `engine` ("browser" or "athena"). `tables` and the days
 *  `from` and `to` make the browser's views, and the query runs on them with nothing else in between (`Browser.runWith`: another run's
 *  views cannot slip in before this query); Athena runs `sql` as it is, through `ctx.fetch`. `handles` is what `start` hands the work:
 *  `status(text)` for the line under the form, `guard()` which aborts the run when the user has moved on (called for every state
 *  Athena's poll reports) and `stale()`, checked by the browser before its views, between them and before the query (a view can take
 *  long), so nothing more is made or run for a user who left. `athena` is `runAthena` (a test passes a fake). One copy for both modes:
 *  a fix to this protocol must reach them both. */
export async function runOn(ctx, { engine, sql, tables, from, to }, { signal, stale, guard, status }, athena = runAthena) {
  if (engine === "athena") {
    status("Starting on Athena…");
    return athena(sql, { fetch: ctx.fetch, signal, onState: (state) => { guard(); status(`Athena: ${state.toLowerCase()}…`); } });
  }
  status("Running in your browser…");
  return ctx.browser.runWith(ctx.manifest, tables, from, to, sql, { stale });
}

// ---- Explore links -------------------------------------------------------------------------------------------------------

/** `renderResults`' `rowLink` for `result`, the Result of question `qid` run with filters `values` (the ones it was made with,
 *  not the form's now): each row gets "Explore ▸" to the explorer (js/explore-data.js `exploreLink`), a row without its pair or
 *  time none. null when no row has a link (a question the explorer does not know, no rows), so the table has no empty column.
 *  `dates` is [first, last] day with results. */
export function exploreRowLink(qid, result, values, dates) {
  const rowLink = (row) => {
    const href = exploreLink(qid, result.columns, row, values, dates);
    return href && { text: "Explore ▸", href };
  };
  return result.rows.some(rowLink) ? rowLink : null;
}

// ---- Open in SQL mode ----------------------------------------------------------------------------------------------------

/** Hands `sql` to SQL mode and goes there: SQL mode's own `ctx.openInSql(sql, range, engine)` once there is one; until then the SQL,
 *  the range and the engine are kept in `ctx.pendingSql`, `ctx.pendingRange` and `ctx.pendingEngine` for it and the address goes to
 *  #sql. `range` is {from, to}: the days the question reads, so SQL mode reads the same days (its own range is the last 7 days with
 *  data). `engine` ("browser" or "athena", or null to leave SQL mode's engine as it is) becomes SQL mode's chosen engine. */
export function openInSql(ctx, sql, range, engine = null) {
  if (typeof ctx.openInSql === "function") {
    ctx.openInSql(sql, range, engine);
    return;
  }
  ctx.pendingSql = sql;
  ctx.pendingRange = range;
  ctx.pendingEngine = engine;
  ctx.navigate("#sql");
}

/** The engine SQL mode is set to when a question is opened there: for a question with an engine note (Q6 and Q8, too heavy for the
 *  browser) the engine guided mode would run it on (Athena, unless the user chose the browser), so SQL mode does not run it in the
 *  browser on Auto; null for any other question (SQL mode keeps its own engine). `choice` is `engineChoice`'s. */
export function handOverEngine(entry, choice) {
  return entry?.engine_note === "athena" ? choice.engine : null;
}

// ---- the screens ---------------------------------------------------------------------------------------------------------

/** The list of questions in `rail`: the All questions link, then each group with its questions (a link and an ⓘ button each). */
function buildRail(doc, rail, groups, currentId, onAllPage) {
  const all = el(doc, "a", { className: "all", href: ALL_QUESTIONS_HASH }, el(doc, "span", {}, "☰ "), "All questions");
  all.firstChild.setAttribute("aria-hidden", "true");
  if (onAllPage) all.setAttribute("aria-current", "page");
  const nodes = [all];
  for (const { group, items } of groups) {
    nodes.push(el(doc, "div", { className: "grp" }, group));
    for (const item of items) {
      const link = el(doc, "a", { className: "ql", href: `#guided/${item.id}` }, railLabel(item));
      const info = el(doc, "button", { type: "button", className: "i", title: "Details" }, "ⓘ");
      info.setAttribute("aria-label", `Details of ${questionNumber(item.title)}`);
      const row = el(doc, "div", { className: item.id === currentId ? "q on" : "q" }, link, info);
      row.dataset.qid = item.id;
      if (item.id === currentId) link.setAttribute("aria-current", "page");
      nodes.push(row);
    }
  }
  rail.replaceChildren(...nodes);
}

/** A button that opens and closes `content` under it: "Label ▸" closed, "Label ▾" open. */
function disclosure(doc, label, content) {
  const button = el(doc, "button", { type: "button", className: "linkbtn" }, `${label} ▸`);
  button.setAttribute("aria-expanded", "false");
  const body = el(doc, "div", { className: "more", hidden: true }, content);
  button.addEventListener("click", () => {
    const opening = body.hidden;
    body.hidden = !opening;
    button.textContent = `${label} ${opening ? "▾" : "▸"}`;
    button.setAttribute("aria-expanded", String(opening));
  });
  return { button, body };
}

/** The input or select for one field of `fieldSpecs`, holding `value`. */
function makeControl(doc, spec, value) {
  const control = spec.options
    ? el(doc, "select", {}, ...spec.options.map((o) => el(doc, "option", { value: o.value }, o.label)))
    : el(doc, "input", { type: spec.type === "text" ? "text" : spec.type });      // the type first: it decides what a value may be
  control.id = `f-${spec.name}`;
  if (spec.type === "date" || spec.type === "number") {
    control.min = spec.min;
    control.max = spec.max;
  }
  if (spec.step) control.step = spec.step;
  control.value = value;
  return control;
}

/** How long after the last change the address is brought up to date (Safari allows 100 changes of it in 30 seconds). */
const ADDRESS_DELAY_MS = 250;

const MEMORY = /memory|out of bounds/i;

/** "The query failed: <the engine's message>", and `hint` after it when the browser ran out of memory (Athena may manage). */
export function queryFailedText(error, engine, hint) {
  const message = String(error?.message ?? error);
  return `The query failed: ${message}` + (engine === "browser" && MEMORY.test(message) ? ` ${hint}` : "");
}

/** One question on screen: its title, asks and disclosures; the filters, the engine line and the SQL that will run; Run and the
 *  results. `parsed` is what `parseHash` made of the address. */
function mountQuestion(doc, main, ctx, parsed) {
  const { qid } = parsed;
  const query = ctx.library.queries.get(qid);
  const entry = ctx.library.index.queries.find((e) => e.id === qid);
  const model = cardModel(query, entry);
  const world = { dates: ctx.dates, pairs: ctx.pairs, families: ctx.families };
  const defaults = resolveDefaults(query, ctx.dates[1], ctx.dates[0]);
  const values = { ...defaults, ...parsed.values };
  let forced = null;                                      // "browser" or "athena" while the user has chosen, null for Auto
  let current = null;                                     // {live, choice} for the filters as they are now
  let ranEngine = null;                                   // where the latest run went
  let ranValues = null;                                   // the filters it was made with (the form goes on changing `values`)

  // The question
  const why = disclosure(doc, "Why it matters", el(doc, "p", {}, model.why));
  const caveats = disclosure(doc, `Caveats (${model.caveats.length})`, el(doc, "ul", {}, ...model.caveats.map((c) => el(doc, "li", {}, c))));
  const head = el(doc, "div", { className: "ghead" },
    el(doc, "h2", { className: "gtitle" }, `${model.number} · ${model.title}`),
    el(doc, "div", {}, model.asks, " ",
       el(doc, "span", { className: "muted" }, why.button, " · ", caveats.button, ` · One row = ${model.row}`)),
    why.body, caveats.body);
  const notice = parsed.dropped.length === 0 ? [] : [el(doc, "p", { className: "notice", role: "status", "data-check": "notice" },
    `Some of what this address asked for could not be used, so the defaults are shown: ${parsed.dropped.join("; ")}.`)];

  // The filters
  const controls = new Map();
  const fields = fieldSpecs(query, world).flatMap((spec) => {
    const control = makeControl(doc, spec, values[spec.name]);
    controls.set(spec.name, control);
    control.addEventListener("input", () => {
      values[spec.name] = control.value;
      changed();
    });
    return [el(doc, "label", { htmlFor: control.id }, spec.label), control];
  });
  const run = el(doc, "button", { type: "submit", className: "primary", "data-check": "run" }, "Run");
  const reset = el(doc, "button", { type: "button" }, "Reset");
  const cancel = el(doc, "button", { type: "button", hidden: true }, "Cancel");
  const problem = el(doc, "p", { className: "bad", role: "alert" });
  const dot = el(doc, "span", { className: "dot" });
  const engineLabel = el(doc, "span");
  const engineSwitch = el(doc, "button", { type: "button", className: "linkbtn", "data-check": "engine-switch" });   // data-to: the engine it switches to
  const engineAuto = el(doc, "button", { type: "button", className: "linkbtn", hidden: true });
  const engine = el(doc, "div", { className: "engine muted" }, dot, engineLabel, " ", engineSwitch, engineAuto);
  const form = el(doc, "form", { className: "box gfilters" }, el(doc, "div", { className: "fields" }, ...fields),
                  el(doc, "div", { className: "row" }, run, reset, cancel), problem, engine);

  // The SQL
  const sqlBox = el(doc, "pre", { className: "sql", tabIndex: 0, "data-check": "sql" });
  sqlBox.setAttribute("aria-label", "SQL that will run");
  const copy = el(doc, "button", { type: "button" }, "Copy");
  const toSql = el(doc, "button", { type: "button", "data-check": "open-sql" }, "Open in SQL mode");
  const askIt = el(doc, "button", { type: "button", className: "linkbtn", "data-check": "ask-plain" }, "Ask in plain English");
  const sqlSection = el(doc, "div", { className: "box gsql" },
    el(doc, "div", { className: "row" }, el(doc, "b", {}, "SQL that will run"), el(doc, "span", { className: "grow" }), askIt, copy, toSql), sqlBox);

  // The run
  const status = el(doc, "p", { className: "muted gstatus", role: "status", "data-check": "status" });
  const results = el(doc, "div", { className: "gresults", "data-check": "results" });
  main.replaceChildren(...notice, head, el(doc, "div", { className: "gcols" }, form, sqlSection), status, results);

  const setStatus = (text, bad = false) => {
    status.textContent = text;
    status.className = bad ? "bad gstatus" : "muted gstatus";
  };
  const session = createRunSession({
    runner: ctx.runner,
    watch: (guard) => {
      window.addEventListener("hashchange", guard);         // runs after the page's own listener, which has taken a new token
      return () => window.removeEventListener("hashchange", guard);
    },
    ui: {
      setStatus,
      setStale: (on) => results.classList.toggle("stale", on),
      draw: (result) => renderResults(results, result, { rowLink: exploreRowLink(qid, result, ranValues, ctx.dates) }),
      clear: () => {
        results.replaceChildren();
        results.classList.remove("stale");
      },
      failed: (error) => setStatus(queryFailedText(error, ranEngine, "If your browser ran out of memory, try Athena (use Athena, under the filters)."), true),
      running: (on) => { cancel.hidden = !on; },
    },
  });

  /** The nodes of the SQL box for `liveSql`'s segments: a filled value marked with its filter's label, a blank (a required filter
   *  not chosen yet) marked apart. */
  const labels = new Map(query.params.map((p) => [p.name, p.label]));
  const pieces = (segments) => segments.map((s) => (s.param === null ? doc.createTextNode(s.text)
    : s.blank ? el(doc, "mark", { className: "blank", title: `${labels.get(s.param)}: choose it above` }, s.text)
    : el(doc, "mark", { title: labels.get(s.param) }, s.text)));

  /** Shows the SQL, the engine line and the error for the filters as they are. */
  function update() {
    const live = liveSql(query, values, world);
    problem.textContent = live.error ?? "";
    run.disabled = toSql.disabled = copy.disabled = askIt.disabled = !canRun(live);
    if (live.sql === null) {
      current = null;
      sqlBox.replaceChildren(...(live.segments ? pieces(live.segments)              // a required pair or family not chosen yet: its blank
        : [el(doc, "span", { className: "muted" }, "The SQL appears when every filter can be used.")]));
      engineLabel.textContent = "Choose valid filters to see where it will run.";
      engineSwitch.hidden = true;
      engineAuto.hidden = true;
      return;
    }
    const choice = engineChoice({ manifest: ctx.manifest, query, entry, sql: live.sql, values, forced });
    current = { live, choice };
    sqlBox.replaceChildren(...pieces(live.segments));
    const info = engineText(choice, entry);
    engineLabel.textContent = info.text;
    engineSwitch.textContent = info.switchText;
    engineSwitch.setAttribute("data-to", info.switchTo);
    engineSwitch.hidden = false;
    engineSwitch.onclick = () => {                         // the engine is not a filter: a result already on screen stays good
      forced = info.switchTo;
      update();
    };
    engineAuto.textContent = info.autoText ?? "";
    engineAuto.hidden = info.autoText === null;
    engineAuto.onclick = () => {
      forced = null;
      update();
    };
  }

  let addressTimer = null;
  const hereHash = () => location.hash.replace(/\?.*$/, "");
  const updateAddress = () => {
    clearTimeout(addressTimer);
    addressTimer = null;
    if (hereHash() === `#guided/${qid}`) ctx.navigate(hashFor(qid, values, defaults), { replace: true });   // not if the page has moved on
  };
  function changed() {
    update();
    session.edited(values);
    clearTimeout(addressTimer);
    addressTimer = setTimeout(updateAddress, ADDRESS_DELAY_MS);
  }

  function start() {
    if (current === null) return;
    updateAddress();
    const { live, choice } = current;
    ranEngine = choice.engine;
    ranValues = { ...values };
    session.start(values, (handles) => runOn(ctx, { engine: choice.engine, sql: live.sql, tables: choice.tables, from: choice.from, to: choice.to }, handles));
  }

  form.addEventListener("submit", (e) => {
    e.preventDefault();
    start();
  });
  cancel.addEventListener("click", () => { session.cancel(); });
  reset.addEventListener("click", () => {
    Object.assign(values, defaults);                      // the filters only: the engine the user chose stays
    for (const [name, control] of controls) control.value = values[name];
    changed();
  });
  copyOnClick(copy, () => current?.live.sql ?? null);
  toSql.addEventListener("click", () => {
    if (current !== null) {
      openInSql(ctx, current.live.sql, { from: current.choice.from ?? ctx.dates[0], to: current.choice.to ?? ctx.dates[1] },
                handOverEngine(entry, current.choice));
    }
  });
  askIt.addEventListener("click", () => {                  // SQL mode opens with the box focused and this SQL as its context; the editor keeps its text
    if (current !== null) askInPlainEnglish(ctx, current.live.sql, `${model.number} · ${model.title}`);
  });

  update();
  ctx.navigate(hashFor(qid, values, defaults), { replace: true });                    // the address says what the page shows
}

let mountedBefore = false;

/** Guided mode, mounted by js/app.js into the frame: the list of questions, and the question or All questions page that the
 *  address names. */
export function mountGuided(root, ctx) {
  const doc = root.ownerDocument;
  const main = root.querySelector("#main");
  // Opening a question shows the screen again, and the link that had the keyboard focus is gone: the title takes it.
  const lostFocus = mountedBefore && (doc.activeElement === null || doc.activeElement === doc.body);
  mountedBefore = true;
  const parsed = parseHash(location.hash, ctx.library, ctx.dates, ctx.pairs, ctx.families);
  const onAllPage = parsed.page === "all";
  buildRail(doc, root.querySelector("#rail"), groupQueries(ctx.library.index), onAllPage ? null : parsed.qid, onAllPage);
  const details = mountDetails(root, ctx);
  if (onAllPage) renderAllQuestions(main, ctx, details);
  else mountQuestion(doc, main, ctx, parsed);
  const title = main.querySelector("h2");
  if (lostFocus && title) {
    title.tabIndex = -1;
    title.focus({ preventScroll: true });
  }
}
