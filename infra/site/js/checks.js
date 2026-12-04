// The checks under the SQL editor: what is wrong or worth knowing about the SQL being typed. Checks warn; they never
// block Run. Pure functions of the text, so they run in the browser and in node (infra/site/test/checks.test.mjs).
//
//   checkSql(sql, {tables, estimate, engine, rules, range, dataDates}) -> [{level: "ok" | "hint" | "warn", line: number | null, rule, message}]
//   extraStatement(sql)          {line} of a ; with more SQL after it (a second statement), or null
//   conditionDays(sql, {tables}) the literal days ('YYYY-MM-DD') of the date conditions on the large tables, sorted, each once
//
// "warn" is something that will not run (or not run as meant) on one of the engines, so it is shown as a problem; a
// "hint" is a condition the checks cannot decide ("if an argument here can be empty"), so it may be right SQL.
//
//   tables    the parsed library/tables.json (research/site_data/tables.json): which tables are large (a `date`
//             condition matters) and every table's column names. Its `tables` list is accepted too.
//   estimate  the download in bytes that the SQL's tables would take: a number, or a function of the table names the
//             SQL reads (an array of strings) that returns a number or {bytes, days}. Optional.
//   engine    "browser" or "athena": where the caller's engine choice says the SQL will run. Optional.
//   rules     the parsed library/lint_rules.json; by default what loadRules() fetched. The same file drives the
//             Python lint (research/library.py), so the page warns about what the lint rejects.
//   range     {from, to}: SQL mode's data range, the days of the large tables the browser reads. Optional.
//   dataDates [first, last] day with data: a range that reaches the first (or last) day leaves out nothing before (or
//             after) it. Optional.
//
// Rules, in the order of the results:
//   date_filter         a large table read without a `date` condition: warn; every one filtered: ok, with the size
//   date_range          (the browser only) a literal day of a date condition on a large table outside the data range:
//                       the browser reads only the range's days, so the result is empty or partial where Athena's is not
//   engine              where it will run and what the browser would download (ok)
//   athena_only_fails   DuckDB-only syntax (design 5.4 rule 1; QUALIFY and `::` are on the list) and a select-list name
//                       used in HAVING: your browser runs them, Athena does not
//   frame               a window frame that does not start at UNBOUNDED PRECEDING
//   nullif              a division whose denominator is neither a number nor wrapped in nullif(
//   semicolon           a ; with more SQL after it: your browser runs every statement and shows the last result, Athena
//                       refuses it. A ; that ends the SQL is fine on both; one anywhere else (in a comment or a text too) is
//                       refused by Athena's API only
//   greatest_least      (hint) an argument of greatest() / least() that is not wrapped in coalesce (Athena returns empty
//                       if any argument is empty, DuckDB skips it); the library leaves out the coalesce where an
//                       argument is never empty, so this can only be a hint
// Everything is looked for in the code only (without comments, the text of string literals blanked), as library.py
// does. The tables a query reads are the names after FROM and JOIN that tables.json knows, so a column called like a
// table (daily_quality.trades) is not one. The heuristics are meant for the SQL people type.

let loadedRules = null;

/** Fetch the lint rules the page serves next to the library and keep them for checkSql. */
export async function loadRules(fetchFn = globalThis.fetch, url = "library/lint_rules.json") {
  const response = await fetchFn(url);
  if (!response.ok) throw new Error(`could not load ${url} (${response.status})`);
  loadedRules = await response.json();
  return loadedRules;
}

/** Bytes as the page says them (decimal units, as the manifest sizes and the engine threshold are). */
export function formatBytes(bytes) {
  for (const [size, unit] of [[1e9, "GB"], [1e6, "MB"], [1e3, "KB"]]) {
    if (bytes >= size) {
      const value = bytes / size;
      return `${value < 10 ? value.toFixed(1) : Math.round(value)} ${unit}`;
    }
  }
  return `${Math.round(bytes)} bytes`;
}

// the SQL without comments (`--` to the end of the line: a line feed or a carriage return, where DuckDB and Athena end it;
// `/* ... */`, a quote or `--` inside a block comment means nothing, and one with no end runs to the end of the text) and
// with the text of every string literal blanked, all as spaces, so every index (and line) is the original's:
// library._code, which drops the `--` comments instead
function sqlCode(sql) {
  let out = "";
  let i = 0;
  const n = sql.length;
  const blank = (text) => text.replace(/[^\n]/g, " ");
  while (i < n) {
    if (sql[i] === "'") {
      let j = i + 1;
      while (j < n && !(sql[j] === "'" && sql[j + 1] !== "'")) j += sql[j] === "'" ? 2 : 1; // '' is a quote in the literal
      const literal = sql.slice(i, j + 1);
      out += literal.length >= 2 ? "'" + blank(literal.slice(1, -1)) + "'" : literal;
      i = j + 1;
    } else if (sql.startsWith("--", i)) {
      let j = i + 2;
      while (j < n && sql[j] !== "\n" && sql[j] !== "\r") j += 1;
      out += blank(sql.slice(i, j));
      i = j;
    } else if (sql.startsWith("/*", i)) {
      let j = sql.indexOf("*/", i + 2);
      j = j < 0 ? n : j + 2;
      out += blank(sql.slice(i, j));
      i = j;
    } else {
      out += sql[i];
      i += 1;
    }
  }
  return out;
}

// the parenthesised blocks of the code: owner[i] is the innermost block that holds character i (block 0 is the whole
// text), parent[b] its enclosing block (-1 for block 0), close[b] where it ends
function blocksOf(code) {
  const owner = new Int32Array(code.length);
  const parent = [-1];
  const close = [code.length];
  const open = [0];
  for (let i = 0; i < code.length; i++) {
    if (code[i] === "(") {
      owner[i] = open.at(-1);
      parent.push(open.at(-1));
      close.push(code.length);
      open.push(parent.length - 1);
    } else if (code[i] === ")") {
      if (open.length > 1) close[open.pop()] = i;
      owner[i] = open.at(-1);
    } else {
      owner[i] = open.at(-1);
    }
  }
  return { owner, parent, close };
}

const chainOf = (blocks, index) => {
  const chain = [];
  for (let b = blocks.owner[index]; b >= 0; b = blocks.parent[b]) chain.push(b);
  return chain;
};

const lineOf = (code, index) => {
  let line = 1;
  for (let i = code.indexOf("\n"); i >= 0 && i < index; i = code.indexOf("\n", i + 1)) line += 1;
  return line;
};

const global = (spec) => new RegExp(spec.pattern, spec.flags.includes("g") ? spec.flags : spec.flags + "g");
const warn = (line, rule, message) => ({ level: "warn", line, rule, message });
const hint = (line, rule, message) => ({ level: "hint", line, rule, message });
const ok = (rule, message) => ({ level: "ok", line: null, rule, message });
const list = (items) => (items.length < 2 ? items.join("") : `${items.slice(0, -1).join(", ")} and ${items.at(-1)}`);

// ---- date_filter -------------------------------------------------------------------------------------------------

// a condition on a date column: `date BETWEEN ...`, `date >= ...`, `date IN (...)`, with an optional qualifier; not a
// comparison with another table's column (a join on date reads every day just as well)
const DATE_CONDITION =
  /(?:\b([A-Za-z_]\w*)\s*\.\s*)?\bdate\s*(?:(?:NOT\s+)?(?:BETWEEN|IN|LIKE)\b|(?:>=|<=|<>|!=|=|>|<)(?![=<>])(?!\s*\w+\s*\.\s*\w))/gi;
// words that follow a table name without being its alias
const NOT_ALIASES = new Set(
  ("on using where join inner left right full cross natural outer group order limit union intersect except having " +
    "window qualify offset fetch lateral tablesample select").split(" "),
);

// the tables the SQL reads: a name after FROM or JOIN that tables.json knows, with the alias it is given
function readTables(code, byName) {
  const found = [];
  for (const m of code.matchAll(/\b(?:FROM|JOIN)\s+([A-Za-z_]\w*)/gi)) {
    const name = m[1].toLowerCase();
    if (!byName.has(name)) continue;
    const end = m.index + m[0].length;
    const nameIndex = end - m[1].length;
    const alias = /\s+(?:AS\s+)?([A-Za-z_]\w*)/iy;
    alias.lastIndex = end;
    const given = alias.exec(code)?.[1].toLowerCase();
    found.push({ name, index: nameIndex, alias: given && !NOT_ALIASES.has(given) ? given : null });
  }
  return found;
}

// the date conditions of the code: where each is, the block it is in, its qualifier and its operator
function dateConditions(code, blocks) {
  return [...code.matchAll(DATE_CONDITION)].map((m) => ({
    index: m.index,
    end: m.index + m[0].length,
    block: blocks.owner[m.index],
    qualifier: m[1]?.toLowerCase() ?? null,
    op: /between$/i.test(m[0]) ? "between" : /\bin$/i.test(m[0]) ? "in" : /like$/i.test(m[0]) ? "like" : "compare",
  }));
}

// whether a condition covers a table the SQL reads: it is in the block that reads the table or one around it, and is not
// qualified with another table's name or alias (a name that is not a table's, a subquery's say, could stand for any)
function coverage(blocks, read) {
  const names = new Set(read.flatMap((t) => [t.name, t.alias].filter(Boolean)));
  return (condition, table) =>
    chainOf(blocks, table.index).includes(condition.block) &&
    (condition.qualifier === null ||
      condition.qualifier === table.name ||
      condition.qualifier === table.alias ||
      !names.has(condition.qualifier));
}

// A literal day in the code, where the text of string literals is blanked: '          ' (ten characters), DATE before it or not;
// the day itself is read from the SQL at the same place.
const ONE_DAY = /\s*(?:DATE\s*)?'( {10})'/iyd;
const TWO_DAYS = /\s*(?:DATE\s*)?'( {10})'\s+AND\s+(?:DATE\s*)?'( {10})'/iyd;
const DAY = /^\d{4}-\d{2}-\d{2}$/;

// the literal days a date condition compares with, as [{day, index}]: the one after a comparison, the two of a BETWEEN, those of
// an IN (...) list (none for an IN (SELECT ...), a LIKE, or anything that is not a literal day)
function literalDays(sql, code, condition) {
  const at = (index) => ({ day: sql.slice(index, index + 10), index });
  if (condition.op === "like") return [];
  if (condition.op === "in") {
    const open = /\s*\(/y;
    open.lastIndex = condition.end;
    if (!open.exec(code)) return [];
    let close = open.lastIndex;
    for (let depth = 0; close < code.length; close++) {
      if (code[close] === "(") depth += 1;
      else if (code[close] === ")" && depth-- === 0) break;
    }
    const list = code.slice(open.lastIndex, close);
    if (/^\s*(?:select|with)\b/i.test(list)) return [];
    return [...list.matchAll(/'( {10})'/gd)].map((m) => at(open.lastIndex + m.indices[1][0])).filter((d) => DAY.test(d.day));
  }
  const pattern = condition.op === "between" ? TWO_DAYS : ONE_DAY;
  pattern.lastIndex = condition.end;
  const m = pattern.exec(code);
  if (!m) return [];
  return m.indices.slice(1).map(([start]) => at(start)).filter((d) => DAY.test(d.day));
}

// the literal days of the date conditions that cover a large table the SQL reads: [{day, index}]
function largeTableDays(sql, code, blocks, read, byName) {
  const large = read.filter((t) => byName.get(t.name).size === "large");
  const covers = coverage(blocks, read);
  return dateConditions(code, blocks)
    .filter((c) => large.some((t) => covers(c, t)))
    .flatMap((c) => literalDays(sql, code, c));
}

function dateFilter(code, blocks, read, byName, size) {
  const results = [];
  const large = read.filter((t) => byName.get(t.name).size === "large");
  if (large.length === 0) return results;
  const conditions = dateConditions(code, blocks);
  const covers = coverage(blocks, read);
  const filteredNames = [];
  const lacking = []; // the first mention of each table that has a mention without a condition
  for (const name of new Set(large.map((t) => t.name))) {
    const bare = large.find((t) => t.name === name && !conditions.some((c) => covers(c, t)));
    if (bare) lacking.push(bare);
    else filteredNames.push(name);
  }
  if (filteredNames.length > 0) {
    let text = `Date filter on ${list(filteredNames)}`;
    if (size && lacking.length === 0) {
      text += ` · reads about ${formatBytes(size.bytes)}${size.days ? ` (${size.days} day${size.days === 1 ? "" : "s"})` : ""}`;
    }
    results.push(ok("date_filter", text));
  }
  for (const table of lacking) {
    results.push(
      warn(
        lineOf(code, table.index),
        "date_filter",
        `${table.name} has no date condition: on Athena it reads every day, and in your browser every day in the data ` +
          "range. Add date BETWEEN 'YYYY-MM-DD' AND 'YYYY-MM-DD'.",
      ),
    );
  }
  return results;
}

// ---- date_range --------------------------------------------------------------------------------------------------

// In the browser the views of the large tables hold only the data range's days, so a condition on another day finds nothing
// there (and a range that straddles the data range finds part): Athena, reading every day, gives another answer. A day before
// the range is outside it only when the range does not start at the first day with data (nothing is left out before that),
// and the same after it.
function dateRange(sql, code, blocks, read, byName, engine, range, dataDates) {
  if (engine !== "browser" || !range?.from || !range?.to || range.from > range.to) return [];
  const [first, last] = dataDates ?? [];
  const outside = (day) => (day < range.from && !(first && range.from <= first)) || (day > range.to && !(last && range.to >= last));
  const byLine = new Map();
  for (const { day, index } of largeTableDays(sql, code, blocks, read, byName)) {
    if (!outside(day)) continue;
    const line = lineOf(code, index);
    if (!byLine.has(line)) byLine.set(line, []);
    if (!byLine.get(line).includes(day)) byLine.get(line).push(day);
  }
  return [...byLine].sort((a, b) => a[0] - b[0]).map(([line, days]) =>
    warn(
      line,
      "date_range",
      `${days.length === 1 ? `This date (${days[0]}) is` : `These dates (${list(days)}) are`} outside the data range ` +
        `(${range.from} to ${range.to}): your browser reads only those days; widen the data range or run on Athena.`,
    ),
  );
}

// ---- engine ------------------------------------------------------------------------------------------------------

function estimateOf(estimate, names) {
  if (names.length === 0) return null;
  const value = typeof estimate === "function" ? estimate(names) : estimate;
  if (typeof value === "number") return { bytes: value };
  return value && typeof value.bytes === "number" ? value : null;
}

function engineLine(engine, size) {
  if (engine === "browser") return ok("engine", "Runs in your browser" + (size ? ` (downloads about ${formatBytes(size.bytes)})` : ""));
  if (engine === "athena") {
    return ok("engine", "Runs on Athena" + (size ? ` (your browser would download about ${formatBytes(size.bytes)})` : ""));
  }
  return null;
}

// ---- athena_only_fails -------------------------------------------------------------------------------------------

// where the select list's own names (`expr AS name`, not the AS of a CAST(x AS type) inside parentheses) are used in the
// HAVING of the same query, as {name, index}: DuckDB reads them there, Athena does not. A name that is also a column of
// a table the query reads is that column to Athena, and a name that is qualified (t.n) or called (n(...)) is not one.
const CLAUSE_ENDS = new Set(["order", "limit", "offset", "union", "intersect", "except", "window", "qualify", "fetch"]);
const CALL = /\s*\(/y;

function havingNames(code, blocks, words, knownColumns) {
  const found = [];
  words.forEach((having, k) => {
    if (having.w !== "having") return;
    const select = words.slice(0, k).findLast((w) => w.b === having.b && w.w === "select");
    if (!select) return;
    const from = words.find((w) => w.i > select.i && w.i < having.i && w.b === having.b && w.w === "from");
    const listEnd = from ? from.i : having.i;
    const aliases = new Set();
    words.forEach((as, j) => {
      const next = words[j + 1];
      if (as.w !== "as" || as.b !== having.b || as.i <= select.i || as.i >= listEnd || !next || next.b !== having.b) return;
      if (/^\s+$/.test(code.slice(as.i + 2, next.i)) && !knownColumns.has(next.w)) aliases.add(next.w);
    });
    if (aliases.size === 0) return;
    const clauseEnd = Math.min(
      blocks.close[having.b],
      words.find((w) => w.i > having.i && w.b === having.b && CLAUSE_ENDS.has(w.w))?.i ?? code.length,
    );
    for (const w of words) {
      if (w.i <= having.i || w.i >= clauseEnd || !aliases.has(w.w)) continue;
      CALL.lastIndex = w.i + w.w.length;
      if (code[w.i - 1] === "." || CALL.test(code)) continue;
      found.push({ name: code.slice(w.i, w.i + w.w.length), index: w.i });
    }
  });
  return found;
}

function athenaOnlyFails(code, rules, blocks, words, knownColumns, engine) {
  const found = [];
  for (const spec of rules.forbidden) {
    const lines = new Set();
    for (const m of code.matchAll(global(spec))) {
      const line = lineOf(code, m.index);
      if (lines.has(line)) continue;
      lines.add(line);
      found.push({ line, text: `Athena can't run ${spec.message}; your browser can.` });
    }
  }
  const seen = new Set();
  for (const { name, index } of havingNames(code, blocks, words, knownColumns)) {
    const line = lineOf(code, index);
    if (seen.has(`${name.toLowerCase()}:${line}`)) continue;
    seen.add(`${name.toLowerCase()}:${line}`);
    found.push({
      line,
      text: `Athena can't use the name ${name} in HAVING (your browser can); repeat the expression to run it on both.`,
    });
  }
  const suffix = engine === "athena" ? " This SQL is going to run on Athena, so it will fail." : "";
  return found.sort((a, b) => a.line - b.line).map(({ line, text }) => warn(line, "athena_only_fails", text + suffix));
}

// ---- frame and nullif --------------------------------------------------------------------------------------------

function frames(code, spec) {
  const lines = new Set();
  const results = [];
  for (const m of code.matchAll(global(spec))) {
    const line = lineOf(code, m.index);
    if (lines.has(line)) continue;
    lines.add(line);
    const start = (m[1] || m[2]).split(/\s+/).join(" ");
    results.push(warn(line, "frame", "Your SQL " + spec.message.replace("{start}", start)));
  }
  return results;
}

function divisions(code, spec) {
  const lines = new Set();
  const results = [];
  for (const m of code.matchAll(global(spec))) {
    const line = lineOf(code, m.index + m[0].indexOf("/"));
    if (lines.has(line)) continue;
    lines.add(line);
    results.push(warn(line, "nullif", "Your SQL " + spec.message));
  }
  return results;
}

// ---- semicolon ---------------------------------------------------------------------------------------------------

// What each engine does with a ; (DuckDB-WASM checked in headless Chromium, Athena from infra/api/query_api.py's start_query):
//   - DuckDB-WASM runs every statement of the text and the page shows the last one's result (it reads the result as a stream,
//     js/engines.js); it accepts a trailing ;, and one in a comment or a text means nothing to it;
//   - the Athena API strips whitespace and then every ; at the very end of the text, and refuses the SQL if any ; is left, whether it is
//     in the code, in a comment or in a text (it does not parse the SQL).
// One warning at most: for a ; with more SQL after it (on the line of the first such ;), else for a ; Athena refuses and the browser takes.
function semicolon(sql, code, engine) {
  const going = engine === "athena" ? " This SQL is going to run on Athena, so it will be refused." : "";
  const more = /;[\s;]*[^\s;]/.exec(code);
  if (more) {
    return [
      warn(
        lineOf(code, more.index),
        "semicolon",
        "A ; with more SQL after it: your browser runs every statement but shows only the last result, and Athena refuses it " +
          "(one statement only). Remove the ; and what follows it." +
          going,
      ),
    ];
  }
  const leading = sql.length - sql.trimStart().length;
  const left = sql.trim().replace(/;+$/, "").trim().indexOf(";"); // what query_api.py does: .strip().rstrip(";").strip(), then any ;
  if (left < 0) return [];
  return [
    warn(
      lineOf(sql, leading + left),
      "semicolon",
      "Athena refuses a ; anywhere but at the very end of the SQL, even inside a comment or a text (your browser accepts it): " +
        "remove it to run on both." +
        going,
    ),
  ];
}

// ---- greatest_least ----------------------------------------------------------------------------------------------

const NUMBER = /^[-+]?\s*(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:e[-+]?[0-9]+)?$/i;
const BLANK = /^\{\{\w+\}\}$/;

// the arguments of the call whose "(" is at `open`, as [start, end) ranges, or null when the call is not closed yet
function argumentsOf(code, open) {
  const ranges = [];
  let depth = 0;
  let start = open + 1;
  for (let i = open + 1; i < code.length; i++) {
    if (code[i] === "(") depth += 1;
    else if (code[i] === ")" && depth > 0) depth -= 1;
    else if (code[i] === ")") return [...ranges, [start, i]];
    else if (code[i] === "," && depth === 0) {
      ranges.push([start, i]);
      start = i + 1;
    }
  }
  return null;
}

// a whole argument that is one coalesce(...) call, a number or a {{blank}}: it cannot come out empty
function cannotBeEmpty(argument) {
  if (NUMBER.test(argument) || BLANK.test(argument)) return true;
  if (!/^coalesce\s*\(/i.test(argument)) return false;
  let depth = 0;
  for (let i = argument.indexOf("("); i < argument.length; i++) {
    if (argument[i] === "(") depth += 1;
    else if (argument[i] === ")" && --depth === 0) return i === argument.length - 1;
  }
  return false;
}

function greatestLeast(sql, code) {
  const results = [];
  const lines = new Set(); // one hint per line, for the first call on it (nested calls are shown once that is fixed)
  for (const m of code.matchAll(/\b(greatest|least)\s*\(/gi)) {
    const line = lineOf(code, m.index);
    const ranges = argumentsOf(code, m.index + m[0].length - 1);
    if (!ranges || lines.has(line)) continue;
    const bare = ranges.filter(([a, b]) => !cannotBeEmpty(code.slice(a, b).trim()));
    if (bare.length === 0) continue;
    const shown = bare.map(([a, b]) => {
      const text = sql.slice(a, b).trim().replace(/\s+/g, " ");
      return text.length > 40 ? text.slice(0, 40) + "..." : text;
    });
    const fn = m[1].toLowerCase();
    lines.add(line);
    results.push(
      hint(
        line,
        "greatest_least",
        `If an argument of ${fn}() can be empty (${list(shown)}): Athena returns empty where DuckDB skips it; ` +
          `wrap such arguments in coalesce(..., ${fn === "greatest" ? "-1e9" : "1e9"}), as the library does`,
      ),
    );
  }
  return results;
}

// ---- checkSql ----------------------------------------------------------------------------------------------------

const tableMap = (tables) => new Map((Array.isArray(tables) ? tables : tables.tables).map((t) => [t.name.toLowerCase(), t]));

/** {line} of the first ; that has more SQL after it (a second statement: in the code, not in a comment or a text), or null. Your
 *  browser would run every statement of such a text, EXPLAIN too. */
export function extraStatement(sql) {
  const code = sqlCode(sql);
  const more = /;[\s;]*[^\s;]/.exec(code);
  return more ? { line: lineOf(code, more.index) } : null;
}

/** The literal days ('YYYY-MM-DD') that the date conditions on the large tables the SQL reads compare with (one after `date =`,
 *  `>=` and the like, both of a BETWEEN, those of an IN list), sorted, each once. `tables` as for checkSql. */
export function conditionDays(sql, { tables }) {
  const code = sqlCode(sql);
  const byName = tableMap(tables);
  const blocks = blocksOf(code);
  return [...new Set(largeTableDays(sql, code, blocks, readTables(code, byName), byName).map((d) => d.day))].sort();
}

export function checkSql(sql, { tables, estimate, engine, rules = loadedRules, range, dataDates } = {}) {
  if (!rules) throw new Error("checkSql needs the lint rules: pass `rules` or await loadRules() first");
  if (!tables) throw new Error("checkSql needs `tables`, the parsed tables.json");
  const code = sqlCode(sql);
  if (code.trim() === "") return [];
  const byName = tableMap(tables);
  const blocks = blocksOf(code);
  const words = [...code.matchAll(/\b[A-Za-z_]\w*/g)].map((m) => ({ w: m[0].toLowerCase(), i: m.index, b: blocks.owner[m.index] }));
  const read = readTables(code, byName);
  const knownColumns = new Set(read.flatMap((t) => byName.get(t.name).columns.map((c) => c.name.toLowerCase())));
  const size = estimateOf(estimate, [...new Set(read.map((t) => t.name))]);
  return [
    ...dateFilter(code, blocks, read, byName, size),
    ...dateRange(sql, code, blocks, read, byName, engine, range, dataDates),
    ...[engineLine(engine, size)].filter(Boolean),
    ...athenaOnlyFails(code, rules, blocks, words, knownColumns, engine),
    ...frames(code, rules.moving_frame),
    ...divisions(code, rules.no_nullif),
    ...semicolon(sql, code, engine),
    ...greatestLeast(sql, code),
  ];
}
