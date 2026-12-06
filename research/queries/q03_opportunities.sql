-- Q3. Taker opportunities
-- asks: Which opportunities were there in the chosen dates: when each began and ended, how long it lasted, how many
--   episodes and days it spanned, the profit and size available at its start (walking the full books, or within a
--   $1k, $10k or $50k budget), the capital needed on each venue, the return per year with interest against the
--   T-bill, and whether it was actionable?
-- why: What a trader could actually have bought, not just the top price.
-- row: one opportunity (one pair and direction)
-- data: episodes, pairs, daily_quality
-- caveats: An opportunity is built as the episodes summary counts them. A piece is the episodes of one pair and
--   direction on one day with the same opportunity id. An id is shared by episodes split only by a recorder gap under
--   120 s, and by episodes that start in the same second (most merges are such flickers). A piece that holds an
--   episode continuing from the previous midnight joins the previous day's opportunity if the pair and direction's
--   last piece on the day before has an episode that ended at midnight. A piece that continues from a day with no such
--   piece starts an opportunity of its own, at midnight (its start is a day boundary, not a moment a trader reacted
--   to). The start, profit, size, capital and returns are those of the opportunity's first episode, what a trader
--   acting then would get. Profit and size are at the chosen budget; the capital and returns are for the full books
--   whatever the budget. Duration and the counts are over all its episodes (the time between them is not counted), the
--   peak profit is the largest of any, and the end reason is that of the episode that started last (the longest of
--   equal starts). The end is the latest end of its episodes (an episode's start plus its duration, rounded up to the
--   second; midnight is the next day's 00:00:00); the duration does not count the time between episodes, so the end
--   minus the start can be longer. Actionable means any episode of its first piece, its true start, was (read-close
--   rules, at least $1 at a $1k budget, a total return above the T-bill, still profitable 1 s later); it is empty when
--   none could be assessed. The dates and the other filters apply to the day the opportunity starts: one that starts
--   in the range keeps all its episodes, also those after the last date; one that began before the range is not shown,
--   nor are its later pieces. Days flagged incomplete are left out unless included (Q9 shows them); on such a day an
--   opportunity across midnight can show twice. The minimum profit is at the chosen budget, an empty profit counting
--   as 0. Names and rule status come from the pair's latest row in the chosen dates.
-- engines: both
-- short: Opportunities
-- group: Taker gaps
-- tests: both
-- param from: date | From | default: last - 6
-- param to: date | To | default: last
-- param pair: pair | Pair | default: all
-- param rule_status: choice(all, read-close, template-read) | Rule status | default: all
-- param budget: choice(full, 1k, 10k, 50k) | Capital budget | default: 1k
-- param min_profit: number(0, 1000000) | Minimum profit ($) | default: 0
-- param actionable_only: choice(no, yes) | Actionable only | default: no
-- param include_incomplete: choice(no, yes) | Include incomplete days | default: no
WITH p AS (SELECT * FROM (SELECT pr.*, row_number() OVER (PARTITION BY pr.pair_id ORDER BY pr.date DESC) AS rn
                          FROM pairs pr WHERE pr.date BETWEEN {{from}} AND {{to}}) x WHERE x.rn = 1),
-- the chains are built over every day (the table is small and viewed whole), and the dates are applied to each
-- opportunity's start at the end. A part is one day's episodes of a pair and direction with one opportunity id: it
-- starts at its first episode, continues if any of its episodes continues from the previous midnight, and ends at
-- midnight if any of them does
parts AS (
  SELECT e.date, e.pair_id, e.basket, e.opportunity_id, min(e.start_utc) AS part_start,
         coalesce(bool_or(e.continues), false) AS continues,
         coalesce(bool_or(e.end_reason = 'midnight'), false) AS ends_at_midnight
  FROM episodes e
  GROUP BY e.date, e.pair_id, e.basket, e.opportunity_id),
-- the parts of a pair and direction in time order, each with the part before it
prev AS (
  SELECT t.*,
         lag(t.date) OVER (PARTITION BY t.pair_id, t.basket ORDER BY t.part_start, t.opportunity_id) AS prev_date,
         lag(t.ends_at_midnight) OVER (PARTITION BY t.pair_id, t.basket
                                       ORDER BY t.part_start, t.opportunity_id) AS prev_midnight
  FROM parts t),
-- a part starts a new opportunity unless it continues, the part before it ended at midnight, and that part's day is
-- the day before. The opportunity's number is the running count of the parts that start one
chain AS (
  SELECT t.date, t.pair_id, t.basket, t.opportunity_id, t.part_start,
         sum(CASE WHEN t.continues AND t.prev_midnight
                       AND CAST(t.prev_date AS DATE) = CAST(CAST(t.date AS DATE) - INTERVAL '1' DAY AS DATE)
                  THEN 0 ELSE 1 END)
           OVER (PARTITION BY t.pair_id, t.basket ORDER BY t.part_start, t.opportunity_id
                 ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS opp_no
  FROM prev t),
-- every episode with the end of it as text, `yyyy-mm-dd hh:mm:ss`: the second of its day at which it ended (the second
-- of its start plus its duration, rounded up: an episode never crosses midnight, so at most 86400) as hour, minute and
-- second of two digits each, on its own date or, at 86400, the next day's (second 0). The hour and minute are floored
-- from a double (an integer or decimal division would truncate or round on Athena). Texts of this form sort in time
-- order, so the latest end of an opportunity is the largest of its episodes' texts
ends AS (
  SELECT x.*,
         CASE WHEN x.end_s >= 86400
              THEN CAST(CAST(CAST(x.date AS DATE) + INTERVAL '1' DAY AS DATE) AS VARCHAR) ELSE x.date END
         || ' ' || lpad(CAST(CAST(floor(CAST(x.end_s % 86400 AS DOUBLE) / 3600.0) AS INTEGER) AS VARCHAR), 2, '0')
         || ':' || lpad(CAST(CAST(floor(CAST(x.end_s % 3600 AS DOUBLE) / 60.0) AS INTEGER) AS VARCHAR), 2, '0')
         || ':' || lpad(CAST(x.end_s % 60 AS VARCHAR), 2, '0') AS end_utc
  FROM (SELECT e.*,
               CAST(ceil(CAST(substr(e.start_utc, 12, 2) AS INTEGER) * 3600
                         + CAST(substr(e.start_utc, 15, 2) AS INTEGER) * 60
                         + CAST(substr(e.start_utc, 18, 2) AS INTEGER) + e.duration_s) AS INTEGER) AS end_s
        FROM episodes e) x),
-- every episode with its opportunity's number and the start of the opportunity's first part. First episode of an
-- opportunity: by (start, start profit, start size, duration, peak profit, the larger first). Last, the one whose end
-- reason is shown: the latest start, then the longest (episodes of a pair and direction do not overlap), then the
-- reverse of the other keys. There is no start time finer than a second, so episodes can tie on all those keys: the
-- columns read from the chosen episode are appended to its order (the larger first, an empty one last, the end reason
-- alphabetical) so that tied episodes give the same answer in every engine
oe AS (
  SELECT e.*, c.opp_no, c.part_start,
         min(c.part_start) OVER (PARTITION BY e.pair_id, e.basket, c.opp_no) AS opp_start,
         row_number() OVER (PARTITION BY e.pair_id, e.basket, c.opp_no
                            ORDER BY e.start_utc ASC NULLS LAST, e.start_profit DESC NULLS LAST,
                                     e.start_size DESC NULLS LAST, e.duration_s DESC NULLS LAST,
                                     e.peak_profit DESC NULLS LAST,
                                     e.profit_1k DESC NULLS LAST, e.size_1k DESC NULLS LAST,
                                     e.profit_10k DESC NULLS LAST, e.size_10k DESC NULLS LAST,
                                     e.profit_50k DESC NULLS LAST, e.size_50k DESC NULLS LAST,
                                     e.start_capital_kalshi DESC NULLS LAST, e.start_capital_poly DESC NULLS LAST,
                                     e.start_total_annualized_pct DESC NULLS LAST, e.tbill_pct DESC NULLS LAST,
                                     e.start_excess_pct DESC NULLS LAST) AS opp_first,
         row_number() OVER (PARTITION BY e.pair_id, e.basket, c.opp_no
                            ORDER BY e.start_utc DESC NULLS LAST, e.duration_s DESC NULLS LAST,
                                     e.start_profit ASC NULLS LAST, e.start_size ASC NULLS LAST,
                                     e.peak_profit ASC NULLS LAST, e.end_reason ASC NULLS LAST) AS opp_last
  FROM ends e
  JOIN chain c ON c.date = e.date AND c.pair_id = e.pair_id AND c.basket = e.basket
              AND c.opportunity_id = e.opportunity_id),
-- the totals over the episodes of each opportunity. The end is the latest end of any episode (the episode that starts
-- last need not end last: starts are cut to the second and durations rounded). Actionable is judged on the first part
-- only, the opportunity's true start (an empty answer is ignored). The durations are summed as exact decimals: a sum of
-- doubles depends on the order the engine adds in, which differs between engines and can flip a rounded digit
tot AS (
  SELECT o.pair_id, o.basket, o.opp_no, sum(CAST(o.duration_s AS DECIMAL(38, 12))) AS duration_s, count(*) AS episodes,
         count(DISTINCT o.date) AS days, max(o.peak_profit) AS peak_profit,
         max(CASE WHEN o.opp_last = 1 THEN o.end_reason END) AS end_reason,
         max(o.end_utc) AS end_utc,
         bool_or(o.actionable) FILTER (WHERE o.part_start = o.opp_start) AS actionable
  FROM oe o
  GROUP BY o.pair_id, o.basket, o.opp_no),
-- the opportunities: the first episode's fields (profit and size at the budget) with the totals
opp AS (
  SELECT f.date, f.pair_id, f.basket, f.start_utc,
         CASE WHEN {{budget}} = 'full' THEN f.start_profit WHEN {{budget}} = '1k' THEN f.profit_1k
              WHEN {{budget}} = '10k' THEN f.profit_10k ELSE f.profit_50k END AS profit,
         CASE WHEN {{budget}} = 'full' THEN f.start_size WHEN {{budget}} = '1k' THEN f.size_1k
              WHEN {{budget}} = '10k' THEN f.size_10k ELSE f.size_50k END AS size,
         f.start_capital_kalshi AS capital_kalshi, f.start_capital_poly AS capital_poly,
         f.start_total_annualized_pct AS total_return_pct, f.tbill_pct, f.start_excess_pct AS excess_pct,
         t.duration_s, t.episodes, t.days, t.peak_profit, t.end_reason, t.actionable, t.end_utc
  FROM oe f
  JOIN tot t ON t.pair_id = f.pair_id AND t.basket = f.basket AND t.opp_no = f.opp_no
  WHERE f.opp_first = 1)
SELECT o.start_utc, o.end_utc, o.date, o.pair_id, o.basket AS direction, p.kalshi_question, p.rule_status,
       CAST(round(o.duration_s, 1) AS DECIMAL(18, 1)) AS duration_s, o.episodes, o.days,
       CAST(round(o.profit, 2) AS DECIMAL(18, 2)) AS profit,
       CAST(round(o.size, 0) AS DECIMAL(18, 0)) AS size,
       CAST(round(o.capital_kalshi, 2) AS DECIMAL(18, 2)) AS capital_kalshi,
       CAST(round(o.capital_poly, 2) AS DECIMAL(18, 2)) AS capital_poly,
       CAST(round(o.total_return_pct, 1) AS DECIMAL(18, 1)) AS total_return_pct,
       CAST(round(o.tbill_pct, 1) AS DECIMAL(18, 1)) AS tbill_pct,
       CAST(round(o.excess_pct, 1) AS DECIMAL(18, 1)) AS excess_pct,
       CAST(round(o.peak_profit, 2) AS DECIMAL(18, 2)) AS peak_profit,
       o.end_reason, o.actionable
FROM opp o
LEFT JOIN p ON p.pair_id = o.pair_id
WHERE o.date BETWEEN {{from}} AND {{to}}
  AND ({{pair}} = 'all' OR o.pair_id = {{pair}})
  AND ({{rule_status}} = 'all' OR p.rule_status = {{rule_status}})
  AND coalesce(o.profit, 0) >= {{min_profit}}
  AND ({{actionable_only}} = 'no' OR coalesce(o.actionable, false))
  AND ({{include_incomplete}} = 'yes' OR o.date NOT IN (SELECT dq.date FROM daily_quality dq WHERE NOT dq.complete))
ORDER BY o.start_utc, o.pair_id, o.basket
