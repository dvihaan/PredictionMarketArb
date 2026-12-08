-- Q11. Early exits
-- asks: For each pair, of the moments in the chosen dates when a tradable gap above the minimum opened (entries), what
--   share could have been closed again before settlement, selling both legs at the best bids for at least the
--   round-trip target, within 1 hour, within 1 day and by the end of the chosen dates; how long that typically took;
--   what the round trip typically made per contract, and the best round trip seen later; against the gap at entry and
--   its return per year if held to settlement?
-- why: Holding to settlement locks in the gap but ties up the capital until the event, which is what sinks the
--   long-dated pairs against the T-bill. Closing early once the venues converge frees it. This shows which pairs
--   converge, and how fast.
-- row: one pair
-- data: pair_quotes, pairs, daily_quality
-- caveats: Best prices only, per contract: the size at the exit can be smaller than at the entry, and Kalshi's fee
--   round-up per order and Polymarket's minimum are not applied to the exit. Selling a leg at its best bid is the same
--   trade as buying the other side at its offer, so closing a position is buying the opposite direction: its gap (after
--   both venues' fees) is what the exit adds, and the round trip is the gap at entry plus the opposite gap at the exit.
--   An entry is the first row of a run of rows that are covered, not suspect, have a gap above the minimum in the
--   direction and are tradable (as in Q1); a hole, a suspect row or a row without that gap ends the run, so a gap that
--   reopens is a new entry, held on its own. With direction both, entries in either direction are counted, each closed
--   in its opposite. The exit is the first covered, not suspect row strictly after the entry (a later millisecond)
--   whose opposite gap brings the round trip to the target or more; time in holes and suspect rows is held through,
--   unseen. The look-ahead ends with the chosen dates, so entries near the end show as not closed: choose a wide range.
--   A window of 1 hour or 1 day is known when the entry closed within it or the pair's data runs past its end; its
--   share is of the known ones (their counts are shown); the share closed is of all entries. Typical is the median (the
--   lower one when even), each entry counting once: the hours to close and the round trip over the closed entries, the
--   best round trip over the entries with a later covered row (the gap at entry plus the best opposite gap after it,
--   whether or not it reached the target), and the hold return over the entries with an expected resolution date
--   (gap / cost per year to that date, as in the episodes). Days flagged incomplete are left out unless included (Q9
--   shows them). Names, rule status and the expected resolution come from the pair's latest row in the chosen dates.
-- engines: both
-- short: Early exits
-- group: Taker gaps
-- tests: claim 2
-- param from: date | From | default: last - 6
-- param to: date | To | default: last
-- param pair: pair | Pair | default: all
-- param rule_status: choice(all, read-close, template-read) | Rule status | default: all
-- param direction: choice(both, P_YES+K_NO, P_NO+K_YES) | Direction | default: both
-- param min_gap_c: number(0, 100) | Minimum gap at entry (¢) | default: 0.5
-- param target_c: number(-50, 50) | Round-trip target (¢) | default: 0
-- param include_incomplete: choice(no, yes) | Include incomplete days | default: no
WITH p AS (SELECT * FROM (SELECT pr.*, row_number() OVER (PARTITION BY pr.pair_id ORDER BY pr.date DESC) AS rn
                          FROM pairs pr WHERE pr.date BETWEEN {{from}} AND {{to}}) x WHERE x.rn = 1),
b AS (
  SELECT q.* FROM pair_quotes q
  WHERE q.date BETWEEN {{from}} AND {{to}} AND ({{pair}} = 'all' OR q.pair_id = {{pair}})
    AND ({{include_incomplete}} = 'yes' OR q.date NOT IN (SELECT dq.date FROM daily_quality dq WHERE NOT dq.complete))),
-- every row once per chosen direction: the direction's gap, tradable flag and return per year (the entry side), the
-- opposite direction's gap (the exit side), whether the row counts (covered, not suspect) and the hour it starts in
r AS (
  SELECT b.pair_id, b.ts_ms, b.dur_ms, b.changed_venue, 'P_YES+K_NO' AS direction,
         (b.covered AND NOT coalesce(b.suspect, false)) AS counted, b.gap_pyes_kno_c AS g_in,
         b.tradable_pyes_kno AS tradable, b.ann_pyes_kno_pct AS ann, b.gap_pno_kyes_c AS g_out
  FROM b WHERE {{direction}} <> 'P_NO+K_YES'
  UNION ALL
  SELECT b.pair_id, b.ts_ms, b.dur_ms, b.changed_venue, 'P_NO+K_YES' AS direction,
         (b.covered AND NOT coalesce(b.suspect, false)) AS counted, b.gap_pno_kyes_c AS g_in,
         b.tradable_pno_kyes AS tradable, b.ann_pno_kyes_pct AS ann, b.gap_pyes_kno_c AS g_out
  FROM b WHERE {{direction}} <> 'P_YES+K_NO'),
o AS (
  SELECT r.*, CAST(floor(r.ts_ms / 3600000.0) AS BIGINT) AS h,
         coalesce(r.counted AND r.g_in > {{min_gap_c}} AND r.tradable, false) AS open_now
  FROM r),
-- per row: its place among the pair and direction's rows (by time, length and venue, so rows of one millisecond always
-- come in the same order), whether the row before it was open, the best opposite gap on any counted row strictly
-- after it (looked up backwards: R22), and where the pair's data ends
s AS (
  SELECT o.*,
         row_number() OVER (PARTITION BY o.pair_id, o.direction
                            ORDER BY o.ts_ms, o.dur_ms, o.changed_venue NULLS LAST) AS rn,
         lag(o.open_now) OVER (PARTITION BY o.pair_id, o.direction
                               ORDER BY o.ts_ms, o.dur_ms, o.changed_venue NULLS LAST) AS open_before,
         max(CASE WHEN o.counted THEN o.g_out END)
           OVER (PARTITION BY o.pair_id, o.direction ORDER BY o.ts_ms DESC
                 RANGE BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS best_out,
         max(o.ts_ms + o.dur_ms) OVER (PARTITION BY o.pair_id) AS data_end
  FROM o),
-- the entries: the first open row of each run, with the opposite gap an exit needs. 1e-9 absorbs rounding in the gaps
e AS (
  SELECT s.pair_id, s.direction, s.rn, s.ts_ms, s.h, s.g_in, s.ann, s.best_out, s.data_end,
         {{target_c}} - s.g_in - 1e-9 AS need
  FROM s WHERE s.open_now AND NOT coalesce(s.open_before, false)),
-- the rows an exit can happen at, and the best opposite gap of each pair, direction and hour
x AS (SELECT s.pair_id, s.direction, s.ts_ms, s.h, s.g_out FROM s WHERE s.counted AND s.g_out IS NOT NULL),
hx AS (SELECT x.pair_id, x.direction, x.h, max(x.g_out) AS best FROM x GROUP BY x.pair_id, x.direction, x.h),
-- the first exit of each entry that ever reaches what it needs: in its own hour if one comes there, else in the first
-- later hour whose best opposite gap reaches it (an exact lookup in two steps, so no entry is joined to every later row)
own AS (
  SELECT e.pair_id, e.direction, e.rn, min(x.ts_ms) AS exit_ms
  FROM e JOIN x ON x.pair_id = e.pair_id AND x.direction = e.direction AND x.h = e.h
  WHERE e.best_out >= e.need AND x.ts_ms > e.ts_ms AND x.g_out >= e.need
  GROUP BY e.pair_id, e.direction, e.rn),
nh AS (
  SELECT e.pair_id, e.direction, e.rn, min(hx.h) AS exit_h
  FROM e
  LEFT JOIN own ON own.pair_id = e.pair_id AND own.direction = e.direction AND own.rn = e.rn
  JOIN hx ON hx.pair_id = e.pair_id AND hx.direction = e.direction AND hx.h > e.h
  WHERE e.best_out >= e.need AND own.exit_ms IS NULL AND hx.best >= e.need
  GROUP BY e.pair_id, e.direction, e.rn),
later AS (
  SELECT e.pair_id, e.direction, e.rn, min(x.ts_ms) AS exit_ms
  FROM nh
  JOIN e ON e.pair_id = nh.pair_id AND e.direction = nh.direction AND e.rn = nh.rn
  JOIN x ON x.pair_id = nh.pair_id AND x.direction = nh.direction AND x.h = nh.exit_h
  WHERE x.g_out >= e.need
  GROUP BY e.pair_id, e.direction, e.rn),
ex AS (
  SELECT e.*, coalesce(own.exit_ms, later.exit_ms) AS exit_ms
  FROM e
  LEFT JOIN own ON own.pair_id = e.pair_id AND own.direction = e.direction AND own.rn = e.rn
  LEFT JOIN later ON later.pair_id = e.pair_id AND later.direction = e.direction AND later.rn = e.rn),
-- each entry with the opposite gap at its exit: the best of the counted rows of that millisecond (they can differ)
f AS (
  SELECT ex.pair_id, ex.direction, ex.rn, ex.ts_ms, ex.g_in, ex.ann, ex.best_out, ex.data_end, ex.exit_ms,
         max(x.g_out) AS exit_out
  FROM ex
  LEFT JOIN x ON x.pair_id = ex.pair_id AND x.direction = ex.direction AND x.ts_ms = ex.exit_ms
  GROUP BY ex.pair_id, ex.direction, ex.rn, ex.ts_ms, ex.g_in, ex.ann, ex.best_out, ex.data_end, ex.exit_ms),
agg AS (
  SELECT f.pair_id, count(*) AS entries, count(f.exit_ms) AS closed,
         count(CASE WHEN f.exit_ms <= f.ts_ms + 3600000 OR f.ts_ms + 3600000 <= f.data_end THEN 1 END) AS known_1h,
         count(CASE WHEN f.exit_ms <= f.ts_ms + 3600000 THEN 1 END) AS closed_1h,
         count(CASE WHEN f.exit_ms <= f.ts_ms + 86400000 OR f.ts_ms + 86400000 <= f.data_end THEN 1 END) AS known_1d,
         count(CASE WHEN f.exit_ms <= f.ts_ms + 86400000 THEN 1 END) AS closed_1d
  FROM f GROUP BY f.pair_id),
-- exact lower medians, unweighted, per pair and measure: 1 gap at entry, 2 hold return, 3 hours to close, 4 round
-- trip, 5 best round trip
src AS (
  SELECT f.pair_id AS g, 1 AS k, f.g_in AS x FROM f
  UNION ALL SELECT f.pair_id, 2, f.ann FROM f
  UNION ALL SELECT f.pair_id, 3, (f.exit_ms - f.ts_ms) / 3600000.0 FROM f
  UNION ALL SELECT f.pair_id, 4, f.g_in + f.exit_out FROM f
  UNION ALL SELECT f.pair_id, 5, f.g_in + f.best_out FROM f),
med AS (SELECT g, k, min(x) AS median_x
        FROM (SELECT g, k, x,
                     sum(1) OVER (PARTITION BY g, k ORDER BY x ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS cum_w,
                     sum(1) OVER (PARTITION BY g, k) AS tot_w
              FROM src WHERE x IS NOT NULL) s
        WHERE 2 * s.cum_w >= s.tot_w GROUP BY g, k)
SELECT a.pair_id, p.kalshi_question, p.rule_status, p.est_resolution, a.entries,
       CAST(round(m1.median_x, 2) AS DECIMAL(18, 2)) AS typical_entry_gap_c,
       CAST(round(m2.median_x, 1) AS DECIMAL(18, 1)) AS typical_hold_return_pct,
       a.known_1h,
       CAST(round(100.0 * a.closed_1h / nullif(a.known_1h, 0), 1) AS DECIMAL(18, 1)) AS closed_1h_pct,
       a.known_1d,
       CAST(round(100.0 * a.closed_1d / nullif(a.known_1d, 0), 1) AS DECIMAL(18, 1)) AS closed_1d_pct,
       CAST(round(100.0 * a.closed / nullif(a.entries, 0), 1) AS DECIMAL(18, 1)) AS closed_pct,
       CAST(round(m3.median_x, 2) AS DECIMAL(18, 2)) AS typical_hours_to_close,
       CAST(round(m4.median_x, 2) AS DECIMAL(18, 2)) AS typical_round_trip_c,
       CAST(round(m5.median_x, 2) AS DECIMAL(18, 2)) AS typical_best_c
FROM agg a
LEFT JOIN p ON p.pair_id = a.pair_id
LEFT JOIN med m1 ON m1.g = a.pair_id AND m1.k = 1
LEFT JOIN med m2 ON m2.g = a.pair_id AND m2.k = 2
LEFT JOIN med m3 ON m3.g = a.pair_id AND m3.k = 3
LEFT JOIN med m4 ON m4.g = a.pair_id AND m4.k = 4
LEFT JOIN med m5 ON m5.g = a.pair_id AND m5.k = 5
WHERE ({{rule_status}} = 'all' OR p.rule_status = {{rule_status}})
ORDER BY a.entries DESC, a.pair_id
