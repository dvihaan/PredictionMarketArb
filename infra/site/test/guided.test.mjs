// Tests for js/guided.js (guided mode): the question list, the address, the filter form, the SQL that will run, the engine line.
//     node --test infra/site/test/
// They use the real query files of research/queries/. Only the pure parts are tested here; the DOM part is thin.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { THRESHOLD_BYTES } from "../js/engines.js";
import {
  ALL_QUESTIONS_HASH, engineChoice, engineText, fieldSpecs, groupQueries, hashFor, liveSql, openInSql, parseHash, railLabel, sizeText,
} from "../js/guided.js";
import { fill, parse, resolveDefaults } from "../js/library.js";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "..");
const QUERIES = path.join(ROOT, "research", "queries");

/** What the page loads: the parsed queries of research/queries/ and an index of them as infra/site_bundle.py writes it. */
function realLibrary() {
  const parsed = [];
  for (const file of fs.readdirSync(QUERIES).filter((n) => n.endsWith(".sql")).sort()) {
    const q = parse(fs.readFileSync(path.join(QUERIES, file), "utf8"), file);
    parsed.push({ q, entry: { id: q.id, file, title: q.title, short: q.meta.short, group: q.meta.group, tests: q.meta.tests } });
  }
  return { index: { queries: parsed.map((p) => p.entry) }, queries: new Map(parsed.map((p) => [p.q.id, p.q])) };
}
const library = realLibrary();
const Q1 = "q01_gap_overview";
const Q2 = "q02_gap_by_minute";
const DATES = ["2026-11-16", "2026-12-02"];
const PAIRS = ["KXOSCARPIC-27-ART", "KXTIME-26-ZOH"];
const FAMILIES = ["oscars", "time"];
const parseFor = (hash) => parseHash(hash, library, DATES, PAIRS, FAMILIES);
const world = { dates: DATES, pairs: PAIRS, families: FAMILIES };

// ---- the list ------------------------------------------------------------------------------------------------------------

test("groupQueries: four groups in the order of the page, with 4, 2, 3 and 3 questions", () => {
  const groups = groupQueries(library.index);
  assert.deepEqual(groups.map((g) => g.group), ["Taker gaps", "Quotes", "Maker", "Activity and data"]);
  assert.deepEqual(groups.map((g) => g.items.length), [4, 2, 3, 3]);
  assert.deepEqual(groups[0].items.map((i) => i.id), ["q01_gap_overview", "q02_gap_by_minute", "q03_opportunities", "q04_survival"]);
  assert.deepEqual(groups[2].items.map((i) => i.id), ["q07a_maker_fills", "q07b_maker_summary", "q07c_maker_baseline"]);
  assert.deepEqual(groups[0].items[3], { id: "q04_survival", short: "Survival", title: "Q4. Survival by reaction time" });
});

test("groupQueries: a group the page does not know goes last, in the order it first appears; an empty index gives no groups", () => {
  const index = { queries: [
    { id: "a", short: "A", title: "Q90. A", group: "Zebra" },
    { id: "b", short: "B", title: "Q91. B", group: "Maker" },
    { id: "c", short: "C", title: "Q92. C", group: "Alpha" },
    { id: "d", short: "D", title: "Q93. D", group: "Zebra" },
  ] };
  assert.deepEqual(groupQueries(index).map((g) => [g.group, g.items.map((i) => i.id)]), [["Maker", ["b"]], ["Zebra", ["a", "d"]], ["Alpha", ["c"]]]);
  assert.deepEqual(groupQueries({ queries: [] }), []);
});

test("railLabel: the number and the short name", () => {
  assert.equal(railLabel({ id: Q1, short: "Gap overview", title: "Q1. Gap overview per pair" }), "Q1 Gap overview");
  assert.equal(railLabel({ id: "q07a_maker_fills", short: "Maker fills", title: "Q7a. Maker fills" }), "Q7a Maker fills");
});

// ---- the address ---------------------------------------------------------------------------------------------------------

test("hashFor: the question, the dates, then only the other values that differ from the defaults", () => {
  assert.equal(hashFor(Q1, {}), "#guided/q01_gap_overview");
  assert.equal(hashFor(Q1, { from: "2026-11-20", min_gap_c: "5" }), "#guided/q01_gap_overview?from=2026-11-20&min_gap_c=5");
  const defaults = { from: "2026-11-26", to: "2026-12-02", min_gap_c: "0", direction: "both" };
  assert.equal(hashFor(Q1, { from: "2026-11-26", to: "2026-12-01", min_gap_c: "0", direction: "both" }, defaults),
               "#guided/q01_gap_overview?from=2026-11-26&to=2026-12-01");
  assert.equal(hashFor(Q1, { ...defaults, min_gap_c: "5" }, defaults), "#guided/q01_gap_overview?from=2026-11-26&to=2026-12-02&min_gap_c=5");
});

test("hashFor: a link made with the default dates still names both dates (the defaults move with the data)", () => {
  for (const id of [Q1, Q2, "q03_opportunities"]) {
    const q = library.queries.get(id);
    const values = { ...defaultsOf(id), ...(id === Q2 ? { pair: PAIRS[0] } : {}) };
    const hash = hashFor(id, values, defaultsOf(id));
    const dates = `from=${values.from}&to=${values.to}`;
    assert.equal(hash, `#guided/${id}?${id === Q2 ? "pair=KXOSCARPIC-27-ART&" : ""}${dates}`, id);        // in the order of the file's filters
    assert.deepEqual(parseFor(hash), { mode: "guided", page: "question", qid: id, values: { from: values.from, to: values.to, ...(id === Q2 ? { pair: PAIRS[0] } : {}) }, dropped: [] }, id);
    assert.ok(q.params.some((p) => p.name === "from") && q.params.some((p) => p.name === "to"), id);
  }
  // nothing else of the defaults is written
  assert.equal(hashFor(Q1, defaultsOf(Q1), defaultsOf(Q1)), "#guided/q01_gap_overview?from=2026-11-26&to=2026-12-02");
  // a question without dates has none to write
  assert.equal(hashFor("q10_pairs", { rule_status: "all", search: "" }, { rule_status: "all", search: "" }), "#guided/q10_pairs");
});

test("hashFor: values are escaped (a + in a choice, spaces, ¢, & and =)", () => {
  const hash = hashFor("q10_pairs", { search: "a&b = c ¢", family: "P_YES+K_NO" });
  assert.equal(hash, "#guided/q10_pairs?search=a%26b%20%3D%20c%20%C2%A2&family=P_YES%2BK_NO");
  assert.equal(parseFor(hash).values.search, "a&b = c ¢");
});

test("hashFor and parseHash round-trip Q1 with two changed filters", () => {
  const values = { from: "2026-11-20", direction: "P_YES+K_NO" };
  const hash = hashFor(Q1, values);
  assert.equal(hash, "#guided/q01_gap_overview?from=2026-11-20&direction=P_YES%2BK_NO");
  assert.deepEqual(parseFor(hash), { mode: "guided", page: "question", qid: Q1, values, dropped: [] });
  assert.deepEqual(parseFor("#guided/q01_gap_overview?min_gap_c=5&include_suspect=yes").values, { min_gap_c: "5", include_suspect: "yes" });
});

test("parseHash: the modes, the default question and the All questions page", () => {
  assert.deepEqual(parseFor("#guided"), { mode: "guided", page: "question", qid: Q1, values: {}, dropped: [] });
  assert.deepEqual(parseFor(""), { mode: "guided", page: "question", qid: Q1, values: {}, dropped: [] });
  assert.deepEqual(parseFor("#guided/"), { mode: "guided", page: "question", qid: Q1, values: {}, dropped: [] });
  assert.equal(parseFor("#sql").mode, "sql");
  assert.equal(parseFor("#guided/q04_survival").qid, "q04_survival");
  assert.deepEqual(parseFor(ALL_QUESTIONS_HASH), { mode: "guided", page: "all", qid: null, values: {}, dropped: [] });
  assert.equal(ALL_QUESTIONS_HASH, "#guided/all");
});

test("parseHash: an unknown question opens Q1 with the defaults and says so", () => {
  const got = parseFor("#guided/q99_nope?from=2026-11-20");
  assert.equal(got.qid, Q1);
  assert.deepEqual(got.values, {});                                      // its filters belong to a question that is not there
  assert.equal(got.dropped.length, 1);
  assert.match(got.dropped[0], /q99_nope/);
});

test("parseHash: a filter value that is no longer valid is dropped, the question and its other values are kept", () => {
  const cases = [
    ["pair no longer in the list", "#guided/q03_opportunities?pair=KXGONE-27-XYZ&min_profit=5", "pair", "Pair", { min_profit: "5" }],
    ["date outside the data", "#guided/q01_gap_overview?from=2026-01-01&min_gap_c=2", "from", "From", { min_gap_c: "2" }],
    ["date after the data", "#guided/q01_gap_overview?to=2027-01-01", "to", "To", {}],
    ["not a date", "#guided/q01_gap_overview?from=yesterday", "from", "From", {}],
    ["not a number", "#guided/q01_gap_overview?min_gap_c=abc&from=2026-11-20", "min_gap_c", "Minimum gap", { from: "2026-11-20" }],
    ["number out of range", "#guided/q01_gap_overview?min_gap_c=500", "min_gap_c", "Minimum gap", {}],
    ["not one of the choices", "#guided/q01_gap_overview?direction=sideways", "direction", "Direction", {}],
    ["family that is gone", "#guided/q01_gap_overview?family=nope", "family", "Family", {}],
    ["all for a required pair", "#guided/q02_gap_by_minute?pair=all", "pair", "Pair", {}],
  ];
  for (const [what, hash, name, label, kept] of cases) {
    const got = parseFor(hash);
    assert.equal(got.qid, hash.split("?")[0].split("/")[1], what);
    assert.deepEqual(got.values, kept, what);
    assert.equal(got.dropped.length, 1, what);
    assert.ok(got.dropped[0].includes(name), `${what}: ${got.dropped[0]}`);
    assert.ok(got.dropped[0].includes(label), `${what}: ${got.dropped[0]}`);
  }
});

test("parseHash: valid values stay, including a pair and a family from the lists and 'all' where it is allowed", () => {
  const got = parseFor("#guided/q03_opportunities?pair=KXTIME-26-ZOH&rule_status=read-close&budget=10k&actionable_only=yes");
  assert.deepEqual(got.values, { pair: "KXTIME-26-ZOH", rule_status: "read-close", budget: "10k", actionable_only: "yes" });
  assert.deepEqual(got.dropped, []);
  assert.deepEqual(parseFor("#guided/q03_opportunities?pair=all").values, { pair: "all" });
  assert.deepEqual(parseFor("#guided/q02_gap_by_minute?pair=KXTIME-26-ZOH").values, { pair: "KXTIME-26-ZOH" });
});

test("parseHash: a name that is not a filter of the question, a value that cannot be read, and a repeated filter", () => {
  const unknown = parseFor("#guided/q01_gap_overview?colour=red&min_gap_c=2");
  assert.deepEqual(unknown.values, { min_gap_c: "2" });
  assert.equal(unknown.dropped.length, 1);
  assert.match(unknown.dropped[0], /colour/);
  const broken = parseFor("#guided/q01_gap_overview?min_gap_c=%E0%A4%A");
  assert.deepEqual(broken.values, {});
  assert.equal(broken.dropped.length, 1);
  assert.match(broken.dropped[0], /min_gap_c/);
  assert.deepEqual(parseFor("#guided/q01_gap_overview?min_gap_c=1&min_gap_c=3").values, { min_gap_c: "3" });
  const later = parseFor("#guided/q01_gap_overview?min_gap_c=1&min_gap_c=abc");           // the last one counts, and it cannot be used
  assert.deepEqual(later.values, {});
  assert.equal(later.dropped.length, 1);
  assert.deepEqual(parseFor("#guided/q01_gap_overview?&=&min_gap_c=1&").values, { min_gap_c: "1" });
});

test("parseHash: with no pairs file every pair but 'all' is dropped; a text filter may be empty", () => {
  const none = parseHash("#guided/q03_opportunities?pair=KXTIME-26-ZOH", library, DATES, [], []);
  assert.deepEqual(none.values, {});
  assert.equal(none.dropped.length, 1);
  assert.deepEqual(parseFor("#guided/q10_pairs?search=oscar").values, { search: "oscar" });
  assert.deepEqual(parseFor("#guided/q10_pairs?search=").values, { search: "" });
});

// ---- the filter form -----------------------------------------------------------------------------------------------------

const specsOf = (id) => Object.fromEntries(fieldSpecs(library.queries.get(id), world).map((s) => [s.name, s]));

test("fieldSpecs: one field per filter, in the file's order, with its label", () => {
  const specs = fieldSpecs(library.queries.get(Q1), world);
  assert.deepEqual(specs.map((s) => s.name), ["from", "to", "rule_status", "family", "direction", "min_gap_c", "include_suspect", "include_incomplete"]);
  assert.deepEqual(specs.map((s) => s.label), ["From", "To", "Rule status", "Family", "Direction", "Minimum gap (¢)", "Include suspect rows", "Include incomplete days"]);
});

test("fieldSpecs: dates are limited to the data dates, numbers to their limits, choices to their choices", () => {
  const s = specsOf(Q1);
  assert.deepEqual([s.from.type, s.from.min, s.from.max], ["date", "2026-11-16", "2026-12-02"]);
  assert.deepEqual([s.to.type, s.to.min, s.to.max], ["date", "2026-11-16", "2026-12-02"]);
  assert.deepEqual([s.min_gap_c.type, s.min_gap_c.min, s.min_gap_c.max, s.min_gap_c.step], ["number", 0, 100, "any"]);
  assert.equal(s.direction.type, "choice");
  assert.deepEqual(s.direction.options.map((o) => o.value), ["both", "P_YES+K_NO", "P_NO+K_YES"]);
  assert.deepEqual(s.include_suspect.options.map((o) => o.value), ["no", "yes"]);
  assert.equal(specsOf("q10_pairs").search.type, "text");
});

test("fieldSpecs: pair and family lists offer 'all' only when the filter's default is all", () => {
  const optional = specsOf("q03_opportunities").pair;                    // default: all
  assert.equal(optional.type, "pair");
  assert.deepEqual(optional.options.map((o) => o.value), ["all", ...PAIRS]);
  const required = specsOf(Q2).pair;                                     // no default: one pair must be chosen
  assert.deepEqual(required.options.map((o) => o.value), ["", ...PAIRS]);
  assert.match(required.options[0].label, /^Choose a pair/);
  assert.deepEqual(specsOf(Q1).family.options.map((o) => o.value), ["all", ...FAMILIES]);
  assert.deepEqual(fieldSpecs(library.queries.get(Q2), { dates: DATES, pairs: [], families: [] }).find((s) => s.name === "pair").options.map((o) => o.value), [""]);
});

// ---- the SQL that will run -----------------------------------------------------------------------------------------------

const defaultsOf = (id) => resolveDefaults(library.queries.get(id), DATES[1], DATES[0]);

test("liveSql: the segments joined are exactly what fill() gives, and the filled values are the marked pieces", () => {
  for (const id of library.queries.keys()) {
    const q = library.queries.get(id);
    const values = { ...defaultsOf(id), ...(id === Q2 ? { pair: PAIRS[0] } : {}) };
    const got = liveSql(q, values, world);
    assert.equal(got.error, null, id);
    assert.equal(got.sql, fill(q, values, DATES, PAIRS, FAMILIES), id);
    assert.equal(got.segments.map((s) => s.text).join(""), got.sql, id);
    assert.ok(got.segments.some((s) => s.param !== null), id);
  }
  const got = liveSql(library.queries.get(Q1), { ...defaultsOf(Q1), from: "2026-11-20", min_gap_c: "0.5" }, world);
  const marked = Object.fromEntries(got.segments.filter((s) => s.param).map((s) => [s.param, s.text]));
  assert.equal(marked.from, "'2026-11-20'");
  assert.equal(marked.min_gap_c, "0.5");
});

test("liveSql: a filter that cannot be used gives its message and no SQL", () => {
  const q = library.queries.get(Q1);
  const bad = (change) => liveSql(q, { ...defaultsOf(Q1), ...change }, world);
  assert.deepEqual(Object.keys(bad({ min_gap_c: "abc" })), ["segments", "sql", "error"]);
  assert.equal(bad({ min_gap_c: "abc" }).sql, null);
  assert.equal(bad({ min_gap_c: "abc" }).segments, null);
  assert.match(bad({ min_gap_c: "abc" }).error, /Minimum gap \(¢\).*not a number/);
  assert.match(bad({ min_gap_c: "500" }).error, /Minimum gap \(¢\).*outside/);
  assert.match(bad({ from: "2026-12-02", to: "2026-11-20" }).error, /From.*after/);
  assert.match(bad({ from: "2020-01-01" }).error, /outside the dates with results/);
});

test("liveSql: an empty box says to choose a value; an empty required pair says a value is required", () => {
  const q = library.queries.get(Q1);
  assert.equal(liveSql(q, { ...defaultsOf(Q1), from: "" }, world).error, "From: choose a date");
  assert.equal(liveSql(q, { ...defaultsOf(Q1), min_gap_c: "" }, world).error, "Minimum gap (¢): enter a number");
  assert.equal(liveSql(library.queries.get(Q2), defaultsOf(Q2), world).error, "Pair: a value is required");
  assert.equal(liveSql(library.queries.get(Q2), { ...defaultsOf(Q2), pair: "all" }, world).error, "Pair: choose one pair; 'all' is not allowed here");
  // text may be empty
  assert.equal(liveSql(library.queries.get("q10_pairs"), defaultsOf("q10_pairs"), world).error, null);
});

// ---- where it will run ---------------------------------------------------------------------------------------------------

const file = (table, date, bytes) => ({ key: `curated/${table}/date=${date}/part.parquet`, date, bytes });
const manifest = (bytesPerDay) => ({
  tables: {
    "results/pair_quotes": ["2026-11-16", "2026-11-17", "2026-11-18"].map((d) => file("pair_quotes", d, bytesPerDay)),
    "results/pairs": [file("pairs", "2026-11-16", 1000)],
    "results/daily_quality": [file("daily_quality", "2026-11-16", 500)],
  },
});
const Q1_SQL = "SELECT * FROM pair_quotes q JOIN pairs p USING (pair_id) JOIN daily_quality d USING (date)";

test("engineChoice: the browser below the threshold, with the bytes of the days asked for", () => {
  const got = engineChoice({ manifest: manifest(2_000_000), query: library.queries.get(Q1), entry: library.index.queries[0], sql: Q1_SQL,
                             values: { from: "2026-11-16", to: "2026-11-17" }, forced: null });
  assert.deepEqual(got.tables, ["daily_quality", "pair_quotes", "pairs"]);
  assert.equal(got.bytes, 2 * 2_000_000 + 1000 + 500);                  // two days of the large table, the small ones whole
  assert.deepEqual([got.engine, got.auto, got.forced], ["browser", "browser", null]);
  assert.deepEqual([got.from, got.to], ["2026-11-16", "2026-11-17"]);
});

test("engineChoice: Athena above the threshold, on the question's engine note, or when the user says so", () => {
  const big = manifest(THRESHOLD_BYTES - 50_000_000);                   // one day is below the threshold, three days above it
  const q1 = library.queries.get(Q1);
  const entry = library.index.queries[0];
  const args = { manifest: big, query: q1, entry, sql: Q1_SQL, values: { from: "2026-11-16", to: "2026-11-18" } };
  assert.deepEqual([engineChoice({ ...args, forced: null }).engine, engineChoice({ ...args, forced: null }).auto], ["athena", "athena"]);
  const narrow = { ...args, values: { from: "2026-11-16", to: "2026-11-16" } };
  assert.equal(engineChoice({ ...narrow, forced: null }).engine, "browser");
  assert.equal(engineChoice({ ...narrow, entry: { ...entry, engine_note: "athena" }, forced: null }).engine, "athena");
  const forced = engineChoice({ ...narrow, forced: "athena" });
  assert.deepEqual([forced.engine, forced.auto, forced.forced], ["athena", "browser", "athena"]);
  const back = engineChoice({ ...args, forced: "browser" });
  assert.deepEqual([back.engine, back.auto, back.forced], ["browser", "athena", "browser"]);
  assert.equal(engineChoice({ ...args, forced: "athena" }).forced, null);       // the same as Auto: nothing is forced
});

test("engineChoice: a question without dates reads every day of the large tables", () => {
  const query = { id: "x", title: "Q91. X", meta: {}, params: [], body: "SELECT 1" };
  const got = engineChoice({ manifest: manifest(1_000_000), query, entry: undefined, sql: "SELECT * FROM pair_quotes", values: {}, forced: null });
  assert.equal(got.bytes, 3_000_000);
  assert.deepEqual([got.from, got.to], [undefined, undefined]);
});

test("sizeText", () => {
  assert.equal(sizeText(0), "under 1 MB");
  assert.equal(sizeText(499_999), "under 1 MB");
  assert.equal(sizeText(500_000), "about 1 MB");
  assert.equal(sizeText(5_600_000), "about 6 MB");
  assert.equal(sizeText(250_000_000), "about 250 MB");
  assert.equal(sizeText(1_240_000_000), "about 1.2 GB");
  assert.equal(sizeText(12_400_000_000), "about 12 GB");
});

test("engineText: where it will run and why, and the one switch the user has", () => {
  const choice = (extra) => ({ engine: "browser", auto: "browser", forced: null, bytes: 5_600_000, ...extra });
  assert.deepEqual(engineText(choice({}), undefined),
                   { text: "Your browser · reads about 6 MB", switchTo: "athena", switchText: "use Athena" });
  assert.deepEqual(engineText(choice({ engine: "athena", auto: "athena", bytes: 400_000_000 }), undefined),
                   { text: "Athena · reads about 400 MB, too much for the browser", switchTo: "browser", switchText: "use your browser" });
  assert.deepEqual(engineText(choice({ engine: "athena", auto: "athena" }), { engine_note: "athena" }),
                   { text: "Athena · this question is too heavy for the browser", switchTo: "browser", switchText: "use your browser" });
  assert.deepEqual(engineText(choice({ engine: "athena", auto: "browser", forced: "athena" }), undefined),
                   { text: "Athena · your choice", switchTo: "browser", switchText: "use your browser" });
  assert.deepEqual(engineText(choice({ engine: "browser", auto: "athena", forced: "browser", bytes: 400_000_000 }), undefined),
                   { text: "Your browser · reads about 400 MB (your choice)", switchTo: "athena", switchText: "use Athena" });
});

// ---- Open in SQL mode ----------------------------------------------------------------------------------------------------

test("openInSql: SQL mode's own function when it has one, else the SQL is kept for it and the address goes to #sql", () => {
  const calls = [];
  const ctx = { navigate: (hash) => calls.push(hash) };
  openInSql(ctx, "SELECT 1");
  assert.deepEqual(calls, ["#sql"]);
  assert.equal(ctx.pendingSql, "SELECT 1");
  const taken = [];
  openInSql({ openInSql: (sql) => taken.push(sql), navigate: () => assert.fail("SQL mode handles it") }, "SELECT 2");
  assert.deepEqual(taken, ["SELECT 2"]);
});
