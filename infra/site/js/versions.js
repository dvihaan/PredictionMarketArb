// The versions of the libraries the page loads from a CDN. Each is pinned: the page never takes "latest".
//
// DUCKDB_WASM is the newest DuckDB-WASM whose answers equal the laptop's DuckDB on all 12 library queries: it is chosen by
// `python -m research.wasm_parity` (research/wasm_parity.py, tools/wasm/package.json lists the candidates, one alias each).
// Change it only after that check passes for the new version, and keep package.json's candidates in step.
export const DUCKDB_WASM = "1.33.1-dev57.0";

// The CodeMirror 6 packages of the SQL editor (filled in with the editor).
export const CODEMIRROR = {};

// SheetJS, for the Excel download of a result.
export const SHEETJS = "0.20.3";
