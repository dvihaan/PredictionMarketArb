-- Q7b. Maker results per pair and resting venue
-- asks: For each pair and resting venue in the chosen dates (for one cancel model and one latency): how many fills and
--   contracts, what edge per contract was quoted and realized, what profit, what return per year, and how far the
--   resting venue's price moved 0 s, 1 s, 10 s and 60 s after the fills?
-- why: Tests the second way to trade and its main risk, being filled just before the price moves against you. It shows
--   which pairs and which resting venue the profit comes from, and how much of it is held up by fills that went
--   against us.
-- row: one pair and resting venue
-- data: maker_fills_live, pairs, daily_quality
-- caveats: The sums and averages of Q7a's fills (the same simulation, filters and caveats: one cancel model and
--   latency per run, no rebates or liquidity rewards, Polymarket fills lean low). The edges and the markouts are in
--   cents per contract, averaged with the contracts filled as weights; the return per year is averaged with the
--   capital as weights; each is over the fills where it is known (a fill with nothing hedged has no realized edge, one
--   within a day of resolution has no yearly return, one whose price was not recorded has no markout), and empty when
--   no fill knows it. The 0 s markout is the resting venue's midpoint at the fill minus our price (about half the
--   spread); how much it falls from there to the later ones is how far the price moved against us. Profit is the sum
--   over the fills. Days flagged incomplete are left out unless included (Q9 shows them). Names and rule status come
--   from the pair's latest row in the chosen dates; a pair with no such row stays, with empty names (and drops out of a
--   rule status filter other than all).
-- engines: both
-- short: Maker results
-- group: Maker
-- tests: claim 2
-- param from: date | From | default: last - 6
-- param to: date | To | default: last
-- param pair: pair | Pair | default: all
-- param rule_status: choice(all, read-close, template-read) | Rule status | default: all
-- param maker_venue: choice(all, kalshi, poly) | Resting venue | default: all
-- param cancel_model: choice(pessimistic, pro-rata) | Cancel model | default: pessimistic
-- param latency_ms: choice(250, 1000, 5000) | Latency (ms) | default: 1000
-- param include_incomplete: choice(no, yes) | Include incomplete days | default: no
WITH p AS (SELECT * FROM (SELECT pr.*, row_number() OVER (PARTITION BY pr.pair_id ORDER BY pr.date DESC) AS rn
                          FROM pairs pr WHERE pr.date BETWEEN {{from}} AND {{to}}) x WHERE x.rn = 1),
-- each average is the sum of value x weight over the sum of the weight where the value is known. Sums of doubles
-- depend on the order the engine adds in (it differs between engines and can flip a rounded digit), so every
-- sum is of exact decimals and the ratio is taken in doubles
agg AS (
  SELECT f.pair_id, f.maker_venue, count(*) AS fills, sum(CAST(f.size AS DECIMAL(38, 12))) AS contracts,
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
           AS annualized,
         CAST(sum(CAST(f.markout_0s_c * f.size AS DECIMAL(38, 12))) AS DOUBLE)
           / nullif(CAST(sum(CAST(CASE WHEN f.markout_0s_c IS NOT NULL THEN f.size END
                                        AS DECIMAL(38, 12))) AS DOUBLE), 0)
           AS markout_0s,
         CAST(sum(CAST(f.markout_1s_c * f.size AS DECIMAL(38, 12))) AS DOUBLE)
           / nullif(CAST(sum(CAST(CASE WHEN f.markout_1s_c IS NOT NULL THEN f.size END
                                        AS DECIMAL(38, 12))) AS DOUBLE), 0)
           AS markout_1s,
         CAST(sum(CAST(f.markout_10s_c * f.size AS DECIMAL(38, 12))) AS DOUBLE)
           / nullif(CAST(sum(CAST(CASE WHEN f.markout_10s_c IS NOT NULL THEN f.size END
                                        AS DECIMAL(38, 12))) AS DOUBLE), 0)
           AS markout_10s,
         CAST(sum(CAST(f.markout_60s_c * f.size AS DECIMAL(38, 12))) AS DOUBLE)
           / nullif(CAST(sum(CAST(CASE WHEN f.markout_60s_c IS NOT NULL THEN f.size END
                                        AS DECIMAL(38, 12))) AS DOUBLE), 0)
           AS markout_60s
  FROM maker_fills_live f
  WHERE f.date BETWEEN {{from}} AND {{to}}
    AND f.cancel_model = {{cancel_model}}
    AND f.latency_ms = CAST({{latency_ms}} AS BIGINT)
    AND ({{pair}} = 'all' OR f.pair_id = {{pair}})
    AND ({{maker_venue}} = 'all' OR f.maker_venue = {{maker_venue}})
    AND ({{include_incomplete}} = 'yes' OR f.date NOT IN (SELECT dq.date FROM daily_quality dq WHERE NOT dq.complete))
  GROUP BY f.pair_id, f.maker_venue)
SELECT a.pair_id, a.maker_venue, p.kalshi_question, p.rule_status, a.fills,
       CAST(round(a.contracts, 2) AS DECIMAL(18, 2)) AS contracts,
       CAST(round(a.quoted, 2) AS DECIMAL(18, 2)) AS quoted_edge_c,
       CAST(round(a.realized, 2) AS DECIMAL(18, 2)) AS realized_edge_c,
       CAST(round(a.profit_sum, 2) AS DECIMAL(18, 2)) AS profit,
       CAST(round(a.annualized, 1) AS DECIMAL(18, 1)) AS annualized_pct,
       CAST(round(a.markout_0s, 2) AS DECIMAL(18, 2)) AS markout_0s_c,
       CAST(round(a.markout_1s, 2) AS DECIMAL(18, 2)) AS markout_1s_c,
       CAST(round(a.markout_10s, 2) AS DECIMAL(18, 2)) AS markout_10s_c,
       CAST(round(a.markout_60s, 2) AS DECIMAL(18, 2)) AS markout_60s_c
FROM agg a
LEFT JOIN p ON p.pair_id = a.pair_id
WHERE ({{rule_status}} = 'all' OR p.rule_status = {{rule_status}})
-- profit here is the rounded output column, on purpose: rows that show the same profit come in pair and venue order,
-- consistently with the value shown
ORDER BY profit DESC NULLS LAST, a.pair_id, a.maker_venue
