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
