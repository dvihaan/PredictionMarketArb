# Research page and research tables: design

> **Status:** one section per stage, written when Binoy approves that stage's design. Stages and decisions are
> tracked in [TASKS.md](../TASKS.md) (Stage 3, 3.F–3.N); the research questions are in
> [RESEARCH_QUESTIONS.md](RESEARCH_QUESTIONS.md).

## 1. Goal

Researchers (Vihaan and others, without AWS access) answer the research questions from the password-protected
web page:

- **Guided mode:** pick a question, set filters, see a table; the SQL it runs is shown beside the filters.
- **SQL mode:** write or edit queries, with guidance and a plain-English assistant (required).
- **Engines:** the browser (DuckDB) and Athena, both wherever possible. The browser is the default; Athena takes
  over when a query and its data would likely exhaust the browser's memory or crash the tab.
- No AWS credentials in the browser: the page password only, as today.

## 2. Stages

| Stage | What | Status |
|---|---|---|
| 3.F | Research tables: `pair_quotes`, `pairs`, `daily_quality` (this document, §3) | done 2026-11-29 |
| 3.G | Nightly publishing on transient machines: processing and analyses off the recorder, results tables, Glue, backfill (§4) | done 2026-12-02 |
| 3.H | Query library: the research questions as explained SQL, both engines where possible | done 2026-12-03 |
| 3.I | Research page: guided mode and SQL mode | done 2026-12-04 |
| 3.J | SQL-mode guidance | done 2026-12-04 |
| 3.K | Plain-English assistant | done 2026-12-04 |
| 3.L | Researcher guide | done 2026-12-05 (§7.12, §7.13) |
| 3.M | Pair explorer and daily report view | done 2026-12-06 (§8.11, §8.12) |
| 3.N | Move the old analyzer scripts to `deprecated/` | done 2026-12-05 (TASKS.md) |

## 3. Stage 3.F: research tables (approved by Binoy, 2026-11-28)

### 3.1 Why

The research questions need, per pair, both venues' best prices, the gap after fees, how long each state lasted,
and how stale each venue's quote was. Computing that from the raw books means lining up two venues' 25-level
books in time, the fee formula and the pairs list: too hard for most users' SQL and too heavy for a browser
(about 65 MB of books a day). A table holding only the moments when a best price or its size changes is about a
tenth of the rows (prototype on Nov 27: 234,502 rows, 2.3 MB for 55 pairs, before fees) and answers questions
1, 2, 5, 6 and 8. "Which venue moves first" and "stale quotes" become library queries on it (3.H), not tables.

The gap **before** fees was positive in 40% of Nov 27's rows, mostly 0.1–3¢ on long-dated pairs that fees
remove. So the gap after fees, a tradable flag and the return per year are part of the table.

### 3.2 Decisions

| # | Decision | Rationale |
|---|---|---|
| D1 | **Gap after fees** = cents per contract at the best prices: $1 minus both best offers minus both taker fees, exactly `edge.py`'s top edge. Plus the size at those prices (the smaller of the two best sizes) and a **tradable** flag: buying that size profits after Kalshi's fee round-up per order and meets Polymarket's minimum order. | The same formula as the episodes. The flag removes paper gaps: at 1 contract and 50¢ Kalshi's 1.75¢ fee rounds up to 2¢ and can erase a 1¢ gap. |
| D2 | **Live days only** (Nov 16 onward). | Nov 9–12 are 5-second polling with long holes: ages and "who moved first" mean little there. Those days stay in the episodes. |
| D3 | **Build: SQL first, then Python.** DuckDB reduces each day's book rows to the moments a market's best price, size or best-level suspect mark changed; Python lines up the two venues per pair and applies coverage, fees (`edge.walk` on the top level), ages and durations. | Low memory for the 1 GB server (the episodes' replay peaked at ~1 GB on the laptop), and the fee math and coverage rules are the same code paths as the episodes. |

Choices (Claude's, agreed by Binoy):

- **`dur_ms` on every row:** how long that state lasted, until the next change on either venue, a coverage hole or
  midnight. A share of time is then a plain `sum(dur_ms)`, identical in both engines and easy to write.
- **Coverage holes are rows** with `covered = false` and empty prices, so a hole is never counted as "gap" or "no
  gap". (`covered` is a small addition to the approved column list, for readable filters.)
- **Rows are split at midnight,** so each day stands alone; a day starts from the previous day's last state.
- **Age** = time since that venue's best price last changed (not its size, not deeper levels): a venue can keep
  updating deep levels while its best price is stale, and the best price is what makes a false gap.
- **Return per year** is the arbitrage alone: gap ÷ cost per contract (both offers plus fees), annualized to the
  pair's expected resolution date; empty when the gap isn't positive or resolution is within a day. The interest
  the venues pay stays in the episodes, which compare the total with the T-bill.
- **Wide layout:** one row holds both directions.

### 3.3 Tables

Output layout (laptop: under `--out`/results; nightly, 3.G: under `curated/results/`):
`<table>/date=D/part-0.parquet`.

**`pair_quotes`**: one row per pair each time either venue's best price, its size or its suspect mark changes,
plus coverage-hole rows and midnight splits.

| Column | Meaning |
|---|---|
| `pair_id` | the pair (`date` comes from the path) |
| `ts_ms` | when this state began: our receive time, epoch ms |
| `dur_ms` | how long it lasted (next change, coverage hole or midnight) |
| `covered` | both venues' books were current; false for a coverage hole (prices then empty) |
| `changed_venue` | `kalshi` or `poly` for a change; empty for a hole, the end of a hole or a midnight split |
| `k_yes_bid`, `k_yes_size`, `k_no_bid`, `k_no_size` | Kalshi best bids and their sizes |
| `p_yes_bid`, `p_yes_size`, `p_no_bid`, `p_no_size` | Polymarket best bids and sizes (a YES offer = 1 − NO bid) |
| `gap_pyes_kno_c`, `gap_pno_kyes_c` | gap after fees in each direction, cents per contract (Polymarket YES + Kalshi NO, and the reverse) |
| `size_pyes_kno`, `size_pno_kyes` | contracts available at those prices |
| `tradable_pyes_kno`, `tradable_pno_kyes` | buying that size profits after Kalshi's round-up and meets Polymarket's minimum |
| `ann_pyes_kno_pct`, `ann_pno_kyes_pct` | return per year to expected resolution (arbitrage only) |
| `k_age_ms`, `p_age_ms` | ms since each venue's best price last changed, at `ts_ms` |
| `suspect` | either venue's best level may be wrong (Kalshi suspect row; Polymarket suspect row with unknown levels, or a marked level at or above the best bid on either side) |

**`pairs`**: one row per pair per day: the pairs file's fields (questions, family, rule status and notes, fees,
minimum order, expected resolution, tickers and ids) plus `tbill_pct`, that day's 3-month T-bill yield.

**`daily_quality`**: one row per day per venue:

| Column | Meaning |
|---|---|
| `venue` | kalshi or poly (`date` from the path) |
| `markets` | markets with book rows that day |
| `book_rows`, `suspect_rows`, `suspect_top_rows` | book changes; those marked possibly wrong; those whose best level is marked |
| `repairs` | Polymarket book mismatches repaired from REST / Kalshi resyncs |
| `disconnects`, `hole_min` | feed disconnects and recorder stops; minutes from each to the next reconnect or start (capped at midnight) |
| `trades`, `trades_untimed` | trades on the venue that day; those without a receive time |
| `complete`, `incomplete_reason` | whether the day's results were built from complete inputs; if not, why (e.g. a failed Polymarket trade re-fetch, or the previous day's results missing so the day started from empty books; design §4.3) |

### 3.4 How it is built

1. **SQL, per venue file:** take each market's last row per millisecond (several Kalshi deltas share one), then
   keep rows whose best YES bid/size, best NO bid/size, suspect flag or suspect levels differ from the market's
   previous row, plus every snapshot and REST-repair row (they follow a reconnect or resync, and the episodes
   treat a market as current again from its next row). Output: (ts_ms, market, source, four best-level numbers,
   suspect, suspect levels); Python then decides whether the best level is marked. Also counts for
   `daily_quality`.
2. **Python merge:** events from both venues and the coverage events (recorder started/stopped, venue
   disconnected, market closed: the same rules as the episodes) in time order. Each pair's state is updated when
   either of its markets changes; a row is emitted when the pair's tuple changes; a pair is covered once both
   markets have been seen since the last hole.
3. **Fees:** `edge.walk` on the single best level of each side gives the gap (its `top_edge`), and its fill gives
   the tradable flag (size ≥ Polymarket's minimum, profit > 0 after Kalshi's round-up).
4. **Days:** a multi-day run carries state across midnight. A run starting at day D seeds from day D−1's
   `pair_quotes` if it exists (each pair's last row: covered state, best levels, last price-change times), else
   starts empty (markets count as current once they change).

Command: `python -m analysis.run research --from D --to D [--source ...] [--out DIR]`.

### 3.5 Checks

- The gap equals `edge.py`'s top edge on every covered row (recomputed independently from the stored best levels).
- Against the episodes over the same days: every tradable-at-top moment falls inside an episode of that pair and
  direction, and every episode starts on a positive gap. (The reverse of the first doesn't hold: an episode can
  draw size from deeper levels when the top alone is too small.)
- Unit tests on made-up books: gap and flag, coverage holes, midnight split and seeding, ages, durations.
- Measured on Nov 16–27: size per day, run time and peak memory (the server has about 520 MB free).

### 3.6 Known limits

- A recorder that dies just before midnight is only detected the next morning, so that day's last rows can run to
  midnight although coverage ended earlier (the episodes share this).
- Ages are measured from our receive times; Polymarket's servers are in London, the recorder in Ohio.
- A run seeded from the previous day's `pair_quotes` (the nightly mode) starts a pair that was in a coverage hole
  at midnight as a hole until both venues update, where a multi-day run resumes as soon as the venue that was out
  updates. It never shows false prices, only a longer hole; not seen in Nov 16–27. Accepted by Binoy (2026-11-29)
  rather than adding a state file; the research command logs the pairs that start a day in a hole, so it would
  show if this starts to matter.
- `daily_quality.hole_min` counts feed disconnects and clean recorder stops only; a crash (a start without a stop)
  shows as a hole in `pair_quotes` but is not in `hole_min`.

### 3.7 Results (2026-11-29)

Built and verified on Nov 16–27 (details in TASKS.md 3.F): 2.7 million `pair_quotes` rows, 2.3–3.8 MB a day;
424 MB peak footprint on the laptop with DuckDB capped at 200 MB, as on the server; the stored gaps match
`edge.walk` exactly; against 13,907 episodes, no tradable row falls outside an episode and every episode starts on a
positive gap. Implementation notes: the top-of-book reduction sorts in DuckDB (which spills to disk) and compares
each market's rows in Python, because a window over a whole Polymarket day did not fit in 200 MB; rows are written in
batches and each day's file is sorted by pair and time.

Final review (a fresh reviewer, 2026-11-29): three fixes, all in the seeded single-day run used by nightly publishing.
`--check` builds its tables in a temporary directory instead of `--out`; a seeded day treats the previous day as live
until midnight, so a recorder crash spanning midnight is a hole; and the seed is read without loading the whole
previous day, so a seeded day peaks at 468–507 MB instead of up to 716 MB. Seeded single-day runs for Nov 17–27 equal
the multi-day tables exactly.

## 4. Stage 3.G: nightly publishing on transient machines (approved by Binoy, 2026-11-29)

### 4.1 Why

Researchers have no AWS access, so the page can only show what is published. Yesterday's research tables (Q1, Q2,
Q5, Q6, Q8–Q10), episodes (Q3, Q4) and maker fills (Q7) must be built every night and published where both engines
read them, with Nov 16 onward backfilled once.

The recorder machine cannot do this work: it has about 520 MB free beside the recorder, and per day the research tables
need 468–507 MB, the episodes 789 MB and the maker model 804 MB (laptop, 200 MB DuckDB cap). More importantly, the
recorded data is the project's irreplaceable asset. Binoy's design principle (2026-11-29): **processing runs on
transient machines and must not affect the recorder machine in any way**, lowering the risk of gaps in the data. So the
existing nightly processing and 3-hourly refresh move off the recorder too, and the recorder machine runs only the
recorder.

### 4.2 Decisions (Binoy, 2026-11-29)

| # | Decision | Rationale |
|---|---|---|
| G1 | Processing runs on **transient machines**, not on the recorder machine (rejected: a bigger shared server; reworking the algorithms to fit) | Isolation protects the data fetch; a shared server is not future-proof; the algorithms stay as they are |
| G2 | The existing **nightly processing** (compaction, Polymarket re-fetch, reference snapshot) and the **3-hourly refresh** move as well | The principle; neither job needs anything local to the recorder (both read and write S3; only the recorder uses the Kalshi key) |
| G3 | The transient machines are **scheduled EC2 instances** (not Fargate containers or AWS Batch), sized so memory is never a problem and with enough processors to finish quickly | Reuses EC2, the setup script and CloudFormation; finishing fast costs less than running long |
| G4 | Claude's proposals: independent jobs in parallel; the schedules; results in `curated/results/` with manifest and Glue; backfill on the same kind of machine; the safety measures in §4.7 | Approved as proposed |
| G5 | Machines are deleted as soon as their jobs end; one generous nightly size (32 GB) rather than choosing a size each night, with the job runner starting jobs only while memory is free and an alarm at 50% of memory (§4.4) | Binoy asked for off-when-done and growth-proof sizing without cost overrun |
| G6 | **Each day stands alone** (§4.5), with two fixes that make memory per job bounded: book files written in time order, and DuckDB keeping row order under its memory cap | Every published day is final and reproducible, nightly equals backfill, and memory no longer depends on how a day went |

### 4.3 How it works

```
AWS scheduler ── 00:30 UTC ──────────▶ nightly machine (8 cores, 32 GB) ─┐
              ── 03:15, 06:15 … 21:15 ─▶ refresh machine (2 cores, 4 GB) ─┤
                                                                         ▼
  start: read the deployed commit → fetch the code at that commit → install → take the S3 lock
  run the job (below) → upload the log → release the lock → shut down (the machine deletes itself)
```

**Nightly job** (for yesterday, D):
1. Processing, as today (Polymarket trade re-fetch, raw files → curated books/trades/coverage, end-of-day books,
   reference snapshot, `NightlyOK` metric), with one change: each book file is written in time order (§4.5, fix 1).
2. Analyses, side by side on separate cores: research tables (seeded from D−1, §3.4), episodes, Vihaan's maker
   baseline, and the live maker model with one process per reaction time. Each process takes about 0.8 GB.
3. Each table is published as soon as its own job succeeds (an S3 upload replaces a file whole, so readers never see
   half a file); a failed job does not hold back the others.
4. The manifest is rebuilt; `ResultsOK` is reported only if every job succeeded.

**Refresh job:** today's curated tables so far, as today; no analyses (complete days only, Stage 3 design §3.7).

**Missing or incomplete days (Binoy, 2026-11-29: catch up, publish, flag).** Each day starts from the one before, so a
missing or incomplete day affects the days after it.
- **Catch-up:** each nightly job first builds any result days missing in the last 7, in date order, then yesterday
  (as the nightly processing already catches up missing days). A day counts as built when its status file exists
  (`curated/results/_status/date=D.json`, written at the end of that day's run, with its completeness and reasons;
  not a research table).
- **Incomplete inputs are published and flagged:** a failed Polymarket trade re-fetch (maker fills and trade counts may
  be low), or a previous day that is missing and can't be rebuilt (the day starts from empty books). `daily_quality`
  gains `complete` and `incomplete_reason` (Claude's call: it is already the table researchers check for data
  quality, Q9), `ResultsOK` is withheld, and the alarm emails.
- **Rebuild:** `infra/ops.sh rebuild D` starts a machine of the nightly kind that reruns day D and every later day in
  date order, research tables first, then the episodes and maker runs side by side (as in the backfill, §4.9).

### 4.4 Machines and cost (on-demand, us-east-2, checked 2026-11-29)

| Job | Machine | Price | Estimate |
|---|---|---|---|
| Nightly | m8g.2xlarge: 8 Graviton4 cores, 32 GB, not throttled | $0.359/h | ~15–20 min a night including ~3 min of setup → ~$3.6/month |
| Refresh | c7g.large: 2 Graviton3 cores, 4 GB, not throttled | $0.072/h | 7 runs × ~8 min a day → ~$2/month |
| Both | public IPv4 while running (the Kalshi API has no IPv6); disk deleted with the machine | | < $0.50/month |

About $6 a month in total, beside today's ~$9 for the recorder, storage and alarms.

**Growth (Binoy, 2026-11-29: size for growing volume, adaptively, unless one size covers it without cost overrun).**
With the two fixes in §4.5, a job needs about 0.8–0.9 GB per day even on the busiest day, and that grows with the
number of markets, not with time. One generous size covers it at almost no cost: 32 GB is about six times what the
nightly jobs need in parallel (~5 GB), for ~$0.40 a month more than 16 GB (c8g.2xlarge, $0.318/h). Choosing the type automatically each night would add a moving part to save
cents. What adapts instead:
- The job runner starts a job only when the memory it needs (its peak from the previous night, with a margin) is
  free, so growing needs make the night slower, never out of memory.
- Each night reports its peak memory as a metric; an alarm emails at 50% of the machine's memory, long before
  anything fails, and the nightly machine type is one stack setting.

**Off when done (Binoy, 2026-11-29).** A machine shuts down, and so deletes itself, the moment its last job ends,
success or failure, after uploading its log. Backstops: an operating-system shutdown timer set at start (§4.7) and,
last, the $20 budget alert; the worst case is a machine hung for a day, about $9.

### 4.5 Days and midnight (Binoy, 2026-11-29: option A, with fixes 1 and 2)

Measured on Nov 25 (single-day run versus the Nov 25 part of a Nov 24–25 run):
- Episodes: the single-day run had 11 extra episodes (165 vs 154; $2,195 vs $1,643 peak profit). They are exactly the
  11 episodes that began on Nov 24 and ran past midnight (up to 19 h, French 2027 and Oscar pairs), which the
  single-day run starts again about a minute after midnight, once both books have been seen. Published night by
  night, they would be counted twice.
- Maker: the single-day run had 40–75% more fills and 55–100% more profit, because the capital limits ($1,000 per pair,
  $10,000 in total) apply per run and capital stays committed until resolution: in the two-day run Nov 24 had already
  committed $4,400–5,600. One continuous run would fill the limits with long-dated pairs and stop making fills.

**Each day stands alone**, like `pair_quotes` (§3.2):
- **Books** start from the previous day's end-of-day state, so no market is blind at midnight. The nightly processing
  already saves every market's end-of-day book (`curated/_state/books/date=D.json`); the replay uses it, cut to the 25
  levels the curated rows keep.
- **Which seeded books count as current at 00:00** (Claude's call, after the builder check): a market is current if a
  pair containing it was `covered` on its last `pair_quotes` row of the previous day. The state file alone can't tell:
  it keeps every market's last book forever, including closed markets and a venue that disconnected before
  midnight, and day D's coverage events don't mention those. The `covered` flag already carries that history from day
  to day, so this is the research tables' rule (§3.4) and shares its accepted limit (§3.6): a pair in a hole at
  midnight waits for both venues, never showing false prices. The episodes and maker jobs of day D therefore read day
  D−1's `pair_quotes`, which the previous night published.
- **Episodes:** one still open at midnight ends there (`end_reason = midnight`). If the gap is still there at 00:00,
  the next day's episode starts at 00:00 and is marked `continues = true` (Claude's call, after the builder check: no
  stored chain ID, which would make each day's episodes depend on every earlier day's). The query library (3.H) joins
  a `continues` piece to the previous day's piece of the same pair and direction that ended at midnight, so
  opportunities are counted once and full lengths are available; the researcher guide (3.L) explains it. The existing
  `opportunity_id` (pieces split by a gap shorter than 120 s) stays as it is, within a day. A `continues` piece's
  `actionable` is empty (Binoy, 2026-11-30): its start is a day boundary, not a moment a trader reacted to.
- **Maker:** each day is its own run, so the capital limits restart every day ("what could $10,000 earn in one day").
  Resting quotes end at midnight.
- Look-aheads that cross midnight (an episode's 5 s reaction check, a maker's 60 s price move after a fill) are
  "unknown", as they already are when they fall in a coverage hole.
- Nightly results equal the backfill, which is the same job run day by day (§4.9). Vihaan's episode and maker rules are
  unchanged; the day boundary is how the runs are cut.
- **The laptop command line** (Claude's call, after the builder check): for live days, `episodes`, `maker-baseline`
  and `maker-live` also cut at midnight by default, so Vihaan's laptop numbers match the page; `--continuous` keeps
  one uninterrupted run for experiments. Polling-era days (Nov 9–12) stay continuous, so the permanent legacy checks
  (157 episodes, 39 maker fills) are unchanged.

**Fix 1: book files in time order.** The replay restores time order with a buffer as long as the file's latest row
(suspect Polymarket rows wait for their repair before they are written), so its memory followed the day's longest
repair: 0.6 min on Nov 25 (job peak ~0.8 GB), 33 min on Nov 24 (~1.9 GB), 136 min on Nov 26, 281 min on Nov 20. The
nightly processing now writes each book file sorted by time (a stable sort, so rows of the same millisecond keep their
order); existing files are re-sorted once. Tested on Nov 24: identical episodes, 0.80 GB instead of 1.85 GB; the sort
took 13.6 s. (Final review: the first implementation sorted in memory and needed ~4.5 GB for a full Polymarket day;
it now sorts in DuckDB under the memory cap, `PMA_DUCKDB_MEMORY`, default 1 GB, spilling to disk: Nov 24 peaks at
~1.1–1.25 GB in ~20 s, in exactly the same row order.)

**Fix 2: row order under the memory cap.** The DuckDB memory setting (`PMA_DUCKDB_MEMORY`) also set
`preserve_insertion_order = false`, under which DuckDB may hand rows over out of file order, and the episodes came out
wrong (Nov 24: 145 instead of 141; on a sorted file, 234). The cap stays and row order is preserved: on the sorted Nov 24
file, identical to the uncapped result with 0.80 GB (200 MB cap) or 0.87 GB (1 GB cap). The 3.F `--check` ran with the
old setting and is rerun after the fix. Earlier laptop results were uncapped and are unaffected.

**Checked on real data (2026-11-30, daily-analyses plan Task 8):**
- Fix 2: the Nov 24 episodes with the 200 MB cap and row order kept equal the uncapped run (141 episodes, 0 differing
  rows).
- Fix 1: after re-sorting, the Nov 24 episodes are identical (141, 0 differing) and peak at 785 MB instead of 1,844 MB;
  the research tables for Nov 20 and Nov 24 are identical (194,067 and 335,149 `pair_quotes` rows).
- Seeding: Nov 25 run alone from Nov 24's end state has exactly the 154 new episodes of a continuous Nov 24–25 run
  (0 differing), plus 11 `continues` pieces: the 11 Nov 24 opportunities still open at midnight.
- The 3.F check rerun with the fixed reader (Nov 16–27): 13,907 episodes, 322,245 tradable rows, 0 outside an
  episode, 0 episodes starting without a positive gap (as before).
- A day that starts from empty books although the previous day was recorded makes the commands exit 3 (files still
  written); the nightly job publishes it and flags the day (final review).

### 4.6 Code version and deploys

- `infra/update.sh` records the deployed commit (SSM parameter `/prediction-market-arb/deployed-commit`), and the
  transient machines run exactly that commit, never the branch tip. VS Code pushes every commit to GitHub, so this
  keeps Binoy in control of what runs.
- (Claude's proposal) `infra/update.sh jobs` changes only the commit the transient machines run, without restarting
  the recorder. Most changes from here on touch analysis code only, so the recorder restarts less often.
- Packages: the recorder keeps `requirements.txt`; the transient machines install `requirements-jobs.txt` (adds
  DuckDB, which the recorder does not need).
- Each job keeps a DuckDB memory cap (1 GB, with row order preserved, §4.5), so several jobs side by side stay
  predictable; without a cap each DuckDB would assume most of the machine's memory is its own.

### 4.7 Safety, logs and alarms

- **Lock:** an object in S3, created only if absent (a conditional write), naming the job, machine and start time. A
  refresh waits for the nightly job to finish; a lock older than the job's time limit counts as abandoned.
- **Time limit:** each machine schedules its own shutdown at start (nightly 3 h, refresh 45 min) and deletes itself on
  shutdown, so a stuck job cannot run up costs.
- **Logs:** each run writes to CloudWatch Logs (one stream per run); `infra/ops.sh logs nightly|refresh` reads them.
- **Alarms:** `nightly-job-missing` (no `NightlyOK`) stays; a new `results-missing` alarm (no `ResultsOK`) covers the
  analyses. A machine that never starts also trips them.
- **Recorder machine:** its definition in the stack is untouched (changing its launch template would replace the
  machine). The new machines get their own role, templates and schedules. Only `setup.sh` changes on the recorder: it
  stops and removes the nightly and refresh timers.
- **The recorder's machine image is pinned** (found by the builder check). The stack looks up the latest Amazon Linux
  image on every update; if a newer one has been released since the recorder was created, any stack update, including
  this stage's, would change its launch template and replace the recorder machine, causing a gap in the data. Before the
  3.G deploy, the recorder's image is fixed to the ID it runs today (the new machines may keep using the latest), and
  every deploy first creates a change set and stops if it would replace or restart the recorder.

### 4.8 Results layout and tables

- `curated/results/<table>/date=D/part-0.parquet` for `pair_quotes`, `pairs`, `daily_quality`, `episodes`,
  `maker_fills_baseline` and `maker_fills_live` (today the episodes and maker commands write one CSV and Parquet file
  per run; they gain per-day Parquet output).
- The manifest lists them as `results/<table>` (today it groups by the first folder only, so it needs a small change).
- Glue tables with partition projection for the six results tables, plus the new columns on `books`
  (`suspect_levels`) and `trades` (`recv_ms`, `tx_hash`).

### 4.9 Backfill

One rebuild over Nov 16 to yesterday on a machine of the nightly kind, started by hand (`infra/ops.sh rebuild`). A
rebuild redoes the nights (final review, 2026-11-30): it re-processes each day from the raw files with the Polymarket
trade re-fetch, which also writes the book files in time order (fix 1), then builds the result days in date order:
the research tables day by day, then the episodes and maker runs of all days side by side, as memory allows. A day
whose re-fetch fails is flagged and can be rebuilt again later. Nov 16 starts from empty books (the first live day).

### 4.10 Switching over

Reordered after the final review (2026-11-30): the recorder's timers use a local lock and the job machines the S3
lock, so they must not process the same days at once.
1. Deploy the stack with the schedules **disabled**; `update.sh jobs`. The `results-missing` alarm emails until the
   first nightly run.
2. A proof run: rebuild one old day, which the recorder never touches. The machine starts, carries its tags,
   installs, processes, builds and publishes, logs to CloudWatch and S3, and deletes itself.
3. During the day, in one deploy: the recorder's `setup.sh` removes its timers, and the schedules are enabled.
4. The backfill (§4.9).
5. Watch two nights: alarms quiet, results present, the recorder's free memory up and its swap use down.

### 4.11 Checks

- Unit tests: the lock (conditional create, abandoned lock), per-day output for episodes and maker, manifest grouping
  for results, the job runner (parallel processes; one failure publishes the others and withholds `ResultsOK`);
  sorted book output and row order kept under the cap; episodes split at midnight with `continues`; books
  seeded from the end-of-day state.
- On real data: the Nov 24 episodes identical before and after re-sorting; the replay's books, seeded from the end-of-day
  state, equal a multi-day replay's at every moment of a day; the 3.F `--check` rerun with the fixed setting; the
  research tables unchanged by the re-sort.
- `cfn-lint`; the switch-over steps above; a forced time-limit test on a short machine run.

### 4.12 Results (switched 2026-11-30; watched Nov 30 – Dec 2)

- Backfill Nov 16–29: one m8g.2xlarge, 78 min, ~$0.47; 14 of 14 days complete; a laptop rerun of Nov 24 is identical
  row for row; episodes Nov 16–27 equal the 3.F count (13,907) once the 147 midnight `continues` pieces are set aside.
- Nightly: ~6–7 min on the machine (processing ~3.5 min, the six analyses ~2.5 min in parallel), at most 0.96 GB per
  job (3% of the machine). Refresh: ~2 min. That is about **$2 a month**, not the ~$6 estimated in §4.4.
- First night (Nov 30) incomplete: maker-baseline and maker-live l250 failed after 1 s. The analyses start together on
  an empty download cache and fetched the same file through one temporary name (fixed in 5c58b70: each cache write
  has its own temporary file). `ResultsOK` was withheld as designed; `ops.sh rebuild 2026-11-30 2026-11-30` then made
  the day complete (8 min), with books and trades identical to the first run.
- `results-missing` went to ALARM 30 min after the deploy, not INSUFFICIENT_DATA as expected: `FILL(m1, 0)` turns
  "no data yet" into zeros. It stayed in ALARM through the incomplete first night and cleared after the first complete
  one.
- Recorder machine after the switch: no restart; swap 28 MB (445 MB on 2026-11-28), 476 MB available of 910 MB.


## 5. Stage 3.H: query library (approved by Binoy, 2026-12-02)

### 5.1 Why

The research page (3.I) answers the ten questions in [RESEARCH_QUESTIONS.md](RESEARCH_QUESTIONS.md) (reviewed by Binoy
and Vihaan; used as it stands). Each guided question *is* a saved SQL query with blanks for its filters: "Show SQL" shows
exactly what ran and "Open in SQL mode" copies it, so researchers learn the SQL from the guided mode. This stage writes
those queries, proves they give the right answers, and proves the browser and Athena give the same answers. The page
itself is 3.I.

Goals: every question answerable with one query and a few filters; the same numbers in both engines; SQL a researcher
can read. Anti-goals: a query whose answer depends on the engine; SQL nobody can follow; numbers that silently count
coverage holes or suspect book levels as gap or no gap.

### 5.2 Decisions

| # | Decision | By |
|---|---|---|
| H1 | Write the library from RESEARCH_QUESTIONS.md as it stands | Binoy, 2026-12-02 |
| H2 | Q6 "the other venue followed" = definition A: a venue *moves* when its YES midpoint changes by at least the minimum (a filter, default 0.5¢: a 1¢ tick on one side of a book moves the midpoint by 0.5¢, found while planning); the other venue *follows* if its midpoint moves the same way within 1, 10 or 60 s | Binoy, 2026-12-02 |
| H3 | One version per engine only where the SQL must differ; an automatic check that both engines return the same result on the same days; numbers rounded in the SQL | Binoy, 2026-11-28 (TASKS.md 3.H) |
| H4 | Opportunities split at midnight (`continues`) are joined by the library, so each is counted once with its full length; a `continues` piece's `actionable` is empty | Binoy, 2026-11-29 / 11-30 (§4.5) |

### 5.3 Approaches considered

- **Library format.** (a) **A folder of `.sql` files, one per query, each with a short header** (chosen, Claude's
  call): readable on GitHub and in any editor, reviewable line by line, runnable once the blanks are filled. (b) One
  JSON catalog with the SQL inside: easy for the page, but the SQL becomes escaped text nobody reviews. (c) SQL built
  by Python code: flexible, but the plain SQL exists only after generation, against "learn the SQL from the guided mode".
- **Two engines.** (a) **One shared text per query, kept portable by written rules, a lint and the real-data check**
  (chosen, Claude's call), with a second file only where unavoidable. (b) Always two files: twice the SQL to keep in
  step for no gain where the engines agree, which is almost everywhere.
- **Q6 definition.** A (chosen, H2); B: the best YES bid only (misses moves on the offer side); C: "follows" only if the
  other venue closes most of the difference (needs a threshold that is hard to choose and explain).

### 5.4 How the library works

**Files** (Claude's calls): `research/queries/q01_gap_overview.sql` … `q10_pairs.sql` (Q7 is three files, §5.5), and
`research/library.py` (load, fill, run in DuckDB; used by the tests, the engine check and a laptop command). A second
engine version, if ever needed, is `qNN_name.athena.sql` beside the shared file. Publishing the files with the page is
3.I.

**Header.** SQL comment lines the page parses, then the query:

```sql
-- Q1. Gap overview per pair
-- asks: For each pair over the chosen dates, how much of the recorded time had a positive gap after fees, ...
-- why: The base rate for claim 1, and a ranking of which pairs deserve attention.
-- row: one pair
-- data: pair_quotes, pairs
-- caveats: Best prices only; the size there can be small (Q3 walks the full books). ...
-- engines: both
-- param from: date | From | default: last - 6
-- param to: date | To | default: last
-- param rule_status: choice(all, read-close, template-read) | Rule status | default: all
-- param min_gap_c: number(0, 100) | Minimum gap (¢) | default: 0
SELECT ...
```

**Blanks.** `{{name}}` stands for a whole value, never part of one. Every filter is always in the SQL, with an `all`
value where it can be switched off (`({{rule_status}} = 'all' OR p.rule_status = {{rule_status}})`), so the SQL never
changes shape and the filled SQL is exactly what ran. Types and how they are filled:

| Type | Accepts | Filled as |
|---|---|---|
| `date` | YYYY-MM-DD within the data's dates; defaults `last` (the latest day with published results, i.e. in `daily_quality`, never today's partial day) or `last - N` | `'2026-11-25'` |
| `number(min, max)` | a number in range | `0.5` |
| `choice(...)` | one of the listed values | `'read-close'` |
| `pair` | a pair id from the `pairs` table, or `all` | `'KXTIME-26-ZOH'` |
| `family` | a family from the `pairs` table, or `all` | `'oscars'` |
| `text` | free text (Q10's name search only), without `;` | quoted, `'` doubled |

The page (3.I, JavaScript) and `library.py` (Python) must fill identically: a shared file of test cases (template,
values → expected SQL) runs in both test suites.

**What is sent and shown** (Claude's calls, after the builder check). The header is the question's description on the
page; the query **body** (everything after the header, blanks filled) is what "Show SQL" shows and what runs, in both
engines. The body starts with `WITH` or `SELECT`, contains no `;` (the Athena endpoint allows one statement and rejects
any `;`), and may carry `--` comments that explain steps. Today the page sends Athena queries in the URL (8 KB limit
after encoding); 3.I moves the endpoint to a request body, a stack change Binoy deploys. Until then the lint reports
each filled body's encoded length.

**Tables the queries see.** The Glue names in both engines: `pair_quotes`, `pairs`, `daily_quality`, `episodes`,
`maker_fills_baseline`, `maker_fills_live`, `trades`, `coverage`, `books`, with `date` as text `'YYYY-MM-DD'` (as in
Athena; the browser and DuckDB views read the date folder as text). Every query filters
`date BETWEEN {{from}} AND {{to}}`, so Athena scans only those days and the page loads only those files. The small
tables (`episodes`, `pairs`, `daily_quality`, the maker tables: ~10–60 KB a day) are viewed over all days, because Q3
and Q4 must see the previous days to join opportunities across midnight. `library.py` builds these views for DuckDB
over the manifest (local folder, S3, or the web address with the password); 3.I does the same in the browser.

**Portability rules** for shared SQL (Claude's calls; the lint checks the first, the engine check the rest):
1. No DuckDB-only syntax: `::`, `//`, `QUALIFY`, `ASOF`, list and struct functions, `epoch_ms`, `strftime`, `median`,
   `quantile_*`, `approx_*`. Allowed in both: window functions with `ROWS`/`RANGE` frames, `FILTER (WHERE …)`,
   `max_by`/`min_by`, `bool_or`, `greatest`/`least`, `lpad`, `||`, `round`, `CAST`.
2. Never divide two integers (`/` truncates in Athena, not in DuckDB): divide by a decimal (`/ 60000.0`).
3. Wrap anything that can be empty in `coalesce` inside `greatest`/`least` (Athena returns empty if any argument is
   empty; DuckDB ignores it).
4. Times shown as text are built from `date` and the minute of the day (`lpad`), not engine time functions.
5. "Typical" is the **median**, exact, computed with window functions (no approximate percentiles): weighted by
   `dur_ms` for `pair_quotes` measures (typical over time), unweighted for events (delays, fills); the lower median
   when the count is even.
6. Every query ends with an `ORDER BY` that fixes the row order completely.
7. Rounding: cents 2 decimals, dollars 2, percent 1, seconds 1, book sizes 0, fill and trade quantities 2 (they are
   fractional on Polymarket; a ruling in execution, 2026-12-02); each shown number is rounded and then
   cast to `DECIMAL`, so both engines print it the same way (Athena prints large and small doubles in E-notation).
   Sums of floating-point columns are taken as exact decimals (`sum(CAST(x AS DECIMAL(38, 12)))`; scale 12 is far
   below any input's real decimals, so neither engine rounds a value before adding it): a floating sum depends on
   the order the engine adds in and can flip a rounded digit between engines or runs (found in execution,
   2026-12-02).
8. Standard SQL that the page's DuckDB-WASM (1.29) also runs: the browser runs the library against the Python results
   in 3.I's checks.

**Shared conventions** (Claude's calls, after the 3.F rules): a pair's names, family and rule status come from its
`pairs` row on the latest day in the range. Covered time = `pair_quotes` rows with `covered = true`. Rows with
`suspect = true` (a best level may be wrong) are left out of the time-based answers in both numerator and denominator,
like a hole, and their share is shown (Q1, Q5); a filter can include them. "Gap" in either direction is the larger of
the two directions' gaps, or one direction when the direction filter says so. **Days flagged incomplete**
(`daily_quality.complete = false`: a failed Polymarket trade re-fetch, or a day started from empty books, §4.3) are left
out of Q1–Q8 by default, with a filter to include them; Q9 shows them. Such a day can double-count an overnight
opportunity (no `continues` link) or undercount trades and fills; `ops.sh rebuild` makes it complete.

### 5.5 The queries

Filters are as in RESEARCH_QUESTIONS.md unless stated; defaults: the last 7 days, all pairs, all rule statuses.

- **Q1 Gap overview per pair** (`pair_quotes`, `pairs`). Per pair: hours covered; share of covered time with a gap above
  the minimum; share where it was also tradable; largest gap (¢); typical size at the best prices while the gap was
  positive (time-weighted median); share of time marked suspect. Filters add direction. Sorted by the positive share.
  (The fee change can be seen by running it for Nov 16–20 and for Nov 21 on.)
- **Q2 Gap by minute for one pair** (`pair_quotes`). One row per minute with any covered time (UTC text): the largest
  gap in each direction, the size at the best prices at that moment, the number of best-price changes per venue (rows
  where that venue changed and its age is 0), seconds covered. A state that spans minutes counts in each minute it
  covers (a portable list of minutes from a cross join of digits, not an engine series function). Pair required;
  default one day.
- **Q3 Taker opportunities** (`episodes`). **One row per opportunity** (Claude's call, see §5.9): episodes of a pair and
  direction joined as `analysis/episodes.py` counts them, by `opportunity_id` within a day (pieces split only by a
  recorder gap under 120 s) and across midnight (a `continues` piece joins the previous day's opportunity whose last
  piece ended at midnight on the previous day). Columns: pair, direction, start (UTC) and day, duration (sum of its
  episodes), episodes, days spanned, start profit and size at the chosen budget (full books, $1k, $10k or $50k),
  capital on each venue, return per year with interest vs the T-bill and the excess, peak profit, how it ended,
  **actionable** (any episode actionable, as the summary counts it). Filtered by the opportunity's start day.
- **Q4 Survival by reaction time** (`episodes`). Per pair, over the first episode of each opportunity (not `continues`
  pieces, whose start is midnight, not an appearance): the share still profitable after 50 ms, 250 ms, 1 s and 5 s, and
  the profit left (sum of profit at that delay ÷ sum at the start). A delay whose look-ahead is unknown (it crossed
  midnight or a hole) is left out of that delay's share, and the count of known ones is shown.
- **Q5 Stale quotes** (`pair_quotes`). Per pair, of the covered time with a positive gap: the share during which
  Kalshi's best price had not changed for more than N seconds while Polymarket's had (age ≤ N), the reverse, and their
  sum. Ages grow during a row while nothing changes, so the stale part of each row is computed exactly from its start
  ages and duration (interval arithmetic), not only at row starts. N: 10, 60 or 300 s (default 60).
- **Q6 Which venue moves first** (`pair_quotes`, definition H2). Each venue's YES midpoint = (best YES bid + YES offer)
  ÷ 2, the offer being 1 − best NO bid; empty if either side is missing, outside covered time, or on a suspect row. A
  *move* = a row where that venue changed and its midpoint differs from its previous value on the pair's previous
  row by at least the minimum (default 0.5¢); the first row after a hole is never a move, since when the price moved
  inside the hole is unknown (a ruling in execution, 2026-12-02). *Followed within W* = the other venue's first move in the same
  direction strictly after it comes within W. One row per pair and leading venue: moves, share followed within 1, 10
  and 60 s, typical delay of those followed within 60 s (median), share not followed within 60 s. A window that runs
  into a coverage hole, a suspect row (suspect rows count as holes, §5.4) or past the end of the data before a follow
  is unknown and left out of that window's share (the count of known ones is shown), as in Q4. A follow first seen
  after a hole or a suspect stretch counts as followed at the time it was seen, so its delay can be longer than the
  real one. Filters: dates, pair, minimum move.
- **Q7 Maker results** (three files, Claude's call): **Q7a fills** (`maker_fills_live`, one row per fill), **Q7b summary**
  (`maker_fills_live`, one row per pair and resting venue: fills, contracts, quoted and realized edge per contract
  weighted by size, profit, return per year weighted by capital, markouts at 0, 1, 10 and 60 s weighted by size;
  unknown markouts left out), **Q7c Vihaan's baseline models** (`maker_fills_baseline` joined to `pairs`, one row per
  pair and model). Filters: dates, pair, rule status, resting venue, cancel model, latency (Q7a/b), model (Q7c).
- **Q8 Market activity** (`trades`, `pair_quotes`, `pairs`). One row per pair, day and venue: trades, contracts, dollar
  volume (contracts × the price the taker paid: the YES price for `buy_yes`, 1 − YES price for `sell_yes`), typical
  bid-ask spread on the YES side (offer − bid, time-weighted median over covered time), and the share of covered time
  with both a YES and a NO bid. Trades join pairs by `kalshi_ticker` or `poly_yes_token`.
- **Q9 Data quality** (`daily_quality`, `coverage`). One row per day and venue: markets, hours with the feed up (24 −
  `hole_min` / 60), disconnects, recorder restarts (from `coverage`), suspect share of book changes and of best levels,
  repairs, trades and the untimed share, and whether the day's results are complete (with the reason). Reads no books
  (the table was built for this, §3.3).
- **Q10 Pairs reference** (`pairs`). One row per pair from its latest row in the range: both questions, family, rule
  status and note, the fee rates the analyses used for that day (the venue's published rate, or the pairs file's where
  the venue publishes none; results from 2026-11-21 on were rebuilt with the published rates on 2026-12-02), minimum
  order, expected resolution, first and last day recorded, and whether it is still recorded (present on the latest
  day). Filters: rule status, family, search by name.

### 5.6 Checks

- **Unit tests** (DuckDB, small made-up tables laid out like the real ones): each query against hand-computed answers,
  including an opportunity crossing two midnights and a recorder gap (Q3), unknown look-aheads (Q4), a stale period
  starting mid-row (Q5), moves below the minimum, ties in time and unfollowed moves (Q6), and a state spanning minutes
  (Q2). The header parser, every parameter type and its validation, and the shared fill cases.
- **Lint**: every shared query free of the DuckDB-only syntax in rule 1, filtered on `date`, ending with `ORDER BY`,
  its body starting with `WITH` or `SELECT` and free of `;`, and its encoded length reported (§5.4).
- **Engine check** (`python -m research.check_engines --from D --to D`): runs every query's filled body (exactly the
  text the page sends) with its defaults on the chosen days in DuckDB and in Athena (AWS credentials, the project's
  workgroup; a few cents), compares the rounded
  results row by row and prints any difference and the Athena cost. Run on 3 days including a midnight-crossing
  opportunity, after the Nov 21 fee rebuild; rerun whenever a query changes. Q2 and Q6 use the busiest pair.
- **Against known numbers** (real data): Q3's opportunity count equals the episodes summary's count for the same days;
  Q9 equals `daily_quality`; Q1, Q5 and Q6 for one busy pair-day recomputed by a plain Python loop over `pair_quotes`;
  Q7b totals equal the sums over Q7a.
- **Speed**: each query on 7 days in DuckDB on the laptop (time and memory), as the first input to 3.I's rule for when
  the page moves a query to Athena.

### 5.7 Known limits

- Q6 counts only moves of at least the minimum; small moves that add up are not moves. All times are our receive times
  (the recorder is in Ohio, Polymarket's servers in London), which favors Kalshi by a few tens of milliseconds.
- Q5 says a quote was old, not that it would not have filled; only an order would tell.
- Q4 and Q3 inherit the episodes' rules (reaction times measured from our receive time; look-aheads that cross midnight
  or a hole are unknown).
- Q9's hours with the feed up miss a recorder crash (a start without a stop), as `hole_min` does (§3.6).
- Q6 with incomplete days left out (the default): a move in the last 60 s before a left-out day is judged across it,
  as if the data ran on (a few moves per such day). Rebuilding the day (`ops.sh rebuild`) removes the effect (final
  review, 2026-12-03).
- Results start on Nov 16 (the live days); the polling-era days (Nov 9–12) are not in the published tables.

### 5.8 Not in this stage

The page (3.I: loading the library, filters, engine choice, publishing the files), SQL-mode guidance (3.J), the
assistant (3.K), charts (3.M), and the "additional points to explore" in RESEARCH_QUESTIONS.md §7 (they can be written
in SQL mode from the same tables; candidates for the library later). No new tables: if a query proves too slow in the
browser, a small daily summary table is a later option.

### 5.9 Calls checked by Binoy (approved with the design)

- Q3 returns **one row per opportunity**, not per episode: the question asks for "each opportunity" and the earlier
  numbers (538 episodes → 379 opportunities, 13 actionable) count opportunities. Single episodes are one `SELECT` away in
  SQL mode.
- Suspect rows are left out of time shares (shown as their own share, a filter can include them).
- Q7 is three queries (fills, summary, Vihaan's baseline models).
- "Typical" is the exact median, weighted by time for quote measures (an average is simpler but pulled by a few huge
  sizes; approximate percentiles differ between the engines).
- Days flagged incomplete are left out by default (a filter includes them).
- 3.I moves the Athena endpoint from the URL to a request body (a stack deploy by Binoy).

### 5.10 Results (2026-12-03)

Built subagent-driven from [the plan](superpowers/plans/2026-12-02-query-library.md): `research/library.py` (header
parser, blank filling, DuckDB views, `run`, `lint`), `research/query.py` (the laptop command), 12 query files in
`research/queries/`, `research/check_engines.py` (DuckDB vs Athena) and `research/crosscheck.py` (plain-Python
recomputations); 594 tests.

**Checks on real data** (published results after the Nov 21 fee rebuild):

| Check | Result |
|---|---|
| Lint | 12 files, 0 problems |
| Engine check, Nov 24–26, every query with its defaults (Q2 on the busiest pair) | 12 of 12 identical in DuckDB and Athena, twice; Athena scanned 32 MB (about $0.0002, plus the 10 MB minimum per query) |
| Engine check with a fractional `n_s` (Q5, 1.5 s) | identical |
| Q3 vs the episodes summary, Nov 16–Dec 2 | 7,480 opportunities and 72 actionable in both |
| Q9 vs `daily_quality`, Nov 16–Dec 2 | 34 rows, 0 differ |
| Q7b vs the sums over Q7a, Nov 26–Dec 2 | 50 rows (1,381 fills), 0 differ |
| Q1, Q5, Q6 vs plain Python, Nov 25, the busiest pair (KXOSCARACTO-27-AND), at 0.5¢ and 1¢ | all 18 measures agree |

All of these were rerun after the final review's fixes (2026-12-03) with the same results: 12 of 12 identical in both
engines, Q3, Q4, Q6, Q7b, Q7c and Q8 twice.

**Speed on the laptop** (DuckDB, defaults = 7 days; Q2 one pair-day; cache warm; one process each): every query
0.9–1.2 s and 94–242 MB except Q6 (7.8 s, 420 MB) and Q8 (1.9 s, about 1 GB). These are the first input to 3.I's rule
for when the page sends a query to Athena: Q8's memory is the one to watch in the browser.

**Encoded length** of the unfilled bodies: Q3 11,151 and Q6 10,595 characters, over today's 8 KB URL limit; Q4 7,265;
the rest under 6,700. Q3 and Q6 can run on Athena from the page only after 3.I moves the request to a body.

**Learned in execution** (the rules are in §5.4; the rulings behind them are listed below):
- Athena reads a decimal literal such as `3600000.0` as a DOUBLE, so dividing by one keeps full precision in both
  engines.
- Trino recomputes a window frame whose start moves with each row: `min(...) OVER (... RANGE BETWEEN 1 FOLLOWING AND
  UNBOUNDED FOLLOWING)` took 52 s on 100k rows, against 0.5 s for the same rows looked up backwards (`ORDER BY ... DESC
  RANGE BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING`). Q6 timed out on Athena until it was rewritten; the lint now
  requires every frame to start at `UNBOUNDED PRECEDING`.
- Same-second episodes often tie on every ordering key (1,185 pieces on Nov 21–Dec 1), and each engine then picked a
  different row: Q3 and Q4 now break ties by every column they read from the chosen episode.
- Floating-point sums depend on the engine's addition order and flipped a rounded digit between engines and between
  Athena runs (43.75 → 43.7 or 43.8): sums of floating-point columns are now exact decimals, at 12 decimal places so
  neither engine rounds a value before adding (final review).
- The episodes summary split a midnight `continues` piece from its same-id siblings, counting 119 more opportunities
  than the design's rule on Nov 21–Dec 1; it now chains whole pieces, and an opportunity is actionable when its first
  piece is (Binoy, 2026-12-02; TASKS.md decisions).
- Live maker fill sizes are fractional (capital clipping, Polymarket), so fill and trade quantities show 2 decimals.
- Q5 shows the suspect share as §5.4 says (the plan had left it out); a Q6 move is measured against the previous row,
  so the first row after a hole is never a move (§5.5).
- Q6 now treats a suspect row like a hole (§5.4; final review): a follow hidden in a suspect stretch is unknown rather
  than "not followed". Over Nov 16–Dec 2 the known 60 s windows fell from 318,176 to 316,476 (0.5%) and the share not
  followed within 60 s barely moved (85.7% → 85.7% of Kalshi-led moves, 86.5% → 86.4% of Polymarket-led); the largest
  change was New Taipei mayor with Polymarket leading, 58.6% → 54.3%.

**Left for later:** TASKS.md's 3.H follow-ups (from the final review). The page (3.I) should simply not offer `all`
for a required pair filter (Q2): `fill()` rejects it.

**Rulings made in execution** (Claude's calls where the plan was silent, wrong or in conflict, each with what it
costs if wrong; R15 and R16 confirmed by Binoy). **→** marks the ones later stages must keep.

| # | Ruling | Cost if wrong |
|---|---|---|
| R1 | Hours round to 2 decimals (the plan said 1) | one more decimal on hour columns |
| R2 | The plan's Q5 expected values for N = 10 s were arithmetic errors; corrected | none |
| R3 | Test rows default to no venue changed and ages of 1 s, so they never count as price changes by accident | tests set them explicitly |
| R4 → | Date defaults never reach before the first day with results | none visible |
| R5 → | An empty `text` default means "match everything", not "required" (Q10 search) | none |
| R6 | Task 1 review minors fixed inside Task 2 | a few lines |
| R7 → | Numbers below 0.0001 print differently in Python (`5e-05`) and JS (`0.00005`); both engines parse either; for 3.I's port (TASKS.md follow-ups) | one shared fill case in 3.I |
| R8 | Coverage is read as the recorder lays it out (`curated/coverage/date=D/`, venue a column), not as the brief said | none |
| R9 → | A query builds a view of a large table only when its SQL names that table (no book downloads otherwise) | an extra download at worst |
| R10 | Task 4 minors fixed inside Task 5 | a few lines |
| R11 | Q5 shows the suspect share (§5.4 asks for it; the plan left it out) | one extra column |
| R12 → | A Q6 move is measured against the pair's previous row, so the first row after a hole is never a move | a few moves after holes not counted |
| R13 | A day's piece of an opportunity continues from, or ends at, midnight if any of its episodes does | none (same on real data) |
| R14 | Q3's "how it ended" comes from the last episode to end | the reason shown among same-second flickers |
| R15 | The episodes summary chains opportunities by piece, as §5.5 defines (Binoy, 2026-12-02) | 5,644 → 5,525 opportunities on Nov 21–Dec 1 |
| R16 | Actionable is judged on the opportunity's first piece, its true start (Binoy, 2026-12-02) | 35 vs 36 actionable |
| R17 | `check_engines --set name=value` runs non-default filter values in both engines | a few lines |
| R18 → | Fill and trade quantities show 2 decimals; book sizes stay whole numbers (§5.4 rule 7) | two more decimals |
| R19 | Task 8 minors fixed in its fix round | a few lines |
| R20 | The controller ran the AWS checks; implementers had no AWS access | none |
| R21 | Task 9 minors fixed in its fix round | a few lines |
| R22 → | "First X strictly after t" is looked up backwards (`ORDER BY ts_ms DESC RANGE BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING`); the lint requires every frame to start at `UNBOUNDED PRECEDING` (Athena is quadratic otherwise) | none (same rows) |
| R23 → | Picking one row among same-second ties breaks the tie on every column shown, with explicit `NULLS LAST` | none (ties were arbitrary) |
| R25 → | Sums of floating-point columns are exact decimals; scale 12 since the final review (§5.4 rule 7) | none |
| F1 → | Q6 treats a suspect row as a hole (§5.4's convention; final review) | more unknown windows; one condition to revert |
| F2 → | `fill()` rejects `all` for a pair or family filter with no default; the JS port must too (shared fill cases) | one more check in 3.I |
| F3 | Not fixed: a failed download in `research.query` prints a traceback (exit 1) | an ugly message on the user's own terminal |

There is no R24.

## 6. Stages 3.I–3.K: research page, SQL guidance, plain-English assistant (approved by Binoy, 2026-12-03)

### 6.1 Why

Researchers without AWS access (Vihaan first) answer the research questions from the password-protected page and then
go past them with their own SQL. Guided mode answers a question from its filters and shows the SQL it runs, so it
teaches SQL; SQL mode lets them write or change queries, with guidance (3.J) and a plain-English assistant (3.K) for
when they don't know the SQL. The three stages share one page and one API, so they are designed together.

**Success:** Vihaan answers Q1–Q10 from the page alone; the page's numbers are the laptop library's numbers for the
same filters; he writes or adapts his own queries (§7 of RESEARCH_QUESTIONS.md: how gaps close, gaps by topic, ...)
with the guidance and the assistant, without help.

**Anti-goals** (a failure even if the page works): the page shows a different number than the library on the laptop
for the same filters; a query silently downloads so much that the tab crashes; SQL presented as checked when it was
not; assistant spend above the cap; AWS credentials or the password anywhere in the page's files; any way to change or
delete data from the page.

### 6.2 Decisions

| Decision | By |
|---|---|
| Layout A: question list on the left (grouped), filters beside the live SQL (filled values highlighted), results full width below; SQL mode in the same frame (the list becomes the tables panel, the assistant above the editor) | Binoy, mockups 2026-12-03 |
| Question details on demand: a hover card (asks, why, the claim it tests, one row is, filters, first caveat, Open / Pin), a pinned side panel with everything (follows the hovered or open question; ⓘ opens it on touch screens), an "All questions" page with every card and a search | Binoy, 2026-12-03 |
| SQL mode as mocked: tables panel with descriptions, sizes, click to insert, search, "start from a question", building blocks; autocomplete with descriptions; checks as you type; engine Auto / Browser / Athena | Binoy, 2026-12-03 |
| Assistant: Claude through AWS Bedrock in our account (no API key); $50 monthly cap; checks its SQL compiles and fixes once; questions and answers kept indefinitely | Binoy, 2026-12-03 |
| Engines: both wherever possible, the browser by default, Athena when a query would likely exhaust the browser; the user can override; the threshold set by measuring the real page | Binoy, 2026-11-28 |
| No AWS credentials in the browser; the page password only | Binoy, 2026-11-16 |
| The AWS budget rises from $20 to $70 a month and sees the assistant: its calls go through a tagged Bedrock inference profile (if tagging the global profile doesn't work, a separate Bedrock budget instead) | Binoy, 2026-12-03 |
| Claude publishes the page and library (`update.sh site`, site files only) after each reviewed change and says what changed; stack deploys stay Binoy's | Binoy, 2026-12-03 |
| The live-page checks read the page password from SSM inside the check script, held in memory only, never printed, logged or written | Binoy, 2026-12-03 |
| Plain JavaScript modules, no build step; the newest DuckDB-WASM that passes the parity checks; built 3.I first, then 3.J and 3.K in parallel | Claude's calls (TASKS.md decisions, 2026-12-03) |

### 6.3 Approaches considered

- **Page structure.** (a) Keep growing the single `index.html`: simplest to deploy, but three stages editing one
  file can't be built in parallel and the file becomes hard to test. (b) **Plain ES modules, no build step (chosen):**
  a small `index.html` and a few `.js` files the browser loads directly; each part testable in Node, parallel work on
  separate files, the same hosting. (c) A framework with a bundler (React, Vite): richer components, but a build
  toolchain, a dependency tree and a build step in every deploy, for a page of forms and tables.
- **Assistant transport.** (a) Answer within one request: the API function stops after 15 s and an Opus answer takes
  tens of seconds (measured on Bedrock: 3.7–14 s for a four-word reply). (b) Stream the answer: the Python runtime
  can't stream from Lambda. (c) **Start, then check back (chosen):** as Athena queries already work: `ask` returns an
  id at once, a worker function calls Claude, the page polls until the answer is there.

### 6.4 How it works

**Files** (exact split is the builder's): `infra/site/index.html` (frame) plus modules: the query library port, the
engines, guided mode, question details, SQL mode, results table; 3.J and 3.K add their own modules. Shared data
files, each with one source of truth:

- `research/queries/*.sql`: the library. Two new header keys: `group:` (Taker gaps, Quotes, Maker, Activity and data)
  and `tests:` (claim 1, claim 2, both, or none; RESEARCH_QUESTIONS.md §2). The Python parser accepts them.
- `research/fill_cases.json`: the JS port of `parse`, `resolve_defaults` and `fill` must give the Python results on
  every case (including R5's empty text default, R4's date clamp, F2's `all` rejected for a required pair, R7's
  small numbers).
- `research/site_data/tables.json` (new, 3.J): every table and column with type and a plain description, from §3.3
  and the results tables. 3.J's panel and autocomplete and 3.K's prompt read it; a Python test checks it names every
  column of every table, so a new column can't go undescribed.
- The library's lint rules (§5.4, `research/library.py`) as data in `research/site_data/lint_rules.json`, which the JS
  checks reuse, so the page warns about what the lint rejects.

**Publishing.** The deploy copies `infra/site/` and the library (`.sql` files plus a generated `library/index.json`)
to the site. A new `update.sh site` publishes the page and library alone, without a stack deploy; Binoy runs it.

**Data in the browser.** Views are built from `curated/manifest.json` (it lists each file's date and size): `books`,
`trades`, `coverage` and the results tables under their own names (`pair_quotes`, `episodes`, ...). Only the tables a
query names (R9), split exactly as `library.views` does so the numbers match the laptop's: the small tables (`pairs`,
`daily_quality`, `episodes`, the maker fills) over every day, since Q3, Q4 and Q10 look outside the chosen dates; the
large ones (`pair_quotes`, `trades`, `coverage`, `books`) only over the days in range: guided mode's From/To filters,
SQL mode's data range control (default the last 7 days; the query's own date filter applies too).

**Engines.** The page estimates the download from the manifest sizes of the named tables in range. Auto runs in the
browser below the threshold and on Athena above it, or when the SQL can only run on Athena; a library query can carry
a measured note (e.g. Q8's memory) that moves it to Athena sooner. The user can force either engine. Athena queries
go to `POST /api/query` with the SQL in a JSON body (Q3 and Q6 exceed 8 KB); CloudFront requires the page to send the
body's SHA-256 (`x-amz-content-sha256`), which the page computes. The page shows all rows of an Athena result by
reading its CSV (the API returns at most 1,000), and shows bytes scanned and cost as today.

**Guided mode.** The list on the left (groups from the headers). The open question shows its title, asks, "why it
matters" and caveats (expandable) and one-row-is; filters generated from its `param` lines (dates, choices, numbers
with limits, a pair list from the `pairs` table, families, text); the filled SQL beside them, filled values
highlighted, updated on every change; Run, the engine line (where it will run, about how much it reads, a switch);
results. "Open in SQL mode" puts the filled SQL in the editor. The address keeps the question and its filter values,
so a link reproduces a result.

**Question details.** Hover card, pinned panel and "All questions" page as decided (§6.2), all from the headers.

**Results table** (both modes): sort by any column (numbers as numbers), filter rows by text, row count and time,
CSV of all rows, Excel (`.xlsx`, its library loaded only when asked for). Display uses the existing `formatValue`
rules (decimals and dates printed as the engines print them).

**SQL mode (3.I).** An editor with SQL highlighting and line numbers (CodeMirror 6, pinned), the data range control,
Run, the engine control (Auto / Browser / Athena), results. Undo restores the editor after any insert.

**SQL guidance (3.J).** Tables panel from `tables.json` (description, rough size per day from the manifest, columns
with descriptions, click to insert, search); "start from a question" loads a library query with its defaults filled;
building blocks insert snippets with blanks (date filter, read-close pairs only, pair names, per-minute buckets,
share of time); autocomplete of tables and columns with descriptions; checks as you type: a large table without a date
filter, the estimated download and the engine it implies, SQL only one engine runs (e.g. an alias in `HAVING` or
`QUALIFY` for Athena; the §5.4 rule-1 list), the lint's rules (frames, missing `nullif`, `least`/`greatest` on empty
values). Checks warn; they never block Run.

**Assistant (3.K).**
- The page sends `POST /api/ask` (question, chosen engine, optionally the editor's SQL, or one retry carrying the
  previous SQL and its error) and gets an id; it polls `GET /api/answer?id=` until done (the answer, its explanation,
  tokens, cost, this month's spend).
- The API function checks the month's spend against the $50 cap (counting answers in flight at their maximum cost)
  and a rate limit (a few questions a minute, two at a time), stores the question under `assistant/` in the data
  bucket, and starts a worker function.
- The worker builds the prompt (the role; `tables.json`; every library header and query as examples; the §5.4 rules;
  the engine's dialect), calls Claude on Bedrock with prompt caching, takes a structured answer (SQL plus a short
  explanation), stores it with tokens and cost in the same record, and adds the cost to the month's total (a
  DynamoDB counter). Records are never deleted.
- Model: Claude Opus 5.5 by default; the build measures Opus 5.5 against Sonnet 5.5 on real questions (right answers,
  time, cost) and brings the choice to Binoy.
- Measured 2026-12-03 (`research/assistant_eval.py`, 20 questions: Q1–Q10 in plain words, the five §7 points, five
  free questions; engine "both"; the laptop's DuckDB over the latest 7 data days). The answers were graded blind
  (A/B shuffled per question) against the library's definitions:

  | | Opus 5.5 | Sonnet 5.5 |
  |---|---|---|
  | Compiled first try | 20 / 20 | 20 / 20 |
  | Ran without error | 20 / 20 | 20 / 20 |
  | Answered (yes / partly / no) | 20 / 0 / 0 | 19 / 1 / 0 |
  | Better answer of the two | 6 questions | 1 question (13 even) |
  | Median seconds (slowest) | 21.7 (48.7) | 13.3 (30.2) |
  | Cost per question, prompt cached | $0.075 | $0.034 |
  | First question in 5 minutes (writes the cache) | $0.28 | $0.14 |

  Opus's better answers kept the literal question (any stale quote, not either; days with zero shown; per-pair rows
  where pairs differ). Sonnet's one was a tighter summary (Q15). The prompt is about 45,000 tokens.
- Forced tool use is not available on these models (Bedrock rejects `toolChoice` "tool" and "any" for Opus 5.5 and
  Sonnet 5.5), so the worker offers the `answer` tool with `toolChoice` auto and the prompt tells it to answer
  through it; a reply without the call is shown as "The assistant gave no SQL" (none in the 40 answers). Thinking is
  always on with these models and counts toward the output limit, so the limit is 12,000 tokens (answers used 1,000
  to 5,600); the most one question is held against the cap is then $0.54 on Opus, $0.27 on Sonnet (ruling R25).
- Self-check (Binoy's decision): the page plans the SQL where it will run (DuckDB `EXPLAIN` in the browser, which
  reads only file footers; or Athena `EXPLAIN`, which scans no data). On an error it sends one retry with the error
  message; the answer then shows "✓ compiles" or "⚠ did not compile" with the error. Nothing the assistant writes
  is run without the user pressing Run; it goes into the editor only on "Put in the editor".
- At the cap, the box says so until the next month; guided and SQL modes are unaffected.
- With the engine on Auto, the assistant writes SQL that runs on both engines; on Browser or Athena, for that one.
- From guided mode, an "Ask in plain English" link opens SQL mode with the box ready and the open question's filled
  SQL as context ("available from both modes", TASKS 3.K).
- The stored questions and answers stay private: the page can't read `assistant/` (CloudFront's read access to the
  bucket excludes that prefix). Binoy reads them with an `ops.sh` command.

**Stack changes** (one deploy, Binoy runs it): `/api/*` allows POST; the API function reads JSON bodies and gains
`ask` and `answer`; a worker function (longer timeout) allowed to call the Claude models on Bedrock (Opus 5.5 is only
offered through Bedrock's global profile in us-east-2; Sonnet 5.5 and Haiku 5.5 also through US-only profiles) and to
write under `assistant/`; a tagged Bedrock inference profile the worker calls, and the budget raised to $70 (§6.2);
CloudFront's read access to the bucket without `assistant/`; a DynamoDB table for the monthly spend; the deploy
uploads the whole site folder and the library, and `update.sh site` does that alone. The Athena path stays read-only
(one SELECT/WITH/SHOW/DESCRIBE/EXPLAIN statement).

### 6.5 Build order

1. **Wave 1, in parallel** (separate files): (a) 3.I base: module split, the library port and its parity, the
   engines (views, DuckDB-WASM version chosen by the parity check, Athena by POST), results table, guided mode,
   question details, basic SQL mode; (b) 3.K server side: `ask`/`answer`, worker, spend counter, prompt, with tests
   on fakes; (c) 3.J data: `tables.json` and its coverage test, the lint rules as data and the JS checks module with
   tests (no screen yet).
2. **Stack deploy and page publish** (Binoy), then checks on the real page.
3. **Wave 2, in parallel:** 3.J's screens (panel, autocomplete, building blocks, check display) and 3.K's (ask box,
   self-check loop, spend line), then a publish and the checks below.

Each wave item is a task with its own review; parallel tasks run in separate worktrees; one whole-branch review at
the end. As in 3.H (R20), implementers get no AWS access: the controller runs everything that touches AWS (Bedrock,
Athena, S3, the live page). The Opus 5.5 vs Sonnet 5.5 comparison runs from the laptop in wave 1 with the worker's
own prompt code, before the stack exists (a few dollars, outside the cap's counter).

### 6.6 Checks

- The JS library port passes every case in `fill_cases.json`.
- Browser parity: every library query with its defaults on fixed days gives the same text in DuckDB-WASM (the chosen
  version) as in the laptop's DuckDB, compared as `check_engines` does; run headless (Node or a headless browser).
- Athena by POST from the page: Q3 and Q6 (over 8 KB) run and match the browser.
- Threshold: download, memory and time per library query in Chrome on a laptop, Q8 first; the threshold and any
  per-query notes are set from these and written into §6.
- Assistant: 15–20 real questions (Q1–Q10 phrased in plain words, and §7's points): share that compile on the first
  try and after the retry, share that answer the question (judged by reading the SQL), time and cost per question for
  Opus 5.5 and Sonnet 5.5; the cap and the rate limit refuse when they should (tests on fakes, and a low cap on the
  real stack once).
- Safety: no secret in the site files (a test greps them); the Athena path still rejects anything but one read-only
  statement; the worker never runs SQL; the page never runs the assistant's SQL without Run.

### 6.7 Known limits and risks

- DuckDB-WASM lags the laptop's DuckDB (newest stable 1.32.0, Dec 2025; laptop 2.0.0): the parity check decides the
  version, and any difference becomes a rule in §5.4.
- CodeMirror from a CDN without a bundler can load two copies of a shared package; if it does, one pinned bundle
  file is committed and documented (made once, not part of the deploy).
- Browser memory varies by machine; the threshold is a guess for an ordinary laptop, and the user can override.
- Opus answers take tens of seconds; the page shows progress and a cancel.
- Opus 5.5 runs through Bedrock's global profile, so a request may be processed outside the US (questions are about
  our market data only).
- One password for everyone: the rate limit and the cap are shared, and the kept questions are not tied to a person.

### 6.8 Left to the builder

File split and names; CSS; how many rows the table shows at once; rate-limit numbers; the prompt's wording (judged by
the assistant checks); how a library query's measured note is stored; the Excel library (loaded on demand, pinned).

### 6.9 Not in these stages

Charts and the pair explorer (3.M); the researcher guide (3.L); user accounts; saving queries on the server (the
browser may keep a local history); scheduled queries.

### 6.10 Results (2026-12-04)

**Deploy.** The stack update for the assistant (7 resources added; the API and password functions, the distribution,
the API role and URL, and the budget changed) went out on 2026-12-04 with the recorder untouched. The first plan was
stopped by the change-set guard: `aws cloudformation package`, added for the functions' code, rewrote every `!GetAtt`
into its long form, CloudFormation compared the text literally, and a new version of the recorder's launch template
would have replaced the recorder. `infra/deploy.sh` now uploads a fixed-content zip of `infra/api/*.py`
(`code/lambda/<sha256>.zip`, passed as `ApiCodeBucket`/`ApiCodeKey`) and sends the template exactly as written
(Binoy, 2026-12-04).

**The live page against the laptop.** Every library query with its defaults ran on the live page in the browser
(12 of 12, 51.5 s in all) and gave the laptop's rows hash for hash (`research.page_check` against `library.run` on the
published results); Q3 and Q6 by POST to Athena gave the same rows as the browser. Q2's default pair (a closed
election market) has no rows on either side; on the busiest pair it gives 1,440 rows on both. Q1, Q5, Q6 and Q8 over
every day with results (2026-11-16 to 2026-12-03) also matched on all three engines.

**Measurements** (Chrome, headless, on a laptop; "memory" is DuckDB-WASM's memory in its worker; files are the Parquet
bytes fetched):

| Query | Last 7 days (default), browser | 18 days, browser | 18 days, Athena |
|---|---|---|---|
| Q8 market activity | 8.9 s, 742 MB, 21 MB of files | 35.4 s, 2,053 MB, 53 MB | 10.7 s |
| Q6 moves first | 15.7 s, 260 MB, 19 MB (Athena 5.7 s) | 62.2 s, 641 MB, 49 MB | 8.9 s |
| Q1 gap overview | 6.2 s, 151 MB, 19 MB | 4.1 s, 375 MB, 49 MB | 4.2 s |
| Q5 stale quotes | 0.8 s, 60 MB, 19 MB | 2.7 s, 125 MB, 49 MB | 2.7 s |
| the other 8 | under 10 s, under 61 MB, under 3 MB | | |

The files on hand: `books` 955 MB (about 45 MB a day lately; no library query reads it), `pair_quotes` 48.5 MB (about
2.7 MB a day), every other table under 6 MB. Memory, not download, is the browser's limit: Q8 needs about 40 times its
files in memory, and around 2 GB a laptop's tab starts to fail.

**Engine rule (Binoy, 2026-12-04, option A of three).** Auto runs in the browser up to 50 MB of files
(`THRESHOLD_BYTES`) and on Athena above; Q6 and Q8 carry the engine note "athena" (`research/site_data/engine_notes.json`)
and run on Athena unless the user switches. The other library questions stay in the browser over every day there is
today; in SQL mode one day of `books` runs in the browser and two or more go to Athena; long ranges move to Athena on
their own as the data grows. Rejected: keeping 250 MB (a SQL-mode `books` query over up to 5 days would run in the
browser and may run out of memory) and 100 MB with only Q8 on Athena (Q6 takes 16–62 s in the browser).

**SQL guidance, live** (after merging the guidance and assistant screens). The tables panel lists the 9 tables with the
5 building blocks and "Start from a question"; five hand-written queries each get their warning on the right line (a
`books` query without a date condition, also "Runs on Athena (your browser would download about 356 MB)"; a `::`
cast; a division without `nullif`; an alias in `HAVING`; a `;` followed by more SQL) and a clean query gets none.

**The assistant, live through the page** (Opus 5.5, the 20 questions of §6.4, engine Auto). Every answer compiled on
the first try ("✓ Checked: it compiles"; no retry was needed). Model time: median 33 s, 12 to 74 s (the comparison
run on 2026-12-03: median 22 s, longest 49 s); a question that writes the prompt cache (the first in 5 minutes) takes
about 50 s. Q20 first failed: Bedrock was still writing after the worker's 140 s read timeout, so the page said "did not
answer in time" and the spend counter charged nothing for tokens Bedrock probably billed. **Decision (Binoy,
2026-12-04, option A of three):** allow up to 5 minutes — Bedrock connect 5 s and read 270 s inside a 290 s worker
deadline, function timeout 300 s, the page waits 5½ minutes, the server expires a pending answer and sweeps a stale
reservation after 6 minutes (§6.11 R31, R32). Rejected: lowering the model's effort (quality not measured) and leaving
it (about 1 in 20 failing). After the deploy Q20 answered in 20 s. Spend for the month after all of this: $2.28.

**Limits, live.** With the month's committed total raised to $49.95, a question was refused (HTTP 402, "The assistant's
monthly budget ($50) is used up") and the page showed the cap message; the item was restored exactly. Six asks within
a minute: two accepted, three refused as "2 questions are already being answered", the sixth as "Too many questions in
a minute (5)"; the two answers cost $0.025 and $0.020 and the month's committed and spent totals agree with nothing in
flight, so each reservation was released once.

**Accepted (Binoy, 2026-12-04, option C of three):** a question is held against the cap at its maximum for 60,000
input tokens ($0.54 on Opus). The prompt runs at about 2.4 characters a token (about 45,000 tokens today), so with
the longest inputs the API allows a question can need more, and the reservation is then short by a few cents; the
month may end that much over $50 as the library grows. Rejected: holding $0.64 a question (80,000 tokens) and
cutting the editor SQL sent with a question to 8,000 characters.

**Final review (2026-12-04, Opus, whole branch).** Ready to merge with fixes: one critical race (two runs building the
browser's views at once could draw one date range's numbers under another's filters; reproduced), and the fixes in
§6.11 R34, R36 and R37; Binoy chose to keep the reservation size (above) and the blank for Q2's pair (TASKS.md
decisions log). Checked live after the deploy: SHOW TABLES and DESCRIBE on Athena (Athena writes them as `.txt`); a
leading comment runs; `EXPLAIN ANALYZE` and a statement hidden behind `\r` are refused; `/assistant/` is 403; Q2 shows
its SQL with a blank where the pair goes and Run, Copy and Open in SQL mode off; a date outside the data range warns;
`SELECT * FROM pair_quotes` stops at "first 200,000 of more than 200,000 rows" (4 s); all 12 library queries on Auto
equal the laptop's (Q6 and Q8 on Athena).

**Left open:** that Bedrock's cost carries the project tag in Cost Explorer (it shows a day later; TASKS.md 3.K;
the `Project` cost allocation tag is active and the inference profiles carry it). A Content-Security-Policy for the
page (TASKS.md 3.K follow-ups).

### 6.11 Rulings made in execution (3.I–3.K)

Claude's calls where the plan was silent, wrong or in conflict, each with what it costs if wrong. R0 and R26 rest on
Binoy's approval of the plan's parallel groups, and R25's facts about the models were measured on Bedrock; the
decisions Binoy made himself are in TASKS.md's decisions log, not here. **→** marks the ones later stages must keep.
These numbers are this stage's (§5.10 has its own R1–R16), so a reference reads "§6.11 R25".

| # | Ruling | Cost if wrong |
|---|---|---|
| R0 | Work ran in parallel in separate worktrees on disjoint files (the plan's groups P, S and G, then G2 and S2), each group's tasks in order: Binoy invited parallel work and approved the groups, and disjoint files avoid the shared-file conflicts the usual rule against parallel implementers guards against | small merge conflicts at the merge (resolved by hand) |
| R1 → | `release(table, id, actual_micros, now)` (the idempotent `ask#<id>` delete, then the month adjustment) lives in `infra/api/common.py`; `query_api` and the worker both call it | none (one shared function) |
| R2 | The worker's request-size test uses the real library and `research/site_data/tables.json` if present, else a stand-in of realistic size (9 tables, 120 columns, 150-character descriptions); the real size was re-checked after the merge | a late size failure at the merge |
| R3 | `tests/test_site.py` writes the Python `parse` of the 12 library files to a temporary JSON and passes its path to node in `PY_PARSE_JSON`; the node test skips that case when the variable is absent (the plan's step reference was wrong) | none |
| R4 | Undo is tested on a pure history helper that the textarea fallback uses (node has no DOM) | the DOM wiring is covered only by the browser check (`research/page_check.py`) |
| R5 → | The worker's Bedrock permission is exactly: the two application inference profiles, the two global system profiles they copy (Opus 5.5 and Sonnet 5.5, in us-east-2) and the two foundation models in any region; the test asserts no other Bedrock resource and no `*`. Bedrock needs the source profile and the models for cross-region routing | a failed first call, fixed in the deploy |
| R6 → | `max_cost_usd` prices `MAX_INPUT_TOKENS` at the higher of the input and cache-write prices: a reservation must be an upper bound and a first call writes the cache (`infra/api/common.py`; the Opus maximum is $0.54 since R25) | $0.06 more held per question in flight |
| R7 → | Abandoned questions must not hold slots: the worker finishes or fails by its own deadline and always releases in `finally`; `/api/ask`, when it refuses a question (in flight or cap), first releases `ask#` items older than the answer timeout (5 minutes when written), marking their records error, and tries once more | a stuck slot until the answer timeout |
| R8 → | The worker checks `release`'s result and never overwrites a record the API already marked error (R12 makes the check atomic) | a late answer could replace the timeout error after its reservation was released |
| R9 → | The worker's asynchronous invocation has `MaximumRetryAttempts: 0`; the API role can list the data bucket (a missing assistant record gives 404, not access denied) and scan the spend table (the sweep in R7); the worker role can list the bucket too (a missing `retry_of` record is tolerated) | a retry would bill one question twice |
| R10 | The two minor text edits from the `tables.json` review rode with the rules-as-data task (same folder): the `profit_*ms` descriptions name the closed-market cause, and `coverage.event` says "asked for" fresh books, not "took" | a few lines in that task's diff |
| R11 → | `ASK_ITEM_TTL` is 40 days (longer than any month), so an abandoned ask's item can't expire before a sweep releases it (`infra/api/query_api.py`) | none |
| R12 → | A record leaves `pending` only through an S3 conditional put (`IfMatch` on the ETag just read), in the worker and in the API's expire path; a worker that finds the record no longer pending writes nothing to it but still charges its real cost to the month (adds to `committed_micros` and `spent_micros`, no change to `inflight`) and logs it | `IfMatch` must be supported by the Lambda runtime's boto3 (checked at deploy) |
| R13 → | `greatest_least` is level `hint`, never `warn`, worded as a condition ("if an argument here can be empty, Athena returns empty where DuckDB ignores it; wrap it in `coalesce`"); `checkSql`'s levels are `ok`, `hint` and `warn`, and the page shows hints quietly. §5.4 rule 3 is about arguments that can be empty, which the page can't know | a real empty-value case shows only as a hint |
| R14 | Block comments `/* */` are blanked in both `library._code` and `checks.sqlCode` (users type them); a `semicolon` warning fires when `;` is followed by more SQL (Athena rejects two statements; the API strips one trailing `;`) | a few lines |
| R15 | The small fixes from the API review rode with the assistant eval task (same code): `expire` writes its timeout error when the record is still pending even after a lost release; the "could not be started" write is conditional (`IfMatch`); the prompt says "the version the page pins" instead of a DuckDB-WASM version; `parse_answer` strips one trailing `;` and reports a `max_tokens` stop as a cut-off answer | a few lines in that task's diff |
| R16 → | `DUCKDB_WASM` is 1.33.1-dev57.0 (npm's `latest` tag, DuckDB 1.5.4), not 1.32.0 (DuckDB 1.4.3): both match the laptop on all 12 queries; the design's "newest stable 1.32.0" was an observation, the decision was "the newest that passes" | a dev-build browser bug, fixed by one line in `infra/site/js/versions.js` |
| R17 | `tools/wasm/package-lock.json` is committed (public registry addresses only), which pins the transitive versions | none |
| R18 → | `tools/wasm/run_queries.mjs` uses `data.js`'s `viewPlan` and `viewSql`, so the parity check tests the page's own view logic (one copy) | a parity check of a copy, not of the page |
| R19 | `formatValue` (with its `// formatValue-begin/-end` markers) moved to `infra/site/js/results.js`, and `tests/test_infra.py`'s `FORMAT_TESTS` path line changed with it, because the new frame replaced `index.html` | none (keeps the suite green) |
| R20 → | A CSV cell that starts with `=`, `+`, `-`, `@`, tab or CR and is not a number gets a leading `'` (numbers such as -12.5 stay): Excel evaluates such cells, and market titles come from third parties | a stray `'` on a handful of text cells after a re-import |
| R21 | The assistant eval reads `research/site_data/tables.json` and `lint_rules.json`; fixtures of the same shape stand in for the unit tests, and the real run waited for the merge. Engine "both" by default (`--engine` to change); model ids come from `infra/stack.yaml`'s `CopyFrom`; the CSV gets a trailing blank `answered` column for the grader | the real run waited for the merge |
| R22 → | The address always carries `from` and `to`, and other values only when they differ from their defaults: §6.4's "a link reproduces a result" outranks the plan's "only values that differ", since date defaults are relative | longer links |
| R23 → | SQL mode reuses guided mode's `createRunSession` (values `{sql, from, to, engine}`, corrected by R24) instead of a second run lifecycle; its data range is the last 7 data days (the 7th-newest manifest date to the newest); `#sql` carries no SQL; a bundler, if needed, is one pinned `npx`/`npm` command in a scratch folder, which asks Binoy first (CodeMirror needed it: `infra/site/vendor/codemirror.js`, commands in its header) | a small refactor of the session's note text |
| R24 → | SQL mode's stale values are `{sql, from, to}`, without the engine (the engines agree by design, as in guided mode); this corrects R23 | none |
| R25 → | `toolChoice` is auto (the prompt already says to answer through the `answer` tool, and `parse_answer`'s `NO_SQL` covers a text-only reply) and `MAX_OUTPUT_TOKENS` is 12,000, not 4,000 (thinking counts toward it): Bedrock rejects forced tool use on Opus 5.5 and Sonnet 5.5. The most one question is held against the cap is $0.54 on Opus (was $0.38), $0.27 on Sonnet | a rare text-only reply shows "The assistant gave no SQL" |
| R26 | Wave 2 (the SQL guidance and assistant screens) started alongside the deploy and the live checks, in separate worktrees from the merged base: both were unit-tested on fakes and need no deploy, and their live checks came after | a small re-merge if the live checks changed page code (threshold, engine notes) |
| R27 → | The "Date filter" block is `date BETWEEN '${from}' AND '${to}'` (text), not a `DATE` literal: the curated `date` column is a VARCHAR on both engines (from paths and partitions), the library's own SQL compares text, and the plan's literal failed in DuckDB-WASM. `checks.js`'s date suggestion uses the same form | none (the library proves the text form on both engines) |
| R28 → | An answer for engine "both" is checked with DuckDB `EXPLAIN` only: Auto runs in the browser unless the estimate passes `THRESHOLD_BYTES`, the prompt makes "both" SQL portable, and an Athena `EXPLAIN` on every answer would add a round trip | a rare "✓ compiles" answer fails on Athena when Auto moves it there; the run shows Athena's error |
| R29 | `research.wasm_parity` on a warm cache was skipped in the live checks: the live page (real Chrome, DuckDB-WASM) gave the laptop's `library.run` hash on all 12 queries at defaults and 4 at the full range, which is the stronger check; the Node parity ran earlier | none (a Node-only difference would not reach the page) |
| R30 → | The README items (the research page's Guided and SQL modes and the assistant, publishing with `infra/update.sh site`, reading the assistant's records with `infra/ops.sh assistant`) go into TASKS.md 7.1 (the README rewrite), not the old README body: the README is still the original with a banner, and §6 documents them now | the README lacks the page until 7.1 |
| R31 → | The worker's Bedrock connect timeout is 5 s (not 10): connect + read must fit inside the worker's deadline with room for the reads before the call, and 10 + 280 = 290 would have refused every question | a connect slower than 5 s fails the question with an error |
| R32 → | The Bedrock read timeout is 270 s (not 280), leaving 15 s inside the 290 s deadline for the work before the call, a cold start included; still far above any answer seen (longest 74 s) and within Binoy's "up to 5 minutes" | an answer taking 270–280 s fails as before |
| R33 | The Cost Explorer check of Bedrock's tag is a TASKS.md follow-up (Cost Explorer lags a day) and does not hold the merge; the `Project` cost allocation tag is active and the inference profiles carry it | an untagged Bedrock cost escapes the project budget until a separate budget is added |
| R34 → | The final review's fixes: one lock across "build the views + run" and "+ explain" in `Browser`; at most 200,000 rows loaded (an Athena result over 50 MB offered as a download); a warning for literal dates outside SQL mode's data range on the browser engine, and "Put in the editor" widens the range; the spend reservation and its `ask#` item written in one DynamoDB transaction, and `release` likewise (so the manual reversal in `ask` is gone); `/api/query` accepts leading comments; `assistant/` denied to CloudFront in the bucket policy and an undecodable path is 403; Q6/Q8's engine note carried into SQL mode; SHOW/DESCRIBE results read from Athena's `.txt`; the browser rebuilds its views after a statement that is not a read, and the self-check refuses a `;` with more SQL; the worker's library cache expires after 5 minutes; a refused ask keeps guided mode's context; SQL mode's text and range kept in the browser's storage; DOM tests of the guide and assistant screens; the bundle refuses an engine note other than "athena". Not built: an ops repair command for the spend item (the transactions remove the leak) | a leak from a future bug would need a manual fix of the month item |
| R35 | The review's Content-Security-Policy suggestion is a TASKS.md follow-up, not part of 3.K: outside the design, and it can break DuckDB-WASM's blob worker, CodeMirror and SheetJS loading | no defense in depth against a compromised pinned CDN script until then |
| R36 → | A `--` comment ends at a carriage return as well as a line feed in the API's read-only check (and the page's copies), as Athena's engine ends it; `EXPLAIN ANALYZE` does not count as a read for the browser's views | none |
| R37 → | `/api/query` refuses `EXPLAIN ANALYZE` (Athena runs its statement; the API role can write under its result and record folders); plain `EXPLAIN` stays | a user can't EXPLAIN ANALYZE on Athena from the page |
| P1 | Parked: `common.charge` (a plain update of the month) can fail against a transaction in flight; the worker retries once, so a cost is lost only on two collisions in a row | a question's cost uncounted, rarely |
| P2 | Parked: the date warning also fires on exclusive bounds (`< '2026-12-03'` when the range ends on 12-02) and on `<>`, `NOT IN`, `NOT BETWEEN` | a needless warning; never blocks a run |
| P3 | Parked: the browser stops reading at the row cap but does not cancel DuckDB's result, which is dropped at the next statement | memory no worse than before the cap |

## 7. Stage 3.L: researcher guide (approved by Binoy, 2026-12-04)

### 7.1 Why

The research page now has twelve questions with filters, two engines, SQL mode with a tables panel, building blocks and
checks, and a plain-English assistant. The README explains how the system works; nothing explains how to *do the
research*. A researcher opening the page doesn't know where to start, which question answers what, what to look for in
a result, or what a number means for the hypothesis — so it is easy to get lost (Binoy, 2026-12-04). The guide walks a
researcher through the research: why the project exists, what it tests, what is recorded and why, and then a route
through the page, one step of evidence at a time, with each feature introduced where the route first needs it.

### 7.2 Decisions (Binoy, 2026-12-04)

- **Approach A, a research walkthrough** (of three, §7.3): the narrative first, then a route along the chain of
  evidence, then a short reference.
- **A separate file, `docs/RESEARCH_GUIDE.md`**, not part of the README: different readers (researchers vs whoever runs
  the system), the README is already long, and the guide changes when the research changes. The README links it at
  its very top ("Doing research? Start with the researcher guide").
- **A "Researcher guide" link in the research page's header**, to the guide on GitHub (the repository is public and the
  guide holds no secrets).
- **Conclusions (Binoy, option A of three):** the guide shows how to read the evidence — each step says what pattern
  would support or weaken a claim — and "what we know so far" gives dated numbers **from Nov 21 onward** (the current
  fee rates; earlier days mentioned but kept apart) without declaring either claim proven or not. Conclusions are the
  researcher's, after weeks of data.
- **Findings (Binoy, option A of three):** the guide tells a researcher to share a finding privately with the team —
  the page link (it reproduces the result), the date range, the filters and their notes — and names no channel (the
  repository is public).
- **The narrative** follows the draft Binoy reviewed in the conversation: why it started (the same events priced
  differently on Kalshi and Polymarket; Vihaan's original recorder and analysis), what others found, the hypotheses,
  what we record and why, from records to evidence, how it answers the big question, what we know so far, limits, what
  comes next.

### 7.3 Approaches considered

| | Shape | Why not / why |
|---|---|---|
| **A. Research walkthrough (chosen)** | Narrative, then a step-by-step route (gap → real? → tradable? → worth it? → patience? → concentrated?), each step naming the question to open, the filters, what to look at, how to read it, what it means, where next; features introduced just in time; a short reference | The only shape that answers "walk the researcher through the research"; borrows C's "try it" per step |
| B. Narrative plus page manual | Narrative, then a feature-by-feature manual | The reader still plans the route alone — the getting-lost problem; repeats the page's own help text |
| C. Workbook of exercises | Tasks with steps and worked answers | Practice without the thread that ties the steps to the hypotheses; answers go stale |

### 7.4 The guide's shape

1. **The research in one page**: the narrative (§7.11), with the chain-of-evidence diagram. The hypothesis is the
   page's **two claims** (`docs/RESEARCH_QUESTIONS.md` §2; each question's card says which it tests): **claim 1, gaps
   exist** (both sides cost less than $1 after fees); **claim 2, they can be traded** (in useful size, for long enough
   to react, at a return that beats Treasury bills until resolution). Taker on both legs and maker on one leg are the
   two ways to trade, i.e. two routes to claim 2, not a third claim. **Why gaps appear** — staleness (one venue's price
   goes stale while the other moves) and rule differences — are explanations tested along the route. (Claude's call:
   the reviewed draft said H1–H4; the guide uses the page's own words so the two never disagree.)
2. **Before you start**: getting in (the address and password come from whoever runs the system — never written in the
   guide); the page in one paragraph (Guided, SQL, the assistant); the conventions every answer uses — UTC, cents, YES
   terms, "the gap after fees", a pair, read-close vs template-read, suspect rows, incomplete days, the data range;
   where the numbers come from (nightly results; today's refresh) and how to keep or share a result (the address
   reproduces it; CSV and Excel).
3. **The route** (§7.5), the body of the guide.
4. **Reading results honestly**: the traps the live checks found — SQL mode reads only its data range; a closed market
   gives 0 rows; template-read pairs; suspect rows and holes; simulated fills are not real fills; a result carried by
   one pair; small samples; Polymarket's international venue is not tradable from the US.
5. **What we know so far** (dated) and **how to report a finding** (the link, the date range, the filters, the caveats).
6. **Reference**: a glossary; the twelve questions on one table (question → what it asks → hypothesis → route step);
   the tables in one line each, pointing to the page's tables panel for columns.

### 7.5 The route

Each step: the research question in plain words → the hypothesis it tests → what to open (question, filters) → what
to look at in the result → how to read it (what would support or weaken the hypothesis) → a "try it" with a dated
example and its expected result → where to go next. Features are introduced at the step that first needs them.

| Step | Research question | Opens | Introduces |
|---|---|---|---|
| 1 | Which pairs are we looking at, and which can we trust? | Q10 pairs | Guided mode, filters, sorting; read-close vs template-read (rule differences) |
| 2 | Which days can we trust? | Q9 data quality | Date filters, incomplete days, suspect rows; choosing a range |
| 3 | Do gaps exist after fees? (claim 1) | Q1 gap overview, then Q2 for one pair | Links that reproduce a result; a filter that must be chosen (Q2's pair); closed markets |
| 4 | Are the gaps real, or stale quotes? (staleness) | Q5 stale quotes, Q6 who moves first | Engines: why Q6 and Q8 run on Athena, what Auto does |
| 5 | Could anyone trade them? (claim 2, taker) | Q3 opportunities (actionable), Q4 survival by reaction time | Reading an opportunity: depth, duration, reaction time |
| 6 | Is it worth the money and the risk? (claim 2's return; rule differences) | Q3's return vs the T-bill and capital; back to Q10 for rule status | What "actionable" requires |
| 7 | Does patience pay? (claim 2, maker) | Q7b maker summary, Q7a fills, Q7c Vihaan's baseline models | Model settings (cancel model, latency) |
| 8 | Is it a few pairs or the market? | Q1 and Q7b sorted by share; Q8 market activity | Downloading (CSV/Excel) to look further |
| 9 | Going beyond the library | Open in SQL mode; the tables panel; building blocks; checks; the data range; the assistant | SQL mode and the assistant: asking well, reviewing the SQL, "Put in the editor", limits and cost |
| 10 | Starter projects | `docs/RESEARCH_QUESTIONS.md` §7's additional points: how gaps close, gaps by topic, gaps as resolution nears, before and after Polymarket's fee change, around big trades | How to plan a new question: which tables, which existing query to start from |

### 7.6 Examples and how they are checked

- Every "try it" uses **one fixed past range of complete days** (chosen by the controller from Q9: complete days after
  the Nov 21 fee rebuild, e.g. a week in late November), so its expected result stays stable; each says "your numbers
  will differ for other dates".
- The writer has no access to the data. The controller runs each example's filled query on the laptop over the
  published results (`research.query`, or `library.run`) and writes the results to a file the writer uses. Before the
  guide is done, the controller reruns every example and compares every number the guide states.
- "What we know so far" states its date range and points to the page for the current answer.
- **Acceptance** beyond the numbers: the controller follows every step's click-path on the live page (headless, as in
  §6.10) and checks every page word the guide quotes; Binoy reviews the guide before the stage's merge. No committed
  script reruns the examples: numbers are dated, and the guide says a rebuild of past days (as after the fee change) can
  move them slightly.

**Answered in the builder check (Claude's calls, 2026-12-04):**
- **Other research** is cited by name with its date (the three sources in `ARCHITECTURE_PLAN.md` §1), its numbers
  marked as measured before Polymarket's fee change of Nov 21.
- **Maker vs taker (step 7)**: the two are not measured on the same basis (Q3's return counts the interest the venues
  pay and has no capital limit across opportunities; Q7 caps capital per pair and per day and depends on a cancel model
  and a latency). The guide says so, compares each with its own yardstick (Q3 against the T-bill; Q7 live against Q7c,
  Vihaan's baseline) and uses the cautious cancel model with a 1 s latency as Q7's headline settings (the earlier
  finding's).
- **The fee change** is a known fact, not a question: from Nov 21 all 57 Polymarket taker rates changed (TASKS.md, 2026-12-02:
  29 pairs 0.05 → 0.01, 3 pairs 0.04 → 0.01, 25 pairs 0.04 → 0.05), and every analysis uses each day's published rates.
  Step 10 keeps "before and after" as a starter, with the caveat that comparing Nov 16–20 with later days mixes the fee
  change with everything else that changed.

### 7.7 The page link

A "Researcher guide" link in the page header (both modes), opening the guide on GitHub in a new tab. The address of the
guide is the repository's public file address on `main`; until `main` holds the guide (the stage's merge), the link
would 404, so the page change is published after the merge. Small page change with a node test; published with
`infra/update.sh site`.

### 7.8 Style and constraints

- Written for a researcher who knows the project's aim but not the page, and need not know SQL: the route works in
  Guided mode; SQL and the assistant are "going further". Second person ("open Q3, set …"), plain short sentences,
  every term defined at first use.
- The guide teaches how to read the page's own help (each question's asks / why / caveats / one row is; the tables
  panel's column descriptions) and does not copy it.
- Public repository: no address, password, bucket, account or email. Page words are quoted exactly as the page shows
  them ("SQL that will run", "Open in SQL mode", "Ask in plain English", "Put in the editor", …).
- Length: roughly 400–700 lines; the route is most of it.

### 7.9 Left to the writer

The wording; the exact filters of each "try it" within the fixed range; which numbers best illustrate each step; the
glossary's terms; the order inside a step.

### 7.10 Not in this stage

Screenshots (the page changes; text with exact page words ages better — a later stage can add them); charts (3.M);
changes to the questions or the page beyond the header link; handoff notes on what changed and why (TASKS.md 7.2).

### 7.11 The narrative (as reviewed by Binoy in the conversation, 2026-12-04; hypotheses as the two claims)

The guide's first part, at this level of detail; the writer polishes the wording and keeps the substance.

1. **Why we started.** Kalshi and Polymarket often list the same event (the same election, the same Oscar, the same
   Time Person of the Year). Each sells YES and NO contracts that pay $1 if right. Vihaan noticed that the two venues
   don't always agree: if YES on one plus NO on the other costs less than $1 after fees, buying both locks in a profit,
   because exactly one of them pays $1. Is that real, or does it only look real?
2. **What others found.** Published work on these two venues finds such gaps, but most close within seconds to
   minutes, they are small (a median of about 0.8¢ against about 3¢ needed to break even after Polymarket's fees,
   before its fee change), and gaps that never close usually come from the two venues' rules differing, not from
   mispricing. So "a gap exists" is not enough: the question is whether a real trader could capture it.
3. **What we test.** Claim 1, gaps exist; claim 2, they can be traded — in useful size, for long enough to react, at
   a return that beats Treasury bills until the market resolves. Two ways to trade: a taker buys both sides at once; a
   maker rests a bid on one venue and hedges on the other when it fills. And why gaps appear: one venue's price going
   stale while the other moves, or the two venues' rules differing.
4. **What we record, and why.** Every order-book change on both venues, around the clock (gaps live for seconds; a
   laptop that slept lost 51 of 62 hours, so recording moved to a server). 25 price levels deep (size: how much you
   could buy before the price walks away). Every trade (a maker's bid fills only when someone trades into it). When
   the recorder was blind (otherwise a hole looks like a gap). 57 hand-matched pairs with their rules read on both
   venues (rule differences; which pairs we trust). Fees, resolution dates and Treasury rates (the cost of tying up
   capital until resolution).
5. **From records to evidence.** Each night the records become research tables — pair quotes (the gap at every
   moment), episodes (each run of profitable time, priced through both books' depth), maker fills (simulated resting
   bids and hedges), daily data quality — and the ten questions read them, each testing a link in the chain:

   ```
   A gap appears ──► Is it real? ──────────► Can you trade it? ──► Is it worth it? ───► Or be patient?
   Q1, Q2 (claim 1)  Q5, Q6, Q9 (staleness)  Q3, Q4 (claim 2)      Q3 actionable,       Q7a–c (maker)
                     Q10 (rule differences)                        vs T-bill (claim 2)
                                    Q8: is there real trading behind these prices?
   ```
6. **How it answers the big question.** If gaps appear but mostly from stale quotes or holes in the data, they are
   artifacts. If they are real but vanish before a realistic reaction time, or are too thin, a taker can't use them.
   Those that survive and also pass the rules check and beat Treasury bills are the evidence for claim 2. If takers
   lose, a maker may still win by being the price others react to. Last, is the result carried by one or two pairs or
   topics? A result carried by one pair is a story about that pair, not about the market.
7. **What we know so far** (dated, from the page; §7.6).
8. **Limits.** Research only (Polymarket's international venue is not tradable from the US); simulated fills, not
   real orders; some pairs' rules were read only on a sibling market; the data has holes, marked rather than guessed.
9. **What comes next.** More weeks of data; the starter projects; charts of a pair over time (3.M); finding new pairs
   automatically (Stage 4).

### 7.12 Results (2026-12-04/05)

- **The guide:** [docs/RESEARCH_GUIDE.md](RESEARCH_GUIDE.md), 699 lines (0aab8fe, fcddd30, 59656b2, 8cf7ed7), with
  `tests/test_research_guide.py` (7 tests). The tests check that every quoted page word is a real string or text on the
  page (comments skipped), that every italic filter name is a query's filter label, and that query ids exist and links
  resolve. They also check for secrets in the guide and the README, and the length.
- **Links:** the README's first line, and a "Researcher guide" link in the page header (both modes) to the guide on
  GitHub's `main` (9c1170a, underlined in fcddd30). Live since 2026-12-05: `main` merged (6b61a4e) and pushed, the page
  published with `infra/update.sh site`, and the link checked in both modes (it opens the guide in a new tab).
- **Examples:** every "try it" is on Nov 24–30. "What we know so far" covers Nov 21–Dec 3, and Nov 16–20 is kept apart
  as before the fee change. They come from 28 runs of the library on the laptop over the published results.
- **Checks:**
  - All 28 runs were rerun before the stage closed: no difference.
  - The filtered runs give the guide's numbers: Q10 template-read 26, Q3 *Actionable only* 13, Q3 *Minimum profit*
    1 → 132.
  - Step 10's SQL (Q1 by family) gives identical results in the browser's DuckDB and on Athena: 9 rows, 57 pairs,
    `google_yis` first at 62.4.
  - Every step was walked on the live page in a headless browser, and today's trades were queried on Athena. There
    were no mismatches and no page errors.
- **Reviews:**
  - Task 2 review (Opus): one Important (Q2's From/To default to the latest day only), fixed in round 1 with the
    minors.
  - Binoy's first read (2026-12-05): step 10's Tests column and the narrative's numbers from other documents stay; four
    polish fixes.
  - Final review (Opus): 0 Critical, 4 Important, 8 Minor, fixed in one wave (8cf7ed7) and re-reviewed clean. The
    Important ones: the README's cost note and its one-address deploy example; the guide said Q3, Q4 and Q7 leave out
    suspect rows, but they keep them; the page-word test missed renames.
- **Follow-ups (TASKS.md 3.L):**
  - Q9's header says every other question leaves out incomplete days, but Q10 has no such filter.
  - `#frame`'s minimum height assumes a one-line header.
  - The page-word test's hardening (R8).
  - The guide wording minors (R7) wait for Binoy's detailed read.

### 7.13 Rulings made in execution (3.L)

Claude's calls where the plan was silent, wrong or in conflict, each with what it costs if wrong. Binoy's own decisions
are in TASKS.md's decisions log. These numbers are this stage's, so a reference reads "§7.13 R7".

| # | Ruling | Cost if wrong |
|---|---|---|
| P1 | Page words are bold-quoted only where they occur verbatim in the page's source; composed labels ("Open Q4") are written plainly and rest on the live walk | A reader sees "Open Q4" without bold |
| P2 | The header link points at GitHub's `main`, so `main` must be pushed before `update.sh site` publishes it; pushing is Binoy's call | The link shows GitHub's 404 until `main` is pushed |
| P3 | Q7's headline settings are named with the page's words ("pessimistic", 1000 ms; both defaults) and "pessimistic" is explained as the cautious model | None |
| R1 | The links (Task 3) were built alongside the guide (Task 2): disjoint files | A trivial re-merge of README.md |
| R2 | The guide review's minors went into its first fix round with the Important item, since the guide is prose the owner reads next | A larger fix diff to re-review |
| R3 | The final review's fixes went to the guide's writer in one wave; the design doc's and trackers' parts (stale labels, §7.5's H1–H4, §7.6's "most") were done by the controller with this section | None |
| R4 | The narrative's "some pairs … sibling market" became "26 of 57 … on one pair of their family" although Binoy reviewed the narrative: his ruling covered step 10's Tests column and the doc-sourced numbers, and the old wording was inaccurate | Binoy reverts one phrase |
| R5 | Q9's header wording and `#frame`'s minimum height are logged as follow-ups, not fixed: query-library and page work outside §7.10 | One wording slip on Q9's card; a row of extra scroll when the header wraps |
| R6 | Set aside after the final review: the header link's referrer (the page already sends its origin to two CDNs; GitHub shows referrers only to the repository's admins); the README at 333 lines (tables); TASKS.md's Stage 6 line naming the bucket pattern with an `<account>` placeholder, the workgroup and the database (public on `main` since Stage 6; both equal the allowed stack name); the machines following `arch-redesign` after the merge goes to Binoy | None of these exposes anything new |
| R7 | The fix wave's guide wording minors (Q3, Q4 and Q7b don't show the `uncertain` mark, only Q7a; the glossary's "by default" for Q6; a ragged wrap) wait for Binoy's next round on the guide; no second fix wave | A reader may look for an `uncertain` column in Q3, Q4 or Q7b until then |
| R8 | Hardening of the page-word test waits for 3.M, the next page work: a first-word match only for composed strings (renames of "Run", "Ask", "Undo" pass today while a longer string starting with the word remains), a renames test less tied to exact source text, a tighter email allowance | A 3.M rename of one of those labels passes the test; 3.M's live walk still catches it |

## 8. Stage 3.M: pair explorer and daily report (approved by Binoy, 2026-12-06)

### 8.1 Why

The questions answer in tables. A researcher can't see a gap open and close, which venue moved first, whether an
opportunity was a one-second flicker or a real window, or where the maker fills landed against the gaps. Reading
that from Q2's 1,440 rows a day is slow and easy to get wrong. The **pair explorer** shows one pair's prices on both
venues and the gap after fees over time, with the evidence marked on them. The **daily report** gives the picture of
one day from the existing questions plus a 14-day trend: a starting point each day that leads into the explorer and
into Guided mode. Binoy, 2026-12-05: "having a ready visual would be of definitive help to the researcher."

**Success:** Vihaan goes from "what happened yesterday" (the report) to one opportunity on the chart (the explorer) to
its row in the question (Guided) in a few clicks. Every number on both views equals the number the question gives for
the same filters.

**Anti-goals** (a failure even if the views work):
- a chart, tile or bar that disagrees with the question it says it comes from;
- a coverage hole or a suspect stretch drawn as a real price or as "no gap";
- a view that silently downloads more than the browser threshold or freezes the tab;
- the report inventing a measure that no question defines;
- a stack change or a new AWS cost.

### 8.2 Decisions

| Decision | By |
|---|---|
| A pair explorer and a daily report; the report is a view on the page that reuses the existing questions (not a nightly static page) | Binoy, 2026-12-05 |
| The report shows one day plus a 14-day strip of headline numbers (option B of three: one day only; one day plus the strip; any range) | Binoy, 2026-12-05 |
| Layout and behaviour as mocked: two new tabs. The explorer: a pair list, three panels on one time axis, layers from Q3 and Q7a, holes and suspect rows hatched, a minute view that zooms to every change, a click-through side panel. The report: a day picker, the 14-day strip, headline tiles, sections from Q9, Q3, Q4, Q1, Q7b and Q7c. Links from the report to the explorer and from both to Guided; Q8 left out | Binoy, mockups 2026-12-06 |
| Charts drawn with ECharts 6.1.0, pinned, loaded from jsDelivr when either view opens | Claude's call (Binoy handed over the how, 2026-12-06) |
| Q3 gains an `end_utc` column (the latest end of any of its episodes), so the explorer shades whole opportunities as Q3 defines them | Claude's call (builder check, 2026-12-06) |
| The report follows the questions on incomplete days (left out by default, with the questions' own switch to include them) and opens on the latest complete day | Claude's call (builder check, 2026-12-06) |
| Two parked follow-ups done in this stage: the page-word test hardening (§7.13 R8) and `#frame`'s height (§7.13 R5) | TASKS.md follow-ups |

### 8.3 Approaches considered

| | Charts | Why not / why |
|---|---|---|
| **A. ECharts 6.1.0 (chosen)** | Apache-2.0, May 2026; pinned, loaded only when the explorer or report opens | Linked panels on one time axis, a zoom strip, shaded ranges, markers, click events, step lines, thinning for large data and dark mode are all built in. Served by jsDelivr, which already serves DuckDB-WASM, so a future Content-Security-Policy needs no new site. Costs about 1 MB on the first open, then cached |
| B. uPlot 1.6.32 | MIT, about 50 KB, the fastest for long series | Shading, markers, click-to-select and the zoom strip would be hand-written plugins; last release March 2025 |
| C. Hand-drawn SVG | No library | Every interaction (zoom, brush, tooltips, clicks) built and tested by hand: the most code |
| D. Pictures drawn nightly | — | No zoom, no click-through, and a second copy of the numbers outside the questions; ruled out |

### 8.4 What the researcher sees

**The mockups** Binoy approved are in [mockups/2026-12-06-explorer-and-report.html](mockups/2026-12-06-explorer-and-report.html)
(the numbers in them are made up). Where they and this text differ, the text wins:
- holes and suspect rows are always shown, with no toggle;
- Q4 is shown as its own table, not as one survival curve, which the question doesn't give;
- Q7b and Q7c are two sections;
- tiles and columns use the questions' column names;
- the Q7a layer's label uses the page's words ("pessimistic", 1000 ms).

**The frame.** The explorer fills the frame's three areas: the pair list in `#rail`, the controls and chart in
`#main`, the click-through panel in `#panel`. The report uses `#rail` for its section list and `#main`. On a phone
they stack as the page's other modes do.

**The tabs.** The header's tabs become Guided · Pair explorer · Daily report · SQL. Each view's address holds its whole
state, so a link reproduces it (findings are shared by link, §7.2): `#explorer/<pair>?…` and `#report/<day>`. The
filter names in the address are the questions' own (`from`, `to`, `direction`, `include_suspect`,
`include_incomplete`); the rest is the builder's.

**Pair explorer.**
- *Pair list* (left): pairs grouped by family, with a search box. The heading shows the pair id, both venues'
  questions (the wording differences matter), the family, the rule status and the pair's rule note.
- *Controls:*
  - From and To: default the latest day with results, at most 7 days counting both ends (To − From ≤ 6 days).
  - Direction: both, P_YES+K_NO or P_NO+K_YES, the questions' words.
  - Include suspect rows and Include incomplete days: the questions' filters, default no.
  - Layers: Opportunities (Q3), Maker fills (Q7a), Trades (off by default).
  - Draw.
- *Three panels on one time axis* (UTC):
  - (1) each venue's best YES bid and ask in cents, as a band (the ask is 100 minus the NO bid, as in the tables), with
    trades as dots when that layer is on (sized by contracts, coloured by venue);
  - (2) the gap after fees in cents for the chosen directions, with a zero line and each Q3 opportunity shaded and
    numbered across panels 1 and 2, from its `start_utc` to its new `end_utc`. A short recorder gap between two of
    its episodes is a coverage hole, so it shows hatched inside the shading;
  - (3) a lane of maker fills, coloured by resting venue.
- *Zoom strip* under the panels: the whole range as Q2's largest gap per minute, with a window you drag to zoom.
  Dragging or the mouse wheel on the panels zooms too, except on phones and other touch screens, where only the strip
  zooms, so a swipe over the chart still scrolls the page.
- *Axes follow the view* (Binoy, 2026-12-06): on every zoom the price and gap axes fit what is visible, in whole cents.
  The gap panel always shows zero and never goes below −20¢; when a gap in view is lower, its title says "below −20¢
  not shown". The zero line is drawn whichever direction is chosen.
- *Detail rule:*
  - Every price change is drawn when the visible window is 2 hours or less, or when the whole range has at most 50,000
    rows of the pair (most pair-days do: p90 11,733 rows, busiest 80,231 in Nov 24–30).
  - Otherwise one point a minute: the gap is Q2's largest per minute in each direction, so a peak is never thinned
    away; the prices are each venue's prices in effect at the minute's last recorded instant.
  - The status line says which view is on, as the mockup does.
- *Holes and suspect rows are always shown* (my call: a toggle would let a hole read as a flat price):
  - A coverage-hole row (`covered` false) is hatched grey, "Not recorded", and the lines break there.
  - Suspect rows are hatched red, and their gaps are not drawn unless Include suspect rows is on. They are then drawn,
    still hatched.
  - An incomplete day (Q9) is left out unless Include incomplete days is on, as in the questions, and the status line
    names it.
  - A minute with no recorded time is a break, never zero.
  - Q3 and Q7a have no suspect filter, so an opportunity or fill inside a suspect stretch is still shown, and marked.
- *Trades* are drawn at the venue's own time (`trades.ts_ms`). For the prices and gaps, the tables' times are our
  receive times. Polymarket's trade times are to the second, and its trades reach us minutes late, so their receive
  time would mislead. The legend says so.
- *Under the cursor:* the time, each venue's bid and ask, each direction's gap and size, and in detail view each
  venue's price age (`k_age_ms`, `p_age_ms`). In minute view: the prices at the minute's end and Q2's largest gap and
  size for the minute.
- *Click:*
  - An opportunity shows its Q3 row in the side panel, with "Open in Guided" (Q3 for the pair and the day it started)
    and "Open in SQL mode".
  - A fill shows its Q7a row, with "Open in Guided" (Q7a for the pair and the fill's day) and "Open in SQL mode".
  - The layers use their questions' defaults (Q3: 1k budget; Q7a: pessimistic, 1000 ms), and the panel says so.
- *Empty states:*
  - No pair chosen: "Pick a pair on the left".
  - No rows in range: "No recorded prices for this pair in these days", with the pair's first and last day in the
    pairs file.
  - A range whose download estimate is over the browser threshold: "Choose fewer days". The explorer never moves to
    Athena.

**Daily report.**
- *Day:*
  - A date with ◂ ▸.
  - The default is the latest complete day (Q9). When a newer day exists but is incomplete, a line says so and links to
    it.
  - A line naming the day's fee rates: the latest fee change on or before it.
  - The questions' "Include incomplete days" switch, default no, applies to every section, the tiles and the strip.
- *An incomplete day with the switch off:*
  - The questions leave the day out, so a banner says it is incomplete, gives Q9's `incomplete_reason`, and points to
    the switch.
  - The tiles show "—", not 0.
  - Its strip bars are grey hatched placeholders with no number.
  - With the switch on, the day's real numbers are shown, and its bars are drawn hatched.
- *Last 14 days:* four small bar charts over the 14 days ending on the chosen day (days before the first data day stay
  empty).
  - The bars:
    - opportunities: Q3's rows;
    - actionable: Q3's rows with `actionable` true;
    - maker profit: the sum of Q7b's `profit`;
    - feed hours: Q9's `feed_up_hours`, the lower of the two venues.
  - Each day's bar is exactly what that day's report shows with the same switch.
  - An incomplete day is one where Q9 `complete` is false on either venue.
  - A day is marked "fee change" when a pair present on both it and the day before has a different taker or maker
    rate on either venue in `pairs`.
  - Clicking a bar opens that day.
- *Headlines* (four tiles, each taken from a section below):
  - opportunities and actionable (Q3);
  - the largest `profit` (Q3);
  - maker profit and fills (sums of Q7b's `profit` and `fills`);
  - feed hours per venue and whether the day is complete (Q9).
- *Sections:*
  - Each section is a library question run with From = To = the day and every other filter at its default.
  - Each is shown in the existing results table (sort, filter, row count, CSV, Excel), capped at about 24 lines and
    scrolling; "Show more" appears past 1,000 rows, as everywhere on the page.
  - Each has a title (the question's short name and id), one line from its `asks`, its engine line and "Open in Guided".
  - The sections, in order:
    - Data quality, Q9;
    - Opportunities, Q3 (sorted by `profit`, largest first; each row has "Explore ▸");
    - Survival, Q4 (its own order);
    - Gap overview, Q1 (sorted by `max_gap_c`, largest first; each row has "Explore ▸" for the day);
    - Maker results, Q7b, and Baseline models, Q7c (each sorted by `profit`, largest first).
- *Not in the report:*
  - Q8, which runs on Athena only;
  - Q2, for one pair (it is the explorer's data);
  - Q5 and Q6, deep dives on quote age and lead–lag (Q6 is Athena-only);
  - Q7a, one row per fill (its totals are Q7b);
  - Q10, the pairs list.
  - A note at the bottom says so.

**Links.**
- "Explore ▸" on report rows (Q3, Q1).
- In Guided, a per-row "Explore ▸" on Q1, Q2, Q3 and Q7a results. Each opens the explorer for the row's pair:
  - Q1: the question's From and To (the last 7 days of them if longer: the address then carries `asked=<from>..<to>`,
    and the status line says "Q1 asked for <from> to <to>: the explorer shows its last 7 days.");
  - Q2: that minute, from 30 minutes before to 30 minutes after;
  - Q3: the opportunity in its direction, from 5 minutes before it starts to 5 minutes after it ends;
  - Q7a: the fill, from 5 minutes before to 5 minutes after.
- The explorer's side panel links back to the rows' questions in Guided.

### 8.5 How it works

**Files** (the exact split is the builder's):
- New modules:
  - a module per view (explorer, report);
  - a charts module: loading ECharts, and the chart pieces both views share, with colours from the page's CSS
    variables in light and dark;
  - pure modules for shaping data, tested in Node.
- `js/app.js` gains the two modes, and `index.html` the two tabs.
- `js/results.js` gains an optional link per row.
- `ECHARTS = "6.1.0"` goes in `js/versions.js`. The library is imported from
  `https://cdn.jsdelivr.net/npm/echarts@6.1.0/dist/echarts.esm.min.mjs` on the first open of either view (like
  SheetJS, loaded only when needed). A failed load is said in the view; Guided and SQL are unaffected.

**Numbers come from the questions.**
- Both views fill library questions with `fill` (`js/library.js`), the same text Guided runs. They run them with
  Guided's run protocol (`runOn`, the page's Runner, so a newer Draw, zoom or day drops an older result).
- Report sections take Guided's engine choice (`engineChoice`: for one day today, the browser).
- The explorer runs in the browser only: Q2 for the minute view and the zoom strip, Q3 and Q7a for the layers, all
  with the explorer's pair, From, To and toggles (Q3 from the day before From, so an opportunity that started then is
  shaded), and Q9 on every Draw, to name the days left out as incomplete.
- The report runs its sections one after another, each filling in as it arrives; leaving the view drops what is still
  running.

**The explorer's own reads** are the only SQL not from the library. They are header-format queries in
`js/explore-data.js`, filled by the library's `fill`, so values are checked and quoted as for a library question. They
run in the browser over `pair_quotes` and `trades` for the pair and the days in range only (each filters on `date`),
and every one of them leaves out the days Q9 flags incomplete unless Include incomplete days is on; `pairInfo` (the
pair's questions, family, rule status and note, and its first and last day) reads the small `pairs` table over every
day. The reads:
- (a) the pair's row count in range;
- (b) every row of the pair in a window: `ts_ms`, `dur_ms`, `covered`, `suspect`, the four bids, both gaps and sizes,
  both ages;
- (c) each venue's prices at each minute's last recorded instant, for the minute view;
- (d) the trades of the pair's two markets (`pairs.kalshi_ticker` and `pairs.poly_yes_token`, the pair's row on each
  day);
- (e) the pair's hole and suspect stretches, for hatching in the minute view, where Q2 can't tell them apart.
- One Draw takes one run token for all its reads.

**Q3's new column.**
- `end_utc` is the latest end of any of the opportunity's episodes (each one's start plus its duration, rounded up to
  the second; an end at midnight is the next day's 00:00:00), as text like `start_utc`.
- Q3's caveats say that `duration_s` doesn't count the time between episodes, so `end_utc` minus `start_utc` can be
  longer.
- It is a library change, so the lint, the browser parity check and the laptop-vs-Athena check (`check_engines`, run
  by the controller) are run again for Q3.
- Q3's guide wording is checked for anything the column changes.

**The 14-day strip.**
- As built: Q3 runs once over the 14 days and is split by its `date` column (Q3 applies its dates to the day an
  opportunity starts, so this equals the per-day runs); Q7b runs once per day shown, the chosen day reusing its
  section's run; the lower feed hours and the incomplete days come from Q9.
- Q9 runs over the days the report needs: from 13 days before the chosen day (never before the first data day) to the
  last day. Without a day in the address, it first runs over the last 14 days to find the latest complete day (every
  day if none of them is complete), then once more from that day's strip start if it is earlier. Q9 reads `coverage`
  as well as `daily_quality`; both are tiny.
- The report's order: Q9, then the fee rates, then the sections one after another, then the strip (drawn last though
  it sits at the top).
- The check (§8.7) showed the per-day values equal each day's own report on real data (§8.11).

**Sizes measured** (2026-12-06, from the data index):
- `pair_quotes`: 2.7 MB a day (median), 4.9 MB at most, so 7 days are about 35 MB at worst, under the 50 MB browser
  threshold;
- `trades`: 0.2 MB a day;
- the small tables: under 0.1 MB a day.
- The explorer checks its estimate against the threshold before reading.

**Targets** on an ordinary laptop (the builder measures):
- the report shows in under about 10 s from opening;
- the explorer draws a typical pair-day in under about 3 s once ECharts is cached;
- a zoom redraws in under 1 s.
- The 50,000-row detail limit is tuned from these.

**No stack change and no new AWS cost:** the page and library are published with `update.sh site`.

### 8.6 Done alongside

- **Page-word test (§7.13 R8):**
  - match composed strings ("Open " + an id) on their first word only, and only those the test knows are composed;
    a single-word label ("Run", "Ask", "Undo") must exist as a whole string, so renaming it fails the test;
  - a renames test that checks behaviour rather than exact source text;
  - the email allowance narrowed to the placeholder it is for.
- **`#frame` height (§7.13 R5):** the frame fills the window below the header whatever the header's height, so a
  header that wraps on a phone no longer adds a row of scroll. Checked in `test/frame.test.mjs`.
- **Researcher guide:**
  - a short section on the two views: what each shows, and where they help on the route (the report as the daily
    starting point; the explorer from Q2, Q3 and Q7a rows);
  - page words bold-quoted, so the page-word test covers them;
  - the guide's length bound moves from 700 to 760 lines (my call: the guide was at 699; with the section it is 759).
- **README:** the layout table's rows for the new modules.

### 8.7 Checks

- **Node tests (pure code):**
  - addresses: parse and build; an unusable value is dropped with a note, as in Guided;
  - the detail-or-minute rule;
  - rows to series, with breaks at holes, suspect rows and minutes with no recorded time;
  - opportunity spans from Q3 rows;
  - the row links for Q1, Q2, Q3 and Q7a;
  - the headlines from results;
  - the strip's days (14 ending on the day; empty before the first data day);
  - fee-change days and incomplete days;
  - an incomplete day with the switch off (banner, "—" tiles, placeholder bars), and the default day when the latest
    is incomplete.
- **Q3's `end_utc`:**
  - the library's own tests;
  - the browser parity check and `check_engines` on the fixed days;
  - on those days, every opportunity's `end_utc` equals the latest end of its episodes in `episodes`.
- **Explorer reads in DuckDB-WASM under Node** (`tools/wasm`, over the local store), on fixed days 2026-11-24 to
  2026-11-30, for the busiest pair-day and two quiet ones:
  - per minute, the largest gap over the detail rows (suspect rows and incomplete days as Q2's defaults) equals Q2's;
  - the minute-end prices equal the detail row in effect at each minute's end;
  - the trades rows equal the `trades` rows of those two markets;
  - the hole and suspect stretches equal the `covered` false and `suspect` rows.
- **Report numbers:** for three fixed days, every headline and every strip value equals the laptop library's result
  (`research.query`) for the same question and filters.
- **Live** (controller, headless, as in §6.10):
  - Opening the explorer from a Q3 row in Guided:
    - draws the chart;
    - the side panel equals the Q3 row;
    - zooming in switches to detail;
    - a pair-day with a hole shows it hatched.
  - The report for a fixed day equals the laptop's numbers.
  - Tabs, Back and links reproduce views.
  - No page errors.
  - Phone width and dark mode look right (screenshots to Binoy).
- **Existing tests stay green**, and the hardened page-word test fails when "Run" is renamed.

### 8.8 Known limits and risks

- The minute view shows prices at each minute's end; a price that moved and came back within the minute shows only in
  detail (the gap panel still shows the minute's largest gap).
- ECharts is about 1 MB from a CDN, so the first open is slower. jsDelivr also serves DuckDB-WASM, so if it is down
  the whole page is down anyway.
- The explorer is browser-only and limited to 7 days; longer stretches go to Q1 or Q2 in Guided (Athena if needed).
- The layers use Q3's and Q7a's defaults; other settings mean opening the question in Guided.
- Prices and gaps are at our receive times and trades at the venues' times, so a trade can sit a little before or after
  the price move it caused. The legend says which clock each layer uses.

### 8.9 Left to the builder

- File split and names; CSS and colours (from the page's variables, light and dark).
- The detail limit (start at 50,000 rows); the zoom window around a linked row; how many rows each report section
  shows before "Show more".
- How the strip is computed, so long as its check passes.
- Family display names; the tooltip's layout.
- Whether the side panel shows every column of the row, or a chosen set with the rest behind a toggle.

### 8.10 Not in this stage

- Q8 in the report;
- changing Q3's or Q7a's settings inside the explorer;
- two pairs on one chart;
- order-book depth beyond the best level (`books`);
- saving views on the server;
- emailing the report;
- Athena for the explorer.

### 8.11 Results (2026-12-06)

Built in six tasks, each reviewed (plan `docs/superpowers/plans/2026-12-06-pair-explorer-and-report.md`), then a
final whole-branch review (no Critical findings; two Important: the saved zoom could disagree with the chart, and
Q1's trim wasn't said) and one fix wave that fixed both, Binoy's axis decision and the cheap minors; its re-review
found all 13 findings addressed. Published with `update.sh site` and re-checked live. Python 922 tests and Node 530
pass.

**Checks on real data** (2026-11-24 to 2026-11-30):
- Q3 with `end_utc` gives the same 4,625 rows on the laptop and on Athena (`check_engines`); Q2 the same 8,796.
- All 12 library questions give the same rows in DuckDB-WASM as on the laptop (`wasm_parity`).
- The explorer's reads equal the tables and Q2 for the busiest pair-day (KXTAIPEIMAYOR-26NOV28-CWAN on 2026-11-28:
  80,231 rows, 1,440 minutes, 4,816 trades) and two quieter pairs over the 7 days (1,921 and 2,025 rows, 6 holes each):
  every row, `count`, each minute's largest gap in both directions, the prices at each minute's end, the trades and
  the hole and suspect stretches, with Include incomplete days both off and on.

**The live page** (a headless browser, the password read in memory only):
- From a Q3 row in Guided, "Explore ▸" opens the explorer on the opportunity; clicking its shading shows the same Q3
  row with "Open in Guided".
- The busiest pair-day draws one point a minute; zooming to an hour draws every change, and zooming out returns.
- The report's tiles for 2026-11-25, 2026-11-28 and 2026-11-29 and every bar of the 14-day strip for 2026-11-16 to
  2026-11-29 equal the laptop library's results for the same questions and filters; the fee change is marked on
  2026-11-21.
- Tabs, Back and links reproduce views; no page errors; no sideways scroll at phone width; dark mode reads correctly.

**Timings** (Chrome, headless, on Binoy's laptop):

| | Measured | Target (§8.5) |
|---|---|---|
| A typical pair-day, ECharts cached | 1.1 s | under about 3 s |
| A zoom redraw | 0.5 s (in), 0.3 s (out) | under 1 s |
| The busiest pair-day, minute view | 2.8 s | — |
| 7 days of a pair (about 28 MB read) | 6.5 s | — |
| The report, opened again | 6.6–7.4 s | under about 10 s |
| The report, first open in a fresh browser | 17.8 s | under about 10 s (missed; DuckDB-WASM and the first data downloads) |

`DETAIL_ROWS` stays 50,000.

**Not done:** whole pictures of more than one pair, depth beyond the best level, and the items in §8.10.

### 8.12 Rulings made in execution (3.M)

Numbered for this stage, so a reference reads "§8.12 R3". The ledger of the build holds the reviews behind them.

| | Ruling | Cost if wrong |
|---|---|---|
| R1 | `js/explore-data.js` does not import `js/guided.js` (no import cycle); `hashFor` is used by the two views only | None |
| R2 | The explorer's task added only its own tab; the report's task added its tab and the full tab-order test | None |
| R3 | The date-filter rule applies to the reads over `pair_quotes` and `trades`; `pairInfo` reads the small `pairs` table over every day | None |
| R4 | A view covers at most 7 days counting both ends (To − From ≤ 6 days); Q1's trim keeps its last 7 days the same way | One day of range |
| R5 | The page-word renames test renames a label in every page file, since "Run" is a whole literal in two | None |
| R6 | Q3's `end_utc` is the latest end of any episode, not the end of the episode that starts last (they differ by up to 1 s for sub-second flickers); `end_reason` still comes from the last-starting episode | None |
| R7 | An 8-day range in an address is dropped with a notice; the controls show "Choose fewer days" | None |
| R8 | Every explorer read over `pair_quotes` and `trades` follows Include incomplete days, so the whole view leaves an incomplete day out | None |
| R9 | The DuckDB-WASM checks share one module (`tools/wasm/wasm_store.mjs`) rather than a copy | None |
| R10 | Q3's "Explore ▸" opens in the opportunity's direction | None |
| R11 | `research/page_check.py` reads only columns with a header, so the Explore column doesn't break the live row comparison | None |
| R12 | Guided's row links use the filters the result was run with, not the form as edited since | None |
| R13 | Q1's trim is said in the status line, the address carrying `asked=` (implemented as §8.4 says, not ruled away) | One address part |
| R14 | The gap panel keeps a −20¢ floor with a "below −20¢ not shown" cue; the zero line is its own series | A clipped gap's depth is read from the readout |
| R15 | On phones and touch screens (`(pointer: coarse)` too) only the zoom strip zooms, so swipes scroll the page | Tablets zoom with the strip only |
| R16 | The report runs Q9 over the days it needs, not every day | None |
| R17 | A failed ECharts load is retried on the next Draw; a browser that keeps the failed import needs a reload | A reload after a CDN outage |
| R18 | A zoom made after changing the days but before Draw is clamped by the next Draw, not at once | A link copied in between carries an out-of-range window (dropped with a notice) |
| R19 | Three race glitches found by the fix wave's re-review are follow-ups, each a line: a zoom window that a day change cleared while a Draw was on its way comes back when it lands; a zoom made within 250 ms of a Draw landing draws a window's detail into the new chart with a status naming that window; a Draw that ends in a message ("Choose fewer days", no rows) leaves an out-of-range window in the address | A confusing status or address in a rare race, until the next zoom or Draw |
| R20 | Deferred, can wait (final review triage): the structure of `mountExplorer`; small duplications; a test tying the explorer's table list to the question headers; `utcMs` rollover; Q3 and Q7a filled twice; colours read at render; crowded opportunity numbers; the zoom strip's title at phone width; the strip key's swatch colour; a few test gaps | Polish later |
