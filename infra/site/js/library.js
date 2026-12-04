// The query library in the browser: a port of research/library.py (parse the header of a query file, fill its {{blanks}}).
// Same regexes, same checks, same messages, in the same order; research/fill_cases.json is run against both
// (tests/test_library.py and infra/site/test/library.test.mjs). Read research/library.py for the header grammar.
//
//     const { index, queries } = await loadLibrary((path) => fetch(path).then((r) => r.text()));
//     const sql = fill(queries.get("q01_gap_overview"), { from: "2026-11-25" }, ["2026-11-20", "2026-11-30"], pairs, families);
//
// Differences that cannot matter for the library's files: Python's str.strip() and \s count U+001C-U+001F and U+0085 as
// whitespace, JavaScript's count U+FEFF; and a number(lo, hi) bound of exactly seven significant digits ending in 5
// (1234565) is shown in the "outside lo to hi" message as 1.23457e+06 here, 1.23456e+06 in Python (round half up, not
// to even). A parse error is an Error (Python: ValueError); a FillError is a FillError.

export const META_KEYS = ["asks", "why", "row", "data", "caveats", "engines", "short", "group", "tests"];

// "s" lets "." match every character, as Python's "." does in a line (it never holds "\n"); JavaScript's does not match "\r".
const TITLE = /^-- (Q[0-9A-Za-z]+\. .+)$/s;
const META_LINE = /^-- ([a-z]+):\s*(.*)$/s;
const CONTINUATION = /^--  +(.*)$/s;
const PARAM_LINE = /^-- param ([A-Za-z_][A-Za-z0-9_]*):\s*(.*)$/s;
const DEFAULT = /^default:\s*(.*)$/s;
const NUMBER_TYPE = /^number\(\s*([^,()]+?)\s*,\s*([^,()]+?)\s*\)$/;
const CHOICE_TYPE = /^choice\((.*)\)$/s;
const LAST_DEFAULT = /^last(?:\s*-\s*([0-9]+))?$/;
const DATE_VALUE = /^[0-9]{4}-[0-9]{2}-[0-9]{2}$/;
const NUMBER_VALUE = /^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)$/;
const BLANK = /\{\{([A-Za-z_][A-Za-z0-9_]*)\}\}/g;

/** A filter value that cannot be used; the message names the filter by its label. */
export class FillError extends Error {
  constructor(message) {
    super(message);
    this.name = "FillError";
  }
}

// ---- Python's text of things ---------------------------------------------------------------------------------------

const NOT_PRINTABLE = /[\p{Cc}\p{Cf}\p{Cs}\p{Co}\p{Cn}\p{Zl}\p{Zp}\p{Zs}]/u;
const ESCAPES = { "\\": "\\\\", "\n": "\\n", "\r": "\\r", "\t": "\\t" };

/** Python's repr() of a string: 'abc', "it's", with the escapes Python writes. */
function pyRepr(s) {
  const quote = s.includes("'") && !s.includes('"') ? '"' : "'";
  let out = quote;
  for (const ch of s) {
    const code = ch.codePointAt(0);
    const escape = (letter, width) => "\\" + letter + code.toString(16).padStart(width, "0");
    if (ch === quote) out += "\\" + ch;
    else if (ch in ESCAPES) out += ESCAPES[ch];
    else if (code < 0x20 || code === 0x7f) out += escape("x", 2);
    else if (code < 0x7f || !NOT_PRINTABLE.test(ch)) out += ch;
    else out += code <= 0xff ? escape("x", 2) : code <= 0xffff ? escape("u", 4) : escape("U", 8);
  }
  return out + quote;
}

/** Python's repr() of a float, without ".0" for a whole number: "5e-05", "0.5", "3", "1e+16" (see the notes on `fill`). */
export function pyNumber(x) {
  if (!Number.isFinite(x)) return Number.isNaN(x) ? "nan" : x < 0 ? "-inf" : "inf";
  const [mantissa, exponent] = x.toExponential().split("e");     // the shortest digits that read back as x: "-1.2345e+2"
  const e = Number(exponent);
  const sign = mantissa.startsWith("-") ? "-" : "";
  const digits = mantissa.replace("-", "").replace(".", "");
  if (e < -4 || e >= 16) {                                       // Python's repr switches to an exponent outside 1e-4 <= |x| < 1e16
    return `${sign}${digits[0]}${digits.length > 1 ? "." + digits.slice(1) : ""}e${e < 0 ? "-" : "+"}${String(Math.abs(e)).padStart(2, "0")}`;
  }
  if (e < 0) return `${sign}0.${"0".repeat(-e - 1)}${digits}`;
  if (digits.length <= e + 1) return sign + digits + "0".repeat(e + 1 - digits.length);
  return `${sign}${digits.slice(0, e + 1)}.${digits.slice(e + 1)}`;
}

/** Python's "%g": six significant digits without trailing zeros, an exponent below 1e-4 and from 1e6. */
function pyG(x) {
  if (!Number.isFinite(x)) return pyNumber(x);
  const [mantissa, exponent] = x.toExponential(5).split("e");
  const e = Number(exponent);
  const trimmed = (text) => (text.includes(".") ? text.replace(/\.?0+$/, "") : text);
  if (e < -4 || e >= 6) return `${trimmed(mantissa)}e${e < 0 ? "-" : "+"}${String(Math.abs(e)).padStart(2, "0")}`;
  return trimmed(x.toFixed(5 - e));
}

const DIGITS = "[0-9]+(?:_[0-9]+)*";
const FLOAT = new RegExp(`^[+-]?(?:(?:${DIGITS})?\\.${DIGITS}|${DIGITS}\\.?)(?:[eE][+-]?${DIGITS})?$`);
const FLOAT_WORD = /^[+-]?(?:inf|infinity|nan)$/i;

/** Python's float(text): the number, or null where Python raises ValueError. */
function pyFloat(text) {
  const s = text.trim();
  if (FLOAT_WORD.test(s)) return /nan/i.test(s) ? NaN : s.startsWith("-") ? -Infinity : Infinity;
  return FLOAT.test(s) ? Number(s.replaceAll("_", "")) : null;
}

// ---- days ----------------------------------------------------------------------------------------------------------

/** The Date (UTC midnight) of a "YYYY-MM-DD" text that names a real day, else null. */
function toDay(value) {
  if (!DATE_VALUE.test(value)) return null;
  const [y, m, d] = value.split("-").map(Number);
  const day = new Date(0);
  day.setUTCFullYear(y, m - 1, d);                               // a day that does not exist rolls over, so it differs below
  return y >= 1 && day.getUTCFullYear() === y && day.getUTCMonth() === m - 1 && day.getUTCDate() === d ? day : null;
}

const pad = (n, width) => String(n).padStart(width, "0");

/** The day `days` before the "YYYY-MM-DD" text `value`, as such a text. */
function daysBefore(value, days) {
  const day = toDay(value);
  if (day === null) throw new Error(`Invalid isoformat string: ${pyRepr(value)}`);
  day.setUTCDate(day.getUTCDate() - days);
  if (!(day.getUTCFullYear() >= 1)) throw new Error("date value out of range");
  return `${pad(day.getUTCFullYear(), 4)}-${pad(day.getUTCMonth() + 1, 2)}-${pad(day.getUTCDate(), 2)}`;
}

// ---- parsing -------------------------------------------------------------------------------------------------------

function parseParam(name, spec, line) {
  const parts = spec.split("|").map((p) => p.trim());
  if (parts.length !== 3) throw new Error(`param ${name} needs '<type> | <label> | default: <value>': ${pyRepr(line)}`);
  const [kindText, label, defaultText] = parts;
  let m = DEFAULT.exec(defaultText);
  if (!m) throw new Error(`param ${name}: the third part must be 'default: <value>': ${pyRepr(line)}`);
  const param = { name, kind: kindText, label, default: m[1], choices: [], lo: null, hi: null };
  if (["date", "pair", "family", "text"].includes(kindText)) return param;
  m = NUMBER_TYPE.exec(kindText);
  if (m) {
    const lo = pyFloat(m[1]);
    const hi = pyFloat(m[2]);
    if (lo === null || hi === null) throw new Error(`param ${name}: number(lo, hi) needs two numbers: ${pyRepr(line)}`);
    return { ...param, kind: "number", lo, hi };
  }
  m = CHOICE_TYPE.exec(kindText);
  if (m) {
    const choices = m[1].split(",").map((c) => c.trim());
    if (!choices.every((c) => c !== "")) {
      throw new Error(`param ${name}: choice(...) needs a non-empty, comma-separated list: ${pyRepr(line)}`);
    }
    return { ...param, kind: "choice", choices };
  }
  throw new Error(`param ${name}: unknown type ${pyRepr(kindText)}`);
}

/** The file stem of `path` ("dir/q01_x.sql" is "q01_x"; Python's os.path.splitext(os.path.basename(path))[0]). */
function fileStem(path) {
  const base = path.slice(path.lastIndexOf("/") + 1);
  const dot = base.lastIndexOf(".");
  return dot > 0 && /[^.]/.test(base.slice(0, dot)) ? base.slice(0, dot) : base;
}

/** The Query {id, title, meta, params, body, path} in a file's text (its id is the file stem of `path`, "" without one). */
export function parse(text, path = "") {
  const lines = text.replaceAll("\r\n", "\n").split("\n");
  let m = TITLE.exec(lines[0].trimEnd());
  if (!m) throw new Error(`line 1 must be '-- Q<id>. <title>': ${pyRepr(lines[0])}`);
  const title = m[1];
  const meta = {};
  const params = [];
  let lastKey = null;
  let end = 1;
  while (end < lines.length && lines[end].startsWith("--")) {
    const line = lines[end].trimEnd();
    end += 1;
    m = PARAM_LINE.exec(line);
    if (m) {
      if (params.some((p) => p.name === m[1])) throw new Error(`param ${m[1]} is declared twice: ${pyRepr(line)}`);
      params.push(parseParam(m[1], m[2], line));
      lastKey = null;
      continue;
    }
    m = CONTINUATION.exec(line);
    if (m) {
      if (lastKey === null) throw new Error(`a continuation line must follow a '-- <key>: <value>' line: ${pyRepr(line)}`);
      meta[lastKey] = [meta[lastKey], m[1].trim()].filter((p) => p !== "").join(" ");
      continue;
    }
    m = META_LINE.exec(line);
    if (m && META_KEYS.includes(m[1])) {
      lastKey = m[1];
      meta[lastKey] = m[2].trim();
      continue;
    }
    throw new Error(`unrecognised header line (keys: ${META_KEYS.join(", ")}; param; continuation needs two spaces): ${pyRepr(line)}`);
  }
  const body = lines.slice(end);
  while (body.length && body[0].trim() === "") body.shift();
  while (body.length && body[body.length - 1].trim() === "") body.pop();
  return { id: path ? fileStem(path) : "", title, meta, params, body: body.join("\n"), path };
}

// ---- filling -------------------------------------------------------------------------------------------------------

/** Each param's default as a plain value, as {name: string}: "last" and "last - N" become dates, none earlier than
 *  `firstDate` (the first day with results); "" stays "" (no default). */
export function resolveDefaults(query, lastDate, firstDate = null) {
  const out = {};
  for (const p of query.params) {
    out[p.name] = p.default;
    const m = p.kind === "date" ? LAST_DEFAULT.exec(p.default) : null;
    if (m) {
      const day = daysBefore(lastDate, parseInt(m[1] ?? "0", 10));
      out[p.name] = firstDate === null || firstDate === undefined || day >= firstDate ? day : firstDate;
    }
  }
  return out;
}

const quote = (value) => "'" + value.replaceAll("'", "''") + "'";

/** The SQL text for one value, or a FillError. */
function render(p, value, dates, pairs, families) {
  if (p.kind === "date") {
    if (toDay(value) === null) throw new FillError(`${p.label}: ${value} is not a valid date (YYYY-MM-DD)`);
    if (!(dates[0] <= value && value <= dates[1])) {
      throw new FillError(`${p.label}: ${value} is outside the dates with results (${dates[0]} to ${dates[1]})`);
    }
    return quote(value);
  }
  if (p.kind === "number") {
    if (!NUMBER_VALUE.test(value)) throw new FillError(`${p.label}: ${pyRepr(value)} is not a number`);
    const x = Number(value);
    if (!(p.lo <= x && x <= p.hi)) throw new FillError(`${p.label}: ${value} is outside ${pyG(p.lo)} to ${pyG(p.hi)}`);
    return Number.isInteger(x) ? BigInt(x).toString() : pyNumber(x);   // Python: str(int(x)) if x.is_integer() else repr(x)
  }
  if (p.kind === "choice") {
    if (!p.choices.includes(value)) throw new FillError(`${p.label}: ${pyRepr(value)} is not one of ${p.choices.join(", ")}`);
    return quote(value);
  }
  if (p.kind === "pair" || p.kind === "family") {
    const known = p.kind === "pair" ? pairs : families;
    if (value === "all" && p.default === "") throw new FillError(`${p.label}: choose one ${p.kind}; 'all' is not allowed here`);
    if (value !== "all" && !known.has(value)) throw new FillError(`${p.label}: ${pyRepr(value)} is not 'all' or a known ${p.kind}`);
    return quote(value);
  }
  if (value.includes(";")) throw new FillError(`${p.label}: text cannot contain ';'`);
  return quote(value);
}

/** The query's body in pieces, [{text, param}]: `param` is the name of the blank a piece fills, null for the query's own
 *  text; the texts joined are `fill(...)`. Arguments as `fill`. */
export function fillSegments(query, values, dates, pairs = [], families = []) {
  const known = new Set(query.params.map((p) => p.name));
  for (const name of Object.keys(values).sort()) {
    if (!known.has(name)) throw new FillError(`${name} is not a filter of this query`);
  }
  const defaults = resolveDefaults(query, dates[1], dates[0]);
  const pairSet = new Set(pairs);
  const familySet = new Set(families);
  const rendered = new Map();
  const days = new Map();
  for (const p of query.params) {
    let value;
    if (Object.hasOwn(values, p.name)) value = String(values[p.name]);
    else if (defaults[p.name] !== "" || p.kind === "text") value = defaults[p.name];
    else throw new FillError(`${p.label}: a value is required`);
    rendered.set(p.name, render(p, value, dates, pairSet, familySet));
    if (p.kind === "date") days.set(p.name, [p, value]);
  }
  if (days.has("from") && days.has("to") && days.get("from")[1] > days.get("to")[1]) {
    const [from, to] = [days.get("from"), days.get("to")];
    throw new FillError(`${from[0].label}: ${from[1]} is after ${to[0].label} (${to[1]})`);
  }
  const segments = [];
  let at = 0;
  for (const m of query.body.matchAll(BLANK)) {
    if (!rendered.has(m[1])) throw new FillError(`{{${m[1]}}} in the query has no param in the header`);
    if (m.index > at) segments.push({ text: query.body.slice(at, m.index), param: null });
    segments.push({ text: rendered.get(m[1]), param: m[1] });
    at = m.index + m[0].length;
  }
  if (at < query.body.length) segments.push({ text: query.body.slice(at), param: null });
  return segments;
}

/** The query's body with every blank filled. `values` maps param names to values; a param left out takes its default
 *  ("last" = dates[1], never before dates[0]; a text param with an empty default is ''). `dates` is [first, last] day
 *  with results; `pairs` / `families` are the ids (arrays or Sets) the pair and family filters accept besides "all".
 *  A number is written as Python writes it: an integer when whole, else `pyNumber` (0.00005 is 5e-05). */
export function fill(query, values, dates, pairs = [], families = []) {
  return fillSegments(query, values, dates, pairs, families).map((s) => s.text).join("");
}

/** Reads library/index.json with `fetchText(path)` (a promise of the text of the file at `path`), then every file it
 *  lists; {index, queries: Map of id to Query} with the queries in the index's order. */
export async function loadLibrary(fetchText) {
  const index = JSON.parse(await fetchText("library/index.json"));
  const parsed = await Promise.all(index.queries.map(async (e) => parse(await fetchText("library/" + e.file), e.file)));
  return { index, queries: new Map(index.queries.map((e, i) => [e.id, parsed[i]])) };
}
