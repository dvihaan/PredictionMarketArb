-- Q2. Gap by minute for one pair
-- asks: For one pair, minute by minute: how many seconds were recorded, what was the largest gap after fees in each
--   direction and the size at the best prices when it was largest, and how many times did each venue's best price
--   change?
-- why: Shows when gaps open: news, time of day, or right after one venue moved. Patterns here suggest explanations to
--   test. It is also the data the later chart will draw.
-- row: one minute (UTC) with recorded time
-- data: pair_quotes, daily_quality
-- caveats: Best prices only. A state that lasts several minutes counts in each minute it covers, for the seconds it
--   covers there; a minute with no recorded time (a coverage hole, or only suspect rows) is left out, not shown as "no
--   gap". Rows marked suspect (a best level may be wrong) are left out unless included, and so are days flagged
--   incomplete (Q9 shows them). The size is that of the row with the largest gap in the minute (the larger size if
--   several rows tie). A price change is a row that starts in the minute where that venue changed and its best price
--   is 0 ms old; it is counted in the minute the row starts, not in the later minutes it lasts. Both directions are
--   always shown. The pair is required; the dates default to the latest day with results.
-- engines: both
-- short: Gap by minute
-- group: Taker gaps
-- tests: claim 1
-- param pair: pair | Pair | default:
-- param from: date | From | default: last
-- param to: date | To | default: last
-- param include_suspect: choice(no, yes) | Include suspect rows | default: no
-- param include_incomplete: choice(no, yes) | Include incomplete days | default: no
WITH digits AS (SELECT d FROM (VALUES (0), (1), (2), (3), (4), (5), (6), (7), (8), (9)) AS t(d)),
minutes AS (SELECT a.d + 10 * b.d + 100 * c.d + 1000 * e.d AS m FROM digits a, digits b, digits c, digits e
            WHERE a.d + 10 * b.d + 100 * c.d + 1000 * e.d < 1440),
-- the counted rows of the pair, each with its start in ms of the day (rows never cross midnight)
r AS (
  SELECT q.date, q.ts_ms % 86400000 AS s, q.dur_ms, q.changed_venue, q.k_age_ms, q.p_age_ms,
         q.gap_pyes_kno_c AS g1, q.size_pyes_kno AS s1, q.gap_pno_kyes_c AS g2, q.size_pno_kyes AS s2
  FROM pair_quotes q
  WHERE q.date BETWEEN {{from}} AND {{to}} AND q.pair_id = {{pair}}
    AND q.covered AND ({{include_suspect}} = 'yes' OR NOT q.suspect)
    AND ({{include_incomplete}} = 'yes' OR q.date NOT IN (SELECT dq.date FROM daily_quality dq WHERE NOT dq.complete))),
-- one line per row and minute it overlaps (a row with no length overlaps none): the ms of the row inside the minute,
-- and the largest gap of that minute
ov AS (
  SELECT r.date, mi.m,
         least(r.s + r.dur_ms, 60000 * (mi.m + 1)) - greatest(r.s, 60000 * mi.m) AS ms,
         (r.s >= 60000 * mi.m) AS starts_here,
         r.changed_venue, r.k_age_ms, r.p_age_ms, r.g1, r.s1, r.g2, r.s2,
         max(r.g1) OVER (PARTITION BY r.date, mi.m) AS g1_top,
         max(r.g2) OVER (PARTITION BY r.date, mi.m) AS g2_top
  FROM r JOIN minutes mi ON r.dur_ms > 0 AND r.s < 60000 * (mi.m + 1) AND r.s + r.dur_ms > 60000 * mi.m),
per_minute AS (
  SELECT ov.date, ov.m, sum(ov.ms) AS ms,
         max(ov.g1) AS g1_max, max(CASE WHEN ov.g1 = ov.g1_top THEN ov.s1 END) AS s1_at_max,
         max(ov.g2) AS g2_max, max(CASE WHEN ov.g2 = ov.g2_top THEN ov.s2 END) AS s2_at_max,
         count(CASE WHEN ov.starts_here AND ov.changed_venue = 'kalshi' AND ov.k_age_ms = 0 THEN 1 END) AS kalshi_changes,
         count(CASE WHEN ov.starts_here AND ov.changed_venue = 'poly' AND ov.p_age_ms = 0 THEN 1 END) AS poly_changes
  FROM ov GROUP BY ov.date, ov.m)
SELECT pm.date || ' ' || lpad(CAST(CAST(floor(pm.m / 60.0) AS INTEGER) AS VARCHAR), 2, '0') || ':'
       || lpad(CAST(pm.m % 60 AS VARCHAR), 2, '0') AS minute_utc,
       CAST(round(pm.ms / 1000.0, 1) AS DECIMAL(18, 1)) AS covered_s,
       CAST(round(pm.g1_max, 2) AS DECIMAL(18, 2)) AS max_gap_pyes_kno_c,
       CAST(round(pm.g2_max, 2) AS DECIMAL(18, 2)) AS max_gap_pno_kyes_c,
       CAST(round(pm.s1_at_max, 0) AS DECIMAL(18, 0)) AS size_at_max_pyes_kno,
       CAST(round(pm.s2_at_max, 0) AS DECIMAL(18, 0)) AS size_at_max_pno_kyes,
       pm.kalshi_changes AS kalshi_price_changes,
       pm.poly_changes AS poly_price_changes
FROM per_minute pm
ORDER BY minute_utc
