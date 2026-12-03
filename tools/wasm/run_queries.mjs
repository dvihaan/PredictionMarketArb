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
// Each query is filled by js/library.js and its views are built as research/library.py `views` builds them: one view per
// table over the manifest's Parquet files (the small tables over every day, a large one over [FROM, TO] only, and an
// empty view with its columns when no file is in range), read with hive_partitioning, hive_types (date and venue as
// text) and union_by_name. Defaults come from the data: the first and last day with daily_quality results; a required
// pair filter is the pair with most pair_quotes rows from FROM to TO, as research/check_engines.py picks it.
import fs from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { DUCKDB_WASM } from "../../infra/site/js/versions.js";
import { fill, loadLibrary, resolveDefaults } from "../../infra/site/js/library.js";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const QUERIES = path.join(HERE, "..", "..", "research", "queries");

// As research/library.py: which tables are small (all days) and large ([FROM, TO]), where the files of a table are listed
// in the manifest, and which folders have a venue.
const SMALL_TABLES = ["pairs", "daily_quality", "episodes", "maker_fills_baseline", "maker_fills_live"];
const LARGE_TABLES = ["pair_quotes", "trades", "coverage", "books"];
const RESULT_TABLES = ["pair_quotes", ...SMALL_TABLES];
const BY_VENUE = ["trades", "books"];

const fail = (message) => {
  process.stderr.write(`error: ${message}\n`);
  process.exit(2);
};

// ---- DuckDB-WASM -----------------------------------------------------------------------------------------------------

/** The candidate of package.json whose version is `version`: its alias. */
function aliasOf(version) {
  const { dependencies } = JSON.parse(fs.readFileSync(path.join(HERE, "package.json"), "utf8"));
  const found = Object.keys(dependencies).filter((alias) => dependencies[alias] === `npm:@duckdb/duckdb-wasm@${version}`);
  if (found.length !== 1) fail(`DUCKDB_WASM ${version} (infra/site/js/versions.js) is not one of the candidates of tools/wasm/package.json`);
  return found[0];
}

/** {duckdb, db, conn, version}: the blocking Node build of the package `alias`, started, with one connection. */
async function startWasm(alias) {
  const dist = path.join(HERE, "node_modules", alias, "dist");
  if (!fs.existsSync(dist)) fail(`no ${alias} in tools/wasm/node_modules: run npm install in tools/wasm`);
  const duckdb = createRequire(import.meta.url)(path.join(dist, "duckdb-node-blocking.cjs"));
  const bundle = (name) => ({ mainModule: path.join(dist, `duckdb-${name}.wasm`), mainWorker: path.join(dist, `duckdb-node-${name}.worker.cjs`) });
  const db = await duckdb.createDuckDB({ mvp: bundle("mvp"), eh: bundle("eh") }, new duckdb.VoidLogger(), duckdb.NODE_RUNTIME);
  await db.instantiate(() => {});
  db.open({});
  const version = JSON.parse(fs.readFileSync(path.join(HERE, "node_modules", alias, "package.json"), "utf8")).version;
  return { duckdb, db, conn: db.connect(), version };
}

// ---- values as text, as research.check_engines.normalize writes them ---------------------------------------------------

/** Python's str(Decimal) of the number `unscaled` / 10^scale (DuckDB's Python client returns it with its scale kept). */
function decimalText(words, scale) {
  let unscaled = 0n;
  for (let i = words.length - 1; i >= 0; i--) unscaled = (unscaled << 32n) | BigInt(words[i]);
  if (unscaled >> BigInt(32 * words.length - 1)) unscaled -= 1n << BigInt(32 * words.length);   // two's complement
  const digits = (unscaled < 0n ? -unscaled : unscaled).toString();
  if (digits.length - 1 - scale < -6) throw new Error(`a decimal of scale ${scale} would be written in E notation by Python; not handled`);
  const whole = digits.padStart(scale + 1, "0");
  const text = scale === 0 ? whole : `${whole.slice(0, whole.length - scale)}.${whole.slice(whole.length - scale)}`;
  return unscaled < 0n ? "-" + text : text;
}

/** The text of a cell of an Arrow column of the type `type` (printed as "Utf8", "Int64", "Decimal[10e+3]", ...). */
function cellText(value, field) {
  if (value === null || value === undefined) return "";
  const type = String(field.type);
  if (type === "Utf8") return value;
  if (type === "Bool") return value ? "true" : "false";
  if (/^U?Int(8|16|32|64)$/.test(type)) return String(value);
  if (type.startsWith("Decimal")) return decimalText(value, field.type.scale);
  throw new Error(`column ${field.name} has type ${type}, which a library query must not return (cast numbers to DECIMAL)`);
}

function rowsOf(conn, sql) {
  const table = conn.query(sql);
  const fields = table.schema.fields;
  const columns = fields.map((_, j) => table.getChildAt(j));
  const rows = [];
  for (let i = 0; i < table.numRows; i++) rows.push(fields.map((field, j) => cellText(columns[j].get(i), field)));
  return { columns: fields.map((f) => f.name), rows };
}

// ---- the views -------------------------------------------------------------------------------------------------------

const quote = (value) => "'" + value.replaceAll("'", "''") + "'";

/** The text of the SQL without `--` comments and with the inside of every string literal blanked, as library.py `_code`. */
function code(sql) {
  return sql.replace(/'(?:[^']|'')*'|--[^\n]*/g, (m) => (m.startsWith("'") ? "'" + " ".repeat(m.length - 2) + "'" : ""));
}

class Views {
  constructor(wasm, storeDir, manifest) {
    Object.assign(this, { wasm, storeDir, manifest, registered: new Set() });
  }

  entries(table) {
    return this.manifest.tables[(RESULT_TABLES.includes(table) ? "results/" : "") + table] ?? [];
  }

  /** One view per table of `tables` (as library.py `views`), over the files of the store registered under their keys. */
  build(tables, from, to) {
    const { duckdb, db, conn } = this.wasm;
    for (const table of tables) {
      const entries = this.entries(table);
      if (entries.length === 0) continue;
      const inside = LARGE_TABLES.includes(table) ? entries.filter((e) => from <= e.date && e.date <= to) : entries;
      const keys = (inside.length ? inside : entries.slice(0, 1)).map((e) => e.key);
      for (const key of keys) {
        if (this.registered.has(key)) continue;
        db.registerFileURL(key, path.join(this.storeDir, ...key.split("/")), duckdb.DuckDBDataProtocol.NODE_FS, false);
        this.registered.add(key);
      }
      const types = BY_VENUE.includes(table) ? "'date': VARCHAR, 'venue': VARCHAR" : "'date': VARCHAR";
      conn.query(`CREATE OR REPLACE VIEW ${table} AS SELECT * FROM read_parquet([${keys.map(quote).join(", ")}], ` +
                 `hive_partitioning = true, hive_types = {${types}}, union_by_name = true)${inside.length ? "" : " WHERE false"}`);
    }
  }

  /** The large tables the (filled) SQL names, as library.py `run` decides which to view. */
  named(sql) {
    const text = code(sql);
    return LARGE_TABLES.filter((t) => new RegExp(`\\b${t}\\b`).test(text));
  }

  distinct(column) {
    if (this.entries("pairs").length === 0) return new Set();
    return new Set(rowsOf(this.wasm.conn, `SELECT DISTINCT ${column} FROM pairs WHERE ${column} IS NOT NULL`).rows.map((r) => r[0]));
  }

  busiestPair(from, to) {
    const { rows } = rowsOf(this.wasm.conn, `SELECT pair_id, count(*) AS n FROM pair_quotes WHERE date BETWEEN ${quote(from)} AND ${quote(to)} ` +
                                            "GROUP BY pair_id ORDER BY n DESC, pair_id LIMIT 1");
    if (rows.length === 0) throw new Error(`no pair_quotes rows from ${from} to ${to}, so there is no busiest pair`);
    return rows[0][0];
  }
}

// ---- the command -----------------------------------------------------------------------------------------------------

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
        values[p.name] = views.busiestPair(from, to);
      }
    }
    for (const name of Object.keys(values)) if (!query.params.some((p) => p.name === name)) delete values[name];
    const sql = fill(query, values, dates, pairs, families);
    const days = { ...resolveDefaults(query, dates[1], dates[0]), ...values };
    views.build([...SMALL_TABLES, ...views.named(sql)], days.from ?? dates[0], days.to ?? dates[1]);
    return rowsOf(views.wasm.conn, sql);
  } catch (e) {
    return { error: `${e.name === "Error" ? "" : e.name + ": "}${String(e.message).split("\n")[0]}`.slice(0, 300) };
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
  for (const day of [from, to]) if (!/^\d{4}-\d{2}-\d{2}$/.test(day)) fail(`${day} is not a date (YYYY-MM-DD)`);
  const manifestPath = path.join(storeDir, "curated", "manifest.json");
  if (!fs.existsSync(manifestPath)) fail(`${manifestPath} does not exist (python -m recorder.compact --manifest-only writes it)`);
  const manifest = JSON.parse(fs.readFileSync(manifestPath, "utf8"));
  const views = new Views(wasm, storeDir, manifest);

  const days = (manifest.tables["results/daily_quality"] ?? []).map((e) => e.date).filter((d) => d !== undefined).sort();
  if (days.length === 0) fail("the data has no daily_quality results yet");
  const dates = [days[0], days[days.length - 1]];
  views.build(["pairs"], ...dates);
  const [pairs, families] = [views.distinct("pair_id"), views.distinct("family")];

  const all = await library();
  const wanted = args[3] ? args[3].split(",").map((s) => s.trim()).filter(Boolean) : null;
  const queries = [...all.values()].filter((q) => wanted === null || wanted.some((id) => q.id === id || q.id.startsWith(id + "_")));
  for (const id of wanted ?? []) if (![...all.keys()].some((k) => k === id || k.startsWith(id + "_"))) fail(`no query ${id} in research/queries`);
  const out = {};
  for (const q of queries) out[q.id] = answer(q, views, from, to, dates, pairs, families);
  process.stdout.write(JSON.stringify(out) + "\n");
}

main(process.argv.slice(2)).catch((e) => fail(`${e.stack ?? e}`.split("\n").slice(0, 3).join(" | ")));
