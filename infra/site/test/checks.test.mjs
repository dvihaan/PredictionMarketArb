// Tests for js/checks.js, the SQL checks under the research page's editor (node --test infra/site/test/).
// The lint rules and the table descriptions are the real files the page serves; the SQL is the page's mockup and
// small variants of it.
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import test from "node:test";

import { checkSql, conditionDays, extraStatement, formatBytes, loadRules } from "../js/checks.js";
import { parse } from "../js/library.js";

const siteData = (name) => JSON.parse(readFileSync(new URL(`../../../research/site_data/${name}`, import.meta.url), "utf8"));
const rules = siteData("lint_rules.json");
const tables = siteData("tables.json");

const check = (sql, options = {}) => checkSql(sql, { tables, rules, ...options });
const warns = (results, rule) => results.filter((r) => r.level === "warn" && (!rule || r.rule === rule));
const lines = (results, rule) => warns(results, rule).map((r) => r.line);
const oneWarn = (sql, rule, line, options) => {
  const found = warns(check(sql, options), rule);
  assert.equal(found.length, 1, JSON.stringify(found));
  if (line !== undefined) assert.equal(found[0].line, line);
  return found[0];
};
const clean = (sql, options) => assert.deepEqual(warns(check(sql, options)), []);
const hints = (results, rule) => results.filter((r) => r.level === "hint" && (!rule || r.rule === rule));
const oneHint = (sql, rule, line, options) => {
  const found = hints(check(sql, options), rule);
  assert.equal(found.length, 1, JSON.stringify(found));
  if (line !== undefined) assert.equal(found[0].line, line);
  return found[0];
};
const noHint = (sql, options) => assert.deepEqual(hints(check(sql, options)), []);

// the SQL of the page's SQL-mode mockup (the last line typed so far is complete here)
const MOCKUP = `SELECT pair_id,
       round(sum(CASE WHEN covered AND NOT suspect
                  AND (tradable_pyes_kno OR tradable_pno_kyes) THEN dur_ms ELSE 0 END)
             / 3600000.0, 2) AS tradable_hours,
       round(max(greatest(gap_pyes_kno_c, gap_pno_kyes_c)), 2) AS max_gap_c
FROM pair_quotes
WHERE date BETWEEN DATE '2026-11-26' AND DATE '2026-12-02'
GROUP BY pair_id
HAVING tradable_hours > 1
ORDER BY tradable_hours DESC`;

test("the mockup's SQL: a date filter with its size, the alias in HAVING on line 9, a hint on greatest on line 5", () => {
  const results = check(MOCKUP, { estimate: { bytes: 24_600_000, days: 7 }, engine: "browser" });
  assert.deepEqual(
    results.map((r) => [r.level, r.line, r.rule]),
    [
      ["ok", null, "date_filter"],
      ["ok", null, "engine"],
      ["warn", 9, "athena_only_fails"],
      ["hint", 5, "greatest_least"],
    ],
  );
  assert.equal(results[0].message, "Date filter on pair_quotes · reads about 25 MB (7 days)");
  assert.match(results[2].message, /Athena can't use the name tradable_hours in HAVING \(your browser can\)/);
  assert.match(results[2].message, /repeat the expression/);
  assert.match(results[3].message, /^If an argument of greatest\(\) can be empty \(gap_pyes_kno_c and gap_pno_kyes_c\)/);
  assert.match(results[3].message, /coalesce\(\.\.\., -1e9\)/);
});

test("the mockup's SQL with the warning and the hint fixed has nothing left", () => {
  const fixed = MOCKUP.replace("HAVING tradable_hours > 1", "HAVING sum(CASE WHEN covered THEN dur_ms ELSE 0 END) / 3600000.0 > 1").replace(
    "greatest(gap_pyes_kno_c, gap_pno_kyes_c)",
    "greatest(coalesce(gap_pyes_kno_c, -1e9), coalesce(gap_pno_kyes_c, -1e9))",
  );
  const results = check(fixed);
  assert.deepEqual(warns(results), []);
  assert.deepEqual(
    results.map((r) => r.rule),
    ["date_filter"],
  );
});

// ---- date_filter and engine ------------------------------------------------------------------------------------

test("a books query without a date filter warns on the line that names the table", () => {
  const found = oneWarn("SELECT market, count(*) AS n\nFROM books\nGROUP BY market\nORDER BY market", "date_filter", 2);
  assert.match(found.message, /books has no date condition/);
  // `date` is text (yyyy-mm-dd) in both engines, so the suggestion compares it with text: `date BETWEEN DATE '...' AND DATE '...'` is a
  // type error in DuckDB-WASM ("Cannot mix values of type VARCHAR and DATE in BETWEEN clause") and in Athena
  assert.match(found.message, /Add date BETWEEN 'YYYY-MM-DD' AND 'YYYY-MM-DD'\.$/);
  // the same query with the filter is fine
  const results = check("SELECT market, count(*) AS n\nFROM books\nWHERE date BETWEEN '2026-11-26' AND '2026-11-27'\nGROUP BY market");
  assert.deepEqual(warns(results), []);
  assert.deepEqual(results.map((r) => [r.level, r.rule, r.message]), [["ok", "date_filter", "Date filter on books"]]);
});

test("what counts as a date condition", () => {
  for (const condition of [
    "date BETWEEN {{from}} AND {{to}}",
    "q.date BETWEEN DATE '2026-11-26' AND DATE '2026-12-02'",
    "q.date >= '2026-11-26'",
    "q.date <= DATE '2026-11-26'",
    "q.date = '2026-11-26'",
    "q.date > '2026-11-26'",
    "q.date IN ('2026-11-26', '2026-11-27')",
    "q.date  =\n  '2026-11-26'",
    "DATE   BETWEEN '2026-11-26' AND '2026-11-27'",
    "q.date >= (SELECT max(date) FROM daily_quality)",
    "q.date >= date_add('day', -7, current_date)",
    "q.date LIKE '2026-11-%'",
    "q.date NOT IN ('2026-11-26')",
  ]) {
    assert.deepEqual(warns(check(`SELECT * FROM pair_quotes q WHERE ${condition}`)), [], condition);
  }
  // not a condition on the table's days: a join on date, a date function, the name as an alias or a bare mention
  for (const text of [
    "SELECT * FROM pair_quotes q JOIN daily_quality d ON q.date = d.date",
    "SELECT date_trunc('day', ts) FROM pair_quotes q",
    "SELECT q.date AS date FROM pair_quotes q GROUP BY q.date",
    "SELECT * FROM pair_quotes q WHERE q.pair_id = 'date = 1'",
    "SELECT * FROM pair_quotes q -- WHERE date BETWEEN {{from}} AND {{to}}",
  ]) {
    oneWarn(text, "date_filter", 1);
  }
});

test("the date condition has to be in the block that reads the table, or in one around it", () => {
  const sibling = `WITH a AS (SELECT * FROM books),
     b AS (SELECT * FROM pairs WHERE date BETWEEN '2026-11-26' AND '2026-11-27')
SELECT * FROM a JOIN b USING (market)`;
  assert.deepEqual(lines(check(sibling), "date_filter"), [1]);
  const inside = `WITH a AS (SELECT * FROM books WHERE date BETWEEN '2026-11-26' AND '2026-11-27')
SELECT * FROM a`;
  clean(inside);
  const outside = `SELECT * FROM (SELECT * FROM books) b
WHERE b.date BETWEEN '2026-11-26' AND '2026-11-27'`;
  clean(outside);
});

test("only large tables need a date condition, and only as table names after FROM or JOIN", () => {
  for (const sql of [
    "SELECT * FROM episodes",
    "SELECT * FROM pairs p JOIN daily_quality d ON p.pair_id = d.venue",
    "SELECT d.trades, d.date FROM daily_quality d",                       // a column named like a large table
    "SELECT trades FROM daily_quality",
    "SELECT 'books' AS name, 1 AS x FROM pairs -- FROM trades",
    "SELECT 1",
  ]) {
    const results = check(sql);
    assert.deepEqual(results.filter((r) => r.rule === "date_filter"), [], sql);
  }
  // upper case and a join
  oneWarn("select * from pairs p join TRADES t on t.market = p.kalshi_ticker", "date_filter", 1);
});

test("a condition covers the table it names: the unfiltered one warns, the filtered one is noted without a size", () => {
  const sql = `SELECT *
FROM pair_quotes q
JOIN trades t ON t.market = q.pair_id AND t.date = q.date
WHERE q.date BETWEEN '2026-11-26' AND '2026-11-27'`;
  const found = check(sql, { estimate: 5_000_000 });
  assert.deepEqual(
    found.map((r) => [r.level, r.rule, r.line]),
    [
      ["ok", "date_filter", null],
      ["warn", "date_filter", 3],
    ],
  );
  assert.equal(found[0].message, "Date filter on pair_quotes");
  assert.match(found[1].message, /^trades has no date condition/);
  // both filtered: one note naming both, with the size
  const both = check(`${sql}\n  AND t.date BETWEEN '2026-11-26' AND '2026-11-27'`, { estimate: 5_000_000 });
  assert.deepEqual(both.map((r) => [r.level, r.message]), [["ok", "Date filter on pair_quotes and trades · reads about 5.0 MB"]]);
  // a condition on the table's name instead of its alias; one with no qualifier stands for every table of its block
  clean("SELECT * FROM pair_quotes JOIN trades USING (market) WHERE pair_quotes.date >= '2026-11-26' AND trades.date >= '2026-11-26'");
  clean("SELECT * FROM pair_quotes q JOIN trades t USING (market) WHERE date >= '2026-11-26'");
  // a condition on a small table's alias covers nothing; a self-join needs the condition on each side
  oneWarn("SELECT * FROM pair_quotes q JOIN pairs p USING (pair_id) WHERE p.date >= '2026-11-26'", "date_filter", 1);
  const self = "SELECT * FROM books a JOIN books b ON a.market = b.market WHERE a.date = '2026-11-26'";
  assert.deepEqual(warns(check(self), "date_filter").map((r) => r.line), [1]);
  clean(`${self} AND b.date = '2026-11-26'`);
  // an unqualified or unknown qualifier (a subquery's alias) stands for the tables it can see
  clean("SELECT * FROM (SELECT * FROM books) x JOIN pairs p USING (market) WHERE x.date >= '2026-11-26'");
});

test("the estimate is a number of bytes or a function of the table names, and may carry a day count", () => {
  const sql = "SELECT * FROM pair_quotes q JOIN pairs p USING (pair_id) WHERE q.date >= '2026-11-26'";
  const message = (options) => check(sql, options)[0].message;
  assert.equal(message({}), "Date filter on pair_quotes");
  assert.equal(message({ estimate: 25_000_000 }), "Date filter on pair_quotes · reads about 25 MB");
  assert.equal(message({ estimate: { bytes: 1_200_000_000, days: 1 } }), "Date filter on pair_quotes · reads about 1.2 GB (1 day)");
  const seen = [];
  assert.equal(
    message({ estimate: (names) => (seen.push(names), { bytes: 3_000, days: 7 }) }),
    "Date filter on pair_quotes · reads about 3.0 KB (7 days)",
  );
  assert.deepEqual(seen, [["pair_quotes", "pairs"]]);
  assert.equal(message({ estimate: () => null }), "Date filter on pair_quotes");
  assert.deepEqual(
    [0, 999, 1_000, 25_300_000, 999_000_000, 1_000_000_000, 2_460_000_000, 12_000_000_000].map(formatBytes),
    ["0 bytes", "999 bytes", "1.0 KB", "25 MB", "999 MB", "1.0 GB", "2.5 GB", "12 GB"],
  );
});

test("the engine line says where it runs and what the estimate was", () => {
  const sql = "SELECT * FROM books WHERE date = '2026-11-26'";
  const line = (options) => check(sql, options).find((r) => r.rule === "engine");
  assert.equal(line({}), undefined);
  assert.deepEqual(line({ engine: "browser" }), { level: "ok", line: null, rule: "engine", message: "Runs in your browser" });
  assert.equal(line({ engine: "browser", estimate: 30_000_000 }).message, "Runs in your browser (downloads about 30 MB)");
  assert.equal(
    line({ engine: "athena", estimate: 3_400_000_000 }).message,
    "Runs on Athena (your browser would download about 3.4 GB)",
  );
  assert.equal(line({ engine: "athena" }).message, "Runs on Athena");
  assert.equal(line({ engine: "athena", estimate: () => 2_000_000_000 }).level, "ok");
});

// ---- athena_only_fails ------------------------------------------------------------------------------------------

const FORBIDDEN_SAMPLES = [
  ["q.ts_ms::INT AS t", "'::' casts"],
  ["q.ts_ms // 2 AS t", "'//' integer division"],
  ["QUALIFY n > 1", "QUALIFY"],
  ["q ASOF JOIN pairs p ON q.ts_ms >= p.x", "ASOF"],
  ["list_sort(x) AS t", "list_*"],
  ["struct_pack(a := 1) AS t", "struct_*"],
  ["median(q.ts_ms) AS m", "median()"],
  ["quantile_cont(q.ts_ms, 0.5) AS m", "quantile*()"],
  ["approx_count_distinct(q.ts_ms) AS m", "approx_*()"],
  ["epoch_ms(q.ts_ms) AS m", "epoch_ms()"],
  ["strftime(x, '%Y') AS m", "strftime()"],
  ["string_agg(q.pair_id, ',') AS m", "string_agg()"],
  ["q.pair_id ILIKE 'a%'", "ILIKE"],
  ["WINDOW w AS (ORDER BY q.ts_ms)", "named WINDOW"],
];

test("every DuckDB-only syntax of the lint warns that Athena can't run it, on its line", () => {
  assert.equal(FORBIDDEN_SAMPLES.length, rules.forbidden.length);
  for (const [text, word] of FORBIDDEN_SAMPLES) {
    const sql = `SELECT 1 AS one,\n       2 AS two\nFROM episodes e\nWHERE 1 = 1\n  AND ${text}`;
    const found = oneWarn(sql, "athena_only_fails", 5);
    assert.match(found.message, /^Athena can't run /, text);
    assert.ok(found.message.includes(word), `${text}: ${found.message}`);
    // in lower case, too; in a comment or a string it does not count
    oneWarn(sql.toLowerCase(), "athena_only_fails", 5);
    clean(`SELECT 1 AS one -- ${text}\nFROM episodes e`);
    clean(`SELECT '${text.replaceAll("'", "''")}' AS label\nFROM episodes e`);
  }
  clean("SELECT CAST(x AS INT) AS t, round(y / 3600000.0, 2) AS h FROM episodes");
});

test("one warning per line for a rule, one line per place", () => {
  const sql = "SELECT a::INT, b::INT\nFROM episodes e\nWHERE c::INT > 1 AND d ILIKE 'x'";
  assert.deepEqual(
    warns(check(sql), "athena_only_fails").map((r) => [r.line, r.message.slice(0, 27)]),
    [
      [1, "Athena can't run '::' casts"],
      [3, "Athena can't run '::' casts"],
      [3, "Athena can't run ILIKE (com"],
    ],
  );
});

test("a name from the select list used in HAVING warns, in the HAVING's own query", () => {
  const found = oneWarn("SELECT pair_id, count(*) AS n\nFROM episodes\nGROUP BY pair_id\nHAVING n > 5\nORDER BY n", "athena_only_fails", 4);
  assert.match(found.message, /name n in HAVING/);
  // several names, several lines; the expression repeated is fine
  const two = "SELECT pair_id, count(*) AS n, sum(profit) AS total\nFROM episodes\nGROUP BY pair_id\nHAVING n > 5\n   AND total > 100\nORDER BY n";
  assert.deepEqual(
    warns(check(two), "athena_only_fails").map((r) => [r.line, r.message.match(/name (\w+) in/)[1]]),
    [[4, "n"], [5, "total"]],
  );
  clean("SELECT pair_id, count(*) AS n\nFROM episodes\nGROUP BY pair_id\nHAVING count(*) > 5\nORDER BY n");
  // used inside a function in HAVING, with CAST(x AS type) in the select list not taken for an alias
  oneWarn("SELECT pair_id, CAST(count(*) AS DOUBLE) AS n\nFROM episodes\nGROUP BY pair_id\nHAVING max(n) > 5 AND 1 = 1", "athena_only_fails", 4);
  clean("SELECT pair_id, CAST(count(*) AS DOUBLE) AS n\nFROM episodes\nGROUP BY pair_id\nHAVING max(DOUBLE) > 5");
  // a subquery has its own list and its own HAVING; the outer query's names are not its names
  const nested = `SELECT x.pair_id, count(*) AS n
FROM (SELECT pair_id, count(*) AS m FROM episodes GROUP BY pair_id HAVING n > 1) x
GROUP BY x.pair_id
HAVING m > 2`;
  assert.deepEqual(lines(check(nested), "athena_only_fails"), []);
  const inner = nested.replace("HAVING n > 1", "HAVING m > 1");
  assert.deepEqual(lines(check(inner), "athena_only_fails"), [2]);
});

test("a name that is not a select-list name, or is also a column of a table the query reads, is not warned about", () => {
  // qualified, a function call, a column name, the name in WHERE (a different rule), an unaliased expression
  clean("SELECT pair_id, count(*) AS n FROM episodes e GROUP BY pair_id HAVING e.n > 5");
  clean("SELECT pair_id, count(*) AS count FROM episodes e GROUP BY pair_id HAVING count(*) > 5");
  clean("SELECT pair_id, max(profit) AS peak_profit FROM episodes e GROUP BY pair_id HAVING peak_profit > 5");
  clean("SELECT pair_id, count(*) AS n FROM episodes e WHERE n > 5 GROUP BY pair_id");
  clean("SELECT pair_id, count(*) FROM episodes e GROUP BY pair_id HAVING count(*) > 5");
  // a name that exists in a table the query does not read is still an alias
  oneWarn("SELECT pair_id, count(*) AS cycles2 FROM episodes e GROUP BY pair_id HAVING cycles2 > 5", "athena_only_fails", 1);
  // ... and one that is a column of a table it does read is read as that column by Athena
  clean("SELECT pair_id, sum(cycles) AS cycles FROM episodes e GROUP BY pair_id HAVING cycles > 5");
});

test("the Athena warning says so when the query is going to run there", () => {
  const sql = "SELECT a::INT AS a FROM episodes";
  assert.doesNotMatch(oneWarn(sql, "athena_only_fails", 1, { engine: "browser" }).message, /going to run on Athena/);
  assert.match(oneWarn(sql, "athena_only_fails", 1, { engine: "athena" }).message, /This SQL is going to run on Athena, so it will fail\.$/);
});

// ---- frame -------------------------------------------------------------------------------------------------------

const OVER = "min(q.ts_ms) OVER (PARTITION BY q.pair_id ORDER BY q.ts_ms %s) AS m";

test("a window frame that does not start at UNBOUNDED PRECEDING warns with its start", () => {
  for (const frame of [
    "RANGE BETWEEN 1 FOLLOWING AND UNBOUNDED FOLLOWING",
    "ROWS BETWEEN CURRENT ROW AND 2 FOLLOWING",
    "ROWS BETWEEN 3 PRECEDING AND CURRENT ROW",
    "range  between\n  1 following and unbounded following",
    "ROWS BETWEEN UNBOUNDED FOLLOWING AND UNBOUNDED FOLLOWING",
    "GROUPS BETWEEN 1 PRECEDING AND CURRENT ROW",
  ]) {
    const found = oneWarn(`SELECT 1 AS one,\n  ${OVER.replace("%s", frame)}\nFROM episodes e`, "frame", 2);
    assert.match(found.message, /^Your SQL has a window frame that starts at \S+/, frame);
    assert.match(found.message, /not at UNBOUNDED PRECEDING \(Athena recomputes a frame/);
  }
  for (const [frame, start] of [
    ["ROWS 5 PRECEDING", "5 PRECEDING"],
    ["RANGE 1 PRECEDING", "1 PRECEDING"],
    ["GROUPS 2 PRECEDING", "2 PRECEDING"],
    ["ROWS CURRENT ROW", "CURRENT ROW"],
    ["range\n  current  row", "CURRENT ROW"],
    ["rows 10\n  preceding", "10 PRECEDING"],
  ]) {
    const found = oneWarn(`SELECT ${OVER.replace("%s", frame)} FROM episodes e`, "frame", 1);
    assert.ok(found.message.toLowerCase().includes(`starts at ${start.toLowerCase()},`), `${frame}: ${found.message}`);
  }
  for (const frame of [
    "ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW",
    "RANGE BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING",
    "rows between unbounded preceding and current row",
    "ROWS BETWEEN\n  UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING",
    "ROWS UNBOUNDED PRECEDING",
    "range  unbounded\n  preceding",
    "GROUPS UNBOUNDED PRECEDING",
  ]) {
    clean(`SELECT ${OVER.replace("%s", frame)} FROM episodes e`);
  }
  // a warning for each wrong frame, on its own line; a frame in a comment or a string does not count
  const two = `SELECT ${OVER.replace("%s", "ROWS BETWEEN 1 PRECEDING AND CURRENT ROW")},\n${OVER.replace("%s", "RANGE BETWEEN CURRENT ROW AND 1 FOLLOWING")}\nFROM episodes e`;
  assert.deepEqual(lines(check(two), "frame"), [1, 2]);
  clean("SELECT 'ROWS BETWEEN 1 PRECEDING AND CURRENT ROW' AS label\nFROM episodes e");
  clean("-- ROWS BETWEEN 1 PRECEDING AND CURRENT ROW\nSELECT 1 AS one FROM episodes e");
});

// ---- nullif ------------------------------------------------------------------------------------------------------

test("a division needs a number or nullif( for its denominator", () => {
  const select = (denominator) => `SELECT pair_id,\n       sum(profit) / ${denominator} AS r\nFROM episodes e`;
  for (const denominator of [
    "e.cycles",
    "(e.cycles + 1)",
    "count(*)",
    "CAST(e.cycles AS DOUBLE)",
    "e.cycles * 2.0",
    "\n    e.cycles",
    "nullifx(e.cycles, 0)",
  ]) {
    const found = oneWarn(select(denominator), "nullif", 2);
    assert.match(found.message, /^Your SQL divides by something that is neither a number nor wrapped in nullif\(\.\.\., 0\)/);
  }
  for (const denominator of [
    "3600000.0", "3", ".5", "1e3", "-2.0", "+ 2", "nullif(e.cycles, 0)", "NULLIF (e.cycles, 0)",
    "nullif(sum(e.cycles), 0)", "\n    nullif(e.cycles, 0)", "{{pair}}",
  ]) {
    clean(select(denominator));
  }
  // every division is looked at; '//' is its own rule; strings and comments are not divisions
  oneWarn("SELECT 100.0 * sum(profit) / nullif(count(*), 0) / sum(cycles) AS r FROM episodes", "nullif", 1);
  assert.deepEqual(lines(check("SELECT a /\n b AS r,\n c / d AS s\nFROM episodes"), "nullif"), [1, 3]);
  const intDiv = check("SELECT cycles // 2 AS t FROM episodes");
  assert.deepEqual(warns(intDiv, "nullif"), []);
  assert.equal(warns(intDiv, "athena_only_fails").length, 1);
  clean("SELECT 'a / b' AS label, 1 /* a */ AS one FROM episodes -- x / y");
});

// ---- block comments (the same inputs and results as tests.test_library's block comment tests) ---------------------

test("a block comment is blanked: what is in it is not looked at, and a quote in it opens no string", () => {
  const select = "count(*) AS n";
  const tail = "\nFROM episodes";
  // a division, a median, a cast and a frame inside one
  clean(`SELECT 1 AS one /* a / b */${tail}`);
  clean(`SELECT ${select}, 1 /* a / b */ AS one${tail}`);
  clean(`SELECT ${select}, 1 AS one /* median(x) ::INT\n ILIKE QUALIFY */${tail}`);
  clean(`SELECT ${select}${tail}\n/* ROWS BETWEEN 1 PRECEDING AND CURRENT ROW */`);
  clean(`SELECT greatest(x, y) /* x / y */ AS g${tail}`);
  assert.deepEqual(check(`SELECT 1 /* greatest(x, y) */ AS one${tail}`), []);
  // a quote in a comment does not hide the SQL after it; `--` in one is not a line comment
  oneWarn(`/* it's */ SELECT ${select}, median(x) AS m${tail}, pairs p WHERE p.pair_id = 'all'`, "athena_only_fails", 1);
  oneWarn(`SELECT ${select}, median(x) /* -- */ AS m${tail}`, "athena_only_fails", 1);
  // the division after the comment is still looked at
  oneWarn(`SELECT ${select}, 1 /* a */ / x AS r${tail}`, "nullif", 1);
  // line numbers stay right across a comment of several lines
  oneWarn(`SELECT 1 AS one,\n  /* a\n     b ' c\n  */ x::INT AS t${tail}`, "athena_only_fails", 4);
  // a block comment inside a line comment, a string or a longer comment is not one
  oneWarn(`SELECT 1 -- /* see below\n, x::INT AS t${tail}\n*/`, "athena_only_fails", 2);
  oneWarn(`SELECT '/* x */', y::INT AS t${tail}`, "athena_only_fails", 1);
  // a comment with no end (the user is still typing it) swallows the rest, and nothing throws
  clean(`SELECT 1 AS one /* x::INT${tail}`);
  clean("SELECT 1 /*/ ::");
  // `a /* c */ / b` has a division, and a comment between the words of a frame keeps it a frame
  oneWarn("SELECT sum(x) OVER (ORDER BY y ROWS /* c */ 1 PRECEDING) AS m FROM episodes", "frame", 1);
});

// ---- semicolon ---------------------------------------------------------------------------------------------------
// What each engine does with a ; (checked in headless Chromium for DuckDB-WASM, read from infra/api/query_api.py for Athena):
//   DuckDB-WASM  runs every statement of the text and the page shows the last result (a trailing ; is accepted, so is one in a comment or text);
//   Athena       the API strips one run of ; at the very end of the text and refuses the SQL if any ; is left, in the code, a comment or text.

const MORE = "A ; with more SQL after it: your browser runs every statement but shows only the last result, and Athena refuses it (one statement only). Remove the ; and what follows it.";
const ATHENA = "Athena refuses a ; anywhere but at the very end of the SQL, even inside a comment or a text (your browser accepts it): remove it to run on both.";
const GOING = " This SQL is going to run on Athena, so it will be refused.";

test("a ; followed by more SQL warns, and says what each engine does", () => {
  const found = oneWarn("SELECT 1 AS one FROM episodes; SELECT 2 AS two", "semicolon", 1);
  assert.equal(found.message, MORE);
  oneWarn("SELECT 1 AS one\nFROM episodes;\nSELECT 2 AS two", "semicolon", 2);
  oneWarn("SELECT 1 AS one FROM episodes; -- next\nSELECT 2 AS two", "semicolon", 1);
  oneWarn("SELECT 1 AS one FROM episodes;\n/* next */\n\n  SELECT 2 AS two", "semicolon", 1);
  // one warning however many statements follow, on the line of the first ;
  oneWarn("SELECT 1 FROM episodes\n;SELECT 2;\nSELECT 3", "semicolon", 2);
  // going to Athena: it will be refused
  assert.equal(oneWarn("SELECT 1 AS one FROM episodes; SELECT 2 AS two", "semicolon", 1, { engine: "athena" }).message, MORE + GOING);
  assert.equal(oneWarn("SELECT 1 AS one FROM episodes; SELECT 2 AS two", "semicolon", 1, { engine: "browser" }).message, MORE);
});

test("a ; that ends the SQL is fine on both engines: nothing after it but space (Athena's API strips it), or more ;", () => {
  for (const sql of [
    "SELECT 1 AS one FROM episodes;",
    "SELECT 1 AS one FROM episodes;\n",
    "SELECT 1 AS one FROM episodes;   \n\n  ",
    "SELECT 1 AS one FROM episodes;;",
    "  SELECT 1 AS one FROM episodes ;",
  ]) {
    for (const engine of [undefined, "browser", "athena"]) assert.deepEqual(warns(check(sql, { engine }), "semicolon"), [], JSON.stringify(sql));
  }
});

test("a ; that Athena refuses and the browser accepts: after the last one a comment, or one in a comment or a text", () => {
  for (const [sql, line] of [
    ["SELECT 1 AS one FROM episodes; -- done", 1],                        // the API strips only a ; at the very end of the text
    ["SELECT 1 AS one FROM episodes; /* done */", 1],
    ["SELECT 1 AS one FROM episodes;\n-- one\n/* two */\n-- three", 1],
    ["SELECT 1 AS one FROM episodes; ;", 1],                              // one stripped, one left
    ["SELECT ';' AS s, 1 AS one FROM episodes", 1],
    ["SELECT 'a; SELECT 2' AS s FROM episodes", 1],
    ["SELECT 1 AS one -- a; b\nFROM episodes", 1],
    ["SELECT 1 AS one\n/* a; b */ FROM episodes", 2],
    ["SELECT 1 AS one FROM episodes -- ; SELECT 2", 1],
    ["\n\nSELECT 1 AS one FROM episodes -- ; SELECT 2", 3],
  ]) {
    const found = oneWarn(sql, "semicolon", line);
    assert.equal(found.message, ATHENA, JSON.stringify(sql));
    assert.equal(oneWarn(sql, "semicolon", line, { engine: "athena" }).message, ATHENA + GOING, JSON.stringify(sql));
  }
  // a ; with SQL after it is the first kind of warning, not both
  assert.equal(oneWarn("SELECT 1 FROM episodes; -- a; b\nSELECT 2", "semicolon", 1).message, MORE);
});

// ---- greatest_least ----------------------------------------------------------------------------------------------

test("greatest and least hint at each argument that is not wrapped in coalesce, and never warn", () => {
  const found = oneHint("SELECT a,\n  greatest(x, y) AS g\nFROM episodes", "greatest_least", 2);
  assert.equal(found.level, "hint");
  assert.equal(
    found.message,
    "If an argument of greatest() can be empty (x and y): Athena returns empty where DuckDB skips it; " +
      "wrap such arguments in coalesce(..., -1e9), as the library does",
  );
  assert.deepEqual(warns(check("SELECT greatest(x, y) FROM episodes")), []);
  // least takes the other end of the range
  assert.match(oneHint("SELECT least(x, coalesce(y, 1e9), z) FROM episodes", "greatest_least", 1).message,
    /^If an argument of least\(\) can be empty \(x and z\): .*coalesce\(\.\.\., 1e9\)/);
  // wrapped, numbers and blanks cannot be empty
  noHint("SELECT greatest(coalesce(x, -1e9), coalesce(y, -1e9)) FROM episodes");
  noHint("SELECT least(COALESCE (x, 1e9), 0) FROM episodes");
  noHint("SELECT greatest(0, -1.5, .5, 1e3, {{n}}) FROM episodes");
  noHint("SELECT greatest(coalesce(x, 0), coalesce(\n  y, 0)) FROM episodes");
  // an argument that only starts with coalesce( is not wrapped; commas inside brackets do not split arguments
  oneHint("SELECT greatest(coalesce(x, 0) + 1, coalesce(y, 0)) FROM episodes", "greatest_least", 1);
  assert.match(oneHint("SELECT greatest(round(x, 2), coalesce(y, 0)) FROM episodes", "greatest_least", 1).message, /\(round\(x, 2\)\): /);
  assert.match(oneHint("SELECT greatest(CASE WHEN a THEN b ELSE c END, 0) FROM episodes", "greatest_least", 1).message, /\(CASE WHEN a THEN b ELSE c END\): /);
  // each line is looked at, once, for its first call: nested calls, several lines; a longer name, a comment and a string do not count
  const nested = "SELECT greatest(0,\n  least(r.dur_ms, 1000 - r.age_ms) - greatest(0, r.age_ms)) AS x\nFROM episodes r";
  assert.deepEqual(hints(check(nested), "greatest_least").map((r) => r.line), [1, 2]);
  noHint("SELECT my_greatest(x, y), 'greatest(x, y)' AS s FROM episodes -- least(x, y)");
  noHint("SELECT greatest(coalesce(x, 0)) FROM episodes");
  // long arguments are shortened in the message
  const long = "a_very_long_name_that_goes_on_and_on_and_on_and_on.column_name + another_long_name_for_the_sum";
  assert.ok(oneHint(`SELECT greatest(${long}, 0) FROM episodes`, "greatest_least", 1).message.includes(`(${long.slice(0, 40)}...): `));
});

// ---- the library and the rules file ----------------------------------------------------------------------------

test("the library's own queries trip no rule the Python lint has (and their date filter is seen)", () => {
  const folder = new URL("../../../research/queries/", import.meta.url);
  const files = readdirSync(folder).filter((name) => name.endsWith(".sql"));
  assert.equal(files.length, 12);
  const large = tables.tables.filter((t) => t.size === "large").map((t) => t.name);
  let filtered = 0;
  for (const name of files) {
    const text = readFileSync(new URL(name, folder), "utf8");
    const results = check(parse(text, name).body);       // the SQL the page puts in the editor, not the header's comments (they hold ;)
    assert.deepEqual(warns(results), [], name);          // correct library SQL gets no warning from any rule
    const reads = text.match(/^-- data: (.*)$/m)[1].split(",").map((t) => t.trim());
    const wants = reads.some((t) => large.includes(t));
    assert.equal(results.some((r) => r.rule === "date_filter" && r.level === "ok"), wants, name);
    filtered += wants ? 1 : 0;
  }
  assert.ok(filtered >= 6, `${filtered} queries read a large table`);
});

test("the library's Q1 wraps its greatest() arguments in coalesce; Q2 and Q5 get a hint, never a warning", () => {
  const sql = (name) => parse(readFileSync(new URL(`../../../research/queries/${name}`, import.meta.url), "utf8"), name).body;
  assert.deepEqual(hints(check(sql("q01_gap_overview.sql"))), []);
  for (const name of ["q02_gap_by_minute.sql", "q05_stale_quotes.sql"]) {
    const results = check(sql(name));
    assert.ok(hints(results, "greatest_least").length > 0, name);
    assert.deepEqual(warns(results), [], name);
  }
});

test("the rules file is what the page reads: patterns JavaScript compiles, flags it knows", () => {
  assert.deepEqual(Object.keys(rules).sort(), ["forbidden", "moving_frame", "no_nullif"]);
  for (const spec of [...rules.forbidden, rules.moving_frame, rules.no_nullif]) {
    assert.equal(spec.flags, "i");
    assert.doesNotThrow(() => new RegExp(spec.pattern, spec.flags + "g"));
  }
});

test("loadRules reads the file the page serves and checkSql without rules says what is missing", async () => {
  assert.throws(() => checkSql("SELECT 1", { tables }), /lint rules/);
  const asked = [];
  const fakeFetch = async (url) => (asked.push(url), { ok: true, json: async () => rules });
  assert.deepEqual(await loadRules(fakeFetch), rules);
  assert.deepEqual(asked, ["library/lint_rules.json"]);
  // after that, no `rules` option is needed
  assert.deepEqual(checkSql("SELECT a::INT FROM episodes", { tables }).map((r) => r.rule), ["athena_only_fails"]);
  await assert.rejects(loadRules(async () => ({ ok: false, status: 404 })), /404/);
});

test("tables may be the parsed file or its list", () => {
  const sql = "SELECT * FROM books";
  assert.deepEqual(checkSql(sql, { tables: tables.tables, rules }), checkSql(sql, { tables, rules }));
  assert.equal(warns(checkSql(sql, { tables, rules }), "date_filter").length, 1);
});

// ---- date_range: a literal date outside the data range, in the browser (I2) -------------------------------------------------

const RANGE = { from: "2026-11-26", to: "2026-12-02" };
const DATES = ["2026-11-10", "2026-12-03"];
const inBrowser = { engine: "browser", range: RANGE, dataDates: DATES };
const OUTSIDE = (days) =>
  `${days.length === 1 ? `This date (${days[0]}) is` : `These dates (${days.join(" and ")}) are`} outside the data range (2026-11-26 to 2026-12-02): ` +
  "your browser reads only those days; widen the data range or run on Athena.";

test("date_range: a literal date of a date condition on a large table outside the data range warns on its line, in the browser", () => {
  const sql = "SELECT count(*)\nFROM pair_quotes\nWHERE date = '2026-11-18'";
  const found = oneWarn(sql, "date_range", 3, inBrowser);
  assert.equal(found.message, OUTSIDE(["2026-11-18"]));
  // BETWEEN that straddles the range: the day outside it
  assert.equal(oneWarn("SELECT * FROM trades WHERE date BETWEEN '2026-11-20' AND '2026-11-30'", "date_range", 1, inBrowser).message,
               OUTSIDE(["2026-11-20"]));
  assert.equal(oneWarn("SELECT * FROM books WHERE date BETWEEN DATE '2026-11-18' AND DATE '2026-11-20'", "date_range", 1, inBrowser).message,
               OUTSIDE(["2026-11-18", "2026-11-20"]));
  assert.equal(oneWarn("SELECT * FROM coverage c WHERE c.date IN ('2026-11-27', '2026-11-19')", "date_range", 1, inBrowser).message,
               OUTSIDE(["2026-11-19"]));
  oneWarn("SELECT * FROM pair_quotes WHERE date >= '2026-11-01'", "date_range", 1, inBrowser);
  // two lines, two warnings
  assert.deepEqual(lines(check("SELECT *\nFROM pair_quotes\nWHERE date >= '2026-11-20'\n  AND date <= '2026-11-22'", inBrowser), "date_range"), [3, 4]);
});

test("date_range: inside the range, on Athena, on a small table, without a range, or not a literal: no warning", () => {
  const none = (sql, options = inBrowser) => assert.deepEqual(warns(check(sql, options), "date_range"), [], sql);
  none("SELECT * FROM pair_quotes WHERE date BETWEEN '2026-11-26' AND '2026-12-02'");
  none("SELECT * FROM pair_quotes WHERE date = '2026-11-18'", { ...inBrowser, engine: "athena" });          // Athena reads every day
  none("SELECT * FROM pair_quotes WHERE date = '2026-11-18'", { ...inBrowser, engine: undefined });
  none("SELECT * FROM pair_quotes WHERE date = '2026-11-18'", { engine: "browser" });                       // no range given
  none("SELECT * FROM pairs WHERE date = '2026-11-18'");                                                   // a small table is read whole
  none("SELECT * FROM pair_quotes WHERE date IN (SELECT DISTINCT date FROM daily_quality ORDER BY date DESC LIMIT 7)");
  none("SELECT * FROM pair_quotes WHERE date LIKE '2026-11-%'");
  none("SELECT * FROM pair_quotes WHERE date = '2026-11-26' -- not '2026-11-01'");                         // a comment is not a condition
  none("SELECT * FROM pair_quotes WHERE note = '2026-11-01' AND date = '2026-11-27'");                    // not a date condition
  none("SELECT * FROM pair_quotes q JOIN pairs p USING (pair_id) WHERE q.date = '2026-11-27' AND p.date = '2026-11-01'");  // pairs' date
});

test("date_range: a range that reaches the first or last day with data leaves nothing out on that side", () => {
  const wide = { engine: "browser", range: { from: "2026-11-10", to: "2026-12-03" }, dataDates: DATES };
  assert.deepEqual(warns(check("SELECT * FROM pair_quotes WHERE date >= '2026-01-01' AND date <= '2027-01-01'", wide), "date_range"), []);
  const early = { engine: "browser", range: { from: "2026-11-10", to: "2026-11-20" }, dataDates: DATES };
  assert.deepEqual(lines(check("SELECT * FROM pair_quotes WHERE date BETWEEN '2026-01-01' AND '2026-12-01'", early), "date_range"), [1]);
  assert.match(warns(check("SELECT * FROM pair_quotes WHERE date BETWEEN '2026-01-01' AND '2026-12-01'", early), "date_range")[0].message,
               /^This date \(2026-12-01\) is outside/);
});

test("date_range never blocks: a warning like the others, and the rest of the checks still run", () => {
  const results = check("SELECT count(*) FROM pair_quotes WHERE date = '2026-11-18'", inBrowser);
  assert.deepEqual(results.map((r) => r.rule), ["date_filter", "date_range", "engine"]);
  assert.deepEqual(results.map((r) => r.level), ["ok", "warn", "ok"]);
});

test("extraStatement: the line of a ; with more SQL after it, in the code only", () => {
  assert.deepEqual(extraStatement("SELECT 1;\nDROP VIEW pairs"), { line: 1 });
  assert.deepEqual(extraStatement("SELECT 1\nFROM t; SELECT 2"), { line: 2 });
  for (const sql of ["SELECT 1;", "SELECT 1;;  \n", "SELECT ';' AS s", "SELECT 1 -- a; b", "SELECT 1 /* ; x */", ""]) assert.equal(extraStatement(sql), null, sql);
  // a -- comment ends at a carriage return too (DuckDB and Athena end it there): what follows it is code
  assert.deepEqual(extraStatement("SELECT 1; -- x\rDROP VIEW pairs"), { line: 1 });
  assert.deepEqual(extraStatement("SELECT 1 -- x\r; DROP VIEW pairs"), { line: 1 });
  assert.equal(extraStatement("SELECT 1 -- a; b\r\n"), null);
});

test("conditionDays: the literal days of the date conditions on large tables, sorted, each once", () => {
  assert.deepEqual(conditionDays("SELECT * FROM pair_quotes WHERE date BETWEEN '2026-11-20' AND '2026-11-18' OR date = '2026-11-20'", { tables }),
                   ["2026-11-18", "2026-11-20"]);
  assert.deepEqual(conditionDays("SELECT * FROM trades t JOIN pairs p USING (pair_id) WHERE t.date IN ('2026-11-02', '2026-11-01') AND p.date = '2026-10-01'", { tables }),
                   ["2026-11-01", "2026-11-02"]);
  assert.deepEqual(conditionDays("SELECT * FROM pairs WHERE date = '2026-11-01'", { tables }), []);
  assert.deepEqual(conditionDays("SELECT * FROM books WHERE date = '20261101' OR date = 'not a day!'", { tables }), []);
});
