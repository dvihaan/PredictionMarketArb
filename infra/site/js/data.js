// The data the page can query: which of the nine tables a SQL text names, which Parquet files each table's view reads for a
// range of days, how big that is, and the SQL that makes the view. Pure: no DOM, no fetch (the manifest is passed in).
//
// The split is research/library.py's (SMALL_TABLES, LARGE_TABLES, RESULT_TABLES, BY_VENUE, READ_PARQUET and `views`): a
// small table is read over every day, a large one over [from, to] only, and a large table with no file in the range gets
// an empty view that has its columns (read from its first file) instead of a "no files" error. tools/wasm/run_queries.mjs
// builds its views with `viewPlan` and `viewSql` too, so the parity check (research/wasm_parity.py) tests this code.
//
// The manifest is {"generated_ms", "tables": {"books": [{"key", "date", "bytes", "modified", "venue"?}], "trades": [...],
// "coverage": [...], "results/pair_quotes": [...], "results/pairs": [...], ...}}.

export const SMALL_TABLES = ["pairs", "daily_quality", "episodes", "maker_fills_baseline", "maker_fills_live"];   // all days
export const LARGE_TABLES = ["pair_quotes", "trades", "coverage", "books"];                                    // [from, to] only

const RESULT_TABLES = ["pair_quotes", ...SMALL_TABLES];   // published under curated/results/<table>; the rest curated/<table>
const BY_VENUE = ["trades", "books"];                     // folders curated/<table>/venue=V/date=D; the others name the date only

// A string literal ('' is a quote inside it; one left open runs to the end), a `--` comment (to a line feed or a carriage
// return, where DuckDB and Athena end it) or a /* */ comment, whichever starts first, so a `--` inside a string is not a
// comment and a quote inside a comment does not open a string.
const NOT_CODE = /'(?:[^']|'')*(?:'|$)|--[^\r\n]*|\/\*[\s\S]*?(?:\*\/|$)/g;

/** The names, sorted, of the nine tables that appear as words in `sql` outside comments and string literals. Case does not
 *  matter (SQL identifiers do not distinguish it, so `FROM Trades` needs the view `trades`); the names are the views' own. */
export function namedTables(sql) {
  const code = sql.replace(NOT_CODE, " ");
  return [...SMALL_TABLES, ...LARGE_TABLES].filter((table) => new RegExp(`\\b${table}\\b`, "i").test(code)).sort();
}

/** The manifest's files of `table` (every day, in manifest order). */
function entries(manifest, table) {
  return manifest.tables?.[(RESULT_TABLES.includes(table) ? "results/" : "") + table] ?? [];
}

/** {files, empty} the view of `table` reads for the days from `from` to `to` (YYYY-MM-DD, both included; one left out is
 *  no limit on that side); null when the manifest has no file of the table at all. */
function selected(manifest, table, from, to) {
  const all = entries(manifest, table);
  if (all.length === 0) return null;
  if (!LARGE_TABLES.includes(table)) return { files: all, empty: false };
  const inside = all.filter((e) => (!from || from <= e.date) && (!to || e.date <= to));
  return inside.length > 0 ? { files: inside, empty: false } : { files: all.slice(0, 1), empty: true };
}

/** {table: {keys, empty}} for each of `tables` that has files: the manifest keys its view reads. A large table with no file
 *  in the range keeps its first file's key and has `empty: true` (its view is `WHERE false`, with the table's columns). */
export function viewPlan(manifest, tables, from, to) {
  const plan = {};
  for (const table of tables) {
    const chosen = selected(manifest, table, from, to);
    if (chosen) plan[table] = { keys: chosen.files.map((e) => e.key), empty: chosen.empty };
  }
  return plan;
}

/** The bytes the views of `tables` read for the days from `from` to `to`: the manifest sizes of the files in the plan, so a
 *  small table counts in full and an empty view as nothing. */
export function estimateBytes(manifest, tables, from, to) {
  let total = 0;
  for (const table of tables) {
    const chosen = selected(manifest, table, from, to);
    if (chosen && !chosen.empty) total += chosen.files.reduce((sum, e) => sum + (e.bytes ?? 0), 0);
  }
  return total;
}

/** Every day with published results (the days of `results/daily_quality`), oldest first, each once. */
export function dataDays(manifest) {
  return [...new Set(entries(manifest, "daily_quality").map((e) => e.date).filter((d) => d !== undefined))].sort();
}

/** [first, last]: the first and last day with published results, i.e. in `results/daily_quality`. */
export function dataDates(manifest) {
  const days = dataDays(manifest);
  if (days.length === 0) throw new Error("the data has no daily_quality results yet");
  return [days[0], days[days.length - 1]];
}

/** The line under the page title: "Data from <first> to <last> · index updated <local time>". The update time is left out when
 *  the manifest has none (`generatedMs` is not a time), rather than showing "Invalid Date". */
export function dataSummary(dates, generatedMs, locale) {
  const known = typeof generatedMs === "number" && Number.isFinite(new Date(generatedMs).getTime());
  return `Data from ${dates[0]} to ${dates[1]}` + (known ? ` · index updated ${new Date(generatedMs).toLocaleString(locale)}` : "");
}

const quote = (value) => "'" + value.replaceAll("'", "''") + "'";

/** The statement that makes the view `table` over `urls` (the files of `plan`, as addresses DuckDB can read): the date (and
 *  venue, where the folders have one) are text columns read from the paths; an empty plan gives a view with no rows. */
export function viewSql(table, urls, plan) {
  const types = BY_VENUE.includes(table) ? "'date': VARCHAR, 'venue': VARCHAR" : "'date': VARCHAR";
  return `CREATE OR REPLACE VIEW ${table} AS SELECT * FROM read_parquet([${urls.map(quote).join(", ")}], ` +
         `hive_partitioning = true, hive_types = {${types}}, union_by_name = true)${plan.empty ? " WHERE false" : ""}`;
}
