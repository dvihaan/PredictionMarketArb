-- Q6. Which venue moves first
-- asks: For each pair and each leading venue, when that venue's YES price moved by at least the minimum, how often did
--   the other venue move the same way within 1 s, 10 s and 60 s, what was the typical delay of those that followed
--   within 60 s, and how often did the other venue not follow within 60 s?
-- why: Shows where prices are set. A taker's gap opens when the leading venue moves and the slower one has not yet. A
--   maker's bid resting on the slower venue gets hit by traders reacting to the leader's move, which is the "price
--   moved against us after the fill" seen in the maker results.
-- row: one pair and leading venue
-- data: pair_quotes, pairs, daily_quality
-- caveats: A venue's price is its YES midpoint: its best YES bid plus its YES offer (1 minus its best NO bid), halved.
--   It is empty if either side is missing, outside covered time, or on a row marked suspect (a best level may be
--   wrong). A move is a row where that venue changed and its midpoint differs from its midpoint on the pair's previous
--   row by at least the minimum (a 1 cent tick on one side of a book moves the midpoint by half a cent); small moves
--   that add up are not moves. Followed within W means the other venue's first move in the same direction strictly
--   after the move comes within W, so a move in the same millisecond is not a follow, and the other direction is not
--   either. The shares are of the moves whose window is known: a window that runs into a coverage hole, a row marked
--   suspect, or past the end of the data before a follow is unknown and left out of that window's share (the count of
--   known 60 s windows is shown). A follow first seen after a hole or a suspect stretch counts as followed at the time
--   it was seen, so its delay can be longer than the real one. The typical delay is the median (the lower one when
--   even) over the moves followed within 60 s, each counting once. All times are our receive times (the recorder is in
--   Ohio, Polymarket's servers in London), which favors Kalshi by a few tens of milliseconds. Days flagged incomplete
--   are left out unless included (Q9 shows them). Names come from the pair's latest row in the chosen dates.
-- engines: both
-- short: Who moves first
-- group: Quotes
-- tests: claim 2
-- param from: date | From | default: last - 6
-- param to: date | To | default: last
-- param pair: pair | Pair | default: all
-- param min_move_c: number(0.1, 10) | Minimum move (¢) | default: 0.5
-- param include_incomplete: choice(no, yes) | Include incomplete days | default: no
WITH p AS (SELECT * FROM (SELECT pr.*, row_number() OVER (PARTITION BY pr.pair_id ORDER BY pr.date DESC) AS rn
                          FROM pairs pr WHERE pr.date BETWEEN {{from}} AND {{to}}) x WHERE x.rn = 1),
-- every row of the chosen pairs with each venue's YES midpoint, empty unless the row is covered, not suspect and has
-- both bids of that venue
r AS (
  SELECT q.pair_id, q.ts_ms, q.dur_ms, q.covered, q.suspect, q.changed_venue,
         CASE WHEN q.covered AND NOT q.suspect AND q.k_yes_bid IS NOT NULL AND q.k_no_bid IS NOT NULL
              THEN (q.k_yes_bid + 1 - q.k_no_bid) / 2.0 END AS k_mid,
         CASE WHEN q.covered AND NOT q.suspect AND q.p_yes_bid IS NOT NULL AND q.p_no_bid IS NOT NULL
              THEN (q.p_yes_bid + 1 - q.p_no_bid) / 2.0 END AS p_mid
  FROM pair_quotes q
  WHERE q.date BETWEEN {{from}} AND {{to}} AND ({{pair}} = 'all' OR q.pair_id = {{pair}})
    AND ({{include_incomplete}} = 'yes' OR q.date NOT IN (SELECT dq.date FROM daily_quality dq WHERE NOT dq.complete))),
-- each row's midpoints on the pair's previous row (ordered by time, length, venue, so rows of one millisecond always
-- come in the same order)
m AS (
  SELECT r.*,
         lag(r.k_mid) OVER (PARTITION BY r.pair_id ORDER BY r.ts_ms, r.dur_ms, r.changed_venue) AS k_prev,
         lag(r.p_mid) OVER (PARTITION BY r.pair_id ORDER BY r.ts_ms, r.dur_ms, r.changed_venue) AS p_prev
  FROM r),
-- the change of the midpoint of the venue that changed (empty when either midpoint is), and from it the move: its
-- venue (empty for a row that is no move) and direction (1 up, -1 down). 1e-9 absorbs rounding in the prices
mv AS (
  SELECT c.pair_id, c.ts_ms, c.dur_ms, c.covered, c.suspect,
         CASE WHEN abs(c.d) >= {{min_move_c}} / 100.0 - 1e-9 THEN c.changed_venue END AS venue,
         CASE WHEN c.d > 0 THEN 1 ELSE -1 END AS dir
  FROM (SELECT m.pair_id, m.ts_ms, m.dur_ms, m.covered, m.suspect, m.changed_venue,
               CASE WHEN m.changed_venue = 'kalshi' THEN m.k_mid - m.k_prev
                    WHEN m.changed_venue = 'poly' THEN m.p_mid - m.p_prev END AS d
        FROM m) c),
-- for each row: the first move of each venue and direction strictly after it (rows of the same millisecond are not
-- after it), the first row strictly after it that is not covered or is suspect (a suspect row has no midpoint, so what
-- the other venue does there cannot be seen: like a hole), and where the pair's data ends. Each "first strictly after"
-- looks back along the time-reversed order (ORDER BY ... DESC, frame up to 1 PRECEDING) rather than forward from
-- 1 FOLLOWING: the same rows, but Athena recomputes a frame whose start moves with each row, which is quadratic per partition.
f AS (
  SELECT mv.pair_id, mv.ts_ms, mv.venue, mv.dir,
         min(CASE WHEN mv.venue = 'kalshi' AND mv.dir = 1 THEN mv.ts_ms END)
           OVER (PARTITION BY mv.pair_id ORDER BY mv.ts_ms DESC RANGE BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS k_up,
         min(CASE WHEN mv.venue = 'kalshi' AND mv.dir = -1 THEN mv.ts_ms END)
           OVER (PARTITION BY mv.pair_id ORDER BY mv.ts_ms DESC RANGE BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS k_down,
         min(CASE WHEN mv.venue = 'poly' AND mv.dir = 1 THEN mv.ts_ms END)
           OVER (PARTITION BY mv.pair_id ORDER BY mv.ts_ms DESC RANGE BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS p_up,
         min(CASE WHEN mv.venue = 'poly' AND mv.dir = -1 THEN mv.ts_ms END)
           OVER (PARTITION BY mv.pair_id ORDER BY mv.ts_ms DESC RANGE BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS p_down,
         min(CASE WHEN NOT mv.covered OR mv.suspect THEN mv.ts_ms END)
           OVER (PARTITION BY mv.pair_id ORDER BY mv.ts_ms DESC RANGE BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS next_hole,
         max(mv.ts_ms + mv.dur_ms) OVER (PARTITION BY mv.pair_id) AS data_end
  FROM mv),
-- the moves, each with the other venue's first move the same way after it (empty for none)
follows AS (
  SELECT f.pair_id, f.venue AS leader, f.ts_ms, f.next_hole, f.data_end,
         CASE WHEN f.venue = 'kalshi' AND f.dir = 1 THEN f.p_up
              WHEN f.venue = 'kalshi' THEN f.p_down
              WHEN f.dir = 1 THEN f.k_up
              ELSE f.k_down END AS follow_ms
  FROM f WHERE f.venue IS NOT NULL),
-- per window W: 1 if followed within W (the follow is at most W after), else 0 if the window lies inside the data
-- and before the next hole (known, not followed), else empty (unknown)
w AS (
  SELECT l.pair_id, l.leader,
         CASE WHEN l.follow_ms <= l.ts_ms + 1000 THEN 1
              WHEN l.ts_ms + 1000 <= l.data_end AND (l.next_hole IS NULL OR l.ts_ms + 1000 <= l.next_hole) THEN 0
         END AS f1,
         CASE WHEN l.follow_ms <= l.ts_ms + 10000 THEN 1
              WHEN l.ts_ms + 10000 <= l.data_end AND (l.next_hole IS NULL OR l.ts_ms + 10000 <= l.next_hole) THEN 0
         END AS f10,
         CASE WHEN l.follow_ms <= l.ts_ms + 60000 THEN 1
              WHEN l.ts_ms + 60000 <= l.data_end AND (l.next_hole IS NULL OR l.ts_ms + 60000 <= l.next_hole) THEN 0
         END AS f60,
         CASE WHEN l.follow_ms <= l.ts_ms + 60000 THEN l.follow_ms - l.ts_ms END AS delay_ms
  FROM follows l),
-- per pair and leading venue: the moves, and per window how many are known and how many were followed
agg AS (
  SELECT w.pair_id, w.leader, count(*) AS moves,
         count(w.f1) AS known_1s, sum(w.f1) AS followed_1s,
         count(w.f10) AS known_10s, sum(w.f10) AS followed_10s,
         count(w.f60) AS known_60s, sum(w.f60) AS followed_60s
  FROM w GROUP BY w.pair_id, w.leader),
-- exact lower median of the delay of the moves followed within 60 s, unweighted
src AS (SELECT w.pair_id, w.leader, w.delay_ms AS x, 1 AS wt FROM w),
med AS (SELECT pair_id, leader, min(x) AS median_x
        FROM (SELECT pair_id, leader, x,
                     sum(wt) OVER (PARTITION BY pair_id, leader ORDER BY x ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS cum_w,
                     sum(wt) OVER (PARTITION BY pair_id, leader) AS tot_w
              FROM src WHERE x IS NOT NULL AND wt > 0) s
        WHERE 2 * s.cum_w >= s.tot_w GROUP BY pair_id, leader)
SELECT a.pair_id, p.kalshi_question, a.leader, a.moves, a.known_60s,
       CAST(round(100.0 * a.followed_1s / nullif(a.known_1s, 0), 1) AS DECIMAL(18, 1)) AS followed_1s_pct,
       CAST(round(100.0 * a.followed_10s / nullif(a.known_10s, 0), 1) AS DECIMAL(18, 1)) AS followed_10s_pct,
       CAST(round(100.0 * a.followed_60s / nullif(a.known_60s, 0), 1) AS DECIMAL(18, 1)) AS followed_60s_pct,
       CAST(round(md.median_x, 0) AS DECIMAL(18, 0)) AS median_delay_ms,
       CAST(round(100.0 * (a.known_60s - a.followed_60s) / nullif(a.known_60s, 0), 1) AS DECIMAL(18, 1)) AS not_followed_60s_pct
FROM agg a
LEFT JOIN p ON p.pair_id = a.pair_id
LEFT JOIN med md ON md.pair_id = a.pair_id AND md.leader = a.leader
ORDER BY a.pair_id, a.leader
