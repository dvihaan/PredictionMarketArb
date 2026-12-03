-- Q7c. Vihaan's baseline maker models
-- asks: For each pair, fill model and resting venue in the chosen dates, what did Vihaan's maker simulation (run
--   unchanged on our recorded data) get: fills, contracts, edge per contract quoted and realized, profit and return per
--   year?
-- why: A baseline to compare the live maker model (Q7a, Q7b) with: the same quoting policy under his two simpler fill
--   models, without our queue tracking and latency.
-- row: one pair, fill model and resting venue
-- data: maker_fills_baseline, pairs, daily_quality
-- caveats: His simulation (maker.py's QuoteSim) replays four standing quotes per pair (bid YES or NO, on either venue)
--   under two fill models: queue (a trade at the order's price fills it after the queue ahead of it, a trade below
--   its price fills it fully) and through (only a trade below its price fills it). It keeps his rules: a 10 second
--   minimum rest before a fill, a re-queue after any fill, a hurdle of 10% a year on the capital until resolution; the
--   hedge is bought at the first book update after the fill, with no latency and no cancel model, and no
--   trade-coverage marks (the curated trades are complete). It is a baseline, not a reproduction of his files. The
--   edges are cents per contract, averaged with the contracts filled as weights; the return per year is averaged with
--   the capital as weights; each is over the fills where it is known (a fill with nothing hedged has no realized
--   edge, one within a day of resolution has no yearly return), and empty when no fill knows it. No rebates or
--   liquidity rewards. The fills carry no price moves after the fill, so there are no markouts here. Days flagged
--   incomplete are left out unless included (Q9 shows them). Names and rule status come from the pair's latest row in
--   the chosen dates (not the copy stored with the fills); a pair with no such row stays, with empty names (and drops
--   out of a rule status filter other than all).
-- engines: both
-- short: Baseline models
-- group: Maker
-- tests: claim 2
-- param from: date | From | default: last - 6
-- param to: date | To | default: last
-- param pair: pair | Pair | default: all
-- param rule_status: choice(all, read-close, template-read) | Rule status | default: all
-- param maker_venue: choice(all, kalshi, poly) | Resting venue | default: all
-- param model: choice(all, queue, through) | Fill model | default: all
-- param include_incomplete: choice(no, yes) | Include incomplete days | default: no
WITH p AS (SELECT * FROM (SELECT pr.*, row_number() OVER (PARTITION BY pr.pair_id ORDER BY pr.date DESC) AS rn
                          FROM pairs pr WHERE pr.date BETWEEN {{from}} AND {{to}}) x WHERE x.rn = 1),
-- each average is the sum of value x weight over the sum of the weight where the value is known. Sums of doubles
-- depend on the order the engine adds in (it differs between engines and can flip a rounded digit), so every
-- sum is of exact decimals and the ratio is taken in doubles
agg AS (
  SELECT f.pair_id, f.model, f.maker_venue, count(*) AS fills, sum(CAST(f.size AS DECIMAL(38, 12))) AS contracts,
         sum(CAST(f.profit AS DECIMAL(38, 12))) AS profit_sum,
         CAST(sum(CAST(f.quoted_edge_c * f.size AS DECIMAL(38, 12))) AS DOUBLE)
           / nullif(CAST(sum(CAST(CASE WHEN f.quoted_edge_c IS NOT NULL THEN f.size END
                                        AS DECIMAL(38, 12))) AS DOUBLE), 0)
           AS quoted,
         CAST(sum(CAST(f.realized_edge_c * f.size AS DECIMAL(38, 12))) AS DOUBLE)
           / nullif(CAST(sum(CAST(CASE WHEN f.realized_edge_c IS NOT NULL THEN f.size END
                                        AS DECIMAL(38, 12))) AS DOUBLE), 0)
           AS realized,
         CAST(sum(CAST(f.annualized_pct * f.capital AS DECIMAL(38, 12))) AS DOUBLE)
           / nullif(CAST(sum(CAST(CASE WHEN f.annualized_pct IS NOT NULL THEN f.capital END
                                        AS DECIMAL(38, 12))) AS DOUBLE), 0)
           AS annualized
  FROM maker_fills_baseline f
  WHERE f.date BETWEEN {{from}} AND {{to}}
    AND ({{pair}} = 'all' OR f.pair_id = {{pair}})
    AND ({{maker_venue}} = 'all' OR f.maker_venue = {{maker_venue}})
    AND ({{model}} = 'all' OR f.model = {{model}})
    AND ({{include_incomplete}} = 'yes' OR f.date NOT IN (SELECT dq.date FROM daily_quality dq WHERE NOT dq.complete))
  GROUP BY f.pair_id, f.model, f.maker_venue)
SELECT a.pair_id, a.model, a.maker_venue, p.kalshi_question, p.rule_status, a.fills,
       CAST(round(a.contracts, 2) AS DECIMAL(18, 2)) AS contracts,
       CAST(round(a.quoted, 2) AS DECIMAL(18, 2)) AS quoted_edge_c,
       CAST(round(a.realized, 2) AS DECIMAL(18, 2)) AS realized_edge_c,
       CAST(round(a.profit_sum, 2) AS DECIMAL(18, 2)) AS profit,
       CAST(round(a.annualized, 1) AS DECIMAL(18, 1)) AS annualized_pct
FROM agg a
LEFT JOIN p ON p.pair_id = a.pair_id
WHERE ({{rule_status}} = 'all' OR p.rule_status = {{rule_status}})
-- profit here is the rounded output column, on purpose: rows that show the same profit come in pair, model and venue
-- order, consistently with the value shown
ORDER BY profit DESC NULLS LAST, a.pair_id, a.model, a.maker_venue
