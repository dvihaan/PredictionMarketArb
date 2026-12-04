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
  for (const id of ["rail", "main", "panel", "tabGuided", "tabSql"]) {            // looked up through a list: $(id)
    assert.ok(app.includes(`"${id}"`), `app.js no longer uses #${id}`);
    ids.add(id);
  }
  for (const id of ["frame", "signout", "manifestInfo"]) assert.ok(ids.has(id), `app.js no longer uses #${id}`);
  for (const id of ids) assert.match(html, new RegExp(`\\bid="${id}"`), `index.html has no #${id}`);
});

test("the tabs are the two modes, the side panel starts hidden, and the dark colours are kept", () => {
  assert.match(html, /<a id="tabGuided" href="#guided">Guided<\/a><a id="tabSql" href="#sql">SQL<\/a>/);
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

// ---- reading the data index ----------------------------------------------------------------------------------------------
// app.js starts the page only where there is a document, so it can be imported here for the parts that take `fetch`.

const { loadManifest } = await import("../js/app.js");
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
