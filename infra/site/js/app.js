// Start-up of the research page (index.html is only the frame): load the data index, the query library and the pair and
// family lists, then show the mode the address names. The only module that touches the page's DOM at start-up; the modes
// fill the frame's three areas themselves.
//
// The address is the page's state: "#guided" (the default), "#guided/<question>?<filters>", "#explorer/<pair>?<filters>" (the
// pair explorer, js/explorer.js), "#report/<day>?include_incomplete=yes" (the daily report, js/report.js), "#sql". A change of the
// address that the page did not make itself (a link, the tabs, Back) shows the mode again from scratch.
//
// `ctx`, given to every mode:
//     manifest   the data index ({"generated_ms", "tables"}), see js/data.js
//     library    {index, queries}: library/index.json and the parsed queries (Map of id to Query), see js/library.js
//     dates      [first, last] day with results
//     pairs      every pair id (array), families: every family (array), familyOf: Map of pair id to its family (null for
//                none): the latest row of each pair in `pairs`
//     browser    the DuckDB-WASM engine (js/engines.js), started
//     runner     Runner: take a token before a run and draw the result only if runner.isCurrent(token)
//     fetch      the page's fetch: it sends the user to the sign-in page on a 401 (pass it to runAthena)
//     mode       "guided", "explorer", "report" or "sql", the mode on screen
//     navigate(hash, {replace})  go to an address; with `replace` only the address changes (no new history entry, the mode is
//                not shown again): how a mode keeps its filters in the address
//     sqlState   what SQL mode keeps while the user is in Guided mode ({sql, from, to, forced}); SQL mode makes it
//     openInSql(sql, range, engine)  show SQL mode with `sql` in its editor (one undoable change), the days range {from, to},
//                optional, as its data range and `engine` ("browser" or "athena", optional) as its chosen engine: how a guided
//                question is opened in SQL mode (see js/sqlmode.js)
// A mode is mounted as `mount(root, ctx)`; `root` is the frame (#frame) holding #rail, #main and #panel (hidden until used).

import { mountAssistant } from "./assistant.js";
import { dataDates, dataSummary, viewPlan } from "./data.js";
import { Browser, Runner } from "./engines.js";
import { mountExplorer } from "./explorer.js";
import { mountGuide } from "./guide.js";
import { mountGuided } from "./guided.js";
import { loadLibrary } from "./library.js";
import { mountReport } from "./report.js";
import { mountSqlMode, openInSqlMode } from "./sqlmode.js";

const $ = (id) => document.getElementById(id);

class SignedOut extends Error {}

/** An error whose message is already fit to show the user as it is. */
class UserMessage extends Error {}

/** fetch that sends the browser to the sign-in page when the site answers 401, as the site's password check does. */
async function authFetch(url, init) {
  const response = await fetch(url, init);
  if (response.status === 401) {
    location.href = "/login.html";
    throw new SignedOut("signed out");
  }
  return response;
}

/** The text of a file of the site ("library/q01_gap_overview.sql"), or an error that names it. */
async function fetchText(path) {
  const response = await authFetch("/" + path, { cache: "no-cache" });
  if (!response.ok) throw new Error(`${path}: HTTP ${response.status}`);
  return response.text();
}

/** The data index: {tables: {}} when the nightly job has not made one yet (404), a UserMessage for any other failure.
 *  `get` is the page's fetch (a test passes a fake). */
export async function loadManifest(get = authFetch) {
  const response = await get("/curated/manifest.json", { cache: "no-store" });
  if (response.status === 404) return { tables: {} };
  if (!response.ok) throw new UserMessage(`The data index could not be read (HTTP ${response.status})`);
  try {
    return await response.json();
  } catch {
    throw new UserMessage("The data index could not be read (it is not valid JSON)");
  }
}

// The latest row of each pair, so a pair's family is its current one.
const LATEST_PAIRS = "SELECT pair_id, family FROM (SELECT pair_id, family, " +
                     "row_number() OVER (PARTITION BY pair_id ORDER BY date DESC) AS latest FROM pairs) WHERE latest = 1 ORDER BY pair_id";

/** {pairs, families, familyOf}: every pair id and every family of the `pairs` view (arrays), and each pair's family (a Map; null
 *  for none): empty without any pairs file. */
async function loadPairs(browser, manifest, dates) {
  if (!("pairs" in viewPlan(manifest, ["pairs"], dates[0], dates[1]))) return { pairs: [], families: [], familyOf: new Map() };
  const { rows } = await browser.runWith(manifest, ["pairs"], dates[0], dates[1], LATEST_PAIRS);
  const familyOf = new Map(rows.map((r) => [r[0], r[1] === "" ? null : r[1]]));
  const families = new Set([...familyOf.values()].filter((f) => f !== null));
  return { pairs: rows.map((r) => r[0]), families: [...families].sort(), familyOf };
}

// ---- the modes ---------------------------------------------------------------------------------------------------------

// Guided mode is js/guided.js, the pair explorer js/explorer.js, the daily report js/report.js, SQL mode js/sqlmode.js (its tables
// panel, checks and plain-English box are mounted into its slots).
async function mountSql(root, ctx) {
  const sqlMode = await mountSqlMode(root, ctx);
  await mountGuide(sqlMode, ctx);                                       // the tables panel, starting points and checks (js/guide.js)
  mountAssistant(sqlMode, ctx);                                         // the plain-English box above the editor (js/assistant.js)
  return sqlMode;
}
/** The modes, in the order of the tabs, each mounted as `mount(root, ctx)`. */
export const MODES = { guided: mountGuided, explorer: mountExplorer, report: mountReport, sql: mountSql };
const MODE_NAMES = { guided: "Guided mode", explorer: "The pair explorer", report: "The daily report", sql: "SQL mode" };
const TABS = { guided: "tabGuided", explorer: "tabExplorer", report: "tabReport", sql: "tabSql" };
/** The name of #rail in each mode, for a screen reader: what the mode puts there (Guided's questions and SQL mode's tables keep the
 *  frame's own name, index.html's). */
export const RAIL_LABELS = { guided: "Questions and tables", explorer: "Pairs", report: "Sections", sql: "Questions and tables" };

/** The mode an address names; Guided when it names none. */
export function modeOf(hash) {
  const m = /^#(guided|explorer|report|sql)(?:[/?]|$)/.exec(hash);
  return m ? m[1] : "guided";
}

// ---- start-up ----------------------------------------------------------------------------------------------------------

/** The data line in the header; its whole text is its title too, as a desktop's header cuts it short to stay one line. */
function showDataLine(text) {
  $("manifestInfo").textContent = text;
  $("manifestInfo").title = text;
}

function showMessage(text, bad = false) {
  const p = document.createElement("p");
  p.className = bad ? "bad" : "muted";
  p.textContent = text;
  $("main").replaceChildren(p);
}

function start(ctx) {
  const root = $("frame");
  let shown = 0;                                                        // which showing of a mode is the latest
  const show = () => {
    const showing = ++shown;
    ctx.mode = modeOf(location.hash);
    ctx.runner.next();                                                  // a run still going belongs to the old view: drop its result
    for (const [mode, id] of Object.entries(TABS)) {
      if (ctx.mode === mode) $(id).setAttribute("aria-current", "page");
      else $(id).removeAttribute("aria-current");
    }
    for (const id of ["rail", "main", "panel"]) $(id).replaceChildren();
    $("panel").hidden = true;
    const mode = ctx.mode;
    $("rail").setAttribute("aria-label", RAIL_LABELS[mode]);
    const failed = (e) => {                                             // a mode that cannot be shown must not leave a blank page
      if (showing === shown) showMessage(`${MODE_NAMES[mode]} could not be shown: ${e?.message ?? e}`, true);
    };
    try {
      Promise.resolve(MODES[mode](root, ctx)).catch(failed);            // a mode may be asynchronous
    } catch (e) {
      failed(e);
    }
  };
  ctx.navigate = (hash, { replace = false } = {}) => {
    const target = hash.startsWith("#") ? hash : "#" + hash;
    if (replace) history.replaceState(null, "", target);
    else if (location.hash === target) show();
    else location.hash = target;                                        // the hashchange below shows the mode
  };
  ctx.openInSql = (sql, range, engine) => openInSqlMode(ctx, sql, range, engine);
  window.addEventListener("hashchange", show);
  show();
}

async function main() {
  $("signout").addEventListener("click", () => {
    document.cookie = "pma_auth=; Path=/; Max-Age=0; Secure; SameSite=Strict";
    location.href = "/login.html";
  });
  const noData = "No data index yet: the nightly job creates it after the first full day.";
  showMessage("Loading the data index…");
  let manifest;
  try {
    manifest = await loadManifest();
  } catch (e) {
    if (!(e instanceof UserMessage)) throw e;
    showDataLine(e.message);
    showMessage(e.message, true);
    return;
  }
  let dates;
  try {
    dates = dataDates(manifest);
  } catch {
    showDataLine(noData);
    showMessage(noData);
    return;
  }
  showDataLine(dataSummary(dates, manifest.generated_ms));
  showMessage("Loading the questions…");
  const library = await loadLibrary(fetchText);
  showMessage("Starting DuckDB in your browser…");
  const browser = new Browser();
  await browser.init();
  const { pairs, families, familyOf } = await loadPairs(browser, manifest, dates);
  start({ manifest, library, dates, pairs, families, familyOf, browser, runner: new Runner(), fetch: authFetch, navigate: null, openInSql: null, sqlState: null, mode: null });
}

// Only where there is a page: the tests import this file for `loadManifest`.
if (globalThis.document) {
  main().catch((e) => {
    if (e instanceof SignedOut) return;
    showMessage(e instanceof UserMessage ? e.message : `The page could not start: ${e.message ?? e}`, true);
  });
}
