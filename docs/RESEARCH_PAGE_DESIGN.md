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
| 3.G | Nightly publishing on EC2: results tables, Glue, backfill, server memory check |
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

Output layout (laptop: under `--out`; nightly, 3.G: under `curated/results/`):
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

