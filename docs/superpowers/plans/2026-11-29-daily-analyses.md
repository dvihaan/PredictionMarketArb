# Daily Analyses Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Progress:** Tasks 1–7 of 8 done (07c1814, d623c21, 047b455, f479917, 69e9f49, d730c5e, 9c7ff1d); next: Task 8 (real-data checks).

**Goal:** Make every analysis produce one final, reproducible result per day that a transient machine can build and publish: book files in time order, rows read in order under a memory cap, each day started from the previous day's end state, episodes and maker runs cut at midnight, and per-day output files.

**Architecture:** Compaction gains an opt-in time sort (and a one-time re-sort of existing days). The data loader keeps DuckDB's row order under its memory cap, reads the end-of-day books state and results tables, and the manifest lists results tables. A new `analysis/seed.py` builds a day's starting books and current-market set from the previous day's end-of-day state and `pair_quotes`. The episodes, live maker and baseline maker models gain a `seed` step and a per-day ("cut") mode; the command line uses it by default for live days and writes per-day Parquet files.

**Tech Stack:** Python 3.12, DuckDB 2.0, pyarrow 26, `unittest`.

**Spec:** [docs/RESEARCH_PAGE_DESIGN.md](../../RESEARCH_PAGE_DESIGN.md) §4.5 (days and midnight, fixes 1 and 2), §4.8 (results layout), §4.3 (incomplete days), §3.4 (research seeding).

## Global Constraints

- Vihaan's episode and maker rules are unchanged; only how runs are cut and seeded changes. `analysis/edge.py` and `analysis/maker.py` are not edited.
- Polling-era days (before Nov 16) keep the continuous behaviour; `tests.test_episodes.LegacyReproductionTest` (157 episodes) and the baseline legacy check stay green.
- The library functions keep their current default (continuous); the command line defaults to cut mode for live days, with `--continuous` to keep one run.
- Results layout, locally and in S3: `results/<table>/date=D/<part>.parquet` (`curated/results/...` in S3). Parts: `part-0.parquet`, except live maker fills, one file per reaction time: `part-l<latency_ms>.parquet`.
- Book-file sorting is opt-in (`--sort-books`) until processing leaves the recorder machine (plan 3): sorting a day needs more memory than the recorder has free.
- Memory cap: `PMA_DUCKDB_MEMORY` keeps capping DuckDB but must never set `preserve_insertion_order = false`.
- Commit messages carry no Claude attribution. The repository is public: no account IDs, bucket names or hosts in code, tests or logs.

## Review Focus

1. A market whose pair is in two pairs (a shared Polymarket market) where only one pair was covered at midnight: the market is current (seed.py test pins this).
2. A day whose previous day has a state file but no `pair_quotes` (research failed that night): the day starts from empty books and says so, never from unvalidated books (seed.py and research tests pin this).
3. An episode open at midnight on a day that is "today" (partial): it stays `still_open` at the last tick, not `midnight` (episodes test pins this).
4. A maker run whose capital limit was reached on day 1: day 2 in cut mode quotes again; in continuous mode it does not (maker test pins this).
5. Polymarket rows of the same millisecond keep their file order after sorting (compaction test pins this), so the replay's tie order is unchanged.

---

### Task 1: Keep row order under the memory cap (fix 2)

**Files:**
- Modify: `analysis/data.py:168-177`
- Test: `tests/test_data.py`

**Interfaces:**
- Produces: `Data` with `PMA_DUCKDB_MEMORY` set: memory limit, spill folder and threads as today; `preserve_insertion_order` stays `true`.

- [x] **Step 1: Write the failing test** `DataTest.test_memory_cap_keeps_row_order`: with `PMA_DUCKDB_MEMORY=200MB` in the environment (patched), `open_data(<fixture store>).con.execute("SELECT current_setting('preserve_insertion_order')").fetchone()[0] is True` and `current_setting('memory_limit')` is not the default.
- [x] **Step 2: Run it and see it fail:** `.venv/bin/python -m unittest tests.test_data -v` → FAIL (`False`).
- [x] **Step 3: Remove the `SET preserve_insertion_order = false` line** and rewrite the comment: why order must be kept (the replay and the research tables read files in order; under `false` the Nov 24 episodes came out wrong, 145 instead of 141).
- [x] **Step 4: Run** `.venv/bin/python -m unittest discover -s tests` → all pass.
- [x] **Step 5: Commit** `git commit -m "Keep DuckDB row order under the memory cap (episodes were wrong under preserve_insertion_order=false)"`; update TASKS.md 3.G ("confirmed" bullet: fixed, with the commit).

### Task 2: Book files in time order (fix 1)

**Files:**
- Modify: `recorder/compact.py` (`process_day`, `main`, docstring)
- Test: `tests/test_compact.py`

**Interfaces:**
- Produces: `compact.sort_books(data: bytes) -> bytes`: the same rows sorted by `ts_ms`, stable (same-millisecond rows keep their order), written in row groups of `ROW_GROUP`, zstd.
- Produces: `process_day(store, d, log=print, depth=0, today=None, sort_books=False)`; CLI `--sort-books` (nightly and refresh pass it from plan 3) and `--resort-books` (with `--date`/`--days`: re-sort existing `curated/books/venue=*/date=D/part-0.parquet` in place, nothing else; logs rows per file).

- [x] **Step 1: Write the failing tests:**
  - `test_sorted_books_are_in_time_order`: reuse the `test_poly_flag_and_repair` raw fixture (suspect rows are held back, so the default output is out of order); with `sort_books=True` the Polymarket file's `ts_ms` is non-decreasing, and its rows as a multiset equal the unsorted run's rows.
  - `test_sort_keeps_same_millisecond_order`: `sort_books` on a hand-built file with rows `(ts=5,a) (ts=3,b) (ts=5,c) (ts=3,d)` returns `b d a c`.
  - `test_resort_existing_day`: write an unsorted day, run `main(["--store", dir, "--date", D, "--resort-books"])`, the file is now sorted, coverage/trades/state files untouched (bytes equal), and a second run leaves it byte-identical.
- [x] **Step 2: Run** `.venv/bin/python -m unittest tests.test_compact -v` → the three new tests fail.
- [x] **Step 3: Implement** with pyarrow (`pq.read_table` → `Table.sort_by("ts_ms")`, which is a stable sort → `pq.write_table(row_group_size=ROW_GROUP, compression="zstd")`). Update the module docstring: files are in time order when written with `--sort-books`.
- [x] **Step 4: Run** the whole suite → pass.
- [x] **Step 5: Commit** `git commit -m "Compaction: optional time-sorted book files and a one-time re-sort"`.

### Task 3: Results tables and state files in the data layer

**Files:**
- Modify: `recorder/compact.py` (`write_manifest`, `load_state`), `analysis/data.py` (`LocalSource.manifest`, `CachedSource`, `Data.__init__`), `analysis/research.py` (`_table_path`)
- Test: `tests/test_compact.py`, `tests/test_data.py`, `tests/test_research.py`

**Interfaces:**
- Produces: manifest table names `results/<table>` for keys `curated/results/<table>/date=D/<part>.parquet`; keys under `curated/results/_status/` and `curated/_state/` are not listed. Both `write_manifest` and `LocalSource.manifest` (no-manifest fallback) group this way.
- Produces: DuckDB view names with `/` replaced by `_` (`results_pair_quotes`); `Data.tables` keyed by the view name.
- Produces: `Data.read_key(key: str) -> bytes | None` (any store key, e.g. `curated/_state/books/date=D.json`; `None` if absent). `LocalSource` reads the file; `CachedSource` fetches through `_get` and caches it like other files.
- Produces: `compact.parse_state(raw: bytes) -> {"kalshi": {ticker: KalshiBook}, "poly": {token: PolyBook}}`; `load_state` uses it.
- Produces: research's local layout `<out>/results/<table>/date=D/part-0.parquet` (was `<out>/research/...`).

- [x] **Step 1: Write the failing tests:**
  - compact: `test_manifest_lists_results_tables`: a store with `curated/results/pair_quotes/date=D/part-0.parquet`, `curated/results/maker_fills_live/date=D/part-l250.parquet` and `curated/results/_status/date=D.json` → manifest tables `results/pair_quotes` and `results/maker_fills_live` with `date == D`, and no `_status` entry.
  - data: `test_results_view_and_read_key`: the view `results_pair_quotes` exists and counts the rows; `read_key("curated/_state/books/date=D.json")` returns the bytes written; `read_key("nope")` is `None`.
  - research: update `_table_path` expectations (`results/` instead of `research/`) in the existing tests.
- [x] **Step 2: Run** `.venv/bin/python -m unittest tests.test_compact tests.test_data tests.test_research -v` → new tests fail.
- [x] **Step 3: Implement**; also update `summary_from_files` and the `--check` reader in `analysis/run.py` to the new path, and the 3.F text in docs/RESEARCH_PAGE_DESIGN.md §3.3 ("laptop: under `--out`/results").
- [x] **Step 4: Run** the whole suite → pass.
- [x] **Step 5: Commit** `git commit -m "Results tables in the manifest and data views; read state files; research output under results/"`.

### Task 4: A day's starting state (`analysis/seed.py`)

**Files:**
- Create: `analysis/seed.py`
- Modify: `analysis/research.py` (`load_seed`)
- Test: `tests/test_seed.py`, `tests/test_research.py`

**Interfaces:**
- Consumes: `Data.read_key`, `Data.files("results/pair_quotes", d)` (Task 3), `compact.parse_state` (Task 3), `recorder.books` `yes_bids()/no_bids()` (25 levels).
- Produces: `Seed` (dataclass): `rows: dict[(venue, market), dict]` (replay-shaped rows: `ts_ms` = day start, `venue`, `market`, `source="seed"`, `suspect=False`, `suspect_levels=None`, `yes_bids`, `no_bids` as `[(price, size)]`), `valid: set[(venue, market)]`, `day_start_ms: int`.
- Produces: `day_seed(data, d, results_dir=None) -> Seed | None`. Books from `curated/_state/books/date=<d-1>.json`; current markets from the last row per pair of `<d-1>`'s `pair_quotes` (`results_dir/results/pair_quotes/...` first, else the source): both markets of a `covered` pair are valid. Returns `None` if either input is missing (the caller starts empty and logs it).
- Produces: `research.load_seed(out_dir, d, data=None)`: as today from `out_dir`, else from `data` (`Data.files("results/pair_quotes", d-1)`).

- [x] **Step 1: Write the failing tests** (`tests/test_seed.py`, a local store built like `tests/test_research.Store`, plus a state file written with `compact.dump_state`):
  - `test_rows_match_compaction_levels`: a Kalshi book with 30 levels → the seed row's `yes_bids` equals `[(p, s) for p, s in KalshiBook.yes_bids()]` (25 levels), `ts_ms == day start`.
  - `test_covered_pair_markets_are_valid`: pair P covered on its last row, pair Q not → P's two markets valid, Q's not.
  - `test_shared_market_valid_if_any_pair_covered` (Review Focus 1).
  - `test_missing_inputs_give_none`: no state file → `None`; state file but no `pair_quotes` → `None` (Review Focus 2).
  - research: `test_load_seed_falls_back_to_source`: nothing in `out_dir`, `pair_quotes` for D−1 in the store → the seed rows come from the store.
- [x] **Step 2: Run** `.venv/bin/python -m unittest tests.test_seed tests.test_research -v` → fail.
- [x] **Step 3: Implement** `seed.py`; `load_seed` falls back to `data`.
- [x] **Step 4: Run** the whole suite → pass.
- [x] **Step 5: Commit** `git commit -m "Seed: a day's starting books and current markets from the previous day's end state"`.

### Task 5: Episodes cut at midnight

**Files:**
- Modify: `analysis/episodes.py` (`Run`, `run_episodes`, `fields`, `row`)
- Test: `tests/test_episodes.py`

**Interfaces:**
- Consumes: `Seed`, `day_seed` (Task 4).
- Produces: `Run.seed(seed: Seed)`: copies `seed.rows` into `state`, `seed.valid` into `valid`, sets `self.seeded_at = seed.day_start_ms`, and evaluates every pair whose two markets are valid at `seed.day_start_ms` (episodes open there).
- Produces: `run_day(data, d, seed=None, today=None, log=print) -> (rows, run)`: one live day in a fresh `Run`; at the end, open episodes close at the day end (`d` + 24 h) with reason `midnight` if `d < today`, else at the last tick with `still_open` (Review Focus 3).
- Produces: `run_episodes(data, from_date=None, to_date=None, ..., cut=False, results_dir=None, today=None)`: `cut=True` runs polling-era days continuously (as today) and each live day with `run_day(data, d, day_seed(data, d, results_dir))`, logging `"<d>: no starting state (previous day's end state or pair_quotes missing): starting from empty books"` when the seed is `None`.
- Produces: column `continues` (bool) in `fields()` and `row()`: true when the episode started at `seeded_at`.

- [x] **Step 1: Write the failing tests** (`CutEpisodesTest`, two days D, D+1 in the existing `Store` helper; an edge that opens on D at 10:00 and lasts into D+1; a state file for D written with `dump_state` from the same books; `pair_quotes` for D with the pair covered on its last row):
  - `test_open_episode_ends_at_midnight`: day D's rows: one episode, `end_reason == "midnight"`, `start + duration == midnight`.
  - `test_next_day_continues_from_seed`: day D+1 with the seed: an episode starting exactly at D+1 00:00 with `continues = True`.
  - `test_without_seed_next_day_starts_at_first_tick`: `seed=None` → the D+1 episode starts at its first book change, `continues = False`.
  - `test_today_keeps_still_open`: `today = D` → the open episode ends at the last tick with `still_open`.
  - `test_cut_run_over_two_days`: `run_episodes(..., cut=True)` gives the union of the two `run_day` results.
- [x] **Step 2: Run** `.venv/bin/python -m unittest tests.test_episodes -v` → new tests fail; the existing ones pass.
- [x] **Step 3: Implement.** `continues` episodes get latency checks like any other (Vihaan's rules unchanged); Q4 queries (3.H) exclude `continues` rows, because their start is a day boundary, not a moment a trader reacted to.
- [x] **Step 4: Run** the whole suite → pass (legacy reproduction included).
- [x] **Step 5: Commit** `git commit -m "Episodes: per-day runs seeded from the previous day, open episodes end at midnight and continue next day"`.

### Task 6: Live maker and baseline maker cut at midnight

**Files:**
- Modify: `analysis/maker_live.py` (`LiveMaker`, `run_live`), `analysis/maker_baseline.py` (`Baseline`, `run_baseline`)
- Test: `tests/test_maker_live.py`, `tests/test_maker_baseline.py`

**Interfaces:**
- Consumes: `Seed`, `day_seed` (Task 4).
- Produces: `LiveMaker.seed(seed)` and `Baseline.seed(seed)`: set `state` and `valid` from the seed, and start covered time at `seed.day_start_ms` (`_prev_tick` / `last_ms`).
- Produces: `run_live(data, ..., cut=False, results_dir=None, today=None)` and `run_baseline(data, ..., cut=False, results_dir=None, today=None)`: with `cut=True`, each live day runs in a fresh model (so capital limits and queues restart daily), seeded from `day_seed`; quotes are pulled at the day end (`midnight`, complete days) or the last tick (today). The returned model object for the summary is a merge of the per-day ones (fills concatenated; `covered_ms`, trade counts and `skipped_days` summed/joined); add a small `merge(models)` helper in each module.

- [x] **Step 1: Write the failing tests:**
  - maker live `test_cut_restarts_capital_daily` (Review Focus 4): `cap_total` small enough that day D fills it; continuous run: no fills on D+1; cut run: fills on D+1.
  - maker live `test_seeded_day_quotes_from_midnight`: with a seed, an order is placed at D+1 00:00 and a trade at 00:00:05 fills it; without a seed, nothing fills before the first book change.
  - baseline `test_cut_resets_per_day` and `test_seeded_day_quotes_from_midnight` (same shapes, baseline fill rules).
- [x] **Step 2: Run** `.venv/bin/python -m unittest tests.test_maker_live tests.test_maker_baseline -v` → new tests fail.
- [x] **Step 3: Implement.**
- [x] **Step 4: Run** the whole suite → pass.
- [x] **Step 5: Commit** `git commit -m "Maker models: per-day runs seeded from the previous day; capital limits restart daily"`.

### Task 7: Command line: cut by default, per-day files, research completeness

**Files:**
- Modify: `analysis/run.py`, `analysis/episodes.py`, `analysis/maker_live.py`, `analysis/maker_baseline.py`, `analysis/research.py`
- Test: `tests/test_research.py`, `tests/test_episodes.py`, `tests/test_maker_live.py`

**Interfaces:**
- Produces: explicit Arrow schemas `episodes.EPISODES_SCHEMA`, `maker_live.SCHEMA`, `maker_baseline.SCHEMA`, one field per name in `fields()`/`FIELDS` in the same order (strings for ids, text and `*_utc`; `float64` for amounts, prices, sizes, percentages, durations; `int64` for counts and `latency_ms`; `bool` for flags).
- Produces: `write_day_files(out_dir, table, rows_by_date: dict[str, list[dict]], schema, part="part-0") -> list[str]` in `analysis/run.py`: one file per date under `<out>/results/<table>/date=D/`, a zero-row file for a date with no rows.
- Produces: CLI flags on `episodes`, `maker-baseline`, `maker-live`: `--continuous` (old behaviour), `--partitioned` (per-day files; table names `episodes`, `maker_fills_baseline`, `maker_fills_live`; live maker files `part-l<latency>.parquet`). Without `--partitioned` the single CSV + Parquet output stays as today.
- Produces: `research --incomplete REASON` (repeatable) and `DAILY_QUALITY_SCHEMA` gains `complete` (bool) and `incomplete_reason` (string, reasons joined with `; `). A research day that starts without a seed while its previous day is a live day is marked incomplete with `previous day's results missing: started from empty books` on its own.

- [x] **Step 1: Write the failing tests:**
  - `test_schemas_cover_fields` (episodes, maker live, maker baseline): schema names == `fields()`/`FIELDS`.
  - `test_cli_partitioned_episodes`: `run.main(["episodes", "--source", store, "--from", D, "--to", D+1, "--out", out, "--partitioned"])` → `out/results/episodes/date=D/part-0.parquet` and `date=D+1/part-0.parquet`, read with `pq.ParquetFile(...).read()` against `EPISODES_SCHEMA`.
  - `test_cli_partitioned_maker_live_parts`: `--latency 250 --partitioned` → only `part-l250.parquet` for each date.
  - `test_cli_continuous_matches_library_default`: `--continuous` rows equal `run_episodes(..., cut=False)`.
  - research `test_incomplete_flags`: `--incomplete "polymarket re-fetch failed"` → every `daily_quality` row of that day has `complete = False` and that reason; a second live day run alone without its previous day's results → `complete = False` with the empty-books reason; a normal seeded day → `complete = True`, reason empty.
- [x] **Step 2: Run** the three test modules → new tests fail.
- [x] **Step 3: Implement**; update the `analysis/run.py` docstring (cut by default for live days, `--continuous`, `--partitioned`).
- [x] **Step 4: Run** the whole suite → pass.
- [x] **Step 5: Commit** `git commit -m "Command line: per-day runs by default, per-day result files, research completeness flags"`.

### Task 8: Verify on real data and record the results

**Files:**
- Modify: `TASKS.md`, `docs/RESEARCH_PAGE_DESIGN.md` (§4 results note)
- Scratch only: comparison scripts and outputs in the session scratchpad (not committed)

- [ ] **Step 1: Fix 2 on real data.** Nov 24 episodes with `PMA_DUCKDB_MEMORY=200MB`, `--continuous`, against the uncapped run. Expected: 141 episodes, $2,093.63, 0 differing rows.
- [ ] **Step 2: Fix 1 on real data.** Copy the cached store (real folders, file links; the store lister does not follow folder links), run `--resort-books` on Nov 20 and Nov 24 in the copy, then Nov 24 episodes (`--continuous`) and the research tables for Nov 20 and Nov 24. Expected: identical to the unsorted runs; episodes peak below 1 GB with the 200 MB cap.
- [ ] **Step 3: Seeding on real data.** Download `curated/_state/books/date=2026-11-24.json` (the cache does not hold `_state/`; `aws s3 cp` with the bucket from the stack outputs, never printed). With `results_dir` holding the research `pair_quotes` for Nov 24, run Nov 25 in cut mode. Expected: the episodes starting on Nov 25 that are not `continues` have the same `(pair_id, basket, start_utc)` set as the episodes starting on Nov 25 in a continuous Nov 24–25 run (154); the 11 Nov 24 opportunities appear as `continues` pieces at 00:00.
- [ ] **Step 4: Rerun the 3.F check** with the fixed loader: `python -m analysis.run research --from 2026-11-16 --to 2026-11-27 --check` with `PMA_DUCKDB_MEMORY=200MB`. Expected: 0 tradable rows outside an episode, 0 episodes starting without a positive gap; record the new episode count beside the old 13,907.
- [ ] **Step 5: Record** the numbers in TASKS.md (3.G) and a results note at the end of design §4.5; commit `git commit -m "3.G: real-data checks of sorted books, ordered reads and per-day seeding"`.
