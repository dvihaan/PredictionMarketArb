# Research Tables (Stage 3.F) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Progress:** done 2026-11-29: Tasks 1–5 (bcae517, df8ac71, 9e7810a, 99e5db5; real-data checks eeca2cb), final review fixes 70ddcec and 289844f; results in TASKS.md 3.F and design §3. The steps below were not ticked as the work went.

**Goal:** Build `pair_quotes`, `pairs` and `daily_quality` for live days from the curated tables, with a command that writes them as daily Parquet partitions and checks them against `edge.py` and the episodes.

**Architecture:** `analysis/research.py`. DuckDB reduces each venue's book file to the rows where a market's best level (or suspect state) changed; a Python `QuoteBuilder` merges both venues and the coverage events per pair, using `edge.walk` on the top level for the gap and tradable flag. `analysis/run.py` gets a `research` command.

**Tech Stack:** Python 3.12, DuckDB 2.0.0 (laptop), pyarrow 26.0.1, unittest.

**Spec:** [docs/RESEARCH_PAGE_DESIGN.md](../../RESEARCH_PAGE_DESIGN.md) §3.

## Global Constraints

- `analysis/edge.py` and `analysis/maker.py` stay unchanged; their tests stay green.
- Live days only: skip days where `replay.era(data, d) == "legacy"`.
- Gap = `edge.walk` top edge on the single best level of each side; basket names `P_YES+K_NO`, `P_NO+K_YES` (column suffixes `pyes_kno`, `pno_kyes`); gap in cents rounded to 4 dp; return per year rounded to 2 dp.
- Coverage rules identical to `episodes.Run.run_live_day`: recorder `stopped` → hole for all; `started` → all markets invalid, and if no `stopped` came first the hole begins at the last book ms; venue `disconnected` → that venue's markets invalid; `market_closed` → that market invalid. A market is valid again from its next book row. Coverage events at a millisecond apply before book rows at that millisecond.
- Rows with the same `ts_ms` are applied together; a pair emits at most one row per millisecond.
- Every pair in the day's pairs file has a row at 00:00; for a complete day, each pair's `dur_ms` sums to 86,400,000.
- Output layout: `<out>/research/<table>/date=D/part-0.parquet`, zstd, explicit pyarrow schemas.
- No Claude attribution in commits.

## Review Focus

- One Polymarket market used by two pairs: both pairs get rows from its changes (test in Task 2).
- An empty book side (no YES or no NO bids): bid and gap empty, tradable false, no crash (Task 2).
- A pair whose markets never have rows that day: one hole row of 24 h (Task 3).
- A day with no book file for one venue: all pairs are holes, no crash (Task 3).
- Several Kalshi rows in one millisecond: one row reflecting the last (Task 1).

---

### Task 1: Top-of-book change extraction (SQL)

**Files:**
- Create: `analysis/research.py`
- Test: `tests/test_research.py`

**Interfaces:**
- Produces: `top_changes(con, path) -> list[dict]` with keys `ts_ms, market, source, yb, ys, nb, ns, suspect, suspect_levels` (levels as list of `(side, price)` or None), ordered by `(ts_ms, file row)`. `book_counts(con, path) -> dict` with `book_rows, suspect_rows, markets, rest_repairs`, and `suspect_tops`: for each suspect row, `{"yb", "nb", "suspect": True, "suspect_levels"}` (suspect rows are few, ~1% of Polymarket rows).
- Test helper (in `tests/test_research.py`): `class Store` like `tests/test_episodes.py` but multi-day: `k(day, ms, **kw)`, `p(day, ms, **kw)`, `cov(day, ms, venue, event, **detail)`, `trade(day, venue, ts_ms, recv_ms)`, `finish()`; days are `D1 = "2026-11-18"`, `D2 = "2026-11-19"`, `T1`/`T2` their midnight ms.

- [ ] **Step 1: Write the failing tests**

`test_top_changes_keeps_only_top_changes_and_snapshots`: rows for market K at ms 0 (yes 0.5×10), 5 (deep level added, top same), 9 (top size 10→12), 9 again in the same ms (top 0.51×3), 20 (source "snapshot", same top). Assert returned `(ts_ms - T1, yb, ys)` == `[(0, 0.5, 10), (9, 0.51, 3), (20, 0.51, 3)]`.

`test_top_changes_keeps_suspect_changes`: same top, row 2 `suspect=True, levels=[("no", 0.4)]` → it is kept with `suspect_levels == [("no", 0.4)]`.

`test_book_counts`: 3 rows, 1 suspect (levels `[("no", 0.4)]`), 2 markets, 1 `rest_repair` → counts `{"book_rows": 3, "suspect_rows": 1, "markets": 2, "rest_repairs": 1}` and `len(suspect_tops) == 1` with `suspect_levels == [("no", 0.4)]`.

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv/bin/python -m unittest tests.test_research -v`
Expected: ImportError / FAIL (`analysis.research` missing).

- [ ] **Step 3: Implement `top_changes` and `book_counts`**

One query per file; window over `market` ordered by `ts_ms, file_row_number`:

```sql
WITH r AS (
  SELECT ts_ms, market, source, suspect, {levels_col} AS suspect_levels, file_row_number AS rn,
         yes_bids[1].price AS yb, yes_bids[1].size AS ys, no_bids[1].price AS nb, no_bids[1].size AS ns
  FROM read_parquet(?, file_row_number = true)),
last_in_ms AS (
  SELECT * FROM r QUALIFY row_number() OVER (PARTITION BY market, ts_ms ORDER BY rn DESC) = 1),
x AS (
  SELECT *, lag(yb) OVER w AS pyb, lag(ys) OVER w AS pys, lag(nb) OVER w AS pnb, lag(ns) OVER w AS pns,
         lag(suspect) OVER w AS psus, lag(suspect_levels) OVER w AS plev, row_number() OVER w AS k
  FROM last_in_ms WINDOW w AS (PARTITION BY market ORDER BY ts_ms, rn))
SELECT ts_ms, market, source, yb, ys, nb, ns, suspect, suspect_levels FROM x
WHERE k = 1 OR source IN ('snapshot', 'rest_repair')
   OR yb IS DISTINCT FROM pyb OR ys IS DISTINCT FROM pys OR nb IS DISTINCT FROM pnb OR ns IS DISTINCT FROM pns
   OR suspect IS DISTINCT FROM psus OR suspect_levels IS DISTINCT FROM plev
ORDER BY ts_ms, rn
```

`levels_col` handles legacy files without the column exactly as `replay._file_rows` does. Inline the path with `replay._sql_str`.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/python -m unittest tests.test_research -v`
Expected: PASS (3 tests).

- [ ] **Step 5: Commit**

```bash
git add analysis/research.py tests/test_research.py
git commit -m "3.F: extract top-of-book changes per book file"
```

### Task 2: QuoteBuilder (pair rows, gap, holes, ages, durations, midnight, seed)

**Files:**
- Modify: `analysis/research.py`
- Test: `tests/test_research.py`

**Interfaces:**
- Consumes: `top_changes` rows (Task 1); `edge.walk`, `edge.asks_from_opposite_bids`; `economics.annualize`; `episodes.BASKET_POLY_SIDE`.
- Produces:
  - `PAIR_QUOTES_SCHEMA` (pyarrow) with the columns of design §3.3 in that order (`date` comes from the path, not a column).
  - `quote_values(pair, kalshi_top, poly_top, ts_ms) -> dict` with the gap/size/tradable/ann columns for both directions; tops are dicts `yb, ys, nb, ns` (any may be None).
  - `top_suspect(venue, top) -> bool`: Kalshi → `top["suspect"]`; Polymarket → suspect and (levels None, or any `("yes", p)` with `yb` None or `p >= yb - 1e-9`, or any `("no", p)` with `nb` None or `p >= nb - 1e-9`).
  - `class QuoteBuilder(pairs, day_start_ms)` with `apply(ms, updates)` (updates: list of `(venue, market, top_row)` for one ms), `hole_all(ms)`, `invalidate_venue(ms, venue)`, `invalidate_market(ms, venue, market)`, `midnight(day_start_ms, pairs)`, `seed(rows)`, `finish(end_ms) -> list[dict]` (closes open rows, returns and clears finished rows). Markets keyed `("kalshi", ticker)` and `("poly", yes_token)`.

- [ ] **Step 1: Write the failing tests** (drive `QuoteBuilder` directly with dict tops; no files)

- `test_gap_and_tradable_match_edge_walk`: fees `kalshi_fee_rate=0.07, poly_fee_rate=0.02, poly_min_order=5`; Poly NO bid 0.60×100, Kalshi YES bid 0.47×100 → `gap_pyes_kno_c == round(walk([(0.4,100)],[(0.53,100)],0.02,0.07,poly_min_size=5).top_edge*100, 4)`, `size_pyes_kno == 100`, `tradable_pyes_kno is True`.
- `test_round_up_makes_one_contract_untradable`: same prices, sizes 1 and `poly_min_order=0`, gap > 0 but walk profit ≤ 0 → `tradable_pyes_kno is False`, gap still > 0.
- `test_min_order_blocks_tradable`: sizes 3, `poly_min_order=5` → `tradable_pyes_kno is False`.
- `test_empty_side_gives_empty_gap`: Poly with no NO bids → `gap_pyes_kno_c is None`, `tradable_pyes_kno is False`; the other direction still computed.
- `test_ann_pct`: `ann_pyes_kno_pct == round(economics.annualize(gap/cost, ts, est_resolution)*100, 2)` where cost = both offers + both taker fees; `None` when the gap ≤ 0.
- `test_rows_durations_and_changed_venue`: pair covered from ms 10 (both seen), Kalshi top change at 50, Poly size change at 80, `finish(T1 + 86_400_000)` → rows: hole 0–10 (`covered False`), 10 (`changed_venue` of the second market seen), 50 `kalshi`, 80 `poly`; `sum(dur_ms) == 86_400_000`.
- `test_unchanged_tuple_emits_nothing`: an update with the same top values adds no row.
- `test_ages_follow_price_not_size`: Kalshi price change at 50, size change at 70 → row at 70 has `k_age_ms == 20`.
- `test_hole_and_recovery`: `invalidate_venue(100, "poly")` → row at 100 `covered False` with empty prices; Poly update at 150 → row at 150 `covered True`.
- `test_shared_poly_market_feeds_two_pairs`: two pairs share yes_token Y → one Poly update emits a row for each pair.
- `test_top_suspect`: Kalshi suspect → True; Poly suspect with levels None → True; mark `("no", 0.62)` with `nb=0.60` → True; mark `("no", 0.30)` → False.
- `test_midnight_split_and_seed`: run day 1 then `midnight(T2, pairs)` and a change at T2+5 → day-2 rows start with a row at T2 (`changed_venue None`, same prices, `k_age_ms` = T2 − last Kalshi price change). A second builder seeded with day 1's last row per pair produces identical day-2 rows.

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv/bin/python -m unittest tests.test_research -v`
Expected: FAIL (`QuoteBuilder` undefined).

- [ ] **Step 3: Implement**

`quote_values`: for each basket build single-level asks with `asks_from_opposite_bids` (P_YES+K_NO: Poly NO bid, Kalshi YES bid; P_NO+K_YES: Poly YES bid, Kalshi NO bid), call `walk(..., poly_min_size=pair["poly_min_order"])`; gap = `top_edge`; tradable = `fill.size > 0 and fill.profit > 0`; cost per contract = `pp + kp + taker_fee(pr, pp) + taker_fee(kr, kp)`. Missing bid on either leg → gap/size/ann None, tradable False.

`QuoteBuilder` keeps: per market `top` (yb, ys, nb, ns, suspect flag) and `price_changed_ms` (last ms its yb or nb changed), a `valid` set, per pair the open row. `apply` updates markets, then for each affected pair builds the row tuple (covered, both tops, suspect); if it differs from the open row's tuple, closes the open row at `ms` and opens a new one with `changed_venue` = the pair's venue updated at `ms` (Kalshi if both). Invalidation opens hole rows (`covered False`, prices None, `changed_venue None`) for affected pairs that were covered. `midnight` closes all open rows at the day start, reopens them unchanged with `changed_venue None`, and swaps in the new day's pairs (pairs no longer listed are dropped; new pairs open a hole). `seed` restores market tops, `price_changed_ms = ts_ms - age`, and validity (a market is valid if any seeded covered row uses it).

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/python -m unittest tests.test_research -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add analysis/research.py tests/test_research.py
git commit -m "3.F: QuoteBuilder: pair rows, gap after fees, holes, ages, durations, midnight"
```

### Task 3: run_research over days, with pairs and daily_quality

**Files:**
- Modify: `analysis/research.py`
- Test: `tests/test_research.py`

**Interfaces:**
- Consumes: Tasks 1–2; `replay.era`, `replay.coverage`, `Data.files`, `Data.pairs`, `Data.tbill`.
- Produces: `run_research(data, from_date=None, to_date=None, seed=None, today=None, log=print) -> dict` mapping each processed date to `{"pair_quotes": [...], "pairs": [...], "daily_quality": [...]}`; `PAIRS_SCHEMA`, `DAILY_QUALITY_SCHEMA`; `PAIR_FIELDS` (pairs-file fields copied, in order: `pair_id, family, rule_status, rule_note, est_resolution, kalshi_ticker, kalshi_question, kalshi_fee_rate, kalshi_maker_fee_rate, poly_market_id, poly_question, poly_yes_token, poly_condition_id, poly_fee_rate, poly_maker_fee_rate, poly_min_order`, then `tbill_pct`).

- [ ] **Step 1: Write the failing tests** (through the `Store` helper and `open_data(tmp)`)

- `test_two_day_run_end_to_end`: one pair, books both days, a Poly `disconnected` at D1 10:00 and a snapshot at 10:05 → D1 rows include a hole from 10:00 to 10:05; each day's `sum(dur_ms) == 86_400_000`; D2 first row at `T2` with `changed_venue None`.
- `test_recorder_started_without_stop`: last book at ms 1000, `recorder started` at 5000 → hole row begins at 1000.
- `test_market_never_seen_is_one_hole`: a second pair whose markets have no rows → exactly one row, `covered False`, `dur_ms == 86_400_000`.
- `test_missing_venue_file`: no Poly book file → every row `covered False`, no exception.
- `test_legacy_day_skipped`: a day whose book file is `part-legacy.parquet` → not in the result.
- `test_pairs_table`: rows equal the pairs file's fields plus `tbill_pct == 4.0`.
- `test_daily_quality`: Kalshi 3 rows (1 suspect); Poly 2 rows incl. 1 `rest_repair` with a marked best level; Kalshi `resync` ×2; Poly `disconnected` at 10:00 and `connected` at 10:30; trades Poly 3 (1 without `recv_ms`) → Kalshi row `book_rows 3, suspect_rows 1, repairs 2`; Poly row `repairs 1, suspect_top_rows` per `top_suspect`, `disconnects 1, hole_min 30.0, trades 3, trades_untimed 1`.
- `test_today_ends_at_last_event`: with `today=D1`, the last row's `dur_ms` ends at the last event, not midnight.

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv/bin/python -m unittest tests.test_research -v`
Expected: FAIL (`run_research` undefined).

- [ ] **Step 3: Implement `run_research`**

Per live date: set the day's pairs (`data.pairs(d)`), merge `replay.coverage` events (kind 0) with grouped `top_changes` of both venue files (kind 1) via `heapq.merge` on `(ms, kind)`, apply the coverage rules from Global Constraints, then `finish(day_end)` where day_end = midnight, or the last event ms when `d >= today`. Between consecutive dates call `midnight`. `seed` (list of the previous day's last rows per pair) is passed to the builder before the first date. `daily_quality`: `book_counts` per venue file; `suspect_top_rows` = number of `suspect_tops` for which `top_suspect(venue, row)` is true; Kalshi `repairs` = coverage `resync` count, Polymarket `repairs` = `rest_repairs`; `disconnects`/`hole_min` from venue `disconnected`→`connected` and recorder `stopped`→`started` (both venues), capped at day end; trades from `Data.files("trades", d, venue=v)`.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/python -m unittest tests.test_research -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add analysis/research.py tests/test_research.py
git commit -m "3.F: run_research over days; pairs and daily_quality tables"
```

### Task 4: `research` command, output files, seeding, episode check

**Files:**
- Modify: `analysis/run.py`, `analysis/research.py`
- Test: `tests/test_research.py`

**Interfaces:**
- Consumes: Task 3; `episodes.Run`.
- Produces: `write_tables(out_dir, result) -> list[str]` (paths written); `load_seed(out_dir, d) -> list[dict] | None` (each pair's last row from `<out>/research/pair_quotes/date=<d-1>/part-0.parquet`); `check_against_episodes(quote_rows, episodes) -> dict` with `tradable_rows, outside_episode, episodes, start_without_gap` (episodes as `Run.tracker.done` dicts: `pair["pair_id"], basket, start, end`); `summary(result) -> list[str]`. CLI: `python -m analysis.run research --from D --to D [--source] [--out] [--cache] [--check]`.

- [ ] **Step 1: Write the failing tests**

- `test_write_and_seed_roundtrip`: run D1 → `write_tables`; `load_seed(out, D2)` returns one row per pair; `run_research(D2, seed=…)` gives the same D2 rows as a two-day run.
- `test_check_against_episodes_clean`: synthetic day with one profitable stretch, fees 0 → `check_against_episodes(...)` returns `outside_episode == 0`, `start_without_gap == 0`, `episodes == 1`.
- `test_cli_research_writes_partitions`: `run.main(["research", "--source", tmp, "--from", D1, "--to", D1, "--out", out])` creates `out/research/pair_quotes/date=D1/part-0.parquet`, and likewise `pairs` and `daily_quality`.

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv/bin/python -m unittest tests.test_research -v`
Expected: FAIL.

- [ ] **Step 3: Implement** `write_tables`, `load_seed`, `check_against_episodes` (a tradable row is inside an episode of the same pair and basket if `start <= ts_ms <= end`; an episode's start is covered by the row with `ts_ms <= start < ts_ms + dur_ms`, which must have a positive gap for that basket), `summary` (per day: rows, MB written, covered hours, share of covered time with a positive gap and with a tradable gap, per direction), and `cmd_research` in `run.py` (seed from `load_seed(out, from)` when present; with `--check`, also run `episodes.Run` over the same live days and print the check).

- [ ] **Step 4: Run all tests**

Run: `.venv/bin/python -m unittest discover -s tests`
Expected: all pass (139 before + the new ones).

- [ ] **Step 5: Commit**

```bash
git add analysis/research.py analysis/run.py tests/test_research.py
git commit -m "3.F: research command: daily partitions, seeding, check against episodes"
```

### Task 5: Real-data verification (Nov 16–27) and records

**Files:**
- Modify: `TASKS.md`, `docs/RESEARCH_PAGE_DESIGN.md` (results only)

- [ ] **Step 1: Run on real data with peak memory**

Run: `PMA_URL=… PMA_PASSWORD=… /usr/bin/time -l .venv/bin/python -m analysis.run research --from 2026-11-16 --to 2026-11-27 --check --out <scratch>`
Expected: 12 days written; check reports `outside_episode 0` and `start_without_gap 0` (any exception explained case by case); peak RSS recorded.

- [ ] **Step 2: Independent gap check** — recompute `gap_*` from the stored best levels with `edge.walk` for every covered row of two days; expect 0 mismatches.

- [ ] **Step 3: Record** sizes per day, run time, peak memory, check results and first numbers (share of covered time with a positive and with a tradable gap) in TASKS.md 3.F; commit.

```bash
git add TASKS.md docs/RESEARCH_PAGE_DESIGN.md
git commit -m "3.F: verified on Nov 16-27; sizes, timing, memory, checks"
```
