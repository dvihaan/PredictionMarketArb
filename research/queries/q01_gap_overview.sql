-- Q1. Gap overview per pair
-- asks: For each pair over the chosen dates: how many hours were recorded with both books current, what share of that
--   time had a positive gap after fees (above the minimum), what share of it was also tradable, what was the largest
--   gap, what was the typical size available at the best prices while the gap was positive, and what share of the time
--   was marked suspect?
-- why: The base rate for claim 1 (gaps exist), and a ranking of which pairs deserve attention. (The fee change can be
--   seen by running it for Nov 16-20 and for Nov 21 on.)
-- row: one pair
-- data: pair_quotes, pairs, daily_quality
-- caveats: Best prices only; the size there can be small (Q3 walks the full books). Time when the recorder was not
--   covering a market is left out, not counted as "no gap"; so are rows marked suspect (a best level may be wrong)
--   unless included, and days flagged incomplete unless included (Q9 shows them). The shares are of that counted time;
--   the suspect share is of all covered time, whatever the suspect filter says. The gap is the chosen direction's, or
--   for both the larger of the two; positive means above the minimum gap; tradable means positive and buying that size
--   profits after Kalshi's round-up and meets Polymarket's minimum (for both, either direction). The largest gap is
--   over all counted time, so it is negative for a pair that never had a gap. The typical size is the time-weighted
--   median (the lower one when even) over the positive time, in the direction with the larger gap. A pair with
--   recorded rows but no counted time stays, with empty shares. Names, family and rule status come from the pair's
--   latest row in the chosen dates.
-- engines: both
-- short: Gap overview
-- group: Taker gaps
-- tests: claim 1
-- param from: date | From | default: last - 6
-- param to: date | To | default: last
-- param rule_status: choice(all, read-close, template-read) | Rule status | default: all
-- param family: family | Family | default: all
-- param direction: choice(both, P_YES+K_NO, P_NO+K_YES) | Direction | default: both
-- param min_gap_c: number(0, 100) | Minimum gap (¢) | default: 0
-- param include_suspect: choice(no, yes) | Include suspect rows | default: no
-- param include_incomplete: choice(no, yes) | Include incomplete days | default: no
WITH p AS (SELECT * FROM (SELECT pr.*, row_number() OVER (PARTITION BY pr.pair_id ORDER BY pr.date DESC) AS rn
                          FROM pairs pr WHERE pr.date BETWEEN {{from}} AND {{to}}) x WHERE x.rn = 1),
-- each row's counted time, the gap and size of the chosen direction (for both: the larger gap, an empty side is
-- -1e9 only to compare) and whether buying there is tradable
r AS (
  SELECT q.pair_id, q.dur_ms, q.covered, q.suspect,
         (q.covered AND ({{include_suspect}} = 'yes' OR NOT q.suspect)) AS counted,
         CASE WHEN {{direction}} = 'P_YES+K_NO' THEN q.gap_pyes_kno_c
              WHEN {{direction}} = 'P_NO+K_YES' THEN q.gap_pno_kyes_c
              WHEN q.gap_pyes_kno_c IS NULL AND q.gap_pno_kyes_c IS NULL THEN NULL
              ELSE greatest(coalesce(q.gap_pyes_kno_c, -1e9), coalesce(q.gap_pno_kyes_c, -1e9)) END AS gap,
         CASE WHEN {{direction}} = 'P_YES+K_NO' THEN q.size_pyes_kno
              WHEN {{direction}} = 'P_NO+K_YES' THEN q.size_pno_kyes
              WHEN coalesce(q.gap_pyes_kno_c, -1e9) >= coalesce(q.gap_pno_kyes_c, -1e9) THEN q.size_pyes_kno
              ELSE q.size_pno_kyes END AS sz,
         CASE WHEN {{direction}} = 'P_YES+K_NO' THEN q.tradable_pyes_kno
              WHEN {{direction}} = 'P_NO+K_YES' THEN q.tradable_pno_kyes
              ELSE (q.gap_pyes_kno_c > {{min_gap_c}} AND q.tradable_pyes_kno)
                OR (q.gap_pno_kyes_c > {{min_gap_c}} AND q.tradable_pno_kyes) END AS tradable
  FROM pair_quotes q
  WHERE q.date BETWEEN {{from}} AND {{to}}
    AND ({{include_incomplete}} = 'yes' OR q.date NOT IN (SELECT dq.date FROM daily_quality dq WHERE NOT dq.complete))),
agg AS (
  SELECT r.pair_id,
         sum(CASE WHEN r.counted THEN r.dur_ms ELSE 0 END) AS t_ms,
         sum(CASE WHEN r.counted AND r.gap > {{min_gap_c}} THEN r.dur_ms ELSE 0 END) AS positive_ms,
         sum(CASE WHEN r.counted AND r.gap > {{min_gap_c}} AND r.tradable THEN r.dur_ms ELSE 0 END) AS tradable_ms,
         max(CASE WHEN r.counted THEN r.gap END) AS max_gap,
         sum(CASE WHEN r.covered THEN r.dur_ms ELSE 0 END) AS covered_ms,
         sum(CASE WHEN r.covered AND r.suspect THEN r.dur_ms ELSE 0 END) AS suspect_ms
  FROM r GROUP BY r.pair_id),
-- exact lower median of the size over the positive time, weighted by duration
src AS (SELECT r.pair_id AS g, r.sz AS x, r.dur_ms AS w FROM r WHERE r.counted AND r.gap > {{min_gap_c}}),
med AS (SELECT g, min(x) AS median_x
        FROM (SELECT g, x, sum(w) OVER (PARTITION BY g ORDER BY x ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS cum_w,
                     sum(w) OVER (PARTITION BY g) AS tot_w
              FROM src WHERE x IS NOT NULL AND w > 0) s
        WHERE 2 * s.cum_w >= s.tot_w GROUP BY g)
SELECT a.pair_id, p.kalshi_question, p.family, p.rule_status,
       CAST(round(a.t_ms / 3600000.0, 2) AS DECIMAL(18, 2)) AS hours_covered,
       CAST(round(100.0 * a.positive_ms / nullif(a.t_ms, 0), 1) AS DECIMAL(18, 1)) AS positive_pct,
       CAST(round(100.0 * a.tradable_ms / nullif(a.t_ms, 0), 1) AS DECIMAL(18, 1)) AS tradable_pct,
       CAST(round(a.max_gap, 2) AS DECIMAL(18, 2)) AS max_gap_c,
       CAST(round(m.median_x, 0) AS DECIMAL(18, 0)) AS typical_size,
       CAST(round(100.0 * a.suspect_ms / nullif(a.covered_ms, 0), 1) AS DECIMAL(18, 1)) AS suspect_pct
FROM agg a
LEFT JOIN p ON p.pair_id = a.pair_id
LEFT JOIN med m ON m.g = a.pair_id
WHERE ({{rule_status}} = 'all' OR p.rule_status = {{rule_status}})
  AND ({{family}} = 'all' OR p.family = {{family}})
ORDER BY positive_pct DESC NULLS LAST, a.pair_id
