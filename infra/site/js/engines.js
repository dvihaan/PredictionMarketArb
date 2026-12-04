// The two engines that run a query for the page, how the page chooses between them, and the guard against a result that
// arrives after the user has moved on. No DOM: `fetch` and the DuckDB loader are passed in where a test needs to fake them.
//
//     const out = await new Browser().run(sql);                      // after browser.ensureViews(manifest, namedTables(sql), from, to)
//     const out = await runAthena(sql, { fetch, onState, signal });
//
// Both give a Result {columns, types, rows, engine, ms, scannedBytes}: `types` are Arrow type names ("Utf8", "Int64",
// "Decimal[18e+2]", ...) in the browser and "text" on Athena (its CSV has only text); `rows` are arrays of values, Arrow
// values in the browser and strings on Athena; `scannedBytes` is what Athena billed for, null in the browser (not measured).

import { viewPlan, viewSql } from "./data.js";
import { DUCKDB_WASM } from "./versions.js";

/** Above this many bytes of Parquet to download, Auto runs a query on Athena. Measured on the live page 2026-12-04: memory,
 *  not download, is the browser's limit (Q8 needed 2.05 GB of DuckDB-WASM memory for 53 MB of files over 18 days); the library
 *  questions read at most about 50 MB over every day so far; one day of `books` is about 45 MB (design §6). */
export const THRESHOLD_BYTES = 50_000_000;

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
      rows.push(row);
      row = [];
      field = "";
      open = false;
    } else {
      field += ch;
      open = true;
    }
  }
  if (open) { row.push(field); rows.push(row); }
  return rows;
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

/** DuckDB-WASM in this browser, with one view per table over the Parquet files the page serves. */
export class Browser {
  #starting = null;
  #built = new Map();                      // table -> the plan its view was built from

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

  /** Makes the views of `tables` over the manifest's files for the days from `from` to `to` (see data.js `viewPlan`),
   *  rebuilding only a view whose plan differs from the one it was built from. */
  async ensureViews(manifest, tables, from, to) {
    await this.init();
    for (const [table, plan] of Object.entries(viewPlan(manifest, tables, from, to))) {
      const signature = JSON.stringify(plan);
      if (this.#built.get(table) === signature) continue;
      await this.conn.query(viewSql(table, plan.keys.map((key) => `${this.origin}/${key}`), plan));
      this.#built.set(table, signature);
    }
  }

  /** Runs `sql` and gives its Result; DuckDB's error (about the query) is thrown as it is. */
  async run(sql) {
    await this.init();
    const t0 = performance.now();
    const table = await this.conn.query(sql);
    const fields = table.schema.fields;
    const columns = fields.map((_, j) => table.getChildAt(j));        // by position, as two columns may have one name
    const rows = [];
    for (let i = 0; i < table.numRows; i++) rows.push(columns.map((column) => column.get(i)));
    return { columns: fields.map((f) => f.name), types: fields.map((f) => String(f.type)), rows, engine: "browser",
             ms: Math.round(performance.now() - t0), scannedBytes: null };
  }

  /** null when DuckDB can plan `sql` (the views of its tables must exist), else its error text. */
  async explain(sql) {
    try {
      await this.init();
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

/** Runs `sql` on Athena and gives its Result, all rows: they are read from the result CSV (the API's /api/results stops at
 *  1,000). `fetch` is the page's fetch (it sends the sign-in cookie and handles a 401). */
export async function runAthena(sql, { fetch, onState, signal, pollMs } = {}) {
  const t0 = performance.now();
  const { id, status } = await startAndWait(sql, { fetch, onState, signal, pollMs });
  const r = await fetch(status.csv ?? `/athena-results/${encodeURIComponent(id)}.csv`, { cache: "no-store", signal });
  if (!r.ok) throw new Error(`result CSV: HTTP ${r.status}`);
  const [columns = [], ...rows] = parseCsv(await r.text());
  return { columns, types: columns.map(() => "text"), rows, engine: "athena",
           ms: status.ms ?? Math.round(performance.now() - t0), scannedBytes: status.scanned_bytes ?? 0 };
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
