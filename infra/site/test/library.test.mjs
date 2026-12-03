// Tests for js/library.js, the JavaScript port of research/library.py:    node --test infra/site/test/
// The shared cases of research/fill_cases.json are run by both this file and tests/test_library.py.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { FillError, META_KEYS, fill, fillSegments, loadLibrary, parse, pyNumber, resolveDefaults } from "../js/library.js";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "..");
const QUERIES = path.join(ROOT, "research", "queries");
const CASES = JSON.parse(fs.readFileSync(path.join(ROOT, "research", "fill_cases.json"), "utf8"));
const DATES = ["2026-11-20", "2026-11-30"];

const queryFiles = () => fs.readdirSync(QUERIES).filter((n) => n.endsWith(".sql")).sort();
const readQuery = (name) => fs.readFileSync(path.join(QUERIES, name), "utf8");

function messageOf(fn) {
  try {
    fn();
  } catch (e) {
    return `${e.constructor.name}: ${e.message}`;
  }
  return "no error";
}

test("every shared fill case", async (t) => {
  assert.ok(CASES.length >= 8);
  for (const [i, c] of CASES.entries()) {
    await t.test(c.name ?? String(i), () => {
      const q = parse(c.query);
      // as tests/test_library.py runs it: the values given, the rest left to fill()
      const run = (values) => fill(q, values, c.dates, c.pairs ?? [], c.families ?? []);
      if ("error" in c) {
        assert.throws(() => run(c.values), (e) => e instanceof FillError && e.message.includes(c.error));
      } else {
        assert.equal(run(c.values), c.expected);
        // as the page runs it: every default resolved first, then the user's values on top
        assert.equal(run({ ...resolveDefaults(q, c.dates[1], c.dates[0]), ...c.values }), c.expected);
      }
    });
  }
});

test("pyNumber matches Python repr", () => {
  // each expected text is Python's repr(float), with ".0" dropped from whole numbers
  const cases = [
    [0.00005, "5e-05"], [1e16, "1e+16"], [0.5, "0.5"], [3, "3"], [0.0001, "0.0001"], [123456789.25, "123456789.25"],
    [1e-7, "1e-07"], [1.5e-5, "1.5e-05"], [9e-5, "9e-05"], [1e22, "1e+22"], [1.2345e20, "1.2345e+20"],
    [1.2345678901234568e17, "1.2345678901234568e+17"], [1e15, "1000000000000000"], [9999999999999998, "9999999999999998"],
    [-0.5, "-0.5"], [-5e-5, "-5e-05"], [100, "100"], [0.1 + 0.2, "0.30000000000000004"], [12345.678, "12345.678"],
    [1e300, "1e+300"], [5e-324, "5e-324"], [Number.MAX_VALUE, "1.7976931348623157e+308"],
  ];
  for (const [x, text] of cases) assert.equal(pyNumber(x), text, String(x));
});

test("fill: numbers are written as Python writes them", () => {
  const q = parse("-- Q9. N\n-- param n: number(0, 1e18) | Big | default: 0\nSELECT {{n}}");
  const writes = [["100000000000000000", "100000000000000000"], ["10000000000000000.0", "10000000000000000"],
                  ["0.00009", "9e-05"], ["0.0001", "0.0001"], ["-0", "0"], ["+7", "7"], [".5", "0.5"], ["5.", "5"],
                  ["0.1", "0.1"]];
  for (const [value, sql] of writes) assert.equal(fill(q, { n: value }, DATES), `SELECT ${sql}`, value);
});

test("fill and parse: the messages are Python's", () => {
  const filled = (header, values, dates = DATES) =>
    messageOf(() => fill(parse(`-- Q9. X\n${header}\nSELECT 1`), values, dates, ["B-1"], ["nba"]));
  const NUMBER = "-- param n: number(0, 1000000) | Minimum profit ($) | default: 0";
  const CHOICE = "-- param s: choice(all, read-close, template-read) | Rule status | default: all";
  const DAYS = "-- param from: date | From date | default: last - 6\n-- param to: date | To date | default: last";
  const PAIRS = "-- param p: pair | Pair | default:\n-- param f: family | Family | default:";
  const TEXT = "-- param t: text | Name contains | default:";
  const same = [
    [NUMBER, { n: "2000000" }, "FillError: Minimum profit ($): 2000000 is outside 0 to 1e+06"],
    [NUMBER, { n: "abc" }, "FillError: Minimum profit ($): 'abc' is not a number"],
    [NUMBER, { n: "a'b" }, `FillError: Minimum profit ($): "a'b" is not a number`],
    [NUMBER, { n: "" }, "FillError: Minimum profit ($): '' is not a number"],
    ["-- param n: number(0.1, 0.25) | Small | default: 0.1", { n: "0.3" }, "FillError: Small: 0.3 is outside 0.1 to 0.25"],
    ["-- param n: number(0, 1e18) | Big | default: 0", { n: "2000000000000000000" },
     "FillError: Big: 2000000000000000000 is outside 0 to 1e+18"],
    ["-- param n: number(0, 0.0000123456789) | Hi | default: 0", { n: "1" }, "FillError: Hi: 1 is outside 0 to 1.23457e-05"],
    [CHOICE, { s: "maybe" }, "FillError: Rule status: 'maybe' is not one of all, read-close, template-read"],
    [CHOICE, { s: "it's" }, `FillError: Rule status: "it's" is not one of all, read-close, template-read`],
    [CHOICE, { s: `it's "x"` }, `FillError: Rule status: 'it\\'s "x"' is not one of all, read-close, template-read`],
    [CHOICE, { s: "tab\there\n é \x07   \u{1F600}" },
     "FillError: Rule status: 'tab\\there\\n é \\x07 \\xa0 \u{1F600}' is not one of all, read-close, template-read"],
    [DAYS, { from: "2026-02-30" }, "FillError: From date: 2026-02-30 is not a valid date (YYYY-MM-DD)"],
    [DAYS, { from: "2026-11-19" }, "FillError: From date: 2026-11-19 is outside the dates with results (2026-11-20 to 2026-11-30)"],
    [DAYS, { to: "2026-12-01" }, "FillError: To date: 2026-12-01 is outside the dates with results (2026-11-20 to 2026-11-30)"],
    [DAYS, { from: "2026-11-29", to: "2026-11-28" }, "FillError: From date: 2026-11-29 is after To date (2026-11-28)"],
    [DAYS, { zzz: "1", aaa: "2" }, "FillError: aaa is not a filter of this query"],
    [PAIRS, { p: "all", f: "nba" }, "FillError: Pair: choose one pair; 'all' is not allowed here"],
    [PAIRS, { f: "nba" }, "FillError: Pair: a value is required"],
    [PAIRS, { p: "B-1", f: "oscars" }, "FillError: Family: 'oscars' is not 'all' or a known family"],
    [TEXT, { t: "a;b" }, "FillError: Name contains: text cannot contain ';'"],
  ];
  for (const [header, values, message] of same) assert.equal(filled(header, values), message);
  assert.equal(messageOf(() => fill(parse("-- Q9. No param\nSELECT {{nope}}"), {}, DATES)),
               "FillError: {{nope}} in the query has no param in the header");

  const unknownType = "ValueError: param a: unknown type";
  const parseMessage = (text) => messageOf(() => parse(text, "q01_x.sql")).replace(/^Error/, "ValueError");
  const bad = [
    ["hello", "ValueError: line 1 must be '-- Q<id>. <title>': 'hello'"],
    ["", "ValueError: line 1 must be '-- Q<id>. <title>': ''"],
    ["-- Q1. T\n-- nope: x", `ValueError: unrecognised header line (keys: ${META_KEYS.join(", ")}; param; continuation needs two spaces): '-- nope: x'`],
    ["-- Q1. T\n--  continues nothing", "ValueError: a continuation line must follow a '-- <key>: <value>' line: '--  continues nothing'"],
    ["-- Q1. T\n-- param a: date | A | default:\n-- param a: date | A | default:", "ValueError: param a is declared twice: '-- param a: date | A | default:'"],
    ["-- Q1. T\n-- param a: date | A", "ValueError: param a needs '<type> | <label> | default: <value>': '-- param a: date | A'"],
    ["-- Q1. T\n-- param a: date | A | x", "ValueError: param a: the third part must be 'default: <value>': '-- param a: date | A | x'"],
    ["-- Q1. T\n-- param a: number(a, 2) | A | default:", "ValueError: param a: number(lo, hi) needs two numbers: '-- param a: number(a, 2) | A | default:'"],
    ["-- Q1. T\n-- param a: number(1) | A | default:", `${unknownType} 'number(1)'`],
    ["-- Q1. T\n-- param a: choice(a,,b) | A | default:", "ValueError: param a: choice(...) needs a non-empty, comma-separated list: '-- param a: choice(a,,b) | A | default:'"],
    ["-- Q1. T\n-- param a: color | A | default:", `${unknownType} 'color'`],
  ];
  for (const [text, message] of bad) assert.equal(parseMessage(text), message);
});

test("parse: header keys, continuation lines, numbers, line endings, ids", () => {
  const q = parse("-- Q1. T\r\n-- asks: x\r\n--   y\r\n--    z\r\n-- why:\r\n--   w\r\n-- param a: number( -1 , +2.5e1 ) | A | default: 3\r\n"
                  + "-- param b: number(1e2, 1_0.5) | B | default:\r\n-- param c: choice(a, b) | C | default: a\r\n\r\n\r\nSELECT 1\r\n\r\n",
                  "dir/q01_x.y.sql");
  assert.deepEqual(q, {
    id: "q01_x.y", title: "Q1. T", meta: { asks: "x y z", why: "w" }, path: "dir/q01_x.y.sql", body: "SELECT 1",
    params: [
      { name: "a", kind: "number", label: "A", default: "3", choices: [], lo: -1, hi: 25 },
      { name: "b", kind: "number", label: "B", default: "", choices: [], lo: 100, hi: 10.5 },
      { name: "c", kind: "choice", label: "C", default: "a", choices: ["a", "b"], lo: null, hi: null },
    ],
  });
});

test("resolveDefaults: last, last - N, clamped to the first day", () => {
  const q = parse("-- Q9. D\n-- param from: date | From | default: last - 40\n-- param to: date | To | default: last\n"
                  + "-- param n: number(0, 9) | N | default: 4\n-- param t: text | T | default:\n-- param p: pair | P | default:\nSELECT 1");
  assert.deepEqual(resolveDefaults(q, "2026-12-02", "2026-09-01"), { from: "2026-10-23", to: "2026-12-02", n: "4", t: "", p: "" });
  assert.deepEqual(resolveDefaults(q, "2026-12-02", "2026-11-28"), { from: "2026-11-28", to: "2026-12-02", n: "4", t: "", p: "" });
  assert.equal(resolveDefaults(q, "2026-12-02").from, "2026-10-23");
});

test("fillSegments joins to fill", () => {
  const q = parse(readQuery("q01_gap_overview.sql"), "q01_gap_overview.sql");
  const args = [q, { family: "nba", min_gap_c: "0.5" }, DATES, ["B-1"], ["nba", "oscars"]];
  const segments = fillSegments(...args);
  assert.equal(segments.map((s) => s.text).join(""), fill(...args));
  const blanks = [...q.body.matchAll(/\{\{([A-Za-z_][A-Za-z0-9_]*)\}\}/g)].map((m) => m[1]);
  assert.ok(blanks.length > 5);
  assert.deepEqual(segments.filter((s) => s.param !== null).map((s) => s.param), blanks);
  assert.ok(segments.every((s) => s.text !== ""));
  const text = (name) => segments.find((s) => s.param === name).text;
  assert.equal(text("from"), "'2026-11-24'");
  assert.equal(text("family"), "'nba'");
  assert.equal(text("min_gap_c"), "0.5");
  // outside the blanks the text is the query's own
  assert.equal(segments.filter((s) => s.param === null).map((s) => s.text).join(""), q.body.replace(/\{\{[A-Za-z_][A-Za-z0-9_]*\}\}/g, ""));
  assert.deepEqual(fillSegments(parse("-- Q9. Empty\n"), {}, DATES), []);
});

test("parse every library file", { skip: !process.env.PY_PARSE_JSON && "PY_PARSE_JSON is not set (tests/test_site.py sets it)" }, () => {
  const python = JSON.parse(fs.readFileSync(process.env.PY_PARSE_JSON, "utf8"));
  const files = queryFiles();
  assert.deepEqual(files, Object.keys(python).sort());
  assert.ok(files.length >= 12);
  for (const name of files) {
    const q = parse(readQuery(name), name);
    const { path: _, ...parsed } = q;
    assert.deepEqual(parsed, python[name], name);
  }
});

test("loadLibrary reads the index, then each file", async () => {
  const files = queryFiles().slice(0, 3);
  const index = { queries: files.map((file) => ({ id: file.slice(0, -4), file, title: "t", short: "s", group: "g", tests: "none" })) };
  const asked = [];
  const fetchText = async (p) => {
    asked.push(p);
    if (p === "library/index.json") return JSON.stringify(index);
    assert.ok(p.startsWith("library/") && files.includes(p.slice("library/".length)), p);
    return readQuery(p.slice("library/".length));
  };
  const library = await loadLibrary(fetchText);
  assert.deepEqual(library.index, index);
  assert.deepEqual([...library.queries.keys()], index.queries.map((e) => e.id));
  assert.equal(asked[0], "library/index.json");
  assert.deepEqual(asked.slice(1).sort(), files.map((f) => "library/" + f));
  for (const file of files) assert.deepEqual(library.queries.get(file.slice(0, -4)), parse(readQuery(file), file));
});
