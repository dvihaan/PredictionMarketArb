// Runs the pair explorer's own reads (infra/site/js/explore-data.js READS) in DuckDB-WASM (its blocking Node build), the way the
// research page runs them, and prints the rows as text. tests/test_explorer_reads.py checks them against the tables and Q2.
//
//     node tools/wasm/run_explorer.mjs [--wasm ALIAS] STORE_DIR PAIR FROM TO
//
// STORE_DIR is a local store of published results (it must hold curated/manifest.json), PAIR a pair id, FROM and TO days
// (YYYY-MM-DD). ALIAS is a package of tools/wasm/package.json: the candidate whose version is DUCKDB_WASM in
// infra/site/js/versions.js unless given. Prints JSON, {"pairInfo": {"columns": [...], "rows": [[...], ...]}, "count": ..., ...}
// with every value as text in the form of tools/wasm/run_queries.mjs (NULL is "", booleans are true and false, a decimal keeps
// its scale) and a double as JavaScript writes it (the shortest digits that read back as the same double, so Python's float()
// gives it exactly); a read that cannot be filled or run is {"error": "..."}.
//
// Each read is filled by explore-data.js `readSql` with the explorer's defaults (so `rows` reads every row of the range, and
// `minutePrices` leaves out suspect rows and incomplete days as Q2 does), and its views are the page's own, as run_queries.mjs
// makes them: js/data.js `namedTables`, `viewPlan` and `viewSql` over [FROM, TO]. The dates the reads accept are the first and
// last day with daily_quality results.
import fs from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { DUCKDB_WASM } from "../../infra/site/js/versions.js";
import { namedTables, viewPlan, viewSql } from "../../infra/site/js/data.js";
import { READS, readSql } from "../../infra/site/js/explore-data.js";

const HERE = path.dirname(fileURLToPath(import.meta.url));

const fail = (message) => {
  process.stderr.write(`error: ${message}\n`);
  process.exit(2);
};

// ---- DuckDB-WASM (as run_queries.mjs starts it) ------------------------------------------------------------------------

/** The candidate of package.json whose version is `version`: its alias. */
function aliasOf(version) {
  const { dependencies } = JSON.parse(fs.readFileSync(path.join(HERE, "package.json"), "utf8"));
  const found = Object.keys(dependencies).filter((alias) => dependencies[alias] === `npm:@duckdb/duckdb-wasm@${version}`);
  if (found.length !== 1) fail(`DUCKDB_WASM ${version} (infra/site/js/versions.js) is not one of the candidates of tools/wasm/package.json`);
  return found[0];
}

/** {duckdb, db, conn}: the blocking Node build of the package `alias`, started, with one connection. */
async function startWasm(alias) {
  const dist = path.join(HERE, "node_modules", alias, "dist");
  if (!fs.existsSync(dist)) fail(`no ${alias} in tools/wasm/node_modules: run npm install in tools/wasm`);
  const duckdb = createRequire(import.meta.url)(path.join(dist, "duckdb-node-blocking.cjs"));
  const bundle = (name) => ({ mainModule: path.join(dist, `duckdb-${name}.wasm`), mainWorker: path.join(dist, `duckdb-node-${name}.worker.cjs`) });
  const db = await duckdb.createDuckDB({ mvp: bundle("mvp"), eh: bundle("eh") }, new duckdb.VoidLogger(), duckdb.NODE_RUNTIME);
  await db.instantiate(() => {});
  db.open({});
  return { duckdb, db, conn: db.connect() };
}

// ---- values as text ----------------------------------------------------------------------------------------------------

/** Python's str(Decimal) of the number `unscaled` / 10^scale (as run_queries.mjs writes it). */
function decimalText(words, scale) {
  let unscaled = 0n;
  for (let i = words.length - 1; i >= 0; i--) unscaled = (unscaled << 32n) | BigInt(words[i]);
  if (unscaled >> BigInt(32 * words.length - 1)) unscaled -= 1n << BigInt(32 * words.length);   // two's complement
  const digits = (unscaled < 0n ? -unscaled : unscaled).toString();
  const whole = digits.padStart(scale + 1, "0");
  const text = scale === 0 ? whole : `${whole.slice(0, whole.length - scale)}.${whole.slice(whole.length - scale)}`;
  return unscaled < 0n ? "-" + text : text;
}

/** The text of a cell of an Arrow column of the type `field.type` (printed as "Utf8", "Int64", "Float64", ...). */
function cellText(value, field) {
  if (value === null || value === undefined) return "";
  const type = String(field.type);
  if (type === "Utf8") return value;
  if (type === "Bool") return value ? "true" : "false";
  if (/^U?Int(8|16|32|64)$/.test(type)) return String(value);
  if (/^Float(32|64)$/.test(type)) return String(value);
  if (type.startsWith("Decimal")) return decimalText(value, field.type.scale);
  throw new Error(`column ${field.name} has type ${type}, which a read is not expected to return`);
}

function rowsOf(conn, sql) {
  const table = conn.query(sql);
  const fields = table.schema.fields;
  const columns = fields.map((_, j) => table.getChildAt(j));
  const rows = [];
  for (let i = 0; i < table.numRows; i++) rows.push(fields.map((field, j) => cellText(columns[j].get(i), field)));
  return { columns: fields.map((f) => f.name), rows };
}

// ---- the views (as the page makes them) --------------------------------------------------------------------------------

/** One view per table of `tables` (data.js `viewPlan` and `viewSql`), over the store's files registered under their manifest
 *  keys. */
function buildViews(wasm, storeDir, manifest, registered, tables, from, to) {
  const { duckdb, db, conn } = wasm;
  for (const [table, plan] of Object.entries(viewPlan(manifest, tables, from, to))) {
    for (const key of plan.keys) {
      if (registered.has(key)) continue;
      db.registerFileURL(key, path.join(storeDir, ...key.split("/")), duckdb.DuckDBDataProtocol.NODE_FS, false);
      registered.add(key);
    }
    conn.query(viewSql(table, plan.keys, plan));
  }
}

// ---- the command -------------------------------------------------------------------------------------------------------

async function main(argv) {
  let alias = null;
  const args = [];
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === "--wasm") alias = argv[++i];
    else args.push(argv[i]);
  }
  if (args.length !== 4) fail("usage: run_explorer.mjs [--wasm ALIAS] STORE_DIR PAIR FROM TO");
  const [storeDir, pair, from, to] = args;
  for (const day of [from, to]) if (!/^\d{4}-\d{2}-\d{2}$/.test(day)) fail(`${day} is not a date (YYYY-MM-DD)`);
  const manifestPath = path.join(storeDir, "curated", "manifest.json");
  if (!fs.existsSync(manifestPath)) fail(`${manifestPath} does not exist (python -m recorder.compact --manifest-only writes it)`);
  const manifest = JSON.parse(fs.readFileSync(manifestPath, "utf8"));
  const wasm = await startWasm(alias ?? aliasOf(DUCKDB_WASM));
  const registered = new Set();

  const days = (manifest.tables["results/daily_quality"] ?? []).map((e) => e.date).filter((d) => d !== undefined).sort();
  if (days.length === 0) fail("the data has no daily_quality results yet");
  const dates = [days[0], days[days.length - 1]];
  buildViews(wasm, storeDir, manifest, registered, ["pairs"], ...dates);
  const distinct = (column) => rowsOf(wasm.conn, `SELECT DISTINCT ${column} FROM pairs WHERE ${column} IS NOT NULL`).rows.map((r) => r[0]);
  const world = { dates, pairs: distinct("pair_id"), families: distinct("family") };

  const out = {};
  for (const [name, query] of Object.entries(READS)) {
    try {
      const given = { pair, from, to };
      const values = Object.fromEntries(Object.entries(given).filter(([key]) => query.params.some((p) => p.name === key)));
      const sql = readSql(name, values, world);
      buildViews(wasm, storeDir, manifest, registered, namedTables(sql), from, to);
      out[name] = rowsOf(wasm.conn, sql);
    } catch (e) {
      out[name] = { error: `${e.name === "Error" ? "" : e.name + ": "}${String(e.message).split("\n")[0]}`.slice(0, 300) };
    }
  }
  process.stdout.write(JSON.stringify(out) + "\n");
}

main(process.argv.slice(2)).catch((e) => fail(`${e.stack ?? e}`.split("\n").slice(0, 3).join(" | ")));
