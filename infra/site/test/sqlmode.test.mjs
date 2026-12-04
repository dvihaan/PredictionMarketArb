// Tests for js/sqlmode.js (SQL mode: the data range, the engine control, the hand-over from guided mode) and js/editor.js (the
// editor, here its textarea fallback, which runs in Node):
//     node --test infra/site/test/
// The DOM part of SQL mode and the CodeMirror editor need a browser: the headless check of the page covers them.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { createEditor, createTextareaEditor, notAfterDot } from "../js/editor.js";
import { Runner, THRESHOLD_BYTES } from "../js/engines.js";
import { CHANGED_NOTE, createRunSession, queryFailedText } from "../js/guided.js";
import { CODEMIRROR } from "../js/versions.js";
import {
  RANGE_NOTE, SQL_CHANGED_NOTE, STORAGE_KEY, defaultRange, engineState, engineView, loadSqlState, openInSqlMode, pageStorage, rangeProblem,
  runValues, saveSqlState, sqlEngineChoice, takePending,
} from "../js/sqlmode.js";

// ---- a manifest -------------------------------------------------------------------------------------------------------------

const small = (table, date, bytes) => ({ key: `curated/results/${table}/date=${date}/part.parquet`, date, bytes });
const trades = (date, bytes) => ({ key: `curated/trades/venue=poly/date=${date}/part.parquet`, date, bytes, venue: "poly" });

/** A manifest with `days` of daily_quality (the days with data), a small `pairs` table and 100 MB of `trades` on each day. */
function manifestOf(days, tradeBytes = 100_000_000) {
  return { generated_ms: 1796000000000, tables: {
    "results/daily_quality": days.map((d) => small("daily_quality", d, 5)),
    "results/pairs": days.map((d) => small("pairs", d, 20)),
    trades: days.map((d) => trades(d, tradeBytes)),
  } };
}

const TEN = ["2026-11-20", "2026-11-21", "2026-11-22", "2026-11-23", "2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27", "2026-11-28", "2026-11-29"];

// ---- the data range --------------------------------------------------------------------------------------------------------

test("defaultRange: the last 7 days with data, from the 7th newest to the newest", () => {
  assert.deepEqual(defaultRange(manifestOf(TEN)), { from: "2026-11-23", to: "2026-11-29" });
});

test("defaultRange: 7 days with data, not 7 calendar days (a gap in the data does not shorten it)", () => {
  const gappy = ["2026-11-01", "2026-11-02", "2026-11-05", "2026-11-06", "2026-11-09", "2026-11-12", "2026-11-13", "2026-11-14", "2026-11-20"];
  assert.deepEqual(defaultRange(manifestOf(gappy)), { from: "2026-11-05", to: "2026-11-20" });
});

test("defaultRange: whatever order the index lists the days in, and a day listed twice counts once", () => {
  const shuffled = [TEN[4], TEN[9], TEN[0], TEN[7], TEN[7], TEN[2], TEN[8], TEN[1], TEN[6], TEN[3], TEN[5]];
  assert.deepEqual(defaultRange(manifestOf(shuffled)), { from: "2026-11-23", to: "2026-11-29" });
});

test("defaultRange: fewer than 7 days of data is all of them; one day is that day", () => {
  assert.deepEqual(defaultRange(manifestOf(TEN.slice(0, 4))), { from: "2026-11-20", to: "2026-11-23" });
  assert.deepEqual(defaultRange(manifestOf(TEN.slice(0, 1))), { from: "2026-11-20", to: "2026-11-20" });
  assert.deepEqual(defaultRange(manifestOf(TEN), 3), { from: "2026-11-27", to: "2026-11-29" });
});

test("rangeProblem: both days are needed and From may not be after To", () => {
  assert.equal(rangeProblem("2026-11-23", "2026-11-29"), null);
  assert.equal(rangeProblem("2026-11-29", "2026-11-29"), null);
  assert.equal(rangeProblem("", "2026-11-29"), "Data range: choose a From date");
  assert.equal(rangeProblem("2026-11-23", ""), "Data range: choose a To date");
  assert.equal(rangeProblem("2026-11-30", "2026-11-29"), "Data range: From is after To");
});

// ---- the engine control ----------------------------------------------------------------------------------------------------

const BIG = manifestOf(TEN);                                  // 100 MB of trades a day: 7 days is 700 MB, over the limit
const ALL = { from: TEN[0], to: TEN[9] };

test("engine control, Auto: follows chooseEngine with the tables the SQL names, over the data range", () => {
  const week = { from: "2026-11-23", to: "2026-11-29" };
  const heavy = sqlEngineChoice({ manifest: BIG, sql: "SELECT count(*) FROM trades", ...week, forced: null });
  assert.deepEqual(heavy.tables, ["trades"]);
  assert.equal(heavy.bytes, 700_000_000);
  assert.ok(heavy.bytes > THRESHOLD_BYTES);
  assert.deepEqual([heavy.auto, heavy.engine, heavy.forced], ["athena", "athena", null]);

  const light = sqlEngineChoice({ manifest: BIG, sql: "SELECT * FROM pairs", ...week, forced: null });
  assert.deepEqual(light.tables, ["pairs"]);
  assert.equal(light.bytes, 200);                             // a small table is read over every day, whatever the range
  assert.deepEqual([light.auto, light.engine], ["browser", "browser"]);

  const none = sqlEngineChoice({ manifest: BIG, sql: "", ...week, forced: null });
  assert.deepEqual([none.tables, none.bytes, none.engine], [[], 0, "browser"]);
});

test("engine control, Auto: the data range decides how much of a large table is read", () => {
  const sql = "SELECT count(*) FROM trades";
  const small = manifestOf(TEN, 20_000_000);                                                                           // 20 MB of trades a day
  assert.equal(sqlEngineChoice({ manifest: small, sql, from: TEN[0], to: TEN[1], forced: null }).engine, "browser");   // 40 MB
  assert.equal(sqlEngineChoice({ manifest: small, sql, from: TEN[0], to: TEN[2], forced: null }).engine, "athena");    // 60 MB
  assert.equal(sqlEngineChoice({ manifest: BIG, sql, ...ALL, forced: null }).bytes, 1_000_000_000);
});

test("engine control, Auto: names are found as the page finds them (any case, not in comments or text)", () => {
  const week = { from: "2026-11-23", to: "2026-11-29" };
  const pick = (sql) => sqlEngineChoice({ manifest: BIG, sql, ...week, forced: null }).engine;
  assert.equal(pick("SELECT * FROM Trades"), "athena");
  assert.equal(pick("SELECT * FROM pairs -- trades are big\n"), "browser");
  assert.equal(pick("SELECT 'trades' AS name FROM pairs"), "browser");
});

test("engine control: a choice of Browser or Athena stays, whatever Auto would pick; anything else is Auto", () => {
  const heavy = "SELECT count(*) FROM trades";
  const week = { from: "2026-11-23", to: "2026-11-29" };
  const browser = sqlEngineChoice({ manifest: BIG, sql: heavy, ...week, forced: "browser" });
  assert.deepEqual([browser.auto, browser.engine, browser.forced], ["athena", "browser", "browser"]);
  const athena = sqlEngineChoice({ manifest: BIG, sql: "SELECT 1", ...week, forced: "athena" });
  assert.deepEqual([athena.auto, athena.engine, athena.forced], ["browser", "athena", "athena"]);
  const same = sqlEngineChoice({ manifest: BIG, sql: "SELECT 1", ...week, forced: "browser" });        // equal to what Auto picks: still a choice
  assert.equal(same.forced, "browser");
  assert.equal(sqlEngineChoice({ manifest: BIG, sql: heavy, ...week, forced: "nonsense" }).forced, null);
});

test("engine control: the three segments say what Auto would pick, and which one is chosen", () => {
  const week = { from: "2026-11-23", to: "2026-11-29" };
  const auto = engineView(sqlEngineChoice({ manifest: BIG, sql: "SELECT * FROM pairs", ...week, forced: null }));
  assert.deepEqual(auto.segments, [
    { value: "auto", label: "Auto: your browser", pressed: true },
    { value: "browser", label: "Browser", pressed: false },
    { value: "athena", label: "Athena", pressed: false },
  ]);
  assert.equal(auto.text, "Your browser · reads under 1 MB");
  const heavy = engineView(sqlEngineChoice({ manifest: BIG, sql: "SELECT count(*) FROM trades", ...week, forced: null }));
  assert.equal(heavy.segments[0].label, "Auto: Athena");
  assert.equal(heavy.text, "Athena · reads about 700 MB, too much for the browser");
  const forced = engineView(sqlEngineChoice({ manifest: BIG, sql: "SELECT count(*) FROM trades", ...week, forced: "browser" }));
  assert.deepEqual(forced.segments.map((s) => s.pressed), [false, true, false]);
  assert.equal(forced.segments[0].label, "Auto: Athena");
  assert.equal(forced.text, "Your browser · reads about 700 MB (your choice)");
});

test("engineState: the engine in effect and whether the user chose it (what a check that depends on the engine asks)", () => {
  const week = { from: "2026-11-23", to: "2026-11-29" };
  const state = (sql, forced) => engineState(sqlEngineChoice({ manifest: BIG, sql, ...week, forced }));
  assert.deepEqual(state("SELECT * FROM pairs", null), { engine: "browser", auto: "browser", forced: false });
  assert.deepEqual(state("SELECT count(*) FROM trades", null), { engine: "athena", auto: "athena", forced: false });
  assert.deepEqual(state("SELECT count(*) FROM trades", "browser"), { engine: "browser", auto: "athena", forced: true });
  assert.deepEqual(state("SELECT 1", "athena"), { engine: "athena", auto: "browser", forced: true });
});

test("the data range note is true of both engines: the browser reads those days, Athena runs the SQL as written", () => {
  assert.match(RANGE_NOTE, /browser/);
  assert.match(RANGE_NOTE, /Athena runs your SQL as written/);
  assert.match(RANGE_NOTE, /date filter/);
});

// ---- Open in SQL mode ------------------------------------------------------------------------------------------------------

test("ctx.openInSql: keeps the SQL (and the days of the question) for SQL mode and goes to #sql", () => {
  const calls = [];
  const ctx = { navigate: (hash) => calls.push(hash) };
  openInSqlMode(ctx, "SELECT 1", { from: "2026-11-20", to: "2026-11-22" });
  assert.deepEqual(calls, ["#sql"]);
  assert.deepEqual(takePending(ctx), { sql: "SELECT 1", range: { from: "2026-11-20", to: "2026-11-22" }, engine: null });
});

test("takePending: gives what was left once, whether it came through ctx.openInSql or guided mode's own stash", () => {
  const ctx = {};
  assert.equal(takePending(ctx), null);
  ctx.pendingSql = "SELECT 2";                                // what guided mode leaves when there is no ctx.openInSql
  assert.deepEqual(takePending(ctx), { sql: "SELECT 2", range: null, engine: null });
  assert.equal(takePending(ctx), null);
  ctx.pendingSql = "";                                        // an empty query is still what was handed over
  assert.deepEqual(takePending(ctx), { sql: "", range: null, engine: null });
});

test("a question with an engine note opens in SQL mode with that engine chosen; the choice goes along both ways (M2)", () => {
  const ctx = { navigate: () => {} };
  openInSqlMode(ctx, "SELECT 8", { from: "2026-11-20", to: "2026-11-22" }, "athena");
  assert.deepEqual(takePending(ctx), { sql: "SELECT 8", range: { from: "2026-11-20", to: "2026-11-22" }, engine: "athena" });
  assert.equal(ctx.pendingEngine, undefined, "taken once");
  Object.assign(ctx, { pendingSql: "SELECT 6", pendingEngine: "athena" });      // guided mode's own stash
  assert.equal(takePending(ctx).engine, "athena");
  Object.assign(ctx, { pendingSql: "SELECT 1", pendingEngine: "auto" });        // anything else leaves SQL mode's engine alone
  assert.equal(takePending(ctx).engine, null);
  // what SQL mode then shows: Athena pressed, as the user's choice, whatever Auto would pick
  const view = engineView(sqlEngineChoice({ manifest: BIG, sql: "SELECT * FROM pairs", from: "2026-11-23", to: "2026-11-29", forced: "athena" }));
  assert.deepEqual(view.segments.map((s) => s.pressed), [false, false, true]);
  assert.equal(view.text, "Athena · your choice");
});

// ---- kept across a reload (M7) -----------------------------------------------------------------------------------------------

/** A localStorage: `fail` makes getItem ("get"), setItem ("set") or both throw, as a browser that refuses site data does. */
function fakeStorage(items = {}, fail = "") {
  return {
    items,
    getItem(key) { if (fail.includes("get")) throw new Error("SecurityError"); return Object.hasOwn(items, key) ? items[key] : null; },
    setItem(key, value) { if (fail.includes("set")) throw new Error("QuotaExceededError"); items[key] = String(value); },
  };
}
const DATA_DATES = ["2026-11-10", "2026-12-03"];

test("saveSqlState and loadSqlState: the SQL and the data range come back after a reload", () => {
  const storage = fakeStorage();
  assert.equal(saveSqlState(storage, { sql: "SELECT 'kept'", from: "2026-11-20", to: "2026-11-26", forced: "athena" }), true);
  assert.deepEqual(JSON.parse(storage.items[STORAGE_KEY]), { sql: "SELECT 'kept'", from: "2026-11-20", to: "2026-11-26" });   // no engine
  assert.deepEqual(loadSqlState(storage, DATA_DATES), { sql: "SELECT 'kept'", from: "2026-11-20", to: "2026-11-26" });
  assert.equal(STORAGE_KEY, "pma.sqlMode");
});

test("loadSqlState: nothing kept, something unreadable, or a range that can no longer be used", () => {
  assert.equal(loadSqlState(fakeStorage(), DATA_DATES), null);
  assert.equal(loadSqlState(null, DATA_DATES), null);
  for (const raw of ["not json", "null", "[]", '{"sql": 5}', '"text"']) assert.equal(loadSqlState(fakeStorage({ [STORAGE_KEY]: raw }), DATA_DATES), null, raw);
  const kept = (from, to) => loadSqlState(fakeStorage({ [STORAGE_KEY]: JSON.stringify({ sql: "SELECT 1", from, to }) }), DATA_DATES);
  assert.deepEqual(kept("2026-11-01", "2026-11-20"), { sql: "SELECT 1", from: null, to: null });        // before the data: the default range
  assert.deepEqual(kept("2026-11-27", "2026-12-09"), { sql: "SELECT 1", from: null, to: null });        // after it
  assert.deepEqual(kept("2026-11-27", "2026-11-20"), { sql: "SELECT 1", from: null, to: null });        // From after To
  assert.deepEqual(kept("", null), { sql: "SELECT 1", from: null, to: null });
  assert.deepEqual(kept("2026-11-10", "2026-12-03"), { sql: "SELECT 1", from: "2026-11-10", to: "2026-12-03" });
});

test("the page works where storage throws: nothing is kept, nothing fails", () => {
  assert.equal(loadSqlState(fakeStorage({ [STORAGE_KEY]: "{}" }, "get"), DATA_DATES), null);
  assert.equal(saveSqlState(fakeStorage({}, "set"), { sql: "SELECT 1", from: null, to: null }), false);
  assert.equal(saveSqlState(null, { sql: "SELECT 1", from: null, to: null }), false);
  const before = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  Object.defineProperty(globalThis, "localStorage", { configurable: true, get() { throw new Error("SecurityError: access is denied"); } });
  try {
    assert.equal(pageStorage(), null);
  } finally {
    if (before) Object.defineProperty(globalThis, "localStorage", before);
    else delete globalThis.localStorage;
  }
  const storage = fakeStorage();
  Object.defineProperty(globalThis, "localStorage", { configurable: true, value: storage });
  try {
    assert.equal(pageStorage(), storage);
  } finally {
    if (before) Object.defineProperty(globalThis, "localStorage", before);
    else delete globalThis.localStorage;
  }
});

// ---- the run: what marks a result as out of date --------------------------------------------------------------------------

function fakeUi() {
  const ui = {
    drawn: [], stale: false, status: "", busy: false,
    setStatus(text) { ui.status = text; }, setStale(on) { ui.stale = on; },
    draw(result) { ui.drawn.push(result); }, clear() { ui.stale = false; },
    failed(error) { ui.status = `failed: ${error.message}`; }, running(on) { ui.busy = on; },
  };
  return ui;
}

// What the page holds: the SQL, the data range and the engine the user chose (null for Auto).
const STATE = { sql: "SELECT 1", from: "2026-11-23", to: "2026-11-29", forced: null };

test("runValues: what makes a result out of date is the SQL and the data range, not the engine (both engines give the same numbers)", () => {
  assert.deepEqual(runValues(STATE), { sql: "SELECT 1", from: "2026-11-23", to: "2026-11-29" });
  assert.deepEqual(runValues({ ...STATE, forced: "athena" }), runValues(STATE));
  assert.deepEqual(runValues({ ...STATE, forced: "browser" }), runValues(STATE));
});

test("run session for SQL mode: editing the SQL or the range after a run marks the result, with SQL mode's own note; switching engine does not", async () => {
  const ui = fakeUi();
  const s = createRunSession({ runner: new Runner(), ui, changedNote: SQL_CHANGED_NOTE });
  assert.equal((await s.start(runValues(STATE), async () => "rows")).outcome, "done");
  assert.deepEqual([ui.stale, ui.status], [false, ""]);
  s.edited(runValues({ ...STATE, sql: "SELECT 2" }));
  assert.deepEqual([ui.stale, ui.status], [true, SQL_CHANGED_NOTE]);
  s.edited(runValues(STATE));                                 // typed back: current again
  assert.deepEqual([ui.stale, ui.status], [false, ""]);
  s.edited(runValues({ ...STATE, from: "2026-11-24" }));
  assert.equal(ui.stale, true);
  s.edited(runValues({ ...STATE, to: "2026-11-28" }));
  assert.equal(ui.stale, true);
  s.edited(runValues(STATE));
  s.edited(runValues({ ...STATE, forced: "athena" }));        // the engine control: the result stays as it is
  assert.deepEqual([ui.stale, ui.status], [false, ""]);
  s.edited(runValues({ ...STATE, forced: "browser", sql: "SELECT 2" }));   // an engine switch does not hide an edit made with it
  assert.equal(ui.stale, true);
  assert.match(SQL_CHANGED_NOTE, /SQL/);
  assert.notEqual(SQL_CHANGED_NOTE, CHANGED_NOTE);
});

test("run session: without a note of its own it says what guided mode says", async () => {
  const ui = fakeUi();
  const s = createRunSession({ runner: new Runner(), ui });
  await s.start(runValues(STATE), async () => "rows");
  s.edited(runValues({ ...STATE, sql: "SELECT 2" }));
  assert.equal(ui.status, CHANGED_NOTE);
});

test("queryFailedText: DuckDB's own message, and a hint about Athena only when the browser ran out of memory", () => {
  const hint = "Try Athena.";
  assert.equal(queryFailedText(new Error("Parser Error: syntax error at or near \"FORM\""), "browser", hint),
               "The query failed: Parser Error: syntax error at or near \"FORM\"");
  assert.equal(queryFailedText(new Error("Out of Memory Error: could not allocate"), "browser", hint),
               "The query failed: Out of Memory Error: could not allocate Try Athena.");
  assert.equal(queryFailedText(new Error("out of memory"), "athena", hint), "The query failed: out of memory");   // the hint is for the browser
  assert.equal(queryFailedText("plain text", "browser", hint), "The query failed: plain text");
});

// ---- the editor, as a textarea ---------------------------------------------------------------------------------------------

/** What the editor needs of a textarea, kept as plain data; `type` is what the user typing does to the real one. */
function fakeTextarea() {
  const listeners = {};
  const t = {
    value: "", selectionStart: 0, selectionEnd: 0, focused: false,
    attrs: {},
    addEventListener(type, fn) { (listeners[type] ??= []).push(fn); },
    setAttribute(name, value) { t.attrs[name] = value; },
    setSelectionRange(a, b) { t.selectionStart = a; t.selectionEnd = b; },
    focus() { t.focused = true; },
    fire(type, event = {}) { for (const fn of listeners[type] ?? []) fn(event); return event; },
    type(text) {
      t.value = t.value.slice(0, t.selectionStart) + text + t.value.slice(t.selectionEnd);
      t.selectionStart = t.selectionEnd = t.selectionStart + text.length;
      t.fire("input");
    },
    select(a, b = a) { t.setSelectionRange(a, b); },
  };
  return t;
}

function textEditor(doc = "SELECT 1") {
  const area = fakeTextarea();
  const heard = [];
  const editor = createTextareaEditor(area, { doc, onChange: (text) => heard.push(text) });
  return { area, editor, heard };
}

test("textarea editor: starts with the text it is given; getDoc is what the box holds", () => {
  const { area, editor, heard } = textEditor("SELECT 1");
  assert.equal(editor.kind, "textarea");
  assert.equal(editor.getDoc(), "SELECT 1");
  area.type(" + 1");                                          // at the end: the cursor starts after the text
  assert.equal(editor.getDoc(), "SELECT 1 + 1");
  assert.deepEqual(heard, ["SELECT 1 + 1"]);
});

test("textarea editor: setDoc then undo restores the previous text, as one undoable change", () => {
  const { editor, heard } = textEditor("SELECT 1");
  editor.setDoc("SELECT * FROM pairs");
  assert.equal(editor.getDoc(), "SELECT * FROM pairs");
  assert.equal(editor.undo(), true);
  assert.equal(editor.getDoc(), "SELECT 1");
  assert.deepEqual(heard, ["SELECT * FROM pairs", "SELECT 1"]);
  assert.equal(editor.undo(), false);                         // nothing more to undo
  assert.equal(editor.getDoc(), "SELECT 1");
});

test("textarea editor: each setDoc is its own step, and undo goes back one step at a time", () => {
  const { editor } = textEditor("one");
  editor.setDoc("two");
  editor.setDoc("three");
  editor.undo();
  assert.equal(editor.getDoc(), "two");
  editor.undo();
  assert.equal(editor.getDoc(), "one");
});

test("textarea editor: a text set by setDoc has the cursor at its start (it is read from the top)", () => {
  const { area, editor } = textEditor("SELECT 1");
  area.scrollTop = 40;
  editor.setDoc("SELECT *\nFROM pairs");
  assert.deepEqual([area.selectionStart, area.selectionEnd, area.scrollTop], [0, 0, 0]);
});

test("textarea editor: setDoc to the text already there changes nothing and leaves nothing to undo", () => {
  const { editor, heard } = textEditor("same");
  editor.setDoc("same");
  assert.deepEqual(heard, []);
  assert.equal(editor.undo(), false);
});

test("textarea editor: setDoc after typing keeps the typing one undo away; undo brings back what the user had typed", () => {
  const { area, editor } = textEditor("");
  area.type("SELECT ");
  area.type("2");
  editor.setDoc("SELECT * FROM pairs");                       // e.g. the assistant's answer put in the editor
  editor.undo();
  assert.equal(editor.getDoc(), "SELECT 2");
});

test("textarea editor: a run of typing is undone in one step, and a pause (the box loses focus) starts a new run", () => {
  const { area, editor } = textEditor("");
  area.type("a");
  area.type("b");
  area.fire("blur");
  area.type("c");
  assert.equal(editor.getDoc(), "abc");
  editor.undo();
  assert.equal(editor.getDoc(), "ab");
  editor.undo();
  assert.equal(editor.getDoc(), "");
});

test("textarea editor: insert puts the text at the cursor, replaces a selection, and is one undoable step", () => {
  const { area, editor, heard } = textEditor("SELECT  FROM pairs");
  area.select(7);
  editor.insert("pair_id");
  assert.equal(editor.getDoc(), "SELECT pair_id FROM pairs");
  assert.equal(area.selectionStart, 14);                      // the cursor is after what was inserted
  area.select(7, 14);
  editor.insert("*");
  assert.equal(editor.getDoc(), "SELECT * FROM pairs");
  editor.undo();
  assert.equal(editor.getDoc(), "SELECT pair_id FROM pairs");
  editor.undo();
  assert.equal(editor.getDoc(), "SELECT  FROM pairs");
  assert.equal(heard.length, 4);
});

test("textarea editor: Ctrl+Z and Cmd+Z undo through the editor's own history (the box's own is lost when the text is set)", () => {
  const { area, editor } = textEditor("SELECT 1");
  editor.setDoc("SELECT 2");
  const key = (init) => area.fire("keydown", { key: "z", preventDefault() { this.prevented = true; }, ...init });
  const e1 = key({ ctrlKey: true });
  assert.equal(e1.prevented, true);
  assert.equal(editor.getDoc(), "SELECT 1");
  const e2 = key({ metaKey: true });                          // nothing to undo: the browser's own handling is left alone
  assert.equal(e2.prevented, undefined);
  editor.setDoc("SELECT 3");
  const e3 = key({ ctrlKey: true, shiftKey: true });          // Ctrl+Shift+Z is redo, not ours
  assert.equal(e3.prevented, undefined);
  assert.equal(editor.getDoc(), "SELECT 3");
});

test("textarea editor: the history is bounded", () => {
  const { editor } = textEditor("0");
  for (let i = 1; i <= 500; i++) editor.setDoc(String(i));
  let steps = 0;
  while (editor.undo()) steps++;
  assert.ok(steps > 50 && steps < 500, `${steps} steps kept`);
});

test("textarea editor: setCompletionSource and focus are there and harmless (a textarea completes nothing)", () => {
  const { area, editor } = textEditor("x");
  editor.setCompletionSource(() => null);
  editor.focus();
  assert.equal(area.focused, true);
});

// ---- createEditor: CodeMirror, or the textarea when it cannot be loaded ------------------------------------------------------

/** The little of a document createEditor needs to put a textarea in a page. */
function fakeHost() {
  const made = [];
  const doc = { createElement: (tag) => { const t = fakeTextarea(); t.tag = tag; made.push(t); return t; } };
  const host = { ownerDocument: doc, children: [], append(...nodes) { host.children.push(...nodes); } };
  return { host, made };
}

test("createEditor: when CodeMirror cannot be loaded the editor is a textarea in the page, with the same methods", async () => {
  const { host, made } = fakeHost();
  const heard = [];
  const reasons = [];
  const editor = await createEditor(host, { doc: "SELECT 1", onChange: (t) => heard.push(t), load: async () => { throw new Error("offline"); },
                                      onFallback: (e) => reasons.push(e.message) });
  assert.deepEqual(reasons, ["offline"]);                     // the reason is reported, not swallowed
  assert.equal(editor.kind, "textarea");
  assert.deepEqual(made.map((t) => t.tag), ["textarea"]);
  assert.deepEqual(host.children, made);
  for (const name of ["getDoc", "setDoc", "insert", "undo", "setCompletionSource", "focus"]) assert.equal(typeof editor[name], "function", name);
  editor.setDoc("SELECT 2");
  editor.undo();
  assert.equal(editor.getDoc(), "SELECT 1");
  assert.deepEqual(heard, ["SELECT 2", "SELECT 1"]);
});

test("vendor/codemirror.js is the bundle versions.js says: its header names every pinned package and the command that made it", () => {
  const file = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "vendor", "codemirror.js");
  const head = fs.readFileSync(file, "utf8").slice(0, 6000);
  assert.ok(Object.keys(CODEMIRROR).length >= 6);
  for (const [name, version] of Object.entries(CODEMIRROR)) assert.ok(head.includes(`${name}@${version}`), `${name}@${version} is not in the header`);
  assert.match(head, /npm install[^\n]*esbuild@/);
  assert.match(head, /node_modules\/\.bin\/esbuild[^\n]*--bundle --format=esm/);
});

test("notAfterDot: a source is silent right after a dot (and the word after it), and gives its answer anywhere else", () => {
  const source = notAfterDot(() => ({ options: [{ label: "SELECT" }] }));
  const at = (text) => ({ matchBefore: (re) => { const m = new RegExp(`(?:${re.source})$`).exec(text); return m && { from: m.index, to: text.length, text: m[0] }; } });
  for (const text of ["SELECT q.", "SELECT q.tra", "FROM pair_quotes.da_", "1.5"]) assert.equal(source(at(text)), null, text);
  for (const text of ["SELECT ", "SELECT tra", "SELECT 'a.b' || tra", ""]) assert.deepEqual(source(at(text)), { options: [{ label: "SELECT" }] }, text);
});
