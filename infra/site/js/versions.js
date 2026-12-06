// The versions of the libraries the page loads from a CDN. Each is pinned: the page never takes "latest".
//
// DUCKDB_WASM is the newest DuckDB-WASM whose answers equal the laptop's DuckDB on all 12 library queries: it is chosen by
// `python -m research.wasm_parity` (research/wasm_parity.py, tools/wasm/package.json lists the candidates, one alias each).
// Change it only after that check passes for the new version, and keep package.json's candidates in step.
export const DUCKDB_WASM = "1.33.1-dev57.0";

// The CodeMirror 6 packages of the SQL editor, as bundled into vendor/codemirror.js (served by the site itself, not from a CDN:
// jsDelivr's "+esm" files carry several copies of @codemirror/state and the editor does not start). The file's header has the two
// commands that made it; change a version here only together with a new bundle (a test checks that the header names these).
export const CODEMIRROR = {
  esbuild: "0.28.2",
  codemirror: "6.0.2",
  "@codemirror/lang-sql": "6.10.0",
  "@codemirror/autocomplete": "6.20.4",
  "@codemirror/commands": "6.11.2",
  "@codemirror/state": "6.7.6",
  "@codemirror/view": "6.44.2",
  "@codemirror/language": "6.13.1",
  "@lezer/highlight": "1.2.5",
};

// SheetJS, for the Excel download of a result.
export const SHEETJS = "0.20.3";

// ECharts, for the charts of the pair explorer and the daily report (js/charts.js), loaded only when one of them opens.
export const ECHARTS = "6.1.0";
