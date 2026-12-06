# Handoff notes for Vihaan

Vihaan, these notes are for you. Around 2026-11-15 Binoy started redesigning your project on the `arch-redesign`
branch. This is what happened since: what stayed yours, what changed and why, what we learned, what changes for you,
and what is waiting on you. The details are in other documents, and these notes link to them.

**Contents:** [1. In one paragraph](#1-in-one-paragraph) · [2. What stayed yours](#2-what-stayed-yours) ·
[3. What changed and why](#3-what-changed-and-why) · [4. What we learned on the way](#4-what-we-learned-on-the-way) ·
[5. What changes for you day to day](#5-what-changes-for-you-day-to-day) ·
[6. What's waiting on you](#6-whats-waiting-on-you) · [7. Where to read more](#7-where-to-read-more)

## 1. In one paragraph

You built a recorder that polled both venues' order books every 5 seconds into SQLite on your laptop. You built
analyzers that turned the recording into after-fee, depth-aware episodes and maker fills. And you matched the 57
pairs they run on by hand and checked their rules. That core is still yours: `edge.py` and `maker.py` are unchanged,
your pairs and rule checks are kept, and the new code reproduces your analyzers' results exactly. What changed is
everything around that core. A small AWS server now streams every book change around the clock. The data is kept as
files in Amazon S3 and queried with SQL. Job machines build and publish the analyses every night. The analyses now
count the costs and delays a real trader would face. And a password-protected research page lets you ask the research
questions without running a script.

## 2. What stayed yours

- **`edge.py` and `maker.py` are unchanged**, byte for byte. They moved to `analysis/` with `git mv`, so their history
  follows. Everything new is built on them: the episodes, the research tables, the new maker model and the capital
  math all call your functions (`walk()`, `taker_fee()`, `buy()` and others). Your tests, `tests/test_edge.py` and
  `tests/test_maker.py`, still pass.
- **The 57 pairs and your rule checks are kept** in `watchlist.json`: 31 `read-close` and 26 `template-read`. Your
  rule status now decides what counts. Only `read-close` pairs can be "actionable" (section 3), and the maker results
  lead with `read-close` pairs. When your fee rates were checked against the venues' own market records, all 114
  matched at the time of the check.
- **Your analyzers were reproduced exactly.** On your SQLite recording, the new taker code gives 157 of 157 episodes,
  identical in all 17 original columns and in the same order. Your maker simulation, run by the new code, gives 39 of
  39 fills, row for row. Both are permanent tests: `tests/test_episodes.py` and `tests/test_maker_baseline.py`. Your
  recording itself was copied into the new tables and reconciled row for row, so those hours are not lost.
- **Your original scripts live in `deprecated/`, for reading.** Two of them, `analyze_stream.py` and
  `analyze_maker.py`, are still run by the tests above as the reference the new code must match. Each file's header
  names what replaced it, and [`deprecated/README.md`](../deprecated/README.md) lists them all.
- **Your maker simulation runs unchanged as a baseline**, every night, on the new data. On the research page (the
  password-protected site for querying the results, section 3) it is question Q7c, "Baseline models", with your
  `queue` and `through` fill models. One artifact to know: on the live feed, "hedge
  at the next book recorded" happens milliseconds after a fill, not about 5 s later as with polling, so the baseline
  hedges faster than a real trader could. The new maker model uses an explicit hedge delay instead.

## 3. What changed and why

The notes below the table explain its terms.

| | Before | Now | Why |
|---|---|---|---|
| Recording | `record.py` polled REST every 5 s on your laptop; sleep and Windows Update left 51.5 h of gaps in a 61.7 h span | WebSocket feeds from both venues, on a small AWS machine that runs nothing else (`recorder/`) | A 5 s poll misses the changes in between, and a server doesn't sleep |
| Storage | SQLite | Raw files in S3, turned each night into clean Parquet tables | Everything can be reprocessed; storage is cheap; SQL works from a browser, a laptop or Athena |
| Trades | A poll that re-read the last 60 s | For Polymarket, a poll that re-reads the last 60 min, plus a nightly re-fetch of the previous day | Polymarket publishes trades minutes late: with your 60 s look-back, the new recorder's poll missed about two thirds of them |
| Processing | Scripts you ran by hand | Job machines that delete themselves when done: nightly, building and publishing the results; every 3 hours, rebuilding today's clean tables only | Results are ready each morning, and processing can never cause a gap in the recording |
| Taker analysis | Episodes at their peak, fees from the pairs file (`watchlist.json`) | Seven additions: daily published fees, T-bill hurdle, carry, capital per venue, "actionable", reaction-time delays, rule status | To test whether a real trader could capture a gap, and whether it is worth the money it ties up |
| Maker analysis | Your `QuoteSim` | Your `QuoteSim` as a baseline, plus a new model: queue position, cancel models, hedge latency, markouts, caps; no rebates or rewards | The polling-era workarounds don't fit a live feed; the new model times fills and hedges explicitly |
| Getting answers | Running the analyzers, reading CSVs | The research page: Guided mode, SQL mode and a plain-English assistant | Anyone with the password can ask, with no AWS access and no scripts |
| Status email | `digest.py`'s daily digest, sent via AgentMail | Alarms by email from CloudWatch, Amazon's monitoring service | The digest read the laptop's SQLite file, which is no longer written; alarms email when something breaks |

**Recording.** A WebSocket is a connection the venue keeps open and pushes every change down, so the recorder sees
each book change within milliseconds instead of one view every 5 s. Kalshi's feed needs an API key, even for public
data (section 6). The recorder rebuilds every book to 25 levels, as yours did, and stores both venues' server times
next to its own receive time. For Polymarket it follows the YES tokens only, because the NO book is an exact mirror,
and it checks each book against REST every 30 s (section 4). It runs on a t4g.micro in us-east-2 (Ohio), next to
Kalshi's servers.

**Storage.** S3 is Amazon's file storage. The recorder uploads every message, with its receive time, in 5-minute
files that are kept forever. Each night a job turns them into Parquet, a compressed column format that DuckDB (a SQL
engine that runs inside a program or a web browser) and Athena (Amazon's SQL service over files in S3) read
directly. The clean tables are `books` (one row per book change, in your format), `trades` and `coverage` (when the
recorder was blind). Your 86 MB SQLite file became 5.5 MB of Parquet.

**Processing.** The nightly job starts at 00:30 UTC. It re-fetches yesterday's Polymarket trades, builds the clean
tables, and saves a daily snapshot of the pairs, the market rules, the fees and the 3-month T-bill yield. Then it runs
the analyses side by side and publishes six results tables: `pair_quotes` (the gap after fees at every moment),
`episodes`, the two maker tables, `pairs` and `daily_quality`. The refresh every 3 hours rebuilds only today's clean
tables. Each day stands alone: an episode open at midnight ends there and continues the next day, marked `continues`.

**Taker analysis.** Most of these came from a review of your taker assumptions ([`TAKER_REVIEW.md`](TAKER_REVIEW.md));
the T-bill hurdle and the delays came with the port, and the daily fees after the fee change (section 4).

- *Fees from each day's published rates:* each pair's taker rates come from the venues' own market records for that
  day. The pairs file's rate is used only where a venue publishes none.
- *T-bill hurdle:* the 3-month US Treasury bill yield, fetched daily, is the return to beat. It is the risk-free
  alternative for money tied up until a market resolves.
- *Carry:* the interest the venues pay on money held with them. Kalshi pays an APY on cash and open positions (3.50%
  when checked, kept in `analysis/carry_rates.json`). Polymarket pays holding rewards on a few long-dated markets (none
  of ours when checked). The return that faces the hurdle is arbitrage plus carry, which can flip the verdict for
  long-dated pairs.
- *Capital per venue:* each leg is funded separately (dollars at Kalshi, USDC at Polymarket), so capital is shown per
  venue. Profit is also given at fixed budgets of $1k, $10k and $50k.
- *Actionable:* at its start, a `read-close` pair, at least $1 profit within a $1,000 budget, a total return above the
  T-bill, and still profitable 1 s later. Headline numbers are taken at the start of an episode, not at its peak.
- *Reaction-time delays:* profit and size if you acted 50 ms, 250 ms, 1 s or 5 s after an episode started, from the
  books as they stood then.
- *Rule status:* every summary is split by `read-close` and `template-read`, and template-read pairs are never
  actionable until their rules are read.

Summaries count **opportunities**: episodes of one pair and direction that only a short recorder gap or midnight split
apart, or that started in the same second, count as one.

**Maker analysis.** The new model (`analysis/maker_live.py`; Q7a and Q7b on the page) keeps your quoting policy: join
the best bid when the hedged edge clears your annualized minimum (`--min-ann`, by default 10% a year on the capital
until resolution, not the T-bill). It changes how fills and hedges happen:

- *Queue position:* a new order joins the back of the queue at its price, and trades at that price use up the queue
  ahead of it first.
- *Cancel models:* a size drop that no trade explains is a cancellation. It is either all behind us (`pessimistic`)
  or split in proportion (`pro-rata`); both are reported.
- *Hedge latency:* one round trip (250 ms, 1 s or 5 s) for placing, cancelling and hedging. A cancel lands late, so a
  stale quote can still be hit. This replaces your 10 s minimum rest. A partial fill keeps its place in the queue
  (yours re-queued).
- *Markouts:* the resting venue's mid price 1, 10 and 60 s after a fill, against our price. A fall means the price
  moved against us.
- *Caps:* at most $1,000 of capital per pair and $10,000 in total, committed until resolution; the limits restart
  each day.
- *No rebates or liquidity rewards:* Polymarket pays makers both; leaving them out keeps the results on the cautious
  side.

**Research page.** In Guided mode you pick one of ten research questions (twelve queries, since Q7 has three), set its
filters and read a table; the SQL it runs is shown beside the filters. In SQL mode you write your own SQL, with a panel
of tables and checks as you type. The assistant takes a question in plain English and writes SQL and an explanation.
It is Claude, on Amazon Bedrock, capped at $50 a month for everyone together, and nothing runs until you press Run.
Queries run in your browser (DuckDB) or on Athena. The [researcher guide](RESEARCH_GUIDE.md) ("the guide" below)
explains how to do the research with the page.

**Alarms.** Nine CloudWatch alarms watch the recorder, both feeds, the uploads and the nightly jobs. They email the
two addresses Binoy set at deploy time; ask him to make sure one of them is yours.

## 4. What we learned on the way

- **Polymarket's live book can be wrong for seconds, with no fault on our side.** In the first live run, 2 of 57
  books went wrong within about two minutes: one level off by exactly 60 or 20 contracts. Polymarket's own REST book
  and a fresh snapshot both left out the change behind it for over 25 s, and nothing ever reversed it. Polymarket's
  feed has no sequence numbers (Kalshi's has), so a wrong book can't be seen from the feed itself. That is why the
  recorder checks every Polymarket book against REST every 30 s. On a mismatch it applies the REST book and marks the
  time since the last matching check as **suspect**, level by level. An episode or fill is marked `uncertain` only if
  it used a suspect level, and those are rarely at the best price.
- **Polymarket's trades arrive late.** Its trade history publishes trades minutes after they happen, seemingly in
  batches about every 5 minutes; in one probe only 22% appeared within 60 s. You expected some lateness, which is why
  your poll re-read the last minute. Polymarket is later than that: the new recorder's poll, still using your 60 s
  look-back, missed about two thirds of Polymarket's trades. Your laptop recording probably lost a similar share, but
  no one measured it. Kalshi's trades were complete. The fix is the longer look-back and the nightly re-fetch
  (section 3). One limit remains: Polymarket's history gives one price per taker order (its average), and its NO-side
  trades carry no receive time, so simulated fills with the bid resting on Polymarket lean low.
- **Polymarket changed its taker fee rates on every pair on 2026-11-21:** 29 pairs from 0.05 to 0.01, 3 from 0.04 to
  0.01, and 25 from 0.04 to 0.05. At a 50¢ price (the fee is rate × p × (1 − p)) that cuts the fee by 0.75¢ to 1¢ on
  32 pairs and raises it by 0.25¢ on 25, against typical gaps of about 1¢. The analyses took fees from the pairs
  file, so the change went unnoticed until the fee check was run on the daily snapshots. They now use each day's
  published rates, and the nightly log says how many differ from the pairs file. Days before and after the change are
  not directly comparable.
- **The results so far**, since the fee change, with the questions' other filters at their defaults (the exact
  figures and their dates are in the guide's
  [section 5](RESEARCH_GUIDE.md#5-what-we-know-so-far-and-sharing-a-finding)):
  - 54 of the 55 pairs with counted time had some time with a positive gap after fees; for the median pair it was 12%
    of its counted time.
  - In about 4% of the time with a positive gap, one venue's price was more than a minute old while the other's was
    fresh (Q5's measure of stale quotes).
  - Under half of the opportunities (44%) were still profitable 1 s after they appeared, and fewer than 1 in 100 was
    actionable.
  - In the simulation, across all pairs (template-read included) at the page's default settings, the maker model
    made money with its bids resting on Kalshi and lost a little with them resting on Polymarket. One pair,
    KXTIME-26-ZOH with bids resting on Kalshi, made a little over a quarter of the total.

  These are early measurements, not a verdict. Whether claim 1 (gaps exist) and claim 2 (they can be traded) hold is
  for you to decide, with more data and the checks in the guide's
  [section 4](RESEARCH_GUIDE.md#4-reading-results-honestly).

## 5. What changes for you day to day

- **You don't need to run the recorder on your laptop any more.** The server records around the clock, and
  `deprecated/record.py` is kept for reading only.

> **Remove your scheduled task.** `predictionmarketarb-daily-update` runs `python digest.py`. `digest.py` is in
> `deprecated/` now, so once you pull, the task fails every time it runs. Remove it; the alarm emails replace it
> (section 3: ask Binoy to make sure they reach you).

- **Getting in.** Binoy gives you the page's address and password; they are not written in this public repository.
  How to do research with the page is in the [researcher guide](RESEARCH_GUIDE.md): start with its
  [section 2](RESEARCH_GUIDE.md#2-before-you-start), then follow [the route](RESEARCH_GUIDE.md#3-the-route).
- **Querying from your laptop.** The same tables come to your laptop as DuckDB views, with a local cache; the README's
  [Querying from a laptop](../README.md#querying-from-a-laptop) shows how. Skip its `out` and `aws` lines, which need
  AWS access, and set `PMA_URL` and `PMA_PASSWORD` yourself to the address and password Binoy gives you. Its commands
  are for macOS and Linux. On Windows, set the variables in PowerShell with `$env:PMA_URL = "<address>"` (or
  `set PMA_URL=<address>` in Command Prompt), and use `.venv\Scripts\python` where it says `.venv/bin/python`. These
  Windows forms are untested.
- **The folders.** `recorder/` is the live recorder and the processing code. `analysis/` holds your `edge.py` and
  `maker.py` and the ported analyses (`python -m analysis.run` rebuilds them on a laptop). `jobs/` is what the job
  machines run. `research/` holds the query library, one `.sql` file per question. `infra/` holds the AWS stack, the
  scripts and the research page. `tools/` has utilities such as `query.py`. `tests/` has all the tests, `deprecated/`
  your originals, and `data/` your SQLite recording. The README's [layout table](../README.md#repository-layout) has
  more.
- **Running the tests.** Set up the virtual environment as in the README's
  [Setup and deploy](../README.md#setup-and-deploy), then run:

  ```bash
  .venv/bin/python -m unittest discover -s tests
  ```

  On Windows use `.venv\Scripts\python` (and `.venv\Scripts\pip` in the setup) instead; none of these commands has
  been tested on Windows. Your tests are in `tests/` with the rest.
- **Branches.** Finished stages are merged into `main`; the redesign work happens on `arch-redesign`.

## 6. What's waiting on you

- **[Open question 2](../TASKS.md#open-questions): your view on scope and method.** Should we add Polymarket US later?
  It is Polymarket's US venue; the international one we record is not tradable from the US. Sports later? And do you
  agree with the methodology additions: the capital-cost hurdle (the T-bill comparison) and rule basis risk (the risk
  that the two venues resolve the "same" event differently, which is why rule status now gates "actionable")?
- **Reading the rules of the 26 template-read pairs: the highest-value open item.** They are the 18 Oscars pairs and
  the 8 Taiwan mayors pairs, whose rules were read on one pair of the family and assumed for the rest. They are never
  actionable, and many opportunities are excluded only because their pair is template-read. The running system reads
  its own copy of the pairs file, so after you update `watchlist.json`, Binoy replaces that copy (README,
  [What it is](../README.md#what-it-is)).
- **Stage 4, pair discovery.** A planned agent will compare the two venues, propose new pairs and spot pairs to drop.
  The first design question is how free it should be: may it add or drop pairs on its own, or only propose them for
  someone to approve? Your rule check is what makes a pair a real hedge, so this is your call as much as Binoy's.
- **The Windows steps of [`KALSHI_API_KEY.md`](KALSHI_API_KEY.md)** still need confirming on a Windows machine, such
  as your laptop.
- **[Same-second opportunity ids](../TASKS.md#open-questions) (open question 5).** An opportunity's id is its pair,
  direction and start time to the second. So separate episodes that start in the same second count as one
  opportunity, and one second apart they count as two. A cleaner rule needs millisecond start times and a chosen
  window. Binoy kept it as is for now; you both decide.
- **[The old SQLite file in git](../TASKS.md#open-questions) (open question 1).** `data/books.sqlite` (86 MB) and its
  `-wal` and `-shm` files are committed. GitHub warns about files over 50 MB and blocks files over 100 MB. The proposal
  is to stop tracking `data/`; purging it from git's history is a destructive rewrite, for you and Binoy to decide. The
  two reproduction tests read that file and skip without it, so keep a copy where they can find it.
- **The Kalshi API key is Binoy's for now** and can move to your account, as the key guide's
  [rotation section](KALSHI_API_KEY.md#rotating-or-revoking-a-key) describes. You need a verified Kalshi account first
  (18 or older, with identity verification). Then you create your own read-only key with its Steps 1 and 2 (on your
  laptop, which also tests the Windows steps). Storing it on AWS (Step 3) needs AWS access, which you don't have, and
  the key guide says never to share a private key with another person. So work out with Binoy how to store it
  without sending him the private key; then his key is deleted.

## 7. Where to read more

- [The researcher guide](RESEARCH_GUIDE.md): how to do the research with the page, the questions and how to read them.
- [The README](../README.md): the system, the folders, querying, deploying, operations and the tests.
- [TASKS.md](../TASKS.md): the tracker, with every stage, the decisions log (who decided what, and when) and the open
  questions.
- The design documents: [the first plan](ARCHITECTURE_PLAN.md), with the analysis of your original project;
  [the analysis design](STAGE3_DESIGN.md); and [the research page design](RESEARCH_PAGE_DESIGN.md) (tables, nightly
  jobs, query library, page and assistant).
- [The taker review](TAKER_REVIEW.md): each of your taker assumptions, why it matters, and what was adopted.
- [`deprecated/README.md`](../deprecated/README.md): your original files and what replaced each one.
