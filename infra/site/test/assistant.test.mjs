// Tests for js/assistant.js (the plain-English assistant: the ask flow with its self-check, the messages, the spend line and the
// state that decides what reaches the editor):
//     node --test infra/site/test/
// The box and the answer card need a browser: the headless check of the page covers them. Nothing here touches the real API: `api`,
// `explain` and the clock are fakes.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import {
  ANSWER_TIMEOUT_MS, EXPLAIN_MORE, MAX_ERROR, MAX_EDITOR_SQL, RATE_TEXT, TIMEOUT_TEXT,
  askEngine, askFlow, askInPlainEnglish, capText, createAssistant, extraStatementText, makeApi, makeExplain, phaseText, putNote, rangeForSql,
  spendText, takePendingAsk,
} from "../js/assistant.js";
import * as engines from "../js/engines.js";
import { sha256Hex } from "../js/engines.js";

// ---- fakes ------------------------------------------------------------------------------------------------------------------

/** A clock that only moves when the flow sleeps: `now()` is the time in ms, `sleep(ms)` moves it. */
function clock() {
  const c = { t: 0, sleeps: 0 };
  c.now = () => c.t;
  c.sleep = async (ms, signal) => {
    signal?.throwIfAborted();
    c.t += ms;
    c.sleeps++;
  };
  return c;
}

/** An error the way `api()` of engines.js makes it for an HTTP failure: a message, the status and the parsed body. */
const httpError = (status, body) => Object.assign(new Error(body?.error ?? `HTTP ${status}`), { status, body });

const PENDING = { state: "pending", answer: null, error: null };
const SQL1 = "SELECT pair_id FROM pairs";
const SQL2 = "SELECT pair_id, count(*) FROM pairs GROUP BY pair_id";
const done = (sql = SQL1, extra = {}) => ({
  state: "done", answer: { sql, explanation: "Lists the pairs.", engine: "both", ...extra.answer }, error: null, model: "a-model",
  ms: 11000, cost_usd: 0.08, month_spent_usd: 3.1, cap_usd: 50, ...extra.reply,
});

/** A fake API. `answers[n]` are the replies to the polls of the n-th question (the last one repeats); `refuse[n]` is what the n-th
 *  POST throws instead of answering. `asks` are the bodies posted, `polls` the ids polled. */
function fakeApi({ answers = [], refuse = [], pollError = () => null } = {}) {
  const asks = [];
  const polls = [];
  const taken = new Map();
  return {
    asks, polls,
    async ask(payload) {
      asks.push(payload);
      if (refuse[asks.length - 1]) throw refuse[asks.length - 1];
      return { id: `id${asks.length}` };
    },
    async answer(id) {
      polls.push(id);
      const failure = pollError(polls.length, id);
      if (failure) throw failure;
      const script = answers[Number(id.slice(2)) - 1] ?? [PENDING];
      const n = taken.get(id) ?? 0;
      taken.set(id, n + 1);
      return script[Math.min(n, script.length - 1)];
    },
  };
}

/** A fake `explain`: the n-th call gives `results[n]` (null: compiles). `calls` are [sql, engine] of every call. */
function fakeExplain(results = []) {
  const calls = [];
  const explain = async (sql, engine) => {
    calls.push([sql, engine]);
    return results[calls.length - 1] ?? null;
  };
  explain.calls = calls;
  return explain;
}

/** The common arguments of `askFlow`. */
function flow(overrides = {}) {
  const c = clock();
  const api = overrides.api ?? fakeApi({ answers: [[done()]] });
  const explain = overrides.explain ?? fakeExplain();
  return { question: "Which pairs have a gap?", engine: "both", api, explain, now: c.now, sleep: c.sleep, clock: c, ...overrides };
}

// ---- askFlow: the self-check ------------------------------------------------------------------------------------------------

test("askFlow: SQL that compiles the first time is checked once and asked for once", async () => {
  const args = flow({ api: fakeApi({ answers: [[PENDING, PENDING, done()]] }) });
  const out = await askFlow(args);
  assert.equal(out.answer.sql, SQL1);
  assert.equal(out.answer.explanation, "Lists the pairs.");
  assert.deepEqual(out.check, { ok: true, error: null });
  assert.deepEqual(out.ids, ["id1"]);
  assert.equal(args.api.asks.length, 1);
  assert.deepEqual(args.api.polls, ["id1", "id1", "id1"]);
  assert.deepEqual(args.explain.calls, [[SQL1, "both"]]);
});

test("askFlow: the ask carries the question, the engine and the editor's SQL; a first ask has no retry_of and no error", async () => {
  const args = flow({ editorSql: "SELECT 1", engine: "athena" });
  await askFlow(args);
  assert.deepEqual(args.api.asks, [{ question: "Which pairs have a gap?", engine: "athena", editor_sql: "SELECT 1", retry_of: null, error: null }]);
  const bare = flow();
  await askFlow(bare);
  assert.equal(bare.api.asks[0].editor_sql, null);
});

test("askFlow: SQL that fails and then compiles is asked twice, the second ask carrying retry_of and the error", async () => {
  const args = flow({ api: fakeApi({ answers: [[done(SQL1)], [done(SQL2)]] }), explain: fakeExplain(["Catalog Error: column foo not found"]), editorSql: "SELECT 1" });
  const out = await askFlow(args);
  assert.equal(args.api.asks.length, 2);
  assert.deepEqual(args.api.asks[1], { question: "Which pairs have a gap?", engine: "both", editor_sql: "SELECT 1", retry_of: "id1", error: "Catalog Error: column foo not found" });
  assert.equal(out.answer.sql, SQL2);                                   // the fix is what is shown
  assert.deepEqual(out.check, { ok: true, error: null });
  assert.deepEqual(out.ids, ["id1", "id2"]);
  assert.deepEqual(args.explain.calls.map((c) => c[0]), [SQL1, SQL2]);
});

test("askFlow: SQL that fails twice is not ok, with the second error, and there is no third ask", async () => {
  const args = flow({ api: fakeApi({ answers: [[done(SQL1)], [done(SQL2)], [done("SELECT 3")]] }), explain: fakeExplain(["first error", "second error", "third error"]) });
  const out = await askFlow(args);
  assert.equal(out.check.ok, false);
  assert.equal(out.check.error, "second error");
  assert.equal(out.answer.sql, SQL2);
  assert.equal(args.api.asks.length, 2);
  assert.equal(args.explain.calls.length, 2);
  assert.deepEqual(out.ids, ["id1", "id2"]);
});

test("askFlow: an error longer than the API accepts is cut, so the retry is not refused as a bad request", async () => {
  assert.equal(MAX_ERROR, 2000);
  const args = flow({ api: fakeApi({ answers: [[done()], [done(SQL2)]] }), explain: fakeExplain(["x".repeat(MAX_ERROR + 500)]) });
  await askFlow(args);
  assert.equal(args.api.asks[1].error.length, MAX_ERROR);
});

test("askFlow: the check runs where the answer will run: the answer's engine goes to `explain`", async () => {
  for (const engine of ["duckdb", "both", "athena"]) {
    const args = flow({ api: fakeApi({ answers: [[done(SQL1, { answer: { engine } })]] }) });
    await askFlow(args);
    assert.deepEqual(args.explain.calls, [[SQL1, engine]]);
  }
});

test("askFlow: when the retry cannot be asked (a refusal), the first answer is shown as not compiling, with why there was no second try", async () => {
  const args = flow({ api: fakeApi({ answers: [[done()]], refuse: [null, httpError(429, { error: "slow down" })] }), explain: fakeExplain(["no such column"]) });
  const out = await askFlow(args);
  assert.deepEqual(out.check, { ok: false, error: "no such column" });
  assert.equal(out.answer.sql, SQL1);
  assert.equal(out.retryError, RATE_TEXT);
  assert.deepEqual(out.ids, ["id1"]);
  assert.equal(args.api.asks.length, 2);
});

test("askFlow: a check that could not run (not a compile error) is said so and is not retried", async () => {
  const args = flow({ explain: async () => { throw new Error("The views could not be made"); } });
  const out = await askFlow(args);
  assert.equal(out.check.ok, false);
  assert.equal(out.check.error, "The views could not be made");
  assert.equal(out.unchecked, true);
  assert.equal(args.api.asks.length, 1);
});

test("askFlow: what the user sees of the cost: time and cost of both tries added, the month's spend as of the last", async () => {
  const args = flow({
    api: fakeApi({ answers: [[done(SQL1, { reply: { ms: 11000, cost_usd: 0.08, month_spent_usd: 3.0 } })], [done(SQL2, { reply: { ms: 7000, cost_usd: 0.06, month_spent_usd: 3.06, cap_usd: 75 } })]] }),
    explain: fakeExplain(["boom"]),
  });
  const { meta } = await askFlow(args);
  assert.equal(meta.ms, 18000);
  assert.ok(Math.abs(meta.cost_usd - 0.14) < 1e-9);
  assert.equal(meta.month_spent_usd, 3.06);
  assert.equal(meta.cap_usd, 75);
  assert.equal(meta.model, "a-model");
});

test("askFlow: onState tells the phases: asking, waiting, checking; the second try is attempt 2", async () => {
  const seen = [];
  const args = flow({ api: fakeApi({ answers: [[done()], [done(SQL2)]] }), explain: fakeExplain(["boom"]), onState: (s) => seen.push(s) });
  await askFlow(args);
  assert.deepEqual(seen.map((s) => `${s.phase}${s.attempt}`), ["asking1", "waiting1", "checking1", "asking2", "waiting2", "checking2"]);
  assert.equal(seen[2].engine, "both");
  assert.equal(seen[3].error, "boom");
});

// ---- askFlow: waiting and failing -------------------------------------------------------------------------------------------

test("askFlow: an answer still pending after 5.5 minutes is an error, and polling stops", async () => {
  assert.equal(ANSWER_TIMEOUT_MS, 330_000);
  const args = flow({ api: fakeApi({ answers: [[PENDING]] }) });
  await assert.rejects(askFlow(args), { message: TIMEOUT_TEXT });
  assert.equal(TIMEOUT_TEXT, "The assistant did not answer in time");
  const polled = args.api.polls.length;
  assert.ok(polled > 1);
  assert.ok(args.clock.t >= 330_000 && args.clock.t < 330_000 + 5000, `stopped at ${args.clock.t} ms`);
  await new Promise((r) => setImmediate(r));
  assert.equal(args.api.polls.length, polled, "nothing polls after the error");
  assert.equal(args.api.asks.length, 1);
  assert.equal(args.explain.calls.length, 0);
});

test("askFlow: an answer that arrives just inside 5.5 minutes is taken", async () => {
  const pending = Array(218).fill(PENDING);
  const args = flow({ api: fakeApi({ answers: [[...pending, done()]] }), pollMs: 1500 });
  const out = await askFlow(args);                                       // 218 pending polls = 327 s, the answer at 328.5 s
  assert.equal(out.check.ok, true);
});

test("askFlow: a 402 is the cap message, with the cap and the month's spend", async () => {
  const args = flow({ api: fakeApi({ refuse: [httpError(402, { error: "used up", cap_usd: 50, month_spent_usd: 49.97 })] }) });
  await assert.rejects(askFlow(args), (e) => {
    assert.match(e.message, /\$50\b/);
    assert.match(e.message, /\$49\.97\b/);
    assert.equal(e.message, capText({ cap_usd: 50, month_spent_usd: 49.97 }));
    return true;
  });
  assert.equal(args.api.polls.length, 0);
});

test("capText: names the cap and the spend as the API gave them, never a fixed 50, and the API's own text when it gave neither", () => {
  assert.equal(capText({ cap_usd: 50, month_spent_usd: 49.97 }), "The assistant's monthly budget ($50) is used up: $49.97 spent this month. It starts again next month.");
  assert.match(capText({ cap_usd: 75, month_spent_usd: 74.5 }), /\$75\)/);
  assert.match(capText({ cap_usd: 62.5, month_spent_usd: 62.4 }), /\$62\.50\)/);
  assert.equal(capText({ cap_usd: 50 }), "The assistant's monthly budget ($50) is used up. It starts again next month.");
  assert.equal(capText({ error: "the API's words" }), "the API's words");
});

test("askFlow: a 429 is the 'too many questions' message", async () => {
  const args = flow({ api: fakeApi({ refuse: [httpError(429, { error: "Too many questions in a minute (5); wait a little and try again." })] }) });
  await assert.rejects(askFlow(args), { message: "Too many questions just now; try again in a minute" });
  assert.equal(RATE_TEXT, "Too many questions just now; try again in a minute");
  assert.equal(args.api.polls.length, 0);
});

test("askFlow: a 400 shows the API's reason; any other failure of the ask says it could not be sent", async () => {
  await assert.rejects(askFlow(flow({ api: fakeApi({ refuse: [httpError(400, { error: "question must be text of 1 to 2,000 characters." })] }) })),
                       { message: "question must be text of 1 to 2,000 characters." });
  await assert.rejects(askFlow(flow({ api: fakeApi({ refuse: [new TypeError("Failed to fetch")] }) })),
                       { message: "The question could not be sent (Failed to fetch)" });
});

test("askFlow: an answer in the error state is an error with the assistant's own words", async () => {
  const args = flow({ api: fakeApi({ answers: [[PENDING, { ...PENDING, state: "error", error: "The assistant's answer was cut off" }]] }) });
  await assert.rejects(askFlow(args), { message: "The assistant's answer was cut off" });
  assert.equal(args.explain.calls.length, 0);
});

test("askFlow: a finished answer without SQL is 'The assistant gave no SQL', and nothing is checked", async () => {
  const args = flow({ api: fakeApi({ answers: [[{ ...done(), answer: { sql: "  ", explanation: "?", engine: "both" } }]] }) });
  await assert.rejects(askFlow(args), { message: "The assistant gave no SQL" });
  assert.equal(args.explain.calls.length, 0);
});

test("askFlow: a poll that fails is tried again, up to three failures in a row; a 404 is final", async () => {
  const flaky = (n) => (n === 2 || n === 3 ? new TypeError("Failed to fetch") : null);
  const ok = await askFlow(flow({ api: fakeApi({ answers: [[PENDING, done()]], pollError: flaky }) }));
  assert.equal(ok.check.ok, true);
  const always = flow({ api: fakeApi({ pollError: () => new TypeError("Failed to fetch") }) });
  await assert.rejects(askFlow(always), /The answer could not be read \(Failed to fetch\)/);
  assert.equal(always.api.polls.length, 3);
  const gone = flow({ api: fakeApi({ pollError: () => httpError(404, { error: "unknown question" }) }) });
  await assert.rejects(askFlow(gone), { message: "unknown question" });
  assert.equal(gone.api.polls.length, 1);
});

test("askFlow: aborting stops it where it is: no more polls, no check, no retry, and a check that returns after the abort is not an answer", async () => {
  const stop = new AbortController();
  const api = fakeApi({ answers: [[PENDING]] });
  const args = flow({ api, signal: stop.signal, sleep: async (ms, signal) => { signal.throwIfAborted(); if (api.polls.length === 2) stop.abort(); } });
  await assert.rejects(askFlow(args), (e) => e.name === "AbortError");
  assert.equal(api.polls.length, 2);
  assert.equal(args.explain.calls.length, 0);

  const second = new AbortController();
  const late = flow({ api: fakeApi({ answers: [[done()], [done(SQL2)]] }), signal: second.signal,
                      explain: async () => { second.abort(); return "an error that came back after the abort"; } });
  await assert.rejects(askFlow(late), (e) => e.name === "AbortError");
  assert.equal(late.api.asks.length, 1, "no retry after Cancel");

  const third = new AbortController();                                  // a check that says "compiles" after the abort is no answer either
  const ok = flow({ signal: third.signal, explain: async () => { third.abort(); return null; } });
  await assert.rejects(askFlow(ok), (e) => e.name === "AbortError");
});

// ---- the real API and the real check ----------------------------------------------------------------------------------------

test("makeApi: POST /api/ask carries the SHA-256 of the exact body, GET /api/answer takes the id", async () => {
  const calls = [];
  const fetch = async (url, init) => {
    calls.push([url, init]);
    return { ok: true, status: 200, json: async () => ({ id: "abc" }) };
  };
  const api = makeApi(fetch);
  const payload = { question: "Why é ✓?", engine: "both", editor_sql: null, retry_of: null, error: null };
  assert.deepEqual(await api.ask(payload), { id: "abc" });
  const [url, init] = calls[0];
  assert.equal(url, "/api/ask");
  assert.equal(init.method, "POST");
  assert.equal(init.body, JSON.stringify(payload));
  assert.equal(init.headers["x-amz-content-sha256"], await sha256Hex(init.body));
  assert.equal(init.headers["content-type"], "application/json");
  await api.answer("a b");
  assert.equal(calls[1][0], "/api/answer?id=a%20b");
});

test("makeApi: a failure carries the status and the body, which askFlow turns into its messages", async () => {
  const api = makeApi(async () => ({ ok: false, status: 402, json: async () => ({ error: "used up", cap_usd: 50, month_spent_usd: 50 }) }));
  await assert.rejects(api.ask({ question: "q", engine: "both" }), (e) => e.status === 402 && e.body.cap_usd === 50);
});

test("makeExplain: the browser checks 'duckdb' and 'both' (views for the range and the plan together), Athena checks 'athena'", async () => {
  const log = [];
  const ctx = {
    manifest: { tables: {} }, fetch: "the page's fetch",
    browser: { async explainWith(...a) { log.push(["browser", ...a]); return null; } },
  };
  const athena = async (sql, opts) => { log.push(["athena", sql, opts.fetch]); return "athena says no"; };
  const explain = makeExplain(ctx, () => ({ from: "2026-11-26", to: "2026-12-02" }), athena);
  const sql = "SELECT * FROM pair_quotes q JOIN pairs p USING (pair_id)";
  assert.equal(await explain(sql, "duckdb", {}), null);
  assert.deepEqual(log, [["browser", ctx.manifest, ["pair_quotes", "pairs"], "2026-11-26", "2026-12-02", sql]]);
  log.length = 0;
  assert.equal(await explain(sql, "both", {}), null);
  assert.equal(log[0][0], "browser");
  log.length = 0;
  assert.equal(await explain(sql, "athena", {}), "athena says no");
  assert.deepEqual(log, [["athena", sql, "the page's fetch"]]);
});

test("makeExplain: SQL with a ; and more SQL after it is not planned anywhere: its error says why, and nothing runs (M4)", async () => {
  const ctx = { manifest: { tables: {} }, fetch: () => assert.fail("nothing is sent to Athena"),
                browser: { explainWith: () => assert.fail("nothing is planned in the browser: EXPLAIN a; b would run b") } };
  const explain = makeExplain(ctx, () => ({ from: "2026-11-26", to: "2026-12-02" }), () => assert.fail("nor on Athena"));
  for (const engine of ["both", "duckdb", "athena"]) {
    assert.equal(await explain("SELECT 1\nFROM pairs;\nDROP VIEW pairs", engine, {}), extraStatementText(2), engine);
  }
  assert.match(extraStatementText(2), /^Line 2: a ; with more SQL after it/);
  // a ; that ends the SQL, or one in a comment or a text, is not a second statement
  const planned = [];
  const fine = makeExplain({ manifest: { tables: {} }, browser: { async explainWith(m, t, f, to, sql) { planned.push(sql); return null; } } },
                           () => ({ from: "2026-11-26", to: "2026-12-02" }));
  for (const sql of ["SELECT 1;", "SELECT ';' AS s", "SELECT 1 -- a; b"]) assert.equal(await fine(sql, "both", {}), null, sql);
  assert.equal(planned.length, 3);
});

test("the assistant's self-check of an answer with two statements reports 'did not compile' with the reason, asks once more, runs nothing", async () => {
  const runs = [];
  const ctx = { manifest: { tables: {} }, browser: { async explainWith(m, t, f, to, sql) { runs.push(sql); return null; } } };
  const twice = "SELECT pair_id FROM pairs; DROP VIEW pairs";
  const api = fakeApi({ answers: [[done(twice)], [done(twice)]] });
  const { assistant } = assistantOn(fakeSqlMode(), { api, explain: makeExplain(ctx, () => ({ from: "2026-11-26", to: "2026-12-02" })) });
  await assistant.ask("q");
  assert.deepEqual(assistant.state.result.check, { ok: false, error: extraStatementText(1) });
  assert.equal(assistant.state.result.unchecked, undefined);                  // "Did not compile", not "Could not check"
  assert.equal(api.asks.length, 2);
  assert.equal(api.asks[1].error, extraStatementText(1));
  assert.deepEqual(runs, []);
});

/** A fake `fetch` of the API for Athena's side: POST /api/query is answered by `post(n)` (a reply, or a throw) and /api/status by `status`. */
function athenaFetch({ post = () => ({ ok: true, status: 200, json: async () => ({ id: "11111111-2222-3333-4444-555555555555" }) }), status = { state: "SUCCEEDED" } } = {}) {
  const calls = [];
  const fetch = async (url, init = {}) => {
    calls.push(url);
    if (url === "/api/query") return post(calls.filter((u) => u === "/api/query").length);
    if (url.startsWith("/api/status?")) {
      const s = typeof status === "function" ? status(calls.filter((u) => u.startsWith("/api/status?")).length) : status;
      return { ok: true, status: 200, json: async () => ({ error: null, ...s }) };
    }
    throw new Error(`unexpected request ${url}`);
  };
  return { fetch, calls };
}
const httpReply = (status, body) => ({ ok: status < 300, status, json: async () => body });
const athenaAnswer = [[done(SQL1, { answer: { engine: "athena" } })], [done(SQL2, { answer: { engine: "athena" } })]];

/** `makeExplain` with the real `explainAthena` (polling without pauses) on `fetch`. */
function realAthenaCheck(fetch) {
  const { explainAthena } = engines;
  return makeExplain({ fetch }, () => ({ from: "2026-11-26", to: "2026-12-02" }), (sql, o) => explainAthena(sql, { ...o, pollMs: 0 }));
}

test("a busy Athena during the check (429), an error of the server or a network failure: 'could not check', one ask, no retry", async () => {
  const failures = {
    "429 busy": { post: () => httpReply(429, { error: "3 queries are already running; try again shortly." }), shown: /already running/ },
    "500": { post: () => httpReply(500, { error: "internal error" }), shown: /internal error/ },
    "network": { post: () => { throw new TypeError("Failed to fetch"); }, shown: /Failed to fetch/ },
    "status poll fails": { status: () => { throw new TypeError("Failed to fetch"); }, shown: /Failed to fetch/ },
  };
  for (const [name, { post, status, shown }] of Object.entries(failures)) {
    const wire = athenaFetch({ post, status });
    const args = flow({ api: fakeApi({ answers: athenaAnswer }), explain: realAthenaCheck(wire.fetch) });
    const out = await askFlow(args);
    assert.equal(out.check.ok, false, name);
    assert.equal(out.unchecked, true, name);
    assert.match(out.check.error, shown, name);
    assert.equal(out.answer.sql, SQL1, name);
    assert.equal(args.api.asks.length, 1, `${name}: no retry ask`);
    assert.equal(out.retryError, undefined, name);
  }
});

test("a plan that FAILED on Athena (or that the API refuses with a 400) did not compile: it is retried once, with Athena's error", async () => {
  for (const [name, wire] of [["FAILED", athenaFetch({ status: (n) => (n === 1 ? { state: "FAILED", error: "COLUMN_NOT_FOUND: line 1:8: Column 'x' cannot be resolved" } : { state: "SUCCEEDED" }) })],
                              ["400", athenaFetch({ post: (n) => (n === 1 ? httpReply(400, { error: "line 1:1: mismatched input" }) : httpReply(200, { id: "11111111-2222-3333-4444-555555555555" })) })]]) {
    const args = flow({ api: fakeApi({ answers: athenaAnswer }), explain: realAthenaCheck(wire.fetch) });
    const out = await askFlow(args);
    assert.equal(args.api.asks.length, 2, name);
    assert.equal(args.api.asks[1].retry_of, "id1", name);
    assert.match(args.api.asks[1].error, /Column 'x'|mismatched input/, name);
    assert.deepEqual(out.check, { ok: true, error: null }, name);
    assert.equal(out.unchecked, undefined, name);
    assert.equal(out.answer.sql, SQL2, name);
  }
  const twice = athenaFetch({ status: { state: "FAILED", error: "still wrong" } });
  const args = flow({ api: fakeApi({ answers: athenaAnswer }), explain: realAthenaCheck(twice.fetch) });
  const out = await askFlow(args);
  assert.deepEqual(out.check, { ok: false, error: "still wrong" });
  assert.equal(out.unchecked, undefined);
  assert.equal(args.api.asks.length, 2);
});

test("the browser's check is 'could not check' too when DuckDB cannot start (its views cannot be made): no retry", async () => {
  const ctx = { manifest: { tables: {} }, browser: { async explainWith() { throw new Error("DuckDB-WASM could not be loaded"); } } };
  const args = flow({ explain: makeExplain(ctx, () => ({ from: "2026-11-26", to: "2026-12-02" })) });
  const out = await askFlow(args);
  assert.equal(out.unchecked, true);
  assert.equal(out.check.error, "DuckDB-WASM could not be loaded");
  assert.equal(args.api.asks.length, 1);
});

test("an abort during the Athena check ends the ask: it is not a compile error to retry", async () => {
  const stop = new AbortController();
  const wire = athenaFetch({ status: () => { stop.abort(); throw stop.signal.reason; } });
  const args = flow({ signal: stop.signal, api: fakeApi({ answers: athenaAnswer }), explain: realAthenaCheck(wire.fetch) });
  await assert.rejects(askFlow(args), (e) => e.name === "AbortError");
  assert.equal(args.api.asks.length, 1);
});

// ---- the words ----------------------------------------------------------------------------------------------------------------

test("spendText: 'Claude on Bedrock · N s · this month $X of $50', built from ms, the month's spend and the cap", () => {
  assert.equal(spendText({ ms: 11000, month_spent_usd: 3.1, cap_usd: 50 }), "Claude on Bedrock · 11 s · this month $3.10 of $50");
  assert.equal(spendText({ ms: 11400, month_spent_usd: 3, cap_usd: 75 }), "Claude on Bedrock · 11 s · this month $3.00 of $75");     // the cap is the API's, not 50
  assert.equal(spendText({ ms: 400, month_spent_usd: 0, cap_usd: 50 }), "Claude on Bedrock · 1 s · this month $0.00 of $50");
  assert.equal(spendText({ ms: 11000, month_spent_usd: null, cap_usd: null }), "Claude on Bedrock · 11 s");
  assert.equal(spendText({ ms: null, month_spent_usd: 3.1, cap_usd: 50 }), "Claude on Bedrock · this month $3.10 of $50");
  assert.equal(spendText({ ms: 11000, month_spent_usd: 3.1, cap_usd: 62.5 }), "Claude on Bedrock · 11 s · this month $3.10 of $62.50");
});

test("phaseText: what the progress line says", () => {
  assert.equal(phaseText(null), "Asking Claude…");
  assert.equal(phaseText({ phase: "asking", attempt: 1 }), "Asking Claude…");
  assert.equal(phaseText({ phase: "waiting", attempt: 1 }), "Claude is writing the SQL…");
  assert.equal(phaseText({ phase: "checking", attempt: 1, engine: "athena" }), "Checking that it compiles on Athena…");
  assert.equal(phaseText({ phase: "checking", attempt: 1, engine: "both" }), "Checking that it compiles in your browser…");
  assert.equal(phaseText({ phase: "checking", attempt: 1, engine: "duckdb" }), "Checking that it compiles in your browser…");
  assert.equal(phaseText({ phase: "asking", attempt: 2 }), "It did not compile; asking Claude to fix it…");
  assert.equal(phaseText({ phase: "waiting", attempt: 2 }), "It did not compile; Claude is fixing it…");
  assert.equal(phaseText({ phase: "checking", attempt: 2, engine: "duckdb" }), "Checking the fix compiles in your browser…");
});

// ---- the assistant: what the engine control, the editor and the hand-over decide -----------------------------------------------

test("askEngine: Auto is 'both'; a chosen engine is that engine", () => {
  assert.equal(askEngine({ engine: "browser", auto: "browser", forced: false }), "both");
  assert.equal(askEngine({ engine: "athena", auto: "athena", forced: false }), "both");
  assert.equal(askEngine({ engine: "browser", auto: "athena", forced: true }), "browser");
  assert.equal(askEngine({ engine: "athena", auto: "browser", forced: true }), "athena");
});

/** An SQL mode's surface as the assistant uses it, with a log of every change of the editor (and of the data range, in `ranges`). */
function fakeSqlMode({ sql = "", engine = { engine: "browser", auto: "browser", forced: false }, range = { from: "2026-11-26", to: "2026-12-02" } } = {}) {
  const sqlMode = {
    edits: [], sql, engineState: engine, focused: 0, range, ranges: [], log: [],
    getSql: () => sqlMode.sql,
    setSql(text) { sqlMode.edits.push(text); sqlMode.log.push("sql"); sqlMode.sql = text; },
    engine: () => sqlMode.engineState,
    dataRange: () => ({ ...sqlMode.range }),
    setDataRange(range) { sqlMode.ranges.push(range); sqlMode.log.push("range"); sqlMode.range = { ...range }; },
    focusAsk() { sqlMode.focused++; },
  };
  return sqlMode;
}

/** An assistant on fakes; `settled()` waits for the ask in flight. */
function assistantOn(sqlMode, { api = fakeApi({ answers: [[done()]] }), explain = fakeExplain(), ctx = {} } = {}) {
  const c = clock();
  const assistant = createAssistant({ ctx, api, explain, now: c.now, sleep: c.sleep });
  assistant.attach(sqlMode);
  return { assistant, api, explain, ctx };
}

test("the engine control decides the engine of the ask: Auto asks for 'both', Browser and Athena for themselves", async () => {
  for (const [state, expected] of [[{ engine: "browser", auto: "browser", forced: false }, "both"],
                                   [{ engine: "athena", auto: "browser", forced: true }, "athena"],
                                   [{ engine: "browser", auto: "athena", forced: true }, "browser"]]) {
    const { assistant, api } = assistantOn(fakeSqlMode({ engine: state }));
    await assistant.ask("a question");
    assert.equal(api.asks[0].engine, expected);
  }
});

test("the ask sends the editor's SQL as context, none when the editor is empty or too long for the API", async () => {
  const a = assistantOn(fakeSqlMode({ sql: "SELECT 1 FROM pairs" }));
  await a.assistant.ask("q");
  assert.equal(a.api.asks[0].editor_sql, "SELECT 1 FROM pairs");
  const b = assistantOn(fakeSqlMode({ sql: " \n " }));
  await b.assistant.ask("q");
  assert.equal(b.api.asks[0].editor_sql, null);
  const c = assistantOn(fakeSqlMode({ sql: "x".repeat(MAX_EDITOR_SQL + 1) }));
  await c.assistant.ask("q");
  assert.equal(c.api.asks[0].editor_sql, null);
  assert.equal(MAX_EDITOR_SQL, 20000);
});

test("the answer never reaches the editor by itself: only 'Put in the editor' does, as one change", async () => {
  const sqlMode = fakeSqlMode({ sql: "SELECT my_own_sql" });
  const { assistant } = assistantOn(sqlMode, { api: fakeApi({ answers: [[done(SQL1)]] }) });
  await assistant.ask("a question");
  assert.equal(assistant.state.result.answer.sql, SQL1);
  assert.deepEqual(sqlMode.edits, [], "the answer is on the card, not in the editor");
  assert.equal(sqlMode.getSql(), "SELECT my_own_sql");
  assistant.putInEditor();
  assert.deepEqual(sqlMode.edits, [SQL1]);
  assert.equal(assistant.state.put, true);
  // not by a failed check, an error or a retry either
  const failing = fakeSqlMode();
  const b = assistantOn(failing, { api: fakeApi({ answers: [[done()], [done(SQL2)]] }), explain: fakeExplain(["e1", "e2"]) });
  await b.assistant.ask("q");
  assert.equal(b.assistant.state.result.check.ok, false);
  const c = assistantOn(failing, { api: fakeApi({ refuse: [httpError(429, {})] }) });
  await c.assistant.ask("q");
  assert.deepEqual(failing.edits, []);
});

test("'Put in the editor' goes to the SQL mode now mounted (SQL mode is mounted again at every tab switch)", async () => {
  const before = fakeSqlMode();
  const { assistant } = assistantOn(before);
  await assistant.ask("q");
  const after = fakeSqlMode();
  assistant.attach(after);
  assistant.putInEditor();
  assert.deepEqual(before.edits, []);
  assert.deepEqual(after.edits, [SQL1]);
});

test("'Explain more' asks again about the same SQL, in the dialect it was written for, through the same flow", async () => {
  const sqlMode = fakeSqlMode({ sql: "SELECT my_own_sql", engine: { engine: "athena", auto: "browser", forced: true } });
  const api = fakeApi({ answers: [[done(SQL1, { answer: { engine: "duckdb" } })], [done(SQL1, { answer: { explanation: "A longer one.", engine: "duckdb" } })]] });
  const { assistant, explain } = assistantOn(sqlMode, { api });
  await assistant.ask("a question");
  await assistant.explainMore();
  assert.equal(EXPLAIN_MORE, "Explain this SQL in more detail: what each part does and what the columns mean.");
  assert.deepEqual(api.asks[1], { question: EXPLAIN_MORE, engine: "browser", editor_sql: SQL1, retry_of: null, error: null });
  assert.equal(assistant.state.result.answer.explanation, "A longer one.");
  assert.equal(explain.calls.length, 2, "its answer is checked like any other");
  assert.deepEqual(sqlMode.edits, []);
  assert.equal(assistant.state.put, false);
});

test("an ask from guided mode sends the question's SQL as editor_sql, once, and leaves the editor alone", async () => {
  const ctx = { navigate: (hash) => { ctx.went = hash; } };
  askInPlainEnglish(ctx, "SELECT filled FROM pair_quotes", "Q3 · Taker opportunities");
  assert.equal(ctx.went, "#sql");
  const pending = takePendingAsk(ctx);
  assert.deepEqual(pending, { sql: "SELECT filled FROM pair_quotes", label: "Q3 · Taker opportunities" });
  assert.equal(takePendingAsk(ctx), null, "taken once");
  const sqlMode = fakeSqlMode({ sql: "SELECT what_the_user_wrote" });
  const api = fakeApi({ answers: [[done()], [done()]] });
  const { assistant } = assistantOn(sqlMode, { api });
  assistant.setContext(pending);
  assert.deepEqual(assistant.state.context, pending);
  await assistant.ask("q1");
  await assistant.ask("q2");
  assert.equal(api.asks[0].editor_sql, "SELECT filled FROM pair_quotes");
  assert.equal(api.asks[1].editor_sql, "SELECT what_the_user_wrote", "the hand-over is for the first ask");
  assert.equal(assistant.state.context, null);
  assert.deepEqual(sqlMode.edits, []);
  assert.equal(sqlMode.getSql(), "SELECT what_the_user_wrote");
});

test("Cancel stops the wait: no more polls, the ask is over, and it says it was cancelled", async () => {
  const api = fakeApi({ answers: [[PENDING]] });
  const c = clock();
  const sqlMode = fakeSqlMode();
  let assistant;
  const sleep = async (ms, signal) => {
    signal?.throwIfAborted();
    c.t += ms;
    if (api.polls.length === 2) assistant.cancel();
    signal?.throwIfAborted();
  };
  assistant = createAssistant({ ctx: {}, api, explain: fakeExplain(), now: c.now, sleep });
  assistant.attach(sqlMode);
  const running = assistant.ask("q");
  assert.equal(assistant.state.running, true);
  await running;
  const polled = api.polls.length;
  assert.equal(polled, 2);
  assert.equal(assistant.state.running, false);
  assert.deepEqual(assistant.state.message, { text: "Cancelled", bad: false });
  assert.equal(assistant.state.result, null);
  await new Promise((r) => setImmediate(r));
  assert.equal(api.polls.length, polled);
});

test("an ask in flight is kept in the state, so a view mounted later shows it; only one runs at a time", async () => {
  const api = fakeApi({ answers: [[PENDING, PENDING, done()]] });
  const { assistant } = assistantOn(fakeSqlMode(), { api });
  const seen = [];
  assistant.onChange(() => seen.push(assistant.state.running));
  const first = assistant.ask("q");
  const second = assistant.ask("another");                              // ignored while one is running
  await Promise.all([first, second]);
  assert.equal(api.asks.length, 1);
  assert.ok(seen.includes(true) && seen.at(-1) === false);
  assert.equal(assistant.state.question, "q");
});

test("a failure is a message to show, a retry limit is not a crash: the 402 and 429 end up as the state's message", async () => {
  const a = assistantOn(fakeSqlMode(), { api: fakeApi({ refuse: [httpError(402, { cap_usd: 50, month_spent_usd: 49.99 })] }) });
  await a.assistant.ask("q");
  assert.deepEqual(a.assistant.state.message, { text: capText({ cap_usd: 50, month_spent_usd: 49.99 }), bad: true });
  const b = assistantOn(fakeSqlMode(), { api: fakeApi({ refuse: [httpError(429, {})] }) });
  await b.assistant.ask("q");
  assert.deepEqual(b.assistant.state.message, { text: RATE_TEXT, bad: true });
  const c = assistantOn(fakeSqlMode(), { api: fakeApi({ answers: [[PENDING]] }) });
  await c.assistant.ask("q");
  assert.deepEqual(c.assistant.state.message, { text: TIMEOUT_TEXT, bad: true });
  assert.equal(c.assistant.state.running, false);
});

test("a refused ask (429, 402, 400, no network) gives back guided mode's context, so the next ask still has it (M6)", async () => {
  const context = { sql: "SELECT filled FROM pair_quotes", label: "Q3 · Taker opportunities" };
  for (const [name, refusal] of [["429", httpError(429, {})], ["402", httpError(402, { cap_usd: 50, month_spent_usd: 50 })],
                                 ["400", httpError(400, { error: "question must be text" })], ["network", new TypeError("Failed to fetch")]]) {
    const api = fakeApi({ answers: [[done()]], refuse: [refusal] });
    const sqlMode = fakeSqlMode({ sql: "SELECT what_the_user_wrote" });
    const { assistant } = assistantOn(sqlMode, { api });
    assistant.setContext(context);
    await assistant.ask("q1");
    assert.equal(assistant.state.message.bad, true, name);
    assert.deepEqual(assistant.state.context, context, `${name}: the context note is back`);
    await assistant.ask("q2");
    assert.equal(api.asks[1].editor_sql, context.sql, `${name}: the next ask sends it`);
    assert.equal(assistant.state.context, null, `${name}: used once it went out`);
  }
});

test("an ask that got an id keeps its context used, even when it fails later (the question went out with it)", async () => {
  const context = { sql: "SELECT filled FROM pair_quotes", label: "Q3" };
  const { assistant } = assistantOn(fakeSqlMode(), { api: fakeApi({ answers: [[{ state: "error", error: "boom" }]] }) });
  assistant.setContext(context);
  await assistant.ask("q");
  assert.equal(assistant.state.message.text, "boom");
  assert.equal(assistant.state.context, null);
  // a context the user cleared during a refused ask is not brought back
  const b = assistantOn(fakeSqlMode(), { api: fakeApi({ refuse: [httpError(429, {})] }) });
  b.assistant.setContext(context);
  const asking = b.assistant.ask("q");
  b.assistant.setContext({ sql: "SELECT other", label: "Q4" });       // a newer hand-over arrived meanwhile: it wins
  await asking;
  assert.deepEqual(b.assistant.state.context, { sql: "SELECT other", label: "Q4" });
});

test("rangeForSql: the data range that covers the literal days of the SQL's date conditions on large tables, or null when it does", () => {
  const dates = ["2026-11-10", "2026-12-03"];
  const current = { from: "2026-11-26", to: "2026-12-02" };
  assert.deepEqual(rangeForSql("SELECT * FROM pair_quotes WHERE date BETWEEN '2026-11-18' AND '2026-11-20'", current, dates),
                   { from: "2026-11-18", to: "2026-12-02" });
  assert.deepEqual(rangeForSql("SELECT * FROM trades WHERE date IN ('2026-12-03', '2026-11-27')", current, dates), { from: "2026-11-26", to: "2026-12-03" });
  assert.equal(rangeForSql("SELECT * FROM books WHERE date = '2026-11-28'", current, dates), null);                    // covered
  assert.equal(rangeForSql("SELECT * FROM pairs WHERE date = '2026-11-01'", current, dates), null);                    // a small table
  assert.equal(rangeForSql("SELECT * FROM coverage WHERE date >= '2025-01-01'", current, dates), null);                // no data then
  assert.equal(rangeForSql("SELECT * FROM coverage WHERE date IN (SELECT DISTINCT date FROM daily_quality)", current, dates), null);
});

test("'Put in the editor' widens the data range to the answer's dates first, and the card says so; it leaves a covering range alone (I2)", async () => {
  const sql = "SELECT count(*) FROM pair_quotes WHERE date BETWEEN '2026-11-18' AND '2026-11-20'";
  const sqlMode = fakeSqlMode({ range: { from: "2026-11-26", to: "2026-12-02" } });
  const { assistant } = assistantOn(sqlMode, { api: fakeApi({ answers: [[done(sql)]] }), ctx: { dates: ["2026-11-10", "2026-12-03"] } });
  await assistant.ask("q");
  assistant.putInEditor();
  assert.deepEqual(sqlMode.ranges, [{ from: "2026-11-18", to: "2026-12-02" }]);
  assert.deepEqual(sqlMode.log, ["range", "sql"]);                       // the range first: the checks see the SQL with its days
  assert.deepEqual(assistant.state.widened, { from: "2026-11-18", to: "2026-12-02" });
  assert.equal(putNote(assistant.state.widened),
               "· In the editor now; Undo brings back what was there. The data range is now 2026-11-18 to 2026-12-02, to cover the dates in the SQL.");
  assert.equal(putNote(null), "· In the editor now; Undo brings back what was there.");
  const covered = fakeSqlMode({ range: { from: "2026-11-10", to: "2026-12-03" } });
  const b = assistantOn(covered, { api: fakeApi({ answers: [[done(sql)]] }), ctx: { dates: ["2026-11-10", "2026-12-03"] } });
  await b.assistant.ask("q");
  b.assistant.putInEditor();
  assert.deepEqual(covered.ranges, []);
  assert.equal(b.assistant.state.widened, null);
});

test("an earlier answer stays until a new one replaces it: a refused ask does not take it away", async () => {
  const { assistant, api } = assistantOn(fakeSqlMode(), { api: fakeApi({ answers: [[done()]], refuse: [null, httpError(429, {})] }) });
  await assistant.ask("q1");
  const first = assistant.state.result;
  await assistant.ask("q2");
  assert.equal(assistant.state.result, first);
  assert.equal(assistant.state.message.text, RATE_TEXT);
  assert.equal(api.asks.length, 2);
});

// ---- the source -----------------------------------------------------------------------------------------------------------------

test("assistant.js builds its screen from text nodes only: the explanation is model-written text and is never HTML", () => {
  const source = fs.readFileSync(path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "js", "assistant.js"), "utf8");
  for (const word of ["innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "createContextualFragment", "DOMParser"]) {
    assert.ok(!source.includes(word), `assistant.js uses ${word}`);
  }
});

test("assistant.js does not name the real site, bucket or account: nothing but placeholders in a public repository", () => {
  const source = fs.readFileSync(path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "js", "assistant.js"), "utf8");
  assert.ok(!/https?:\/\//.test(source), "assistant.js holds a web address");
  assert.ok(!/\b\d{12}\b/.test(source), "assistant.js holds a twelve-digit number (an account id?)");
});
