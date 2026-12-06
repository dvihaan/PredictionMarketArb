// The results table of the page, one for guided mode and SQL mode: click a column to sort, a filter box, pages of 1,000 rows
// with "Show more", and CSV and Excel downloads of what the table holds (every row that matches the filter, in the sort order).
// A result the engine cut at its row cap (`capped`, js/engines.js MAX_ROWS) says so in the toolbar ("first 200,000 of N rows"), and
// so do the downloads, which hold the rows loaded; Athena's own file is offered as a link. A result too large to read at all
// (`tooLarge`) is that link and its size, with no table.
//
//     renderResults(container, result, {onSort, onFilter, rowLink, sort})    // result: the Result of js/engines.js
//
// `rowLink(row)` ({text, href} or null) adds a last column with no header and a link in each row that has one (the explorer's
// "Explore ▸" in Guided); the downloads leave it out. `sort` ({col, dir}) is the order the table starts in, as after a click.
//
// Everything before the last section ("the table on the page") is pure (no DOM), so Node tests it. A row is an array of values
// as the engine gave them (Arrow values in the browser, strings from the CSV on Athena); `types` are the Arrow type names
// ("Utf8", "Int64", "Decimal[18e+2]", "Date32<DAY>", ...) or "text" for every column of an Athena result.
//
// tests/test_infra.py runs the formatValue part (between its begin and end markers) in Node on its own, so keep that part free
// of `export` and of imports.

import { el } from "./dom.js";
import { MAX_CSV_BYTES } from "./engines.js";
import { SHEETJS } from "./versions.js";

// formatValue-begin (tested in tests/test_infra.py)
// Turns one DuckDB/Arrow value into display text, using the column's Arrow type name:
// dates arrive as epoch milliseconds, HUGEINT/DECIMAL as objects, BIGINT as BigInt, lists as Arrow rows.
function formatValue(v, type = "") {
  if (v === null || v === undefined) return "";
  if (/^Date/.test(type)) return new Date(Number(v)).toISOString().slice(0, 10);
  if (/^Timestamp/.test(type)) {
    let ms = Number(v);
    if (Math.abs(ms) > 1e17) ms /= 1e6; else if (Math.abs(ms) > 1e14) ms /= 1e3;   // ns or us -> ms
    return new Date(ms).toISOString().replace("T", " ").replace("Z", "");
  }
  if (typeof v === "bigint") return v.toString();
  if (/^Decimal/.test(type)) {
    // HUGEINT sums and DECIMALs arrive as Arrow DecimalBigNum objects. String(v) gives the unscaled digits;
    // toJSON() would give them wrapped in quote characters (checked against apache-arrow 17).
    const s = String(v), m = /^Decimal\[\d+e\+?(\d+)\]/.exec(type);
    const scale = m ? Number(m[1]) : 0;
    if (scale > 0 && /^-?\d+$/.test(s)) {
      const neg = s.startsWith("-"), digits = (neg ? s.slice(1) : s).padStart(scale + 1, "0");
      return (neg ? "-" : "") + digits.slice(0, -scale) + "." + digits.slice(-scale);
    }
    return s;
  }
  if (typeof v === "object") {
    const j = typeof v.toJSON === "function" ? v.toJSON() : v;
    if (typeof j === "string") return j.replace(/^"(.*)"$/, "$1");
    return JSON.stringify(j, (k, x) => typeof x === "bigint" ? x.toString() : x);
  }
  return String(v);
}
// formatValue-end

export { formatValue };

/** Rows shown at a time; "Show more" adds this many. */
export const PAGE_SIZE = 1000;

const NO_TYPES = [];

// ---- what a cell shows ---------------------------------------------------------------------------------------------------

const cellText = new WeakMap();                                        // row -> {types, cells}

/** The text of each cell of `row` as the table shows it. Made once per row: sorting text, filtering and the downloads all use it. */
function cellsOf(row, types) {
  let hit = cellText.get(row);
  if (hit?.types !== types) {
    hit = { types, cells: row.map((v, j) => formatValue(v, types[j])) };
    cellText.set(row, hit);
  }
  return hit.cells;
}

// ---- numbers -------------------------------------------------------------------------------------------------------------

const INTEGER = /^[+-]?\d+$/;
const NUMBER = /^[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?$/;

/** `text` as a number: a number, a BigInt for an integer a double cannot hold exactly, or null when it is not a number. "NaN",
 *  "Infinity" and "-Infinity" (how Athena writes them) are numbers too. */
export function parseNumber(text) {
  const s = text.trim();
  if (INTEGER.test(s)) {
    const n = Number(s);
    return Number.isSafeInteger(n) ? n : BigInt(s);
  }
  return NUMBER.test(s) || s === "NaN" || /^[+-]?Infinity$/.test(s) ? Number(s) : null;
}

/** A value of a number column as a number or BigInt (to compare with < and >), or null when it is not a number: an empty value,
 *  text that is not a number. (NaN is a number, but it has no place in an order: see `numberKey`.) */
function numberOf(v, type) {
  if (v === null || v === undefined) return null;
  if (/^Decimal/.test(type)) return parseNumber(formatValue(v, type));    // the scale is in the type, the value is its digits
  if (typeof v === "number" || typeof v === "bigint") return v;
  return typeof v === "string" ? parseNumber(v) : null;
}

/** What a number column sorts by: `numberOf`, but NaN, like an empty value, has none (null: last in both directions). */
function numberKey(v, type) {
  const n = numberOf(v, type);
  return typeof n === "number" && Number.isNaN(n) ? null : n;
}

/** A date or timestamp (epoch time in the browser) as a number or BigInt, or null. */
function timeOf(v) {
  if (v === null || v === undefined) return null;
  if (typeof v === "bigint") return v;
  const n = Number(v);
  return Number.isNaN(n) ? null : n;
}

const NUMBER_TYPE = /^(?:(?:Int|Uint|Float)\d|Decimal)/;               // not Interval
const TIME_TYPE = /^(?:Date|Timestamp)/;

/** How column `j` sorts: "number", "date" or "text". The Arrow type says; for "text" (every column of an Athena result) the
 *  values do: a column whose values are all numbers or empty is a number column. */
export function columnKind(rows, j, type = "") {
  if (NUMBER_TYPE.test(type)) return "number";
  if (TIME_TYPE.test(type)) return "date";
  if (type !== "text" && type !== "") return "text";
  let any = false;
  for (const row of rows) {
    const v = row[j];
    if (v === null || v === undefined || (typeof v === "string" && v.trim() === "")) continue;
    if (numberOf(v, type) === null) return "text";
    any = true;
  }
  return any ? "number" : "text";
}

// ---- sort and filter -----------------------------------------------------------------------------------------------------

const collator = new Intl.Collator("en", { sensitivity: "accent" });   // text sorts without regard to case, not to accents

const byNumber = (a, b) => (a < b ? -1 : a > b ? 1 : 0);                // a number against a BigInt works too

/** `rows` sorted by column `col` ("asc" or "desc"; anything else keeps the order) as a new array. Numbers sort as numbers (and
 *  Athena's text of numbers too), dates by time, anything else as text without regard to case. An empty value (and NaN) is
 *  last in both directions; rows with equal values keep their order. */
export function sortRows(rows, col, dir, types = NO_TYPES) {
  if (dir !== "asc" && dir !== "desc") return rows.slice();
  const kind = columnKind(rows, col, types[col]);
  const keyOf = kind === "number" ? (row) => numberKey(row[col], types[col])
    : kind === "date" ? (row) => timeOf(row[col])
    : (row) => { const text = cellsOf(row, types)[col]; return text.trim() === "" ? null : text; };
  const compare = kind === "text" ? collator.compare : byNumber;
  const sign = dir === "desc" ? -1 : 1;
  const keyed = rows.map((row) => ({ row, key: keyOf(row) }));
  keyed.sort((a, b) => (a.key === null ? (b.key === null ? 0 : 1) : b.key === null ? -1 : sign * compare(a.key, b.key)));
  return keyed.map((k) => k.row);
}

/** The rows where any cell, as the table shows it, contains `text` without regard to case. Empty text keeps every row (the
 *  same array). */
export function filterRows(rows, text, types = NO_TYPES) {
  const needle = String(text ?? "").trim().toLowerCase();
  if (needle === "") return rows;
  return rows.filter((row) => cellsOf(row, types).some((cell) => cell.toLowerCase().includes(needle)));
}

/** The sort after a click on column `col`: ascending, then descending, then none (the order of the result). */
export function nextSort(sort, col) {
  if (sort?.col !== col) return { col, dir: "asc" };
  return sort.dir === "asc" ? { col, dir: "desc" } : null;
}

// ---- downloads -----------------------------------------------------------------------------------------------------------

const FORMULA_START = /^[=+\-@\t\r]/;

/** One value of a CSV line. Excel and others run a cell that starts with = + - @ (or a tab or carriage return) as a formula, and
 *  market titles come from third parties: such a cell, unless it is a number (-12.5 stays), gets a leading ' (the spreadsheet
 *  then shows it as text). Quoted when it holds a comma, quote or line break. */
function csvCell(text) {
  if (FORMULA_START.test(text) && parseNumber(text) === null) text = "'" + text;
  return /[",\r\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
}

/** CSV (RFC 4180, lines end in CRLF) of the columns and rows as the table shows them. */
export function toCsv(columns, rows, types = NO_TYPES) {
  const lines = [columns.map(csvCell).join(",")];
  for (const row of rows) lines.push(cellsOf(row, types).map(csvCell).join(","));
  return lines.join("\r\n") + "\r\n";
}

export const SHEETJS_URL = `https://cdn.sheetjs.com/xlsx-${SHEETJS}/package/xlsx.mjs`;
const XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
const XLSX_MAX_ROWS = 1_048_576;                                       // a sheet's limit, header included

/** A download that cannot be made, with a message fit to show the user as it is; `cause` (if any) is the technical error. */
export class ExportError extends Error {}

let sheetjs = null;
/** SheetJS, loaded from its CDN on first use (a failed load can be tried again). */
function loadSheetJs() {
  sheetjs ??= import(SHEETJS_URL).catch((e) => { sheetjs = null; throw e; });
  return sheetjs;
}

const ZERO_PADDED = /^[+-]?0\d/;

/** What goes in a cell of the sheet: a number column's numbers as numbers, an empty value as a blank cell, anything else as text.
 *  So is what Excel would change as a number: an integer too long for a double (a token id), and digits with a leading zero
 *  (an identifier such as "007"). Athena's "10.00" and "1.0E-4" are numbers. */
function sheetCell(v, text, kind) {
  if (text === "") return null;
  if (kind !== "number") return text;
  if (typeof v === "number") return Number.isFinite(v) ? v : text;
  const n = ZERO_PADDED.test(text.trim()) ? null : parseNumber(text);
  return typeof n === "number" && Number.isFinite(n) ? n : text;
}

/** The .xlsx file (a Blob) of the columns and rows as the table shows them; number columns hold numbers. `load` gives SheetJS
 *  (a test passes a fake; the page loads the real one from its CDN on the first call). */
export async function toXlsx(columns, rows, types = NO_TYPES, { load = loadSheetJs } = {}) {
  if (rows.length + 1 > XLSX_MAX_ROWS) {
    throw new ExportError(`Excel holds at most ${(XLSX_MAX_ROWS - 1).toLocaleString("en-US")} rows, this result has ${rows.length.toLocaleString("en-US")}: use CSV`);
  }
  const kinds = columns.map((_, j) => columnKind(rows, j, types[j]));
  const sheetRows = rows.map((row) => cellsOf(row, types).map((text, j) => sheetCell(row[j], text, kinds[j])));
  let XLSX;
  try {
    XLSX = await load();
  } catch (e) {
    throw new ExportError("The Excel file could not be made (the Excel library did not load); the CSV download still works.", { cause: e });
  }
  const book = XLSX.utils.book_new();
  XLSX.utils.book_append_sheet(book, XLSX.utils.aoa_to_sheet([columns, ...sheetRows]), "Results");
  return new Blob([XLSX.write(book, { bookType: "xlsx", type: "array" })], { type: XLSX_TYPE });
}

// ---- texts of the toolbar ------------------------------------------------------------------------------------------------

const count = (n) => n.toLocaleString("en-US");

/** "57 rows", "1 row", or "12 of 57 rows" while a filter hides some. When the engine stopped at its cap (`capped`: {total}, the
 *  result's rows, null when not known) the loaded rows are the first of more: "first 200,000 of 1,234,567 rows", "first 200,000 of
 *  more than 200,000 rows", and with a filter "12 of the first 200,000 of 1,234,567 rows". */
export function rowCountText(shownRows, totalRows, capped = null) {
  if (capped) {
    const all = capped.total === null || capped.total === undefined ? `more than ${count(totalRows)}` : count(capped.total);
    const first = `first ${count(totalRows)} of ${all} rows`;
    return shownRows === totalRows ? first : `${count(shownRows)} of the ${first}`;
  }
  if (shownRows !== totalRows) return `${count(shownRows)} of ${count(totalRows)} rows`;
  return `${count(totalRows)} ${totalRows === 1 ? "row" : "rows"}`;
}

/** What the toolbar says of the downloads of a capped result: they hold the rows loaded, not the whole result. */
export function cappedDownloadText(loadedRows) {
  return `downloads hold the ${count(loadedRows)} rows loaded`;
}

/** What is shown for a result too large to read into the page (`tooLarge`, an Athena CSV over the limit): its size when known. */
export function tooLargeText(bytes, limitBytes) {
  const size = typeof bytes === "number" ? `is ${bytesText(bytes)} of CSV, ` : "is ";
  return `This result ${size}more than the page reads (${bytesText(limitBytes)}), so it is not shown here: download it instead.`;
}

function bytesText(n) {
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (n >= 1000 && i < units.length - 1) { n /= 1000; i++; }
  return `${i === 0 || n >= 100 ? Math.round(n) : n.toFixed(1)} ${units[i]}`;
}

/** How long the query took and where it ran: "0.9 s in your browser", "12.3 s on Athena · 1.2 GB scanned". */
export function timingText({ engine, ms, scannedBytes }) {
  const time = ms < 100 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(1)} s`;
  if (engine !== "athena") return `${time} in your browser`;
  return `${time} on Athena` + (scannedBytes === null || scannedBytes === undefined ? "" : ` · ${bytesText(scannedBytes)} scanned`);
}

// ---- the table on the page -----------------------------------------------------------------------------------------------

/** Hands `blob` to the browser as a download named `name`. */
function save(doc, blob, name) {
  const url = URL.createObjectURL(blob);
  const a = el(doc, "a", { href: url, download: name });
  a.click();
  const later = setTimeout(() => URL.revokeObjectURL(url), 10_000);
  later?.unref?.();                                                    // Node (the tests): do not keep the process waiting
}

/** Draws `result` in `container` (replacing what is there): a toolbar (row count, time and engine, filter box, CSV and Excel),
 *  the table with sortable headers (a click: ascending ▲, descending ▼, none) and "Show more" under each page of 1,000 rows.
 *  `onSort({col, dir})` (null when the sort is cleared) and `onFilter(text)` hear each change; `debounceMs` is the pause after
 *  typing before the filter is applied; `load` gives SheetJS for the Excel download (a test passes a fake).
 *  `rowLink(row)` gives {text, href} or null: with it the table has one more column, last, whose header has no text (a screen reader
 *  hears "Links") and which holds an <a data-check="row-link"> for each row that has a link. CSV and Excel do not hold it.
 *  `sort` ({col, dir}: a column of the result and "asc" or "desc", the values `nextSort` makes) is the order the table starts in,
 *  marked and continued by a click exactly as if the user had clicked to it; `onSort` is not told of it. Anything else is ignored. */
export function renderResults(container, result, { onSort, onFilter, debounceMs = 150, load, rowLink, sort: startSort } = {}) {
  const doc = container.ownerDocument;
  const { columns, rows } = result;
  const capped = result.capped ?? null;
  const fileLink = (text) => el(doc, "a", { href: result.download.url, download: "results" + result.download.url.slice(result.download.url.lastIndexOf(".")),
                                            "data-check": "results-file" }, text);
  if (result.tooLarge) {
    container.replaceChildren(el(doc, "div", { className: "results" },
      el(doc, "div", { className: "results-bar" }, el(doc, "span", { className: "muted" }, timingText(result))),
      el(doc, "p", { "data-check": "results-too-large" }, tooLargeText(result.download?.bytes ?? null, MAX_CSV_BYTES), " ",
         ...(result.download ? [fileLink("Download the CSV")] : []))));
    return;
  }
  const types = result.types ?? NO_TYPES;
  const kinds = columns.map((_, j) => columnKind(rows, j, types[j]));
  const align = (j) => (kinds[j] === "number" ? "n" : "");

  const startsSorted = Number.isInteger(startSort?.col) && startSort.col >= 0 && startSort.col < columns.length
    && (startSort.dir === "asc" || startSort.dir === "desc");
  let sort = startsSorted ? { col: startSort.col, dir: startSort.dir } : null;   // {col, dir} or null
  let filter = "";
  let filtered = rows;                                                 // the rows that match the filter
  let view = sort ? sortRows(rows, sort.col, sort.dir, types) : rows;  // ... in the sort order: what the table and the downloads hold
  let shownRows = 0;                                                   // how many of `view` are in the table

  const total = el(doc, "b", { "data-check": "results-count" });
  const input = el(doc, "input", { type: "search", placeholder: "Filter rows…" });
  input.setAttribute("aria-label", "Filter rows");
  const csv = el(doc, "button", {}, "CSV");
  const excel = el(doc, "button", {}, "Excel");
  const failure = el(doc, "span", { className: "bad" });
  const cappedNote = [];
  if (capped) {
    const note = cappedDownloadText(rows.length);
    csv.title = excel.title = `${note[0].toUpperCase()}${note.slice(1)}, not the whole result`;
    cappedNote.push(el(doc, "span", { className: "muted", "data-check": "results-capped" }, note),
                    ...(result.download ? [fileLink("full CSV")] : []));
  }
  const bar = el(doc, "div", { className: "results-bar" }, total, el(doc, "span", { className: "muted" }, "· " + timingText(result)),
                 el(doc, "span", { className: "grow" }), input, csv, excel, ...cappedNote, failure);

  const marks = columns.map(() => el(doc, "span"));
  const heads = columns.map((name, j) => {
    const button = el(doc, "button", {}, name, marks[j]);
    button.addEventListener("click", () => { sort = nextSort(sort, j); onSort?.(sort); resort(); });
    const th = el(doc, "th", { className: align(j) }, button);
    th.setAttribute("scope", "col");
    return th;
  });
  const tbody = el(doc, "tbody");
  const more = el(doc, "div", { className: "results-more" });
  const moreButton = el(doc, "button", { "data-check": "more" }, "Show more");
  const linkHead = [];                                                 // the last column of row links, outside `heads` (nothing to sort or mark)
  if (rowLink) {
    const th = el(doc, "th", {});
    th.setAttribute("scope", "col");
    th.setAttribute("aria-label", "Links");
    linkHead.push(th);
  }
  const wrap = el(doc, "div", { className: "tablewrap" }, el(doc, "table", {}, el(doc, "thead", {}, el(doc, "tr", {}, ...heads, ...linkHead)), tbody));

  const linkCell = (row) => {
    const link = rowLink(row);
    return el(doc, "td", {}, ...(link ? [el(doc, "a", { href: link.href, "data-check": "row-link" }, link.text)] : []));
  };
  const rowEl = (row) => el(doc, "tr", {}, ...cellsOf(row, types).map((text, j) =>
    el(doc, "td", { className: align(j), textContent: text, ...(text.length > 60 ? { title: text } : {}) })),    // long text is cut short by the CSS: its title has all of it
    ...(rowLink ? [linkCell(row)] : []));

  const drawMore = () => {
    if (view.length === 0) {
      more.replaceChildren(el(doc, "span", { className: "muted" }, rows.length === 0 ? "No rows." : "No rows match the filter."));
    } else if (shownRows >= view.length) {
      more.replaceChildren();
    } else {
      more.replaceChildren(moreButton, el(doc, "span", { className: "muted" }, `${count(shownRows)} of ${count(view.length)} rows shown`));
    }
  };

  const draw = () => {                                                 // all of it, from the first page
    shownRows = Math.min(PAGE_SIZE, view.length);
    tbody.replaceChildren(...view.slice(0, shownRows).map(rowEl));
    total.textContent = rowCountText(view.length, rows.length, capped);
    heads.forEach((th, j) => {
      const dir = sort?.col === j ? sort.dir : null;
      if (dir) th.setAttribute("aria-sort", dir === "asc" ? "ascending" : "descending");
      else th.removeAttribute("aria-sort");
      marks[j].textContent = dir === "asc" ? " ▲" : dir === "desc" ? " ▼" : "";
    });
    drawMore();
  };

  const resort = () => {
    view = sort ? sortRows(filtered, sort.col, sort.dir, types) : filtered;
    draw();
  };

  moreButton.addEventListener("click", () => {
    const from = shownRows;
    shownRows = Math.min(from + PAGE_SIZE, view.length);
    tbody.append(...view.slice(from, shownRows).map(rowEl));
    drawMore();
  });

  const applyFilter = () => {
    if (input.value === filter) return;
    filter = input.value;
    filtered = filterRows(rows, filter, types);
    onFilter?.(filter);
    resort();
  };
  let timer;
  input.addEventListener("input", () => {
    clearTimeout(timer);
    if (debounceMs > 0) timer = setTimeout(applyFilter, debounceMs);
    else applyFilter();
  });

  const download = (button, what, name, make) => button.addEventListener("click", async () => {
    failure.textContent = "";
    failure.title = "";
    button.disabled = true;
    try {
      save(doc, await make(), name);
    } catch (e) {
      const detail = e?.cause ?? (e instanceof ExportError ? null : e);                // the technical message goes in the title
      failure.textContent = e instanceof ExportError ? e.message : `The ${what} file could not be made.`;
      failure.title = detail ? String(detail.message ?? detail) : "";
    } finally {
      button.disabled = false;
    }
  });
  // The byte-order mark makes Excel read the CSV as UTF-8 (without it, "É" shows as two odd characters).
  download(csv, "CSV", "results.csv", () => new Blob(["\ufeff", toCsv(columns, view, types)], { type: "text/csv;charset=utf-8" }));
  download(excel, "Excel", "results.xlsx", () => toXlsx(columns, view, types, { load }));

  draw();
  container.replaceChildren(el(doc, "div", { className: "results" }, bar, wrap, more));
}
