// What tools/wasm/run_queries.mjs (the library) and run_explorer.mjs (the pair explorer's reads) share: DuckDB-WASM's blocking
// Node build, started from a package of tools/wasm/package.json; views over a local store of published results made exactly as
// the research page makes them; and rows printed as text.
//
//     const wasm = await startWasm(alias ?? aliasOf(DUCKDB_WASM));
//     const store = openStore(wasm, storeDir);            // {manifest, views, dates, pairs, families}
//     store.views.build(namedTables(sql), from, to);
//     const { columns, rows } = rowsOf(wasm.conn, sql);
//
// The views are the page's own (design §6.11 R18): js/data.js `viewPlan` says which of the manifest's Parquet files each view
// reads (the small tables over every day, a large one over [from, to] only, and an empty view with its columns when no file is in
// range) and `viewSql` writes the statement (hive_partitioning, hive_types with date and venue as text, union_by_name), as
// research/library.py `views` does. So the checks test the page's code, not a copy. A view's file is read from the store under
// its manifest key. Values are text in the form of research.check_engines.normalize: NULL is "", booleans are true and false, a
// decimal keeps its scale, and (only where `doubles` allows them) a double as JavaScript writes it, the shortest digits that read
// back as the same double, so Python's float() gives it exactly.
import fs from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { viewPlan, viewSql } from "../../infra/site/js/data.js";

const HERE = path.dirname(fileURLToPath(import.meta.url));

/** Writes "error: <message>" and stops with exit code 2. */
export function fail(message) {
  process.stderr.write(`error: ${message}\n`);
  process.exit(2);
}

/** Stops with a message unless every one of `days` is a date (YYYY-MM-DD). */
export function checkDays(...days) {
  for (const day of days) if (!/^\d{4}-\d{2}-\d{2}$/.test(day)) fail(`${day} is not a date (YYYY-MM-DD)`);
}

/** The text of an error for a JSON answer's {"error": ...}: its first line, its type unless a plain Error, at most 300
 *  characters. */
export function errorText(e) {
  return `${e.name === "Error" ? "" : e.name + ": "}${String(e.message).split("\n")[0]}`.slice(0, 300);
}

// ---- DuckDB-WASM -----------------------------------------------------------------------------------------------------

/** The candidate of package.json whose version is `version`: its alias. */
export function aliasOf(version) {
  const { dependencies } = JSON.parse(fs.readFileSync(path.join(HERE, "package.json"), "utf8"));
  const found = Object.keys(dependencies).filter((alias) => dependencies[alias] === `npm:@duckdb/duckdb-wasm@${version}`);
  if (found.length !== 1) fail(`DUCKDB_WASM ${version} (infra/site/js/versions.js) is not one of the candidates of tools/wasm/package.json`);
  return found[0];
}

/** {duckdb, db, conn, version}: the blocking Node build of the package `alias`, started, with one connection. */
export async function startWasm(alias) {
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

/** The text of a cell of an Arrow column of the type `field.type` (printed as "Utf8", "Int64", "Decimal[10e+3]", ...). A double
 *  is an error unless `doubles` (a library query casts its numbers to DECIMAL; the explorer's reads return doubles). */
function cellText(value, field, doubles) {
  if (value === null || value === undefined) return "";
  const type = String(field.type);
  if (type === "Utf8") return value;
  if (type === "Bool") return value ? "true" : "false";
  if (/^U?Int(8|16|32|64)$/.test(type)) return String(value);
  if (type.startsWith("Decimal")) return decimalText(value, field.type.scale);
  if (doubles && /^Float(32|64)$/.test(type)) return String(value);
  throw new Error(`column ${field.name} has type ${type}, which a library query must not return (cast numbers to DECIMAL)`);
}

/** {columns, rows} of `sql`, every value as text (see cellText). */
export function rowsOf(conn, sql, { doubles = false } = {}) {
  const table = conn.query(sql);
  const fields = table.schema.fields;
  const columns = fields.map((_, j) => table.getChildAt(j));
  const rows = [];
  for (let i = 0; i < table.numRows; i++) rows.push(fields.map((field, j) => cellText(columns[j].get(i), field, doubles)));
  return { columns: fields.map((f) => f.name), rows };
}

// ---- the views -------------------------------------------------------------------------------------------------------

export class Views {
  constructor(wasm, storeDir, manifest) {
    Object.assign(this, { wasm, storeDir, manifest, registered: new Set() });
  }

  /** One view per table of `tables`, as the page makes them (data.js `viewPlan` and `viewSql`), over the files of the store
   *  registered under their manifest keys (a view's address is its key). */
  build(tables, from, to) {
    const { duckdb, db, conn } = this.wasm;
    for (const [table, plan] of Object.entries(viewPlan(this.manifest, tables, from, to))) {
      for (const key of plan.keys) {
        if (this.registered.has(key)) continue;
        db.registerFileURL(key, path.join(this.storeDir, ...key.split("/")), duckdb.DuckDBDataProtocol.NODE_FS, false);
        this.registered.add(key);
      }
      conn.query(viewSql(table, plan.keys, plan));
    }
  }

  /** Whether the manifest lists any file of `table` (data.js gives such a table a view). */
  has(table) {
    return table in viewPlan(this.manifest, [table], "", "");
  }

  /** The values of `column` in the `pairs` view (a Set; empty without any pairs file). */
  distinct(column) {
    if (!this.has("pairs")) return new Set();
    return new Set(rowsOf(this.wasm.conn, `SELECT DISTINCT ${column} FROM pairs WHERE ${column} IS NOT NULL`).rows.map((r) => r[0]));
  }
}

/** {manifest, views, dates, pairs, families} of the local store `storeDir` (it must hold curated/manifest.json): `dates` the
 *  first and last day with daily_quality results, `pairs` and `families` (Sets) those of the `pairs` view, which is made. */
export function openStore(wasm, storeDir) {
  const manifestPath = path.join(storeDir, "curated", "manifest.json");
  if (!fs.existsSync(manifestPath)) fail(`${manifestPath} does not exist (python -m recorder.compact --manifest-only writes it)`);
  const manifest = JSON.parse(fs.readFileSync(manifestPath, "utf8"));
  const views = new Views(wasm, storeDir, manifest);
  const days = (manifest.tables["results/daily_quality"] ?? []).map((e) => e.date).filter((d) => d !== undefined).sort();
  if (days.length === 0) fail("the data has no daily_quality results yet");
  const dates = [days[0], days[days.length - 1]];
  views.build(["pairs"], ...dates);
  return { manifest, views, dates, pairs: views.distinct("pair_id"), families: views.distinct("family") };
}
