// Runs the pair explorer's own reads (infra/site/js/explore-data.js READS) in DuckDB-WASM (its blocking Node build), the way the
// research page runs them, and prints the rows as text. tests/test_explorer_reads.py checks them against the tables and Q2.
//
//     node tools/wasm/run_explorer.mjs [--wasm ALIAS] [--include-incomplete] STORE_DIR PAIR FROM TO
//
// STORE_DIR is a local store of published results (it must hold curated/manifest.json), PAIR a pair id, FROM and TO days
// (YYYY-MM-DD). ALIAS is a package of tools/wasm/package.json: the candidate whose version is DUCKDB_WASM in
// infra/site/js/versions.js unless given. Prints JSON, {"pairInfo": {"columns": [...], "rows": [[...], ...]}, "count": ..., ...}
// with every value as text (tools/wasm/wasm_store.mjs: NULL is "", booleans are true and false, a decimal keeps its scale, a
// double is the shortest text that reads back as the same double); a read that cannot be filled or run is {"error": "..."}.
//
// Each read is filled by explore-data.js `readSql` with the pair, the days and the explorer's defaults (so `rows` reads every
// row of the range, `minutePrices` leaves out suspect rows as Q2 does, and every read over pair_quotes and trades leaves out the
// days flagged incomplete), or with include_incomplete = yes where a read has it when --include-incomplete is given. Its views
// are the page's own, made by wasm_store.mjs over [FROM, TO] as run_queries.mjs makes them. The dates the reads accept are the
// first and last day with daily_quality results.
import { DUCKDB_WASM } from "../../infra/site/js/versions.js";
import { namedTables } from "../../infra/site/js/data.js";
import { READS, readSql } from "../../infra/site/js/explore-data.js";
import { aliasOf, checkDays, errorText, fail, openStore, rowsOf, startWasm } from "./wasm_store.mjs";

async function main(argv) {
  let alias = null;
  let includeIncomplete = false;
  const args = [];
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === "--wasm") alias = argv[++i];
    else if (argv[i] === "--include-incomplete") includeIncomplete = true;
    else args.push(argv[i]);
  }
  if (args.length !== 4) fail("usage: run_explorer.mjs [--wasm ALIAS] [--include-incomplete] STORE_DIR PAIR FROM TO");
  const [storeDir, pair, from, to] = args;
  checkDays(from, to);
  const wasm = await startWasm(alias ?? aliasOf(DUCKDB_WASM));
  const { views, dates, pairs, families } = openStore(wasm, storeDir);
  const world = { dates, pairs, families };

  const given = { pair, from, to, ...(includeIncomplete ? { include_incomplete: "yes" } : {}) };
  const out = {};
  for (const [name, query] of Object.entries(READS)) {
    try {
      const values = Object.fromEntries(Object.entries(given).filter(([key]) => query.params.some((p) => p.name === key)));
      const sql = readSql(name, values, world);
      views.build(namedTables(sql), from, to);
      out[name] = rowsOf(wasm.conn, sql, { doubles: true });
    } catch (e) {
      out[name] = { error: errorText(e) };
    }
  }
  process.stdout.write(JSON.stringify(out) + "\n");
}

main(process.argv.slice(2)).catch((e) => fail(`${e.stack ?? e}`.split("\n").slice(0, 3).join(" | ")));
