# Researcher guide

How to do the research with the research page: why the project exists, what it tests, and a route through the page,
one step of evidence at a time. It is written for a researcher who knows the project's aim but not the page. The route
needs no SQL (the language databases are queried in). The examples were run for this guide on 2026-12-04; your numbers
will differ for other dates.

**Contents:** [1. The research in one page](#1-the-research-in-one-page) · [2. Before you start](#2-before-you-start) ·
[3. The route](#3-the-route) · [4. Reading results honestly](#4-reading-results-honestly) ·
[5. What we know so far, and sharing a finding](#5-what-we-know-so-far-and-sharing-a-finding) ·
[6. Reference](#6-reference)

## 1. The research in one page

**Why we started.** Kalshi and Polymarket, two prediction-market venues, often list the same event: the same election,
the same Oscar, the same Time Person of the Year. Each sells YES and NO contracts that pay $1 if they turn out right.
Vihaan noticed that the two venues don't always agree. If YES on one venue plus NO on the other costs less than $1
after fees, buying both locks in a profit, because exactly one of them pays $1. He built the first recorder and the
first analysis (his edge math and maker simulation, `analysis/edge.py` and `analysis/maker.py`, are kept unchanged). Is
that profit real, or does it only look real?

**What others found.** Three published studies of these two venues were read for the project's plan on 2026-11-15: Ng,
Peng, Tao and Zhou, "Price Discovery and Trading in Modern Prediction Markets" (SSRN); "Semantic Non-Fungibility and
Violations of the Law of One Price" (arXiv); and PredictMarketCap's arbitrage study (links in the plan's
[sources](ARCHITECTURE_PLAN.md#appendix-b--sources)). They find such gaps, but most close within seconds to minutes;
they are small (a median of about 0.8¢ against about 3¢ needed to break even after Polymarket's fees); and gaps that
never close usually come from the two venues' rules differing, not from mispricing. Those numbers were measured before
Polymarket changed its fees on 2026-11-21. So "a gap exists" is not enough: the question is whether a real trader could
capture it.

**What we test.** The page states the hypothesis as two claims, and each question's card says which one it tests:

- **Claim 1, gaps exist:** buying YES on one venue and NO on the other sometimes costs less than $1 after fees.
- **Claim 2, they can be traded:** a real trader could buy at those prices in useful size, with time to react, at a
  return that beats 3-month US Treasury bills (**T-bills**, the risk-free alternative) over the time the money is tied
  up, which is until the market resolves (settles and pays out).

There are two ways to trade a gap, so two routes to claim 2. A **taker** buys both sides at once from the posted
offers. A **maker** rests a bid on one venue and, when someone sells into it, buys the other side on the other venue as
a taker (the **hedge**). Along the route you also test two explanations of why gaps appear: one venue's price going
**stale** (not updated) while the other moves, and the two venues' resolution rules differing, so that the two
contracts are not quite the same bet.

**What we record, and why.** A recorder on a small server keeps, around the clock:

- every change of both venues' **order books** (the lists of bids to buy and offers to sell), because gaps live for
  seconds; Vihaan's first recorder ran on a laptop that slept and lost 51 of 62 hours, so recording moved to a server;
- 25 price levels deep on each side, because the size you could buy before the price walks away matters as much as
  the best price (the **depth**);
- every trade, because a maker's bid fills only when someone trades into it;
- when the recorder was blind (disconnects, restarts, repairs), because otherwise a hole in the data looks like a gap;
- 57 pairs matched by hand, each one Kalshi market and one Polymarket market, with their rules read on both venues
  (for 26, only on one pair of their family): rule differences decide which pairs we trust;
- each day's fees, expected resolution dates and the 3-month T-bill yield, because capital tied up until resolution
  has a cost.

**From records to evidence.** Each night a job turns the records into research tables: `pair_quotes` (the gap at
every moment), `episodes` (each run of profitable time, priced through both books' depth), the maker fills (simulated
resting bids and their hedges), `daily_quality` and `pairs`. Ten questions, Q1 to Q10, read them (Q7 has three parts,
so the page lists twelve). Each tests a link in a chain:

```
A gap appears ──► Is it real? ──────────► Can you trade it? ──► Is it worth it? ───► Or be patient?
Q1, Q2 (claim 1)  Q5, Q6, Q9 (staleness)  Q3, Q4 (claim 2)      Q3 actionable,       Q7a–c (maker)
                  Q10 (rule differences)                        vs T-bill (claim 2)
                                 Q8: is there real trading behind these prices?
```

**How it answers the big question.** If gaps appear but mostly against stale quotes or in holes in the data, they are
artifacts. If they are real but vanish before a realistic reaction time, or are too thin to buy in size, a taker can't
use them. Those that survive, pass the rules check and beat T-bills are the evidence for claim 2. If takers lose, a
maker may still win by being the price others react to. Last, ask whether the result is carried by one or two pairs or
topics: a result carried by one pair is a story about that pair, not about the market.

**What we know so far** is in [section 5](#5-what-we-know-so-far-and-sharing-a-finding), with its dates. It is a
measurement, not a verdict: the conclusions are yours to draw, after weeks of data.

**Limits.** This is research only: Polymarket's international venue, the one recorded, is not tradable from the US. The
fills are simulated, not real orders. For 26 of the 57 pairs, the rules were read on one pair of their family and
assumed for the rest. The data has holes, and they are marked rather than guessed.

**What comes next.** More weeks of data; the starter projects of [step 10](#step-10-starter-projects); finding new
pairs automatically, a planned stage of the project.

## 2. Before you start

**Getting in.** The page's address and password come from whoever runs the system; they are not written here.
**"Sign out"** is at the top right.

**The page in one paragraph.** The header has four tabs, **"Guided"**, **"Pair explorer"**, **"Daily report"** and
**"SQL"**, and a line that starts **"Data from"**: the first and last day with results. In Guided mode you pick one of
the library's questions from the list on the left, set its filters, press **"Run"** and read a table. The whole route
below works in Guided mode; the two views, which draw what the questions count, are [described after step
10](#the-pair-explorer-and-the-daily-report). In SQL mode you write or change SQL yourself, with a panel of tables and
checks, or ask an assistant in plain English ([step 9](#step-9-going-beyond-the-library)).

**How this guide writes the page.** Words in bold quotes are the page's own, as its files spell them:
**"Open in SQL mode"**; on screen, a few show in capitals (the list's group names, the card's labels, the tables
panel's headings). A filter's name is in italics, as its question labels it (*Rule status*). A value you pick or type,
and a column of a result, are in code (`read-close`, `positive_pct`). A term in plain bold, such as **taker**, is
defined where it first appears. A question is named as the list shows it: Q1 Gap overview, Q7b Maker results.

**Conventions every answer uses.**

- **UTC.** Every time and date is UTC; a day runs from 00:00 to 24:00 UTC.
- **Cents and dollars.** Gaps and edges are in cents per contract (¢); profits and capital are in dollars.
- **YES terms.** Prices are those of the YES contract, from 0 to 1 dollar; a trade on the NO side is shown as the
  mirror YES trade. A **direction** names what you buy: `P_YES+K_NO` is YES on Polymarket and NO on Kalshi, `P_NO+K_YES`
  the reverse.
- **The gap after fees.** $1 minus the two best offers (the lowest prices anyone is selling at) minus both venues'
  taker fees, per contract, in cents: what buying one YES and one NO at the best prices would lock in. **Positive**
  means above zero, or above the minimum you set. It is for the best prices only; how much you could buy there is a
  separate column, and Q3 walks the full books.
- **A pair** is one Kalshi market matched to one Polymarket market by hand. Pairs come in **families**, topics such as
  `oscars` or `time_poy`.
- **Rule status.** `read-close`: the resolution rules were read on this pair (or a same-event sibling) and judged close
  to equivalent. `template-read`: they were read on one pair of the family and assumed alike for the rest, so the hedge
  may not hold. Neither mark clears a pair for trading.
- **Suspect rows.** A book row whose best level may be wrong: on Kalshi after a missed message, on Polymarket between
  a check that matched and one that found a mismatch. Q1, Q2, Q5 and Q8 leave them out unless you set *Include suspect
  rows* to `yes`; Q6 always does. Q3, Q4 and Q7 are built from the books as recorded and keep them: `episodes` marks a
  walk that used a suspect level `uncertain` (or `uncertain_any`), `maker_fills_live` marks such a fill `uncertain`
  (Q7a shows it), and Q7c's fills carry no mark.
- **Coverage holes and incomplete days.** Time when the recorder was not covering a market is left out, never counted
  as "no gap". A day whose results were built from incomplete inputs is **incomplete**; Q1 to Q8 leave such days out
  unless you set *Include incomplete days* to `yes`, Q9 shows them, and Q10 (the list of pairs) has no such filter.
- **The data range.** Results start on 2026-11-16; the **"Data from"** line shows the range you can query.
- **Fees.** Every analysis uses each day's published taker fee rates. Polymarket changed all of its rates from
  2026-11-21 (29 pairs 0.05 → 0.01, 3 pairs 0.04 → 0.01, 25 pairs 0.04 → 0.05), so days before and after are not
  directly comparable. The days from 2026-11-21 on were rebuilt with the new rates on 2026-12-02.

**Where the numbers come from.** The questions read the research tables, which a job builds each night, from 00:30 UTC,
for the day before: a day appears the morning after (UTC). A refresh every 3 hours rebuilds only today's clean tables
so far (`books`, `trades`, `coverage`) and runs no analyses. So today has no gaps, opportunities or fills yet, and the
date filters stop at the last day with results. To look at today so far, write SQL on those three tables and run it on
**"Athena"**, Amazon's query service (step 4), with today's date (step 9); its numbers change as the day fills in, and
Q9's counts for it come only with the nightly job.

**Keeping and sharing a result.** The address in your browser holds the question and its filters, so it reproduces a
result: copy it to come back later or to share. A table downloads as **"CSV"** or **"Excel"**.

**The page's own help.** Every question carries its own explanation, and the page shows it in three places. Rest the
pointer on a question in the list: a card shows **"What it asks"**, **"Why it matters"**, the claim it tests (such as
"Tests claim 2: they can be traded"), **"One row is"**, its **"Filters"** and the first of its **"Caveats"**.
**"Pin details"** keeps all of it in a side panel, which follows the question you point at; on a touch screen, press
the **"ⓘ"** beside a question. **"All questions"**, at the top of the list, shows every card on one page with a search.
Read a question's card before you first run it: this guide teaches how to read results, the card says exactly what was
counted.

## 3. The route

Ten steps, from "which data can we trust" to "could a trader use any of it", then beyond the library. Each step gives
the research question, the claim it tests, what to open and with which filters, what to look at, how to read it (what
would support or weaken the claim), a "try it", and where to go next. Page features are explained where the route
first needs them.

**The try-it week.** Every "try it" uses 2026-11-24 to 2026-11-30: seven days, all complete on both venues, after the
fee change. Set *From* to `2026-11-24` and *To* to `2026-11-30`, and leave every other filter at its default unless
the step says otherwise (**"Reset"** puts every filter back to its default, the dates too). Your numbers will differ
for other dates, and can move slightly if past days are rebuilt.

### Step 1. Which pairs, and which can we trust?

**Question.** What is each pair, what do its rules say, and do we trust the hedge? **Tests:** no claim. It gives the
names every filter uses and shows rule differences, one explanation of gaps.

**Open.** In the list on the left, under **"Activity and data"**, click Q10 Pairs. This is Guided mode: the question
at the top, with **"Why it matters"** and **"Caveats"** to open and what one row is; its filters on the left; on the
right the **"SQL that will run"**, with the values you set highlighted, changing as you change them; **"Run"** under
the filters; the results below.

**Look at.** `rule_status` and `rule_note` (what was read, and any known difference between the venues), `family`,
`est_resolution` (the expected resolution date, typed by hand; returns are **annualized** to it, turned into a rate per
year), and `poly_fee_rate`. `still_recorded` only means the pair is still in the pairs file: whether its market had
any recorded time is Q1's `hours_covered` (step 3).

**Read it.** A `template-read` pair's hedge rests on an assumption, and a note such as "Check tie clause before
trading" names a known risk. A gap that never closes on a pair whose note flags a difference is more likely a rule
difference than a mispricing. Keep this list open in a second tab: later steps send you back to it.

**Sorting.** Click a column's header to sort by it (▲, ascending), again for descending (▼), and a third time for the
question's own order. If you change a filter after a run, the table dims and the page says
**"The filters changed since this result: Run again to update it."**

**Try it.** The week's dates, then **"Run"**: 57 rows, by family; the first is KXAKSENATE-26NOV03-MPEL
(`alaska_statewide`, `read-close`). Set *Rule status* to `template-read` and **"Run"** again: 26 rows, the 18
`oscars` pairs and the 8 `taiwan_mayors` pairs. Your numbers will differ for other dates.

**Next.** Before reading any gap, check which days the data can be trusted on.

### Step 2. Which days can we trust?

**Question.** Was the recorder up, and were the day's results built from complete inputs? **Tests:** no claim. It
decides which days and pairs to trust before you draw conclusions.

**Open.** Q9 Data quality (under **"Activity and data"**). *From* and *To* are date filters: every question has them,
and they default to the last seven days with results (Q2: the latest day only). A date outside the data range is
refused, with a message under the filters.

**Look at.** `complete` and `incomplete_reason`; `feed_up_hours` (24 minus the holes); `disconnects` and `restarts`;
`suspect_pct` (the share of the day's book changes marked suspect) and `suspect_top_pct` (those whose best level is
marked); `repairs` (books rebuilt after a mismatch or a missed message); `trades` and `untimed_pct` (trades with no
receive time: on Polymarket, mostly its NO-side trades, which reach us only from its trade history).

**Read it.** Choose ranges of complete days. Q9 is the only question that shows incomplete days; Q1 to Q8 leave them
out unless asked, so a range with an incomplete day quietly has fewer days in it. A day with fewer feed
hours, many disconnects or a high suspect share is a day whose gaps deserve doubt.

**Try it.** The week: 14 rows, one per day and venue. `complete` is `true` on every row and `feed_up_hours` is 24.00.
Polymarket's `suspect_pct` is highest on 2026-11-28 (4.4), which was also the busiest day: 9,077 trades on Kalshi and
8,434 on Polymarket. Polymarket's `untimed_pct` runs from 30.8 to 41.1. Your numbers will differ for other dates.

**Next.** With trusted days chosen, look for gaps.

### Step 3. Do gaps exist after fees?

**Question.** How often, on which pairs, and how large is the gap after fees? **Tests:** claim 1, gaps exist.

**Open.** Q1 Gap overview (under **"Taker gaps"**), then Q2 Gap by minute for one pair.

**Look at (Q1).** `hours_covered` (counted time: both books current, suspect rows left out), `positive_pct` (the share
of it with a positive gap), `tradable_pct` (positive and big enough to buy: Kalshi's fee rounded up per order,
Polymarket's minimum order met), `max_gap_c`, `typical_size` (contracts at the best prices while the gap was positive)
and `suspect_pct`. The rows come sorted by `positive_pct`, largest first.

**Read it.** Gaps on many pairs, for a real share of the time, at sizes worth buying, support claim 1. Gaps confined to
`template-read` pairs, to suspect time, or to sizes of a few contracts weaken it. A gap that is positive almost all the
time is suspicious in its own way: a true mispricing would be traded away, so look for a reason, such as a rule
difference (Q10's note) or a return too small for capital tied up until 2027 (step 6). `max_gap_c` is one moment and
says little alone.

**Try it (Q1).** The week: 57 rows. The first is KXFRENCHPRES-27-EPHI: `positive_pct` 99.2, `tradable_pct` 98.5,
`max_gap_c` 3.03, `typical_size` 319. 48 of the 57 rows have a `positive_pct` above 0. Two pairs,
KXAKSENATE-26NOV03-MPEL and KXGOVAK-26-JKRE, show `hours_covered` 0.00: nothing of them was counted that week, so their
shares are empty. Your numbers will differ for other dates.

**Choosing a pair (Q2).** Q2 needs a pair, and its dates default to the latest day only. Until you choose a pair, the
SQL shows **"‹choose a pair›"** where the pair goes, the message under the filters ends in **"a value is required"**,
and **"Run"** stays off. Choose a pair with counted hours on Q2's day: run Q1 with *From* and *To* both set to that day
and pick a pair whose `hours_covered` is above 0.00. A pair with none, or whose market has closed since, answers
**"No rows."**

**Try it (Q2).** *Pair* `KXTAIPEIMAYOR-26NOV28-CWAN` (Taipei's mayoral race, expected to resolve on 2026-11-28),
*From* and *To* both `2026-11-28`: 1,440 rows, one per minute. Sort `max_gap_pyes_kno_c` descending: the top row
is 2026-11-28 08:17, a gap of 4.65¢ with 461 contracts at the best prices, in a minute when Kalshi's best price changed
70 times and Polymarket's 31. All 30 minutes with a positive gap in either direction fall between 08:10 and 10:51.
Sort `kalshi_price_changes` descending: the top row is 08:22, with 810 changes. Here the gaps opened while prices were
moving fast: the kind of pattern Q2 is for. To see those minutes drawn, press **"Explore ▸"** on a row
([the pair explorer](#the-pair-explorer-and-the-daily-report)). Your numbers will differ for other dates.

**Links that reproduce a result.** The address now ends in
`#guided/q02_gap_by_minute?pair=KXTAIPEIMAYOR-26NOV28-CWAN&from=2026-11-28&to=2026-11-28`. It holds the question and its
filters (the dates always, the others when they differ from the defaults), so it brings back this exact table. If a
link asks for something the page can no longer use (a pair that left the list, a date outside the data), the page says
**"Some of what this address asked for could not be used, so the defaults are shown"** and names what it dropped.

**Next.** A gap is not yet a real price: check it against stale quotes.

### Step 4. Are the gaps real, or stale quotes?

**Question.** When a gap is open, is one venue's price old while the other's is fresh? Which venue moves first, and
does the other follow? **Tests:** staleness, one explanation of gaps (Q5's card says both claims, Q6's claim 2).

**Open.** Q5 Stale quotes and Q6 Who moves first (under **"Quotes"**).

**Look at (Q5).** `gap_hours` (time with a positive gap), `kalshi_stale_pct` (Kalshi's best price older than *Stale
after (s)* seconds while Polymarket's was not), `poly_stale_pct` (the reverse) and `either_stale_pct` (their sum). The
rows come sorted by `either_stale_pct`.

**Look at (Q6).** One row per pair and leading venue (`leader`). A **move** is a change of that venue's YES midpoint
(halfway between its best bid and its best offer) of at least *Minimum move (¢)*. `followed_1s_pct`, `followed_10s_pct`
and `followed_60s_pct` are the shares of moves the other venue followed the same way within that time;
`median_delay_ms` is the typical delay of those followed; `not_followed_60s_pct` is the rest; `known_60s` counts the
moves whose 60 s window was fully recorded.

**Read it.** Low stale shares on the pairs that carry most of the gap hours support "the gaps are real prices"; high
shares there weaken it: the gap may be against a quote nobody would honor, or one venue simply not reacting yet. A
quote that has not changed can still be good in a quiet market; only an order would tell. In Q6, a venue that leads
and is followed within seconds means gaps are a race: real, short-lived, and a question of speed (step 5). Moves
mostly not followed mean the two prices drift apart on small moves, which can leave gaps open, or that the moves are
small noise.

**Try it (Q5).** The week, *Stale after (s)* at its default `60`: 57 rows. The top row, KXNEWTAIPEIMAYOR-26NOV28-SCHO,
is 69.6% stale, but over only 0.85 gap hours. Sort `gap_hours` descending: KXFRENCHPRES-27-EPHI has 166.59 hours and
is 4.5% stale; KXOSCARACTO-27-ANT has 154.24 hours and is 13.4% stale, all of it Kalshi's. A share means little
without the hours under it. Your numbers will differ for other dates.

**Where a question runs.** A question runs in one of two **engines**. **"Your browser"** downloads the data files and
runs the SQL itself. **"Athena"** is Amazon's query service, which the page uses for heavier work. The line under the
filters says which, and why. Automatically, a question runs in your browser when its files total up to 50 MB and on
Athena above that; Q6 and Q8 go to Athena unless you switch, because a browser runs them too slowly or out of memory.
**"use Athena"** and **"use your browser"** switch; **"back to automatic"** undoes your choice. Both engines give the
same numbers.

**Try it (Q6).** The week: the line under the filters says **"this question is too heavy for the browser"**. 87 rows.
KXTIME-26-ZOH with `leader` `kalshi`: 6,322 moves, 98.8% not followed within 60 s. KXLJUBLJANAMAYOR-26NOV15-LMES with
`leader` `kalshi`: 45.8% followed within 1 s and 88.3% within 60 s, with a median delay of 912 ms. Over all pairs,
79.6% of Kalshi-led moves and 66.1% of Polymarket-led moves were not followed within 60 s (each row weighted by its
`known_60s`, in a spreadsheet: step 8). Your numbers will differ for other dates.

**Next.** Gaps that look real must last long enough to trade.

### Step 5. Could anyone trade them?

**Question.** What could a trader actually have bought, and was it still there after a realistic delay? **Tests:**
claim 2, they can be traded (Q3's card says both claims).

**Open.** Q3 Opportunities and Q4 Survival (under **"Taker gaps"**).

**Reading an opportunity (Q3).** An **episode** is one run of time in which buying both sides, walking the full books,
locked in a profit after fees. An **opportunity** groups the episodes of one pair and direction that only a short
recorder gap or midnight split apart, or that started in the same second (most merges are such flickers); one row is
one opportunity. `start_utc` is when it began and `end_utc` when the last of its episodes ended (the latest end of any
of them, rounded up to the second; `duration_s` does not count the time between episodes, so the two can be further
apart). Its numbers are those of its start, what a trader acting then would get: `profit` and `size` within the
*Capital budget* (default `1k`: at most $1,000 spent), `capital_kalshi` and `capital_poly` (the money needed on each
venue to take the full books), `duration_s`, `episodes`, `peak_profit` (the best moment, which a trader at the start
would not get) and `end_reason`. `actionable` is step 6's test. To see an opportunity drawn, press **"Explore ▸"** on its
row ([the pair explorer](#the-pair-explorer-and-the-daily-report)).

**Look at (Q4).** For each pair, the opportunities that appeared in your dates and the share still profitable if you
acted 50 ms, 250 ms, 1 s or 5 s later (`still_1s_pct` and the others), with the profit left at each delay as a share
of the profit at the start (`profit_left_1s_pct` and the others). That can be above 100: the books sometimes improved.
`known_1s` counts the opportunities whose books 1 s later were recorded; the share is of those.

**Read it.** Opportunities that last seconds or more, at sizes worth the trouble, and survive a delay of 1 s support
claim 2 for a taker. Most lasting well under a second, or dying between 50 ms and 1 s, weaken it. The delays start when
our recorder saw the change; it runs in Ohio, near Kalshi's servers, while Polymarket's servers are in London, and
placing real orders would add time.

**Try it (Q3).** The week, defaults: 4,625 rows. Half of them lasted 0.5 s or less, and 2,862 lasted under a second
(counted in the CSV download, step 8). Now set *Actionable only* to `yes`: 13 rows, 12 of them on Time Person of the
Year pairs (`KXTIME-…`) and one on KXFRENCHPRES-27-DLIS. The largest `profit` is KXTIME-26-JAM's, starting at
2026-11-26 08:29:00: $11.45 on 1,011 contracts, over 2 episodes that lasted 32,835.3 s in all. The 13 profits add up
to $65.41 (add the `profit` column in the CSV download, step 8). Your numbers will differ for other dates.

**Try it (Q4).** The week: 49 rows, the pair with the most opportunities first: KXOSCARPIC-27-ODY, 1,894
opportunities, of which 1.4% were still profitable 1 s later. KXTIME-26-JAM: 504 opportunities, 47.8% after 1 s. Over
all pairs, 33.9% of the opportunities were still profitable after 1 s (each row weighted by its `known_1s`, in a
spreadsheet: step 8). Your numbers will differ for other dates.

**Next.** A profitable opportunity is not yet worth taking: check the return and the rules.

### Step 6. Is it worth the money and the risk?

**Question.** Does the return beat leaving the money in T-bills, and do the two contracts really pay out alike?
**Tests:** claim 2 (the return), and rule differences.

**Open.** Q3 again, then Q10.

**Look at.** In Q3, `total_return_pct` is the return per year on the capital until the expected resolution date,
including the interest the venues pay on money held with them; `tbill_pct` is that day's 3-month T-bill yield;
`excess_pct` is the difference, and above 0 beats the T-bill. An empty `excess_pct` means the return could not be
annualized (resolution less than a day away).

**What "actionable" requires.** An opportunity is `actionable` when, at its true start, the pair is `read-close`, the
profit within $1,000 is at least $1, the return beats the T-bill, and the same hedge was still profitable 1 s later.
That is all: it does not check how much the market trades, or your capital across many opportunities.

**Read it.** Actionable opportunities that recur, on several pairs and days, support claim 2 for a taker. Profit found
only on `template-read` pairs, or only below the T-bill, weakens it: the first is a bet on unread rules, the second
loses to a risk-free alternative. A pair that resolves in 2027 ties capital up for a long time, so even a good profit
can be a poor return per year.

**Try it.** Q3 for the week with *Actionable only* back at `no` and *Minimum profit ($)* `1`: 132 rows. Sort
`excess_pct` descending: 28 are above 0. Of those 28, 13 are `template-read` and so not actionable; of the 15
`read-close` ones, 13 are step 5's actionable opportunities, and the other two lasted 0.1 s and 0.4 s, too short for
the 1 s test. The empty `excess_pct` rows are the Taiwan and Ljubljana pairs around their resolution dates. Then in
Q10 read the `rule_note` of the `time_poy` family, which carries 12 of the 13: "Rule read on one pair. Both count
people pictured with a group winner; wording differs slightly." Before treating such a pair as one bet, read both
venues' rules yourself. Your numbers will differ for other dates.

**Next.** A taker needs the gap to be there now; a maker waits for it.

### Step 7. Does patience pay?

**Question.** Does a maker, resting a bid on one venue and hedging on the other when it fills, make money after
realistic delays and price moves? **Tests:** claim 2, by its second route.

**Open.** Q7b Maker results, then Q7a Maker fills and Q7c Baseline models (under **"Maker"**).

**The settings.** The maker is a simulation on the recorded books and trades: our bid joins the back of the queue at
its price, and fills only when trades reach it. Two settings change the answer, and each combination is a separate
run with its own fills:

- *Cancel model*: when the size shown at our price drops without a trade, someone cancelled. `pessimistic`, the
  default and the cautious choice, assumes every such cancel was behind us, so we move up the queue only when the
  shown size falls below our place; `pro-rata` shares the cancels between the orders ahead of us and behind us.
- *Latency (ms)*: our round trip for everything, `250`, `1000` (the default) or `5000`. A fill counts only on trades
  received at least that long after we decided, and the hedge buys the other book as it stood that long after the
  fill.

This guide's headline settings are the defaults: `pessimistic` and `1000`.

**Look at (Q7b).** One row per pair and resting venue (`maker_venue`): `fills`, `contracts`, `quoted_edge_c` (the edge
per contract expected when the order was decided), `realized_edge_c` (what each hedged contract made), `profit`,
`annualized_pct`, and the **markouts**: the resting venue's mid price 0 s, 1 s, 10 s and 60 s after the fill, minus our
price, in cents. A markout that falls from 0 s to 60 s means the price moved against us after we were filled.

**Read it.** Profit with `realized_edge_c` close to `quoted_edge_c` and markouts that hold up, on several pairs,
supports claim 2 for a maker. A realized edge far below the quoted one, with falling markouts, means being filled just
before the price moves against you: the maker's main risk. Is the resting venue the slower one, hit by traders who
react to the faster one? Q6 can show which venue leads on that pair; compare it with `maker_venue`.

**Try it (Q7b).** The week, defaults: 46 rows, by profit. The first, KXTIME-26-ZOH resting on `kalshi`: 252 fills,
quoted 1.46¢, realized 1.43¢, profit $84.33, markouts 0.46¢ at 0 s and 0.20¢ at 60 s. Near the bottom,
KXNEWTAIPEIMAYOR-26NOV28-SCHO resting on `kalshi`: 45 fills, quoted 1.15¢, realized −2.38¢, profit −$43.33, markout
−2.12¢ at 60 s. Added up in a spreadsheet (step 8), bids resting on Kalshi made 1,124 fills and $262.15; bids resting
on Polymarket made 246 fills and −$87.06. Your numbers will differ for other dates.

**Try it (Q7a).** The same simulation fill by fill: 1,370 rows for the week. Type `KXNEWTAIPEIMAYOR-26NOV28-SCHO` in
**"Filter rows…"** above the table: 65 of 1,370 rows, that pair's fills on both venues. (Here `stale` means a fill
that came while our cancel was still on its way.) Your numbers will differ for other dates.

**Try it (Q7c).** Vihaan's own maker simulation, run unchanged on our data as a **baseline**: no latency, no cancel
model, the hedge bought at the next book update, and two fill models (`queue`, and the stricter `through`). The week:
67 rows. The first is KXTIME-26-ZOH, `queue`, `kalshi`: 148 fills, $77.23. KXNEWTAIPEIMAYOR-26NOV28-SCHO, `queue`,
`kalshi`: 68 fills and $44.50, where the live model lost $43.33. How much of that gap is the delay? Run Q7b again with
*Latency (ms)* `250` and compare that pair's row; the two simulations also track the queue differently (Q7c's caveats
say how). Your numbers will differ for other dates.

**Maker and taker are not measured alike.** Q3's return counts the interest the venues pay and puts no limit on capital
across opportunities. Q7 caps capital at $1,000 per pair and $10,000 per run, each day, and depends on its two
settings. So compare each with its own yardstick: Q3 against the T-bill, Q7 against Q7c. Try *Cancel model*
`pro-rata` as well, to see how much the answer leans on the settings.

**Next.** Whichever route pays, ask whether one pair carries it.

### Step 8. A few pairs, or the market?

**Question.** Is the result spread over many pairs, or carried by one or two? Is there real trading behind the
prices? **Tests:** how far a finding reaches (Q8's card says claim 2).

**Open.** Q1, Q4 and Q7b again; then Q8 Market activity (under **"Activity and data"**).

**Downloading.** **"CSV"** and **"Excel"** above the table download every row that matches the **"Filter rows…"** box,
in the order on screen; the table shows 1,000 rows at a time, and **"Show more"** adds more. In a spreadsheet you can
add up a column, or total by `pair_id` or `family` (a pivot table), which the page does not do.

**Read it.** Take the top pair out and look again. If the answer changes a lot, the finding is about that pair (its
topic, its rules, its news), not about the market. A result spread across families, rule statuses and days is
stronger. In Q8, a pair that trades little can't absorb much money: maker fills come from other people's trades, so
a maker profit on a quiet market can't simply be scaled up.

**Try it.** In Q7b for the week, the top row's $84.33 is 48.2% of the $175.09 that all 46 rows add up to. In Q4,
KXOSCARPIC-27-ODY holds 1,894 of the 4,625 opportunities (41%); its 1.4% pulls the week's 1 s share down to 33.9%, and
without it the share is 56.5%. In Q1, 8 pairs had a positive gap more than half the time, 4 `read-close` and 4
`template-read`. Q8 for the week (it runs on Athena): 770 rows, one per pair, day and venue. Type `KXTIME-26-ZOH` in
**"Filter rows…"**: 14 of 770 rows. On 2026-11-24 it had 674 trades and $33,228.76 of volume on Kalshi, 159 trades
and $7,991.37 on Polymarket, and a `typical_spread_c` of 1.00 on both (the **spread**: the best YES offer minus the
best YES bid, in cents). Your numbers will differ for other dates.

**Next.** To ask what the library doesn't, go to SQL mode.

### Step 9. Going beyond the library

**Question.** Whatever the library doesn't ask, in your own SQL or in plain English. **Tests:** the claim or
explanation you name before you start (step 10). Every question is SQL with blanks for its filters, so you can start
from one and change it; nothing on the page can change or delete data.

**Open.** In Guided mode, **"Open in SQL mode"** puts the question's filled SQL in the editor and sets SQL mode's data
range to the question's dates (Q6 and Q8 keep Athena); **"Copy"** copies the SQL. Or press the **"SQL"** tab.

**Look at.** On the left, the tables panel: **"Search tables and columns…"**; **"Start from a question"**, a list
(**"Choose a question…"**) that loads a question's SQL with its default filters; the **"Building blocks"**
(**"Date filter"**, **"Read-close pairs only"**, **"Pair names"**, **"Per-minute buckets"**, **"Share of time"**); and
**"Tables · click a name to insert it"**, each table with its description and size a day, the four big ones tagged
**"large"**. Open a table to see its columns, each described. In the middle, the editor, with highlighting and
autocomplete; **"Undo"** brings back the text from before any insert. Under it, the checks, which warn and never block
**"Run"**: a big table read with no date condition (**"has no date condition"**), a date outside the data range, SQL
that only one engine can run, a division without `nullif`. Then **"Run"**, the engine buttons (Auto, which says what
it would pick, **"Browser"** and **"Athena"**) and the data range, **"From"** and **"To"**.

The data range decides what the browser reads, and the page says so beside it:
**"In your browser the large tables are read for these days only; Athena runs your SQL as written, so add a date filter."**
The large tables are `pair_quotes`, `trades`, `coverage` and `books`; the small ones are always read whole. The range
starts at the last seven days with data.

**Read it.** Whether you wrote the SQL or the assistant did (below), "runs" is not "right". Read the checks first.
Then check which tables it reads and their date conditions; what it assumes about suspect rows, incomplete days, rule
status and direction; that a join to `pairs` (one row per pair per day) does not repeat rows (**"Pair names"** shows a
safe way); and what each share is a share of. Compare its numbers with a library question over the same days.

**Try it.** Open Q1 for the week in Guided mode, press **"Open in SQL mode"**, then **"Run"**: the same 57 rows. Now
set the data range's **"To"** to `2026-11-26` without changing the SQL: the checks warn that a date of the SQL is
**"outside the data range"**, and add **"your browser reads only those days; widen the data range or run on Athena."**
Your numbers will differ for other dates.

**The assistant.** Above the editor, **"Ask in plain English"**: type a question in words and press **"Ask"**. Claude,
an AI model, writes SQL and a short explanation for the engine you chose. The page checks that the SQL compiles where
it will run (a plan, which reads no data); if not, it asks once more with the error. The answer card then says
**"✓ Checked: it compiles"** or **"⚠ Did not compile"**, with the error. Nothing runs until you press
**"Put in the editor"** and then **"Run"**; **"Undo"** brings back what was there. If the SQL names days outside the
data range, putting it in the editor widens the range to cover them, and says so. **"Explain more"** asks for a longer
explanation. From Guided mode, **"Ask in plain English"** opens the box with the open question's SQL as its context.

**Asking well.** Name the dates, the pairs or family, the measure and the direction; say "per pair" or "in total"; say
whether suspect rows and incomplete days count; point to a library question ("like Q1, but per family"). "Compiles" is
not "right": read its SQL as above.

**Try it (assistant).** Ask: "Which pairs had a tradable gap for more than an hour in total between 2026-11-24 and
2026-11-30?" Q1 for that week implies 42 pairs (`hours_covered` × `tradable_pct` ÷ 100 above 1). If the answer
differs, find out why: one direction instead of either, suspect rows included, another meaning of "tradable". Your
numbers will differ for other dates.

**Limits and cost.** The assistant has a budget of $50 a calendar month for everyone together; at the cap the box says
**"The assistant's monthly budget"** is used up, and Guided and SQL modes keep working. At most 5 questions a minute and
2 at a time (**"Too many questions just now; try again in a minute"**); an answer can take up to 5 minutes.
**"Cancel"** stops waiting, but the question still finishes and counts. Beside each answer's buttons, a line names
**"Claude on Bedrock"**, the time it took and the month's spend so far.

**Next.** Plan a question of your own.

### Step 10. Starter projects

**Question.** What the library does not answer yet: the five points of
[RESEARCH_QUESTIONS.md §7](RESEARCH_QUESTIONS.md#7-additional-points-to-explore), each a project. **Tests:** as the
table says.

**Open.** The "Start from" column; **"Start from a question"** in SQL mode loads any of them.

| Project | Tests | Start from | Tables |
|---|---|---|---|
| How gaps close: which venue's move closes a gap? | staleness | Q2 for a busy pair, then Q6 | `pair_quotes` (`changed_venue` on the row where the gap ends) |
| Gaps by topic: do politics, awards and rankings differ? | how far a finding reaches | Q1 with *Family*, or Q1's CSV totalled by `family` | `pair_quotes`, `pairs` |
| Gaps as resolution nears: do they shrink? Needs weeks of data | claim 2 (the return) | Q1 one week at a time; the Taiwan mayors' resolution date was 2026-11-28 | `pair_quotes`, `pairs` (`est_resolution`) |
| Before and after Polymarket's fee change | claim 1 | Q1 for 2026-11-16 to 2026-11-20 and for 2026-11-21 on, as Q1's card suggests | `pair_quotes`, `pairs` (fee rates) |
| Around big trades: what do both books do in the seconds after a large trade? | staleness, claim 2 | Q8 for the busiest days | `trades`, `pair_quotes`, `books` for depth |

**Look at.** Before you run anything, write down: the claim or explanation it tests; what one row of the answer is;
which table holds that (the tables panel); the closest library question; a small date range to try first; and what
result would support or weaken the claim.

**Read it.** As in steps 1 to 8, against what you wrote down; then check it against a library question or the other
engine. The fee-change comparison mixes the fee change with everything else that changed between those days (the
news, the markets still open, the number of days): say so in any finding.

**Try it (gaps by topic).** Q1 for the week with *Family* `time_poy`: 10 rows, the top one KXTIME-26-JAM at a
`positive_pct` of 15.6; with `oscars`: 18 rows, the top one KXOSCARACTO-27-ANT at 91.9. To see every family at once,
set *Family* back to `all`, press **"Open in SQL mode"**, and make a first change: replace the last `SELECT` (from
`SELECT a.pair_id` to the end) with the lines below. **"Run"**: 9 rows, one per family, whose `n_pairs` add up to 57.
The top row is `google_yis` at a `positive_pct` of 62.4, and `alaska_statewide` comes last, with an empty
`positive_pct`. Your numbers will differ for other dates.

```sql
SELECT p.family, count(*) AS n_pairs,
       CAST(round(100.0 * sum(a.positive_ms) / nullif(sum(a.t_ms), 0), 1) AS DECIMAL(18, 1)) AS positive_pct
FROM agg a LEFT JOIN p ON p.pair_id = a.pair_id
GROUP BY p.family
ORDER BY positive_pct DESC NULLS LAST
```

**Next.** The two views below, then section 4, before you share anything.

### The pair explorer and the daily report

The tabs **"Daily report"** and **"Pair explorer"** draw what the questions count. They add no measure: every number on
them is a question's or a row of a table (`pair_quotes`, `trades`), so the question in Guided with the same filters, or
those rows in SQL mode, should match it; if it does not, tell whoever runs the system.

**The daily report** is the start of a working day. It opens on the latest complete day (Q9, step 2); **"Day"** and its
◂ ▸ change it, and a line names its fee rates. *Include incomplete days* works as in the questions: an incomplete day is
left out, with a banner giving Q9's `incomplete_reason`, "—" in the tiles and grey hatched bars. Check that the day is
complete, whether its bars are ordinary beside the last 14, then Q3's largest `profit` rows. Top to bottom:

- **"Last 14 days"**: four small bar charts ending on the chosen day: opportunities and actionable (Q3 rows), maker
  profit (the sum of Q7b's `profit`) and `feed_up_hours` (the lower venue). A dashed line marks a day the fee rates
  changed; a click on a bar opens that day.
- **"Headlines"**: four tiles taken from the sections below.
- Six sections, each a question run for that day with its other filters at their defaults: Q9 Data quality, Q3
  Opportunities, Q4 Survival, Q1 Gap overview, Q7b Maker results, Q7c Baseline models. **"Open in Guided"** opens the
  question for that day; a note at the foot names the questions left out (Q2, Q5, Q6, Q7a, Q8, Q10).

**The pair explorer.** **"Pick a pair on the left."** Set *From* and *To* (the latest day with results to start with, at
most 7 days in all), *Direction*, *Include suspect rows*, *Include incomplete days* and the layers
**"Opportunities (Q3, 1k budget)"**, **"Maker fills (Q7a, pessimistic, 1000 ms)"** and **"Trades"**, then press
**"Draw"**. One UTC time axis, three panels: **"Best YES bid and ask (¢)"** for both venues; **"Gap after fees (¢)"**,
with each Q3 opportunity shaded and numbered from its `start_utc` to its `end_utc`; and **"Maker fills (Q7a)"**, a
triangle a fill. Drag the strip under the panels, or the panels, to zoom. In a window of 2 hours or less, or for a pair
with at most 50,000 rows in the range, every change is drawn; otherwise one point a minute (Q2's largest gap in each
minute). The line above the chart says which. Under the pointer: each venue's bid and ask, each direction's gap and
size, and, when every change is drawn, **"Kalshi price age"** and **"Polymarket price age"** (step 4's staleness). A
click on an opportunity or a fill opens its Q3 or Q7a row, with **"Open in Guided"** and **"Open in SQL mode"**.

**Hatching.** Grey is **"Not recorded"**, a coverage hole: lines break there, so it is not a flat price or "no gap". Red
is **"Suspect"** (suspect rows, section 2): their gaps are drawn only when *Include suspect rows* is on, still hatched.
Q3 and Q7a have no suspect filter, so an opportunity (dashed red outline) or a fill (red ring) in a suspect stretch is
shown, marked. A day Q9 marks incomplete is left out unless *Include incomplete days* is on, and a line names it.

**From the questions.** **"Explore ▸"** ends the rows of Q1, Q2, Q3 and Q7a in Guided (and of the report's Q3 and Q1).
It opens the explorer on the row's pair: Q1's dates (the last 7 days of them), Q2's minute with 30 minutes either side,
a Q3 opportunity or a Q7a fill with 5 minutes either side. The layers use the questions' defaults (Q3 at
*Capital budget* `1k`, Q7a at `pessimistic` and `1000` ms); for other settings open the question in Guided. Look at:

- **A gap's opening and closing** (step 5): which venue's line moves when it opens and when it closes, and whether the
  other follows or stands still (the price ages say how old each quote was). An opportunity of about a second or less is
  a **flicker**; one that holds for minutes is a window. A gap that flickers over and over is several Q3 rows, each its
  own numbered shade, unless the repeats started in the same second or only a short recorder gap split them. Grey
  hatching inside the shading is time the recorder missed; red hatching there is suspect rows.
- **Fills against gaps** (step 7): was a gap open when the fill's trade reached us, and what did both venues do in the
  seconds after? The hedge buys the other book as it stood *Latency (ms)* later.

A picture is one example, not a count: it shows what a number looks like, not how often it happens. Q4, Q5, Q6 and Q7b
count, so take what you saw there; to share one, send its link, and name the pair, dates and settings.

**Limits.** The explorer runs in your browser only, for at most 7 days. If the days would download too much it says
**"Choose fewer days"**: use Q1 or Q2 in Guided for longer. A pair with nothing recorded says
**"No recorded prices for this pair in these days"**; check Q1's `hours_covered` (step 3). Prices and opportunities are
at our receive time, trades at the venue's own, so a trade's dot can sit a little before or after the move it caused.

## 4. Reading results honestly

Each of these traps can make a result look stronger or weaker than it is.

- **SQL mode reads only its data range.** In your browser, the large tables hold only the days between SQL mode's
  **"From"** and **"To"**. SQL about other days gives an empty or partial answer there, which does not mean nothing
  happened. The checks warn when a date in your SQL is **"outside the data range"**: widen the range or run on Athena.
  On Athena, SQL reads every day it names, so give each large table a date filter.
- **A closed market gives 0 rows.** A pair whose market had closed, or that had no counted hours in your dates,
  answers **"No rows."** Check Q1's `hours_covered` first; Q10's `still_recorded` stays true while the pair is in the
  pairs file, even with no recorded time.
- **Template-read pairs.** Their hedge rests on rules read for another pair of the family. Show a result with *Rule
  status* `read-close` as well as `all`, and say which is which.
- **Suspect rows and holes.** Q1 to Q8 leave out incomplete days unless you include them. The questions that read
  `pair_quotes` (Q1, Q2, Q5, Q6, Q8) also leave out coverage holes, always, and suspect rows (Q6 always; Q1, Q2, Q5 and
  Q8 unless you include them); their shares are of the time that remains, and including suspect rows can add gaps that
  are data errors. Q3, Q4 and Q7 keep suspect data, marked `uncertain` in their tables (section 2). Q9 shows what was
  left out; Q10 has no such filters.
- **Simulated fills are not real fills.** Q7's fills come from a model of the queue; a real order would change the
  queue it joins. Polymarket fills lean low (its trade history averages each order's price, and its NO-side trades have
  no receive time), and no rebates or liquidity rewards are counted.
- **A result carried by one pair.** Sort, take the top pair out, and look again (step 8).
- **Small samples.** The try-it week's 13 actionable opportunities are a handful. Look at the count beside every share
  (`known_1s`, `known_60s`, `fills`, `gap_hours`) before you trust it.
- **Not tradable from the US.** Polymarket's international venue, the one recorded, is not open to US traders. The
  research asks whether gaps exist and could be traded, not whether you could trade them.
- **Dated numbers move.** A rebuild of past days, as after the fee change, can change past results slightly. Always
  give the dates you ran.
- **Old and capped tables.** After you change a filter, the old table stays, dimmed, until you press **"Run"**. The
  browser keeps at most 200,000 rows of a result; the row count then says "first 200,000 of" the total, and the
  downloads hold only those rows.

## 5. What we know so far, and sharing a finding

**As of 2026-12-04, over 2026-11-21 to 2026-12-03:** 13 days, all complete, at the current fee rates, with each
question's default filters (Q7b at `pessimistic` and `1000` ms). Run the same questions on the page for the current
answer.

| Measure | Result | Question |
|---|---|---|
| Opportunities; actionable ones | 6,330; 54, all `read-close` | Q3 |
| Pairs with counted time; with some positive-gap time | 55 of 57; 54 | Q1 |
| Positive-gap share of the median pair | 12.4% of its counted time; 8 pairs above 50% (5 `read-close`, 3 `template-read`) | Q1 |
| Opportunities still profitable 1 s after they appeared | 44.3% | Q4 |
| Positive-gap time with one venue's price older than 60 s and the other's fresh | 3.9% | Q5 |
| Moves not followed within 60 s | 83.6% of 120,057 Kalshi-led; 85.6% of 134,404 Polymarket-led | Q6 |
| Maker, bids resting on Kalshi | 1,912 fills, $577.25 | Q7b |
| Maker, bids resting on Polymarket | 347 fills, −$14.21 | Q7b |
| Largest maker row | KXTIME-26-ZOH resting on Kalshi, $152.90: 27.2% of the $563.04 total | Q7b |

Shares over all pairs weight each row by its count (`known_1s` in Q4, `gap_hours` in Q5, `known_60s` in Q6); the other
totals add up the rows. These are measurements over 13 days, not a verdict on either claim. Read them with section 4
in mind: how many of the 54 actionable opportunities are on one family, whether the maker profit on Kalshi survives
taking out its top pair, and whether either holds up over more weeks are questions for you to answer.

**Earlier days, kept apart.** 2026-11-16 to 2026-11-20, five days at the old fee rates, same questions and defaults:
1,362 opportunities, 21 actionable; 34 of 57 pairs with some positive-gap time, the median pair 4.6%; 57.0% of
opportunities still profitable after 1 s; 92.3% of Kalshi-led and 88.2% of Polymarket-led moves not followed within
60 s; the maker on Kalshi 321 fills and $151.22, on Polymarket 55 fills and $14.87, with KXTIME-26-ZOH 42.5% of the
total. Don't set these beside the table above as a before-and-after: the fees changed, and so did the number of days,
the news and the markets still open (step 10).

**Sharing a finding.** Share it privately with the team, never in a public place: the page's address is private, and
this repository is public. Send:

- the page link (the address reproduces the result), or for your own SQL the SQL itself (**"Copy"**) and its data
  range;
- the date range, every filter you set, and the engine if you chose one;
- the caveats that apply, from the question's card, and which traps of section 4 you checked;
- what you think it shows, and what would weaken it;
- a CSV or Excel file when the table itself matters.

## 6. Reference

### Glossary

- **Actionable** (Q3): at its start, `read-close`, at least $1 profit within $1,000, a return above the T-bill, and
  still profitable 1 s later.
- **Baseline** (Q7c): Vihaan's maker simulation, run unchanged on our data; fill models `queue` and `through`.
- **Cancel model** (Q7a, Q7b): how a drop in the shown size at our price, with no trade, moves our place in the queue;
  `pessimistic` (cautious) or `pro-rata`.
- **Capital:** the dollars a trade ties up until resolution, both venues and fees included.
- **Coverage hole:** time when the recorder was not covering a market; left out, never counted as "no gap".
- **Direction:** `P_YES+K_NO` (YES on Polymarket, NO on Kalshi) or `P_NO+K_YES`.
- **Edge, quoted and realized** (Q7): cents per contract expected when the order was decided, and made once hedged.
- **Engine:** where a query runs: your browser or Athena (step 4).
- **Episode:** one run of time in which buying both sides, walking the full books, locked in a profit after fees.
- **Family:** a pair's topic group, such as `oscars`, `french_president` or `time_poy`.
- **Fill:** a simulated maker order being filled: `touch` (a trade at our price, after the queue ahead of us) or
  `through` (a trade past our price).
- **Gap after fees:** $1 minus the two best offers minus both taker fees, in cents per contract; positive means above
  zero or the minimum you set.
- **Hedge:** buying the other side on the other venue, so that one of the two contracts pays $1 whatever happens.
- **Incomplete day:** results built from incomplete inputs (Q9's `complete` false); Q1 to Q8 leave it out by default.
- **Latency** (Q7a, Q7b): the simulated maker's round trip, in ms.
- **Maker, taker:** a maker rests a bid and waits to be filled; a taker buys from the posted offers at once.
- **Markout** (Q7): the resting venue's mid price some seconds after a fill, minus our price; falling means the price
  moved against us.
- **Move, follow** (Q6): a change of a venue's YES midpoint of at least the minimum; the other venue's first move the
  same way after it.
- **Opportunity** (Q3): episodes of one pair and direction split only by a short gap or midnight, or same-second starts.
- **Pair:** one Kalshi market matched by hand to one Polymarket market.
- **Read-close, template-read:** rules read on the pair (or a same-event sibling) and judged close; rules read on one
  pair of the family and assumed alike.
- **Resting venue:** where the simulated maker's bid waits (`maker_venue`).
- **Return per year:** profit over capital, scaled to a year until the expected resolution date.
- **Spread** (Q8): the best YES offer minus the best YES bid on one venue, in cents.
- **Stale quote** (Q5): a best price older than the chosen number of seconds while the other venue's is fresh.
- **Suspect row:** a book row whose best level may be wrong; out of Q1, Q2, Q5, Q6, Q8 by default, kept in Q3, Q4, Q7.
- **T-bill:** the 3-month US Treasury bill yield, the hurdle a return must beat; `excess_pct` is the return above it.
- **Tradable** (Q1): a positive gap whose size can be bought: profitable after Kalshi's rounded fee, at least
  Polymarket's minimum order.

### The twelve questions

| Question | What it asks, in short | Tests | Step |
|---|---|---|---|
| Q1 Gap overview | Per pair: share of time with a positive gap, tradable share, largest gap, typical size | claim 1 | 3, 8 |
| Q2 Gap by minute | One pair, minute by minute: largest gap each way, size, price changes | claim 1 | 3 |
| Q3 Opportunities | Each opportunity: start, duration, profit and size within a budget, capital, return vs T-bill, actionable | both | 5, 6 |
| Q4 Survival | Per pair: share still profitable 50 ms to 5 s later, and profit left | claim 2 | 5, 8 |
| Q5 Stale quotes | Per pair: share of positive-gap time with one venue's price old | both | 4 |
| Q6 Who moves first | Per pair and leading venue: how often, and how fast, the other follows | claim 2 | 4 |
| Q7a Maker fills | Each simulated maker fill: price, size, edges, profit, markouts | claim 2 | 7 |
| Q7b Maker results | Per pair and resting venue: fills, edges, profit, markouts | claim 2 | 7, 8 |
| Q7c Baseline models | Vihaan's maker simulation per pair, fill model and resting venue | claim 2 | 7 |
| Q8 Market activity | Per pair, day and venue: trades, volume, spread, share of time with both sides quoted | claim 2 | 8 |
| Q9 Data quality | Per day and venue: feed hours, disconnects, suspect share, trades, complete or not | none | 2 |
| Q10 Pairs | Each pair: both questions, family, rule status and note, fees, resolution date | none | 1, 6 |

"Tests" is the claim line of each question's card; "both" is both claims, "none" no claim.

### The tables, one line each

The tables panel in SQL mode has every column and its description.

- `pair_quotes` (large): one row per pair each time either venue's best price, size or suspect mark changes, with the
  gap after fees both ways. Q1, Q2, Q5, Q6, Q8.
- `episodes` (small): one row per taker episode per day, priced through the full books, with budgets, returns, profit
  at each delay and `actionable`. Q3, Q4.
- `maker_fills_live` (small): one row per fill of the live maker simulation, per cancel model and latency. Q7a, Q7b.
- `maker_fills_baseline` (small): one row per fill of Vihaan's maker simulation, for each fill model. Q7c.
- `pairs` (small): one row per pair per day: questions, family, rule status and note, fee rates, minimum order,
  resolution date, T-bill yield. Q10, and most others for names.
- `daily_quality` (small): one row per day and venue: suspect rows, repairs, disconnects, holes, trades, `complete`.
  Q9, and the incomplete-day filter of Q1 to Q8.
- `trades` (large): one row per trade on either venue, in YES terms. Q8.
- `coverage` (large): one row per recorder event (connections, resyncs, book mismatches, restarts): where holes are. Q9.
- `books` (large): one row per order-book change, the top 25 levels: the raw record. No question reads it.
