// SQL mode, for people who write their own SQL: an editor, the data range (which days of the large tables the views read), Run,
// the engine control (Auto, Browser or Athena) and the results table. The frame of the SQL mockup: three slots that later steps fill
// (the tables panel on the left, the checks below the editor, the plain-English box above it) and nothing else of theirs.
//
// The address is "#sql" and carries no SQL. What the user wrote, the data range and the engine they chose are kept in `ctx.sqlState`
// while they look at Guided mode and come back (the mode is mounted again each time). The SQL and the data range are also kept in the
// browser's localStorage, so a reload (or a tab that crashed) gets them back the first time SQL mode is shown; a question handed over
// from Guided mode is put in on top, one Undo away from them. The page works the same where storage cannot be used (every access is
// in a try: a private window or blocked site data throw even on reading it).
//
//     const sqlMode = await mountSqlMode(root, ctx);       // js/app.js mounts it; later steps get `sqlMode` to plug into
//
//     sqlMode.getSql()                   the text in the editor
//     sqlMode.setSql(text)               replaces it, as one undoable change
//     sqlMode.insertAtCursor(text)       at the cursor (a selection is replaced), one undoable change; the editor takes the focus
//     sqlMode.onChange(fn)               fn(sql, {from, to}) after the SQL or the data range changed; returns the function that stops
//     sqlMode.engine()                   {engine: "browser" | "athena", auto, forced}: where Run would go now, what Auto would pick, and
//                                        whether the user chose the engine (forced: true)
//     sqlMode.onEngine(fn)               fn({engine, auto, forced}) when any of those three changed (the user pressed an engine, or an
//                                        edit of the SQL or the range moved what Auto picks); returns the function that stops
//     sqlMode.mountPanel(slot, element)  "left" (in #rail), "above" or "below" the editor: appended, in the order they are mounted
//     sqlMode.setCompletionSource(fn)    fn(context) -> CodeMirror's CompletionResult | null, offered beside the SQL keywords
//     sqlMode.focusAsk()                 focuses the first text box in the "above" slot; nothing happens while that is empty
//     sqlMode.dataRange()                {from, to}: the days of the large tables the views read (setDataRange({from, to}) sets it)
//     sqlMode.editorKind                 "codemirror" or "textarea"
//
// `ctx.openInSql(sql, range, engine)` (defined by js/app.js with `openInSqlMode`) switches to SQL mode with `sql` in the editor as one
// undoable change, the days `range` ({from, to}, optional) as the data range, and `engine` ("browser" or "athena", optional: a
// question with an engine note goes to Athena) as the engine the user chose, shown pressed in the engine control.
//
// Everything before "the screen" is pure (no DOM), so Node tests it (infra/site/test/sqlmode.test.mjs).

import { dataDays, estimateBytes, namedTables } from "./data.js";
import { copyOnClick, el } from "./dom.js";
import { createEditor } from "./editor.js";
import { pickEngine } from "./engines.js";
import { createRunSession, engineText, queryFailedText, runOn } from "./guided.js";
import { renderResults } from "./results.js";

// ---- the data range --------------------------------------------------------------------------------------------------------

/** How many days with data the range covers at first. */
export const RANGE_DAYS = 7;

/** {from, to}: the last `days` days with data, from the 7th newest to the newest (days with data, not calendar days: a day the
 *  nightly job missed does not shorten it); all of them when there are fewer. Empty text for both when there is no data. */
export function defaultRange(manifest, days = RANGE_DAYS) {
  const last = dataDays(manifest).slice(-days);
  return { from: last[0] ?? "", to: last.at(-1) ?? "" };
}

/** The message about a range that cannot be used, or null. */
export function rangeProblem(from, to) {
  if (!from) return "Data range: choose a From date";
  if (!to) return "Data range: choose a To date";
  return from > to ? "Data range: From is after To" : null;
}

// ---- kept across a reload --------------------------------------------------------------------------------------------------

/** The localStorage key of SQL mode's text and data range. */
export const STORAGE_KEY = "pma.sqlMode";

/** The page's localStorage, or null where it cannot be used (reading `localStorage` itself throws when site data is blocked). */
export function pageStorage() {
  try {
    return globalThis.localStorage ?? null;
  } catch {
    return null;
  }
}

/** {sql, from, to} that `saveSqlState` left in `storage`, or null when there is none or it cannot be read. The range is null unless it
 *  can still be used: two days, From not after To, within the days with data (`dates`, [first, last]). */
export function loadSqlState(storage, dates) {
  try {
    const raw = storage?.getItem(STORAGE_KEY);
    if (!raw) return null;
    const data = JSON.parse(raw);
    if (typeof data?.sql !== "string") return null;
    const usable = typeof data.from === "string" && typeof data.to === "string" && rangeProblem(data.from, data.to) === null &&
      (!dates || (dates[0] <= data.from && data.to <= dates[1]));
    return { sql: data.sql, from: usable ? data.from : null, to: usable ? data.to : null };
  } catch {
    return null;
  }
}

/** Keeps SQL mode's text and data range ({sql, from, to}) in `storage`; false when it could not (no storage, full, refused). */
export function saveSqlState(storage, { sql, from, to }) {
  try {
    if (!storage) return false;
    storage.setItem(STORAGE_KEY, JSON.stringify({ sql, from, to }));
    return true;
  } catch {
    return false;
  }
}

// ---- where it will run -----------------------------------------------------------------------------------------------------

/** {tables, from, to, bytes, auto, engine, forced} for `sql` over the days from `from` to `to`: the tables the SQL names, the bytes
 *  the browser would download for them (a large table over the range, a small one in full), the engine Auto picks, the engine that
 *  will run and `forced`, the user's choice ("browser", "athena" or null for Auto). A SQL text has no engine note (those belong to
 *  the library's questions). */
export function sqlEngineChoice({ manifest, sql, from, to, forced }) {
  const tables = namedTables(sql);
  const bytes = estimateBytes(manifest, tables, from, to);
  return { tables, from, to, bytes, ...pickEngine({ bytes, forced }) };
}

/** {engine, auto, forced} of a `sqlEngineChoice`: where Run would go, what Auto would pick, and whether the user chose the engine
 *  (`forced` is true or false here, not the name). */
export function engineState({ engine, auto, forced }) {
  return { engine, auto, forced: forced !== null };
}

/** The values a result is judged by (`createRunSession`): the SQL and the data range. Not the engine: both engines give the same
 *  numbers, so choosing the other one leaves a result on screen as good as it was (as in guided mode). `state` is {sql, from, to,
 *  forced}; only the first three count. */
export function runValues({ sql, from, to }) {
  return { sql, from, to };
}

/** What the engine control shows: `segments` [{value, label, pressed}] for Auto (which says what it would pick), Browser and Athena,
 *  and `text`, where it will run and how much it reads, worded as guided mode words it. */
export function engineView(choice) {
  const picks = choice.auto === "browser" ? "your browser" : "Athena";
  const chosen = choice.forced ?? "auto";
  return {
    segments: [["auto", `Auto: ${picks}`], ["browser", "Browser"], ["athena", "Athena"]]
      .map(([value, label]) => ({ value, label, pressed: value === chosen })),
    text: engineText(choice).text,
  };
}

// ---- Open in SQL mode ------------------------------------------------------------------------------------------------------

/** What `ctx.openInSql` does: keeps `sql` (and the days `range`, {from, to}, and the `engine` to choose) for SQL mode, which takes
 *  them when it is mounted, and goes to #sql (mounting it again when it is the mode on screen). */
export function openInSqlMode(ctx, sql, range, engine = null) {
  ctx.pendingSql = sql;
  ctx.pendingRange = range ?? null;
  ctx.pendingEngine = engine ?? null;
  ctx.navigate("#sql");
}

/** {sql, range, engine} that was left for SQL mode (by `openInSqlMode`, or by guided mode when there was no ctx.openInSql), once;
 *  null when nothing was. `engine` is "browser" or "athena" (null for anything else: SQL mode keeps its engine). */
export function takePending(ctx) {
  if (ctx.pendingSql === undefined) return null;
  const engine = ctx.pendingEngine === "browser" || ctx.pendingEngine === "athena" ? ctx.pendingEngine : null;
  const taken = { sql: ctx.pendingSql, range: ctx.pendingRange ?? null, engine };
  delete ctx.pendingSql;
  delete ctx.pendingRange;
  delete ctx.pendingEngine;
  return taken;
}

// ---- the screen ------------------------------------------------------------------------------------------------------------

export const SQL_CHANGED_NOTE = "The SQL or its settings changed since this result: Run again to update it.";
const PLACEHOLDER = "Write SQL here, or open a question's SQL from Guided mode (Open in SQL mode).";
const ATHENA_HINT = "If your browser ran out of memory, try Athena (the Athena button next to Run).";
export const RANGE_NOTE = "In your browser the large tables are read for these days only; Athena runs your SQL as written, so add a date filter.";

/** SQL mode, mounted by js/app.js into the frame: the slots, the editor, the range, Run, the engine control and the results. A
 *  promise, for the editor loads on demand; it resolves to the object described at the top of this file. */
export async function mountSqlMode(root, ctx) {
  const doc = root.ownerDocument;
  const storage = pageStorage();
  if (!ctx.sqlState) {                                    // the first time since the page loaded: what was there before the reload
    const stored = loadSqlState(storage, ctx.dates);
    ctx.sqlState = { sql: stored?.sql ?? "", from: stored?.from ?? null, to: stored?.to ?? null, forced: null };
  }
  const kept = ctx.sqlState;                              // what the user had, for the next time this is mounted
  const pending = takePending(ctx);                       // before anything else: a mode shown meanwhile must not find it taken twice
  const before = kept.sql;                                // the editor starts with this, so what is handed over is one undo away
  const initial = defaultRange(ctx.manifest);
  kept.from ??= initial.from;
  kept.to ??= initial.to;
  if (pending) {
    kept.sql = pending.sql;
    if (pending.range && rangeProblem(pending.range.from, pending.range.to) === null) {
      kept.from = pending.range.from;
      kept.to = pending.range.to;
    }
    if (pending.engine) kept.forced = pending.engine;    // the question's engine, as the user's choice: Auto is one press away
  }

  // The frame
  const slots = { left: el(doc, "div", { className: "sqlslot" }), above: el(doc, "div", { className: "sqlslot" }), below: el(doc, "div", { className: "sqlslot" }) };
  const host = el(doc, "div", { className: "sqleditor" });
  const undo = el(doc, "button", { type: "button", title: "Undo the last change to the SQL" }, "Undo");
  const copy = el(doc, "button", { type: "button" }, "Copy");
  const run = el(doc, "button", { type: "submit", className: "primary", title: "Run (Ctrl+Enter)", "data-check": "run" }, "Run");
  const cancel = el(doc, "button", { type: "button", hidden: true }, "Cancel");
  const segment = el(doc, "span", { className: "seg", role: "group" });
  segment.setAttribute("aria-label", "Engine");
  const engineButtons = ["auto", "browser", "athena"].map((value) => {
    const button = el(doc, "button", { type: "button" });
    button.addEventListener("click", () => {
      kept.forced = value === "auto" ? null : value;
      refresh();                                          // the next Run, the label and the size line: not a change of SQL or range
    });
    return button;
  });
  segment.append(...engineButtons);
  const engineLabel = el(doc, "span", { className: "muted" });
  const fromInput = el(doc, "input", { type: "date", id: "sql-from", min: ctx.dates[0], max: ctx.dates[1], value: kept.from });
  const toInput = el(doc, "input", { type: "date", id: "sql-to", min: ctx.dates[0], max: ctx.dates[1], value: kept.to });
  const problem = el(doc, "p", { className: "bad", role: "alert" });
  const form = el(doc, "form", { className: "sqlrun" },
    el(doc, "div", { className: "row" }, run, cancel, segment, engineLabel),
    el(doc, "div", { className: "row sqlrange" },
       el(doc, "label", { htmlFor: "sql-from" }, "From"), fromInput, el(doc, "label", { htmlFor: "sql-to" }, "To"), toInput,
       el(doc, "span", { className: "muted" }, RANGE_NOTE)),
    problem);
  const box = el(doc, "div", { className: "box sqlbox" },
    el(doc, "div", { className: "row" }, el(doc, "b", {}, "SQL"), el(doc, "span", { className: "grow" }), undo, copy),
    host, slots.below, form);
  const status = el(doc, "p", { className: "muted gstatus", role: "status", "data-check": "status" });
  const results = el(doc, "div", { className: "gresults", "data-check": "results" });
  root.querySelector("#rail").replaceChildren(slots.left);
  root.querySelector("#main").replaceChildren(slots.above, box, status, results);

  const setStatus = (text, bad = false) => {
    status.textContent = text;
    status.className = bad ? "bad gstatus" : "muted gstatus";
  };
  let editor = null;
  let ranEngine = null;                                   // where the latest run went
  const listeners = new Set();                            // onChange
  const engineListeners = new Set();                      // onEngine
  let announced = null;                                   // the engine state (as text) the engine listeners last heard; null before the first
  const sqlText = () => (editor === null ? kept.sql : editor.getDoc());
  const currentChoice = () => sqlEngineChoice({ manifest: ctx.manifest, sql: sqlText(), from: kept.from, to: kept.to, forced: kept.forced });
  const notify = (set, ...args) => {
    for (const fn of set) {
      try { fn(...args); } catch (e) { console.error(e); }                // one listener's mistake is not another's
    }
  };
  const values = () => runValues({ ...kept, sql: sqlText() });

  const session = createRunSession({
    runner: ctx.runner,
    changedNote: SQL_CHANGED_NOTE,
    watch: (guard) => {
      window.addEventListener("hashchange", guard);         // runs after the page's own listener, which has taken a new token
      return () => window.removeEventListener("hashchange", guard);
    },
    ui: {
      setStatus,
      setStale: (on) => results.classList.toggle("stale", on),
      draw: (result) => renderResults(results, result),
      clear: () => {
        results.replaceChildren();
        results.classList.remove("stale");
      },
      failed: (error) => setStatus(queryFailedText(error, ranEngine, ATHENA_HINT), true),
      running: (on) => { cancel.hidden = !on; },
    },
  });

  /** Shows what Run and the engine control would do with the SQL, range and engine as they are. */
  function refresh() {
    const sql = sqlText();
    const trouble = rangeProblem(kept.from, kept.to);
    const empty = sql.trim() === "";
    run.disabled = empty || trouble !== null;
    copy.disabled = empty;
    problem.textContent = trouble ?? "";
    const choice = currentChoice();
    const view = engineView(choice);
    view.segments.forEach((s, i) => {
      engineButtons[i].textContent = s.label;
      engineButtons[i].setAttribute("aria-pressed", String(s.pressed));
    });
    engineLabel.textContent = empty || trouble !== null ? "" : view.text;
    const state = engineState(choice);
    const key = JSON.stringify(state);
    if (announced !== null && key !== announced) notify(engineListeners, state);
    announced = key;
  }
  function changed() {
    refresh();
    session.edited(values());
    saveSqlState(storage, { sql: sqlText(), from: kept.from, to: kept.to });
    notify(listeners, sqlText(), { from: kept.from, to: kept.to });
  }

  function start() {
    if (run.disabled) return;
    const sql = sqlText();
    const picked = currentChoice();
    ranEngine = picked.engine;
    session.start(values(), (handles) => runOn(ctx, { engine: picked.engine, sql, tables: picked.tables, from: picked.from, to: picked.to }, handles));
  }

  const setRange = ({ from, to }) => {
    kept.from = fromInput.value = from;
    kept.to = toInput.value = to;
    changed();
  };
  fromInput.addEventListener("input", () => { kept.from = fromInput.value; changed(); });
  toInput.addEventListener("input", () => { kept.to = toInput.value; changed(); });
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    start();
  });
  host.addEventListener("keydown", (e) => {                // Ctrl+Enter or Cmd+Enter runs, before the editor can make a new line of it
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
      e.preventDefault();
      e.stopPropagation();
      start();
    }
  }, true);
  cancel.addEventListener("click", () => { session.cancel(); });
  undo.addEventListener("click", () => {
    editor?.undo();
    editor?.focus();
  });
  copyOnClick(copy, sqlText);

  refresh();                                               // the engine control and Run are right before the editor has loaded
  setStatus("Loading the editor…");
  editor = await createEditor(host, {
    doc: pending ? before : kept.sql,
    placeholder: PLACEHOLDER,
    onChange: (text) => {
      kept.sql = text;
      changed();
    },
  });
  setStatus("");
  if (pending) {
    editor.setDoc(pending.sql);                            // one undoable change: Undo brings back what was there
    editor.focus();
  }
  refresh();

  return {
    editorKind: editor.kind,
    getSql: () => editor.getDoc(),
    setSql: (text) => editor.setDoc(text),
    insertAtCursor(text) {
      editor.insert(text);
      editor.focus();
    },
    onChange(fn) {
      listeners.add(fn);
      return () => { listeners.delete(fn); };
    },
    engine: () => engineState(currentChoice()),
    onEngine(fn) {
      engineListeners.add(fn);
      return () => { engineListeners.delete(fn); };
    },
    mountPanel(slot, element) {
      if (!Object.hasOwn(slots, slot)) throw new Error(`There is no slot "${slot}" (the slots are left, above and below)`);
      slots[slot].append(element);
    },
    setCompletionSource: (fn) => editor.setCompletionSource(fn),
    focusAsk: () => slots.above.querySelector("input, textarea")?.focus(),
    dataRange: () => ({ from: kept.from, to: kept.to }),
    setDataRange: setRange,
  };
}
