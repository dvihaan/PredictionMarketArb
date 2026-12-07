// index.html is the frame and js/app.js fills it; app.js cannot run in node (it needs the page), so this checks that the two
// agree: the page loads app.js as a module, and every element id app.js looks up is in the frame.
//     node --test infra/site/test/
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const SITE = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const html = fs.readFileSync(path.join(SITE, "index.html"), "utf8");
const app = fs.readFileSync(path.join(SITE, "js", "app.js"), "utf8");

test("the page loads js/app.js as a module and has no script of its own", () => {
  assert.match(html, /<script type="module" src="js\/app\.js"><\/script>/);
  assert.equal(html.match(/<script\b/g).length, 1);
});

test("every id app.js looks up is in the frame", () => {
  const ids = new Set([...app.matchAll(/\$\("([A-Za-z]+)"\)/g)].map((m) => m[1]));
  for (const id of ["rail", "main", "panel", "tabGuided", "tabExplorer", "tabReport", "tabSql"]) {   // looked up through a list: $(id)
    assert.ok(app.includes(`"${id}"`), `app.js no longer uses #${id}`);
    ids.add(id);
  }
  for (const id of ["frame", "signout", "manifestInfo"]) assert.ok(ids.has(id), `app.js no longer uses #${id}`);
  for (const id of ids) assert.match(html, new RegExp(`\\bid="${id}"`), `index.html has no #${id}`);
});

test("the tabs are the modes in the order Guided, Pair explorer, Daily report, SQL; the side panel starts hidden; the dark colours are kept", () => {
  const tabs = html.match(/<nav class="tabs"[^>]*>(.*?)<\/nav>/)[1];
  assert.deepEqual([...tabs.matchAll(/<a id="(\w+)" href="([^"]+)">([^<]+)<\/a>/g)].map((m) => m.slice(1)),
                   [["tabGuided", "#guided", "Guided"], ["tabExplorer", "#explorer", "Pair explorer"], ["tabReport", "#report", "Daily report"],
                    ["tabSql", "#sql", "SQL"]]);
  assert.match(html, /<aside id="panel"[^>]* hidden>/);
  assert.match(html, /prefers-color-scheme: dark/);
  assert.match(html, /--accent: #2b62d9/);
});

test("the header, shown in both modes, links to the researcher guide on GitHub in a new tab, with no inline handler", () => {
  const header = html.match(/<header>([\s\S]*?)<\/header>/)[1];                    // the header is outside #main, so both modes show it
  const link = header.match(/<a\b[^>]*>\s*Researcher guide\s*<\/a>/);
  assert.ok(link, "the header has no 'Researcher guide' link");
  assert.match(link[0], /\bhref="https:\/\/github\.com\/dvihaan\/PredictionMarketArb\/blob\/main\/docs\/RESEARCH_GUIDE\.md"/);
  assert.match(link[0], /\btarget="_blank"/);
  assert.match(link[0], /\brel="noopener"/);
  assert.doesNotMatch(link[0], /\bon[a-z]+=/i);
});

test("the frame fills the window below the header, whatever the header's height", () => {
  const rule = (selector) => {
    const m = html.match(new RegExp(`(?:^|\\n)\\s*${selector} \\{([^}]*)\\}`));
    assert.ok(m, `index.html has no rule for ${selector}`);
    return m[1];
  };
  const frame = rule("#frame");
  assert.doesNotMatch(frame, /calc\(100vh -/);                                          // no guess at the header's height
  assert.match(frame, /flex: 1;/);
  const body = rule("body");
  assert.match(body, /display: flex;/);
  assert.match(body, /flex-direction: column;/);
  assert.match(body, /min-height: 100vh;/);
});

// ---- reading the data index ----------------------------------------------------------------------------------------------
// app.js starts the page only where there is a document, so it can be imported here for the parts that take `fetch`.

const { loadManifest, MODES, RAIL_LABELS, modeOf } = await import("../js/app.js");

test("#rail is named for what each mode puts in it: Guided and SQL keep the frame's name, the explorer's is its pairs, the report's its sections", () => {
  const frameName = html.match(/<aside id="rail" aria-label="([^"]+)"/)[1];
  assert.deepEqual(RAIL_LABELS, { guided: frameName, explorer: "Pairs", report: "Sections", sql: frameName });
  assert.match(app, /\$\("rail"\)\.setAttribute\("aria-label", RAIL_LABELS\[mode\]\)/, "app.js names #rail when it shows a mode");
});

test("the modes: Guided, the pair explorer, the daily report and SQL, in the order of the tabs, each named by its address", () => {
  assert.deepEqual(Object.keys(MODES), ["guided", "explorer", "report", "sql"]);
  assert.equal(modeOf("#explorer"), "explorer");
  assert.equal(modeOf("#explorer/KXTIME-26-ZOH?from=2026-11-28&to=2026-11-28"), "explorer");
  assert.equal(modeOf("#report"), "report");
  assert.equal(modeOf("#report/2026-11-27?include_incomplete=yes"), "report");
  assert.equal(modeOf("#reportx"), "guided");
  assert.equal(modeOf("#sql"), "sql");
  assert.equal(modeOf("#guided/q01_gap_overview"), "guided");
  assert.equal(modeOf(""), "guided");
  assert.equal(modeOf("#explorerx"), "guided");
});

const answer = (status, body) => async () => ({ ok: status >= 200 && status < 300, status, json: async () => { if (body === undefined) throw new SyntaxError("bad json"); return body; } });

test("loadManifest: the index, and an empty one for 404 (the nightly job has not made it yet)", async () => {
  const manifest = { generated_ms: 1, tables: { books: [] } };
  assert.deepEqual(await loadManifest(answer(200, manifest)), manifest);
  assert.deepEqual(await loadManifest(answer(404, { message: "not found" })), { tables: {} });
});

test("loadManifest: any other failure says what happened", async () => {
  await assert.rejects(loadManifest(answer(503, {})), { message: "The data index could not be read (HTTP 503)" });
  await assert.rejects(loadManifest(answer(403, {})), { message: "The data index could not be read (HTTP 403)" });
  await assert.rejects(loadManifest(answer(500)), { message: "The data index could not be read (HTTP 500)" });
  await assert.rejects(loadManifest(answer(200)), { message: "The data index could not be read (it is not valid JSON)" });
});
