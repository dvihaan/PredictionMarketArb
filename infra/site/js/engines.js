// The two engines that run a query for the page, how the page chooses between them, and the guard against a result that
// arrives after the user has moved on. No DOM: `fetch` and the DuckDB loader are passed in where a test needs to fake them.
//
//     const out = await browser.runWith(manifest, namedTables(sql), from, to, sql, { stale });   // views and query, together
//     const out = await runAthena(sql, { fetch, onState, signal });
//
// Both give a Result {columns, types, rows, engine, ms, scannedBytes, capped, download}: `types` are Arrow type names ("Utf8",
// "Int64", "Decimal[18e+2]", ...) in the browser and "text" on Athena (its CSV has only text); `rows` are arrays of values, Arrow
// values in the browser and strings on Athena; `scannedBytes` is what Athena billed for, null in the browser (not measured).
// At most MAX_ROWS rows are loaded: `capped` is null when `rows` is the whole result, else {total}, the result's number of rows
// (null when it is not known: the browser stops reading at the cap). `download` is null, or {url, bytes} on Athena: the result
// file, which the page offers as a plain download; a CSV over MAX_CSV_BYTES is not read at all (`tooLarge`: no rows, no columns).

import { viewPlan, viewSql } from "./data.js";
import { DUCKDB_WASM } from "./versions.js";

/** Above this many bytes of Parquet to download, Auto runs a query on Athena. Measured on the live page 2026-12-04: memory,
 *  not download, is the browser's limit (Q8 needed 2.05 GB of DuckDB-WASM memory for 53 MB of files over 18 days); the library
 *  questions read at most about 50 MB over every day so far; one day of `books` is about 45 MB (design §6). */
export const THRESHOLD_BYTES = 50_000_000;

/** The most rows of a result the page loads (and so shows and puts in a download): more would freeze or crash the tab
 *  (`SELECT * FROM books` over one day is millions of rows). */
export const MAX_ROWS = 200_000;

/** Above this many bytes, Athena's result CSV is not read into the page at all: it is offered as a download. */
export const MAX_CSV_BYTES = 50_000_000;

/** "browser" or "athena". `forced` ("browser" or "athena", the user's choice) wins; then a library query's engine `note`
 *  ("athena" for a query known to be too heavy for the browser); then the estimated download `bytes` against the threshold. */
export function chooseEngine({ bytes, note, forced }) {
  if (forced === "browser" || forced === "athena") return forced;
  if (note === "athena") return "athena";
  return bytes > THRESHOLD_BYTES ? "athena" : "browser";
}

/** {auto, engine, forced} for an estimated download of `bytes` (and a library query's engine `note`): `auto` is what Auto picks,
 *  `engine` what will run, `forced` the user's choice ("browser" or "athena", null for Auto and for anything else). A choice stays
 *  until the user picks Auto, also where it is what Auto would pick. */
export function pickEngine({ bytes, note, forced }) {
  const choice = forced === "browser" || forced === "athena" ? forced : null;
  return { auto: chooseEngine({ bytes, note }), engine: chooseEngine({ bytes, note, forced: choice }), forced: choice };
}

/** The lowercase hex SHA-256 of the UTF-8 bytes of `text` (a promise: Web Crypto's digest is asynchronous). The API wants it
 *  for the body of every POST, as header x-amz-content-sha256. */
export async function sha256Hex(text) {
  const digest = await globalThis.crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
}

/** The rows of CSV text, each an array of strings (RFC 4180: a quoted value may hold commas, line breaks and "" for a
 *  quote). A line break ends a row, so there is no empty row after the last one, but a blank line between rows is a row of one
 *  empty value (what Athena writes for an empty value in a one-column result). */
export function parseCsv(text) {
  const rows = [];
  eachCsvRow(text, (row) => rows.push(row));
  return rows;
}

/** {columns, rows, total} of a result CSV `text`: its header, at most `maxRows` of its rows, and how many rows it holds (the whole
 *  text is read to count them, only the first `maxRows` are kept). */
export function readCsv(text, maxRows = MAX_ROWS) {
  let columns = null;
  const rows = [];
  let total = 0;
  eachCsvRow(text, (row) => {
    if (columns === null) columns = row;
    else if (total++ < maxRows) rows.push(row);
  });
  return { columns: columns ?? [], rows, total };
}

/** The rows of Athena's tab-separated text (what it writes for SHOW and DESCRIBE, with no header): each line split at its tabs,
 *  every value trimmed of the spaces Athena pads it with. No row after the last line break. */
export function parseTsv(text) {
  const lines = text.split(/\r?\n/);
  if (lines.at(-1) === "") lines.pop();
  return lines.map((line) => line.split("\t").map((value) => value.trim()));
}

/** The names of the columns of `rows` from Athena's text, which has no header: "result" for one column, else "column 1",
 *  "column 2", ... */
export function tsvColumns(rows) {
  const width = Math.max(1, ...rows.map((row) => row.length));
  return width === 1 ? ["result"] : Array.from({ length: width }, (_, j) => `column ${j + 1}`);
}

/** Calls `onRow(row)` for each row of CSV `text` (see `parseCsv`). */
function eachCsvRow(text, onRow) {
  let row = [];
  let field = "";
  let quoted = false;
  let open = false;                        // something of the current row has been read
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (quoted) {
      if (ch !== '"') field += ch;
      else if (text[i + 1] === '"') { field += '"'; i++; }
      else quoted = false;
    } else if (ch === '"') {
      quoted = open = true;
    } else if (ch === ",") {
      row.push(field);
      field = "";
      open = true;
    } else if (ch === "\n" || ch === "\r") {
      if (ch === "\r" && text[i + 1] === "\n") i++;
      row.push(field);
      onRow(row);
      row = [];
      field = "";
      open = false;
    } else {
      field += ch;
      open = true;
    }
  }
  if (open) { row.push(field); onRow(row); }
}

/** Hands out a token for each run; only the newest run's result may be drawn (`isCurrent`), so a slow answer to a question
 *  the user has left never replaces what is on screen. */
export class Runner {
  #latest = 0;

  next() {
    return ++this.#latest;
  }

  isCurrent(token) {
    return token === this.#latest;
  }
}

// ---- the browser: DuckDB-WASM ------------------------------------------------------------------------------------------

/** Starts DuckDB-WASM from jsDelivr (the version of versions.js) in a worker; its connection. */
async function loadDuckDB() {
  const duckdb = await import(`https://cdn.jsdelivr.net/npm/@duckdb/duckdb-wasm@${DUCKDB_WASM}/+esm`);
  const bundle = await duckdb.selectBundle(duckdb.getJsDelivrBundles());
  // A worker must come from the page's own origin: load the CDN's script from a tiny local one.
  const workerUrl = URL.createObjectURL(new Blob([`importScripts("${bundle.mainWorker}");`], { type: "text/javascript" }));
  const db = new duckdb.AsyncDuckDB(new duckdb.VoidLogger(), new Worker(workerUrl));
  await db.instantiate(bundle.mainModule, bundle.pthreadWorker);
  URL.revokeObjectURL(workerUrl);
  return db.connect();
}

// A string literal ('' inside it, and "quoted identifiers"), a -- comment (to a line feed or a carriage return, where DuckDB ends
// it too) or a /* */ comment: not code (one left open runs to the end).
const NOT_CODE = /'(?:[^']|'')*(?:'|$)|"(?:[^"]|"")*(?:"|$)|--[^\r\n]*|\/\*[\s\S]*?(?:\*\/|$)/g;
// A statement that only reads: it cannot change the page's views. EXPLAIN ANALYZE runs the statement it explains, so it is not one.
const READS = /^\s*(?:select|with|from|show|describe|explain(?!\s+analy[sz]e\b)|summarize)\b/i;

/** Whether every statement of `sql` only reads (starts, after its comments, with SELECT, WITH, FROM, SHOW, DESCRIBE, EXPLAIN or
 *  SUMMARIZE; not EXPLAIN ANALYZE, which runs what it explains). Anything else (CREATE, DROP, ALTER, ...) may have changed or
 *  dropped a view the page made. */
export function onlyReads(sql) {
  const code = sql.replace(NOT_CODE, " ");
  return code.split(";").every((statement) => statement.trim() === "" || READS.test(statement));
}

/** DuckDB-WASM in this browser, with one view per table over the Parquet files the page serves.
 *
 *  One thing at a time: making views and running a query on them are queued behind each other (a promise chain), so "make the
 *  views of these days, then run" is never split by another caller's views. Without that, a run whose views were already right
 *  could have its query queued behind another run's CREATE OR REPLACE VIEW for other days, and read those days (C1). The page
 *  uses `runWith` and `explainWith`, which hold the queue for the views and the query together. */
export class Browser {
  #starting = null;
  #built = new Map();                      // table -> the plan its view was built from: only views known to exist as planned
  #queue = Promise.resolve();              // the last piece of work queued: the next waits for it

  /** `origin` is where the files are served (the page's own); `load` starts DuckDB and gives a connection (a test's fake). */
  constructor({ origin = globalThis.location?.origin ?? "", load = loadDuckDB } = {}) {
    this.origin = origin;
    this.load = load;
    this.conn = null;
  }

  /** Starts DuckDB-WASM, once; a failed start can be tried again. */
  init() {
    this.#starting ??= this.load().then((conn) => { this.conn = conn; }, (e) => { this.#starting = null; throw e; });
    return this.#starting;
  }

  /** `work()` once everything queued before it has finished (however it ended); its promise. */
  #exclusive(work) {
    const done = this.#queue.then(() => work());
    this.#queue = done.then(() => {}, () => {});
    return done;
  }

  /** The views of `tables` for the days and then `sql`, with nothing of anyone else's in between: the Result, or undefined when
   *  `stale()` (the user has moved on) says so before the views are made or before the query runs (nothing is run then). */
  runWith(manifest, tables, from, to, sql, { stale = () => false } = {}) {
    return this.#exclusive(async () => {
      if (stale() || !(await this.#ensureViews(manifest, tables, from, to, stale)) || stale()) return undefined;
      return this.#run(sql);
    });
  }

  /** The views of `tables` for the days and then the plan of `sql` (`explain`), with nothing of anyone else's in between: null
   *  when DuckDB can plan it, else its error text. A view that cannot be made throws (that says nothing about the SQL). */
  explainWith(manifest, tables, from, to, sql) {
    return this.#exclusive(async () => {
      await this.#ensureViews(manifest, tables, from, to);
      return this.#explain(sql);
    });
  }

  /** Makes the views of `tables` over the manifest's files for the days from `from` to `to` (see data.js `viewPlan`),
   *  rebuilding only a view whose plan differs from the one it was built from. Queued as one piece of work: a query run after it
   *  by `run` may find other views (use `runWith`). */
  ensureViews(manifest, tables, from, to) {
    return this.#exclusive(() => this.#ensureViews(manifest, tables, from, to));
  }

  /** Runs `sql` and gives its Result (at most MAX_ROWS rows); DuckDB's error (about the query) is thrown as it is. */
  run(sql) {
    return this.#exclusive(() => this.#run(sql));
  }

  /** null when DuckDB can plan `sql` (the views of its tables must exist), else its error text. */
  explain(sql) {
    return this.#exclusive(() => this.#explain(sql));
  }

  /** True once the views are made; false when `stale()` stopped it between two views (those made are recorded). A view's plan is
   *  forgotten before its CREATE and recorded only after it, so `#built` never names a view that was not made as planned. */
  async #ensureViews(manifest, tables, from, to, stale = () => false) {
    await this.init();
    for (const [table, plan] of Object.entries(viewPlan(manifest, tables, from, to))) {
      const signature = JSON.stringify(plan);
      if (this.#built.get(table) === signature) continue;
      if (stale()) return false;
      this.#built.delete(table);
      await this.conn.query(viewSql(table, plan.keys.map((key) => `${this.origin}/${key}`), plan));
      this.#built.set(table, signature);
    }
    return true;
  }

  /** The Result of `sql`, read batch by batch (DuckDB streams it) until MAX_ROWS rows: reading stops there, so the rest of a
   *  huge result is never made. A statement that does not only read (`onlyReads`) may have changed the page's views: they are all
   *  made again before the next query. */
  async #run(sql) {
    await this.init();
    if (!onlyReads(sql)) this.#built.clear();
    const t0 = performance.now();
    const reader = await this.conn.send(sql, true);
    await reader.open();
    const fields = reader.schema.fields;
    const rows = [];
    let more = false;
    for await (const batch of reader) {
      const columns = fields.map((_, j) => batch.getChildAt(j));       // by position, as two columns may have one name
      const n = batch.numRows;
      for (let i = 0; i < n && !more; i++) {
        if (rows.length === MAX_ROWS) more = true;
        else rows.push(columns.map((column) => column.get(i)));
      }
      if (more) break;
    }
    return { columns: fields.map((f) => f.name), types: fields.map((f) => String(f.type)), rows, engine: "browser",
             ms: Math.round(performance.now() - t0), scannedBytes: null, capped: more ? { total: null } : null, download: null };
  }

  async #explain(sql) {
    try {
      await this.init();
      if (!onlyReads(sql)) this.#built.clear();
      await this.conn.query(`EXPLAIN ${sql}`);
      return null;
    } catch (e) {
      return String(e?.message ?? e);
    }
  }
}

// ---- Athena, through the page's /api ------------------------------------------------------------------------------------

/** The JSON of one API call; an error with the API's own message (`{"error": ...}`), else "<path>: HTTP <status>". The error has
 *  the HTTP `status` and the parsed `body` (null when it was not JSON) too, for a caller that words a status itself (the assistant). */
export async function api(fetch, path, init = {}) {
  const r = await fetch(path, { cache: "no-store", ...init });
  let body = null;
  try { body = await r.json(); } catch { /* the answer is not JSON (a gateway's page) */ }
  if (!r.ok) throw Object.assign(new Error(body?.error || `${path.split("?")[0]}: HTTP ${r.status}`), { status: r.status, body });
  return body;
}

/** The init of a POST of `payload` as JSON, for `api`: the API wants the lowercase hex SHA-256 of the exact body bytes as the header
 *  x-amz-content-sha256 (a promise: the digest is asynchronous). */
export async function postInit(payload, signal) {
  const body = JSON.stringify(payload);
  return { method: "POST", headers: { "content-type": "application/json", "x-amz-content-sha256": await sha256Hex(body) }, body, signal };
}

/** Waits `ms`, or rejects with the signal's reason as soon as it aborts. */
export function sleep(ms, signal) {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) { reject(signal.reason); return; }
    const onAbort = () => { clearTimeout(timer); reject(signal.reason); };
    const timer = setTimeout(() => { signal?.removeEventListener("abort", onAbort); resolve(); }, ms);
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

/** Starts `sql` on Athena (POST /api/query) and waits for it: {id, status} of the finished query (the /api/status answer).
 *  A query that did not succeed is an Error with Athena's reason. On `signal` aborting, the query is cancelled and the abort
 *  error thrown. `onState` hears "STARTING", then the API's QUEUED and RUNNING. `pollMs` fixes the pause between polls
 *  (default: 250 ms, doubling to 1.5 s). */
async function startAndWait(sql, { fetch, onState, signal, pollMs }) {
  signal?.throwIfAborted();
  onState?.("STARTING");
  const { id } = await api(fetch, "/api/query", await postInit({ sql }, signal));
  try {
    for (let attempt = 0; ; attempt++) {
      await sleep(pollMs ?? Math.min(1500, 250 * 2 ** attempt), signal);
      const status = await api(fetch, `/api/status?id=${encodeURIComponent(id)}`, { signal });
      if (status.state === "SUCCEEDED") return { id, status };
      if (status.state !== "QUEUED" && status.state !== "RUNNING") throw Object.assign(new Error(status.error || status.state), { athenaState: status.state });
      onState?.(status.state);
    }
  } catch (e) {
    if (signal?.aborted) await api(fetch, `/api/cancel?id=${encodeURIComponent(id)}`).catch(() => {});
    throw e;
  }
}

/** The message when the file Athena should have written for a statement cannot be read. */
export const NO_RESULT_FILE = "Athena wrote no CSV for this statement";

/** Runs `sql` on Athena and gives its Result: the rows are read from the file Athena wrote (the API's /api/results stops at
 *  1,000), at most MAX_ROWS of them. That is a CSV for a SELECT, and tab-separated text with no header for SHOW and DESCRIBE (the
 *  API's `output` names it). A CSV over MAX_CSV_BYTES (its Content-Length; CloudFront sends one for every file over 10 MB, the
 *  largest it compresses) is not read: the Result is `tooLarge`, with no rows, and its `download` offers the file. `fetch` is the
 *  page's fetch (it sends the sign-in cookie and handles a 401). */
export async function runAthena(sql, { fetch, onState, signal, pollMs } = {}) {
  const t0 = performance.now();
  const { id, status } = await startAndWait(sql, { fetch, onState, signal, pollMs });
  const done = (fields) => ({ engine: "athena", ms: status.ms ?? Math.round(performance.now() - t0),
                              scannedBytes: status.scanned_bytes ?? 0, capped: null, download: null, ...fields });
  const where = "output" in status ? status.output : status.csv ?? `/athena-results/${encodeURIComponent(id)}.csv`;
  if (!where) throw new Error(NO_RESULT_FILE);
  const r = await fetch(where, { cache: "no-store", signal });
  if (!r.ok) throw new Error(r.status === 403 || r.status === 404 ? `${NO_RESULT_FILE} (HTTP ${r.status})` : `result file: HTTP ${r.status}`);
  const declared = Number(r.headers?.get?.("content-length") ?? NaN);
  const download = { url: where, bytes: Number.isFinite(declared) ? declared : null };
  if (where.endsWith(".txt")) {
    const rows = parseTsv(await r.text());
    const columns = tsvColumns(rows);
    return done({ columns, types: columns.map(() => "text"), rows: rows.slice(0, MAX_ROWS),
                  capped: rows.length > MAX_ROWS ? { total: rows.length } : null, download });
  }
  if (Number.isFinite(declared) && declared > MAX_CSV_BYTES) {
    try { await r.body?.cancel?.(); } catch { /* nothing more to read anyway */ }
    return done({ columns: [], types: [], rows: [], tooLarge: true, download });
  }
  const { columns, rows, total } = readCsv(await r.text());
  return done({ columns, types: columns.map(() => "text"), rows, capped: total > rows.length ? { total } : null, download });
}

/** null when Athena can plan `sql` (`EXPLAIN` scans no data); the error text when it cannot: the API refused the statement (400) or
 *  the plan FAILED. Any other failure says nothing about the SQL and is thrown as it is: a busy Athena (429), an error of the API
 *  (5xx), a failed poll, a cancelled query, no network, an abort. */
export async function explainAthena(sql, { fetch, onState, signal, pollMs } = {}) {
  try {
    await startAndWait(`EXPLAIN ${sql}`, { fetch, onState, signal, pollMs });
    return null;
  } catch (e) {
    if (e?.status === 400 || e?.athenaState === "FAILED") return String(e.message);
    throw e;
  }
}
