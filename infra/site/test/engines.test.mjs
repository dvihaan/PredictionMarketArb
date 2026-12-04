// Tests for js/engines.js (engine choice, Athena by POST, the browser engine on a fake DuckDB, CSV, the stale-result guard):
//     node --test infra/site/test/
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import test from "node:test";

import { Browser, Runner, THRESHOLD_BYTES, chooseEngine, explainAthena, parseCsv, pickEngine, runAthena, sha256Hex } from "../js/engines.js";

// ---- engine choice ---------------------------------------------------------------------------------------------------

test("chooseEngine: below the threshold the browser, above it Athena", () => {
  assert.equal(THRESHOLD_BYTES, 50_000_000);
  assert.equal(chooseEngine({ bytes: 1_000_000 }), "browser");
  assert.equal(chooseEngine({ bytes: 0 }), "browser");
  assert.equal(chooseEngine({ bytes: THRESHOLD_BYTES }), "browser");
  assert.equal(chooseEngine({ bytes: THRESHOLD_BYTES + 1 }), "athena");
  assert.equal(chooseEngine({ bytes: 50_000_000 }), "browser");
  assert.equal(chooseEngine({ bytes: 50_000_001 }), "athena");
  assert.equal(chooseEngine({ bytes: 5_000_000_000 }), "athena");
});

test("pickEngine: what Auto picks, what will run and the user's choice, which stays until Auto is picked", () => {
  const big = THRESHOLD_BYTES + 1;
  assert.deepEqual(pickEngine({ bytes: 1000, forced: null }), { auto: "browser", engine: "browser", forced: null });
  assert.deepEqual(pickEngine({ bytes: big }), { auto: "athena", engine: "athena", forced: null });
  assert.deepEqual(pickEngine({ bytes: 1000, note: "athena" }), { auto: "athena", engine: "athena", forced: null });
  assert.deepEqual(pickEngine({ bytes: 1000, note: "athena", forced: "browser" }), { auto: "athena", engine: "browser", forced: "browser" });
  assert.deepEqual(pickEngine({ bytes: big, forced: "athena" }), { auto: "athena", engine: "athena", forced: "athena" });   // equal to Auto: still a choice
  assert.deepEqual(pickEngine({ bytes: 1000, forced: "athena" }), { auto: "browser", engine: "athena", forced: "athena" });
  for (const nonsense of ["auto", "nonsense", undefined]) assert.equal(pickEngine({ bytes: big, forced: nonsense }).forced, null);
});

test("chooseEngine: a library query's engine note, and the user's choice above all", () => {
  assert.equal(chooseEngine({ bytes: 1000, note: "athena" }), "athena");
  assert.equal(chooseEngine({ bytes: 1000, note: undefined }), "browser");
  assert.equal(chooseEngine({ bytes: 1000, note: "athena", forced: "browser" }), "browser");
  assert.equal(chooseEngine({ bytes: 5_000_000_000, forced: "browser" }), "browser");
  assert.equal(chooseEngine({ bytes: 1000, forced: "athena" }), "athena");
  assert.equal(chooseEngine({ bytes: 5_000_000_000, forced: "auto" }), "athena");           // "auto" and null leave the choice open
  assert.equal(chooseEngine({ bytes: 1000, forced: null }), "browser");
});

// ---- sha256Hex -------------------------------------------------------------------------------------------------------

test("sha256Hex of 'abc' and of text that is not ASCII", async () => {
  assert.equal(await sha256Hex("abc"), "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
  assert.equal(await sha256Hex(""), "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855");
  const text = JSON.stringify({ sql: "SELECT 'héllo ✓ 😀'" });
  assert.equal(await sha256Hex(text), createHash("sha256").update(text, "utf8").digest("hex"));
});

// ---- parseCsv --------------------------------------------------------------------------------------------------------

test("parseCsv: plain rows, with and without a last newline", () => {
  assert.deepEqual(parseCsv("a,b\n1,2\n3,4\n"), [["a", "b"], ["1", "2"], ["3", "4"]]);
  assert.deepEqual(parseCsv("a,b\n1,2"), [["a", "b"], ["1", "2"]]);
  assert.deepEqual(parseCsv("a,b\r\n1,2\r\n"), [["a", "b"], ["1", "2"]]);
  assert.deepEqual(parseCsv(""), []);
});

test("parseCsv: quotes, doubled quotes, commas and newlines inside quotes", () => {
  assert.deepEqual(parseCsv('"a","b"\n"x, y","say ""hi"""\n'), [["a", "b"], ["x, y", 'say "hi"']]);
  assert.deepEqual(parseCsv('k,v\n1,"line one\nline two"\n2,"a\r\nb"\n'), [["k", "v"], ["1", "line one\nline two"], ["2", "a\r\nb"]]);
  assert.deepEqual(parseCsv('"",x\n'), [["", "x"]]);
  assert.deepEqual(parseCsv('"""",","\n'), [['"', ","]]);
});

test("parseCsv: an empty value is an empty text, and a blank line in a one-column result is a row", () => {
  assert.deepEqual(parseCsv("a,b,c\n1,,3\n,,\n"), [["a", "b", "c"], ["1", "", "3"], ["", "", ""]]);
  assert.deepEqual(parseCsv("x\n1\n\n3\n"), [["x"], ["1"], [""], ["3"]]);
});

// ---- Runner ----------------------------------------------------------------------------------------------------------

test("Runner: only the newest token is current, so an older result is dropped", async () => {
  const runner = new Runner();
  const first = runner.next();
  assert.equal(runner.isCurrent(first), true);
  const second = runner.next();
  assert.notEqual(first, second);
  assert.equal(runner.isCurrent(first), false);
  assert.equal(runner.isCurrent(second), true);

  // two runs that finish in the opposite order: the slow, older one must not draw
  const drawn = [];
  const run = async (delay, label) => {
    const token = runner.next();
    await new Promise((r) => setTimeout(r, delay));
    if (runner.isCurrent(token)) drawn.push(label);
  };
  await Promise.all([run(20, "old"), run(1, "new")]);
  assert.deepEqual(drawn, ["new"]);
});

// ---- Athena by POST --------------------------------------------------------------------------------------------------

const ID = "11111111-2222-3333-4444-555555555555";
const reply = (status, body, text) => ({ ok: status >= 200 && status < 300, status, json: async () => body, text: async () => text ?? JSON.stringify(body) });

/** A fake `fetch` for the API. `states` are the answers of successive /api/status calls; every call is kept in `calls`. */
function fakeApi({ states = [{ state: "SUCCEEDED" }], csv = "n\n1\n", postReply = null, csvReply = null } = {}) {
  const calls = [];
  let polled = 0;
  const fetch = async (url, opts = {}) => {
    calls.push({ url, opts });
    if (url === "/api/query") return postReply ?? reply(200, { id: ID });
    if (url.startsWith("/api/status?")) {
      const st = states[Math.min(polled++, states.length - 1)];
      return reply(200, { error: null, scanned_bytes: 0, ms: 0, csv: `/athena-results/${ID}.csv`, ...st });
    }
    if (url === `/athena-results/${ID}.csv`) return csvReply ?? reply(200, null, csv);
    if (url.startsWith("/api/cancel?")) return reply(200, { ok: true });
    throw new Error(`unexpected request ${url}`);
  };
  return { fetch, calls };
}

test("runAthena posts the SQL with the body's SHA-256, polls until SUCCEEDED and reads the result CSV", async () => {
  const { fetch, calls } = fakeApi({
    states: [{ state: "QUEUED" }, { state: "RUNNING" }, { state: "SUCCEEDED", scanned_bytes: 12_345_678, ms: 2345 }],
    csv: '"pair_id","n"\n"KXA-1","3"\n"KXB-2","10"\n',
  });
  const states = [];
  const sql = "SELECT pair_id, n FROM pairs WHERE note = 'é'";
  const out = await runAthena(sql, { fetch, pollMs: 0, onState: (s) => states.push(s) });

  const [post] = calls;
  assert.equal(post.url, "/api/query");
  assert.equal(post.opts.method, "POST");
  assert.equal(post.opts.body, JSON.stringify({ sql }));
  assert.equal(post.opts.headers["x-amz-content-sha256"], createHash("sha256").update(post.opts.body, "utf8").digest("hex"));
  assert.equal(post.opts.headers["x-amz-content-sha256"], await sha256Hex(post.opts.body));
  assert.equal(post.opts.headers["content-type"], "application/json");

  assert.deepEqual(calls.slice(1).map((c) => c.url), [
    `/api/status?id=${ID}`, `/api/status?id=${ID}`, `/api/status?id=${ID}`, `/athena-results/${ID}.csv`]);
  assert.deepEqual(states, ["STARTING", "QUEUED", "RUNNING"]);
  assert.deepEqual(out, {
    columns: ["pair_id", "n"], types: ["text", "text"], rows: [["KXA-1", "3"], ["KXB-2", "10"]],
    engine: "athena", ms: 2345, scannedBytes: 12_345_678 });
});

test("runAthena: a result with no rows (the CSV is only its header) is 0 rows with its columns", async () => {
  const { fetch } = fakeApi({ csv: '"pair_id","n"\n' });
  const out = await runAthena("SELECT pair_id, n FROM pairs WHERE false", { fetch, pollMs: 0 });
  assert.equal(out.rows.length, 0);
  assert.deepEqual(out.columns, ["pair_id", "n"]);
  assert.deepEqual(out.types, ["text", "text"]);
});

test("runAthena: a result of more than 1,000 rows (Q2 gives 4,320) is read in full from the CSV", async () => {
  const lines = ['"minute","gap"'];
  for (let i = 0; i < 4320; i++) lines.push(`"${String(Math.floor(i / 60)).padStart(2, "0")}:${String(i % 60).padStart(2, "0")}","${(i / 100).toFixed(2)}"`);
  const { fetch } = fakeApi({ csv: lines.join("\n") + "\n" });
  const out = await runAthena("SELECT minute, gap FROM x", { fetch, pollMs: 0 });
  assert.equal(out.rows.length, 4320);
  assert.deepEqual(out.rows[0], ["00:00", "0.00"]);
  assert.deepEqual(out.rows[4319], ["71:59", "43.19"]);
});

test("runAthena: FAILED is an error with the API's reason; so is a state without one", async () => {
  const reason = "COLUMN_NOT_FOUND: line 1:8: Column 'nope' cannot be resolved";
  const { fetch, calls } = fakeApi({ states: [{ state: "RUNNING" }, { state: "FAILED", error: reason }] });
  await assert.rejects(runAthena("SELECT nope FROM pairs", { fetch, pollMs: 0 }), (e) => e instanceof Error && e.message === reason);
  assert.ok(!calls.some((c) => c.url.startsWith("/athena-results/")), "no CSV is read for a failed query");
  await assert.rejects(runAthena("SELECT 1", { fetch: fakeApi({ states: [{ state: "CANCELLED" }] }).fetch, pollMs: 0 }), /CANCELLED/);
});

test("runAthena: the API's refusal of the statement, a failed poll and a failed CSV read are errors that say what failed", async () => {
  const refused = fakeApi({ postReply: reply(400, { error: "Only one SELECT, WITH, SHOW, DESCRIBE or EXPLAIN statement is allowed." }) });
  await assert.rejects(runAthena("DROP TABLE x", { fetch: refused.fetch, pollMs: 0 }), /Only one SELECT/);
  assert.equal(refused.calls.length, 1);
  const gateway = async () => ({ ok: false, status: 502, json: async () => { throw new SyntaxError("Unexpected token <"); }, text: async () => "<html>" });
  await assert.rejects(runAthena("SELECT 1", { fetch: gateway, pollMs: 0 }), /HTTP 502/);
  await assert.rejects(runAthena("SELECT 1", { fetch: fakeApi({ csvReply: reply(403, null, "denied") }).fetch, pollMs: 0 }), /result.*HTTP 403/);
});

test("runAthena: aborting stops the polling and asks the API to cancel the query", async () => {
  const { fetch, calls } = fakeApi({ states: [{ state: "RUNNING" }] });
  const controller = new AbortController();
  const states = [];
  const done = runAthena("SELECT 1", { fetch, pollMs: 5, signal: controller.signal, onState: (s) => { states.push(s); if (s === "RUNNING") controller.abort(); } });
  await assert.rejects(done, (e) => e.name === "AbortError");
  assert.ok(calls.some((c) => c.url === `/api/cancel?id=${ID}`), "cancel was requested");
  const polls = calls.filter((c) => c.url.startsWith("/api/status?")).length;
  await new Promise((r) => setTimeout(r, 30));
  assert.equal(calls.filter((c) => c.url.startsWith("/api/status?")).length, polls, "no more polling after the abort");
  assert.ok(!calls.some((c) => c.url.startsWith("/athena-results/")));
});

test("runAthena: already aborted means no request at all", async () => {
  const { fetch, calls } = fakeApi();
  const controller = new AbortController();
  controller.abort();
  await assert.rejects(runAthena("SELECT 1", { fetch, signal: controller.signal }), (e) => e.name === "AbortError");
  assert.equal(calls.length, 0);
});

test("explainAthena: null when the statement compiles, the error text when it does not", async () => {
  const ok = fakeApi();
  assert.equal(await explainAthena("SELECT 1", { fetch: ok.fetch, pollMs: 0 }), null);
  assert.equal(JSON.parse(ok.calls[0].opts.body).sql, "EXPLAIN SELECT 1");
  assert.ok(!ok.calls.some((c) => c.url.startsWith("/athena-results/")), "the plan itself is not read");
  const bad = fakeApi({ states: [{ state: "FAILED", error: "line 1:8: Column 'x' cannot be resolved" }] });
  assert.equal(await explainAthena("SELECT x", { fetch: bad.fetch, pollMs: 0 }), "line 1:8: Column 'x' cannot be resolved");
});

test("explainAthena: only a planning error is returned as text: the API's refusal (400) and a FAILED query", async () => {
  const refused = fakeApi({ postReply: reply(400, { error: "Only one SELECT, WITH, SHOW, DESCRIBE or EXPLAIN statement is allowed." }) });
  assert.equal(await explainAthena("SELECT 1; SELECT 2", { fetch: refused.fetch, pollMs: 0 }), "Only one SELECT, WITH, SHOW, DESCRIBE or EXPLAIN statement is allowed.");
  const failed = fakeApi({ states: [{ state: "RUNNING" }, { state: "FAILED", error: "SYNTAX_ERROR: line 1:8: mismatched input" }] });
  assert.equal(await explainAthena("SELEC 1", { fetch: failed.fetch, pollMs: 0 }), "SYNTAX_ERROR: line 1:8: mismatched input");
  assert.equal(await explainAthena("SELEC 1", { fetch: fakeApi({ states: [{ state: "FAILED", error: null }] }).fetch, pollMs: 0 }), "FAILED");
});

test("explainAthena: a failure that says nothing about the SQL is thrown, not returned as a compile error", async () => {
  const busy = fakeApi({ postReply: reply(429, { error: "3 queries are already running; try again shortly." }) });
  await assert.rejects(explainAthena("SELECT 1", { fetch: busy.fetch, pollMs: 0 }), (e) => e.status === 429 && /already running/.test(e.message));
  const internal = fakeApi({ postReply: reply(500, { error: "internal error" }) });
  await assert.rejects(explainAthena("SELECT 1", { fetch: internal.fetch, pollMs: 0 }), (e) => e.status === 500);
  const gateway = async () => ({ ok: false, status: 502, json: async () => { throw new SyntaxError("Unexpected token <"); }, text: async () => "<html>" });
  await assert.rejects(explainAthena("SELECT 1", { fetch: gateway, pollMs: 0 }), /HTTP 502/);
  const offline = async () => { throw new TypeError("Failed to fetch"); };
  await assert.rejects(explainAthena("SELECT 1", { fetch: offline, pollMs: 0 }), { name: "TypeError", message: "Failed to fetch" });
  const pollFails = async (url) => (url === "/api/query" ? reply(200, { id: ID }) : reply(503, { error: "unavailable" }));
  await assert.rejects(explainAthena("SELECT 1", { fetch: pollFails, pollMs: 0 }), (e) => e.status === 503);
  await assert.rejects(explainAthena("SELECT 1", { fetch: fakeApi({ states: [{ state: "CANCELLED" }] }).fetch, pollMs: 0 }), /CANCELLED/);
  const controller = new AbortController();
  controller.abort();
  await assert.rejects(explainAthena("SELECT 1", { fetch: fakeApi().fetch, signal: controller.signal }), (e) => e.name === "AbortError");
});

// ---- the browser engine, on a fake DuckDB ----------------------------------------------------------------------------

const MANIFEST = {
  tables: {
    trades: ["2026-11-20", "2026-11-21", "2026-11-22"].map((date) => ({ key: `curated/trades/venue=kalshi/date=${date}/p.parquet`, date, bytes: 1, venue: "kalshi" })),
    "results/pairs": [{ key: "curated/results/pairs/date=2026-11-20/p.parquet", date: "2026-11-20", bytes: 1 }],
  },
};

/** A table as DuckDB-WASM returns it (Arrow): schema.fields, numRows, getChildAt(j).get(i). */
function arrowTable(columns) {
  const names = Object.keys(columns);
  const n = columns[names[0]].values.length;
  return {
    schema: { fields: names.map((name) => ({ name, type: { toString: () => columns[name].type } })) },
    numRows: n,
    getChildAt: (j) => ({ get: (i) => columns[names[j]].values[i] }),
  };
}

function fakeBrowser(answer = () => arrowTable({ x: { type: "Int32", values: [1] } })) {
  const queries = [];
  let loads = 0;
  const conn = { query: async (sql) => { queries.push(sql); return answer(sql); } };
  const browser = new Browser({ origin: "https://page.test", load: async () => { loads++; return conn; } });
  return { browser, queries, loads: () => loads };
}

test("Browser.init starts DuckDB once", async () => {
  const { browser, loads } = fakeBrowser();
  await Promise.all([browser.init(), browser.init()]);
  await browser.init();
  assert.equal(loads(), 1);
});

test("Browser.ensureViews builds a view per table over absolute addresses, and rebuilds only what changed", async () => {
  const { browser, queries } = fakeBrowser();
  await browser.ensureViews(MANIFEST, ["trades", "pairs"], "2026-11-20", "2026-11-21");
  assert.equal(queries.length, 2);
  assert.ok(queries.some((q) => q.startsWith("CREATE OR REPLACE VIEW trades AS") &&
    q.includes("'https://page.test/curated/trades/venue=kalshi/date=2026-11-20/p.parquet', 'https://page.test/curated/trades/venue=kalshi/date=2026-11-21/p.parquet'")), queries.join("\n"));
  assert.ok(queries.some((q) => q.startsWith("CREATE OR REPLACE VIEW pairs AS") && q.includes("'https://page.test/curated/results/pairs/date=2026-11-20/p.parquet'")));

  queries.length = 0;
  await browser.ensureViews(MANIFEST, ["trades", "pairs"], "2026-11-20", "2026-11-21");           // same plan: nothing
  assert.equal(queries.length, 0);
  await browser.ensureViews(MANIFEST, ["trades"], "2026-11-20", "2026-11-22");                    // the range grew: trades only
  assert.equal(queries.length, 1);
  assert.ok(queries[0].startsWith("CREATE OR REPLACE VIEW trades"));
  queries.length = 0;
  await browser.ensureViews(MANIFEST, ["trades", "pairs"], "2026-11-20", "2026-11-22");           // pairs again, trades the same
  assert.equal(queries.length, 0);                                                                // pairs is small: its plan never changed
  await browser.ensureViews(MANIFEST, ["trades"], "2026-11-01", "2026-11-02");                    // no file: an empty view
  assert.equal(queries.length, 1);
  assert.ok(queries[0].endsWith("WHERE false"), queries[0]);
});

test("Browser.run returns a Result with the Arrow type names", async () => {
  const table = arrowTable({
    pair_id: { type: "Utf8", values: ["KXA", "KXB"] },
    n: { type: "Int64", values: [3n, 10n] },
    day: { type: "Date32<DAY>", values: [1794268800000, null] },
  });
  const { browser, queries } = fakeBrowser(() => table);
  const out = await browser.run("SELECT * FROM pairs");
  assert.deepEqual(queries, ["SELECT * FROM pairs"]);
  assert.deepEqual(out.columns, ["pair_id", "n", "day"]);
  assert.deepEqual(out.types, ["Utf8", "Int64", "Date32<DAY>"]);
  assert.deepEqual(out.rows, [["KXA", 3n, 1794268800000], ["KXB", 10n, null]]);
  assert.equal(out.engine, "browser");
  assert.equal(typeof out.ms, "number");
  assert.ok(out.ms >= 0);
  assert.equal(out.scannedBytes, null);
});

test("Browser.run keeps two columns of the same name apart", async () => {
  const table = arrowTable({ a: { type: "Int32", values: [1] } });
  table.schema.fields.push({ name: "a", type: { toString: () => "Int32" } });
  table.getChildAt = (j) => ({ get: () => [10, 20][j] });
  const { browser } = fakeBrowser(() => table);
  assert.deepEqual((await browser.run("SELECT 10 AS a, 20 AS a")).rows, [[10, 20]]);
});

test("Browser.run: zero rows still has its columns", async () => {
  const { browser } = fakeBrowser(() => arrowTable({ a: { type: "Int32", values: [] }, b: { type: "Utf8", values: [] } }));
  const out = await browser.run("SELECT a, b FROM x WHERE false");
  assert.deepEqual(out.columns, ["a", "b"]);
  assert.equal(out.rows.length, 0);
});

test("Browser.explain runs EXPLAIN and returns the error text, or null", async () => {
  const { browser, queries } = fakeBrowser((sql) => {
    if (sql.includes("nope")) throw new Error("Binder Error: Referenced column \"nope\" not found");
    return arrowTable({ explain_key: { type: "Utf8", values: ["physical_plan"] } });
  });
  assert.equal(await browser.explain("SELECT 1"), null);
  assert.equal(queries[0], "EXPLAIN SELECT 1");
  assert.equal(await browser.explain("SELECT nope"), 'Binder Error: Referenced column "nope" not found');
});

test("Browser.run lets a query's own error through", async () => {
  const { browser } = fakeBrowser(() => { throw new Error("Catalog Error: Table with name nope does not exist!"); });
  await assert.rejects(browser.run("SELECT * FROM nope"), /Catalog Error/);
});
