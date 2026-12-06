// Tests for js/charts.js (loading ECharts, the charts' colours from the page's CSS variables, the hatching):
//     node --test infra/site/test/
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { CHART_VARIABLES, ECHARTS_URL, chartColors, hatch, loadECharts } from "../js/charts.js";
import { ECHARTS } from "../js/versions.js";

const SITE = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const html = fs.readFileSync(path.join(SITE, "index.html"), "utf8");

test("ECharts 6.1.0, pinned, from jsDelivr", () => {
  assert.equal(ECHARTS, "6.1.0");
  assert.equal(ECHARTS_URL, "https://cdn.jsdelivr.net/npm/echarts@6.1.0/dist/echarts.esm.min.mjs");
});

test("loadECharts: two calls make one load of the URL, and both get the same module", async () => {
  const urls = [];
  const module = { init() {} };
  const load = async (url) => { urls.push(url); return module; };
  const [a, b] = await Promise.all([loadECharts({ load }), loadECharts({ load })]);
  assert.equal(a, module);
  assert.equal(b, module);
  assert.equal(await loadECharts({ load }), module);
  assert.deepEqual(urls, [ECHARTS_URL]);
});

test("loadECharts: a failed load rejects with a message naming ECharts, and the next call tries again", async () => {
  let calls = 0;
  const load = async () => {
    calls += 1;
    if (calls === 1) throw new Error("Failed to fetch dynamically imported module");
    return { init() {} };
  };
  await assert.rejects(loadECharts({ load }), (e) => /ECharts/.test(e.message) && /Failed to fetch/.test(e.message));
  assert.ok(await loadECharts({ load }));
  assert.equal(calls, 2);
});

test("chartColors: each colour is the page's CSS variable, read from the document's computed style", () => {
  const values = { "--kal": " #1c7ed6", "--poly": "#e8590c ", "--dir1": "#7048e8", "--dir2": "#0ca678", "--opp": "#2f9e44",
                   "--hole": "#868e96", "--suspect": "#e03131", "--fg": "#1d2330", "--muted": "#5d6675", "--line": "#d9dde4",
                   "--card": "#fff" };
  const root = {};
  const doc = { documentElement: root, defaultView: { getComputedStyle: (node) => {
    assert.equal(node, root);
    return { getPropertyValue: (name) => values[name] ?? "" };
  } } };
  assert.deepEqual(chartColors(doc), { kalshi: "#1c7ed6", poly: "#e8590c", dir1: "#7048e8", dir2: "#0ca678", opp: "#2f9e44",
                                       hole: "#868e96", suspect: "#e03131", fg: "#1d2330", muted: "#5d6675", line: "#d9dde4", bg: "#fff" });
});

test("chartColors: a document with no styles (a test's fake) gives empty colours, not an error", () => {
  const colors = chartColors({ documentElement: {} });
  assert.deepEqual(Object.keys(colors), ["kalshi", "poly", "dir1", "dir2", "opp", "hole", "suspect", "fg", "muted", "line", "bg"]);
  assert.ok(Object.values(colors).every((c) => c === ""));
});

test("index.html defines every chart colour for light and for dark", () => {
  const dark = html.match(/@media \(prefers-color-scheme: dark\) \{\s*:root \{([^}]*)\}/)[1];
  const light = html.match(/:root \{([^}]*)\}/)[1];
  for (const name of Object.values(CHART_VARIABLES)) {
    assert.match(light, new RegExp(`${name}: #[0-9a-f]{3,6};`), `light ${name}`);
    assert.match(dark, new RegExp(`${name}: #[0-9a-f]{3,6};`), `dark ${name}`);
  }
  for (const name of ["--kal", "--poly", "--dir1", "--dir2", "--opp", "--hole", "--suspect"]) assert.ok(Object.values(CHART_VARIABLES).includes(name), name);
});

test("hatch: diagonal stripes of the colour on a clear ground, as an ECharts decal", () => {
  const decal = hatch("#e03131");
  assert.equal(decal.color, "#e03131");
  assert.equal(decal.backgroundColor, "transparent");
  assert.ok(Math.abs(decal.rotation) > 0, "the stripes are slanted");
  assert.ok(Array.isArray(decal.dashArrayX) && Array.isArray(decal.dashArrayY));
});
