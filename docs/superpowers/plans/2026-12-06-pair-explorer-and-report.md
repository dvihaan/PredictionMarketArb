# Pair Explorer and Daily Report (Stage 3.M) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Two new views on the research page: a pair explorer (one pair's prices on both venues and the gap after fees
over time, with Q3 opportunities, Q7a maker fills, trades, holes and suspect stretches marked) and a daily report (one
day's library questions plus a 14-day strip), with links between them and Guided mode.

**Architecture:** Plain ES modules, no build step, as the page is today. Every number comes from a library question,
filled with `js/library.js` `fill` and run with Guided's run protocol. The explorer adds five small reads of
`pair_quotes`, `trades` and `pairs`, written as header-format queries and filled the same way. Pure modules shape the
data and are tested in Node; ECharts draws the charts. Q3 gains an `end_utc` column so whole opportunities can be
shaded.

**Tech Stack:** JavaScript ES modules; ECharts 6.1.0 from jsDelivr; DuckDB-WASM (already pinned); `node --test`; Python
`unittest` for the library and guide tests.

**Spec:** `docs/RESEARCH_PAGE_DESIGN.md` §8 (approved by Binoy 2026-12-06). The mockup is
`docs/mockups/2026-12-06-explorer-and-report.html`; where it and §8 differ, §8 wins (§8.4 lists the differences).

**Progress:** done 2026-12-06; merged to `main` locally 2026-12-06 (fast-forward, on Binoy's go; Binoy pushes). Tasks 1–6 built and reviewed (dabd56a..6ad9154); Task 7: Q3 on Athena and in WASM, the explorer's reads on real data, published, the live walk (every number matches the laptop library); Task 8: Binoy's look (axes fit the zoomed view), the final review (opus: two Important) and its fix wave (02d144d..8a7b2d1, all 13 findings addressed), republished and re-checked live; results and rulings in design §8.11, §8.12; TASKS 3.M done.

## Global Constraints

- ECharts version `6.1.0`, imported from `https://cdn.jsdelivr.net/npm/echarts@6.1.0/dist/echarts.esm.min.mjs`, only
  when the explorer or report first opens. The version lives in `infra/site/js/versions.js` as `ECHARTS`.
- Tabs, in order: `Guided` · `Pair explorer` · `Daily report` · `SQL`. Addresses: `#explorer`, `#explorer/<pair>?…`,
  `#report`, `#report/<day>?…`. Filter names in addresses are the questions' own: `from`, `to`, `direction`,
  `include_suspect`, `include_incomplete`.
- The page's words for the questions' filters: `Direction` (`both`, `P_YES+K_NO`, `P_NO+K_YES`), `Include suspect rows`,
  `Include incomplete days` (both `no` by default).
- Explorer: browser only; From and To at most 7 days apart; the download estimate must stay under `THRESHOLD_BYTES`
  (`js/engines.js`, 50 MB), or the view says "Choose fewer days". It never moves to Athena.
- Explorer detail rule: draw every change when the visible window is at most 2 hours (7,200,000 ms), or when the whole
  range has at most 50,000 rows of the pair. Otherwise draw one point a minute: the gap from Q2 and the prices at the
  minute's last recorded instant.
- Holes (`covered` false) and suspect rows are always drawn hatched, with no toggle. A suspect row's gap is drawn only
  with `include_suspect=yes`. A minute with no recorded time is a break, never 0.
- Layers use their questions' defaults: Q3 with budget `1k`; Q7a with `pessimistic` and `1000` ms. Labels use those
  words.
- Trades are drawn at the venue's own time (`trades.ts_ms`); prices and gaps at our receive time (`pair_quotes.ts_ms`).
  The legend says which clock each layer uses.
- Report sections, in order: Q9; Q3 (sorted by `profit`, descending, with "Explore ▸"); Q4 (its own order); Q1 (sorted
  by `max_gap_c`, descending, with "Explore ▸"); Q7b (sorted by `profit`, descending); Q7c (sorted by `profit`,
  descending). Each runs with From = To = the day and every other filter at its default, except
  `include_incomplete`, which follows the report's switch.
- Strip: the 14 days ending on the chosen day. The bars are Q3's rows, Q3's rows with `actionable` true, the sum of
  Q7b's `profit`, and the lower of Q9's two `feed_up_hours`. Each day's value equals what that day's report shows with
  the same switch.
- An incomplete day with the switch off gets a banner with Q9's `incomplete_reason` and a pointer to the switch. Tiles
  show "—", and the strip bars are grey hatched placeholders with no number.
- Not in the report: Q2, Q5, Q6, Q7a, Q8, Q10. A note at the bottom says so.
- Colours come from CSS variables in `infra/site/index.html`, defined for light and dark.
- No stack change. Publishing is `infra/update.sh site`, run by the controller.
- Implementers run no AWS commands and make no requests to the live site.
- Commits: `git add` by path. No `Co-Authored-By` line and no Claude or AI attribution. Never push.
- The repository is public: no address, bucket, account id, password or email in any file.

## Review Focus

- **Q3's `start_utc`, `end_utc` and Q7a's `fill_utc`** are text like `2026-11-29 00:17:17`. JavaScript's `Date` reads
  that form as local time in some engines, which moves every mark by the time-zone offset. They must be read as UTC.
  → Task 2, `utcMs` test.
- **An opportunity that started the day before From** and runs into the range. Its episodes show on the chart, but Q3
  filters on the start day, so it would be unshaded. → Task 2: `layerValues` asks Q3 from the day before From (not
  before the first data day), and `opportunitySpans` clips spans to the range; both are tested.
- **A pair with no rows in the range** (a resolved market, e.g. the Taiwan mayors after 2026-11-28). The view should
  say "No recorded prices for this pair in these days" with the pair's first and last day, not show an empty chart or
  an error. → Task 4 test.
- **A new Draw, zoom, day or tab while reads are still running.** An older result must never be drawn over a newer
  one, and the report must never put the old day's section into the new day. → Task 4 and Task 5 tests with a fake
  browser whose results arrive late.
- **A hand-edited or old address:** an unknown pair, dates outside the data, To before From, more than 7 days. The
  unusable parts should be dropped with a notice, as Guided does, and the view should open with defaults. → Task 2
  (`parseExplorerHash`) and Task 5 (`parseReportHash`) tests.

---

### Task 1: Q3's `end_utc` (and Q9's header wording)

**Files:**
- Modify: `research/queries/q03_opportunities.sql` (column list, caveats), `research/queries/q09_data_quality.sql`
  (header line 6)
- Modify: `docs/RESEARCH_GUIDE.md` (the Q3 column list near line 313)
- Test: `tests/test_queries_episodes.py`, `tests/test_wasm_parity.py` (only if its fixture needs a shape for the new
  column)

**Interfaces:**
- Produces: Q3's result columns are `start_utc, end_utc, date, pair_id, direction, …` (unchanged after that).
  `end_utc` is UTC text `yyyy-mm-dd hh:mm:ss`: the latest end (start plus duration) of the opportunity's episodes,
  rounded **up** to the whole second. An end exactly at midnight is the next day's `00:00:00`.

- [x] **Step 1: Write the failing tests** in `tests/test_queries_episodes.py`. Add `"end_utc"` after `"start_utc"` in
  `Q03_COLUMNS` and fix any index-based assertions it shifts. Add these tests, building episodes with the file's
  existing helpers:
  - `test_end_utc_is_the_end_of_the_last_episode`: two episodes of one opportunity, split by a 60 s recorder gap
    (`2026-11-20 10:00:00`, 30.2 s, and `2026-11-20 10:01:30`, 10.5 s). Expect `end_utc == "2026-11-20 10:01:41"` and
    `duration_s == Decimal("40.7")`.
  - `test_end_utc_at_midnight_is_the_next_day`: one episode at `2026-11-20 23:59:50`, 10.0 s, `end_reason`
    `midnight`, not continued. Expect `"2026-11-21 00:00:00"`.
  - `test_end_utc_follows_a_chain_across_midnight`: `2026-11-20 23:59:00` for 60.0 s (`midnight`), then a continuing
    episode `2026-11-21 00:00:00` for 5.2 s. Expect one row with `end_utc == "2026-11-21 00:00:06"`.
- [x] **Step 2: Run** `.venv/bin/python -m unittest tests.test_queries_episodes -v`. Expect the new tests and the
  column check to FAIL.
- [x] **Step 3: Implement** `end_utc` in Q3.
  - Episodes never cross midnight: each ends by its own day's midnight.
  - So the end can be built from the last-ending episode's `date` and seconds of the day, written as text with
    portable functions (as Q2 builds `minute_utc` with `lpad`). It must give the same text on DuckDB, DuckDB-WASM and
    Athena; keep to the library's §5.4 rules.
  - Add one caveat sentence: `duration_s` does not count the time between episodes, so `end_utc` minus `start_utc` can
    be longer.
  - In Q9's header, replace "which every other query leaves out unless asked" with wording that says the other
    questions leave such days out unless their "Include incomplete days" filter is yes, and that Q10 has no such
    filter (TASKS follow-up).
  - Add `end_utc` to the guide's Q3 column list.
- [x] **Step 4: Run**
  - `.venv/bin/python -m unittest tests.test_queries_episodes tests.test_wasm_parity tests.test_research_guide -v`;
  - `.venv/bin/python -m research.query --lint`.

  Expect: all PASS, lint clean, and the WASM parity test shows `q03_opportunities OK`.
- [x] **Step 5: Run** `.venv/bin/python -m unittest discover -s tests`. Expect: OK.
- [x] **Step 6: Commit** the five files: "Q3 gains end_utc (the end of the opportunity's last episode); Q9 header
  wording".

### Task 2: Explorer data (pure) and its check in DuckDB-WASM

**Files:**
- Create: `infra/site/js/explore-data.js` (the reads, the address, the range and detail rules, the layer values, the row
  links)
- Create: `infra/site/js/explore-series.js` (results into chart series, spans, marks)
- Create: `infra/site/test/explore-data.test.mjs`, `infra/site/test/explore-series.test.mjs`
- Create: `tools/wasm/run_explorer.mjs`, `tests/test_explorer_reads.py`

**Interfaces:**
- Consumes:
  - `parse`, `fill`, `resolveDefaults` from `js/library.js`;
  - `estimateBytes` from `js/data.js`;
  - `THRESHOLD_BYTES` from `js/engines.js`;
  - `hashFor` from `js/guided.js`;
  - Q3's `end_utc` (Task 1).
- Produces, in `explore-data.js`. `world` is `{dates, pairs, families}`; a Result is `js/engines.js`'s
  `{columns, types, rows}`:
  - `MAX_DAYS = 7`, `DETAIL_ROWS = 50_000`, `DETAIL_WINDOW_MS = 7_200_000`.
  - `READS`: `{pairInfo, count, rows, minutePrices, trades, stretches}`. Each is a Query from `parse` of header-format
    text (`-- QX1. …` title, `-- param` lines, `{{name}}` blanks).
    - `pairInfo(pair)`: from `pairs`, over every day. Returns `kalshi_question`, `poly_question`, `family`,
      `rule_status`, `rule_note`, and `first_day`, `last_day`.
    - `count(pair, from, to)`: one column, `rows`.
    - `rows(pair, from, to, start_ms, end_ms)`: rows overlapping the window, ordered by `ts_ms`. Columns: `ts_ms`,
      `dur_ms`, `covered`, `suspect`, `k_yes_bid`, `k_no_bid`, `p_yes_bid`, `p_no_bid`, `gap_pyes_kno_c`,
      `gap_pno_kyes_c`, `size_pyes_kno`, `size_pno_kyes`, `k_age_ms`, `p_age_ms`.
    - `minutePrices(pair, from, to, include_suspect, include_incomplete)`: `minute_utc` (Q2's text form) and the four
      bids in effect at each minute's last recorded instant. It leaves out suspect rows and incomplete days as Q2
      does.
    - `trades(pair, from, to)`: `venue`, `ts_ms`, `yes_price`, `size`, `taker`, for the pair's `kalshi_ticker` and
      `poly_yes_token` on each day.
    - `stretches(pair, from, to)`: `kind` (`hole` or `suspect`), `start_ms`, `end_ms`. Consecutive rows are merged.
    - Every read filters `pair_quotes` and `trades` on `date`.
  - `readSql(name, values, world) -> string`: `fill(READS[name], values, world.dates, world.pairs)`.
  - `utcMs(text) -> number`: `"yyyy-mm-dd hh:mm"` or `"… hh:mm:ss"`, read as UTC.
  - `parseExplorerHash(hash, world) -> {pair, from, to, direction, include_suspect, include_incomplete, layers, view,
    dropped}`.
    - `pair` is `string|null`.
    - `layers` is `{opportunities, fills, trades}`, booleans; defaults true, true, false.
    - `view` is `{startMs, endMs}|null`.
    - `dropped` is `string[]`.
    - The dates default to the latest day.
  - `explorerHash(state) -> string`, the inverse. It writes `from` and `to` always, and the other values only when they
    differ from their defaults.
  - `rangeProblem(state, manifest) -> string|null`: a message starting `"Choose fewer days"` when To − From ≥
    `MAX_DAYS` days, or when `estimateBytes` over the tables the reads and layers name is above `THRESHOLD_BYTES`.
  - `useDetail({totalRows, windowMs}) -> boolean`, per the detail rule.
  - `layerValues(state, dates) -> {q02_gap_by_minute, q03_opportunities, q07a_maker_fills}`: filter values for each
    question. Q3's `from` is the day before `state.from`, never before `dates[0]`.
  - `exploreLink(qid, columns, row, values, dates) -> string|null`: the explorer address for a row of
    `q01_gap_overview`, `q02_gap_by_minute`, `q03_opportunities` or `q07a_maker_fills`, null for any other question.
    The windows:
    - Q1: the question's From and To, trimmed to the last 7 days;
    - Q2: the minute ± 30 min;
    - Q3: from 5 min before `start_utc` to 5 min after `end_utc`;
    - Q7a: `fill_utc` ± 5 min.
- Produces, in `explore-series.js`:
  - A `Point` is `[ms, number|null]`; `null` is a break.
  - `detailSeries(result, {direction, includeSuspect}) -> Series`.
  - `minuteSeries(q2Result, pricesResult, stretchesResult, {direction}) -> Series`.
  - A `Series` is `{kalshi: {bid, ask}, poly: {bid, ask}, gaps: {"P_YES+K_NO", "P_NO+K_YES"}, sizes: {same keys},
    holes: [[t0, t1]], suspect: [[t0, t1]]}`.
    - Prices are in cents. The ask is `100 − 100 × no_bid`, rounded to 0.01.
    - A direction that is not chosen is `[]`.
  - `opportunitySpans(q3Result, {direction, fromMs, toMs}) -> [{n, direction, startMs, endMs, row}]`: numbered from 1
    in time order, and clipped to `[fromMs, toMs)`.
  - `fillMarks(q7aResult) -> [{t, venue, uncertain, row}]`.
  - `tradeDots(tradesResult) -> [{t, venue, cents, size, taker}]`.
  - All of these read columns by name and turn BigInt values into Numbers.

- [x] **Step 1: Write the failing Node tests**:
  - `explore-data.test.mjs`:
    - `utcMs("2026-11-29 00:17:17") === Date.UTC(2026, 10, 29, 0, 17, 17)`, and the same for the minute form, whatever
      `process.env.TZ` is (set it to `"America/New_York"` in the test).
    - `parseExplorerHash` drops, each with a `dropped` entry and the default used:
      - an unknown pair;
      - a date outside `world.dates`;
      - To before From;
      - an 8-day range.
    - `explorerHash(parseExplorerHash(h)) === h` for a full address.
    - `rangeProblem` gives `"Choose fewer days…"` for 2026-11-20…2026-11-27 (8 days), and for a manifest whose
      `pair_quotes` files total 60 MB.
    - `useDetail({totalRows: 50_000, windowMs: 1e9}) === true`, `useDetail({totalRows: 50_001, windowMs: 7_200_000})
      === true`, `useDetail({totalRows: 50_001, windowMs: 7_200_001}) === false`.
    - `layerValues` gives Q3 `from` `2026-11-23` for From `2026-11-24`, and `dates[0]` when From is the first day.
    - `exploreLink`:
      - the Q3 window for `start_utc 2026-11-29 10:04:41` and `end_utc 2026-11-29 10:07:33`;
      - the Q1 trim to 7 days;
      - `null` for `q09_data_quality`.
    - Every `READS` query fills for a known pair, and its SQL names `date` in a filter.
  - `explore-series.test.mjs`:
    - A hole row breaks every line (a `null` point) and appears in `holes`.
    - A suspect row's gap is `null` unless `includeSuspect`, and is in `suspect` either way.
    - A Q2 minute missing between two minutes gives a break.
    - `direction: "P_YES+K_NO"` empties the other gap.
    - The ask from `k_no_bid 0.33` is `67`.
    - Spans are numbered in time order, and one that started before `fromMs` is clipped.
    - A `uncertain` fill keeps `uncertain: true`.
- [x] **Step 2: Run** `node --test infra/site/test/`. Expect the new tests to FAIL (no modules).
- [x] **Step 3: Implement** `explore-data.js` and `explore-series.js` to the interfaces above.
- [x] **Step 4: Run** `node --test infra/site/test/`. Expect: all PASS.
- [x] **Step 5: Write the WASM check:**
  - `tools/wasm/run_explorer.mjs STORE PAIR FROM TO` runs each read of `READS`, filled by `readSql`, in DuckDB-WASM
    under Node, with views made as `run_queries.mjs` makes them. For `rows`, the window is the whole range. It prints
    JSON `{read: {columns, rows}}` with values as text, in the same form as `run_queries.mjs`.
  - `tests/test_explorer_reads.py` builds the store with `tests/test_wasm_parity.py`'s `build_store` and has three
    tests:
    - `test_detail_rows_agree_with_q2`: per minute, the largest gap over the detail rows (suspect rows and incomplete
      days left out) equals Q2's, run by `library.run` on the laptop.
    - `test_minute_prices_are_the_row_at_the_minute_end`.
    - `test_trades_and_stretches_match_the_tables`.
  - The tests are skipped without node and `tools/wasm/node_modules`, as `test_wasm_parity` is.
- [x] **Step 6: Run** `.venv/bin/python -m unittest tests.test_explorer_reads -v`. Expect: PASS.
- [x] **Step 7: Commit** the six files: "Explorer data: reads, address, rules and series (3.M)".

### Task 3: Row links in the results table, a shared question runner, Explore links in Guided

**Files:**
- Modify: `infra/site/js/results.js` (`renderResults` options)
- Create: `infra/site/js/questions.js`
- Modify: `infra/site/js/guided.js` (the `draw` call near line 509)
- Test: `infra/site/test/results.test.mjs`, `infra/site/test/questions.test.mjs`, `infra/site/test/guided.test.mjs`

**Interfaces:**
- Consumes:
  - `exploreLink` (Task 2);
  - `fill` and `resolveDefaults` from `js/library.js`;
  - `engineChoice` and `runOn` from `js/guided.js`.
- Produces:
  - `renderResults(container, result, {onSort, onFilter, debounceMs, load, rowLink, sort})`:
    - `rowLink(row) -> {text, href}|null` adds a last column with no header, holding an `<a>` (`data-check="row-link"`).
      CSV and Excel leave that column out.
    - `sort: {col, dir}` (`dir` is `"asc"` or `"desc"`, matching `nextSort`'s values) is the starting order, shown
      with its ▲ or ▼ mark.
  - `questionRun(ctx, qid, values, {engine}) -> {sql, choice}`:
    - `values` are merged over the question's `resolveDefaults`.
    - `choice` is `engineChoice`'s.
    - `engine` is `"auto"` (default) or `"browser"`; `"browser"` forces the browser.
  - `runQuestion(ctx, qid, values, {engine, stale, signal, status}) -> Promise<Result>`: `questionRun`, then `runOn`.

- [x] **Step 1: Write the failing tests:**
  - `results.test.mjs`:
    - with `rowLink`, each row has one `a[data-check=row-link]` with the given `href`;
    - `toCsv` output is unchanged;
    - with `sort: {col: 1, dir: "desc"}`, the first drawn row is the largest in column 1.
  - `questions.test.mjs`:
    - `questionRun` for `q03_opportunities` with `{from: "2026-11-29", to: "2026-11-29"}` gives `fill`'s text for
      those values over the defaults, and `choice.engine === "browser"` for a small manifest;
    - `engine: "browser"` overrides a choice of Athena.
  - `guided.test.mjs`:
    - drawing a Q3 result gives each row an Explore link equal to `exploreLink(...)`;
    - a Q9 result gets none.
- [x] **Step 2: Run** `node --test infra/site/test/`. Expect the new tests to FAIL.
- [x] **Step 3: Implement** the two options in `results.js`, then `questions.js`. In `guided.js`, `draw` passes
  `rowLink: (row) => { const h = exploreLink(qid, result.columns, row, values, ctx.dates); return h && {text:
  "Explore ▸", href: h}; }`.
- [x] **Step 4: Run** `node --test infra/site/test/`. Expect: all PASS.
- [x] **Step 5: Commit** the six files: "Results table: row links and a starting sort; shared question runner; Explore
  links in Guided (3.M)".

### Task 4: The pair explorer view

**Files:**
- Create: `infra/site/js/charts.js`, `infra/site/js/explorer.js`
- Modify:
  - `infra/site/js/versions.js` (`ECHARTS`);
  - `infra/site/js/app.js` (modes, tabs, `modeOf`);
  - `infra/site/index.html`:
    - the tabs;
    - chart CSS variables for light and dark (`--kal`, `--poly`, `--dir1`, `--dir2`, `--opp`, `--hole`,
      `--suspect`);
    - the explorer's styles;
    - the `#frame` height fix.
- Test: `infra/site/test/explorer.test.mjs`, `infra/site/test/charts.test.mjs`, `infra/site/test/frame.test.mjs`. A
  small fake DOM, as in `test/results.test.mjs`. Moving it to a shared `test/fakedom.mjs` is fine.

**Interfaces:**
- Consumes: Tasks 2 and 3 (`READS`, `readSql`, `parseExplorerHash`, `explorerHash`, `rangeProblem`, `useDetail`,
  `layerValues`, the series functions, `runQuestion`), `hashFor` and `openInSql` from `js/guided.js`.
- Produces:
  - `ECHARTS = "6.1.0"` in `versions.js`.
  - `ECHARTS_URL`, and `loadECharts({load} = {}) -> Promise<echarts>`: one import shared by every caller, with
    `load(url)` injectable.
  - `chartColors(doc) -> {kalshi, poly, dir1, dir2, opp, hole, suspect, fg, muted, line, bg}`, from the CSS variables.
  - `mountExplorer(root, ctx, {echarts} = {})`. Without `echarts` it calls `loadECharts()`.

- [x] **Step 1: Write the failing tests:**
  - `frame.test.mjs`:
    - `index.html` has `tabExplorer` (`href="#explorer"`, text `Pair explorer`) and `tabReport` (`href="#report"`,
      text `Daily report`), in the order Guided, Pair explorer, Daily report, SQL;
    - `app.js`'s mode table has `explorer` and `report`;
    - the `#frame` rule has no `calc(100vh -`;
    - `body` is a column flex box with `#frame` taking the rest (`flex: 1`).
  - `charts.test.mjs`:
    - `ECHARTS_URL` is the Global Constraints URL;
    - two `loadECharts` calls make one `load` call;
    - a failed load rejects with a message naming ECharts.
  - `explorer.test.mjs`, with a fake `ctx.browser.runWith` answering by read and question, and a fake `echarts`
    recording `setOption` and exposing its click handler:
    - no pair: `#main` says "Pick a pair on the left";
    - `count` 0: "No recorded prices for this pair in these days" with `pairInfo`'s first and last day;
    - an 8-day address: "Choose fewer days" and no read run;
    - 20,000 rows: the status line says every change is drawn; 60,000 rows over 3 days: it says one point a minute;
    - clicking span 1: `#panel` shows the Q3 row, an "Open in Guided" link equal to `hashFor("q03_opportunities",
      {pair, from: day, to: day}, defaults)`, and the layer settings `1k`;
    - a second Draw while the first's reads are pending: only the second's options reach `setOption`;
    - changing a control updates the address with `explorerHash` (`ctx.navigate` with `replace`).
- [x] **Step 2: Run** `node --test infra/site/test/`. Expect the new tests to FAIL.
- [x] **Step 3: Implement `charts.js` and `explorer.js`** as §8.4 and the mockup describe:
  - the pair list by family with a search box, in `#rail`;
  - the heading with both venues' questions, the family, the rule status and the rule note;
  - the controls;
  - three panels on one time axis, plus the zoom strip;
  - a hover readout;
  - the click panel in `#panel`;
  - the status line;
  - the legend with which clock each layer uses.

  A Draw takes one `ctx.runner` token for all its reads (`ctx.browser.runWith` with `stale`). A zoom past the detail
  rule runs `rows` for the visible window. A failed ECharts load says so in `#main`. An opportunity or fill inside a
  suspect stretch is still drawn, with a mark (Q3 and Q7a have no suspect filter).
- [x] **Step 4: Add the mode** to `app.js` (`MODES`, `modeOf`, the tab list), and the tabs and CSS to `index.html`.
- [x] **Step 5: Run** `node --test infra/site/test/` and `.venv/bin/python -m unittest tests.test_site
  tests.test_site_bundle tests.test_research_guide -v`. Expect: all PASS.
- [x] **Step 6: Commit** the eight files: "Pair explorer view; #frame fills the window below the header (3.M)".

### Task 5: The daily report view

**Files:**
- Create: `infra/site/js/report-data.js`, `infra/site/js/report.js`
- Modify: `infra/site/js/app.js` (the report mode), `infra/site/index.html` (report styles)
- Test: `infra/site/test/report-data.test.mjs`, `infra/site/test/report.test.mjs`

**Interfaces:**
- Consumes:
  - `runQuestion` (Task 3);
  - `renderResults` with `rowLink` and `sort` (Task 3);
  - `exploreLink` (Task 2);
  - `loadECharts` and `chartColors` (Task 4);
  - `formatValue` from `js/results.js`;
  - `parse` and `fill` from `js/library.js`.
- Produces, in `report-data.js`:
  - `STRIP_DAYS = 14`.
  - `SECTIONS`: the ordered list from the Global Constraints, as `[{qid, sort: {column, dir}|null, explore:
    boolean}]`.
  - `LEFT_OUT`: the note's text, naming Q2, Q5, Q6, Q7a, Q8 and Q10 and why.
  - `FEES_READ`: a Query over `pairs` giving `date`, `pair_id` and the four fee rates.
  - `parseReportHash(hash, world) -> {day|null, include_incomplete, dropped}` and `reportHash({day,
    include_incomplete})`.
  - `dayStatus(q9Result) -> Map<day, {complete, reason, hours: {kalshi, poly}}>`.
  - `defaultDay(status, dates) -> {day, newerIncomplete: day|null}`: the latest complete day.
  - `stripDays(day, dates) -> (string|null)[]`: 14 entries, `null` before `dates[0]`.
  - `headlines({q3, q7b, q9}, {complete, includeIncomplete}) -> {opportunities, actionable, largestProfit, makerProfit,
    makerFills, hours: {kalshi, poly}, complete}`.
    - Every value is `null` (shown "—") for an incomplete day with the switch off.
    - `actionable` counts only `true`: Q3's NULL is not actionable.
    - Sums are added in cents and rounded to 0.01.
  - `feeChangeDays(feesResult) -> Set<day>`: a pair present on both a day and the day before, with any of the four
    rates different.
- Produces: `mountReport(root, ctx, {echarts} = {})`.

- [x] **Step 1: Write the failing tests:**
  - `report-data.test.mjs`:
    - `SECTIONS` order and sorts equal the Global Constraints list;
    - `stripDays("2026-11-20", ["2026-11-16", "2026-12-05"])` has 9 leading `null`s and ends `"2026-11-20"`;
    - `defaultDay` skips an incomplete latest day and reports it in `newerIncomplete`;
    - `headlines` counts `actionable` true only (`true`, `false`, `null` → 1);
    - `headlines` sums `profit` Decimal values `12.19`, `8.12`, `7.37` to `27.68`;
    - `headlines` gives all `null` for an incomplete day with the switch off, and real values with it on;
    - `feeChangeDays` marks `2026-11-21` when one pair's `poly_fee_rate` changes, and ignores a pair that is new that
      day;
    - `parseReportHash` drops a day outside the data, with a notice.
  - `report.test.mjs`, with a fake browser and fake `echarts`:
    - the six sections appear in order, each with its title, its `asks` line, "Open in Guided" (`hashFor(qid, {from:
      day, to: day})`) and its results;
    - Q3 rows carry "Explore ▸";
    - an incomplete day with the switch off shows the banner with the reason, and "—" in the tiles;
    - clicking a strip bar for `2026-11-27` navigates to `#report/2026-11-27`;
    - moving to another day while sections are pending draws none of the old day's sections;
    - the `LEFT_OUT` note is at the bottom.
- [x] **Step 2: Run** `node --test infra/site/test/`. Expect the new tests to FAIL.
- [x] **Step 3: Implement** `report-data.js`, then `report.js`, per §8.4:
  - the day control with ◂ ▸;
  - the line naming the fee basis;
  - the switch;
  - the strip as four small ECharts bar charts, with fee-change marks and hatched incomplete days;
  - the four tiles;
  - the sections via `runQuestion` and `renderResults`, run one after another under one `ctx.runner` token. A
    section's `sort.column` becomes `renderResults`'s `sort: {col: <that column's index>, dir}`;
  - `#rail` as the section list.

  How the strip is computed is the implementer's choice (each question run per day, or one run grouped by day). The
  report-data tests and the controller's Task 6 check must show each day's value equals that day's report.
- [x] **Step 4: Add the mode** to `app.js` and the styles to `index.html`.
- [x] **Step 5: Run** `node --test infra/site/test/` and `.venv/bin/python -m unittest discover -s tests`. Expect: all
  PASS.
- [x] **Step 6: Commit** the six files: "Daily report view (3.M)".

### Task 6: The guide, the page-word test (R8), README

**Files:**
- Modify: `docs/RESEARCH_GUIDE.md`, `tests/test_research_guide.py`, `README.md`

**Interfaces:**
- Consumes: the page words of Tasks 4 and 5 ("Pair explorer", "Daily report", "Explore ▸", "Pick a pair on the left",
  "Choose fewer days", and any other the section quotes).

- [x] **Step 1: Write the failing tests** in `tests/test_research_guide.py`:
  - `shows`: a single word passes by first-word match only when it is in a new `COMPOSED` dict. The dict holds only
    `"Caveats"` (`"Caveats (" + count`, in details.js and guided.js); its value is a comment naming where the word is
    composed. Every other single word must be a whole piece.
  - `test_page_word_check_catches_renames`:
    - It renames through a new helper, `rename_literal(source, old, new)`, which rewrites only the string literals whose
      whole value is `old` (found with `js_literals`). It no longer replaces exact source text.
    - The renames are `("guided.js", "Run", "Go")`, `("assistant.js", "Ask", "Send")` and `("sqlmode.js", "Undo",
      "Revert")`, plus the existing three. Each makes its word go missing.
  - `SECRETS`: the email pattern allows only `first@example.com` and `second@example.com` (README's placeholders).
  - `test_length`: the bound becomes 400 to 760, with the docstring saying why (design §8.6).
- [x] **Step 2: Run** `.venv/bin/python -m unittest tests.test_research_guide -v`. Expect: the renames test FAILS for
  "Run" (it passes today through "Run again…").
- [x] **Step 3: Implement** the test changes. Then write the guide section "The pair explorer and the daily report",
  about 40–60 lines:
  - what each view shows;
  - where each helps on the route: the report as the daily start; "Explore ▸" from Q1, Q2, Q3 and Q7a rows; reading a
    gap's opening and closing, a flicker, and fills against gaps;
  - the hatching;
  - the 7-day limit;
  - that every number is a question's.

  Add a one-line pointer in the route steps for Q2 and Q3. Page words go in bold quotes. The guide never declares a
  claim proven (§7.2).

  In README: one line where it describes the research page, naming the two views, and `docs/mockups/` in the documents
  index.
- [x] **Step 4: Run** `.venv/bin/python -m unittest discover -s tests` and `node --test infra/site/test/`. Expect: all
  PASS.
- [x] **Step 5: Commit** the three files: "Guide: the pair explorer and daily report; page-word test hardened (§7.13
  R8)".

### Task 7 (Controller): Real-data checks, publish, live walk

- [x] **Step 1:** Check Q3 on the fixed days 2026-11-24 to 2026-11-30, controller only:
  - `python -m research.check_engines --only q03` (laptop vs Athena);
  - `python -m research.wasm_parity --source <local store> --from 2026-11-24 --to 2026-11-30`, all 12 OK;
  - every `end_utc` equals the end of the opportunity's last episode in `episodes`.
- [x] **Step 2:** Run `node tools/wasm/run_explorer.mjs` over the real store for the busiest pair-day
  (`check_engines.busiest_pair` on 2026-11-28) and two quiet pairs, and compare it with Q2 and the tables as Task 2's
  tests do.
- [x] **Step 3:** Run `infra/update.sh site`.
- [x] **Step 4: Live walk** in a headless browser (`research/page_check`, password in memory only):
  - Explorer from a Q3 row in Guided:
    - the chart draws;
    - the panel equals the Q3 row;
    - zooming in switches to detail;
    - a pair-day with a hole shows it hatched.
  - The report for 2026-11-25, 2026-11-28 and 2026-11-29:
    - every tile and strip value equals `research.query`'s result for the same question and filters.
  - Navigation and errors:
    - tabs, Back and links reproduce views;
    - no page errors.
  - Screenshots at phone width and in dark mode, for Binoy.
  - Timings on the live page, against the §8.5 targets:
    - the report showing in under about 10 s;
    - a typical pair-day drawing in under about 3 s once ECharts is cached;
    - a zoom redrawing in under 1 s.
  - If the busiest pair-day misses a target, `DETAIL_ROWS` is tuned, and the new value is recorded in §8's results.
- [x] **Step 5:** Any mismatch goes back to the task's implementer as one fix round, then a scoped re-review.

### Task 8 (Controller with Binoy): Review, rulings, merge

- [x] **Step 1:** Binoy looks at the live views and the screenshots; his changes go back as one round.
- [x] **Step 2:** Final whole-branch review (opus) and its single fix wave, as in 3.I–3.L.
- [x] **Step 3:** Design §8 gets its results and a "Rulings made in execution" table. Update TASKS.md: 3.M done, and
  the R8, `#frame` and Q9-header follow-ups ticked. Update this plan's Progress line.
- [x] **Step 4:** On Binoy's go, merge `arch-redesign` into `main` locally (fast-forward). Binoy pushes.
