// The guidance of SQL mode: what a person who writes their own SQL needs to see beside the editor. The tables panel in the left slot
// (search, "Start from a question", building blocks, the tables with their descriptions, sizes and columns, click to insert), the
// checks under the editor, and the editor's autocomplete. All of it rules and files, no model: tables.json and lint_rules.json (the
// files research/site_data/ publishes next to the library) and the manifest.
//
//     await mountGuide(sqlMode, ctx)       js/app.js calls it each time SQL mode is mounted (SQL mode is mounted again at every switch of
//                                          the tabs); it never throws: a panel that could not be made says so in its place
//
// Checks warn; they never block Run. They are js/checks.js's `checkSql`, shown after the SQL, the data range or the engine changed
// (400 ms after a change of the SQL or the range, at once for the engine): the warnings and notes as lines, the hints (conditions the
// checks cannot decide) apart and shut.
//
// Building blocks are plain inserts: the vendored CodeMirror bundle (vendor/codemirror.js) does not export `snippet`, and it is not
// rebuilt for this. A block's `${from}` and `${to}` are the data range's days; its other `${field}` (Share of time's `${condition}`)
// is the name of the thing to replace, written out in the text. `blockText` keeps the fields, for an editor that has snippets.
//
// Everything before "the panels" is pure (no DOM), so Node tests it (infra/site/test/guide.test.mjs).

import { checkSql, formatBytes } from "./checks.js";
import { dataDays, estimateBytes, namedTables } from "./data.js";
import { el } from "./dom.js";
import { groupQueries, railLabel } from "./guided.js";
import { FillError, fill, resolveDefaults } from "./library.js";
import { rangeProblem } from "./sqlmode.js";

// ---- the autocomplete's items ------------------------------------------------------------------------------------------------

/** [{label, type, detail, info}] for CodeMirror's autocomplete, from the parsed tables.json: every table once (type "class", the
 *  detail "large table" or "small table", the info its description), then every column name once (type "property"; the detail its
 *  type and its tables, "bigint · books, trades, pair_quotes" or "string · 9 tables"; the info its description, or, where the tables
 *  describe it differently, each description after the tables it is for). A name that is a table and a column is both. */
export function completions(tablesJson) {
  const tables = tablesJson.tables;
  const items = tables.map((t) => ({ label: t.name, type: "class", detail: `${t.size} table`, info: t.description }));
  const uses = new Map();                                                    // column name -> [{table, type, description}]
  for (const t of tables) {
    for (const c of t.columns) {
      if (!uses.has(c.name)) uses.set(c.name, []);
      uses.get(c.name).push({ table: t.name, type: c.type, description: c.description });
    }
  }
  for (const [label, where] of uses) {
    const types = [...new Set(where.map((u) => u.type))].join(" / ");
    const names = where.map((u) => u.table);
    const described = new Map();                                             // description -> the tables it is for
    for (const u of where) described.set(u.description, [...(described.get(u.description) ?? []), u.table]);
    const info = described.size === 1
      ? [...described.keys()][0]
      : [...described].map(([description, of]) => `${of.join(", ")}: ${description}`).join("\n");
    items.push({ label, type: "property", detail: `${types} · ${names.length <= 3 ? names.join(", ") : `${names.length} tables`}`, info });
  }
  return items;
}

// ---- sizes ---------------------------------------------------------------------------------------------------------------------

/** The mean bytes per day of `table` over the manifest: all its files (a day's venues together) over the days that have any; 0 for a
 *  table with no file. A table is under its own name or under "results/<name>" (the tables the nightly job makes). */
export function sizePerDay(manifest, table) {
  const files = manifest.tables?.[table] ?? manifest.tables?.[`results/${table}`] ?? [];
  const dated = files.filter((f) => f.date !== undefined);
  const days = new Set(dated.map((f) => f.date));
  return days.size === 0 ? 0 : dated.reduce((sum, f) => sum + (f.bytes ?? 0), 0) / days.size;
}

/** What the tables list says of a table's size: "~3.1 MB a day", or "no data yet". */
export function sizeText(manifest, table) {
  const bytes = sizePerDay(manifest, table);
  return bytes > 0 ? `~${formatBytes(bytes)} a day` : "no data yet";
}

// ---- start from a question ---------------------------------------------------------------------------------------------------

/** What "Start from a question" does with a library `query`: {sql, range} where `sql` is the query filled with its defaults (js/library.js
 *  `fill`, the very text), and `range` {from, to} the days it reads (its From and To; null for a question with no days of its own); or
 *  {problem}, the message about the filter that needs a value (Q2's pair), with no SQL. `dates` is [first, last] day with results. */
export function startFromQuestion(query, { dates, pairs = [], families = [] }) {
  let sql;
  try {
    sql = fill(query, {}, dates, pairs, families);
  } catch (e) {
    if (e instanceof FillError) return { problem: e.message };
    throw e;
  }
  const isDay = (name) => query.params.some((p) => p.name === name && p.kind === "date");
  const days = resolveDefaults(query, dates[1], dates[0]);
  return { sql, range: isDay("from") && isDay("to") ? { from: days.from, to: days.to } : null };
}

/** The data range to use so SQL mode reads the days `days` ({from, to} or null): null when `current` already covers them (nothing to
 *  change), else the smallest range that covers both. */
export function rangeCovering(current, days) {
  if (!days) return null;
  if (current.from && current.to && current.from <= days.from && days.to <= current.to) return null;
  return { from: current.from && current.from < days.from ? current.from : days.from, to: current.to && current.to > days.to ? current.to : days.to };
}

// ---- the building blocks -------------------------------------------------------------------------------------------------------

/** The five building blocks, in the order of the mockup: `text` is the SQL, `note` says where it goes (it is also the tooltip). */
export const BLOCKS = [
  { label: "Date filter", text: "date BETWEEN '${from}' AND '${to}'",         // `date` is text (yyyy-mm-dd): compared with DATE '...' it is a type error
    note: "A condition on the day, for the data range's days: put it after WHERE (a large table needs one)." },
  { label: "Read-close pairs only", text: "pair_id IN (SELECT pair_id FROM pairs WHERE rule_status = 'read-close')",
    note: "Only the pairs whose resolution rules were read and judged close to equivalent: a condition, after WHERE or AND." },
  { label: "Pair names", text: "LEFT JOIN (SELECT pair_id, max(kalshi_question) AS kalshi_question FROM pairs GROUP BY pair_id) n USING (pair_id)",
    note: "Adds the Kalshi question beside each pair: put it after the table in FROM, then select n.kalshi_question." },
  { label: "Per-minute buckets",
    text: "date || ' ' || lpad(CAST(CAST(floor((ts_ms % 86400000) / 3600000.0) AS INTEGER) AS VARCHAR), 2, '0') || ':' || " +
          "lpad(CAST(CAST(floor((ts_ms % 3600000) / 60000.0) AS INTEGER) AS VARCHAR), 2, '0') AS minute_utc",
    note: "The UTC minute a row starts in, as text like 2026-11-25 14:07 (Q2's): for SELECT; group by it with GROUP BY 1." },
  { label: "Share of time", text: "100.0 * sum(CASE WHEN ${condition} THEN dur_ms ELSE 0 END) / nullif(sum(dur_ms), 0)",
    note: "The percent of the time a condition held, from dur_ms: replace condition with your own test, for example covered AND NOT suspect." },
];

const DAY_BLANK = "YYYY-MM-DD";

/** The text of `block` with the data range's days (`range`, {from, to}) where it says `${from}` and `${to}`; a range with no day yet
 *  gives YYYY-MM-DD. Its other `${field}`s are left, for an editor with snippets. */
export function blockText(block, { from, to }) {
  return block.text.replaceAll("${from}", from || DAY_BLANK).replaceAll("${to}", to || DAY_BLANK);
}

/** `blockText` for an editor without snippets: each `${field}` is its own name, which the person replaces. */
export function plainBlockText(block, range) {
  return blockText(block, range).replace(/\$\{(\w+)\}/g, "$1");
}

// ---- search ----------------------------------------------------------------------------------------------------------------------

// The tables as the mockup lists them: the ones the questions are asked of first, the raw record last; one not named here goes after.
const TABLE_ORDER = ["pair_quotes", "episodes", "maker_fills_live", "maker_fills_baseline", "pairs", "daily_quality", "trades", "books", "coverage"];

/** [{table, columns, open}] for the search box's `text`, in the order of the list: with no text every table and all its columns, shut;
 *  with text the tables with a column whose name or description has it (open, with those columns), then the ones whose own name or
 *  description has it (shut, with all their columns). Case does not matter. */
export function searchTables(tablesJson, text) {
  const wanted = text.trim().toLowerCase();
  const rank = (t) => (TABLE_ORDER.includes(t.name) ? TABLE_ORDER.indexOf(t.name) : TABLE_ORDER.length);
  const rows = [];
  for (const table of [...tablesJson.tables].sort((a, b) => rank(a) - rank(b))) {
    if (wanted === "") {
      rows.push({ table, columns: table.columns, open: false });
      continue;
    }
    const columns = table.columns.filter((c) => `${c.name} ${c.description}`.toLowerCase().includes(wanted));
    if (columns.length > 0) rows.push({ table, columns, open: true });
    else if (`${table.name} ${table.description}`.toLowerCase().includes(wanted)) rows.push({ table, columns: table.columns, open: false });
  }
  return rows;
}

// ---- the autocomplete source ---------------------------------------------------------------------------------------------------

/** True when the end of `sql` (the text before the cursor) is inside a string literal, a line comment (`--`) or a block comment. */
export function endsInText(sql) {
  let state = "code";
  for (let i = 0; i < sql.length; i++) {
    const c = sql[i];
    const next = sql[i + 1];
    if (state === "code") {
      if (c === "'") state = "string";
      else if (c === "-" && next === "-") { state = "line"; i += 1; }
      else if (c === "/" && next === "*") { state = "block"; i += 1; }
    } else if (state === "string") {
      if (c === "'") {
        if (next === "'") i += 1;                                  // '' is a quote in the text
        else state = "code";
      }
    } else if (state === "line") {
      if (c === "\n") state = "code";
    } else if (c === "*" && next === "/") {
      state = "code";
      i += 1;
    }
  }
  return state !== "code";
}

const WORD = /(?:[A-Za-z_]\w*\.)?(?:[A-Za-z_]\w*)?/;               // [qualifier.]word before the cursor, either may be empty
const FROM_ALIAS = /\b(?:FROM|JOIN)\s+([A-Za-z_]\w*)(?:\s+(?:AS\s+)?([A-Za-z_]\w*))?/gi;

/** The table `qualifier` stands for in `sql`: a table's own name, or the alias it is given after FROM or JOIN; null for any other (a
 *  subquery's alias, say). `names` is the set of table names. */
function tableOf(sql, qualifier, names) {
  const wanted = qualifier.toLowerCase();
  if (names.has(wanted)) return wanted;
  for (const m of sql.matchAll(FROM_ALIAS)) {
    if (names.has(m[1].toLowerCase()) && m[2]?.toLowerCase() === wanted) return m[1].toLowerCase();
  }
  return null;
}

/** A CodeMirror completion source (`js/editor.js` `setCompletionSource`) for the tables and columns of `tablesJson`, with their
 *  descriptions. After `alias.` or `table.` only the columns of that table (every column when the alias cannot be placed); otherwise
 *  the tables and columns, those of the tables the SQL already names first. Nothing in a string or a comment, for no word typed (unless
 *  asked for) or for a number. */
export function completionSource(tablesJson) {
  const items = completions(tablesJson);
  const columnItems = items.filter((i) => i.type === "property");
  const columnsOf = new Map(tablesJson.tables.map((t) => [t.name, new Set(t.columns.map((c) => c.name))]));
  const names = new Set(columnsOf.keys());
  return (context) => {
    const found = context.matchBefore(WORD);
    if (!found) return null;
    const sql = context.state.doc.toString();
    if (endsInText(sql.slice(0, context.pos))) return null;
    const dot = found.text.indexOf(".");
    const from = found.from + dot + 1;                           // after the dot, or the start of the word without one
    if (dot < 0 && found.to === from && !context.explicit) return null;
    if (dot >= 0) {
      const table = tableOf(sql, found.text.slice(0, dot), names);
      return { from, options: table ? columnItems.filter((i) => columnsOf.get(table).has(i.label)) : columnItems, validFor: /^\w*$/ };
    }
    const named = new Set(namedTables(sql).flatMap((t) => [...columnsOf.get(t)]));
    return { from, options: items.map((i) => (i.type === "property" && named.has(i.label) ? { ...i, boost: 5 } : i)), validFor: /^\w*$/ };
  };
}

// ---- the checks' display -----------------------------------------------------------------------------------------------------

/** What to show of `checkSql`'s issues: {lines, hints, hintsLabel}. `lines` [{level: "ok" | "warn", text}] are the notes and warnings in
 *  the order the checks gave them, "Line 9: ..." where an issue has a line; `hints` the texts of the hints, shown apart; `hintsLabel`
 *  "1 hint" or "3 hints" ("" with none). */
export function checkView(issues) {
  const text = (i) => (i.line === null || i.line === undefined ? "" : `Line ${i.line}: `) + i.message;
  const hints = issues.filter((i) => i.level === "hint").map(text);
  return {
    lines: issues.filter((i) => i.level !== "hint").map((i) => ({ level: i.level, text: text(i) })),
    hints,
    hintsLabel: hints.length === 0 ? "" : `${hints.length} hint${hints.length === 1 ? "" : "s"}`,
  };
}

/** `fn` made to run `ms` after the latest call of the result, with that call's arguments; a call within the wait starts it again.
 *  `result.cancel()` drops the call that is waiting. `timers` has setTimeout and clearTimeout (a test passes its own). */
export function debounce(fn, ms, timers = globalThis) {
  let handle = null;
  const wait = (...args) => {
    if (handle !== null) timers.clearTimeout(handle);
    handle = timers.setTimeout(() => {
      handle = null;
      fn(...args);
    }, ms);
  };
  wait.cancel = () => {
    if (handle !== null) timers.clearTimeout(handle);
    handle = null;
  };
  return wait;
}

// ---- the panels ---------------------------------------------------------------------------------------------------------------

export const CHECK_WAIT_MS = 400;

const loaded = new WeakMap();                                      // ctx -> the files, once (SQL mode is mounted again at every switch of the tabs)

/** {tables, rules}: the parsed library/tables.json and library/lint_rules.json; a rejected promise says which file and why. */
function loadGuideData(ctx) {
  if (!loaded.has(ctx)) {
    const get = async (name) => {
      const response = await (ctx.fetch ?? globalThis.fetch)(`/library/${name}`, { cache: "no-cache" });
      if (!response.ok) throw new Error(`${name}: HTTP ${response.status}`);
      return response.json();
    };
    const promise = Promise.all([get("tables.json"), get("lint_rules.json")]).then(([tables, rules]) => ({ tables, rules }));
    promise.catch(() => loaded.delete(ctx));                       // a failed load is tried again at the next mount
    loaded.set(ctx, promise);
  }
  return loaded.get(ctx);
}

/** Mounts the guidance into SQL mode's slots: the tables panel in "left", the checks in "below"; the completion source in the editor.
 *  Resolves to {left, below} (the two elements) once it is built; never rejects. */
export async function mountGuide(sqlMode, ctx) {
  const doc = globalThis.document;
  const left = el(doc, "div", { className: "guide", "data-check": "guide" }, el(doc, "p", { className: "muted" }, "Loading the tables…"));
  const below = el(doc, "div", { className: "gchecks", "aria-live": "polite", "data-check": "checks" });
  sqlMode.mountPanel("left", left);
  sqlMode.mountPanel("below", below);
  try {
    buildGuide({ doc, left, below, sqlMode, ctx, data: await loadGuideData(ctx) });
  } catch (e) {
    console.error(e);
    left.replaceChildren(el(doc, "p", { className: "bad" }, `The tables panel could not be made: ${e?.message ?? e}`));
  }
  return { left, below };
}

function buildGuide({ doc, left, below, sqlMode, ctx, data }) {
  const { tables: tablesJson, rules } = data;
  const label = (text) => el(doc, "h3", { className: "glab" }, text);
  const note = () => el(doc, "p", { className: "gnote muted", role: "status", hidden: true });
  const say = (box, ...parts) => {
    box.replaceChildren(...parts);
    box.hidden = parts.length === 0;
  };

  // search
  const search = el(doc, "input", { type: "search", placeholder: "Search tables and columns…", "aria-label": "Search tables and columns", "data-check": "guide-search" });

  // start from a question
  const start = el(doc, "select", { "aria-label": "Start from a question", "data-check": "guide-start" }, el(doc, "option", { value: "" }, "Choose a question…"));
  for (const { group, items } of groupQueries(ctx.library.index)) {
    start.append(el(doc, "optgroup", { label: group }, ...items.map((item) => el(doc, "option", { value: item.id }, railLabel(item)))));
  }
  const startNote = note();
  start.addEventListener("change", () => {
    const id = start.value;
    start.value = "";                                              // the same question can be chosen again
    const query = ctx.library.queries.get(id);
    if (!query) return;
    const name = railLabel({ title: query.title, short: query.meta.short });
    const got = startFromQuestion(query, { dates: ctx.dates, pairs: ctx.pairs, families: ctx.families });
    if (got.problem) {
      say(startNote, `${name} needs a value first (${got.problem}). Choose it in `, el(doc, "a", { href: `#guided/${id}` }, "Guided mode"), " and use Open in SQL mode.");
      return;
    }
    const replaced = sqlMode.getSql().trim() !== "";
    const covering = rangeCovering(sqlMode.dataRange(), got.range);
    if (covering) sqlMode.setDataRange(covering);                  // so SQL mode reads the days the question asks for
    sqlMode.setSql(got.sql);
    say(startNote, `${name} is in the editor${replaced ? ": what was there is one Undo away" : ""}.`);
  });

  // building blocks
  const blockNote = note();
  const blocks = el(doc, "div", { className: "gblocks", role: "group", "aria-label": "Building blocks" },
    ...BLOCKS.map((block) => {
      const button = el(doc, "button", { type: "button", title: block.note, "data-check": "guide-block", "data-block": block.label }, block.label);
      button.addEventListener("click", () => {
        sqlMode.insertAtCursor(plainBlockText(block, sqlMode.dataRange()));
        say(blockNote, block.note);
      });
      return button;
    }));

  sqlMode.onChange(() => {                                         // a note is about the change it follows: the next edit, typed or made, takes it away
    say(startNote);
    say(blockNote);
  });

  // the tables
  const open = new Set();                                          // the tables the person has opened (a search opens the ones it finds columns in)
  const list = el(doc, "div", { className: "gtables", "data-check": "guide-tables" });
  const columnNode = (column) => {
    const insert = el(doc, "button", { type: "button", className: "gname", title: `Insert ${column.name}`, "data-check": "guide-column", "data-column": column.name }, column.name);
    insert.addEventListener("click", () => sqlMode.insertAtCursor(column.name));
    return el(doc, "div", { className: "gcol" }, insert, el(doc, "span", { className: "gtype muted" }, ` ${column.type}`),
              el(doc, "p", { className: "gdesc muted", title: column.description }, column.description));
  };
  const tableNode = ({ table, columns, open: found }) => {
    const shown = found || open.has(table.name);
    const toggle = el(doc, "button", {
      type: "button", className: "gtoggle", disabled: found, title: shown ? "Hide the columns" : "Show the columns",
      "aria-expanded": String(shown), "aria-label": `Columns of ${table.name}`, "data-check": "guide-toggle", "data-table": table.name,
    }, shown ? "▾" : "▸");
    toggle.addEventListener("click", () => {
      if (open.has(table.name)) open.delete(table.name);
      else open.add(table.name);
      renderTables();
      list.querySelector(`[data-check="guide-toggle"][data-table="${table.name}"]`)?.focus();
    });
    const insert = el(doc, "button", { type: "button", className: "gname", title: `Insert ${table.name}`, "data-check": "guide-table", "data-table": table.name }, table.name);
    insert.addEventListener("click", () => sqlMode.insertAtCursor(table.name));
    const head = el(doc, "div", { className: "gthead" }, toggle, insert, el(doc, "span", { className: "gsize muted" }, sizeText(ctx.manifest, table.name)));
    if (table.size === "large") head.append(el(doc, "span", { className: "gtag", title: "Read for the data range's days only: it needs a date filter" }, "large"));
    const node = el(doc, "div", { className: shown ? "gtable open" : "gtable" }, head, el(doc, "p", { className: "gdesc muted" }, table.description));
    if (shown) node.append(el(doc, "div", { className: "gcolumns" }, ...columns.map(columnNode)));
    return node;
  };
  function renderTables() {
    const rows = searchTables(tablesJson, search.value);
    list.replaceChildren(...(rows.length === 0 ? [el(doc, "p", { className: "muted" }, "No table or column matches.")] : rows.map(tableNode)));
  }
  search.addEventListener("input", renderTables);
  renderTables();

  left.replaceChildren(
    search,
    label("Start from a question"), start, startNote,
    label("Building blocks"), blocks, blockNote,
    label("Tables · click a name to insert it"), list);

  // the checks under the editor
  const lines = el(doc, "ul", { className: "glines" });
  const hintsList = el(doc, "ul");
  const hintsLabel = el(doc, "summary", {});
  const hints = el(doc, "details", { className: "ghints", hidden: true }, hintsLabel, hintsList);
  below.replaceChildren(lines, hints);
  let drawn = "";                                                  // what is on screen (as text): the checks run often, the page changes when they say something new
  const draw = (issues) => {
    const view = checkView(issues);
    const key = JSON.stringify(view);
    if (key === drawn) return;
    drawn = key;
    lines.replaceChildren(...view.lines.map((line) => el(doc, "li", { className: `gcheck ${line.level}`, "data-level": line.level },
      el(doc, "span", { className: "gicon", "aria-hidden": "true" }, line.level === "warn" ? "⚠" : "✓"),
      ...(line.level === "warn" ? [el(doc, "span", { className: "sr" }, "Warning: ")] : []), line.text)));
    hintsLabel.textContent = view.hintsLabel;
    hintsList.replaceChildren(...view.hints.map((text) => el(doc, "li", {}, text)));
    hints.hidden = view.hints.length === 0;
  };
  const run = () => {
    const { from, to } = sqlMode.dataRange();
    const days = () => dataDays(ctx.manifest).filter((d) => from <= d && d <= to).length;
    try {
      const usable = rangeProblem(from, to) === null;
      draw(checkSql(sqlMode.getSql(), {
        tables: tablesJson, rules, engine: sqlMode.engine().engine,
        estimate: usable ? (names) => ({ bytes: estimateBytes(ctx.manifest, names, from, to), days: days() }) : undefined,
        range: usable ? { from, to } : undefined, dataDates: ctx.dates,       // a date outside the range warns, on the browser
      }));
    } catch (e) {
      console.error(e);                                            // a check that fails shows nothing, and Run still works
      draw([]);
    }
  };
  const later = debounce(run, CHECK_WAIT_MS);
  sqlMode.onChange(later);
  sqlMode.onEngine(() => {                                         // the engine changes what some checks say (DuckDB-only SQL sent to Athena)
    later.cancel();
    run();
  });
  run();

  sqlMode.setCompletionSource(completionSource(tablesJson));
}
