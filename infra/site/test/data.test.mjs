// Tests for js/data.js (the manifest: which tables a query names, which files each view reads, how big that is):
//     node --test infra/site/test/
import assert from "node:assert/strict";
import test from "node:test";

import { LARGE_TABLES, SMALL_TABLES, dataDates, dataDays, dataSummary, estimateBytes, namedTables, viewPlan, viewSql } from "../js/data.js";

const file = (table, date, bytes, venue = null) => {
  const folder = venue ? `curated/${table}/venue=${venue}/date=${date}` : `curated/${table}/date=${date}`;
  return { key: `${folder}/part.parquet`, date, bytes, modified: "2026-12-01T00:00:00Z", ...(venue ? { venue } : {}) };
};
const result = (table, date, bytes) => ({ ...file(table, date, bytes), key: `curated/results/${table}/date=${date}/part.parquet` });

const DAYS = ["2026-11-20", "2026-11-21", "2026-11-22", "2026-11-23"];
const MANIFEST = {
  generated_ms: 1796000000000,
  tables: {
    books: DAYS.flatMap((d) => [file("books", d, 1000, "kalshi"), file("books", d, 3000, "poly")]),
    trades: DAYS.map((d) => file("trades", d, 100, "kalshi")),
    coverage: DAYS.map((d) => file("coverage", d, 10)),
    "results/pair_quotes": DAYS.map((d) => result("pair_quotes", d, 500)),
    "results/pairs": DAYS.map((d) => result("pairs", d, 20)),
    "results/daily_quality": DAYS.slice(0, 3).map((d) => result("daily_quality", d, 5)),
  },
};

test("the nine tables, small and large", () => {
  assert.deepEqual(SMALL_TABLES, ["pairs", "daily_quality", "episodes", "maker_fills_baseline", "maker_fills_live"]);
  assert.deepEqual(LARGE_TABLES, ["pair_quotes", "trades", "coverage", "books"]);
});

test("namedTables finds the tables a query names as words", () => {
  assert.deepEqual(namedTables("SELECT * FROM pair_quotes q JOIN pairs p ON p.pair_id = q.pair_id"), ["pair_quotes", "pairs"]);
  assert.deepEqual(namedTables("select 1"), []);
  assert.deepEqual(namedTables("SELECT * FROM maker_fills_live l JOIN trades t USING (pair_id) WHERE l.x IN (SELECT x FROM episodes)"),
                   ["episodes", "maker_fills_live", "trades"]);
});

test("namedTables ignores comments, string literals and longer words", () => {
  assert.deepEqual(namedTables("SELECT 1 -- pair_quotes\nFROM pairs"), ["pairs"]);
  assert.deepEqual(namedTables("SELECT 'books' AS name FROM pairs"), ["pairs"]);
  assert.deepEqual(namedTables("SELECT 'it''s books' FROM coverage"), ["coverage"]);
  assert.deepEqual(namedTables("SELECT 'a -- b' AS x FROM books"), ["books"]);            // a "--" inside a string is no comment
  assert.deepEqual(namedTables("SELECT /* trades */ 1 FROM pairs /* and\n books */"), ["pairs"]);
  assert.deepEqual(namedTables("SELECT * FROM pair_quotes_old, my_books, pairs2"), []);
  assert.deepEqual(namedTables("SELECT 'unfinished books FROM trades"), []);               // an open string runs to the end
  assert.deepEqual(namedTables("SELECT 1 -- pair_quotes\rFROM trades"), ["trades"]);       // a -- comment ends at \r as well
});

test("namedTables is case-insensitive, as SQL identifiers are, and names the table as the views do (lowercase)", () => {
  assert.deepEqual(namedTables("SELECT * FROM Trades t JOIN PAIRS p USING (pair_id)"), ["pairs", "trades"]);
  assert.deepEqual(namedTables("select * from BOOKS"), ["books"]);
  assert.deepEqual(namedTables("SELECT * FROM Pair_Quotes"), ["pair_quotes"]);
  assert.deepEqual(namedTables("SELECT * FROM MAKER_FILLS_LIVE -- Coverage\nWHERE x = 'TRADES'"), ["maker_fills_live"]);
  assert.deepEqual(namedTables("SELECT * FROM TRADES_OLD, Books2"), []);
});

test("viewPlan: small tables read every day, large tables only [from, to]", () => {
  const plan = viewPlan(MANIFEST, ["pairs", "pair_quotes", "books", "trades", "coverage"], "2026-11-21", "2026-11-22");
  assert.deepEqual(Object.keys(plan).sort(), ["books", "coverage", "pair_quotes", "pairs", "trades"]);
  assert.deepEqual(plan.pairs, { keys: DAYS.map((d) => `curated/results/pairs/date=${d}/part.parquet`), empty: false });
  assert.deepEqual(plan.pair_quotes, {
    keys: ["2026-11-21", "2026-11-22"].map((d) => `curated/results/pair_quotes/date=${d}/part.parquet`), empty: false });
  assert.deepEqual(plan.books.keys, [
    "curated/books/venue=kalshi/date=2026-11-21/part.parquet", "curated/books/venue=poly/date=2026-11-21/part.parquet",
    "curated/books/venue=kalshi/date=2026-11-22/part.parquet", "curated/books/venue=poly/date=2026-11-22/part.parquet"]);
  assert.equal(plan.books.empty, false);
});

test("viewPlan: only the tables asked for, and none for a table without files", () => {
  assert.deepEqual(Object.keys(viewPlan(MANIFEST, ["pairs"], "2026-11-20", "2026-11-23")), ["pairs"]);
  assert.deepEqual(viewPlan(MANIFEST, ["episodes", "maker_fills_live"], "2026-11-20", "2026-11-23"), {});
  assert.deepEqual(viewPlan({ tables: {} }, ["pair_quotes", "pairs"], "2026-11-20", "2026-11-23"), {});
});

test("viewPlan: the first and last day are inside the range", () => {
  const plan = viewPlan(MANIFEST, ["trades"], "2026-11-20", "2026-11-23");
  assert.equal(plan.trades.keys.length, 4);
  assert.deepEqual(viewPlan(MANIFEST, ["trades"], "2026-11-23", "2026-11-23").trades.keys,
                   ["curated/trades/venue=kalshi/date=2026-11-23/part.parquet"]);
});

test("viewPlan: a range with no file keeps the first file and is empty (the view has its columns and no rows)", () => {
  for (const [from, to] of [["2026-11-01", "2026-11-10"], ["2026-12-01", "2026-12-05"]]) {
    const plan = viewPlan(MANIFEST, ["pair_quotes", "pairs"], from, to);
    assert.deepEqual(plan.pair_quotes, { keys: ["curated/results/pair_quotes/date=2026-11-20/part.parquet"], empty: true });
    assert.equal(plan.pairs.empty, false);                                       // a small table ignores the range
    assert.equal(plan.pairs.keys.length, 4);
  }
  const books = viewPlan(MANIFEST, ["books"], "2026-11-01", "2026-11-10").books;
  assert.deepEqual(books, { keys: ["curated/books/venue=kalshi/date=2026-11-20/part.parquet"], empty: true });
});

test("viewPlan: a missing day inside the range is simply left out", () => {
  const gap = { tables: { trades: [file("trades", "2026-11-20", 1, "kalshi"), file("trades", "2026-11-22", 1, "kalshi")] } };
  assert.equal(viewPlan(gap, ["trades"], "2026-11-20", "2026-11-22").trades.keys.length, 2);
  assert.deepEqual(viewPlan(gap, ["trades"], "2026-11-21", "2026-11-21").trades.empty, true);
});

test("estimateBytes sums the named tables in range", () => {
  // books: both venues on two days = 2 * (1000 + 3000); trades: two days of 100
  assert.equal(estimateBytes(MANIFEST, ["books"], "2026-11-21", "2026-11-22"), 8000);
  assert.equal(estimateBytes(MANIFEST, ["books", "trades"], "2026-11-21", "2026-11-22"), 8200);
  assert.equal(estimateBytes(MANIFEST, ["trades"], "2026-11-20", "2026-11-23"), 400);
});

test("estimateBytes counts a small table in full and an empty view as nothing", () => {
  assert.equal(estimateBytes(MANIFEST, ["pairs"], "2026-11-22", "2026-11-22"), 80);          // four days of 20
  assert.equal(estimateBytes(MANIFEST, ["pair_quotes"], "2026-11-01", "2026-11-10"), 0);      // only its columns are read
  assert.equal(estimateBytes(MANIFEST, [], "2026-11-20", "2026-11-23"), 0);
  assert.equal(estimateBytes(MANIFEST, ["episodes"], "2026-11-20", "2026-11-23"), 0);         // no files
});

test("estimateBytes counts the tables a query names whatever the case of the names", () => {
  const sql = "SELECT * FROM Trades t JOIN BOOKS b USING (market)";
  assert.equal(estimateBytes(MANIFEST, namedTables(sql), "2026-11-21", "2026-11-22"), 8200);
  assert.equal(estimateBytes(MANIFEST, namedTables(sql.toLowerCase()), "2026-11-21", "2026-11-22"), 8200);
});

test("dataSummary: the data range and, when the manifest has one, the update time", () => {
  const at = 1796000000000;
  assert.equal(dataSummary(["2026-11-20", "2026-11-22"], at, "en-US"),
               `Data from 2026-11-20 to 2026-11-22 · index updated ${new Date(at).toLocaleString("en-US")}`);
  for (const missing of [undefined, null, NaN, "", "1796000000000", 1e20]) {
    assert.equal(dataSummary(["2026-11-20", "2026-11-22"], missing), "Data from 2026-11-20 to 2026-11-22", String(missing));
  }
});

test("dataDays lists the days with results, oldest first, each once", () => {
  assert.deepEqual(dataDays(MANIFEST), ["2026-11-20", "2026-11-21", "2026-11-22"]);
  const shuffled = { tables: { "results/daily_quality": ["2026-11-25", "2026-11-19", "2026-11-25", "2026-11-22"].map((d) => result("daily_quality", d, 5)) } };
  assert.deepEqual(dataDays(shuffled), ["2026-11-19", "2026-11-22", "2026-11-25"]);
  assert.deepEqual(dataDays({ tables: {} }), []);
});

test("dataDates is the first and last day of daily_quality", () => {
  assert.deepEqual(dataDates(MANIFEST), ["2026-11-20", "2026-11-22"]);                        // not the 23rd: no daily_quality
  const shuffled = { tables: { "results/daily_quality": [result("daily_quality", "2026-11-25", 1), result("daily_quality", "2026-11-19", 1)] } };
  assert.deepEqual(dataDates(shuffled), ["2026-11-19", "2026-11-25"]);
  assert.throws(() => dataDates({ tables: {} }), /no daily_quality results yet/);
});

test("viewSql: the view over a table's files, as research/library.py `views` writes it", () => {
  const plan = { keys: ["a", "b"], empty: false };
  assert.equal(viewSql("pair_quotes", ["https://x.test/a", "https://x.test/b"], plan),
    "CREATE OR REPLACE VIEW pair_quotes AS SELECT * FROM read_parquet(['https://x.test/a', 'https://x.test/b'], " +
    "hive_partitioning = true, hive_types = {'date': VARCHAR}, union_by_name = true)");
  // trades and books have a venue folder too
  assert.match(viewSql("books", ["u"], plan), /hive_types = \{'date': VARCHAR, 'venue': VARCHAR\}/);
  assert.match(viewSql("trades", ["u"], plan), /hive_types = \{'date': VARCHAR, 'venue': VARCHAR\}/);
  assert.match(viewSql("coverage", ["u"], plan), /hive_types = \{'date': VARCHAR\}, union_by_name/);
});

test("viewSql: an empty plan gives a view with no rows, and a quote in an address is doubled", () => {
  const sql = viewSql("books", ["https://x.test/o'brien.parquet"], { keys: ["k"], empty: true });
  assert.ok(sql.endsWith("union_by_name = true) WHERE false"), sql);
  assert.ok(sql.includes("'https://x.test/o''brien.parquet'"), sql);
  assert.ok(!viewSql("books", ["u"], { keys: ["k"], empty: false }).includes("WHERE false"));
});

test("viewSql over a plan from viewPlan with absolute addresses", () => {
  const plan = viewPlan(MANIFEST, ["trades"], "2026-11-22", "2026-11-22").trades;
  const sql = viewSql("trades", plan.keys.map((k) => `https://page.test/${k}`), plan);
  assert.ok(sql.includes("'https://page.test/curated/trades/venue=kalshi/date=2026-11-22/part.parquet'"), sql);
});
