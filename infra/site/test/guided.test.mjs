// Tests for js/guided.js (guided mode): the question list, the address, the filter form, the SQL that will run, the engine line.
//     node --test infra/site/test/
// They use the real query files of research/queries/. Only the pure parts are tested here; the DOM part is thin.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { Browser, Runner, THRESHOLD_BYTES } from "../js/engines.js";
import { exploreLink } from "../js/explore-data.js";
import {
  ALL_QUESTIONS_HASH, CHANGED_NOTE, CHOOSE, canRun, createRunSession, exploreRowLink, handOverEngine, engineChoice, engineText, fieldSpecs, groupQueries, hashFor,
  liveSql, openInSql, parseHash, railLabel, runOn, sameValues, sizeText,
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

test("liveSql: a required pair not chosen yet shows the query with a marked blank where the pair goes, and no SQL to run (Q2)", () => {
  const q = library.queries.get(Q2);
  const got = liveSql(q, defaultsOf(Q2), world);
  assert.equal(got.sql, null);
  assert.equal(got.error, "Pair: a value is required");                     // the message under Run stays
  const blanks = got.segments.filter((s) => s.blank);
  assert.ok(blanks.length >= 1);
  assert.deepEqual(blanks[0], { text: "‹choose a pair›", param: "pair", blank: true });
  assert.equal(CHOOSE.pair, "‹choose a pair›");
  // the rest is the query as fill() writes it with that pair, the blank in its place
  const filled = liveSql(q, { ...defaultsOf(Q2), pair: PAIRS[0] }, world);
  assert.equal(got.segments.map((s) => (s.blank ? `'${PAIRS[0]}'` : s.text)).join(""), filled.sql);
  assert.deepEqual(got.segments.filter((s) => s.param !== null && !s.blank), filled.segments.filter((s) => s.param !== null && s.param !== "pair"));
  assert.equal(canRun(got), false);                                         // Run, Copy, Open in SQL mode, Ask: disabled until chosen
  assert.equal(canRun(filled), true);
});

test("liveSql: with a required pair not chosen, another filter's problem is shown as before: its message, no SQL, no blank", () => {
  const q = library.queries.get(Q2);
  for (const [change, message] of [[{ from: "" }, /^From: choose a date$/], [{ from: "2026-12-02", to: "2026-11-20" }, /after/],
                                   [{ from: "2020-01-01" }, /outside the dates with results/]]) {
    const got = liveSql(q, { ...defaultsOf(Q2), ...change }, world);
    assert.deepEqual([got.segments, got.sql], [null, null], JSON.stringify(change));
    assert.match(got.error, message);
    assert.equal(canRun(got), false);
  }
});

test("liveSql: a required family not chosen is a blank too, '‹choose a family›'; nothing is picked for the user", () => {
  const q = parse(["-- Q98. Families", "-- param family: family | Family | default:", "", "SELECT * FROM pairs WHERE family = {{family}}"].join("\n"), "q98.sql");
  const got = liveSql(q, { family: "" }, world);
  assert.deepEqual(got, { segments: [{ text: "SELECT * FROM pairs WHERE family = ", param: null }, { text: "‹choose a family›", param: "family", blank: true }],
                          sql: null, error: "Family: a value is required" });
  assert.equal(liveSql(q, { family: FAMILIES[0] }, world).sql, `SELECT * FROM pairs WHERE family = '${FAMILIES[0]}'`);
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
  const big = manifest(30_000_000);                                     // one day is below the 50 MB threshold, three days above it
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
  // a force stays until the user picks Auto, also where it happens to be what Auto would choose
  assert.deepEqual([engineChoice({ ...args, forced: "athena" }).engine, engineChoice({ ...args, forced: "athena" }).forced], ["athena", "athena"]);
  assert.equal(engineChoice({ ...narrow, forced: "browser" }).forced, "browser");
  assert.equal(engineChoice({ ...narrow, forced: "nonsense" }).forced, null);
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
  assert.equal(sizeText(50_000_000), "about 50 MB");
  assert.equal(sizeText(1_240_000_000), "about 1.2 GB");
  assert.equal(sizeText(12_400_000_000), "about 12 GB");
});

test("engineText: where it will run and why, the switch to the other engine, and a way back to Auto once one is chosen", () => {
  const choice = (extra) => ({ engine: "browser", auto: "browser", forced: null, bytes: 5_600_000, ...extra });
  assert.deepEqual(engineText(choice({}), undefined),
                   { text: "Your browser · reads about 6 MB", switchTo: "athena", switchText: "use Athena", autoText: null });
  assert.deepEqual(engineText(choice({ engine: "athena", auto: "athena", bytes: 400_000_000 }), undefined),
                   { text: "Athena · reads about 400 MB, too much for the browser", switchTo: "browser", switchText: "use your browser", autoText: null });
  assert.deepEqual(engineText(choice({ engine: "athena", auto: "athena" }), { engine_note: "athena" }),
                   { text: "Athena · this question is too heavy for the browser", switchTo: "browser", switchText: "use your browser", autoText: null });
  assert.deepEqual(engineText(choice({ engine: "athena", auto: "browser", forced: "athena" }), undefined),
                   { text: "Athena · your choice", switchTo: "browser", switchText: "use your browser", autoText: "back to automatic" });
  assert.deepEqual(engineText(choice({ engine: "browser", auto: "athena", forced: "browser", bytes: 400_000_000 }), undefined),
                   { text: "Your browser · reads about 400 MB (your choice)", switchTo: "athena", switchText: "use Athena", autoText: "back to automatic" });
  // chosen, and the same as Auto would pick: still the user's choice, still a way back
  assert.deepEqual(engineText(choice({ engine: "browser", auto: "browser", forced: "browser" }), undefined),
                   { text: "Your browser · reads about 6 MB (your choice)", switchTo: "athena", switchText: "use Athena", autoText: "back to automatic" });
});

// ---- the run: token, abort, stale ------------------------------------------------------------------------------------------

/** What the screen would show, as plain data: the table, whether it is dimmed, the status line, the Cancel button. */
function fakeUi() {
  const ui = {
    drawn: [], shown: null, stale: false, status: "", failure: null, busy: false,
    setStatus(text) { ui.status = text; },
    setStale(on) { ui.stale = on; },
    draw(result) { ui.drawn.push(result); ui.shown = result; },
    clear() { ui.shown = null; ui.stale = false; },
    failed(error) { ui.failure = error; ui.status = `failed: ${error.message}`; },
    running(on) { ui.busy = on; },
  };
  return ui;
}

/** A promise settled by the test. */
function deferred() {
  const d = {};
  d.promise = new Promise((resolve, reject) => { d.resolve = resolve; d.reject = reject; });
  return d;
}

/** A session on the page's own Runner, with the hashchange watcher kept in `watch`. */
function session() {
  const runner = new Runner();
  const ui = fakeUi();
  const watch = { guards: [], removed: 0 };
  const s = createRunSession({ runner, ui, watch: (guard) => { watch.guards.push(guard); return () => { watch.removed += 1; }; } });
  return { s, runner, ui, watch };
}

const A = { from: "2026-11-19", to: "2026-11-24", min_gap_c: "0" };
const B = { ...A, min_gap_c: "5" };
const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

test("sameValues compares every filter", () => {
  assert.ok(sameValues(A, { ...A }));
  assert.ok(!sameValues(A, B));
  assert.ok(!sameValues(A, { from: A.from, to: A.to }));
  assert.ok(!sameValues({ a: "1" }, { a: 1 }));
});

test("run: a result that arrives with the filters as they were is drawn, fresh", async () => {
  const { s, ui } = session();
  const out = await s.start(A, async () => "rows");
  assert.equal(out.outcome, "done");
  assert.deepEqual(ui.drawn, ["rows"]);
  assert.deepEqual([ui.stale, ui.status, ui.busy, s.running], [false, "", false, false]);
});

test("run: a filter edited while the run is on its way leaves the result marked stale, with the note", async () => {
  const { s, ui } = session();
  const work = deferred();
  const running = s.start(A, () => work.promise);
  assert.deepEqual([ui.busy, s.running, ui.stale], [true, true, true]);
  s.edited(B);                                              // typed while Athena is still working
  work.resolve("rows");
  assert.equal((await running).outcome, "done");
  assert.deepEqual(ui.drawn, ["rows"]);
  assert.equal(ui.stale, true);
  assert.equal(ui.status, CHANGED_NOTE);
  s.edited(A);                                              // put back as it was: the table is current again
  assert.deepEqual([ui.stale, ui.status], [false, ""]);
});

test("run: the values of a run are taken when it starts (the page hands over the object the form keeps changing)", async () => {
  const { s, ui } = session();
  const form = { ...A };                                    // what the page passes: the one object its inputs write to
  const work = deferred();
  const running = s.start(form, () => work.promise);
  form.min_gap_c = "5";
  s.edited(form);
  work.resolve("rows");
  await running;
  assert.deepEqual([ui.stale, ui.status], [true, CHANGED_NOTE]);
});

test("run: an edit after the result is on screen marks it, and nothing else does", async () => {
  const { s, ui } = session();
  await s.start(A, async () => "rows");
  s.edited({ ...A });
  assert.deepEqual([ui.stale, ui.status], [false, ""]);
  s.edited(B);
  assert.deepEqual([ui.stale, ui.status], [true, CHANGED_NOTE]);
});

test("run: before any result an edit marks nothing; while a run is on its way the table stays dimmed and the status is the run's", async () => {
  const { s, ui } = session();
  s.edited(B);
  assert.deepEqual([ui.stale, ui.status], [false, ""]);
  await s.start(A, async () => "first");
  const work = deferred();
  const second = s.start(B, async ({ status }) => { status("Athena: running…"); return work.promise; });
  await flush();
  s.edited({ ...B, min_gap_c: "7" });
  assert.deepEqual([ui.stale, ui.status], [true, "Athena: running…"]);
  work.resolve("second");
  await second;
  assert.deepEqual([ui.shown, ui.stale, ui.status], ["second", true, CHANGED_NOTE]);   // judged when it arrives: 7 is not 5
});

test("run: switching question or mode mid-run never draws, not even a result the work could not stop", async () => {
  const { s, runner, ui, watch } = session();
  const work = deferred();
  let seen = null;
  const running = s.start(A, ({ signal, stale }) => { seen = { signal, stale }; return work.promise; });
  runner.next();                                            // js/app.js show(): the page takes a new token for the view it is making
  assert.equal(seen.stale(), true);
  watch.guards[0]();                                        // the hashchange the page's own listener has just handled
  assert.equal(seen.signal.aborted, true);                  // an Athena query is cancelled through this signal
  work.resolve("a late browser result");
  assert.equal((await running).outcome, "stale");
  assert.deepEqual([ui.drawn, ui.failure], [[], null]);
});

test("run: an Athena poll that finds the run stale aborts it (the guard handed to the work)", async () => {
  const { s, runner, ui } = session();
  let aborted = null;
  const out = await s.start(A, async ({ signal, guard }) => {
    runner.next();                                          // the user left while the query ran
    guard();                                                // what the next poll of Athena's state does
    aborted = signal.aborted;
    throw signal.reason;                                    // runAthena rejects with the abort error
  });
  assert.equal(aborted, true);
  assert.equal(out.outcome, "stale");                       // the abort is not an error of the query
  assert.deepEqual([ui.drawn, ui.failure], [[], null]);
});

test("run: Cancel aborts the run, drops what comes later, clears the table and says so", async () => {
  const { s, ui } = session();
  await s.start(A, async () => "old rows");
  assert.equal(ui.shown, "old rows");
  const work = deferred();
  let signal;
  const running = s.start(A, (w) => { signal = w.signal; return work.promise; });
  assert.deepEqual([ui.stale, s.running], [true, true]);
  assert.equal(s.cancel(), true);
  assert.equal(signal.aborted, true);
  assert.deepEqual([ui.shown, ui.stale, ui.status, ui.busy, s.running], [null, false, "Cancelled.", false, false]);
  work.resolve("new rows");
  assert.equal((await running).outcome, "stale");
  assert.equal(ui.shown, null);
  assert.equal(s.cancel(), false);                          // nothing is running
});

test("run: a new Run replaces the one still going: the first is aborted and only the second is drawn", async () => {
  const { s, ui } = session();
  const first = deferred();
  const second = deferred();
  let firstSignal;
  const one = s.start(A, (w) => { firstSignal = w.signal; return first.promise; });
  const two = s.start(B, () => second.promise);
  assert.equal(firstSignal.aborted, true);
  second.resolve("second");
  first.resolve("first");
  assert.equal((await two).outcome, "done");
  assert.equal((await one).outcome, "stale");
  assert.deepEqual(ui.drawn, ["second"]);
  assert.equal(s.running, false);
});

test("run: a failed run clears the table and its dimming (a result of the filters before is not left beside the error)", async () => {
  const { s, ui } = session();
  await s.start(A, async () => "rows");
  const out = await s.start(B, async () => { throw new Error("Binder Error: no such column"); });
  assert.equal(out.outcome, "failed");
  assert.deepEqual([ui.shown, ui.stale, ui.busy, s.running], [null, false, false, false]);
  assert.equal(ui.status, "failed: Binder Error: no such column");
  s.edited(A);                                              // nothing on screen to mark
  assert.deepEqual([ui.stale, ui.status], [false, "failed: Binder Error: no such column"]);
});

test("run: the watcher on the address is taken away when the run ends, however it ends", async () => {
  const { s, watch } = session();
  await s.start(A, async () => "rows");
  await s.start(A, async () => { throw new Error("no"); });
  const never = deferred();
  const running = s.start(A, () => never.promise);
  s.cancel();
  never.resolve("x");
  await running;
  assert.deepEqual([watch.guards.length, watch.removed], [3, 3]);
});

test("run: only a current run may write the status line", async () => {
  const { s, runner, ui } = session();
  await s.start(A, async ({ status }) => { status("Running in your browser…"); assert.equal(ui.status, "Running in your browser…"); });
  ui.status = "";
  await s.start(A, async ({ status }) => { runner.next(); status("too late"); });
  assert.equal(ui.status, "");
});

// ---- the work of a run: which engine, and the guards against a late draw ---------------------------------------------------

/** A page's `ctx` as runOn uses it: the page's Browser on a fake DuckDB connection that says what it was asked (a view it makes,
 *  a query it runs; `during` runs while the view is made), and a fetch that must not be used. */
function fakeCtx(overrides = {}) {
  const calls = [];
  const conn = {
    query: async (sql) => { calls.push(["view", /VIEW (\w+)/.exec(sql)[1]]); await overrides.during?.(); return {}; },
    send: async (sql) => {
      calls.push(["run", sql]);
      const fields = [{ name: "x", type: "Int32" }];
      return { schema: { fields }, async open() {}, async *[Symbol.asyncIterator]() { yield { numRows: 1, getChildAt: () => ({ get: () => 1 }) }; } };
    },
  };
  const manifest = { tables: { "results/pairs": [{ key: "curated/results/pairs/date=2026-11-20/p.parquet", date: "2026-11-20", bytes: 1 }] } };
  const browser = new Browser({ origin: "https://page.test", load: async () => conn });
  return { calls, ctx: { manifest, browser, fetch: () => assert.fail("no fetch on the browser path") } };
}
const handles = (extra = {}) => {
  const said = [];
  return { said, h: { signal: new AbortController().signal, stale: () => false, guard: () => {}, status: (text) => said.push(text), ...extra } };
};
const PARAMS = { engine: "browser", sql: "SELECT 1", tables: ["pairs"], from: "2026-11-19", to: "2026-11-24" };

test("runOn, browser: says so, makes the views of the tables for the days, then runs the SQL", async () => {
  const { ctx, calls } = fakeCtx();
  const { h, said } = handles();
  const result = await runOn(ctx, PARAMS, h);
  assert.deepEqual(said, ["Running in your browser…"]);
  assert.deepEqual(calls, [["view", "pairs"], ["run", "SELECT 1"]]);
  assert.deepEqual(result.rows, [[1]]);
});

test("runOn, browser: if the user moved on while the views were made, nothing is run (so nothing can be drawn)", async () => {
  let moved = false;
  const { ctx, calls } = fakeCtx({ during: async () => { moved = true; } });
  const { h } = handles({ stale: () => moved });
  assert.equal(await runOn(ctx, PARAMS, h), undefined);
  assert.deepEqual(calls.map((c) => c[0]), ["view"]);                 // the view was made; the query was not run
});

test("runOn, browser, in a session: another mode taking the token during the views leaves nothing drawn and the browser unasked", async () => {
  const runner = new Runner();
  const drawn = [];
  const ui = { setStatus() {}, setStale() {}, draw: (r) => drawn.push(r), clear() {}, failed: (e) => assert.fail(String(e)), running() {} };
  const { ctx, calls } = fakeCtx({ during: async () => { runner.next(); } });
  const out = await createRunSession({ runner, ui }).start({ sql: "SELECT 1" }, (h) => runOn(ctx, PARAMS, h));
  assert.equal(out.outcome, "stale");
  assert.deepEqual(drawn, []);
  assert.deepEqual(calls.map((c) => c[0]), ["view"]);
});

test("runOn, Athena: posts the SQL as it is through the page's fetch, with the run's signal; guard is called on every state the poll reports", async () => {
  const seen = [];
  const guards = [];
  const athena = async (sql, options) => {
    seen.push([sql, options.fetch, options.signal]);
    options.onState("STARTING");
    options.onState("QUEUED");
    options.onState("RUNNING");
    return { columns: ["n"], rows: [["3"]], engine: "athena" };
  };
  const fetch = () => assert.fail("only the fake athena may use it");
  const { h, said } = handles({ guard: () => guards.push(said.length) });
  const result = await runOn({ fetch, browser: null, manifest: null }, { ...PARAMS, engine: "athena", sql: "SELECT count(*) FROM trades" }, h, athena);
  assert.deepEqual(seen, [["SELECT count(*) FROM trades", fetch, h.signal]]);
  assert.deepEqual(said, ["Starting on Athena…", "Athena: starting…", "Athena: queued…", "Athena: running…"]);
  assert.deepEqual(guards, [1, 2, 3]);                                // guard first, then the status, for each state
  assert.equal(result.engine, "athena");
});

test("runOn, Athena, in a session: a poll that finds the user gone aborts the query (guard) and nothing is drawn", async () => {
  const runner = new Runner();
  const drawn = [];
  const ui = { setStatus() {}, setStale() {}, draw: (r) => drawn.push(r), clear() {}, failed: (e) => assert.fail(String(e)), running() {} };
  let aborted = null;
  const athena = async (sql, { signal, onState }) => {
    onState("STARTING");
    runner.next();                                                    // another question or mode
    onState("RUNNING");                                               // the next poll: guard sees the token is stale
    aborted = signal.aborted;
    if (signal.aborted) throw signal.reason;
    return { columns: [], rows: [], engine: "athena" };
  };
  const out = await createRunSession({ runner, ui }).start({ sql: "x" }, (h) => runOn({}, { ...PARAMS, engine: "athena" }, h, athena));
  assert.equal(aborted, true);
  assert.equal(out.outcome, "stale");
  assert.deepEqual(drawn, []);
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

test("openInSql: the days of the question go along, so SQL mode reads the days the SQL asks for", () => {
  const range = { from: "2026-11-19", to: "2026-11-24" };
  const taken = [];
  openInSql({ openInSql: (sql, days) => taken.push([sql, days]), navigate: () => assert.fail("SQL mode handles it") }, "SELECT 3", range);
  assert.deepEqual(taken, [["SELECT 3", range]]);
  const ctx = { navigate: () => {} };
  openInSql(ctx, "SELECT 4", range);                       // no ctx.openInSql: kept for SQL mode with the days
  assert.deepEqual([ctx.pendingSql, ctx.pendingRange], ["SELECT 4", range]);
});

test("Open in SQL mode from a question with the engine note 'athena' (Q6, Q8) chooses Athena in SQL mode; others leave its engine (M2)", () => {
  const noted = { id: "q08_market_activity", engine_note: "athena" };
  const heavy = engineChoice({ manifest: { tables: {} }, query: library.queries.get(Q1), entry: noted, sql: "SELECT 1", values: {}, forced: null });
  assert.equal(heavy.engine, "athena");
  assert.equal(handOverEngine(noted, heavy), "athena");
  assert.equal(handOverEngine(noted, { ...heavy, engine: "browser", forced: "browser" }), "browser");      // the user chose the browser here
  assert.equal(handOverEngine({ id: "q01_gap_overview" }, { ...heavy, engine: "athena" }), null);        // no note: SQL mode keeps its own
  assert.equal(handOverEngine(undefined, heavy), null);
  const taken = [];
  openInSql({ openInSql: (...args) => taken.push(args), navigate: () => assert.fail("SQL mode handles it") }, "SELECT 8", { from: "a", to: "b" }, "athena");
  assert.deepEqual(taken, [["SELECT 8", { from: "a", to: "b" }, "athena"]]);
  const ctx = { navigate: () => {} };
  openInSql(ctx, "SELECT 6", { from: "a", to: "b" }, "athena");
  assert.deepEqual([ctx.pendingSql, ctx.pendingEngine], ["SELECT 6", "athena"]);
});

// ---- Explore links in the results table (3.M) ----------------------------------------------------------------------------

const Q3 = "q03_opportunities";
const Q3_COLUMNS = ["start_utc", "end_utc", "date", "pair_id", "direction", "kalshi_question", "profit"];
const Q3_ROWS = [
  ["2026-11-29 10:04:41", "2026-11-29 10:07:33", "2026-11-29", PAIRS[1], "P_NO+K_YES", "Will it?", "1.50"],
  ["2026-11-29 00:02:00", "2026-11-29 00:03:00", "2026-11-29", PAIRS[0], "P_YES+K_NO", "Will they?", "0.25"],
  ["2026-11-29 11:00:00", "2026-11-29 11:01:00", "2026-11-29", null, "P_YES+K_NO", "No pair", "0.10"],                // no pair: no link
];

test("exploreRowLink: each row of a Q3 result gets 'Explore ▸' with exactly the address exploreLink gives", () => {
  const values = { ...defaultsOf(Q3), from: "2026-11-23", to: "2026-11-29" };
  const rowLink = exploreRowLink(Q3, { columns: Q3_COLUMNS, rows: Q3_ROWS }, values, DATES);
  assert.equal(typeof rowLink, "function");
  for (const row of Q3_ROWS.slice(0, 2)) {
    const href = exploreLink(Q3, Q3_COLUMNS, row, values, DATES);
    assert.match(href, /^#explorer\//);
    assert.deepEqual(rowLink(row), { text: "Explore ▸", href });
  }
  assert.equal(rowLink(Q3_ROWS[2]), null);                                                           // a row without its pair has none
});

test("exploreRowLink: Q1, Q2 and Q7a rows link too; a Q9 result (or any question the explorer does not know) gets no links at all", () => {
  const values = { ...defaultsOf(Q1), from: "2026-11-23", to: "2026-11-29" };
  const q1 = { columns: ["pair_id", "family"], rows: [[PAIRS[0], "oscars"]] };
  assert.equal(exploreRowLink(Q1, q1, values, DATES)(q1.rows[0]).href, exploreLink(Q1, q1.columns, q1.rows[0], values, DATES));
  const q2 = { columns: ["minute_utc", "covered_s"], rows: [["2026-11-29 10:04", "60.0"]] };
  assert.equal(exploreRowLink(Q2, q2, { ...values, pair: PAIRS[0] }, DATES)(q2.rows[0]).href,
               exploreLink(Q2, q2.columns, q2.rows[0], { ...values, pair: PAIRS[0] }, DATES));
  const q7 = { columns: ["fill_utc", "pair_id"], rows: [["2026-11-29 10:04:41", PAIRS[1]]] };
  assert.match(exploreRowLink("q07a_maker_fills", q7, values, DATES)(q7.rows[0]).href, /^#explorer\//);
  for (const id of ["q09_data_quality", "q04_survival", "q10_pairs"]) {
    assert.equal(exploreRowLink(id, { columns: ["date", "pair_id", "minute_utc"], rows: [["2026-11-29", PAIRS[0], "2026-11-29 10:04"]] }, values, DATES), null, id);
  }
  assert.equal(exploreRowLink(Q3, { columns: Q3_COLUMNS, rows: [] }, values, DATES), null);          // no rows, nothing to link
});
