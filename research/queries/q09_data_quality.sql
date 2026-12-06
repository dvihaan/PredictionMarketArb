-- Q9. Data quality per day and venue
-- asks: For each day and venue in the chosen dates: how many hours was the feed up, how many disconnects and recorder
--   restarts were there, what share of book changes (and of best levels) was marked suspect, how many book repairs,
--   how many trades, what share of them has no receive time, and are the day's results complete (and if not, why)?
-- why: Decides which days and pairs to trust before drawing conclusions. This is the one query that always shows the
--   days flagged incomplete: the other questions leave them out unless their "Include incomplete days" filter is yes,
--   and Q10 has no such filter.
-- row: one day and venue
-- data: daily_quality, coverage
-- caveats: Hours with the feed up are 24 minus the minutes from each disconnect or recorder stop to the next reconnect
--   or start; a recorder crash (a start with no stop) is not counted as a hole. Restarts are the recorder's, so both
--   venue rows of a day show the same number. Suspect share is of the day's book changes; the second share counts
--   those whose best level is marked. A share is empty when the day has no book changes (or no trades). Repairs are
--   Polymarket book mismatches repaired from REST or Kalshi resyncs. Reads no books: the counts were made when the day
--   was built.
-- engines: both
-- short: Data quality
-- group: Activity and data
-- tests: none
-- param from: date | From | default: last - 6
-- param to: date | To | default: last
-- param venue: choice(all, kalshi, poly) | Venue | default: all
WITH restarts AS (
  -- the recorder's own starts per day: the same on both venue rows
  SELECT c.date, count(*) AS n
  FROM coverage c
  WHERE c.date BETWEEN {{from}} AND {{to}} AND c.venue = 'recorder' AND c.event = 'started'
  GROUP BY c.date)
SELECT dq.date, dq.venue, dq.markets,
       CAST(round(24 - dq.hole_min / 60.0, 2) AS DECIMAL(18, 2)) AS feed_up_hours,
       dq.disconnects,
       coalesce(r.n, 0) AS restarts,
       CAST(round(100.0 * dq.suspect_rows / nullif(CAST(dq.book_rows AS DOUBLE), 0), 1) AS DECIMAL(18, 1)) AS suspect_pct,
       CAST(round(100.0 * dq.suspect_top_rows / nullif(CAST(dq.book_rows AS DOUBLE), 0), 1) AS DECIMAL(18, 1)) AS suspect_top_pct,
       dq.repairs, dq.trades,
       CAST(round(100.0 * dq.trades_untimed / nullif(CAST(dq.trades AS DOUBLE), 0), 1) AS DECIMAL(18, 1)) AS untimed_pct,
       dq.complete, dq.incomplete_reason
FROM daily_quality dq
LEFT JOIN restarts r ON r.date = dq.date
WHERE dq.date BETWEEN {{from}} AND {{to}} AND ({{venue}} = 'all' OR dq.venue = {{venue}})
ORDER BY dq.date, dq.venue
