-- Q4. Survival by reaction time
-- asks: For each pair, of the opportunities that appeared in the chosen dates, what share was still profitable if a
--   trader acted 50 ms, 250 ms, 1 s or 5 s after it appeared, and how much of the profit at the start was left at each
--   delay?
-- why: Research says most gaps close within seconds to minutes. This tests it on our data and shows how fast a trader
--   would need to be.
-- row: one pair
-- data: episodes, pairs, daily_quality
-- caveats: Delays are measured from when our recorder saw the change. The recorder runs in Ohio, near Kalshi's
--   servers; Polymarket's servers are in London; placing real orders would add time. The profit at a delay is the
--   hedge walked again on the books as they stood then, over the first episode of the opportunity. Opportunities are
--   counted as in Q3, but only those that appeared: one that only continues from the previous midnight starts at
--   midnight, not at an appearance, so it is left out. A delay whose look-ahead is unknown (it crossed
--   midnight or a recorder hole) is left out of that delay's share and of its profit left, and the number of
--   opportunities that are known at that delay is shown. Still profitable means a profit above zero at the delay,
--   as a share of the known ones. Profit left is the sum of the profit at the delay divided by the sum of the profit
--   at the start (walking the full books), over the known ones; a late hedge on worse books can lose a cent or two,
--   and those small losses count. The dates and the other filters apply to the day the
--   opportunity started; the minimum profit is on its profit at the start. Days flagged incomplete are left out
--   unless included (Q9 shows them). Names and rule status come from the pair's latest row in the chosen dates.
-- engines: both
-- short: Survival
-- group: Taker gaps
-- tests: claim 2
-- param from: date | From | default: last - 6
-- param to: date | To | default: last
-- param pair: pair | Pair | default: all
-- param rule_status: choice(all, read-close, template-read) | Rule status | default: all
-- param min_profit: number(0, 1000000) | Minimum profit at the start ($) | default: 0
-- param include_incomplete: choice(no, yes) | Include incomplete days | default: no
WITH p AS (SELECT * FROM (SELECT pr.*, row_number() OVER (PARTITION BY pr.pair_id ORDER BY pr.date DESC) AS rn
                          FROM pairs pr WHERE pr.date BETWEEN {{from}} AND {{to}}) x WHERE x.rn = 1),
-- the first episode of every part (one day, one opportunity id), by (start, start profit, start size, duration, peak
-- profit, the larger first), kept if no episode of the part continues from the previous midnight. A part that does not
-- continue always starts an opportunity, and a part that does is no appearance, so the chain of Q3 is not needed here.
-- There is no start time finer than a second, so episodes can tie on all those keys: the profits at the delays are
-- appended to the order (the larger first, an unknown one last) so that tied episodes give the same answer in every
-- engine
f AS (
  SELECT x.* FROM (
    SELECT e.*,
           row_number() OVER (PARTITION BY e.date, e.pair_id, e.basket, e.opportunity_id
                              ORDER BY e.start_utc ASC NULLS LAST, e.start_profit DESC NULLS LAST,
                                       e.start_size DESC NULLS LAST, e.duration_s DESC NULLS LAST,
                                       e.peak_profit DESC NULLS LAST,
                                       e.profit_50ms DESC NULLS LAST, e.profit_250ms DESC NULLS LAST,
                                       e.profit_1000ms DESC NULLS LAST, e.profit_5000ms DESC NULLS LAST) AS part_first,
           bool_or(e.continues) OVER (PARTITION BY e.date, e.pair_id, e.basket, e.opportunity_id) AS part_continues
    FROM episodes e) x
  WHERE x.part_first = 1 AND NOT coalesce(x.part_continues, false))
-- the profits are summed as exact decimals and the ratio is taken in doubles: a sum of doubles depends on the order the
-- engine adds in, which differs between engines and can flip a rounded digit (52.01 / 118.88 is exactly 43.75)
SELECT f.pair_id, p.kalshi_question, p.rule_status, count(*) AS opportunities,
       count(f.profit_50ms) AS known_50ms,
       CAST(round(100.0 * count(CASE WHEN f.profit_50ms > 0 THEN 1 END) / nullif(count(f.profit_50ms), 0), 1)
            AS DECIMAL(18, 1)) AS still_50ms_pct,
       CAST(round(100.0 * CAST(sum(CAST(f.profit_50ms AS DECIMAL(38, 12))) AS DOUBLE)
                  / nullif(CAST(sum(CAST(CASE WHEN f.profit_50ms IS NOT NULL THEN f.start_profit END
                                         AS DECIMAL(38, 12))) AS DOUBLE), 0), 1)
            AS DECIMAL(18, 1)) AS profit_left_50ms_pct,
       count(f.profit_250ms) AS known_250ms,
       CAST(round(100.0 * count(CASE WHEN f.profit_250ms > 0 THEN 1 END) / nullif(count(f.profit_250ms), 0), 1)
            AS DECIMAL(18, 1)) AS still_250ms_pct,
       CAST(round(100.0 * CAST(sum(CAST(f.profit_250ms AS DECIMAL(38, 12))) AS DOUBLE)
                  / nullif(CAST(sum(CAST(CASE WHEN f.profit_250ms IS NOT NULL THEN f.start_profit END
                                         AS DECIMAL(38, 12))) AS DOUBLE), 0), 1)
            AS DECIMAL(18, 1)) AS profit_left_250ms_pct,
       count(f.profit_1000ms) AS known_1s,
       CAST(round(100.0 * count(CASE WHEN f.profit_1000ms > 0 THEN 1 END) / nullif(count(f.profit_1000ms), 0), 1)
            AS DECIMAL(18, 1)) AS still_1s_pct,
       CAST(round(100.0 * CAST(sum(CAST(f.profit_1000ms AS DECIMAL(38, 12))) AS DOUBLE)
                  / nullif(CAST(sum(CAST(CASE WHEN f.profit_1000ms IS NOT NULL THEN f.start_profit END
                                         AS DECIMAL(38, 12))) AS DOUBLE), 0), 1)
            AS DECIMAL(18, 1)) AS profit_left_1s_pct,
       count(f.profit_5000ms) AS known_5s,
       CAST(round(100.0 * count(CASE WHEN f.profit_5000ms > 0 THEN 1 END) / nullif(count(f.profit_5000ms), 0), 1)
            AS DECIMAL(18, 1)) AS still_5s_pct,
       CAST(round(100.0 * CAST(sum(CAST(f.profit_5000ms AS DECIMAL(38, 12))) AS DOUBLE)
                  / nullif(CAST(sum(CAST(CASE WHEN f.profit_5000ms IS NOT NULL THEN f.start_profit END
                                         AS DECIMAL(38, 12))) AS DOUBLE), 0), 1)
            AS DECIMAL(18, 1)) AS profit_left_5s_pct
FROM f
LEFT JOIN p ON p.pair_id = f.pair_id
WHERE f.date BETWEEN {{from}} AND {{to}}
  AND ({{pair}} = 'all' OR f.pair_id = {{pair}})
  AND ({{rule_status}} = 'all' OR p.rule_status = {{rule_status}})
  AND coalesce(f.start_profit, 0) >= {{min_profit}}
  AND ({{include_incomplete}} = 'yes' OR f.date NOT IN (SELECT dq.date FROM daily_quality dq WHERE NOT dq.complete))
GROUP BY f.pair_id, p.kalshi_question, p.rule_status
ORDER BY opportunities DESC, f.pair_id
