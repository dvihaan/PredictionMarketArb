-- Q8. Market activity
-- asks: For each pair, day and venue in the chosen dates: how many trades, contracts and dollars of volume, what was
--   the typical bid-ask spread on the YES side, and what share of the time did the book have both a YES and a NO bid?
-- why: How much money a pair could absorb. Maker fills come from other people's trades; a market that trades $50 a day
--   can't fill $1,000 of bids.
-- row: one pair, day and venue
-- data: trades, pair_quotes, pairs, daily_quality
-- caveats: A trade belongs to the pair whose Kalshi ticker (Kalshi trades) or Polymarket YES token (Polymarket trades)
--   on the same day is the trade's market; trades of any other market are not shown. Dollar volume is the contracts
--   times the price the taker paid: the YES price for a taker buying YES, one minus it for one selling YES. The spread
--   is the YES offer (one minus the best NO bid) minus the best YES bid, in cents, as a median over time (the lower one
--   when even) of the counted time with both bids; the share is the time with both bids over the counted time. Counted
--   time is Q1's: the recorder was covering the market, rows marked suspect (a best level may be wrong) are left out
--   unless included, and so are days flagged incomplete (Q9 shows them; their trades can be missing, too). The spread
--   and the share are empty for a pair, day and venue that has trades but no counted time; the counts are 0 for one
--   that has counted time but no trades; one with neither has no row. Names come from the pair's latest row in the
--   chosen dates.
-- engines: both
-- short: Market activity
-- group: Activity and data
-- tests: claim 2
-- param from: date | From | default: last - 6
-- param to: date | To | default: last
-- param pair: pair | Pair | default: all
-- param venue: choice(all, kalshi, poly) | Venue | default: all
-- param include_suspect: choice(no, yes) | Include suspect rows | default: no
-- param include_incomplete: choice(no, yes) | Include incomplete days | default: no
WITH p AS (SELECT * FROM (SELECT pr.*, row_number() OVER (PARTITION BY pr.pair_id ORDER BY pr.date DESC) AS rn
                          FROM pairs pr WHERE pr.date BETWEEN {{from}} AND {{to}}) x WHERE x.rn = 1),
-- each day's trades of each venue, matched to the pair whose market that day it was
tm AS (
  SELECT t.date, pr.pair_id, t.venue, t.size, t.yes_price, t.taker
  FROM trades t
  JOIN pairs pr ON pr.date = t.date AND pr.date BETWEEN {{from}} AND {{to}} AND pr.kalshi_ticker = t.market
  WHERE t.date BETWEEN {{from}} AND {{to}} AND t.venue = 'kalshi'
  UNION ALL
  SELECT t.date, pr.pair_id, t.venue, t.size, t.yes_price, t.taker
  FROM trades t
  JOIN pairs pr ON pr.date = t.date AND pr.date BETWEEN {{from}} AND {{to}} AND pr.poly_yes_token = t.market
  WHERE t.date BETWEEN {{from}} AND {{to}} AND t.venue = 'poly'),
-- contracts and dollars are summed as exact decimals: a sum of doubles depends on the order the engine adds in, which
-- differs between engines and can flip a rounded digit
tr AS (
  SELECT m.date, m.pair_id, m.venue, count(*) AS trades, sum(CAST(m.size AS DECIMAL(38, 12))) AS contracts,
         sum(CAST(m.size * CASE WHEN m.taker = 'buy_yes' THEN m.yes_price
                                WHEN m.taker = 'sell_yes' THEN 1 - m.yes_price END AS DECIMAL(38, 12))) AS dollars
  FROM tm m
  WHERE ({{pair}} = 'all' OR m.pair_id = {{pair}})
    AND ({{venue}} = 'all' OR m.venue = {{venue}})
    AND ({{include_incomplete}} = 'yes' OR m.date NOT IN (SELECT dq.date FROM daily_quality dq WHERE NOT dq.complete))
  GROUP BY m.date, m.pair_id, m.venue),
-- the counted time of each pair, with each venue's best YES and NO bids on its own line
c AS (
  SELECT q.date, q.pair_id, q.dur_ms, q.k_yes_bid, q.k_no_bid, q.p_yes_bid, q.p_no_bid
  FROM pair_quotes q
  WHERE q.date BETWEEN {{from}} AND {{to}}
    AND q.covered AND ({{include_suspect}} = 'yes' OR NOT q.suspect)
    AND ({{pair}} = 'all' OR q.pair_id = {{pair}})
    AND ({{include_incomplete}} = 'yes' OR q.date NOT IN (SELECT dq.date FROM daily_quality dq WHERE NOT dq.complete))),
r AS (
  SELECT c.date, c.pair_id, 'kalshi' AS venue, c.dur_ms, c.k_yes_bid AS yes_bid, c.k_no_bid AS no_bid
  FROM c WHERE {{venue}} = 'all' OR {{venue}} = 'kalshi'
  UNION ALL
  SELECT c.date, c.pair_id, 'poly' AS venue, c.dur_ms, c.p_yes_bid AS yes_bid, c.p_no_bid AS no_bid
  FROM c WHERE {{venue}} = 'all' OR {{venue}} = 'poly'),
qt AS (
  SELECT r.date, r.pair_id, r.venue, sum(r.dur_ms) AS counted_ms,
         sum(CASE WHEN r.yes_bid IS NOT NULL AND r.no_bid IS NOT NULL THEN r.dur_ms ELSE 0 END) AS both_ms
  FROM r GROUP BY r.date, r.pair_id, r.venue),
-- exact lower median of the spread (cents) over the time with both bids, weighted by duration
src AS (
  SELECT r.date, r.pair_id, r.venue, 100 * ((1 - r.no_bid) - r.yes_bid) AS x, r.dur_ms AS w
  FROM r WHERE r.yes_bid IS NOT NULL AND r.no_bid IS NOT NULL),
med AS (
  SELECT s.date, s.pair_id, s.venue, min(s.x) AS median_x
  FROM (SELECT g.date, g.pair_id, g.venue, g.x,
               sum(g.w) OVER (PARTITION BY g.date, g.pair_id, g.venue ORDER BY g.x
                              ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS cum_w,
               sum(g.w) OVER (PARTITION BY g.date, g.pair_id, g.venue) AS tot_w
        FROM src g WHERE g.x IS NOT NULL AND g.w > 0) s
  WHERE 2 * s.cum_w >= s.tot_w GROUP BY s.date, s.pair_id, s.venue),
j AS (
  SELECT coalesce(tr.date, qt.date) AS date, coalesce(tr.pair_id, qt.pair_id) AS pair_id,
         coalesce(tr.venue, qt.venue) AS venue, coalesce(tr.trades, 0) AS trades,
         coalesce(tr.contracts, 0) AS contracts, coalesce(tr.dollars, 0) AS dollars, qt.counted_ms, qt.both_ms
  FROM tr
  FULL OUTER JOIN qt ON qt.date = tr.date AND qt.pair_id = tr.pair_id AND qt.venue = tr.venue)
SELECT j.date, j.pair_id, j.venue, p.kalshi_question, j.trades,
       CAST(round(j.contracts, 2) AS DECIMAL(18, 2)) AS contracts,
       CAST(round(j.dollars, 2) AS DECIMAL(18, 2)) AS dollar_volume,
       CAST(round(m.median_x, 2) AS DECIMAL(18, 2)) AS typical_spread_c,
       CAST(round(100.0 * j.both_ms / nullif(j.counted_ms, 0), 1) AS DECIMAL(18, 1)) AS both_sides_pct
FROM j
LEFT JOIN p ON p.pair_id = j.pair_id
LEFT JOIN med m ON m.date = j.date AND m.pair_id = j.pair_id AND m.venue = j.venue
ORDER BY j.date, j.pair_id, j.venue
