// Tests for js/guide.js, the guidance of SQL mode (the tables panel, the starting points, the building blocks, the autocomplete and the
// checks under the editor):    node --test infra/site/test/
// The pure parts run here, on the real tables.json and library; the screens (the DOM and the CodeMirror popup) need a browser, which the
// headless check of the page covers.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { checkSql } from "../js/checks.js";
import {
  BLOCKS, blockText, checkView, completionSource, completions, debounce, endsInText, plainBlockText, rangeCovering, searchTables,
  sizePerDay, sizeText, startFromQuestion,
} from "../js/guide.js";
import { fill, parse, resolveDefaults } from "../js/library.js";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "..");
const siteData = (name) => JSON.parse(fs.readFileSync(path.join(ROOT, "research", "site_data", name), "utf8"));
const tablesJson = siteData("tables.json");
const rules = siteData("lint_rules.json");
const QUERIES = path.join(ROOT, "research", "queries");
const queryFiles = () => fs.readdirSync(QUERIES).filter((n) => n.endsWith(".sql")).sort();
const readQuery = (name) => parse(fs.readFileSync(path.join(QUERIES, name), "utf8"), name);

const table = (name) => tablesJson.tables.find((t) => t.name === name);
const column = (tableName, name) => table(tableName).columns.find((c) => c.name === name);

// ---- completions -----------------------------------------------------------------------------------------------------------

test("completions: every table once, every column once, each with its description as info", () => {
  const items = completions(tablesJson);
  const tables = items.filter((i) => i.type === "class");
  const columns = items.filter((i) => i.type === "property");
  assert.equal(tables.length + columns.length, items.length);
  assert.deepEqual(tables.map((i) => i.label), tablesJson.tables.map((t) => t.name));
  for (const t of tablesJson.tables) assert.equal(tables.find((i) => i.label === t.name).info, t.description);
  const names = new Set(tablesJson.tables.flatMap((t) => t.columns.map((c) => c.name)));
  assert.equal(columns.length, names.size);
  assert.deepEqual(new Set(columns.map((i) => i.label)), names);
  assert.equal(new Set(items.map((i) => `${i.type}:${i.label}`)).size, items.length);   // nothing twice
  for (const i of items) {
    assert.deepEqual(Object.keys(i).sort(), ["detail", "info", "label", "type"]);
    assert.ok(i.info.length > 0 && i.detail.length > 0, i.label);
  }
});

test("completions: a column of one table says its type and table; its info is its description", () => {
  const item = completions(tablesJson).find((i) => i.label === "tradable_pyes_kno");
  assert.equal(item.detail, "boolean · pair_quotes");
  assert.equal(item.info, column("pair_quotes", "tradable_pyes_kno").description);
});

test("completions: a column in several tables names them (the count past three); the descriptions that differ are told apart", () => {
  const items = completions(tablesJson);
  const tsMs = items.find((i) => i.label === "ts_ms");
  assert.equal(tsMs.detail, "bigint · books, trades, pair_quotes");
  for (const t of ["books", "trades", "pair_quotes"]) assert.ok(tsMs.info.includes(`${t}: ${column(t, "ts_ms").description}`), t);
  assert.equal(items.find((i) => i.label === "date" && i.type === "property").detail, "string · 9 tables");
  // one description for all the tables that share it: said once, without the table names
  const family = items.find((i) => i.label === "family");
  assert.equal(family.info, column("pairs", "family").description);
});

test("completions: a name that is a table and a column is both; a column with different types in different tables says both", () => {
  const items = completions({ tables: [
    { name: "a", description: "Table a.", size: "small", columns: [{ name: "x", type: "bigint", description: "X of a." }, { name: "b", type: "string", description: "B of a." }] },
    { name: "b", description: "Table b.", size: "large", columns: [{ name: "x", type: "string", description: "X of b." }] },
  ] });
  assert.deepEqual(items.map((i) => [i.type, i.label, i.detail]), [                // the tables first, then the columns as they come
    ["class", "a", "small table"], ["class", "b", "large table"], ["property", "x", "bigint / string · a, b"], ["property", "b", "string · a"],
  ]);
  assert.equal(items.filter((i) => i.label === "b").length, 2);
  assert.equal(items.find((i) => i.label === "x").info, "a: X of a.\nb: X of b.");
});

// ---- the size of a table -------------------------------------------------------------------------------------------------------

const file = (key, date, bytes, venue) => ({ key, date, bytes, ...(venue ? { venue } : {}) });

test("sizePerDay: the mean bytes per day over the manifest, the venues of a day together", () => {
  const manifest = { tables: {
    trades: [file("t/k1", "2026-11-25", 100, "kalshi"), file("t/p1", "2026-11-25", 300, "poly"), file("t/k2", "2026-11-26", 200, "kalshi"), file("t/p2", "2026-11-26", 400, "poly")],
    "results/pair_quotes": [file("q1", "2026-11-25", 30), file("q2", "2026-11-26", 60), file("q3", "2026-11-27", 90)],
  } };
  assert.equal(sizePerDay(manifest, "trades"), 500);                  // 1000 bytes over 2 days
  assert.equal(sizePerDay(manifest, "pair_quotes"), 60);              // a results table is found by its own name
  assert.equal(sizePerDay(manifest, "books"), 0);                     // no file
  assert.equal(sizePerDay({ tables: {} }, "trades"), 0);
  assert.equal(sizePerDay({}, "trades"), 0);
});

test("sizeText: '~3.1 MB a day' as the page says sizes, and 'no data yet' without any", () => {
  const manifest = { tables: { trades: [file("t", "2026-11-25", 3_100_000)], "results/pairs": [file("p", "2026-11-25", 700)] } };
  assert.equal(sizeText(manifest, "trades"), "~3.1 MB a day");
  assert.equal(sizeText(manifest, "pairs"), "~700 bytes a day");
  assert.equal(sizeText(manifest, "books"), "no data yet");
});

// ---- start from a question ---------------------------------------------------------------------------------------------------

const DATES = ["2026-11-20", "2026-11-30"];

test("startFromQuestion: the library query filled with its defaults, the same text as fill, and the days it reads", () => {
  const q = readQuery("q01_gap_overview.sql");
  const got = startFromQuestion(q, { dates: DATES, pairs: ["A", "B"], families: ["fam"] });
  assert.equal(got.sql, fill(q, {}, DATES, ["A", "B"], ["fam"]));
  assert.deepEqual(got.range, { from: "2026-11-24", to: "2026-11-30" });          // last - 6 .. last
  assert.equal(got.problem, undefined);
});

test("startFromQuestion: every question of the library gives fill's text, or the filter that needs a value", () => {
  let needing = 0;
  for (const name of queryFiles()) {
    const q = readQuery(name);
    const got = startFromQuestion(q, { dates: DATES, pairs: [], families: [] });
    if ("problem" in got) {
      needing += 1;
      assert.equal(got.sql, undefined, name);
      assert.match(got.problem, /a value is required/, name);
      assert.throws(() => fill(q, {}, DATES), { name: "FillError" }, name);
      continue;
    }
    assert.equal(got.sql, fill(q, {}, DATES), name);
    const defaults = resolveDefaults(q, DATES[1], DATES[0]);
    const hasDays = q.params.some((p) => p.name === "from" && p.kind === "date") && q.params.some((p) => p.name === "to" && p.kind === "date");
    assert.deepEqual(got.range, hasDays ? { from: defaults.from, to: defaults.to } : null, name);
  }
  assert.equal(needing, 1);                                                        // Q2 needs a pair
  assert.match(startFromQuestion(readQuery("q02_gap_by_minute.sql"), { dates: DATES }).problem, /^Pair: a value is required/);
});

test("rangeCovering: the data range stays when it reads the question's days, and grows just enough when it does not", () => {
  const current = { from: "2026-11-24", to: "2026-11-30" };
  assert.equal(rangeCovering(current, null), null);                                // a question with no days of its own
  assert.equal(rangeCovering(current, { from: "2026-11-24", to: "2026-11-30" }), null);
  assert.equal(rangeCovering(current, { from: "2026-11-30", to: "2026-11-30" }), null);
  assert.deepEqual(rangeCovering(current, { from: "2026-11-20", to: "2026-11-26" }), { from: "2026-11-20", to: "2026-11-30" });
  assert.deepEqual(rangeCovering(current, { from: "2026-11-28", to: "2026-12-02" }), { from: "2026-11-24", to: "2026-12-02" });
  assert.deepEqual(rangeCovering({ from: "", to: "" }, { from: "2026-11-20", to: "2026-11-26" }), { from: "2026-11-20", to: "2026-11-26" });
});

// ---- the building blocks --------------------------------------------------------------------------------------------------------

test("BLOCKS: the five, in the order of the mockup, with the texts of the design", () => {
  assert.deepEqual(BLOCKS.map((b) => b.label), ["Date filter", "Read-close pairs only", "Pair names", "Per-minute buckets", "Share of time"]);
  const text = (label) => BLOCKS.find((b) => b.label === label).text;
  assert.equal(text("Date filter"), "date BETWEEN '${from}' AND '${to}'");      // `date` is text: with DATE '...' it is a type error
  assert.equal(text("Read-close pairs only"), "pair_id IN (SELECT pair_id FROM pairs WHERE rule_status = 'read-close')");
  assert.equal(text("Pair names"), "LEFT JOIN (SELECT pair_id, max(kalshi_question) AS kalshi_question FROM pairs GROUP BY pair_id) n USING (pair_id)");
  assert.equal(text("Share of time"), "100.0 * sum(CASE WHEN ${condition} THEN dur_ms ELSE 0 END) / nullif(sum(dur_ms), 0)");
  for (const b of BLOCKS) assert.ok(b.note.length > 0, b.label);
});

test("BLOCKS: Per-minute buckets is Q2's minute text, from ts_ms and date", () => {
  const per = BLOCKS.find((b) => b.label === "Per-minute buckets").text;
  assert.equal(per,
    "date || ' ' || lpad(CAST(CAST(floor((ts_ms % 86400000) / 3600000.0) AS INTEGER) AS VARCHAR), 2, '0') || ':' || " +
    "lpad(CAST(CAST(floor((ts_ms % 3600000) / 60000.0) AS INTEGER) AS VARCHAR), 2, '0') AS minute_utc");
  const q2 = readQuery("q02_gap_by_minute.sql").body.replace(/\s+/g, " ");                // the same pieces as Q2 builds its minute_utc from
  for (const piece of ["lpad(CAST(CAST(floor(", " AS INTEGER) AS VARCHAR), 2, '0') || ':' || lpad(CAST(", "AS minute_utc"]) {
    assert.ok(q2.includes(piece), piece);
    assert.ok(per.includes(piece), piece);
  }
});

test("blockText puts the data range where the block says ${from} and ${to}; a field stays for the snippet", () => {
  const range = { from: "2026-11-25", to: "2026-12-01" };
  assert.equal(blockText(BLOCKS[0], range), "date BETWEEN '2026-11-25' AND '2026-12-01'");
  for (const b of BLOCKS.slice(1)) assert.equal(blockText(b, range), b.text, b.label);
  assert.ok(blockText(BLOCKS[4], range).includes("${condition}"));
  assert.ok(BLOCKS.every((b) => !blockText(b, range).includes("${from}") && !blockText(b, range).includes("${to}")));
  // no days to read yet: a shape to fill in, not ''
  assert.equal(blockText(BLOCKS[0], { from: "", to: "" }), "date BETWEEN 'YYYY-MM-DD' AND 'YYYY-MM-DD'");
});

test("plainBlockText (what the editor gets without snippets): a field is its own name, the rest as blockText", () => {
  const range = { from: "2026-11-25", to: "2026-12-01" };
  assert.equal(plainBlockText(BLOCKS[4], range), "100.0 * sum(CASE WHEN condition THEN dur_ms ELSE 0 END) / nullif(sum(dur_ms), 0)");
  for (const b of BLOCKS.slice(0, 4)) assert.equal(plainBlockText(b, range), blockText(b, range), b.label);
  assert.ok(BLOCKS.every((b) => !plainBlockText(b, range).includes("${")));
});

test("every block is clean under the page's own checks, in the place it is meant for", () => {
  const range = { from: "2026-11-25", to: "2026-12-01" };
  const around = {
    "Date filter": (t) => `SELECT pair_id FROM pair_quotes WHERE ${t}`,
    "Read-close pairs only": (t) => `SELECT pair_id FROM pair_quotes WHERE date BETWEEN '2026-11-25' AND '2026-12-01' AND ${t}`,
    "Pair names": (t) => `SELECT q.pair_id, n.kalshi_question FROM pair_quotes q ${t} WHERE q.date BETWEEN '2026-11-25' AND '2026-12-01'`,
    "Per-minute buckets": (t) => `SELECT ${t} FROM pair_quotes WHERE date BETWEEN '2026-11-25' AND '2026-12-01'`,
    "Share of time": (t) => `SELECT pair_id, ${t} AS share FROM pair_quotes WHERE date BETWEEN '2026-11-25' AND '2026-12-01' GROUP BY pair_id`,
  };
  for (const b of BLOCKS) {
    const sql = around[b.label](plainBlockText(b, range).replace("condition", "covered"));
    const problems = checkSql(sql, { tables: tablesJson, rules, engine: "athena" }).filter((r) => r.level !== "ok");
    assert.deepEqual(problems, [], b.label);
  }
});

// ---- search --------------------------------------------------------------------------------------------------------------

test("searchTables: with no text every table, its columns shut; the tables are in the order of the mockup", () => {
  const all = searchTables(tablesJson, "");
  assert.deepEqual(all.map((r) => r.table.name), [
    "pair_quotes", "episodes", "maker_fills_live", "maker_fills_baseline", "pairs", "daily_quality", "trades", "books", "coverage",
  ]);
  for (const r of all) assert.deepEqual([r.columns.length, r.open], [r.table.columns.length, false], r.table.name);
  assert.deepEqual(searchTables(tablesJson, "   ").map((r) => r.table.name), all.map((r) => r.table.name));
});

test("searchTables: a column's name or description finds its table, open, with the matching columns", () => {
  const got = searchTables(tablesJson, "TS_MS");
  const matches = (c) => (c.name + " " + c.description).toLowerCase().includes("ts_ms");
  assert.deepEqual(got.map((r) => r.table.name), ["pair_quotes", "trades", "books"]);
  for (const r of got) {
    assert.equal(r.open, true);
    assert.ok(r.columns.some((c) => c.name === "ts_ms" || c.name === "date"));
    assert.deepEqual(r.columns, r.table.columns.filter(matches));
  }
  const byWord = searchTables(tablesJson, "fee");                                   // mostly in descriptions
  assert.ok(byWord.length > 3);
  for (const r of byWord.filter((x) => x.open)) {
    assert.deepEqual(r.columns, r.table.columns.filter((c) => (c.name + " " + c.description).toLowerCase().includes("fee")));
  }
  const names = searchTables(tablesJson, "trades");                                 // a table's name and a column's: both are found
  assert.deepEqual(names.map((r) => r.table.name).sort(), ["coverage", "daily_quality", "maker_fills_baseline", "pairs", "trades"]);
  assert.ok(names.every((r) => r.open));
  assert.ok(names.find((r) => r.table.name === "daily_quality").columns.some((c) => c.name === "trades"));
});

test("searchTables: a table's name finds it with all its columns, shut; no match is an empty list", () => {
  const got = searchTables(tablesJson, "maker_fills_base");
  assert.deepEqual(got.map((r) => r.table.name), ["maker_fills_baseline"]);
  assert.deepEqual([got[0].columns.length, got[0].open], [table("maker_fills_baseline").columns.length, false]);
  assert.deepEqual(searchTables(tablesJson, "zzz-no-such-thing"), []);
});

// ---- the autocomplete source -------------------------------------------------------------------------------------------------------

/** What CodeMirror's CompletionContext gives a source: `matchBefore` looks at the line before the cursor (as CodeMirror's does). */
function context(text, { pos = text.length, explicit = false } = {}) {
  return {
    pos, explicit,
    state: { doc: { toString: () => text } },
    matchBefore(re) {
      const before = text.slice(0, pos);
      const lineStart = before.lastIndexOf("\n") + 1;
      const found = before.slice(lineStart).search(new RegExp(`(?:${re.source})$`));
      return found < 0 ? null : { from: lineStart + found, to: pos, text: before.slice(lineStart + found) };
    },
  };
}
const source = completionSource(tablesJson);
const labels = (result, type) => result.options.filter((o) => !type || o.type === type).map((o) => o.label);

test("the source offers the tables and the columns for the word before the cursor, with their descriptions", () => {
  const result = source(context("SELECT tra"));
  assert.equal(result.from, "SELECT ".length);
  assert.ok(labels(result, "class").includes("trades"));
  assert.ok(labels(result, "property").includes("tradable_pyes_kno"));
  const item = result.options.find((o) => o.label === "tradable_pyes_kno");
  assert.equal(item.info, column("pair_quotes", "tradable_pyes_kno").description);
  assert.equal(item.detail, "boolean · pair_quotes");
  assert.ok(result.validFor instanceof RegExp);
});

test("the source: nothing for no word (unless asked for), a number, a string or a comment", () => {
  assert.equal(source(context("SELECT ")), null);
  assert.ok(source(context("SELECT ", { explicit: true })).options.length > 0);
  assert.equal(source(context("SELECT 12")), null);
  assert.equal(source(context("SELECT 'a tra")), null);
  assert.equal(source(context("SELECT 1 -- tra")), null);
  assert.equal(source(context("SELECT /* tra")), null);
  assert.ok(source(context("SELECT 'a' || tra")) !== null);
  assert.ok(source(context("SELECT 1 -- done\nFROM tra")) !== null);                 // the comment ended with its line
});

test("the source: after 'alias.' only the columns of that alias's table, found from FROM and JOIN; after a table name, its own", () => {
  const sql = "SELECT q.tra FROM pair_quotes q JOIN pairs AS p ON p.pair_id = q.pair_id";
  const result = source(context(sql, { pos: "SELECT q.tra".length }));
  assert.equal(result.from, "SELECT q.".length);
  assert.ok(result.options.every((o) => o.type === "property"));
  assert.ok(labels(result).includes("tradable_pyes_kno") && !labels(result).includes("trade_id"));
  const own = new Set(table("pair_quotes").columns.map((c) => c.name));
  assert.ok(labels(result).every((l) => own.has(l)));
  const viaAs = source(context(sql, { pos: "SELECT q.tra FROM pair_quotes q JOIN pairs AS p ON p.".length }));
  assert.deepEqual(new Set(labels(viaAs)), new Set(table("pairs").columns.map((c) => c.name)));
  const byName = source(context("SELECT pair_quotes.da FROM pair_quotes", { pos: "SELECT pair_quotes.da".length }));
  assert.deepEqual(new Set(labels(byName)), own);
  assert.equal(byName.from, "SELECT pair_quotes.".length);
});

test("the source: right after the dot it already offers the columns; an alias it cannot place (a subquery) gets every column, no tables", () => {
  const open = source(context("SELECT q. FROM pair_quotes q", { pos: "SELECT q.".length }));
  assert.equal(open.from, "SELECT q.".length);
  assert.ok(open.options.length === table("pair_quotes").columns.length);
  const subquery = source(context("SELECT n. FROM (SELECT 1 AS x) n", { pos: "SELECT n.".length }));
  assert.ok(subquery.options.length > 100);
  assert.ok(subquery.options.every((o) => o.type === "property"));
});

test("the source puts the columns of the tables the SQL already names first", () => {
  const result = source(context("SELECT si FROM trades", { pos: "SELECT si".length }));      // the SQL names trades
  const boost = (label, type = "property") => result.options.find((o) => o.label === label && o.type === type).boost ?? 0;
  assert.ok(boost("trade_id") > boost("gap_pyes_kno_c"));
  assert.ok(boost("size") > boost("tradable_pyes_kno"));                             // `size` is a column of trades
  assert.equal(boost("trades", "class"), 0);                                         // a table is not moved
});

test("endsInText: the cursor is in a string, a line comment or a block comment", () => {
  for (const sql of ["SELECT 'ab", "SELECT 'it''s", "SELECT 1 -- note", "SELECT /* note", "SELECT 1 /* a */ -- b"]) assert.equal(endsInText(sql), true, sql);
  for (const sql of ["SELECT 'ab'", "SELECT 'it''s' || x", "SELECT 1 -- note\nFROM", "SELECT /* a */ x", "SELECT '--' || x", "SELECT '/*' || x", ""]) assert.equal(endsInText(sql), false, sql);
});

// ---- the checks' display ---------------------------------------------------------------------------------------------------

test("checkView: warnings and notes as lines (the line number first), hints apart and counted", () => {
  const issues = [
    { level: "ok", line: null, rule: "date_filter", message: "Date filter on pair_quotes · reads about 25 MB (7 days)" },
    { level: "ok", line: null, rule: "engine", message: "Runs in your browser" },
    { level: "warn", line: 9, rule: "athena_only_fails", message: "Athena can't use the name tradable_hours in HAVING" },
    { level: "hint", line: 5, rule: "greatest_least", message: "If an argument of greatest() can be empty" },
    { level: "warn", line: null, rule: "x", message: "No line" },
  ];
  assert.deepEqual(checkView(issues), {
    lines: [
      { level: "ok", text: "Date filter on pair_quotes · reads about 25 MB (7 days)" },
      { level: "ok", text: "Runs in your browser" },
      { level: "warn", text: "Line 9: Athena can't use the name tradable_hours in HAVING" },
      { level: "warn", text: "No line" },
    ],
    hints: ["Line 5: If an argument of greatest() can be empty"],
    hintsLabel: "1 hint",
  });
  assert.deepEqual(checkView([]), { lines: [], hints: [], hintsLabel: "" });
  assert.equal(checkView([issues[3], { ...issues[3], line: 7 }]).hintsLabel, "2 hints");
});

test("checkView of what checkSql says about the mockup's SQL: a date filter, the engine, the HAVING alias; the greatest hint apart", () => {
  const sql = `SELECT pair_id, round(max(greatest(gap_pyes_kno_c, gap_pno_kyes_c)), 2) AS max_gap_c,
       round(sum(dur_ms) / 3600000.0, 2) AS tradable_hours
FROM pair_quotes
WHERE date BETWEEN '2026-11-26' AND '2026-12-02'
GROUP BY pair_id
HAVING tradable_hours > 1`;
  const view = checkView(checkSql(sql, { tables: tablesJson, rules, engine: "browser", estimate: () => ({ bytes: 24_600_000, days: 7 }) }));
  assert.deepEqual(view.lines.map((l) => l.level), ["ok", "ok", "warn"]);
  assert.match(view.lines[0].text, /^Date filter on pair_quotes · reads about 25 MB \(7 days\)$/);
  assert.match(view.lines[2].text, /^Line 6: Athena can't use the name tradable_hours in HAVING/);
  assert.equal(view.hints.length, 1);
  assert.match(view.hints[0], /^Line 1: If an argument of greatest\(\)/);
});

// ---- the 400 ms wait ---------------------------------------------------------------------------------------------------------

/** timers that run when the test says: {setTimeout, clearTimeout, advance(ms)}. */
function fakeTimers() {
  let now = 0;
  let next = 1;
  const pending = new Map();
  return {
    setTimeout(fn, ms) { const id = next++; pending.set(id, { fn, at: now + ms }); return id; },
    clearTimeout(id) { pending.delete(id); },
    advance(ms) {
      now += ms;
      for (const [id, t] of [...pending]) if (t.at <= now) { pending.delete(id); t.fn(); }
    },
  };
}

test("debounce: the last call runs once, 400 ms after it, with its arguments; each call starts the wait again", () => {
  const timers = fakeTimers();
  const calls = [];
  const run = debounce((...args) => calls.push(args), 400, timers);
  run(1);
  timers.advance(300);
  run(2);
  timers.advance(300);
  assert.deepEqual(calls, []);                                                     // 600 ms since the first call, 300 since the last
  timers.advance(100);
  assert.deepEqual(calls, [[2]]);
  timers.advance(1000);
  assert.deepEqual(calls, [[2]]);                                                  // once
  run(3);
  timers.advance(400);
  assert.deepEqual(calls, [[2], [3]]);
});

test("debounce: cancel drops the call that is waiting", () => {
  const timers = fakeTimers();
  const calls = [];
  const run = debounce(() => calls.push("ran"), 400, timers);
  run();
  run.cancel();
  timers.advance(1000);
  assert.deepEqual(calls, []);
  run.cancel();                                                                     // nothing waiting: nothing happens
});
