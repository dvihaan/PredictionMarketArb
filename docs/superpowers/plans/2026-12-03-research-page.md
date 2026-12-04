# Research Page (3.I–3.K) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Progress:** approved 2026-12-03. Done and reviewed: Tasks 1–17 (Task 12's comparison run: Binoy chose Opus 5.5). Task 15: deployed 2026-12-04 after a deploy.sh fix (the template is now sent as written; `package` had rewritten `!GetAtt`, which would have replaced the recorder); the live page equals the laptop on all 12 queries; engine rule measured and set (browser up to 50 MB, Q6 and Q8 on Athena; design §6.10). Next: Task 18 (merge lanes g2 and s2, live checks of 3.J/3.K, docs, final review).

**Goal:** The password-protected research page with a guided mode and a SQL mode (3.I), SQL-mode guidance (3.J) and a
plain-English assistant on Bedrock (3.K), giving the laptop library's numbers in the browser and on Athena.

**Architecture:** A static page of plain ES modules (`infra/site/`), published with the query library and two data
files (`research/site_data/`) to the site; DuckDB-WASM in the browser, Athena through the existing `/api` function
(now taking POST bodies); the assistant is a second Lambda function started by the API, calling Claude on Bedrock,
with spend and rate limits in a DynamoDB table and every question kept under `assistant/` in the data bucket.

**Tech Stack:** JavaScript ES modules (no build step), DuckDB-WASM (version chosen in Task 3), CodeMirror 6, SheetJS
(Excel export, on demand), Node 26 (`node --test`), Python 3.12 (`unittest`), AWS Lambda (python3.12, arm64),
CloudFront, Athena, Bedrock (Converse API), DynamoDB, CloudFormation (`aws cloudformation package`), Playwright
(headless Chromium, Tasks 8 and 15).

**Spec:** [docs/RESEARCH_PAGE_DESIGN.md](../../RESEARCH_PAGE_DESIGN.md) §6 (approved 2026-12-03), built on §5 (query
library, its rules in §5.4 and the rulings table in §5.10); mockups in `.superpowers/brainstorm/` (layout A,
question details, SQL mode).

## Global Constraints

- The repository is public. Never commit or print the bucket name, account ID, web address, workgroup or database
  name, or the page password; read them at run time (stack outputs, SSM, environment). Tests use placeholders only.
- Commits: no `Co-Authored-By` or any Claude/AI attribution line; `git add` by path; never push.
- Implementers run no AWS commands and make no requests to the live site. Tasks marked **Controller** are run by the
  controller (it alone uses AWS, the page password and `update.sh site`); stack deploys are Binoy's (`infra/deploy.sh`).
- The page's numbers equal the laptop library's for the same filters: views split exactly as `research/library.py`
  `views` does (small tables `pairs`, `daily_quality`, `episodes`, `maker_fills_baseline`, `maker_fills_live` over
  every day; large tables `pair_quotes`, `trades`, `coverage`, `books` over `[from, to]` only), and only for the
  tables the SQL names (ruling R9).
- The JS port of `parse`, `resolve_defaults` and `fill` gives the Python result on every case in
  `research/fill_cases.json` (rulings R4, R5, R7, F2 in design §5.10).
- Plain JavaScript ES modules, no bundler and no build step for the page. External scripts only at exact pinned
  versions: DuckDB-WASM and CodeMirror from `cdn.jsdelivr.net`, SheetJS `xlsx-0.20.3` from `cdn.sheetjs.com` (loaded
  only when Excel is chosen). If CodeMirror's CDN modules load two copies of `@codemirror/state`, one pinned bundle file
  `infra/site/vendor/codemirror.js` is committed with a comment saying how it was made.
- JS tests: `node --test infra/site/test/` (Node 26), run from `tests/test_site.py` (skipped without `node`), so
  `.venv/bin/python -m unittest discover -s tests` runs everything.
- Engines: the browser by default; Auto moves a query to Athena when its estimated download (manifest sizes of the
  named tables in range) is above `THRESHOLD_BYTES` (250,000,000 until Task 15 measures it) or when a library query's
  engine note says so; the user can force either engine. Checks warn; they never block Run.
- Athena from the page: `POST /api/query` with body `{"sql": "..."}` and header `x-amz-content-sha256` = lowercase hex
  SHA-256 of the exact body bytes (CloudFront's signing of Lambda function URLs requires it). The API stays read-only:
  one statement starting with SELECT, WITH, SHOW, DESCRIBE or EXPLAIN, no `;`.
- Assistant: Claude on Bedrock through a tagged application inference profile; default model Opus 5.5 (copied from
  `global.anthropic.claude-opus-5-5`); cap `CapUsd` = 50 per calendar month (UTC), answers in flight counted at their
  maximum cost; at most 5 questions a minute and 2 in flight; records under `assistant/` kept forever and never served
  to the page (the password function refuses `/assistant/`).
- Prices (USD per million tokens, us-east-2, AWS Pricing API 2026-12-03), global profiles: Opus 5.5 input 4.00,
  output 20.00, cache write 5.00, cache read 0.20; Sonnet 5.5 input 2.00, output 10.00, cache write 2.50, cache read
  0.10.
- The assistant's SQL is never run without the user pressing Run and enters the editor only on "Put in the editor";
  its self-check is `EXPLAIN` where it will run, with one retry carrying the error.
- Page words (exact): tabs "Guided" and "SQL"; "SQL that will run"; "Open in SQL mode"; "Ask in plain English";
  "Put in the editor"; "✓ Checked: it compiles"; "⚠ Did not compile"; "All questions"; "Pin details"; "Open Q4" style
  buttons ("Open " + the question number).
- Publishing never deletes outside the site's own paths: `index.html`, `login.html`, `js/`, `library/`, `vendor/`.
  No `--delete` at the bucket root.

## Review Focus

- A date range with no file for a large table (before Nov 16, or a missing day): the query runs on an empty view with
  the table's columns and shows "0 rows", never a DuckDB "no files" error (Task 4 test `viewPlan` empty range).
- An Athena result with 0 rows, or more than 1,000 rows (Q2 gives 4,320): the page shows "0 rows", or every row read
  from the result CSV (Task 4 tests `runAthena` zero and large).
- The assistant's worker fails or never finishes: the page stops polling after 3 minutes with a message, and the
  question's reserved cost is released exactly once (Task 9 test `release_is_idempotent`, Task 17 test `ask timeout`).
- An old or hand-edited link (unknown question id, a filter value no longer valid): the page opens the question with
  defaults and says which values it dropped (Task 6 test `parseHash` fallbacks).
- A result arriving after the user switched question or mode: it is dropped, never drawn over the new view (Task 4
  test `Runner` stale token).

---

## Lanes and order

Task 1 runs first, alone, on `arch-redesign`. Then three lanes run in parallel. Each lane has one persistent git
worktree and branch made by the controller from `arch-redesign` after Task 1 (`git worktree add ../pma-lane-p -b
lane-p`, likewise `lane-s`, `lane-g`); every implementer in a lane works only in that folder, and a lane's tasks run
in order on its branch. Implementers use the main checkout's Python (`/Users/binoydas/Documents/GitHub/dvihaan/
PredictionMarketArb/.venv/bin/python`). The lanes are merged into `arch-redesign` in Task 15; wave 2 uses new
`lane-g2` and `lane-s2` worktrees from the merged branch, merged in Task 18.

| Lane | Tasks | Files it owns |
|---|---|---|
| P (page) | 2 → 3 → 4 → 5 → 6 → 7 → 8 | `infra/site/**` (not `js/checks.js`), `tools/wasm/**`, `research/fill_cases.json`, `research/wasm_parity.py`, `research/page_check.py`, `tests/test_site.py`, `tests/test_wasm_parity.py`, `tests/test_page_check.py`, and one line of `tests/test_infra.py` (Task 5) |
| S (server) | 9 → 10 → 11 → 12 | `infra/api/**`, `infra/stack.yaml`, `infra/deploy.sh`, `infra/update.sh`, `infra/ops.sh`, `research/assistant_eval*`, `tests/test_api.py`, `tests/test_worker.py`, `tests/test_infra.py`, `tests/test_assistant_eval.py` |
| G (guidance) | 13 → 14 | `research/site_data/**`, `research/library.py` (lint only), `tests/test_library.py`, `infra/site/js/checks.js`, `infra/site/test/checks.test.mjs`, `tests/test_site_data.py` |

Lane G's `checks.js` lives under `infra/site/` but is a new file no lane P task touches. Task 5 changes only the file
path that `tests/test_infra.py`'s format test reads, and Task 11 adds new tests to that file elsewhere, so the merge is
clean. Task 15 (Controller and Binoy) waits for all three lanes; Tasks 16 and 17 then run in parallel (wave 2), each
adding one line to `app.js` and its own CSS block to `index.html` (the controller resolves that small merge); Task 18
(Controller) closes.

## File structure

```
infra/site/index.html          frame and CSS (tabs, rail, panels)
infra/site/login.html          unchanged
infra/site/js/app.js           start-up, mode tabs, address (hash) state, shared ctx
infra/site/js/library.js       port of research/library.py parse / resolve_defaults / fill, library loading
infra/site/js/data.js          manifest: named tables, view plan, size estimate, data dates, view SQL
infra/site/js/engines.js       DuckDB-WASM, Athena by POST, EXPLAIN, engine choice, stale-result guard
infra/site/js/versions.js      pinned CDN versions (DuckDB-WASM, CodeMirror, SheetJS)
infra/site/js/results.js       results table: format, sort, filter, pages, CSV, Excel
infra/site/js/guided.js        question list, question view, filter form, live SQL, address state
infra/site/js/details.js       hover card, pinned panel, All questions page
infra/site/js/sqlmode.js       SQL mode frame and its extension slots
infra/site/js/editor.js        CodeMirror wrapper (textarea fallback)
infra/site/js/checks.js        3.J checks (pure)
infra/site/js/guide.js         3.J screens
infra/site/js/assistant.js     3.K screens
infra/site/test/*.test.mjs     node tests
infra/site_bundle.py           builds the publishable site folder
infra/api/query_api.py         the /api function (moved out of stack.yaml)
infra/api/assistant_worker.py  the assistant worker
infra/api/common.py            ids, record keys, prices, spend arithmetic shared by both
research/site_data/tables.json      table and column descriptions
research/site_data/lint_rules.json  the lint's syntax rules as data
research/wasm_parity.py        laptop DuckDB vs DuckDB-WASM on a store
research/page_check.py         headless-browser checks of a running page
research/assistant_eval.py     model comparison on real questions
research/assistant_eval_questions.json
tools/wasm/package.json        pinned DuckDB-WASM for Node (node_modules not committed)
```

---

### Task 1: Header keys for the page and the site bundle

**Files:**
- Modify: `research/library.py` (`META_KEYS`, `lint`), `research/queries/*.sql` (12 files, three header lines each)
- Create: `infra/site_bundle.py`
- Test: `tests/test_library.py`, `tests/test_site_bundle.py`

**Interfaces:**
- Produces: header keys `short`, `group`, `tests` on every query; `site_bundle.build(out_dir) -> list[str]` (written
  paths, relative); `python3 infra/site_bundle.py OUT_DIR`; bundle layout `index.html`, `login.html`, `js/*`,
  `vendor/*` (if present), `library/<file>.sql`, `library/index.json`, `library/<each file in research/site_data/>`.
- `library/index.json`: `{"queries": [{"id", "file", "title", "short", "group", "tests", "engine_note"?}, ...]}` in
  file-name order; `engine_note` (`"athena"`) comes from `research/site_data/engine_notes.json` (`{"<id>": "athena"}`)
  when that file names the query (Task 15 writes it).

- [x] **Step 1: Write the failing tests.** In `tests/test_library.py`:
  `test_every_query_has_short_group_and_tests`: for every query, `meta["short"]` is 1–3 words, `meta["group"]` in
  `("Taker gaps", "Quotes", "Maker", "Activity and data")`, `meta["tests"]` in `("claim 1", "claim 2", "both",
  "none")`; and the exact mapping below. `test_lint_requires_the_page_keys`: a query missing `group` gets a lint
  problem naming it. In `tests/test_site_bundle.py`: `test_bundle_layout` (12 `.sql` + `index.json` under `library/`,
  `index.html`, `login.html`, every `research/site_data/*.json` copied), `test_index_entries` (Q1's entry equals
  `{"id": "q01_gap_overview", "file": "q01_gap_overview.sql", "title": "Q1. Gap overview per pair", "short": "Gap
  overview", "group": "Taker gaps", "tests": "claim 1"}`), `test_no_secret_in_bundle` (no 12-digit run, no
  `cloudfront.net`, no `s3://`, no `amazonaws.com` in any bundled text file).

| Query | short | group | tests |
|---|---|---|---|
| q01 | Gap overview | Taker gaps | claim 1 |
| q02 | Gap by minute | Taker gaps | claim 1 |
| q03 | Opportunities | Taker gaps | both |
| q04 | Survival | Taker gaps | claim 2 |
| q05 | Stale quotes | Quotes | both |
| q06 | Who moves first | Quotes | claim 2 |
| q07a | Maker fills | Maker | claim 2 |
| q07b | Maker results | Maker | claim 2 |
| q07c | Baseline models | Maker | claim 2 |
| q08 | Market activity | Activity and data | claim 2 |
| q09 | Data quality | Activity and data | none |
| q10 | Pairs | Activity and data | none |

- [x] **Step 2: Run them and see them fail.** `.venv/bin/python -m unittest tests.test_library tests.test_site_bundle`
- [x] **Step 3: Implement.** Add `short`, `group`, `tests` to `META_KEYS`; the three lines go right after `-- engines:`
  in each file (`-- short: Gap overview`); the lint reports a missing or invalid one. `site_bundle.build` copies files
  (creates `research/site_data/` handling for an empty or missing folder) and writes `index.json` with
  `json.dumps(..., indent=1, ensure_ascii=False)`.
- [x] **Step 4: Run** the two test files, the full suite and `.venv/bin/python -m research.query --lint` (12 files, 0
  problems).
- [x] **Step 5: Commit** `research/library.py research/queries/*.sql infra/site_bundle.py tests/test_library.py
  tests/test_site_bundle.py` — "Page: header keys short/group/tests and the site bundle".

### Task 2 (lane P): The library in JavaScript

**Files:**
- Create: `infra/site/js/library.js`, `infra/site/test/library.test.mjs`, `tests/test_site.py`
- Modify: `research/fill_cases.json` (one new case, generated by the Python `fill`)

**Interfaces:**
- Consumes: the header format of `research/library.py` (`parse`, `resolve_defaults`, `fill`, `FillError` messages).
- Produces (ES module exports): `META_KEYS`; `class FillError extends Error`; `parse(text, path) -> Query`
  (`{id, title, meta, params, body, path}`, params `{name, kind, label, default, choices, lo, hi}`);
  `resolveDefaults(query, lastDate, firstDate) -> {name: string}`; `fill(query, values, dates, pairs, families) ->
  string`; `fillSegments(query, values, dates, pairs, families) -> [{text, param}]` (`param` null outside blanks;
  joined `text` equals `fill(...)`); `pyNumber(x) -> string`; `async loadLibrary(fetchText) -> {index, queries:
  Map<id, Query>}` (`fetchText(path)` returns text; reads `library/index.json` then each file).

- [x] **Step 1: Write the failing tests** in `infra/site/test/library.test.mjs`: `every shared fill case` (for each case
  in `research/fill_cases.json`: `fill(parse(c.query), {...resolveDefaults(...), ...c.values}, c.dates, c.pairs,
  c.families)` equals `c.expected`, or throws `FillError` with message `c.error`, exactly as `tests/test_library.py`
  `test_shared_fill_cases` runs them); `pyNumber matches Python repr` (`0.00005 → "5e-05"`, `1e16 → "1e+16"`, `0.5 →
  "0.5"`, `3 → "3"`, `0.0001 → "0.0001"`, `123456789.25 → "123456789.25"`); `fillSegments joins to fill` on Q1's real
  file; `parse every library file` (12 files from `research/queries/`, titles and param names equal Python's, read from
  a JSON the Python test writes, see Step 3). In `tests/test_site.py`: `SiteJsTest.test_node_suite` runs
  `node --test infra/site/test/` and asserts exit 0 (skip without `node`).
- [x] **Step 2: Add the R7 case.** Add one case to `research/fill_cases.json`: Q1-style `min_gap_c` = `"0.00005"`,
  expected text produced by the Python `fill` (so the Python test passes unchanged).
- [x] **Step 3: Run and see them fail.** `node --test infra/site/test/library.test.mjs`
- [x] **Step 4: Implement `library.js`.** Port the regexes and messages of `research/library.py` one for one.
  `pyNumber`: shortest round-trip digits (JS `toString` digits), printed positionally when `1e-4 <= |x| < 1e16`, else as
  Python's `repr` (`d.ddde-05`, at least two exponent digits, `e+16`); integers without a decimal point.
- [x] **Step 5: Run** `node --test infra/site/test/` and `.venv/bin/python -m unittest tests.test_site tests.test_library`.
- [x] **Step 6: Commit** — "Page: the query library in JavaScript (same results as Python on every shared case)".

### Task 3 (lane P): DuckDB-WASM parity and the version

**Files:**
- Create: `tools/wasm/package.json` (pinned candidates), `tools/wasm/run_queries.mjs`, `research/wasm_parity.py`,
  `tests/test_wasm_parity.py`, `infra/site/js/versions.js`
- Modify: `.gitignore` (`tools/wasm/node_modules/`)

**Interfaces:**
- Consumes: `library.js` (Task 2); `research.check_engines.normalize`; `tests/research_fixtures.Fixture`.
- Produces: `infra/site/js/versions.js` exporting `DUCKDB_WASM = "<version>"`, `CODEMIRROR = {...}` (filled in Task 7),
  `SHEETJS = "0.20.3"`; `python -m research.wasm_parity --source DIR [--from D --to D] [--only q01,q02]` prints one
  line per query `qNN  OK|DIFF ...` and exits 0 only when all match; `tools/wasm/run_queries.mjs STORE_DIR FROM TO
  [IDS]` prints JSON `{qid: {columns, rows}}` with rows as text in `check_engines.normalize` form.

- [x] **Step 0 (Controller, before dispatch):** `cd tools/wasm && npm install` for the candidates
  `@duckdb/duckdb-wasm@1.32.0` and the npm `latest` tag as of the run (Binoy approves the install); record both in
  `package.json` under aliases `wasm-stable` and `wasm-latest`.
- [x] **Step 1: Write the failing test** `tests/test_wasm_parity.py::test_fixture_store_matches` (skip without node or
  without `tools/wasm/node_modules`): build the hard-shapes fixture store used by `tests/test_queries_*` (enough rows for
  all 12 queries to return rows), run `research.wasm_parity` on it for each candidate, and assert every query matches
  for the version written in `versions.js`.
- [x] **Step 2: Implement** `run_queries.mjs` (Node blocking DuckDB-WASM build; views built the `library.views` way
  from the store's files: small tables all days, large `[from, to]`, `hive_partitioning`, `hive_types` and
  `union_by_name` as `READ_PARQUET`), and `wasm_parity.py` (laptop side via `library.run`; both sides normalized; first
  differing row printed like `check_engines`).
- [x] **Step 3: Choose the version.** Run both candidates; `DUCKDB_WASM` = the newest that matches on all 12. If neither
  matches, report each difference (do not change any `.sql` file); the controller rules on it (a §5.4 rule or a
  version).
- [x] **Step 4: Run** the test and the full suite.
- [x] **Step 5: Commit** — "Page: DuckDB-WASM parity check and the chosen version".

### Task 4 (lane P): Page frame, data and engines

**Files:**
- Create: `infra/site/js/app.js`, `infra/site/js/data.js`, `infra/site/js/engines.js`, `infra/site/test/data.test.mjs`,
  `infra/site/test/engines.test.mjs`
- Modify: `infra/site/index.html` (becomes the frame: header with tabs, rail, main, panels; loads `js/app.js` as a
  module; keeps today's colours and dark mode)

**Interfaces:**
- Consumes: `library.js`, `versions.js`; the manifest format (`{"generated_ms", "tables": {"books": [{"key", "date",
  "bytes", "venue"?}], "results/pair_quotes": [...], ...}}`).
- Produces: `data.js`: `SMALL_TABLES`, `LARGE_TABLES`, `namedTables(sql) -> string[]` (the nine table names appearing as
  words outside comments and string literals), `viewPlan(manifest, tables, from, to) -> {table: {keys: string[],
  empty: boolean}}` (a large table with no file in range keeps its first file's key and `empty: true`, giving a
  `WHERE false` view with its columns), `estimateBytes(manifest, tables, from, to) -> number`, `dataDates(manifest) ->
  [first, last]` (days of `results/daily_quality`), `viewSql(table, urls, plan) -> string`. `engines.js`:
  `THRESHOLD_BYTES`, `chooseEngine({bytes, note, forced}) -> "browser" | "athena"`, `class Browser {init(); ensureViews(
  manifest, tables, from, to); run(sql) -> Result; explain(sql) -> string | null}`, `runAthena(sql, {fetch, onState,
  signal}) -> Result`, `explainAthena(sql, {fetch}) -> string | null` [changed in execution (Task 17's fix): it returns
  text only for a planning error (the API's 400 or a FAILED query) and throws for anything else (429, 5xx, polling or
  network failure, cancel)], `sha256Hex(text) -> string`, `parseCsv(text) ->
  string[][]`, `class Runner {next() -> token; isCurrent(token) -> boolean}`. `Result = {columns, types, rows, engine,
  ms, scannedBytes}` (`types` are Arrow type names in the browser, `"text"` for Athena). `app.js`: `ctx = {manifest,
  library, dates, pairs, families, browser, runner, navigate(hash), mode}`.

- [x] **Step 1: Write the failing tests** (node, fake manifests and a fake `fetch`): `namedTables` (`"SELECT * FROM
  pair_quotes q JOIN pairs p ON ..."` → `["pair_quotes", "pairs"]`; a name inside `-- pair_quotes` or `'books'` is not
  counted); `viewPlan` small tables over all days, large over range, and **empty range** (from/to before the first day:
  `pair_quotes` gets `empty: true` and one key); `estimateBytes` sums only named tables in range; `chooseEngine`
  (below threshold → browser; above → athena; `note: "athena"` → athena; `forced` wins); `sha256Hex("abc")` →
  `"ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"`; `runAthena` sends `POST /api/query` with body
  `{"sql": ...}` and the header equal to `sha256Hex(body)`, polls `/api/status` until `SUCCEEDED`, reads
  `/athena-results/<id>.csv`; **zero rows** (CSV with only the header) → `rows.length === 0`; **large** (CSV of 4,320
  rows) → all 4,320 rows; `FAILED` → error with the API's reason; `parseCsv` handles quotes, doubled quotes, commas and
  newlines inside quotes; **`Runner` stale token**: a result for an older token reports `isCurrent === false`.
- [x] **Step 2: Run and see them fail.**
- [x] **Step 3: Implement.** `Browser` loads DuckDB-WASM from jsDelivr at `DUCKDB_WASM` (as today's page does), builds
  views from `viewSql` with absolute URLs on `location.origin`, rebuilds only when the plan changes; `explain` runs
  `EXPLAIN <sql>` and returns the error text or null. `app.js` loads the manifest (401 → `/login.html`), the library
  (`loadLibrary`), the data dates, then the pair and family lists from the `pairs` view (latest row per pair), and
  starts the mode named in the address (default Guided).
- [x] **Step 4: Run** `node --test infra/site/test/` and the full suite.
- [x] **Step 5: Commit** — "Page: frame, data views and both engines (Athena by POST)".

### Task 5 (lane P): Results table

**Files:**
- Create: `infra/site/js/results.js`, `infra/site/test/results.test.mjs`
- Modify: `tests/test_infra.py` (`FORMAT_TESTS` read `infra/site/js/results.js`; markers `// formatValue-begin` and
  `// formatValue-end` kept)

**Interfaces:**
- Consumes: `Result` (Task 4), `SHEETJS` (Task 3).
- Produces: `formatValue(v, type)` (today's function, moved), `sortRows(rows, col, dir, types) -> rows`,
  `filterRows(rows, text, types) -> rows`, `toCsv(columns, rows, types) -> string`, `toXlsx(columns, rows, types) ->
  Promise<Blob>`, `renderResults(container, result, {onSort, onFilter})`; pages of 1,000 rows with "Show more".

- [x] **Step 1: Write the failing tests:** `sortRows` sorts numbers as numbers whether they arrive as numbers, BigInt,
  Arrow decimals or Athena text (`"10.5"` after `"9.25"`), with empty values last in both directions; text sorts
  case-insensitively; `filterRows("oscar")` keeps rows where any formatted cell contains it, case-insensitive;
  `toCsv` quotes commas, quotes and newlines; existing `FORMAT_TESTS` pass against `results.js`.
- [x] **Step 2: Run and see them fail.** **Step 3: Implement**; `toXlsx` imports SheetJS from
  `https://cdn.sheetjs.com/xlsx-0.20.3/package/xlsx.mjs` on first use and writes formatted values (numbers as numbers).
- [x] **Step 4: Run** node tests and `tests.test_infra`. **Step 5: Commit** — "Page: results table (sort, filter,
  pages, CSV, Excel)".

### Task 6 (lane P): Guided mode and question details

**Files:**
- Create: `infra/site/js/guided.js`, `infra/site/js/details.js`, `infra/site/test/guided.test.mjs`,
  `infra/site/test/details.test.mjs`
- Modify: `infra/site/index.html` (CSS for rail, card, panel)

**Interfaces:**
- Consumes: `ctx` (Task 4), `fillSegments`, `resolveDefaults` (Task 2), `renderResults` (Task 5), `chooseEngine`,
  `estimateBytes`.
- Produces: `mountGuided(root, ctx)`; `groupQueries(index) -> [{group, items: [{id, short, title}]}]` (groups in the
  order Taker gaps, Quotes, Maker, Activity and data); `hashFor(qid, values) -> string` (`#guided/q01_gap_overview?
  from=2026-11-26&to=2026-12-02&...`, only values that differ from the defaults); `parseHash(hash, library, dates,
  pairs, families) -> {mode, qid, values, dropped: string[]}`; `cardModel(query, entry) -> {number, title, asks, why,
  tests, row, filters: string[], caveats: string[], data, engines}`; `splitSentences(text) -> string[]`;
  `mountDetails(root, ctx)`; `ctx.openInSql(sql)` is called by "Open in SQL mode".

- [x] **Step 1: Write the failing tests:** `groupQueries` on the real `library/index.json` gives 4 groups with 4, 2, 3, 3
  items; `hashFor`/`parseHash` round-trip Q1 with two changed filters; **fallbacks**: an unknown id opens Q1 with
  `dropped` naming it, an invalid value (a pair no longer in the list, a date outside the data, `min_gap_c=abc`) opens
  the question with that filter at its default and `dropped` naming the filter; `cardModel` on Q4 gives `tests: "claim
  2"`, `row: "one pair"`, 10 caveat sentences, filters listing the six labels; `splitSentences` does not split on
  decimals (`"0.5¢"`) or `"e.g."`.
- [x] **Step 2: Run and see them fail.**
- [x] **Step 3: Implement** the screens as mocked (layout A): the rail; the question's title, asks, "Why it matters ▸",
  "Caveats (n) ▸", "One row = ..."; a filter form generated from the params (date inputs limited to the data dates,
  `choice` selects, `number` inputs with lo/hi, pair and family selects with "all" only when the default is `all`, text
  inputs); "SQL that will run" built from `fillSegments` with filled values in `<mark>`, updated on every change (a
  fill error shown under the form and Run disabled); Run, the engine line ("Your browser · reads about N MB" or "Athena"
  with a switch); results; "Open in SQL mode"; the address updated on every change. Details: hover card after 300 ms on
  hover or keyboard focus (asks, why, the claim, one row is, filters, first caveat, "Open Qn", "Pin details"); the
  pinned panel (everything, follows the hovered or open question, ✕ closes); ⓘ opens the panel on touch screens; "All
  questions" page with every card and a search over title, asks and why. Results draw only if
  `ctx.runner.isCurrent(token)`.
- [x] **Step 4: Run** node tests and the full suite. **Step 5: Commit** — "Page: guided mode and question details".

### Task 7 (lane P): SQL mode and the editor

**Files:**
- Create: `infra/site/js/sqlmode.js`, `infra/site/js/editor.js`, `infra/site/test/sqlmode.test.mjs`; possibly
  `infra/site/vendor/codemirror.js` (see Global Constraints)
- Modify: `infra/site/js/versions.js` (`CODEMIRROR` pins), `infra/site/js/app.js` (mode switch)

**Interfaces:**
- Consumes: `ctx`, `namedTables`, `estimateBytes`, `chooseEngine`, `Browser`, `runAthena`, `renderResults`.
- Produces: `mountSqlMode(root, ctx) -> SqlMode` with `getSql()`, `setSql(text)` (one undoable change), `insertAtCursor(
  text)`, `onChange(fn)`, `mountPanel(slot, element)` for slots `"left"`, `"above"`, `"below"`, `setCompletionSource(fn)`
  (CodeMirror completion source, used by Task 16), `focusAsk()` (no-op until Task 17 mounts the box), `dataRange() ->
  {from, to}`; `ctx.openInSql(sql)` switches to SQL mode with `sql` in the editor. `editor.js`: `createEditor(el,
  {doc, onChange}) -> {getDoc, setDoc, insert, undo, setCompletionSource}` (a textarea with the same methods if
  CodeMirror fails to load).

- [x] **Step 1: Write the failing tests** for the pure parts: the data range defaults to the last 7 data days;
  `setSql` then `undo` restores the previous text (on the textarea fallback, run in node); the engine control's Auto
  choice follows `chooseEngine` with the named tables of the current SQL.
- [x] **Step 2: Spike the editor load:** load CodeMirror 6 (`codemirror`, `@codemirror/lang-sql`,
  `@codemirror/autocomplete`) as pinned `+esm` modules; if the browser console shows a duplicate `@codemirror/state`
  error, make `vendor/codemirror.js` once (`npx esbuild --bundle --format=esm`, exact versions) and note the command
  at the top of the file. Record the pins in `versions.js`.
- [x] **Step 3: Implement** the SQL tab as mocked: slots left / above / below, the editor, data range (From/To), Run,
  engine control (Auto / Browser / Athena), results; "Open in SQL mode" lands here.
- [x] **Step 4: Run** node tests and the full suite. **Step 5: Commit** — "Page: SQL mode with the editor and its
  extension slots".

### Task 8 (lane P): Page checks in a headless browser

**Files:**
- Create: `research/page_check.py`, `tests/test_page_check.py`

**Interfaces:**
- Consumes: the built bundle (`infra/site_bundle.py`), a store folder with `curated/manifest.json`, the page's DOM ids
  (read them from Tasks 4–7's code).
- Produces: `python -m research.page_check --url URL [--password-from-ssm NAME] [--only q01,...] [--from D --to D]`:
  signs in (password read by the script, held in memory, never printed), runs each library query in guided mode with
  its defaults on the chosen engine, and prints per query: rows, the result as `check_engines.normalize` text hash,
  browser time, peak JS heap (CDP `Performance.getMetrics` `JSHeapUsedSize`, sampled) and the download size; `--engine
  athena` runs Q3 and Q6 on Athena. `serve_local(store_dir, bundle_dir) -> url` serves a bundle plus a store over HTTP
  with no password, for tests.

- [x] **Step 0 (Controller, before dispatch):** install Playwright in the venv and Chromium (`pip install
  playwright==<pinned>`; `playwright install chromium`; Binoy approves); add the pin to `requirements-dev.txt`.
- [x] **Step 1: Write the failing test** `tests/test_page_check.py::test_local_page_matches_laptop` (skip without
  Playwright or network): fixture store + a manifest written for it, bundle built to a temp folder, served locally; for
  Q1, Q3, Q9 and Q10 the page's result equals `library.run`'s (normalized); and an end-to-end check of the Review Focus
  "stale link" case (open `#guided/q99_nope` → Q1 shown with the dropped note).
- [x] **Step 2: Implement**, **Step 3: Run**, **Step 4: Commit** — "Page: headless-browser checks (local and live)".

### Task 9 (lane S): The API function in a file: POST, ask, answer

**Files:**
- Create: `infra/api/query_api.py`, `infra/api/common.py`, `tests/test_api.py`

**Interfaces:**
- Produces (HTTP, through CloudFront `/api/*`):
  - `GET /api/query?sql=` (kept), `POST /api/query` body `{"sql"}` → `{"id"}`; `GET /api/status?id=`,
    `/api/results?id=`, `/api/cancel?id=` unchanged from today's inline code.
  - `POST /api/ask` body `{"question": 1–2,000 chars, "engine": "both" | "browser" | "athena", "editor_sql": string |
    null (≤ 20,000), "retry_of": id | null, "error": string | null (≤ 2,000)}` → `200 {"id"}`; `429 {"error"}` (rate:
    5 a minute or 2 in flight); `402 {"error", "cap_usd", "month_spent_usd"}` (cap); `400 {"error"}` (bad body).
  - `GET /api/answer?id=` → `{"state": "pending" | "done" | "error", "answer": {"sql", "explanation", "engine"} | null,
    "error", "model", "ms", "cost_usd", "month_spent_usd", "cap_usd"}`.
- `common.py`: `new_id(now) -> "YYYYMMDD-<32 hex>"`, `record_key(id) -> "assistant/YYYY/MM/DD/<id>.json"`,
  `PRICES = {"opus-5-5": {...}, "sonnet-5-5": {...}}` (Global Constraints values), `cost_usd(model, usage) -> float`
  (usage: `input`, `output`, `cache_read`, `cache_write` tokens), `MAX_INPUT_TOKENS = 60000`, `MAX_OUTPUT_TOKENS =
  4000`, `max_cost_usd(model) -> float` (both maxima at the uncached input price: $0.32 for Opus 5.5) [changed in
  execution: §6.11 R25 — 12,000 output tokens, Opus maximum $0.54, Sonnet $0.27; §6.11 R6 — the input is priced at the
  higher of the input and cache-write prices], `micros(usd) ->
  int`.
- Spend table (DynamoDB, key `pk`): item `month#YYYY-MM` with `committed_micros` (spent plus reserved), `spent_micros`,
  `inflight`; item `minute#YYYY-MM-DDTHH:MM` with `asks` and `ttl`; item `ask#<id>` with `max_micros` and `ttl`.
- Environment: `WORKGROUP`, `DATABASE`, `MAX_RUNNING` (as today), `BUCKET`, `SPEND_TABLE`, `WORKER_FUNCTION`,
  `CAP_USD`, `MODEL` (`opus-5-5`).

The spend algorithm (not determined by the tests alone):

```
ask:    limit = cap_micros - max_micros
        UpdateItem minute#now  ADD asks 1            IF attribute_not_exists(asks) OR asks < 5          (else 429)
        UpdateItem month#now   ADD committed_micros :max, inflight 1
                               IF (attribute_not_exists(committed_micros) OR committed_micros <= :limit)
                                  AND (attribute_not_exists(inflight) OR inflight < 2)                    (else 402 or 429)
        PutItem ask#id {max_micros}; put the record (state pending); invoke the worker (Event)
release(id, actual_micros or 0):   DeleteItem ask#id IF attribute_exists(pk) RETURN ALL_OLD   -- only one caller wins
        winner: UpdateItem month#(id's month) ADD committed_micros (actual - max), spent_micros actual, inflight -1
```

- [x] **Step 1: Write the failing tests** with fake Athena, S3, DynamoDB and Lambda clients injected into a
  `handler(event, context, clients=None)`: `post_query_reads_json_body`; `query_rejects_two_statements_and_writes`
  (`DROP TABLE x`, `SELECT 1; SELECT 2` → 400, today's message); `ask_happy_path` (record written at `record_key(id)`
  with state pending, worker invoked with `{"id"}`, reservation equals `max_cost_usd`); `ask_rate_limit` (6th in one
  minute → 429); `ask_two_in_flight` (3rd → 429); `ask_cap` (`committed` at $49.90 with max $0.32 [now $0.54, §6.11 R25] →
  402 with `cap_usd` 50); `release_is_idempotent` (two releases of one id adjust the month once); `answer_pending_times_out`
  (pending for more than 5 minutes → state `error`, "The assistant did not answer in time", reservation released);
  `answer_unknown_id` → 404; `bad_body` (non-JSON, question too long, wrong engine) → 400.
- [x] **Step 2: Run and see them fail.** **Step 3: Implement** (port today's inline code without behaviour change for
  the GET endpoints). **Step 4: Run** `tests.test_api` and the full suite. **Step 5: Commit** — "Assistant: API
  function in a file with POST queries, ask and answer, spend and rate limits".

### Task 10 (lane S): The assistant worker

**Files:**
- Create: `infra/api/assistant_worker.py`, `tests/test_worker.py`

**Interfaces:**
- Consumes: `common.py`, the record and spend formats (Task 9); the site's `library/index.json`, `library/*.sql`,
  `library/tables.json`, `library/lint_rules.json` (read from the bucket, cached per container).
- Produces: `handler({"id"}, context, clients=None)`; `build_request(question, engine, editor_sql, retry, library,
  tables, rules, model_id) -> dict` (Converse request: `system` = static part ending with a `cachePoint`, `messages` =
  the question, `toolConfig` with one tool `answer` `{sql: string, explanation: string, engine: "both" | "duckdb" |
  "athena"}` and `toolChoice` forcing it, `inferenceConfig.maxTokens` 4,000 [changed in execution: §6.11 R25 —
  `toolChoice` auto, since these models can't be forced to use a tool, and `maxTokens` 12,000, $0.54 for Opus]);
  `parse_answer(response) -> {sql,
  explanation, engine}`; the model id for each name comes from the environment (`OPUS_PROFILE_ARN`,
  `SONNET_PROFILE_ARN`); other environment: `BUCKET`, `SPEND_TABLE`, `MODEL`, `CAP_USD`.
- The static system part holds: the role (writes one SQL query for the research data, read-only); `tables.json`
  rendered as text; every library query (header and body) as examples; the §5.4 rules; the dialect note for the chosen
  engine ("both": the §5.4 portable subset). The question part holds the question, the engine, the editor's SQL if
  any, and for a retry the previous SQL and its error.

- [x] **Step 1: Write the failing tests** (fake S3, DynamoDB, Bedrock): `build_request` puts the `cachePoint` after the
  static part and the question only in `messages`; on the real library and `tables.json` the whole request is at most
  `MAX_INPUT_TOKENS` × 3 characters; includes the retry's SQL and error when given; `handler_done`
  (record becomes `done` with the answer, usage, `cost_usd = cost_usd(model, usage)`, and the release adjusts the month
  by actual minus max); `handler_bedrock_error` (record `error` with the message, reservation released, nothing
  charged); `handler_no_tool_use` (a text-only reply → `error`, "The assistant gave no SQL"); the worker never calls
  Athena (the fake Athena client must stay unused).
- [x] **Step 2: Run and see them fail.** **Step 3: Implement.** **Step 4: Run.** **Step 5: Commit** — "Assistant: the
  worker (prompt, Bedrock, records, spend)".

### Task 11 (lane S): Stack, deploy and ops

**Files:**
- Modify: `infra/stack.yaml`, `infra/deploy.sh`, `infra/update.sh`, `infra/ops.sh`, `tests/test_infra.py`

**Interfaces:**
- Consumes: `infra/api/*` (Tasks 9–10), `infra/site_bundle.py` (Task 1).
- Produces: stack resources and parameters below; `infra/update.sh site` (build the bundle, upload `index.html` and
  `login.html` with `cp`, sync `js/`, `library/`, `vendor/` each with `--delete` under its own prefix, content types:
  `.html` `text/html; charset=utf-8`, `.js`/`.mjs` `text/javascript`, `.json` `application/json`, `.sql`
  `text/plain; charset=utf-8`; all `no-cache`); `infra/ops.sh assistant [N]` (last N records: time, model, cost,
  state, the question's first 80 characters).

Stack changes:
- `QueryFunction` code from `infra/api/` (`Code: api/`, packaged by `aws cloudformation package` in `deploy.sh` into
  the data bucket under `code/lambda/`), handler `query_api.handler`, new environment variables (Task 9), permissions
  added: `s3:PutObject`/`GetObject` on `assistant/*`, `dynamodb:UpdateItem`/`DeleteItem`/`PutItem`/`GetItem` on the
  spend table, `lambda:InvokeFunction` on the worker.
- `AssistantWorker` function (python3.12, arm64, 512 MB, timeout 180 s, handler `assistant_worker.handler`, same
  package, environment as Task 10 with the two profiles' ARNs); permissions: `bedrock:InvokeModel` on the application inference profiles and the foundation models they
  route to (`arn:aws:bedrock:*::foundation-model/anthropic.claude-opus-5-5`, `.../anthropic.claude-sonnet-5-5`),
  `s3:GetObject` on `library/*`, `s3:GetObject`/`PutObject` on `assistant/*`, the same DynamoDB actions; its log group
  (14 days).
- `AssistantSpendTable` (DynamoDB, on-demand, key `pk` string, TTL on `ttl`).
- `AssistantOpusProfile` and `AssistantSonnetProfile` (`AWS::Bedrock::ApplicationInferenceProfile`, copied from
  `global.anthropic.claude-opus-5-5` and `global.anthropic.claude-sonnet-5-5`, tagged like every resource).
- Parameters `AssistantCapUsd` (default 50) and `AssistantModel` (`opus-5-5` | `sonnet-5-5`, default `opus-5-5`);
  `BudgetAmount` default 70.
- `/api/*` behaviour: `AllowedMethods: [GET, HEAD, OPTIONS, PUT, POST, PATCH, DELETE]`, `CachedMethods: [GET, HEAD]`.
- `AuthFunction`: a request whose path starts with `/assistant/` gets 403 whatever the password.

- [x] **Step 0 (Controller, before dispatch):** check that an application inference profile can copy the global Opus
  5.5 profile in us-east-2 (create one with the CLI, call it once, delete it; Binoy approves the create and delete).
  If it can't, the task uses the fallback in design §6.2 (a Bedrock budget) and the worker calls the global profile.
- [x] **Step 1: Write the failing tests** in `tests/test_infra.py`: `/api/*` allows POST and caches only GET/HEAD;
  `AuthFunction` (node, existing harness) answers 403 for `/assistant/2026/12/03/x.json` with a good password and
  still passes `/curated/...`; the worker's Bedrock permission names only the two profiles and the two foundation
  models; `BudgetAmount` default 70; `AssistantCapUsd` default 50; every new taggable resource carries the project
  tags; `deploy.sh` runs `cloudformation package`; `update.sh site` never passes `--delete` with the bucket root as the
  destination (text check on the script); `cfn-lint infra/stack.yaml` passes.
- [x] **Step 2: Run and see them fail.** **Step 3: Implement.** **Step 4: Run** `tests.test_infra`, cfn-lint and the full
  suite. **Step 5: Commit** — "Assistant and page: stack, deploy, update.sh site and ops.sh assistant".

### Task 12 (lane S): Model comparison script

**Files:**
- Create: `research/assistant_eval.py`, `research/assistant_eval_questions.json`, `tests/test_assistant_eval.py`

**Interfaces:**
- Consumes: `assistant_worker.build_request`, `parse_answer`; `research.library` (laptop views over a local store for
  `EXPLAIN`).
- Produces: `python -m research.assistant_eval --source DIR --models opus-5-5,sonnet-5-5 [--only N] --out CSV`: for each
  question and model, the first answer, `EXPLAIN` on the laptop's DuckDB, one retry with the error if it fails, and a
  row `question, model, compiled_first, compiled_after_retry, seconds, input_tokens, output_tokens, cost_usd, sql`.
  The Bedrock client is created from the default AWS profile and region `us-east-2`.
- Questions (20): Q1–Q10 asked in plain words without naming the query (e.g. "Which pairs most often had a gap after
  fees last week?"), the five points of RESEARCH_QUESTIONS.md §7, and five of the shapes in §6.4's mockup ("Which pairs
  had a tradable gap for more than an hour in total last week, and how big did it get?").

- [x] **Step 1: Write the failing test** with a fake Bedrock client returning a fixed tool answer: the CSV has one row
  per question and model, a failing `EXPLAIN` triggers exactly one retry carrying the error, costs come from
  `common.cost_usd`.
- [x] **Step 2–4:** implement, run, commit — "Assistant: model comparison script and questions".
- [x] **Step 5 (Controller):** run it on the warm local cache for both models (about $2–5); read every SQL and mark
  whether it answers its question; write the table (compile first try, after retry, answered, median seconds, cost per
  question, per model) into design §6 and bring the model choice to Binoy.

### Task 13 (lane G): Table and column descriptions

**Files:**
- Create: `research/site_data/tables.json`, `tests/test_site_data.py`

**Interfaces:**
- Produces: `{"tables": [{"name", "description", "size": "large" | "small", "partitions": [...], "columns": [{"name",
  "type", "description"}]}]}` for the nine Glue tables, descriptions in plain words from design §3.3 and the analyses'
  docs (one sentence each; units and edge cases stated, e.g. "`gap_pyes_kno_c`: gap after fees in cents per contract
  for Polymarket YES + Kalshi NO; empty when either side is missing").

- [x] **Step 1: Write the failing test** `test_tables_json_covers_glue`: parse `infra/stack.yaml`'s Glue tables (the
  existing YAML loader in `tests/test_infra.py`); every table's columns and partition keys appear in `tables.json` with
  the same type family and a non-empty description; no extra tables or columns; `size` is `large` exactly for
  `pair_quotes`, `trades`, `coverage`, `books`.
- [x] **Step 2–4:** write the file, run, commit — "Guidance: table and column descriptions".

### Task 14 (lane G): Lint rules as data and the page's checks

**Files:**
- Create: `research/site_data/lint_rules.json`, `infra/site/js/checks.js`, `infra/site/test/checks.test.mjs`
- Modify: `research/library.py` (`FORBIDDEN` and the frame rule read from the JSON; a new rule: a division whose
  denominator is neither a number literal nor wrapped in `nullif(`), `tests/test_library.py`

**Interfaces:**
- Produces: `lint_rules.json` `{"forbidden": [{"pattern", "flags", "message"}], "moving_frame": {...}, "no_nullif":
  {...}}` (JS-compatible regex syntax); `checks.js`: `checkSql(sql, {tables, estimate, engine}) -> [{level: "ok" |
  "warn", line: number | null, rule, message}]` with rules: `date_filter` (a large table named without a `date`
  condition: warn; with one: ok, with the estimated size), `engine` (the estimate's engine), `athena_only_fails`
  (alias used in `HAVING`, `QUALIFY`, `::`, and the §5.4 rule-1 list: warn that Athena can't run it), `frame`,
  `nullif`, `greatest_least` (an argument not wrapped in `coalesce`).

- [x] **Step 1: Write the failing tests:** Python lint still reports 0 problems on all 12 library files and the same
  problems as before on every existing lint test; the new `nullif` rule flags `x / y` and passes `x / 3600000.0` and
  `x / nullif(y, 0)`; node tests run each `checkSql` rule on the mockup's SQL (alias in `HAVING` → warn on line 9;
  `greatest(gap_pyes_kno_c, gap_pno_kyes_c)` → warn on line 5; `pair_quotes` with `date BETWEEN` → ok) and on a
  `books` query without a date filter → warn.
- [x] **Step 2–4:** implement, run (node tests and the full suite), commit — "Guidance: lint rules as data, the page's
  SQL checks".

### Task 15 (Controller with Binoy): Deploy, publish and check the base page

- [x] **Step 1:** merge `lane-p`, `lane-s` and `lane-g` into `arch-redesign`; full suite green; remove the three
  worktrees.
- [x] **Step 2 (Binoy):** `PLAN_ONLY=1 infra/deploy.sh` to see the change set, then `infra/deploy.sh`.
- [x] **Step 3:** `infra/update.sh site`; open the page; then `research.page_check` on the live page (password from SSM in
  memory): all 12 queries with defaults on the browser engine and Q3, Q6 on Athena; compare with `research.query` on
  the laptop (same text) and `research.wasm_parity` on the warm cache.
- [x] **Step 4:** measure download, time and peak heap per query; set `THRESHOLD_BYTES` and any per-query engine note
  (`research/site_data/engine_notes.json`, a small change dispatched to an implementer with its review), republish; write the measurements and the
  rule into design §6.
- [x] **Step 5:** tell Binoy what changed on the page and bring the Task 12 model choice; ledger the answer.

### Task 16 (wave 2, lane G): Guidance screens

**Files:**
- Create: `infra/site/js/guide.js`, `infra/site/test/guide.test.mjs`
- Modify: `infra/site/js/app.js` (one line mounting the guide), `infra/site/index.html` (CSS)

**Interfaces:**
- Consumes: `SqlMode` (Task 7) slots `left` and `below`, `insertAtCursor`, `setSql`, `setCompletionSource`,
  `onChange`; `tables.json`; `checkSql` (Task 14); `estimateBytes`; `loadLibrary`/`fill`/`resolveDefaults`.
- Produces: `mountGuide(sqlMode, ctx)`; `BLOCKS` (exactly: "Date filter" `date BETWEEN DATE '${from}' AND DATE
  '${to}'`, "Read-close pairs only" `pair_id IN (SELECT pair_id FROM pairs WHERE rule_status = 'read-close')`, "Pair
  names" `LEFT JOIN (SELECT pair_id, max(kalshi_question) AS kalshi_question FROM pairs GROUP BY pair_id) n USING
  (pair_id)`, "Per-minute buckets" the Q2 minute expression, "Share of time" `100.0 * sum(CASE WHEN ${condition}
  THEN dur_ms ELSE 0 END) / nullif(sum(dur_ms), 0)`); `completions(tablesJson) -> [{label, type, detail, info}]`;
  `sizePerDay(manifest, table) -> number`.

- [x] **Step 1: Write the failing tests:** `completions` lists every table and column once with its description as
  `info`; `sizePerDay` is the mean bytes per day over the manifest; "Start from a question" yields the library query
  filled with its defaults (same text as `fill`); each block's text, with the data range substituted for `${from}` and
  `${to}`.
- [x] **Step 2: Implement** as mocked: search box over tables and columns; "Start from a question"; building blocks
  (CodeMirror snippets with fields where available, plain inserts otherwise); the tables list with descriptions and
  sizes, a table expanding to its columns, click to insert; autocomplete with descriptions; checks under the editor
  (debounced 400 ms, from `checkSql`).
- [x] **Step 3–4:** run, commit — "Guidance: tables panel, starting points, building blocks, autocomplete, checks".

### Task 17 (wave 2, lane S): Assistant screens

**Files:**
- Create: `infra/site/js/assistant.js`, `infra/site/test/assistant.test.mjs`
- Modify: `infra/site/js/app.js` (one line mounting the assistant), `infra/site/js/guided.js` (the "Ask in plain
  English" link), `infra/site/index.html` (CSS)

**Interfaces:**
- Consumes: `/api/ask`, `/api/answer` (Task 9); `sha256Hex`, `Browser.explain`, `explainAthena` (Task 4); `SqlMode`
  slot `above`, `setSql`, `focusAsk`.
- Produces: `mountAssistant(sqlMode, ctx)`; `askFlow({question, engine, editorSql, api, explain, onState, now}) ->
  {answer, check: {ok, error}, ids}` (pure flow, injectable `api` and `explain`).

- [x] **Step 1: Write the failing tests** with a fake API and explain: compiles first time → `check.ok`, one ask;
  fails then compiles → exactly two asks, the second carrying `retry_of` and the error; fails twice → `check.ok ===
  false` with the second error, no third ask; **ask timeout** (answer pending past 3 minutes) → error "The assistant
  did not answer in time", polling stops; `402` → the cap message with `cap_usd` and the month's spend; `429` → "Too
  many questions just now; try again in a minute"; the answer never reaches the editor without "Put in the editor".
- [x] **Step 2: Implement** as mocked: the box above the editor, "Ask", progress with elapsed seconds and Cancel (stops
  polling), the answer card (explanation, "✓ Checked: it compiles" or "⚠ Did not compile" with the error, "Put in the
  editor", "Explain more" re-asks for a longer explanation of the same SQL), the line "Claude on Bedrock · N s · this
  month $X of $50"; from guided mode, "Ask in plain English" opens SQL mode with the box focused and the question's
  filled SQL sent as `editor_sql`. Engine for the ask: the engine control's value (`Auto` → `both`).
- [x] **Step 3–4:** run, commit — "Assistant: the ask box, self-check and spend line".

### Task 18 (Controller): Publish, check 3.J and 3.K, close

- [ ] **Step 1:** merge `lane-g2` and `lane-s2`; full suite green; remove the worktrees; `infra/update.sh site`.
- [ ] **Step 2:** live checks: the guidance on five hand-written queries (checks fire as in Task 14's tests); the
  assistant on the 20 eval questions through the page (`page_check` or by hand), recording compile rates, time and
  cost; a low-cap check (set the month's `committed_micros` to $49.95, ask once → refused with the cap message; restore
  the item); the rate limit (6 quick asks → the sixth refused).
- [ ] **Step 3:** budget: after a day of use, confirm in Cost Explorer that the assistant's spend carries the project
  tag; if not, bring the fallback (a separate Bedrock budget) to Binoy.
- [ ] **Step 4:** docs: design §6 results (checks, measurements, model, costs), TASKS.md (3.I, 3.J, 3.K done, decisions),
  README (the page's two modes, `update.sh site`, `ops.sh assistant`), the plan's progress line.
- [ ] **Step 5:** whole-branch review and finishing (subagent-driven development's final review).
