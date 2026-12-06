// What the views with charts share (the pair explorer, the daily report): ECharts, loaded from jsDelivr on first use (the version
// of js/versions.js), the charts' colours from the page's CSS variables (index.html defines each for light and dark), and the
// hatching that marks what is not a real value (a coverage hole, a suspect row, an incomplete day). No DOM of its own.
//
//     const echarts = await loadECharts();                 // one import, whoever asks first; a failed one can be tried again
//     const colors = chartColors(document);                // {kalshi, poly, dir1, dir2, opp, hole, suspect, fg, muted, line, bg}

import { ECHARTS } from "./versions.js";

export const ECHARTS_URL = `https://cdn.jsdelivr.net/npm/echarts@${ECHARTS}/dist/echarts.esm.min.mjs`;

const loading = new Map();                                           // load function -> the promise of its import

/** The ECharts module (its `init` makes a chart), imported once with `load(url)` (default: the browser's own import; a test passes
 *  a fake) and shared by every caller. A failed import rejects with a message that names ECharts, and the next call tries again. */
export function loadECharts({ load = (url) => import(url) } = {}) {
  if (!loading.has(load)) {
    loading.set(load, Promise.resolve().then(() => load(ECHARTS_URL)).catch((e) => {
      loading.delete(load);
      throw new Error(`ECharts could not be loaded: ${e?.message ?? e}`, { cause: e });
    }));
  }
  return loading.get(load);
}

/** The CSS variable of each chart colour. */
export const CHART_VARIABLES = { kalshi: "--kal", poly: "--poly", dir1: "--dir1", dir2: "--dir2", opp: "--opp", hole: "--hole",
                                 suspect: "--suspect", fg: "--fg", muted: "--muted", line: "--line", bg: "--card" };

/** The chart colours as the page shows them now (light or dark), from the CSS variables of `doc`'s root; "" for one the document
 *  does not have (a test's fake document has no styles). */
export function chartColors(doc) {
  const style = doc.defaultView?.getComputedStyle?.(doc.documentElement);
  return Object.fromEntries(Object.entries(CHART_VARIABLES).map(([key, name]) => [key, style?.getPropertyValue(name).trim() ?? ""]));
}

/** Diagonal stripes of `color` on a clear ground: an ECharts decal, for a custom series' `style.decal` or a bar's `itemStyle.decal`. */
export function hatch(color) {
  return { symbol: "rect", symbolSize: 1, color, backgroundColor: "transparent", dashArrayX: [1, 0], dashArrayY: [2, 4],
           rotation: -Math.PI / 4 };
}
