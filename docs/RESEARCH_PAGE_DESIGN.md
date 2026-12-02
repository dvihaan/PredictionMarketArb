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

| Stage | What |
|---|---|
| 3.F | Research tables: `pair_quotes`, `pairs`, `daily_quality` (this document, §3) |
| 3.G | Nightly publishing on transient machines: processing and analyses off the recorder, results tables, Glue, backfill (§4) |
| 3.H | Query library: the research questions as explained SQL, both engines where possible |
| 3.I | Research page: guided mode and SQL mode |
| 3.J | SQL-mode guidance |
| 3.K | Plain-English assistant |
| 3.L | Researcher guide |
| 3.M | Pair explorer and daily report page |
| 3.N | Move the old analyzer scripts to `deprecated/` |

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

