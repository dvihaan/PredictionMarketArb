// Tests for js/results.js: sorting, filtering, CSV and Excel (pure functions), and renderResults on a small fake DOM.
//     node --test infra/site/test/
// formatValue itself is tested against the real Arrow values' behaviour in tests/test_infra.py (FORMAT_TESTS).
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import {
  ExportError, PAGE_SIZE, SHEETJS_URL, cappedDownloadText, columnKind, filterRows, nextSort, parseNumber, renderResults, rowCountText, sortRows,
  timingText, toCsv, tooLargeText, toXlsx,
} from "../js/results.js";
import { SHEETJS } from "../js/versions.js";

const SITE = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

// An Arrow DecimalBigNum (HUGEINT/DECIMAL) as apache-arrow 17 behaves: String() gives the unscaled digits, toJSON() quotes them.
const dec = (s) => ({ toString: () => s, toJSON: () => JSON.stringify(s) });
const firstColumn = (rows) => rows.map((r) => r[0]);
const asText = (rows) => firstColumn(rows).map((v) => (v === null ? null : String(v)));

// ---- parseNumber ---------------------------------------------------------------------------------------------------------

test("parseNumber: numbers as numbers, an integer too long for a double as BigInt, anything else null", () => {
  assert.equal(parseNumber("10.5"), 10.5);
  assert.equal(parseNumber("-3"), -3);
  assert.equal(parseNumber("+7"), 7);
  assert.equal(parseNumber(" 42 "), 42);
  assert.equal(parseNumber("-.5"), -0.5);
  assert.equal(parseNumber("1.0E-4"), 0.0001);           // Athena writes doubles like this
  assert.equal(parseNumber("007"), 7);
  assert.equal(parseNumber("9007199254740993"), 9007199254740993n);
  assert.equal(parseNumber("-12345678901234567890"), -12345678901234567890n);
  for (const s of ["", " ", "abc", "1,000", "0x10", "1.2.3", "12abc", "-", ".", "nan", "inf", "Infinit", "--5"]) assert.equal(parseNumber(s), null, s);
});

test("parseNumber: NaN, Infinity and -Infinity (how Athena writes them) are numbers", () => {
  assert.ok(Number.isNaN(parseNumber("NaN")));
  assert.equal(parseNumber("Infinity"), Infinity);
  assert.equal(parseNumber("-Infinity"), -Infinity);
  assert.equal(parseNumber(" +Infinity "), Infinity);
});

// ---- sortRows --------------------------------------------------------------------------------------------------------------

test("sortRows: numbers sort as numbers, empty values last in both directions", () => {
  const rows = [[10], [9], [null], [2.5], [undefined], [-1]];
  assert.deepEqual(firstColumn(sortRows(rows, 0, "asc", ["Float64"])), [-1, 2.5, 9, 10, null, undefined]);
  assert.deepEqual(firstColumn(sortRows(rows, 0, "desc", ["Float64"])), [10, 9, 2.5, -1, null, undefined]);
});

test("sortRows: BigInt (Int64) sorts exactly, past what a double can tell apart", () => {
  const rows = [[12345678901234567891n], [9n], [null], [12345678901234567890n], [-5n]];
  assert.deepEqual(firstColumn(sortRows(rows, 0, "asc", ["Int64"])), [-5n, 9n, 12345678901234567890n, 12345678901234567891n, null]);
  assert.deepEqual(firstColumn(sortRows(rows, 0, "desc", ["Int64"])), [12345678901234567891n, 12345678901234567890n, 9n, -5n, null]);
});

test("sortRows: Arrow decimals sort by value (their digits as text would put 1000 before 925)", () => {
  const rows = [[dec("1000")], [dec("925")], [null], [dec("-5")], [dec("12345")]];            // Decimal[18e+2]: 10.00 9.25 . -0.05 123.45
  const types = ["Decimal[18e+2]"];
  assert.deepEqual(asText(sortRows(rows, 0, "asc", types)), ["-5", "925", "1000", "12345", null]);
  assert.deepEqual(asText(sortRows(rows, 0, "desc", types)), ["12345", "1000", "925", "-5", null]);
  const hugeint = [[dec("606")], [dec("70")], [dec("1234567890123456789012345678")]];            // Decimal[38e0], a sum
  assert.deepEqual(asText(sortRows(hugeint, 0, "asc", ["Decimal[38e0]"])), ["70", "606", "1234567890123456789012345678"]);
});

test("sortRows: Athena text of numbers sorts as numbers ('10.5' after '9.25'), empties last in both directions", () => {
  const rows = [["10.5"], ["9.25"], [""], ["100"], ["-3"], ["  "], ["1.0E-4"]];
  const types = ["text"];
  assert.deepEqual(firstColumn(sortRows(rows, 0, "asc", types)), ["-3", "1.0E-4", "9.25", "10.5", "100", "", "  "]);
  assert.deepEqual(firstColumn(sortRows(rows, 0, "desc", types)), ["100", "10.5", "9.25", "1.0E-4", "-3", "", "  "]);
});

test("sortRows: Athena's NaN and Infinity keep the column numeric: infinities at the ends, NaN last like an empty value", () => {
  const rows = [["10.5"], ["NaN"], ["9.25"], ["Infinity"], ["-Infinity"], [""], ["-3"]];
  assert.equal(columnKind(rows, 0, "text"), "number");
  assert.deepEqual(firstColumn(sortRows(rows, 0, "asc", ["text"])), ["-Infinity", "-3", "9.25", "10.5", "Infinity", "NaN", ""]);
  assert.deepEqual(firstColumn(sortRows(rows, 0, "desc", ["text"])), ["Infinity", "10.5", "9.25", "-3", "-Infinity", "NaN", ""]);
  const floats = [[2], [NaN], [Infinity], [-1], [null]];                                          // Float64 values of the browser
  assert.deepEqual(firstColumn(sortRows(floats, 0, "asc", ["Float64"])), [-1, 2, Infinity, NaN, null]);
  assert.deepEqual(firstColumn(sortRows(floats, 0, "desc", ["Float64"])), [Infinity, 2, -1, NaN, null]);
  assert.equal(columnKind([["NaN"], ["abc"]], 0, "text"), "text");                                // one word that is no number: text
});

test("sortRows: an Athena column that is not all numbers sorts as text", () => {
  const rows = [["12"], ["abc"], ["3"], [""]];
  assert.deepEqual(firstColumn(sortRows(rows, 0, "asc", ["text"])), ["12", "3", "abc", ""]);
  assert.deepEqual(firstColumn(sortRows(rows, 0, "desc", ["text"])), ["abc", "3", "12", ""]);
});

test("sortRows: a text column of the browser (Utf8) sorts as text even when its values look like numbers", () => {
  const rows = [["9"], ["10"], ["100"]];
  assert.deepEqual(firstColumn(sortRows(rows, 0, "asc", ["Utf8"])), ["10", "100", "9"]);
});

test("sortRows: text sorts case-insensitively, empties last in both directions", () => {
  const rows = [["banana"], ["Apple"], [null], ["cherry"], [""], ["apple pie"], ["Éclair"]];
  const types = ["Utf8"];
  assert.deepEqual(firstColumn(sortRows(rows, 0, "asc", types)), ["Apple", "apple pie", "banana", "cherry", "Éclair", null, ""]);
  assert.deepEqual(firstColumn(sortRows(rows, 0, "desc", types)), ["Éclair", "cherry", "banana", "apple pie", "Apple", null, ""]);
});

test("sortRows: dates (epoch milliseconds in the browser) sort by time, ISO text from Athena sorts as text", () => {
  const day = (iso) => Date.parse(iso + "T00:00:00Z");
  const rows = [[day("2026-11-10")], [day("2026-01-05")], [null], [day("2027-02-01")]];
  assert.deepEqual(firstColumn(sortRows(rows, 0, "asc", ["Date32<DAY>"])), [day("2026-01-05"), day("2026-11-10"), day("2027-02-01"), null]);
  const stamps = [[1794858900000000n], [1794858800000000n], [1794858999000000n]];                  // Timestamp<MICROSECOND> as BigInt
  assert.deepEqual(firstColumn(sortRows(stamps, 0, "desc", ["Timestamp<MICROSECOND>"])), [1794858999000000n, 1794858900000000n, 1794858800000000n]);
  const iso = [["2026-11-10"], ["2026-01-05"], [""], ["2027-02-01"]];
  assert.deepEqual(firstColumn(sortRows(iso, 0, "asc", ["text"])), ["2026-01-05", "2026-11-10", "2027-02-01", ""]);
});

test("sortRows: sorts by the chosen column, keeps whole rows, keeps the order of equal values in both directions", () => {
  const rows = [["a", 2], ["b", 1], ["c", 2], ["d", 1]];
  const types = ["Utf8", "Int32"];
  assert.deepEqual(sortRows(rows, 1, "asc", types), [["b", 1], ["d", 1], ["a", 2], ["c", 2]]);
  assert.deepEqual(sortRows(rows, 1, "desc", types), [["a", 2], ["c", 2], ["b", 1], ["d", 1]]);
});

test("sortRows: gives a new array and leaves the rows as they were; no direction means the original order", () => {
  const rows = [[3], [1], [2]];
  const asc = sortRows(rows, 0, "asc", ["Int32"]);
  assert.notEqual(asc, rows);
  assert.deepEqual(rows, [[3], [1], [2]]);
  for (const dir of [null, undefined]) {
    const same = sortRows(rows, 0, dir, ["Int32"]);
    assert.notEqual(same, rows);
    assert.deepEqual(same, rows);
  }
});

test("sortRows: a column of only empty values, and no rows at all", () => {
  assert.deepEqual(sortRows([[""], [""]], 0, "asc", ["text"]), [[""], [""]]);
  assert.deepEqual(sortRows([], 0, "asc", ["text"]), []);
});

test("columnKind: by the Arrow type, or from the values when the type is only 'text' (Athena)", () => {
  for (const type of ["Int8", "Int64", "Uint32", "Float64", "Float32", "Decimal[18e+2]", "Decimal[38e0]"]) {
    assert.equal(columnKind([], 0, type), "number", type);
  }
  for (const type of ["Date32<DAY>", "Timestamp<MICROSECOND>"]) assert.equal(columnKind([], 0, type), "date", type);
  for (const type of ["Utf8", "Bool", "List<Int32>", "Interval<DAY_TIME>"]) assert.equal(columnKind([["1"]], 0, type), "text", type);
  assert.equal(columnKind([["1"], [""], ["2.5"]], 0, "text"), "number");
  assert.equal(columnKind([["1"], ["x"]], 0, "text"), "text");
  assert.equal(columnKind([[""], [""]], 0, "text"), "text");
});

// ---- filterRows ----------------------------------------------------------------------------------------------------------

test("filterRows('oscar') keeps the rows where any formatted cell contains it, case-insensitively", () => {
  const rows = [["KXOSCARPIC-27-ART", "oscars", 1], ["KXFRENCHPRES-27-EPHI", "french_president", 2], ["x", "Oscar night", 3], ["y", null, 4]];
  const types = ["Utf8", "Utf8", "Int32"];
  assert.deepEqual(filterRows(rows, "oscar", types), [rows[0], rows[2]]);
  assert.deepEqual(filterRows(rows, "OSCAR", types), [rows[0], rows[2]]);
  assert.deepEqual(filterRows(rows, "  oscar ", types), [rows[0], rows[2]]);
  assert.deepEqual(filterRows(rows, "nothing like it", types), []);
});

test("filterRows searches what the table shows: formatted dates and decimals, not the raw values", () => {
  const rows = [[Date.parse("2026-11-10T00:00:00Z"), dec("12345")], [Date.parse("2027-01-01T00:00:00Z"), dec("5")]];
  const types = ["Date32<DAY>", "Decimal[18e+2]"];
  assert.deepEqual(filterRows(rows, "2026-11", types), [rows[0]]);
  assert.deepEqual(filterRows(rows, "123.45", types), [rows[0]]);
  assert.deepEqual(filterRows(rows, "0.05", types), [rows[1]]);
  assert.deepEqual(filterRows(rows, "12345", types), []);                // the unscaled digits are not on screen
});

test("filterRows: empty filter text keeps every row, and the input is not changed", () => {
  const rows = [["a"], ["b"]];
  for (const text of ["", "   ", null, undefined]) assert.deepEqual(filterRows(rows, text, ["Utf8"]), rows);
  assert.deepEqual(filterRows(rows, "a", ["Utf8"]), [["a"]]);
  assert.deepEqual(rows, [["a"], ["b"]]);
});

// ---- toCsv ---------------------------------------------------------------------------------------------------------------

test("toCsv: quotes values with commas, quotes and line breaks, and doubles the quotes", () => {
  const csv = toCsv(["id", "note"], [["a,b", 'say "hi"'], ["line\nbreak", "cr\rhere"], ["plain", ""]], ["Utf8", "Utf8"]);
  assert.equal(csv, 'id,note\r\n"a,b","say ""hi"""\r\n"line\nbreak","cr\rhere"\r\nplain,\r\n');
});

test("toCsv: the header is quoted too, and values are written as the table shows them", () => {
  const rows = [[Date.parse("2026-11-10T00:00:00Z"), dec("-12345"), 12345678901234567890n, null, { toJSON: () => [{ price: 0.4, size: 10 }] }]];
  const csv = toCsv(["day, of", "px", "big", "none", "book"], rows, ["Date32<DAY>", "Decimal[18e+2]", "Int64", "Int32", "List<Struct<price, size>>"]);
  assert.equal(csv, '"day, of",px,big,none,book\r\n2026-11-10,-123.45,12345678901234567890,,"[{""price"":0.4,""size"":10}]"\r\n');
});

test("toCsv: a cell that a spreadsheet would run as a formula gets a leading ' (numbers, even negative, do not)", () => {
  const cells = ["=1+1", "@handle", "+5 votes", "-x", "-", "\t=2", "\r=3", "=HYPERLINK(\"http://x\",\"y\")", "-12.5", "-3.2e-4", "+7", "-Infinity", "5-3", "plain", "a=b", "'=quoted"];
  const csv = toCsv(["v"], cells.map((c) => [c]), ["Utf8"]);
  assert.equal(csv, [
    "v",
    "'=1+1", "'@handle", "'+5 votes", "'-x", "'-", "'\t=2", "\"'\r=3\"", "\"'=HYPERLINK(\"\"http://x\"\",\"\"y\"\")\"",
    "-12.5", "-3.2e-4", "+7", "-Infinity", "5-3", "plain", "a=b", "'=quoted",
  ].join("\r\n") + "\r\n");
});

test("toCsv: the header is protected the same way, and a negative decimal of the browser is still a number", () => {
  const csv = toCsv(["=cmd", "-5"], [[dec("-12345"), -0.5]], ["Decimal[18e+2]", "Float64"]);
  assert.equal(csv, "'=cmd,-5\r\n-123.45,-0.5\r\n");
});

test("toCsv: a result with no rows is just its header", () => {
  assert.equal(toCsv(["a", "b"], [], ["Utf8", "Utf8"]), "a,b\r\n");
});

// ---- toXlsx --------------------------------------------------------------------------------------------------------------

/** A stand-in for SheetJS that keeps what it is given. */
function fakeSheetJs() {
  const calls = { writes: [], sheets: [] };
  const XLSX = {
    utils: {
      aoa_to_sheet: (aoa) => ({ aoa }),
      book_new: () => ({ sheets: [] }),
      book_append_sheet: (book, sheet, name) => { book.sheets.push({ sheet, name }); },
    },
    write: (book, options) => { calls.writes.push({ book, options }); return Uint8Array.from([80, 75, 3, 4]); },
  };
  return { XLSX, calls };
}

test("SHEETJS_URL is the pinned version's module on the SheetJS CDN", () => {
  assert.equal(SHEETJS, "0.20.3");
  assert.equal(SHEETJS_URL, "https://cdn.sheetjs.com/xlsx-0.20.3/package/xlsx.mjs");
});

test("toXlsx: numbers go in as numbers, empties as blanks, text and dates as text, long integers as text", async () => {
  const { XLSX, calls } = fakeSheetJs();
  const rows = [
    ["kalshi", 0.72, dec("-12345"), 12n, "10.5", Date.parse("2026-11-10T00:00:00Z"), "", NaN],
    [null, null, null, null, "", null, "", 3],
    ["x", 0.1 + 0.2, dec("5"), 12345678901234567890n, "9007199254740993", Date.parse("2026-11-11T00:00:00Z"), "n/a", Infinity],
  ];
  const columns = ["venue", "px", "dec", "big", "athena", "day", "txt", "f"];
  const types = ["Utf8", "Float64", "Decimal[18e+2]", "Int64", "text", "Date32<DAY>", "text", "Float64"];
  const blob = await toXlsx(columns, rows, types, { load: async () => XLSX });

  assert.equal(blob.type, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet");
  assert.equal(blob.size, 4);
  assert.deepEqual(calls.writes[0].options, { bookType: "xlsx", type: "array" });
  assert.deepEqual(calls.writes[0].book.sheets.map((s) => s.name), ["Results"]);
  assert.deepEqual(calls.writes[0].book.sheets[0].sheet.aoa, [
    columns,
    ["kalshi", 0.72, -123.45, 12, 10.5, "2026-11-10", null, "NaN"],
    [null, null, null, null, null, null, null, 3],
    ["x", 0.1 + 0.2, 0.05, "12345678901234567890", "9007199254740993", "2026-11-11", "n/a", "Infinity"],
  ]);
});

test("toXlsx: Athena text keeps an identifier's leading zeros (text), but 10.00, 1.0 and 1.0E-4 are numbers", async () => {
  const { XLSX, calls } = fakeSheetJs();
  const rows = [["007"], ["10.00"], ["1.0"], ["1.0E-4"], ["-007"], ["0.5"], ["0"], ["0123.5"], ["-0.25"]];
  await toXlsx(["code"], rows, ["text"], { load: async () => XLSX });
  assert.deepEqual(calls.writes[0].book.sheets[0].sheet.aoa.slice(1).map((r) => r[0]), ["007", 10, 1, 0.0001, "-007", 0.5, 0, "0123.5", -0.25]);
});

test("toXlsx: loads SheetJS only when called, and a result too long for a sheet says so", async () => {
  let loads = 0;
  const { XLSX } = fakeSheetJs();
  const load = async () => { loads++; return XLSX; };
  assert.equal(loads, 0);
  await toXlsx(["a"], [[1]], ["Int32"], { load });
  assert.equal(loads, 1);
  const tooLong = Array.from({ length: 1_048_576 }, () => [1]);
  await assert.rejects(toXlsx(["a"], tooLong, ["Int32"], { load }), /Excel holds at most 1,048,575 rows.*use CSV/);
  assert.equal(loads, 1);                                                // refused before loading anything
});

test("toXlsx: a failed load is a plain sentence, with the technical error kept as its cause", async () => {
  const error = await toXlsx(["a"], [[1]], ["Int32"], { load: async () => { throw new Error("offline"); } }).catch((e) => e);
  assert.ok(error instanceof ExportError);
  assert.equal(error.message, "The Excel file could not be made (the Excel library did not load); the CSV download still works.");
  assert.equal(error.cause.message, "offline");
});

// ---- nextSort, summary texts ---------------------------------------------------------------------------------------------

test("nextSort: a new column ascending, again descending, again no sort", () => {
  const first = nextSort(null, 2);
  assert.deepEqual(first, { col: 2, dir: "asc" });
  const second = nextSort(first, 2);
  assert.deepEqual(second, { col: 2, dir: "desc" });
  assert.equal(nextSort(second, 2), null);
  assert.deepEqual(nextSort(second, 0), { col: 0, dir: "asc" });         // another column starts again
});

test("rowCountText and timingText", () => {
  assert.equal(rowCountText(57, 57), "57 rows");
  assert.equal(rowCountText(1, 1), "1 row");
  assert.equal(rowCountText(0, 0), "0 rows");
  assert.equal(rowCountText(12345, 12345), "12,345 rows");
  assert.equal(rowCountText(12, 57), "12 of 57 rows");
  assert.equal(rowCountText(0, 57), "0 of 57 rows");
  assert.equal(timingText({ engine: "browser", ms: 900, scannedBytes: null }), "0.9 s in your browser");
  assert.equal(timingText({ engine: "browser", ms: 42, scannedBytes: null }), "42 ms in your browser");
  assert.equal(timingText({ engine: "athena", ms: 12345, scannedBytes: 1_234_000_000 }), "12.3 s on Athena · 1.2 GB scanned");
  assert.equal(timingText({ engine: "athena", ms: 2000, scannedBytes: 0 }), "2.0 s on Athena · 0 B scanned");
  assert.equal(timingText({ engine: "athena", ms: 2000, scannedBytes: 523_000 }), "2.0 s on Athena · 523 KB scanned");
  assert.equal(timingText({ engine: "athena", ms: 2000, scannedBytes: null }), "2.0 s on Athena");
});

// ---- renderResults on a small fake DOM -----------------------------------------------------------------------------------

class FakeText {
  constructor(text) { this.text = text; }
  get textContent() { return this.text; }
}

class FakeElement {
  constructor(tag, ownerDocument) {
    this.tagName = tag.toUpperCase();
    this.ownerDocument = ownerDocument;
    this.children = [];
    this.attributes = {};
    this.listeners = {};
    this.className = "";
    this.value = "";
    this.disabled = false;
    this.title = "";
  }
  append(...nodes) { for (const n of nodes) this.children.push(typeof n === "string" ? new FakeText(n) : n); }
  appendChild(node) { this.append(node); return node; }
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  removeAttribute(name) { delete this.attributes[name]; }
  getAttribute(name) { return this.attributes[name] ?? null; }
  addEventListener(type, fn) { (this.listeners[type] ??= []).push(fn); }
  dispatch(type) { for (const fn of this.listeners[type] ?? []) fn({ type, target: this }); }
  click() { this.dispatch("click"); }
  get textContent() { return this.children.map((c) => c.textContent).join(""); }
  set textContent(s) { this.children = s === "" ? [] : [new FakeText(String(s))]; }
}

const fakeDocument = () => { const doc = { createElement: (tag) => new FakeElement(tag, doc) }; return doc; };
const all = (node, test) => [node, ...(node.children ?? []).flatMap((c) => (c instanceof FakeText ? [] : all(c, test)))].filter((n) => !(n instanceof FakeText) && test(n));
const one = (node, test) => { const found = all(node, test); assert.equal(found.length, 1, `expected one element, found ${found.length}`); return found[0]; };
const tag = (name) => (n) => n.tagName === name;
const buttonLabelled = (root, label) => all(root, (n) => n.tagName === "BUTTON" && n.textContent === label)[0];
const bodyRows = (root) => one(root, tag("TBODY")).children.map((tr) => tr.children.map((td) => td.textContent));
const headers = (root) => all(root, tag("TH"));
const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

function mount(result, options = {}) {
  const doc = fakeDocument();
  const container = new FakeElement("div", doc);
  renderResults(container, result, { debounceMs: 0, ...options });
  return container;
}

const sample = () => ({
  columns: ["pair_id", "positive_pct", "n"],
  types: ["Utf8", "Float64", "Int64"],
  rows: [["KXOSCARPIC-27-ART", 84.3, 592n], ["KXFRENCHPRES-27-EPHI", 90.5, 1400n], ["KXOSCARACTO-27-ANT", 86.4, 26n], ["KXNOPE", null, 5n]],
  engine: "browser", ms: 900, scannedBytes: null,
});

test("renderResults: toolbar, headers, numbers right-aligned, one row of cells per row", () => {
  const root = mount(sample());
  assert.match(root.textContent, /^4 rows· 0\.9 s in your browser/);
  assert.equal(one(root, (n) => n.tagName === "INPUT").placeholder, "Filter rows…");
  assert.ok(buttonLabelled(root, "CSV"));
  assert.ok(buttonLabelled(root, "Excel"));
  assert.deepEqual(headers(root).map((th) => th.textContent), ["pair_id", "positive_pct", "n"]);
  assert.deepEqual(headers(root).map((th) => th.className), ["", "n", "n"]);
  assert.deepEqual(bodyRows(root), [
    ["KXOSCARPIC-27-ART", "84.3", "592"], ["KXFRENCHPRES-27-EPHI", "90.5", "1400"], ["KXOSCARACTO-27-ANT", "86.4", "26"], ["KXNOPE", "", "5"]]);
  assert.deepEqual(one(root, tag("TBODY")).children[0].children.map((td) => td.className), ["", "n", "n"]);
  assert.equal(all(root, (n) => n.className === "results-more")[0].textContent, "");                          // one page: no "Show more"
});

test("renderResults: an Athena result says where it ran, and its number columns are right-aligned from the values", () => {
  const root = mount({ columns: ["pair_id", "n"], types: ["text", "text"], rows: [["KXA", "3"], ["KXB", "10"]], engine: "athena", ms: 12345, scannedBytes: 1_234_000_000 });
  assert.match(root.textContent, /^2 rows· 12\.3 s on Athena · 1\.2 GB scanned/);
  assert.deepEqual(headers(root).map((th) => th.className), ["", "n"]);
});

test("renderResults: clicking a header sorts ascending (▲), again descending (▼), again back to the original order", () => {
  const sorts = [];
  const root = mount(sample(), { onSort: (s) => sorts.push(s) });
  const click = (j) => one(headers(root)[j], tag("BUTTON")).click();
  const names = () => bodyRows(root).map((r) => r[0]);

  click(1);
  assert.deepEqual(names(), ["KXOSCARPIC-27-ART", "KXOSCARACTO-27-ANT", "KXFRENCHPRES-27-EPHI", "KXNOPE"]);        // 84.3 86.4 90.5, empty last
  assert.deepEqual(headers(root).map((th) => th.textContent), ["pair_id", "positive_pct ▲", "n"]);
  assert.equal(headers(root)[1].getAttribute("aria-sort"), "ascending");
  assert.equal(headers(root)[0].getAttribute("aria-sort"), null);

  click(1);
  assert.deepEqual(names(), ["KXFRENCHPRES-27-EPHI", "KXOSCARACTO-27-ANT", "KXOSCARPIC-27-ART", "KXNOPE"]);
  assert.equal(headers(root)[1].textContent, "positive_pct ▼");
  assert.equal(headers(root)[1].getAttribute("aria-sort"), "descending");

  click(1);
  assert.deepEqual(names(), ["KXOSCARPIC-27-ART", "KXFRENCHPRES-27-EPHI", "KXOSCARACTO-27-ANT", "KXNOPE"]);
  assert.deepEqual(headers(root).map((th) => th.textContent), ["pair_id", "positive_pct", "n"]);

  click(2);                                                                                         // BigInt column, numerically
  assert.deepEqual(bodyRows(root).map((r) => r[2]), ["5", "26", "592", "1400"]);
  assert.deepEqual(sorts, [{ col: 1, dir: "asc" }, { col: 1, dir: "desc" }, null, { col: 2, dir: "asc" }]);
});

test("renderResults: the filter box narrows the rows and the count, keeps the sort, and clearing it brings the rows back", () => {
  const filters = [];
  const root = mount(sample(), { onFilter: (t) => filters.push(t) });
  const input = one(root, (n) => n.tagName === "INPUT");
  one(headers(root)[1], tag("BUTTON")).click();
  one(headers(root)[1], tag("BUTTON")).click();                                                    // descending

  input.value = "OSCAR";
  input.dispatch("input");
  assert.deepEqual(bodyRows(root).map((r) => r[0]), ["KXOSCARACTO-27-ANT", "KXOSCARPIC-27-ART"]);
  assert.match(root.textContent, /^2 of 4 rows/);
  input.value = "zzz";
  input.dispatch("input");
  assert.deepEqual(bodyRows(root), []);
  assert.match(all(root, (n) => n.className === "results-more")[0].textContent, /No rows match/);
  input.value = "";
  input.dispatch("input");
  assert.equal(bodyRows(root).length, 4);
  assert.match(root.textContent, /^4 rows/);
  assert.deepEqual(filters, ["OSCAR", "zzz", ""]);
});

test("renderResults: typing waits for a pause before filtering, and only the last text is applied", async () => {
  const filters = [];
  const root = mount(sample(), { debounceMs: 20, onFilter: (t) => filters.push(t) });
  const input = one(root, (n) => n.tagName === "INPUT");
  for (const text of ["o", "os", "oscar"]) { input.value = text; input.dispatch("input"); }
  assert.equal(bodyRows(root).length, 4);                                                          // nothing yet
  await new Promise((resolve) => setTimeout(resolve, 60));
  assert.deepEqual(filters, ["oscar"]);
  assert.equal(bodyRows(root).length, 2);
});

test("renderResults: long text keeps all of itself in the cell's title", () => {
  const long = "Will the person named in this long question win the election in 2027?";
  const root = mount({ columns: ["q"], types: ["Utf8"], rows: [[long], ["short"]], engine: "browser", ms: 1, scannedBytes: null });
  const [first, second] = one(root, tag("TBODY")).children.map((tr) => tr.children[0]);
  assert.equal(first.title, long);
  assert.equal(second.title, "");
});

test("renderResults: a result with no rows says so", () => {
  const root = mount({ columns: ["a"], types: ["Int32"], rows: [], engine: "browser", ms: 5, scannedBytes: null });
  assert.match(root.textContent, /^0 rows/);
  assert.deepEqual(bodyRows(root), []);
  assert.match(all(root, (n) => n.className === "results-more")[0].textContent, /No rows/);
});

test("renderResults: pages of 1,000 rows, and Show more adds the next page", () => {
  assert.equal(PAGE_SIZE, 1000);
  const rows = Array.from({ length: 2500 }, (_, i) => [`id${i}`, i]);
  const root = mount({ columns: ["id", "i"], types: ["Utf8", "Int32"], rows, engine: "browser", ms: 1, scannedBytes: null });
  const more = all(root, (n) => n.className === "results-more")[0];
  assert.match(root.textContent, /^2,500 rows/);
  assert.equal(bodyRows(root).length, 1000);
  assert.match(more.textContent, /1,000 of 2,500 rows shown/);

  buttonLabelled(root, "Show more").click();
  assert.equal(bodyRows(root).length, 2000);
  assert.deepEqual(bodyRows(root)[1999], ["id1999", "1999"]);
  assert.match(more.textContent, /2,000 of 2,500 rows shown/);

  buttonLabelled(root, "Show more").click();
  assert.equal(bodyRows(root).length, 2500);
  assert.deepEqual(bodyRows(root)[2499], ["id2499", "2499"]);
  assert.equal(buttonLabelled(root, "Show more"), undefined);

  one(headers(root)[1], tag("BUTTON")).click();                                                    // a new sort starts from the first page
  one(headers(root)[1], tag("BUTTON")).click();
  assert.equal(bodyRows(root).length, 1000);
  assert.deepEqual(bodyRows(root)[0], ["id2499", "2499"]);
  assert.ok(buttonLabelled(root, "Show more"));
});

// URL.createObjectURL keeps the downloads; the anchor's click is a no-op in the fake DOM.
async function withDownloads(run) {
  const made = [];
  const create = URL.createObjectURL, revoke = URL.revokeObjectURL;
  URL.createObjectURL = (blob) => { made.push(blob); return `blob:test/${made.length}`; };
  URL.revokeObjectURL = () => {};
  try { await run(made); } finally { URL.createObjectURL = create; URL.revokeObjectURL = revoke; }
}

test("renderResults: CSV downloads every row that matches the filter, in the sort order, not just the page on screen", async () => {
  const rows = Array.from({ length: 1500 }, (_, i) => [`id${i}`, i % 3 === 0 ? `, ${i}` : String(i)]);
  const root = mount({ columns: ["id", "v"], types: ["Utf8", "Utf8"], rows, engine: "browser", ms: 1, scannedBytes: null });
  one(root, (n) => n.tagName === "INPUT").value = "id14";
  one(root, (n) => n.tagName === "INPUT").dispatch("input");
  one(headers(root)[0], tag("BUTTON")).click();
  one(headers(root)[0], tag("BUTTON")).click();                                                    // id descending
  await withDownloads(async (made) => {
    buttonLabelled(root, "CSV").click();
    await flush();
    assert.equal(made.length, 1);
    assert.equal(made[0].type, "text/csv;charset=utf-8");
    const bytes = new Uint8Array(await made[0].arrayBuffer());                                    // (Blob.text() would drop the byte-order mark)
    assert.deepEqual([...bytes.subarray(0, 3)], [0xef, 0xbb, 0xbf]);                              // the mark Excel needs to read UTF-8
    const lines = new TextDecoder().decode(bytes.subarray(3)).split("\r\n");
    assert.equal(lines[0], "id,v");
    assert.equal(lines.length, 1 + 111 + 1);                                                       // id14, id140-id149, id1400-id1499: 111 rows, and the last break
    assert.deepEqual(lines.slice(1, 4), ["id1499,1499", "id1498,1498", 'id1497,", 1497"']);                // the comma in a value is quoted
    assert.equal(lines.at(-2), "id14,14");
  });
});

test("renderResults: Excel builds the file with SheetJS and downloads it; a failure is shown and the button works again", async () => {
  const { XLSX } = fakeSheetJs();
  let fail = false;
  const load = async () => { if (fail) throw new Error("network down"); return XLSX; };
  const root = mount(sample(), { load });
  await withDownloads(async (made) => {
    const excel = buttonLabelled(root, "Excel");
    excel.click();
    assert.equal(excel.disabled, true);                                                            // while it is being made
    await flush();
    assert.equal(excel.disabled, false);
    assert.equal(made.length, 1);
    assert.equal(made[0].type, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet");

    fail = true;
    excel.click();
    await flush();
    assert.equal(made.length, 1);
    assert.equal(excel.disabled, false);
    const failure = one(root, (n) => n.className === "bad");
    assert.equal(failure.textContent, "The Excel file could not be made (the Excel library did not load); the CSV download still works.");
    assert.equal(failure.title, "network down");                                                    // the technical message, for whoever looks

    fail = false;
    excel.click();
    await flush();
    assert.equal(made.length, 2);
    assert.equal(failure.textContent, "");                                                         // the message goes with the next try
    assert.equal(failure.title, "");
  });
});

test("renderResults: a result too long for Excel says so, as it is, and an unexpected failure is a plain sentence too", async () => {
  const rows = Array.from({ length: 1_048_576 }, () => [1]);
  const root = mount({ columns: ["a"], types: ["Int32"], rows, engine: "browser", ms: 1, scannedBytes: null });
  const failure = one(root, (n) => n.className === "bad");
  buttonLabelled(root, "Excel").click();
  await flush();
  assert.match(failure.textContent, /^Excel holds at most 1,048,575 rows, this result has 1,048,576: use CSV$/);

  const { XLSX } = fakeSheetJs();
  XLSX.write = () => { throw new TypeError("x.write is not a function"); };
  const small = mount(sample(), { load: async () => XLSX });
  const smallFailure = one(small, (n) => n.className === "bad");
  buttonLabelled(small, "Excel").click();
  await flush();
  assert.equal(smallFailure.textContent, "The Excel file could not be made.");
  assert.equal(smallFailure.title, "x.write is not a function");
});

test("renderResults: drawing again replaces what was in the container", () => {
  const doc = fakeDocument();
  const container = new FakeElement("div", doc);
  renderResults(container, sample(), { debounceMs: 0 });
  renderResults(container, { ...sample(), rows: [["only", 1, 1n]] }, { debounceMs: 0 });
  assert.equal(container.children.length, 1);
  assert.deepEqual(bodyRows(container), [["only", "1", "1"]]);
});

// ---- a result cut at the row cap, and one too large to read (I1) ------------------------------------------------------------

test("rowCountText of a capped result: the first rows of how many (or of more than that, when not known)", () => {
  assert.equal(rowCountText(200000, 200000, { total: 1234567 }), "first 200,000 of 1,234,567 rows");
  assert.equal(rowCountText(200000, 200000, { total: null }), "first 200,000 of more than 200,000 rows");
  assert.equal(rowCountText(12, 200000, { total: 1234567 }), "12 of the first 200,000 of 1,234,567 rows");
  assert.equal(rowCountText(12, 200000, { total: null }), "12 of the first 200,000 of more than 200,000 rows");
  assert.equal(rowCountText(57, 57, null), "57 rows");
  assert.equal(cappedDownloadText(200000), "downloads hold the 200,000 rows loaded");
  assert.equal(tooLargeText(312_400_000, 50_000_000), "This result is 312 MB of CSV, more than the page reads (50.0 MB), so it is not shown here: download it instead.");
  assert.equal(tooLargeText(null, 50_000_000), "This result is more than the page reads (50.0 MB), so it is not shown here: download it instead.");
});

const cappedSample = (extra = {}) => ({ columns: ["n"], types: ["text"], rows: [["1"], ["2"], ["3"]], engine: "athena", ms: 2000, scannedBytes: 0,
                                         capped: { total: 450000 }, download: { url: "/athena-results/abc.csv", bytes: 9_000_000 }, ...extra });
const byCheck = (root, name) => all(root, (n) => n.attributes["data-check"] === name);

test("renderResults: a capped result says 'first N of M rows', the downloads say they hold the rows loaded, and Athena's file is a link", async () => {
  const root = mount(cappedSample());
  assert.equal(byCheck(root, "results-count")[0].textContent, "first 3 of 450,000 rows");
  assert.equal(byCheck(root, "results-capped")[0].textContent, "downloads hold the 3 rows loaded");
  for (const label of ["CSV", "Excel"]) assert.equal(buttonLabelled(root, label).title, "Downloads hold the 3 rows loaded, not the whole result");
  const [link] = byCheck(root, "results-file");
  assert.equal(link.tagName, "A");
  assert.deepEqual([link.href, link.download, link.textContent], ["/athena-results/abc.csv", "results.csv", "full CSV"]);
  one(root, (n) => n.tagName === "INPUT").value = "2";
  one(root, (n) => n.tagName === "INPUT").dispatch("input");
  assert.equal(byCheck(root, "results-count")[0].textContent, "1 of the first 3 of 450,000 rows");
  await withDownloads(async (made) => {                                                              // the CSV holds what is loaded (and filtered)
    one(root, (n) => n.tagName === "INPUT").value = "";
    one(root, (n) => n.tagName === "INPUT").dispatch("input");
    buttonLabelled(root, "CSV").click();
    await flush();
    const lines = new TextDecoder().decode(new Uint8Array(await made[0].arrayBuffer()).subarray(3)).split("\r\n");
    assert.deepEqual(lines, ["n", "1", "2", "3", ""]);
  });
  // the browser's cap: how many more is not known, and there is no file to offer
  const browser = mount(cappedSample({ engine: "browser", capped: { total: null }, download: null }));
  assert.equal(byCheck(browser, "results-count")[0].textContent, "first 3 of more than 3 rows");
  assert.equal(byCheck(browser, "results-file").length, 0);
  assert.equal(byCheck(browser, "results-capped").length, 1);
  // a whole result says nothing of the kind
  const whole = mount(sample());
  assert.equal(byCheck(whole, "results-capped").length, 0);
  assert.equal(buttonLabelled(whole, "CSV").title, "");
});

test("renderResults: a result too large to read is its size and a link to the file, with no table", () => {
  const root = mount({ columns: [], types: [], rows: [], engine: "athena", ms: 3000, scannedBytes: 2_000_000_000, capped: null, tooLarge: true,
                       download: { url: "/athena-results/abc.csv", bytes: 312_400_000 } });
  assert.equal(all(root, tag("TABLE")).length, 0);
  const [message] = byCheck(root, "results-too-large");
  assert.match(message.textContent, /^This result is 312 MB of CSV, more than the page reads \(50\.0 MB\), so it is not shown here: download it instead\. Download the CSV$/);
  const [link] = byCheck(root, "results-file");
  assert.deepEqual([link.href, link.download], ["/athena-results/abc.csv", "results.csv"]);
  assert.match(root.textContent, /3\.0 s on Athena · 2\.0 GB scanned/);
});

// ---- a link at the end of each row, and a starting sort (3.M) ---------------------------------------------------------------

const exploreAt = (row) => ({ text: "Explore ▸", href: `#explorer/${row[0]}` });
const links = (root) => byCheck(root, "row-link");

test("renderResults with rowLink: a last column with no header holds one link per row, as the function gave it", () => {
  const root = mount(sample(), { rowLink: exploreAt });
  assert.deepEqual(headers(root).map((th) => th.textContent), ["pair_id", "positive_pct", "n", ""]);          // no header text: a label for assistive technology
  assert.equal(headers(root)[3].getAttribute("aria-label"), "Links");
  assert.equal(headers(root)[3].getAttribute("scope"), "col");
  assert.equal(all(headers(root)[3], tag("BUTTON")).length, 0);                                                // nothing to sort by
  const trs = one(root, tag("TBODY")).children;
  assert.equal(trs.length, 4);
  for (const tr of trs) {
    assert.equal(tr.children.length, 4);
    assert.equal(all(tr, (n) => n.attributes["data-check"] === "row-link").length, 1);
  }
  assert.deepEqual(links(root).map((a) => [a.tagName, a.href, a.textContent]), [
    ["A", "#explorer/KXOSCARPIC-27-ART", "Explore ▸"], ["A", "#explorer/KXFRENCHPRES-27-EPHI", "Explore ▸"],
    ["A", "#explorer/KXOSCARACTO-27-ANT", "Explore ▸"], ["A", "#explorer/KXNOPE", "Explore ▸"]]);
  assert.deepEqual(trs[0].children.slice(0, 3).map((td) => td.textContent), ["KXOSCARPIC-27-ART", "84.3", "592"]);   // the data cells are as before
});

test("renderResults with rowLink: a row the function gives null for has an empty cell, and a table without rowLink has no extra column", () => {
  const root = mount(sample(), { rowLink: (row) => (row[2] > 100n ? exploreAt(row) : null) });
  assert.deepEqual(links(root).map((a) => a.href), ["#explorer/KXOSCARPIC-27-ART", "#explorer/KXFRENCHPRES-27-EPHI"]);
  assert.deepEqual(one(root, tag("TBODY")).children.map((tr) => tr.children.length), [4, 4, 4, 4]);             // the column is kept, so the cells line up
  assert.equal(one(root, tag("TBODY")).children[2].children[3].textContent, "");
  const plain = mount(sample());
  assert.equal(headers(plain).length, 3);
  assert.equal(links(plain).length, 0);
  assert.equal(headers(mount(sample(), { rowLink: null })).length, 3);                                         // null means no links, not an error
});

test("renderResults with rowLink: each link stays with its row through a sort, a filter and Show more", () => {
  const rows = Array.from({ length: 1500 }, (_, i) => [`id${i}`, i]);
  const root = mount({ columns: ["id", "i"], types: ["Utf8", "Int32"], rows, engine: "browser", ms: 1, scannedBytes: null }, { rowLink: exploreAt });
  const pairs = () => one(root, tag("TBODY")).children.map((tr) => [tr.children[0].textContent, tr.children[2].children[0].href]);
  const consistent = () => pairs().every(([id, href]) => href === `#explorer/${id}`);
  assert.equal(pairs().length, 1000);
  assert.ok(consistent());
  one(headers(root)[1], tag("BUTTON")).click();
  one(headers(root)[1], tag("BUTTON")).click();                                                                // i descending
  assert.deepEqual(pairs()[0], ["id1499", "#explorer/id1499"]);
  assert.ok(consistent());
  buttonLabelled(root, "Show more").click();
  assert.equal(pairs().length, 1500);
  assert.ok(consistent());
  one(root, (n) => n.tagName === "INPUT").value = "id14";
  one(root, (n) => n.tagName === "INPUT").dispatch("input");
  assert.equal(pairs().length, 111);
  assert.ok(consistent());
});

test("renderResults with rowLink: toCsv is unchanged, and the CSV and Excel downloads leave the link column out", async () => {
  assert.equal(toCsv(["a", "b"], [["x", 1]], ["Utf8", "Int32"]), "a,b\r\nx,1\r\n");
  const { XLSX, calls } = fakeSheetJs();
  const root = mount(sample(), { rowLink: exploreAt, load: async () => XLSX });
  await withDownloads(async (made) => {
    buttonLabelled(root, "CSV").click();
    await flush();
    const lines = new TextDecoder().decode(new Uint8Array(await made[0].arrayBuffer()).subarray(3)).split("\r\n");
    assert.deepEqual(lines, ["pair_id,positive_pct,n", "KXOSCARPIC-27-ART,84.3,592", "KXFRENCHPRES-27-EPHI,90.5,1400", "KXOSCARACTO-27-ANT,86.4,26", "KXNOPE,,5", ""]);
    buttonLabelled(root, "Excel").click();
    await flush();
    assert.equal(made.length, 2);
    const [header, ...body] = calls.writes[0].book.sheets[0].sheet.aoa;
    assert.deepEqual(header, ["pair_id", "positive_pct", "n"]);
    assert.ok(body.every((r) => r.length === 3));
  });
});

test("renderResults with sort: the table starts in that order, marked ▲ or ▼, and a click goes on from there", () => {
  const sorts = [];
  const root = mount(sample(), { sort: { col: 1, dir: "desc" }, onSort: (s) => sorts.push(s) });
  const names = () => bodyRows(root).map((r) => r[0]);
  assert.equal(bodyRows(root)[0][1], "90.5");                                                                  // the largest of column 1 first
  assert.deepEqual(names(), ["KXFRENCHPRES-27-EPHI", "KXOSCARACTO-27-ANT", "KXOSCARPIC-27-ART", "KXNOPE"]);     // the empty value last
  assert.deepEqual(headers(root).map((th) => th.textContent), ["pair_id", "positive_pct ▼", "n"]);
  assert.equal(headers(root)[1].getAttribute("aria-sort"), "descending");
  assert.deepEqual(sorts, []);                                                                                 // nothing was clicked

  one(headers(root)[1], tag("BUTTON")).click();                                                                // as after a click to descending: the next is none
  assert.deepEqual(names(), ["KXOSCARPIC-27-ART", "KXFRENCHPRES-27-EPHI", "KXOSCARACTO-27-ANT", "KXNOPE"]);     // the order of the result
  assert.deepEqual(headers(root).map((th) => th.textContent), ["pair_id", "positive_pct", "n"]);
  assert.equal(headers(root)[1].getAttribute("aria-sort"), null);
  one(headers(root)[1], tag("BUTTON")).click();
  assert.deepEqual(sorts, [null, { col: 1, dir: "asc" }]);

  const asc = mount(sample(), { sort: { col: 2, dir: "asc" }, onSort: (s) => sorts.push(s) });
  assert.deepEqual(bodyRows(asc).map((r) => r[2]), ["5", "26", "592", "1400"]);
  assert.equal(headers(asc)[2].textContent, "n ▲");
  assert.equal(headers(asc)[2].getAttribute("aria-sort"), "ascending");
  one(headers(asc)[2], tag("BUTTON")).click();
  assert.deepEqual(bodyRows(asc).map((r) => r[2]), ["1400", "592", "26", "5"]);
  assert.deepEqual(sorts.at(-1), { col: 2, dir: "desc" });
});

test("renderResults with sort: it holds under the filter and the downloads, and a sort that names no column of the result is ignored", async () => {
  const root = mount(sample(), { sort: { col: 1, dir: "desc" } });
  one(root, (n) => n.tagName === "INPUT").value = "OSCAR";
  one(root, (n) => n.tagName === "INPUT").dispatch("input");
  assert.deepEqual(bodyRows(root).map((r) => r[0]), ["KXOSCARACTO-27-ANT", "KXOSCARPIC-27-ART"]);
  await withDownloads(async (made) => {
    buttonLabelled(root, "CSV").click();
    await flush();
    const lines = new TextDecoder().decode(new Uint8Array(await made[0].arrayBuffer()).subarray(3)).split("\r\n");
    assert.deepEqual(lines.slice(1, 3), ["KXOSCARACTO-27-ANT,86.4,26", "KXOSCARPIC-27-ART,84.3,592"]);
  });
  for (const bad of [{ col: -1, dir: "asc" }, { col: 3, dir: "asc" }, { col: 0, dir: "sideways" }, { col: "x", dir: "asc" }, null]) {
    const same = mount(sample(), { sort: bad });
    assert.deepEqual(bodyRows(same).map((r) => r[0]), ["KXOSCARPIC-27-ART", "KXFRENCHPRES-27-EPHI", "KXOSCARACTO-27-ANT", "KXNOPE"], JSON.stringify(bad));
    assert.deepEqual(headers(same).map((th) => th.textContent), ["pair_id", "positive_pct", "n"], JSON.stringify(bad));
  }
});

// ---- the page's CSS covers the classes results.js uses ---------------------------------------------------------------------

test("results.js has no invisible character in it: the byte-order mark is written as an escape", () => {
  const source = fs.readFileSync(path.join(SITE, "js", "results.js"), "utf8");
  assert.ok(!source.includes("\ufeff"));
  assert.ok(source.includes('"\\ufeff"'));
});

test("every class results.js gives an element has a rule in index.html", () => {
  const html = fs.readFileSync(path.join(SITE, "index.html"), "utf8");
  const source = fs.readFileSync(path.join(SITE, "js", "results.js"), "utf8");
  const classes = new Set(["n", ...[...source.matchAll(/className: "([^"]+)"/g)].flatMap((m) => m[1].split(" "))]);
  assert.ok(classes.has("results-bar") && classes.has("results-more"), "the class pattern no longer finds results.js's classes");
  for (const cls of classes) assert.match(html, new RegExp(`\\.${cls}\\b`), `index.html has no rule for .${cls}`);
});
