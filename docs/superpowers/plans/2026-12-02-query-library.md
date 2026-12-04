# Query Library Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Progress:** done 2026-12-03, merged to `main`: all 10 tasks, final review fixed; results in design §5.10 and TASKS.md 3.H. plan approved 2026-12-02 (Binoy: subagent-driven; Q6 default 0.5¢); Tasks 10 of 10 done (1 parser and fill, 2 views/run/lint, 3 Q9 Q10, 4 Q1 Q2, 5 Q5, 6 Q6, 7 Q3 Q4, 8 Q7 Q8, 9 engine check, 10 cross-checks and real-data checks: 12 of 12 queries identical in both engines, design §5.10); final review fixes in (2026-12-03).

**Goal:** The ten research questions as a library of readable `.sql` files with headers and `{{blank}}` filters,
giving identical answers in DuckDB (browser, laptop) and Athena, with tests, a lint, an engine check and a laptop command.

**Architecture:** `research/queries/*.sql` hold one query each: a comment header (title, description, parameters)
and a body with `{{name}}` blanks. `research/library.py` parses headers, validates and fills blanks, builds DuckDB views
named like the Glue tables, lints, and runs a query. `research/query.py` is the laptop command,
`research/check_engines.py` runs every query in DuckDB and Athena and compares, `research/crosscheck.py` recomputes Q1,
Q5, Q6 and Q3's count in plain Python for real-data checks.

**Tech Stack:** Python 3.12, DuckDB 2.0 (laptop) / DuckDB-WASM 1.29 (browser, 3.I), Amazon Athena (Trino) via boto3,
pyarrow, `unittest` (`.venv/bin/python -m unittest discover -s tests`).

**Spec:** [docs/RESEARCH_PAGE_DESIGN.md](../../RESEARCH_PAGE_DESIGN.md) §5 (approved 2026-12-02); the questions:
[docs/RESEARCH_QUESTIONS.md](../../RESEARCH_QUESTIONS.md); the tables: design §3.3 and `infra/stack.yaml` (Glue tables).

## Global Constraints

- Commits: no `Co-Authored-By` or any Claude attribution line. Never commit or print the bucket name, account ID,
  CloudFront address or web password (read them at run time from stack outputs or the environment).
- Table names in queries are the Glue names: `pair_quotes`, `pairs`, `daily_quality`, `episodes`,
  `maker_fills_baseline`, `maker_fills_live`, `trades`, `coverage`, `books`; `date` (and `venue` where partitioned) is text.
- Blanks are `{{name}}` and stand for a whole value. Every filter is always in the SQL; switchable ones have an `all`
  (or `no`) value: `({{rule_status}} = 'all' OR p.rule_status = {{rule_status}})`.
- Every query: filters `date BETWEEN {{from}} AND {{to}}`; its body starts with `WITH` or `SELECT`; contains no `;`;
  ends with an `ORDER BY` that fixes the row order completely (if the key columns can tie, append the remaining output
  columns).
- Portability (design §5.4 rules 1–8): no `::`, `//`, `QUALIFY`, `ASOF`, `list_*`, `struct_*`, `epoch_ms`, `strftime`,
  `median`, `quantile*`, `approx_*`, `string_agg`, `ILIKE`, named `WINDOW` clauses. Never divide two integers: divide
  by a decimal literal. Every denominator is wrapped in `nullif(…, 0)`. Arguments that can be NULL are wrapped in
  `coalesce` inside `greatest`/`least`. Subqueries in `FROM` always have an alias.
- Output numbers: `CAST(round(x, n) AS DECIMAL(18, n))` with n = 2 for cents, dollars and hours, 1 for percent and
  seconds, 0 for book sizes and milliseconds, 2 for fill and trade quantities (fractional on Polymarket), 3 for prices
  and fee rates; counts stay integers.
- Sums of DOUBLE columns (and of their products) are exact: `sum(CAST(x AS DECIMAL(38, 12)))` (scale 12 is far below
  any input's real decimals, so neither engine rounds a value before adding it); a ratio of such sums
  casts them back, `100.0 * CAST(sum(...) AS DOUBLE) / nullif(CAST(sum(...) AS DOUBLE), 0)`. Floating sums depend on
  the order the engine adds them in, which differs between engines and between Athena runs, and can flip a rounded
  digit (Q4 on real data: 43.75 exact came out 43.7 in DuckDB and 43.8 in Athena).
- `pair_quotes` rows of a pair are ordered by `(ts_ms, dur_ms, changed_venue)` wherever order matters.
- Directions are named `P_YES+K_NO` and `P_NO+K_YES` (the episodes' `basket`); `pair_quotes` columns use the
  suffixes `_pyes_kno` and `_pno_kyes`.
- Defaults: `from` = `last - 6`, `to` = `last` (the latest date in `daily_quality`); `include_incomplete` = `no`;
  `include_suspect` = `no`; `rule_status`, `family`, `pair`, venue filters = `all`.
- Shared SQL patterns (use exactly these shapes; each file repeats what it needs, there are no includes):

```sql
-- latest pairs row per pair within the range
p AS (SELECT * FROM (SELECT pr.*, row_number() OVER (PARTITION BY pr.pair_id ORDER BY pr.date DESC) AS rn
                     FROM pairs pr WHERE pr.date BETWEEN {{from}} AND {{to}}) x WHERE x.rn = 1)

-- days flagged incomplete, left out unless include_incomplete = 'yes'
AND ({{include_incomplete}} = 'yes' OR q.date NOT IN (SELECT dq.date FROM daily_quality dq WHERE NOT dq.complete))

-- exact lower median of x weighted by w per group g (w = 1 for an unweighted median; w = dur_ms for "over time")
med AS (SELECT g, min(x) AS median_x
        FROM (SELECT g, x, sum(w) OVER (PARTITION BY g ORDER BY x ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS cum_w,
                     sum(w) OVER (PARTITION BY g) AS tot_w
              FROM src WHERE x IS NOT NULL AND w > 0) r
        WHERE 2 * r.cum_w >= r.tot_w GROUP BY g)

-- minutes of a day, 0..1439, without engine series functions
digits AS (SELECT d FROM (VALUES (0), (1), (2), (3), (4), (5), (6), (7), (8), (9)) AS t(d)),
minutes AS (SELECT a.d + 10 * b.d + 100 * c.d + 1000 * e.d AS m FROM digits a, digits b, digits c, digits e
            WHERE a.d + 10 * b.d + 100 * c.d + 1000 * e.d < 1440)
```

- Tests: `tests/test_*.py`, `unittest`, the `sys.path.insert(0, ROOT)` pattern of the existing tests; the full suite
  must stay green (285 tests at the start).

## Review Focus

1. A pair or day with no covered time (only hole rows) gives NULL shares, never a division error, and the pair still
   appears in Q1 with 0.0 hours: test in Task 4.
2. Q10's name search with a quote or a percent sign (`O'Brien`, `50%`) fills safely and matches literally enough:
   test in Task 3; a `;` is refused with a clear message: test in Task 1.
3. `from` after `to`, a date outside the data, an unknown pair or a missing required filter give a `FillError` naming
   the filter: tests in Task 1.
4. One side of a book empty (NULL best bid) gives no gap, no midpoint and no move, never an error or a false move:
   tests in Tasks 4 and 6.
5. A pair with no `pairs` row in the range (dropped, or the snapshot missing) still appears, with empty names: tests
   in Tasks 4 and 8.

---

### Task 1: Header parser and blank filling

**Files:**
- Create: `research/__init__.py` (empty), `research/library.py`, `research/fill_cases.json`
- Test: `tests/test_library.py`

**Interfaces:**
- Produces (in `research/library.py`):
  - `QUERIES_DIR: str` = `<repo>/research/queries`
  - `@dataclass Param: name: str; kind: str ("date"|"number"|"choice"|"pair"|"family"|"text"); label: str;
    default: str ("" = required); choices: tuple[str, ...] = (); lo: float | None = None; hi: float | None = None`
  - `@dataclass Query: id: str (file stem); title: str; meta: dict[str, str] (asks, why, row, data, caveats,
    engines); params: list[Param]; body: str; path: str`
  - `class FillError(ValueError)` (message names the filter's label)
  - `parse(text: str, path: str = "") -> Query`; `load(qid: str, folder: str = QUERIES_DIR) -> Query` (`"q01"` or the
    full stem); `load_all(folder: str = QUERIES_DIR) -> list[Query]` (sorted by id)
  - `resolve_defaults(query: Query, last_date: str, first_date: str | None = None) -> dict[str, str]` (date
    defaults clamped to `first_date` when given, so "the last 7 days" on less data means all of it)
  - `fill(query: Query, values: dict[str, str], dates: tuple[str, str], pairs: set[str] = frozenset(),
    families: set[str] = frozenset()) -> str` (the filled body; `dates` = first and last day with results)

Header grammar (the page's JavaScript parser in 3.I must match it):
- Line 1: `-- Q<id>. <title>`; `title` keeps everything after `-- `.
- `-- <key>: <value>` for `asks`, `why`, `row`, `data`, `caveats`, `engines`. A following line `--` + at least two
  spaces continues the previous value (joined with one space). Any other `--` line inside the header is an error.
- `-- param <name>: <type> | <label> | default: <value>`; types `date`, `number(<lo>, <hi>)`, `choice(<a>, <b>, …)`,
  `pair`, `family`, `text`. An empty default makes the filter required, except for `text`, whose empty default is the
  empty string (Q10's search matches everything when empty).
- The header ends at the first line that does not start with `--`; the body is the rest, stripped of surrounding blank
  lines.

Filling: `date` must be a real YYYY-MM-DD within `dates` (defaults `last`, `last - N`); a `from` after `to` fails; `number`
must parse and lie in `[lo, hi]`, rendered as an integer when whole (`1`) else Python `repr` (`0.5`); `choice` must be
listed; `pair`/`family` must be `all` or in the given set; `text` must not contain `;`, single quotes doubled. Values
other than numbers are rendered as `'…'`. Unknown names in `values` and missing required values fail.

- [x] **Step 1: Write the failing tests** in `tests/test_library.py`, class `ParseFillTest`:
  - `test_parses_header`: a sample with a title, all six keys, a two-line `caveats`, and one param of each type →
    `title == "Q9. Sample"`, `meta["caveats"]` joined with one space, `params[1].kind == "number"`, `lo == 0`, `hi == 100`,
    `params[2].choices == ("all", "read-close", "template-read")`, body starts with `SELECT`.
  - `test_defaults`: `resolve_defaults(q, "2026-11-30")` gives `from == "2026-11-24"`, `to == "2026-11-30"`.
  - `test_fill_renders_each_type`: `{{from}}` → `'2026-11-24'`, `{{min_gap_c}}` with `"1"` → `1` and `"0.5"` → `0.5`,
    `{{search}}` with `O'Brien` → `'O''Brien'`.
  - `test_fill_errors`: each raises `FillError` whose message contains the label: date `2026-13-01`; date outside
    `dates`; `from` after `to`; number `101`; choice `maybe`; pair `NOPE` with `pairs={"A"}`; text `a;b`; a required
    value missing; an unknown name `zzz`.
  - `test_shared_fill_cases`: every case in `research/fill_cases.json` (`{"query": text, "values": {…},
    "dates": [first, last], "pairs": […], "families": […], "expected": sql}` or `"error": label`) gives its result.
- [x] **Step 2: Run** `.venv/bin/python -m unittest tests.test_library -v` → errors: `No module named 'research'`.
- [x] **Step 3: Implement** `research/library.py` (parse, load, load_all, resolve_defaults, fill) and write
  `research/fill_cases.json` with at least eight cases covering every type and three errors.
- [x] **Step 4: Run** the same command → all pass; then the full suite → all pass.
- [x] **Step 5: Commit** `git add research tests/test_library.py && git commit -m "Query library: header parser and blank filling"`

### Task 2: DuckDB views, run, lint and the laptop command

**Files:**
- Modify: `research/library.py`
- Create: `research/query.py`, `tests/research_fixtures.py`
- Test: `tests/test_library.py` (class `ViewsLintTest`)

**Interfaces:**
- Consumes: Task 1; `analysis.data.open_data(source, password, cache_dir)` (its `.manifest["tables"]` lists
  `results/<table>` and `books`/`trades`/`coverage` entries with `key` and `date`; `.source.path(entry)` gives a local
  file); `recorder.compact.write_manifest`, `recorder.store.LocalStore`.
- Produces:
  - `SMALL_TABLES = ("pairs", "daily_quality", "episodes", "maker_fills_baseline", "maker_fills_live")` (viewed over all
    days); `LARGE_TABLES = ("pair_quotes", "trades", "coverage", "books")` (viewed over `[from, to]` only)
  - `views(con, data, from_date: str, to_date: str) -> None`: one view per Glue name with
    `read_parquet([...], hive_partitioning = true, hive_types = {'date': VARCHAR, 'venue': VARCHAR}, union_by_name = true)`;
    a table with no file in range gets an empty view with its columns (from any one of its files); a table with no
    files at all gets no view
  - `data_dates(data) -> tuple[str, str]` (first and last `daily_quality` date); `pair_ids(con) -> set[str]`;
    `families(con) -> set[str]`
  - `run(query: Query, values: dict[str, str], data, con=None) -> tuple[list[str], list[tuple]]` (resolve defaults with
    both `data_dates`, so date defaults clamp to the first day; fill
    with the data's dates, pairs and families, build views for the filled `from`/`to`, execute)
  - `lint(query: Query) -> list[str]` (problems; empty when clean): the forbidden syntax of the Global Constraints
    (searched with `--` comments removed), a missing `date BETWEEN {{from}} AND {{to}}`, no final `ORDER BY`, a body not
    starting with `WITH`/`SELECT`, any `;`, a blank with no `param`, a `param` never used
  - `encoded_length(sql: str) -> int` = `len(urllib.parse.quote(sql, safe="-_.!~*'()"))` (JavaScript
    `encodeURIComponent`)
  - `python -m research.query QID [--set name=value ...] [--source S] [--cache DIR] [--sql] [--csv FILE] [--lint]`:
    source and password as `analysis.run` (`PMA_URL`, `PMA_PASSWORD`); `--sql` prints the filled body only; `--lint`
    lints every library file and prints each body's encoded length; otherwise prints the columns and up to 50 rows and
    the row count
- `tests/research_fixtures.py` produces `Fixture(root)` with `add(table, date, rows, venue=None)` writing the published
  layout (`curated/results/<table>/date=D/part-0.parquet`; `curated/<table>/venue=V/date=D/part-0.parquet` for
  trades/coverage/books) with the published column types (reuse the schemas the writers use in
  `analysis/research.py`, `analysis/episodes.py`, `analysis/maker_baseline.py`, `analysis/maker_live.py`,
  `recorder/compact.py`; for `trades`/`coverage` the Glue columns), `finish()` (writes the manifest) and
  `data()` (an `open_data(root)`); row builders `quote(**kw)`, `episode(**kw)`, `fill_live(**kw)`,
  `fill_baseline(**kw)`, `pair(**kw)`, `quality(**kw)` with defaults for every column (gaps, sizes and bids default
  to NULL, `covered` true, `suspect` false), `day_ms(date) -> int`, and `as_plain(rows) -> list[tuple]` (Decimal →
  float) so tests compare plain numbers.

- [x] **Step 1: Write the failing tests** (`ViewsLintTest`):
  - `test_views_by_range`: pair_quotes and episodes on 11-19, 11-20, 11-21; `views(con, data, "2026-11-20",
    "2026-11-20")` → `SELECT DISTINCT date FROM pair_quotes` = `[("2026-11-20",)]`, episodes has 3 dates,
    `typeof(date)` = `VARCHAR`.
  - `test_empty_range_view`: `views(…, "2026-11-25", "2026-11-25")` → `SELECT count(*) FROM pair_quotes` = 0 and its
    columns include `gap_pyes_kno_c`.
  - `test_run_sample_query`: a temporary library folder with `q99_sample.sql` (count of pair_quotes rows per date in
    range) run on the fixture gives `(["date", "n"], [("2026-11-20", 2)])`.
  - `test_lint`: a clean sample → `[]`; each of `x::INT`, `QUALIFY`, `median(x)`, a missing date filter, no `ORDER BY`,
    `;`, `{{nope}}` without a param, an unused param → one problem each; `median(` inside a `--` comment is not flagged.
  - `test_encoded_length`: `encoded_length("a b'") == 6`.
  - `test_query_command`: `research.query.main(["q99", "--sql", ...])` with the temporary folder prints a body
    containing `'2026-11-20'`.
- [x] **Step 2: Run** `.venv/bin/python -m unittest tests.test_library -v` → the new tests fail.
- [x] **Step 3: Implement** the interfaces above.
- [x] **Step 4: Run** the tests, then the full suite → all pass.
- [x] **Step 5: Commit** `git commit -m "Query library: DuckDB views, run, lint and the research.query command"`

### Task 3: Q9 data quality and Q10 pairs reference

**Files:**
- Create: `research/queries/q09_data_quality.sql`, `research/queries/q10_pairs.sql`
- Test: `tests/test_queries_reference.py`

**Interfaces:**
- Consumes: Task 2 (`run`, `lint`, `Fixture`).
- Produces (headers per design §5.5; params and output columns exactly):
  - **q09**: params `from`, `to`, `venue: choice(all, kalshi, poly)`. Columns `date, venue, markets, feed_up_hours,
    disconnects, restarts, suspect_pct, suspect_top_pct, repairs, trades, untimed_pct, complete, incomplete_reason`;
    `feed_up_hours = 24 − hole_min / 60`; `restarts` = `coverage` rows with `venue = 'recorder'` and
    `event = 'started'` that day (same on both venue rows); `suspect_pct = 100 × suspect_rows / book_rows`,
    `suspect_top_pct` likewise, `untimed_pct = 100 × trades_untimed / trades`. Order `date, venue`.
  - **q10**: params `from`, `to`, `rule_status`, `family: family`, `search: text` (default empty). One row per pair
    from its latest row in the range: `pair_id, kalshi_question, poly_question, family, rule_status, rule_note,
    kalshi_fee_rate, poly_fee_rate, poly_min_order, est_resolution, first_date, last_date, still_recorded`
    (`first_date`/`last_date` over all `pairs` rows; `still_recorded` = `last_date` equals the latest `pairs` date).
    Search: `lower(pair_id || ' ' || coalesce(kalshi_question, '') || ' ' || coalesce(poly_question, '')) LIKE
    '%' || lower({{search}}) || '%'`. Order `family, pair_id`.

- [x] **Step 1: Write the failing tests:**
  - `test_q09`: daily_quality on 11-20: kalshi `markets 47, book_rows 1000, suspect_rows 10, suspect_top_rows 5,
    repairs 0, disconnects 1, hole_min 30.0, trades 200, trades_untimed 0, complete true`; poly `45, 2000, 100, 20, 7, 2,
    90.0, 300, 60, false, 'refetch failed'`; coverage: two `recorder`/`started` rows on 11-20. Expected rows
    `("2026-11-20", "kalshi", 47, 23.5, 1, 2, 1.0, 0.5, 0, 200, 0.0, True, None)`
    and `("2026-11-20", "poly", 45, 22.5, 2, 2, 5.0, 1.0, 7, 300, 20.0, False, "refetch failed")` (compared with
    `as_plain`); with `venue=poly` only the second.
  - `test_q10`: pair A on 11-19 (template-read) and 11-20 (read-close, kalshi_question `Will O'Brien win?`), pair B on
    11-19 only. Expected A: `rule_status 'read-close'`, `first_date '2026-11-19'`, `last_date '2026-11-20'`,
    `still_recorded True`; B: `last_date '2026-11-19'`, `still_recorded False`. `search="o'brien"` → only A;
    `search="50%"` → no row and no error; `rule_status=template-read` with `from=to=2026-11-19` → A and B.
  - `test_lint_clean`: `lint()` of both files is `[]`.
- [x] **Step 2: Run** `.venv/bin/python -m unittest tests.test_queries_reference -v` → fail (files missing).
- [x] **Step 3: Write** the two `.sql` files.
- [x] **Step 4: Run** the tests and the full suite → pass.
- [x] **Step 5: Commit** `git commit -m "Query library: Q9 data quality, Q10 pairs reference"`

### Task 4: Q1 gap overview and Q2 gap by minute

**Files:**
- Create: `research/queries/q01_gap_overview.sql`, `research/queries/q02_gap_by_minute.sql`
- Test: `tests/test_queries_quotes.py` (class `GapTest`)

**Interfaces:**
- Consumes: Task 2.
- Produces:
  - **q01**: params `from`, `to`, `rule_status`, `family`, `direction: choice(both, P_YES+K_NO, P_NO+K_YES)`,
    `min_gap_c: number(0, 100)` (default 0), `include_suspect: choice(no, yes)`, `include_incomplete: choice(no, yes)`.
    Counted time T = `dur_ms` of rows with `covered` (and not `suspect` unless included). The gap of a row = the chosen
    direction's gap, or for `both` the larger (`greatest(coalesce(g1, -1e9), coalesce(g2, -1e9))`); positive = gap
    > `min_gap_c`; tradable = positive and that direction's `tradable_*` (for `both`: either direction that is
    positive and tradable). Columns `pair_id, kalshi_question, family, rule_status, hours_covered, positive_pct,
    tradable_pct, max_gap_c, typical_size, suspect_pct` (`typical_size` = time-weighted median, over positive rows,
    of the size in the direction with the larger positive gap; `suspect_pct` = suspect covered time ÷ all covered
    time, whatever `include_suspect` says). Pairs with T = 0 stay, with NULL shares. Names come from the latest pairs
    row (LEFT JOIN). Order `positive_pct DESC NULLS LAST, pair_id`.
  - **q02**: params `pair: pair` (required, empty default), `from` and `to` (both default `last`), `include_suspect`,
    `include_incomplete`. A row covering `[s, s + dur)` (s = `ts_ms % 86400000`) counts in every minute
    `m` it overlaps, for `least(s + dur, 60000 × (m + 1)) − greatest(s, 60000 × m)` ms. Columns `minute_utc`
    (`date || ' ' || hh || ':' || mm` via `lpad`), `covered_s`, `max_gap_pyes_kno_c`, `max_gap_pno_kyes_c`,
    `size_at_max_pyes_kno`, `size_at_max_pno_kyes` (size of the row with the largest gap in that minute, ties to the
    larger size), `kalshi_price_changes`, `poly_price_changes` (rows starting in the minute with `changed_venue` =
    that venue and its `*_age_ms = 0`). Minutes with no counted time are left out. Order `minute_utc`. (Both
    directions are always columns, so Q2 has no direction filter.)

- [x] **Step 1: Write the failing tests** (fixture day 2026-11-20, pair P, times from `day_ms`):
  - `test_q01_shares`: rows `r1` 0–1 h gap_pyes 1.5, size 100, tradable; `r2` 1–2 h gaps −1/−2; `r3` 2–3 h
    hole; `r4` 3–5 h gap_pyes 0.5, size 10, not tradable; `r5` 5–6 h suspect, gap_pyes 5.0. Expected
    `hours_covered 4.0, positive_pct 75.0, tradable_pct 25.0, max_gap_c 1.50, typical_size 10, suspect_pct 20.0`;
    `min_gap_c=1` → `positive_pct 25.0`; `include_suspect=yes` → `hours_covered 5.0, positive_pct 80.0, max_gap_c 5.00`.
  - `test_q01_no_covered_time_and_no_pairs_row`: pair H with only hole rows and no pairs row → one row, `hours_covered
    0.0`, `positive_pct None`, `kalshi_question None`.
  - `test_q01_empty_book_side`: a covered row with both gaps NULL counts in T and not as positive.
  - `test_q01_incomplete_day_left_out`: the same rows on 11-21 flagged incomplete → hours unchanged by default; with
    `include_incomplete=yes` doubled.
  - `test_q02_minutes`: rows from 00:00:30 for 90 s (gap_pyes 1.0, size 5), 00:02:00 for 30 s (gap_pyes 2.0, size 7,
    changed kalshi, k_age 0), 00:02:30 for 10 s (gap_pyes 0.5, changed poly, p_age 0); `gap_pno_kyes` NULL throughout.
    Expected `("2026-11-20 00:00", 30.0, 1.0, None, 5.0, None, 0, 0)`, `("2026-11-20 00:01", 60.0, 1.0, None, 5.0, None,
    0, 0)`, `("2026-11-20 00:02", 40.0, 2.0, None, 7.0, None, 1, 1)`.
  - `test_lint_clean` for both files.
- [x] **Step 2: Run** `.venv/bin/python -m unittest tests.test_queries_quotes -v` → fail.
- [x] **Step 3: Write** the two files.
- [x] **Step 4: Run** the tests and the full suite → pass.
- [x] **Step 5: Commit** `git commit -m "Query library: Q1 gap overview, Q2 gap by minute"`

### Task 5: Q5 stale quotes

**Files:**
- Create: `research/queries/q05_stale_quotes.sql`
- Test: `tests/test_queries_quotes.py` (class `StaleTest`)

**Interfaces:**
- Consumes: Task 2; Q1's definitions of counted time and positive gap.
- Produces **q05**: params `from`, `to`, `rule_status`, `direction`, `min_gap_c` (default 0), `n_s: number(1, 3600)`
  (default 60), `include_suspect`, `include_incomplete`. Over counted rows with a positive gap, with `N = 1000 × n_s`,
  `a_k = k_age_ms`, `a_p = p_age_ms`, `D = dur_ms`: Kalshi-stale ms = `greatest(0, least(D, N − a_p) − greatest(0, N − a_k))`
  (Kalshi older than N while Polymarket is not, as ages grow through the row); Polymarket-stale symmetric. Columns
  `pair_id, kalshi_question, rule_status, gap_hours, kalshi_stale_pct, poly_stale_pct, either_stale_pct`
  (percent of positive-gap time), `suspect_pct` (as Q1; design §5.4 — added in execution). Order
  `either_stale_pct DESC NULLS LAST, pair_id`.

- [x] **Step 1: Write the failing tests:** `test_q05_interval` with rows (gap positive): `D 100 s, a_k 50 s, a_p 5 s`
  and `D 20 s, a_k 0, a_p 70 s`, plus a no-gap row and a hole row → `gap_hours 0.03`, `kalshi_stale_pct 37.5`,
  `poly_stale_pct 16.7`, `either_stale_pct 54.2`; `n_s=10` → `kalshi_stale_pct 4.2` (5 s: Kalshi already older than
  10 s, Polymarket fresh for its first 5 s), `poly_stale_pct 8.3` (10 s of the second row), `either_stale_pct 12.5`;
  `test_lint_clean`.
- [x] **Step 2: Run** → fail. **Step 3: Write** the file. **Step 4: Run** tests and suite → pass.
- [x] **Step 5: Commit** `git commit -m "Query library: Q5 stale quotes"`

### Task 6: Q6 which venue moves first

**Files:**
- Create: `research/queries/q06_moves_first.sql`
- Test: `tests/test_queries_quotes.py` (class `MovesTest`)

**Interfaces:**
- Consumes: Task 2.
- Produces **q06**: params `from`, `to`, `pair` (default `all`), `min_move_c: number(0.1, 10)` (default 0.5: a 1¢
  tick on one side of a book moves the midpoint by 0.5¢; Binoy, 2026-12-02),
  `include_incomplete`. Algorithm:
  1. Midpoints on rows that are `covered` and not `suspect`, with both bids present:
     `k_mid = (k_yes_bid + 1 − k_no_bid) / 2`, `p_mid` likewise; otherwise NULL.
  2. A move of venue V: a row with `changed_venue = V`, V's midpoint and V's midpoint on the pair's previous row both
     non-NULL, and `abs(diff) ≥ min_move_c / 100 − 1e-9`; its sign is the sign of the difference.
  3. For each move at `t`, the other venue's first move with the same sign strictly after `t`
     (`min(...) OVER (PARTITION BY pair_id ORDER BY ts_ms RANGE BETWEEN 1 FOLLOWING AND UNBOUNDED FOLLOWING)` over the
     moves), and the pair's first uncovered row strictly after `t` (over all rows); the data's end = the pair's last
     `ts_ms + dur_ms` in range.
  4. For W in 1 s, 10 s, 60 s: followed if the follow is ≤ `t + W`; else known-not-followed if `t + W` ≤ both the next
     hole and the data's end; else unknown (left out of that window's share).
  Columns `pair_id, kalshi_question, leader, moves, known_60s, followed_1s_pct, followed_10s_pct, followed_60s_pct,
  median_delay_ms, not_followed_60s_pct` (each share over that window's known moves; the median over moves followed
  within 60 s, unweighted). Order `pair_id, leader`.

- [x] **Step 1: Write the failing tests** (`test_q06_follows`; mids built from bids; data ends at 220 s):
  t = 0 both mids 0.50; 10 s K → 0.52; 10.5 s P → 0.51; 30 s K → 0.525; 40 s P → 0.49; 45 s K → 0.50;
  200 s K → 0.52 (row lasts 20 s).
  With `min_move_c=1` (the 30 s change of 0.5¢ is not a move): `kalshi: moves 3, known_60s 2, followed_1s 33.3,
  followed_10s 33.3, followed_60s 50.0, median_delay_ms 500, not_followed_60s 50.0` and `poly: moves 2, known_60s 2,
  followed_1s 0.0, followed_10s 50.0, followed_60s 50.0, median_delay_ms 5000, not_followed_60s 50.0`.
  With the default 0.5¢ (the 30 s change is a K move up, and it follows P's 10.5 s move after 19.5 s):
  `kalshi: moves 4, known_60s 3, followed_1s 25.0, followed_10s 25.0, followed_60s 33.3, median_delay_ms 500,
  not_followed_60s 66.7` and `poly: moves 2, known_60s 2, followed_1s 0.0, followed_10s 50.0, followed_60s 100.0,
  median_delay_ms 5000, not_followed_60s 0.0`. `test_q06_hole_makes_unknown`: a K move at 0 then a hole at 0.5 s →
  `moves 1, known_60s 0`, shares NULL. `test_q06_empty_side_no_move`: a row with `k_no_bid` NULL between two equal
  midpoints gives no move. `test_q06_same_ms_not_a_follow`: a K move and a P move in the same direction with the same
  `ts_ms` (the K row has `dur_ms` 0) → the P move is not a follow of the K move, and the result is the same with the two
  rows written in either order. `test_lint_clean`.
- [x] **Step 2: Run** → fail. **Step 3: Write** the file. **Step 4: Run** tests and suite → pass.
- [x] **Step 5: Commit** `git commit -m "Query library: Q6 which venue moves first"`

### Task 7: Q3 opportunities and Q4 survival

**Files:**
- Create: `research/queries/q03_opportunities.sql`, `research/queries/q04_survival.sql`
- Test: `tests/test_queries_episodes.py`

**Interfaces:**
- Consumes: Task 2.
- Produces — the opportunity rule both files implement (as `analysis/episodes.py` `_summary_groups` counts):
  1. Within a day, episodes with the same `opportunity_id` are one part (this includes ids shared by episodes
     starting in the same second, as the summary counts them). A part's first episode is the first by
     `(start_utc, start_profit DESC, start_size DESC, duration_s DESC, peak_profit DESC)`; the part *continues* if
     that episode has `continues = true`; it *ends at midnight* if its last episode (by the reverse order) has
     `end_reason = 'midnight'`.
  2. Parts of a pair and direction ordered by their first `start_utc` form a chain: a part starts a new opportunity
     unless it continues **and** the previous part ended at midnight **and** the previous part's date is the day before
     (`CAST(prev_date AS DATE) = CAST(CAST(date AS DATE) - INTERVAL '1' DAY AS DATE)`); opportunity number = running
     sum of "starts a new one".
  3. The opportunity's fields come from its first part's first episode; `duration_s` = sum of its episodes'
     durations; `episodes` = their count; `days` = distinct dates; `peak_profit` = max; `end_reason` = the last
     episode's; `actionable` = `bool_or` over its episodes (NULLs ignored).
  4. Filtered by the opportunity's start date (`include_incomplete` on that date), pair, rule status.
  - **q03**: params `from`, `to`, `pair`, `rule_status`, `budget: choice(full, 1k, 10k, 50k)` (default `1k`),
    `min_profit: number(0, 1000000)` (default 0), `actionable_only: choice(no, yes)`, `include_incomplete`. Columns
    `start_utc, date, pair_id, direction, kalshi_question, rule_status, duration_s, episodes, days, profit, size,
    capital_kalshi, capital_poly, total_return_pct, tbill_pct, excess_pct, peak_profit, end_reason, actionable`
    (`profit`/`size` at the budget: `start_profit`/`start_size` or `profit_1k`/`size_1k` …; capital, returns from
    `start_capital_kalshi`, `start_capital_poly`, `start_total_annualized_pct`, `tbill_pct`, `start_excess_pct`).
    Order `start_utc, pair_id, direction`.
  - **q04**: params `from`, `to`, `pair`, `rule_status`, `min_profit` (on `start_profit`), `include_incomplete`. Over
    opportunities whose first episode is not a `continues` piece: columns `pair_id, kalshi_question, rule_status,
    opportunities`, then for each of `50ms, 250ms, 1s, 5s` (`profit_50ms`, `profit_250ms`, `profit_1000ms`,
    `profit_5000ms`): `known_<d>`, `still_<d>_pct` (profit > 0 among known), `profit_left_<d>_pct` (sum of profit at
    the delay ÷ sum of `start_profit` over the known). Order `opportunities DESC, pair_id`.

- [x] **Step 1: Write the failing tests** (pair A, direction P_YES+K_NO):
  11-20: e1 10:00:00, 30 s, edge_gone, id `A|P_YES+K_NO|2026-11-20 10:00:00`, start_profit 5, profit_1k 4, actionable
  true, profit_1000ms 0; e2 same second and id, 0.1 s, start_profit 3; e3 23:00:00, 3600 s, `midnight`, start_profit
  10, profit_1k 8, actionable false, profit_1000ms 9. 11-21: e4 `continues`, 00:00:00, 86400 s, `midnight`. 11-22: e5
  `continues`, 600 s, edge_gone; e6 01:00:00, 50 s, `coverage_gap`, start_profit 4, profit_1000ms 2; e7 01:01:00,
  20 s, same id as e6. 11-24: e8 `continues` with no 11-23 part; e9 05:00:00, 10 s, start_profit 6, profit_1000ms NULL
  (look-ahead unknown).
  - `test_q03_chains` (from 11-20 to 11-24, budget full): five rows — `2026-11-20 10:00:00` episodes 2, days 1,
    duration 30.1, profit 5.0, actionable True; `2026-11-20 23:00:00` episodes 3, days 3, duration 90600.0, profit
    10.0, actionable False; `2026-11-22 01:00:00` episodes 2, duration 70.0; `2026-11-24 00:00:00` (no predecessor);
    `2026-11-24 05:00:00`. From 11-21: the 11-20 openers are gone; budget 1k → profit 4.0 and 8.0 for the first two.
  - `test_q03_incomplete_day`: 11-22 flagged incomplete → its opportunity left out by default.
  - `test_q04_survival`: pair A over 11-20..11-24: `opportunities 4` (e1, e3, e6, e9; not the e8 continues piece),
    `known_1s 3`, `still_1s_pct 66.7`, `profit_left_1s_pct 57.9` (11 ÷ 19, the unknown e9 left out).
  - `test_lint_clean` for both.
- [x] **Step 2: Run** `.venv/bin/python -m unittest tests.test_queries_episodes -v` → fail.
- [x] **Step 3: Write** the two files.
- [x] **Step 4: Run** tests and suite → pass.
- [x] **Step 5: Commit** `git commit -m "Query library: Q3 opportunities, Q4 survival by reaction time"`

### Task 8: Q7 maker results and Q8 market activity

**Files:**
- Create: `research/queries/q07a_maker_fills.sql`, `q07b_maker_summary.sql`, `q07c_maker_baseline.sql`,
  `q08_market_activity.sql`
- Test: `tests/test_queries_maker.py`

**Interfaces:**
- Consumes: Task 2.
- Produces:
  - Common Q7 params: `from`, `to`, `pair`, `rule_status`, `maker_venue: choice(all, kalshi, poly)`,
    `include_incomplete`; Q7a/b add `cancel_model: choice(pessimistic, pro-rata)` (default `pessimistic`) and
    `latency_ms: choice(250, 1000, 5000)` (default `1000`, compared as `CAST({{latency_ms}} AS BIGINT)`); Q7c adds
    `model: choice(all, queue, through)`.
  - **q07a** columns `fill_utc, date, pair_id, kalshi_question, rule_status, maker_venue, side, kind, price, size,
    quoted_edge_c, realized_edge_c, profit, capital, annualized_pct, markout_1s_c, markout_10s_c, markout_60s_c, stale,
    uncertain`; order `fill_utc, pair_id, maker_venue, side`, then the rest.
  - **q07b** one row per `pair_id, maker_venue`: `kalshi_question, rule_status, fills, contracts, quoted_edge_c,
    realized_edge_c` (weighted by `size`), `profit, annualized_pct` (weighted by `capital`), `markout_0s_c,
    markout_1s_c, markout_10s_c, markout_60s_c` (weighted by `size` over fills where known); order
    `profit DESC, pair_id, maker_venue`.
  - **q07c** (`maker_fills_baseline`, rule status and question from the latest pairs row) one row per `pair_id, model,
    maker_venue`: `kalshi_question, rule_status, fills, contracts, quoted_edge_c, realized_edge_c, profit,
    annualized_pct` (weights as Q7b); order `profit DESC, pair_id, model, maker_venue`.
  - **q08** params `from`, `to`, `pair`, `venue: choice(all, kalshi, poly)`, `include_suspect`,
    `include_incomplete`. One row per `date, pair_id, venue` from a FULL OUTER JOIN of trade totals (trades matched by
    `market` = that day's `kalshi_ticker` or `poly_yes_token`) and quote totals (that venue's columns of the pair's
    counted rows): `kalshi_question, trades, contracts, dollar_volume` (size × YES price for `buy_yes`, × (1 − YES
    price) for `sell_yes`), `typical_spread_c` (time-weighted median of `100 × ((1 − no_bid) − yes_bid)` over counted
    rows with both bids), `both_sides_pct` (time with both bids ÷ counted time); missing counts are 0. Order
    `date, pair_id, venue`.

- [x] **Step 1: Write the failing tests:**
  - `test_q07b_weights`: two kalshi fills of pair A (pessimistic, 1000 ms): size 10, quoted 2.0, realized 1.0, profit
    0.10, capital 5, annualized 10, markout_1s −1.0; size 30, quoted 1.0, realized 2.0, profit 0.60, capital 15,
    annualized 20, markout_1s NULL; plus one pro-rata fill (excluded) → `fills 2, contracts 40, quoted_edge_c 1.25,
    realized_edge_c 1.75, profit 0.70, annualized_pct 17.5, markout_1s_c -1.00`.
  - `test_q07a_rows` (the two fills, ordered) and `test_q07c_models` (two baseline fills of `queue`, one of `through`
    → two rows); a pair with no pairs row still appears with empty names.
  - `test_q08_activity`: kalshi trades of A's ticker on 11-20: buy_yes 10 @ 0.40, sell_yes 5 @ 0.60 → `trades 2,
    contracts 15, dollar_volume 6.00`; quotes: 1 h with k_yes 0.40 / k_no 0.55 (5¢), 3 h with 0.40 / 0.50 (10¢), 1 h
    with k_no NULL → `typical_spread_c 10.00, both_sides_pct 80.0`; the poly row has `trades 0`.
  - `test_lint_clean` for all four.
- [x] **Step 2: Run** `.venv/bin/python -m unittest tests.test_queries_maker -v` → fail.
- [x] **Step 3: Write** the four files.
- [x] **Step 4: Run** tests and suite → pass.
- [x] **Step 5: Commit** `git commit -m "Query library: Q7 maker results, Q8 market activity"`

### Task 9: Engine check

**Files:**
- Create: `research/check_engines.py`
- Test: `tests/test_check_engines.py`

**Interfaces:**
- Consumes: Tasks 1–2 (`load_all`, `resolve_defaults`, `fill`, `run`, `views`).
- Produces:
  - `normalize(v) -> str` (None → `""`, bool → `"true"`/`"false"`, Decimal/int/str → `str(v)`, float →
    `repr(v)`); `compare(duck: list[tuple], athena: list[list[str]]) -> list[tuple[int, tuple, tuple]]` (row index and
    both normalized rows for each difference, including a length difference)
  - `athena_rows(client, sql, database, workgroup, poll_s=1.0, sleep=time.sleep) -> tuple[list[str], list[list[str]],
    int]` (columns, rows as strings, bytes scanned; follows `NextToken`; drops the header row of the first page; raises
    on FAILED/CANCELLED with Athena's reason)
  - `busiest_pair(con, from_date, to_date) -> str` (most `pair_quotes` rows in range)
  - `main(argv=None, athena=None, data=None) -> int`: `python -m research.check_engines --from D --to D
    [--source S] [--only q01,q05] [--region us-east-2] [--stack prediction-market-arb]`. Reads the stack outputs
    `AthenaWorkGroupName`, `GlueDatabaseName` (and the source `s3://<DataBucketName>` when `--source` is not given),
    never printing them; for each query fills its defaults with `from`/`to` overridden and required `pair` params set
    to the busiest pair; runs the body in DuckDB (`run`) and Athena; prints `q01_gap_overview  OK  57 rows` or
    `… DIFF 3 of 57 rows` with the first three differences; ends with the total scanned MB and cost (`$5` per TB).
    Exit 0 when all match, 1 otherwise.

- [x] **Step 1: Write the failing tests:** `test_normalize_and_compare` (`Decimal("1.50")` vs `"1.50"` equal; `True`
  vs `"true"`; `None` vs `""`; one differing cell reported with its index; an extra Athena row reported);
  `test_athena_rows_pages` (a fake client: QUEUED then SUCCEEDED, two result pages, header only on the first →
  three data rows, scanned bytes from the execution); `test_athena_failure` (FAILED with a reason → raises with it);
  `test_main_with_fakes` (fixture data with a q99 sample folder; the fake Athena returns the DuckDB rows as strings →
  output contains `OK`, exit 0; a changed cell → `DIFF`, exit 1).
- [x] **Step 2: Run** `.venv/bin/python -m unittest tests.test_check_engines -v` → fail.
- [x] **Step 3: Implement** `research/check_engines.py`.
- [x] **Step 4: Run** tests and suite → pass.
- [x] **Step 5: Commit** `git commit -m "Query library: engine check (DuckDB vs Athena)"`

### Task 10: Real-data checks, speed and docs

**Files:**
- Create: `research/crosscheck.py`
- Test: `tests/test_crosscheck.py`
- Modify: `docs/RESEARCH_PAGE_DESIGN.md` (add §5.10 Results), `TASKS.md` (3.H), `README.md` (a short "Query
  library" paragraph: where the files are, `python -m research.query`, `--lint`, the engine check)

**Interfaces:**
- Consumes: Tasks 1–9; `analysis.episodes._summary_groups`.
- Produces in `research/crosscheck.py` (plain Python loops over rows as dicts, independent of the SQL):
  `gap_overview(rows, min_gap_c=0) -> dict` (`hours_covered, positive_pct, tradable_pct, max_gap_c`);
  `stale_shares(rows, n_s=60) -> dict` (stepping through each row at 100 ms resolution, not the interval formula);
  `moves(rows, min_move_c=1.0) -> dict[str, dict]` (per leader: `moves, known_60s, followed_1s, followed_10s,
  followed_60s`); `count_opportunities(episode_rows) -> int` (distinct groups from `_summary_groups`); CLI
  `python -m research.crosscheck --date D --pair P [--source S]` printing SQL and Python values side by side.

- [x] **Step 1: Write the failing tests** `tests/test_crosscheck.py`: each function on the Task 4–7 fixture scenarios
  gives the same numbers as the SQL tests (Q1 75.0/25.0; Q5 37.5/16.7 within 0.2; Q6 moves 3 and 2 at 1¢, 4 and 2
  at 0.5¢; opportunities 5).
- [x] **Step 2: Run** → fail. **Step 3: Implement.** **Step 4: Run** tests and suite → pass. **Commit**
  `git commit -m "Query library: Python cross-checks for real data"`.
- [x] **Step 5: Real data (after the Nov 21 fee rebuild).** With AWS credentials:
  - `python -m research.query --lint` → no problems; record the largest encoded length.
  - `python -m research.check_engines --from 2026-11-24 --to 2026-11-26` → every query OK (fix any difference in the
    query, with a test, before going on); record the cost.
  - `python -m research.crosscheck --date 2026-11-25 --pair <busiest>` → Q1, Q5 (within 0.2 points), Q6 equal; Q3's
    count for Nov 16 – Dec 1 equals `count_opportunities` of the same episodes; Q9 equals `daily_quality`; Q7b's
    fills, contracts and profit equal the sums over Q7a's rows for the same filters.
  - Speed: each query with defaults on 7 days in DuckDB on the laptop: seconds and peak memory
    (`resource.getrusage`), recorded as the first input to 3.I's engine rule.
- [x] **Step 6: Docs.** Design §5.10 Results (checks, costs, speed, anything learned); TASKS.md 3.H done with the
  commits; README paragraph; this plan's Progress line. Commit
  `git commit -m "3.H done: query library checked on real data"`.
