// Runs the query library in DuckDB-WASM (its blocking Node build), the way the research page will, and prints the rows as
// text. research/wasm_parity.py compares them with the laptop's DuckDB.
//
//     node tools/wasm/run_queries.mjs [--wasm ALIAS] STORE_DIR FROM TO [IDS]
//     node tools/wasm/run_queries.mjs [--wasm ALIAS] --version
//
// STORE_DIR is a local store of published results (it must hold curated/manifest.json), FROM and TO are days
// (YYYY-MM-DD), IDS are query ids separated by commas ("q01,q07a", "q03_opportunities"; every query without it).
// ALIAS is a package of tools/wasm/package.json: the candidate whose version is DUCKDB_WASM in infra/site/js/versions.js
// unless given. Prints JSON, {"q01_gap_overview": {"columns": [...], "rows": [[...], ...]}, ...} with every value as text
// in the form of research.check_engines.normalize (NULL is "", booleans are true and false, a decimal keeps its scale),
// and a query that cannot be filled or run as {"error": "..."}. --version prints {"wasm": "1.32.0", "duckdb": "v1.4.3"}.
//
// Each query is filled by js/library.js and its views are the page's own (tools/wasm/wasm_store.mjs: js/data.js
// `namedTables` says which tables the filled SQL names, `viewPlan` which of the manifest's Parquet files each view reads and
// `viewSql` the statement), so this check tests the page's code, not a copy. Defaults come from the data: the first and last
// day with daily_quality results; a required pair filter is the pair with most pair_quotes rows from FROM to TO, as
// research/check_engines.py picks it.
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { DUCKDB_WASM } from "../../infra/site/js/versions.js";
import { namedTables } from "../../infra/site/js/data.js";
import { fill, loadLibrary, resolveDefaults } from "../../infra/site/js/library.js";
import { aliasOf, checkDays, errorText, fail, openStore, rowsOf, startWasm } from "./wasm_store.mjs";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const QUERIES = path.join(HERE, "..", "..", "research", "queries");

const quote = (value) => "'" + value.replaceAll("'", "''") + "'";

/** The pair with most pair_quotes rows from `from` to `to` (the view must be made). */
function busiestPair(conn, from, to) {
  const { rows } = rowsOf(conn, `SELECT pair_id, count(*) AS n FROM pair_quotes WHERE date BETWEEN ${quote(from)} AND ${quote(to)} ` +
                                "GROUP BY pair_id ORDER BY n DESC, pair_id LIMIT 1");
  if (rows.length === 0) throw new Error(`no pair_quotes rows from ${from} to ${to}, so there is no busiest pair`);
  return rows[0][0];
}

/** The library: every file of research/queries, parsed by js/library.js's loadLibrary as the page loads it. */
async function library() {
  const files = fs.readdirSync(QUERIES).filter((n) => n.endsWith(".sql")).sort();
  const index = JSON.stringify({ queries: files.map((file) => ({ id: file.slice(0, -4), file })) });
  return (await loadLibrary(async (p) => (p === "library/index.json" ? index : fs.readFileSync(path.join(QUERIES, p.slice("library/".length)), "utf8")))).queries;
}

/** {columns, rows} or {error} of one query. */
function answer(query, views, from, to, dates, pairs, families) {
  try {
    const values = { from, to };
    for (const p of query.params) {
      if (p.kind === "pair" && p.default === "" && !(p.name in values)) {
        views.build(["pair_quotes"], from, to);
        values[p.name] = busiestPair(views.wasm.conn, from, to);
      }
    }
    for (const name of Object.keys(values)) if (!query.params.some((p) => p.name === name)) delete values[name];
    const sql = fill(query, values, dates, pairs, families);
    const days = { ...resolveDefaults(query, dates[1], dates[0]), ...values };
    views.build(namedTables(sql), days.from ?? dates[0], days.to ?? dates[1]);
    return rowsOf(views.wasm.conn, sql);
  } catch (e) {
    return { error: errorText(e) };
  }
}

async function main(argv) {
  let alias = null;
  let showVersion = false;
  const args = [];
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === "--wasm") alias = argv[++i];
    else if (argv[i] === "--version") showVersion = true;
    else args.push(argv[i]);
  }
  const wasm = await startWasm(alias ?? aliasOf(DUCKDB_WASM));
  if (showVersion) {
    const duckdb = rowsOf(wasm.conn, "SELECT version()").rows[0][0];
    process.stdout.write(JSON.stringify({ wasm: wasm.version, duckdb }) + "\n");
    return;
  }
  if (args.length < 3 || args.length > 4) fail("usage: run_queries.mjs [--wasm ALIAS] STORE_DIR FROM TO [IDS]");
  const [storeDir, from, to] = args;
  checkDays(from, to);
  const { views, dates, pairs, families } = openStore(wasm, storeDir);

  const all = await library();
  const wanted = args[3] ? args[3].split(",").map((s) => s.trim()).filter(Boolean) : null;
  const queries = [...all.values()].filter((q) => wanted === null || wanted.some((id) => q.id === id || q.id.startsWith(id + "_")));
  for (const id of wanted ?? []) if (![...all.keys()].some((k) => k === id || k.startsWith(id + "_"))) fail(`no query ${id} in research/queries`);
  const out = {};
  for (const q of queries) out[q.id] = answer(q, views, from, to, dates, pairs, families);
  process.stdout.write(JSON.stringify(out) + "\n");
}

main(process.argv.slice(2)).catch((e) => fail(`${e.stack ?? e}`.split("\n").slice(0, 3).join(" | ")));
