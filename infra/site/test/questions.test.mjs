// Tests for js/questions.js (one library question, filled and run the way Guided runs it):
//     node --test infra/site/test/
// They use the real query files of research/queries/.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { THRESHOLD_BYTES } from "../js/engines.js";
import { engineChoice } from "../js/guided.js";
import { fill, parse, resolveDefaults } from "../js/library.js";
import { questionRun, runQuestion } from "../js/questions.js";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "..");
const QUERIES = path.join(ROOT, "research", "queries");

/** What the page loads: the parsed queries of research/queries/ and an index of them (the engine notes of Q6 and Q8 included, as
 *  infra/site_bundle.py writes them from research/site_data/engine_notes.json). */
function realLibrary() {
  const notes = JSON.parse(fs.readFileSync(path.join(ROOT, "research", "site_data", "engine_notes.json"), "utf8"));
  const parsed = [];
  for (const file of fs.readdirSync(QUERIES).filter((n) => n.endsWith(".sql")).sort()) {
    const q = parse(fs.readFileSync(path.join(QUERIES, file), "utf8"), file);
    const note = notes[q.id] ? { engine_note: notes[q.id] } : {};
    parsed.push({ q, entry: { id: q.id, file, title: q.title, short: q.meta.short, group: q.meta.group, ...note } });
  }
  return { index: { queries: parsed.map((p) => p.entry) }, queries: new Map(parsed.map((p) => [p.q.id, p.q])) };
}
const library = realLibrary();
const Q3 = "q03_opportunities";
const Q2 = "q02_gap_by_minute";
const DATES = ["2026-11-16", "2026-12-02"];
const PAIRS = ["KXOSCARPIC-27-ART", "KXTIME-26-ZOH"];
const FAMILIES = ["oscars", "time"];

const file = (table, date, bytes) => ({ key: `curated/results/${table}/date=${date}/part.parquet`, date, bytes });
/** A manifest in which Q3's tables (all small: read over every day) weigh `episodeBytes` in all. */
const manifest = (episodeBytes) => ({
  tables: {
    "results/episodes": [file("episodes", "2026-11-16", episodeBytes)],
    "results/pairs": [file("pairs", "2026-11-16", 1000)],
    "results/daily_quality": [file("daily_quality", "2026-11-16", 500)],
  },
});
const ctxFor = (bytes, extra = {}) => ({ library, dates: DATES, pairs: PAIRS, families: FAMILIES, manifest: manifest(bytes), ...extra });

// ---- questionRun ---------------------------------------------------------------------------------------------------------

test("questionRun: the question's SQL for the values over the defaults, and the engine choice for it", () => {
  const values = { from: "2026-11-29", to: "2026-11-29" };
  const got = questionRun(ctxFor(2_000_000), Q3, values);
  const q3 = library.queries.get(Q3);
  assert.equal(got.sql, fill(q3, { ...resolveDefaults(q3, DATES[1], DATES[0]), ...values }, DATES, PAIRS, FAMILIES));
  assert.match(got.sql, /'2026-11-29'/);
  assert.equal(got.choice.engine, "browser");
  assert.deepEqual([got.choice.from, got.choice.to, got.choice.forced], ["2026-11-29", "2026-11-29", null]);
  assert.deepEqual(got.choice.tables, ["daily_quality", "episodes", "pairs"]);
  assert.equal(got.choice.bytes, 2_000_000 + 1000 + 500);
});

test("questionRun: a value given wins over the default, one left out takes it, and no values at all is the defaults", () => {
  const q3 = library.queries.get(Q3);
  const defaults = resolveDefaults(q3, DATES[1], DATES[0]);
  const own = questionRun(ctxFor(1), Q3, { min_profit: "5", actionable_only: "yes" }).sql;
  assert.equal(own, fill(q3, { ...defaults, min_profit: "5", actionable_only: "yes" }, DATES, PAIRS, FAMILIES));
  assert.notEqual(own, questionRun(ctxFor(1), Q3, {}).sql);
  assert.equal(questionRun(ctxFor(1), Q3, {}).sql, fill(q3, defaults, DATES, PAIRS, FAMILIES));
  assert.equal(questionRun(ctxFor(1), Q3).sql, fill(q3, defaults, DATES, PAIRS, FAMILIES));
  assert.equal(questionRun(ctxFor(1), Q3, {}).choice.from, defaults.from);                        // the days of its own From and To
});

test("questionRun: Auto picks Athena for a big download, and engine 'browser' runs it in the browser all the same", () => {
  const ctx = ctxFor(THRESHOLD_BYTES + 1_000_000);
  const values = { from: "2026-11-29", to: "2026-11-29" };
  const auto = questionRun(ctx, Q3, values);
  assert.equal(auto.choice.engine, "athena");
  assert.equal(questionRun(ctx, Q3, values, { engine: "auto" }).choice.engine, "athena");
  const browser = questionRun(ctx, Q3, values, { engine: "browser" });
  assert.equal(browser.choice.engine, "browser");
  assert.equal(browser.choice.auto, "athena");                                                     // what Auto would have picked
  assert.equal(browser.sql, auto.sql);                                                             // the engine does not change the SQL
  assert.equal(browser.choice.bytes, auto.choice.bytes);
});

test("questionRun: the question's engine note counts under 'auto' (Q6 and Q8 go to Athena), and 'browser' overrides it", () => {
  const noted = library.index.queries.filter((e) => e.engine_note === "athena").map((e) => e.id);
  assert.ok(noted.length >= 1, "the real library has a question with an engine note");
  for (const id of noted) {
    assert.equal(questionRun(ctxFor(1), id, {}).choice.engine, "athena", id);
    assert.equal(questionRun(ctxFor(1), id, {}, { engine: "browser" }).choice.engine, "browser", id);
  }
});

test("questionRun: a value that cannot be used is the library's own error, and an unknown question is named", () => {
  assert.throws(() => questionRun(ctxFor(1), Q3, { from: "2026-13-45" }), /From/);
  assert.throws(() => questionRun(ctxFor(1), Q3, { from: "2020-01-01" }), /outside the dates with results/);
  assert.throws(() => questionRun(ctxFor(1), Q2, {}), /Pair/);                                    // Q2's pair has no default
  assert.equal(questionRun(ctxFor(1), Q2, { pair: PAIRS[0] }).choice.engine, "browser");
  assert.throws(() => questionRun(ctxFor(1), "q99_nope", {}), /q99_nope/);
});

test("questionRun: the same choice Guided makes for the same filters", () => {
  const values = { from: "2026-11-29", to: "2026-11-29" };
  const ctx = ctxFor(THRESHOLD_BYTES + 1_000_000);
  const run = questionRun(ctx, Q3, values, { engine: "browser" });
  const guided = engineChoice({ manifest: ctx.manifest, query: library.queries.get(Q3), entry: library.index.queries.find((e) => e.id === Q3),
                                sql: run.sql, values: { ...resolveDefaults(library.queries.get(Q3), DATES[1], DATES[0]), ...values }, forced: "browser" });
  assert.deepEqual(run.choice, guided);
});

// ---- runQuestion ---------------------------------------------------------------------------------------------------------

/** A ctx whose browser says what it was asked, and a fetch that must not be used. */
function runCtx(bytes, overrides = {}) {
  const asked = [];
  const result = { columns: ["x"], types: ["Int32"], rows: [[1]], engine: "browser", ms: 1, scannedBytes: null, capped: null, download: null };
  const browser = { runWith: async (...args) => { asked.push(args); return result; } };
  return { asked, result, ctx: ctxFor(bytes, { browser, fetch: () => assert.fail("no fetch on the browser path"), ...overrides }) };
}
const handles = (extra = {}) => {
  const said = [];
  return { said, h: { signal: new AbortController().signal, stale: () => false, status: (text) => said.push(text), ...extra } };
};

test("runQuestion: the browser runs the question's SQL over the days of its filters, and its Result comes back", async () => {
  const { ctx, asked, result } = runCtx(2_000_000);
  const { h, said } = handles();
  const values = { from: "2026-11-29", to: "2026-11-29" };
  const got = await runQuestion(ctx, Q3, values, { engine: "browser", ...h });
  assert.equal(got, result);
  assert.equal(asked.length, 1);
  const [manifestSeen, tables, from, to, sql, options] = asked[0];
  assert.equal(manifestSeen, ctx.manifest);
  assert.deepEqual(tables, ["daily_quality", "episodes", "pairs"]);
  assert.deepEqual([from, to], ["2026-11-29", "2026-11-29"]);
  assert.equal(sql, questionRun(ctx, Q3, values).sql);
  assert.equal(options.stale, h.stale);
  assert.deepEqual(said, ["Running in your browser…"]);
});

test("runQuestion: engine 'browser' stays in the browser where Auto would go to Athena, and 'auto' goes to Athena", async () => {
  const { ctx, asked } = runCtx(THRESHOLD_BYTES + 1_000_000);
  const { h } = handles();
  await runQuestion(ctx, Q3, { from: "2026-11-29", to: "2026-11-29" }, { engine: "browser", ...h });
  assert.equal(asked.length, 1);

  // Athena runs the SQL as it is, through the page's fetch (a fetch of the test: the real Athena path is runOn's, tested in guided.test.mjs)
  const urls = [];
  const fetch = async (url) => { urls.push(url); throw new Error("stop here"); };
  const athena = runCtx(THRESHOLD_BYTES + 1_000_000, { fetch });
  const { h: h2, said } = handles();
  await assert.rejects(runQuestion(athena.ctx, Q3, { from: "2026-11-29", to: "2026-11-29" }, { ...h2 }), /stop here/);
  assert.equal(athena.asked.length, 0);                                                            // not the browser
  assert.equal(urls.length, 1);
  assert.equal(said[0], "Starting on Athena…");
});

test("runQuestion: a run the user has left is aborted at Athena's next poll (the default guard), and its query is cancelled", async () => {
  let moved = false;
  const calls = [];
  const reply = (body) => ({ ok: true, status: 200, json: async () => body });
  const fetch = async (url) => {
    calls.push(url);
    if (url === "/api/query") return reply({ id: "q1" });
    if (url.startsWith("/api/status")) { moved = true; return reply({ state: "RUNNING" }); }          // the user leaves while the query runs
    return reply({});                                                                                  // /api/cancel
  };
  const { ctx } = runCtx(THRESHOLD_BYTES + 1_000_000, { fetch });
  const { h } = handles({ stale: () => moved });
  await assert.rejects(runQuestion(ctx, Q3, { from: "2026-11-29", to: "2026-11-29" }, { ...h }));
  assert.deepEqual(calls, ["/api/query", "/api/status?id=q1", "/api/cancel?id=q1"]);                  // no second poll: the guard aborted it
});

test("runQuestion: the caller's own signal aborts the run too", async () => {
  const controller = new AbortController();
  const calls = [];
  const fetch = async (url) => {
    calls.push(url);
    if (url === "/api/query") { controller.abort(new Error("gone")); return { ok: true, status: 200, json: async () => ({ id: "q1" }) }; }
    return { ok: true, status: 200, json: async () => ({}) };
  };
  const { ctx } = runCtx(THRESHOLD_BYTES + 1_000_000, { fetch });
  const { h } = handles({ signal: controller.signal });
  await assert.rejects(runQuestion(ctx, Q3, { from: "2026-11-29", to: "2026-11-29" }, { ...h }), /gone/);
  assert.deepEqual(calls, ["/api/query", "/api/cancel?id=q1"]);
});

test("runQuestion: a value that cannot be used rejects with the library's error, before anything runs", async () => {
  const { ctx, asked } = runCtx(1);
  const { h } = handles();
  await assert.rejects(runQuestion(ctx, Q3, { from: "2020-01-01" }, { engine: "browser", ...h }), /outside the dates with results/);
  assert.equal(asked.length, 0);
});
