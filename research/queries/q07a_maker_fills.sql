-- Q7a. Maker fills
-- asks: Which fills did the simulated maker get in the chosen dates (for one cancel model and one latency): when, on
--   which pair, resting venue and side, at what price and size, what edge per contract was quoted and realized, what
--   profit and capital, what return per year, how far the resting venue's price moved 1 s, 10 s and 60 s after the
--   fill, and was the fill stale or uncertain?
-- why: Tests the second way to trade (rest a bid on one venue, buy the other side on the other venue when it fills)
--   and its main risk: being filled just before the price moves against you. This is the fill-by-fill view that the
--   summary (Q7b) averages.
-- row: one fill
-- data: maker_fills_live, pairs, daily_quality
-- caveats: A simulation on the live books and trades, not real orders. The order joins the back of the queue at its
--   price on the resting venue. The cancel model says who moves up when the displayed size drops without a trade
--   (pessimistic: every such drop is behind us, so we move up only when the displayed size falls below our place;
--   pro-rata: the drop is shared between the orders ahead of and behind us). The latency is the round trip for
--   everything we do: an order fills only on trades received at least that long after we decided, and the hedge buys
--   the other venue's book as it stood that long after the fill. Each cancel model and latency is a separate run with
--   its own orders and capital caps, so one is chosen here. Kind is how the fill happened: touch (a trade at our
--   price, filling us after the queue ahead of us) or through (a trade below our price, which fills us fully). The
--   edges are cents per contract: quoted is the hedged edge when the order was decided, realized is the profit per
--   hedged contract (empty when nothing was hedged). Capital is committed until the market resolves and the yearly
--   return is on it (empty within a day of resolution). Markouts are the resting venue's midpoint 1 s, 10 s and 60 s
--   after the fill minus our price, in cents: negative means the price moved against us, empty means unknown (a
--   recorder gap). Stale means the fill came while a cancel was still landing; uncertain means a suspect book row may
--   be wrong near our price or the hedge's. No rebates or liquidity rewards are counted. Polymarket fills lean low
--   (its trade history averages each order's price, and trades on the NO side have no receive time). Days flagged
--   incomplete are left out unless included (Q9 shows them). Names and rule status come from the pair's latest row in
--   the chosen dates; a pair with no such row stays, with empty names (and drops out of a rule status filter other
--   than all).
-- engines: both
-- short: Maker fills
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
                          FROM pairs pr WHERE pr.date BETWEEN {{from}} AND {{to}}) x WHERE x.rn = 1)
SELECT f.fill_utc, f.date, f.pair_id, p.kalshi_question, p.rule_status, f.maker_venue, f.side, f.kind,
       CAST(round(f.price, 3) AS DECIMAL(18, 3)) AS price,
       CAST(round(f.size, 2) AS DECIMAL(18, 2)) AS size,
       CAST(round(f.quoted_edge_c, 2) AS DECIMAL(18, 2)) AS quoted_edge_c,
       CAST(round(f.realized_edge_c, 2) AS DECIMAL(18, 2)) AS realized_edge_c,
       CAST(round(f.profit, 2) AS DECIMAL(18, 2)) AS profit,
       CAST(round(f.capital, 2) AS DECIMAL(18, 2)) AS capital,
       CAST(round(f.annualized_pct, 1) AS DECIMAL(18, 1)) AS annualized_pct,
       CAST(round(f.markout_1s_c, 2) AS DECIMAL(18, 2)) AS markout_1s_c,
       CAST(round(f.markout_10s_c, 2) AS DECIMAL(18, 2)) AS markout_10s_c,
       CAST(round(f.markout_60s_c, 2) AS DECIMAL(18, 2)) AS markout_60s_c,
       f.stale, f.uncertain
FROM maker_fills_live f
LEFT JOIN p ON p.pair_id = f.pair_id
WHERE f.date BETWEEN {{from}} AND {{to}}
  AND f.cancel_model = {{cancel_model}}
  AND f.latency_ms = CAST({{latency_ms}} AS BIGINT)
  AND ({{pair}} = 'all' OR f.pair_id = {{pair}})
  AND ({{rule_status}} = 'all' OR p.rule_status = {{rule_status}})
  AND ({{maker_venue}} = 'all' OR f.maker_venue = {{maker_venue}})
  AND ({{include_incomplete}} = 'yes' OR f.date NOT IN (SELECT dq.date FROM daily_quality dq WHERE NOT dq.complete))
-- by time, pair, venue and side, then (for fills that still tie) by the remaining columns, as listed
ORDER BY f.fill_utc, f.pair_id, f.maker_venue, f.side, f.date, p.kalshi_question, p.rule_status, f.kind, f.price,
         f.size, f.quoted_edge_c, f.realized_edge_c, f.profit, f.capital, f.annualized_pct, f.markout_1s_c,
         f.markout_10s_c, f.markout_60s_c, f.stale, f.uncertain
