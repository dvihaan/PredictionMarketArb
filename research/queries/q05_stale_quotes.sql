-- Q5. Stale quotes
-- asks: For each pair, of the time a positive gap after fees existed, what share of it was Kalshi's best price older
--   than N seconds while Polymarket's was not, what share the reverse, what share one or the other, and what share of
--   the pair's covered time was marked suspect?
-- why: A gap against an old quote may be one nobody would still honor, or one venue simply not reacting yet. It
--   separates the convincing gaps from the questionable ones, and shows how many of the apparent gaps are
--   questionable.
-- row: one pair
-- data: pair_quotes, pairs, daily_quality
-- caveats: A quote that has not changed may still be good in a quiet market, and the data cannot tell whether it
--   would have filled; only an order would. The time is Q1's counted time with a positive gap: time when the recorder
--   was not covering a market is left out, so are rows marked suspect (a best level may be wrong) unless included, and
--   days flagged incomplete unless included (Q9 shows them); the suspect share is of all covered time, whatever the
--   suspect filter says. The gap is the chosen direction's, or for both the larger of the two; positive means above
--   the minimum gap. A price's age is how long ago it last changed, by our receive
--   time. Ages grow during a row while nothing changes, so the stale part of each row is computed exactly from its
--   start ages and length, not only at row starts. Kalshi stale means Kalshi's price is older than N seconds while
--   Polymarket's is not; the two kinds never overlap, so the either column is their sum. Time when both prices are older
--   than N counts as neither, so an old pair of quotes can show a low share. A pair with recorded rows but no positive
--   time stays, with 0 hours and empty shares. Names and rule status come from the pair's latest row in the chosen
--   dates.
-- engines: both
-- short: Stale quotes
-- group: Quotes
-- tests: both
-- param from: date | From | default: last - 6
-- param to: date | To | default: last
-- param rule_status: choice(all, read-close, template-read) | Rule status | default: all
-- param direction: choice(both, P_YES+K_NO, P_NO+K_YES) | Direction | default: both
-- param min_gap_c: number(0, 100) | Minimum gap (¢) | default: 0
-- param n_s: number(1, 3600) | Stale after (s) | default: 60
-- param include_suspect: choice(no, yes) | Include suspect rows | default: no
-- param include_incomplete: choice(no, yes) | Include incomplete days | default: no
WITH p AS (SELECT * FROM (SELECT pr.*, row_number() OVER (PARTITION BY pr.pair_id ORDER BY pr.date DESC) AS rn
                          FROM pairs pr WHERE pr.date BETWEEN {{from}} AND {{to}}) x WHERE x.rn = 1),
-- each row's counted time and the gap of the chosen direction (for both: the larger gap, an empty side is -1e9 only
-- to compare)
r AS (
  SELECT q.pair_id, q.dur_ms, q.k_age_ms, q.p_age_ms, q.covered, q.suspect,
         (q.covered AND ({{include_suspect}} = 'yes' OR NOT q.suspect)) AS counted,
         CASE WHEN {{direction}} = 'P_YES+K_NO' THEN q.gap_pyes_kno_c
              WHEN {{direction}} = 'P_NO+K_YES' THEN q.gap_pno_kyes_c
              WHEN q.gap_pyes_kno_c IS NULL AND q.gap_pno_kyes_c IS NULL THEN NULL
              ELSE greatest(coalesce(q.gap_pyes_kno_c, -1e9), coalesce(q.gap_pno_kyes_c, -1e9)) END AS gap
  FROM pair_quotes q
  WHERE q.date BETWEEN {{from}} AND {{to}}
    AND ({{include_incomplete}} = 'yes' OR q.date NOT IN (SELECT dq.date FROM daily_quality dq WHERE NOT dq.complete))),
-- With N = 1000 * n_s ms, t ms into a row the ages are k_age + t and p_age + t. Kalshi is older than N while
-- Polymarket is not for t from N - k_age up to N - p_age, cut to the row (0 to dur_ms). Polymarket's part is the same
-- the other way round. The two parts of a row never overlap. Only the positive-gap rows of counted time are summed
-- for them, the suspect share is of all covered time.
agg AS (
  SELECT r.pair_id,
         sum(CASE WHEN r.counted AND r.gap > {{min_gap_c}} THEN r.dur_ms ELSE 0 END) AS positive_ms,
         -- no coalesce: ages are never empty on covered rows (wrap arguments that can be empty, design 5.4 rule 3)
         sum(CASE WHEN r.counted AND r.gap > {{min_gap_c}}
                  THEN greatest(0, least(r.dur_ms, 1000 * {{n_s}} - r.p_age_ms) - greatest(0, 1000 * {{n_s}} - r.k_age_ms))
                  ELSE 0 END) AS kalshi_stale_ms,
         sum(CASE WHEN r.counted AND r.gap > {{min_gap_c}}
                  THEN greatest(0, least(r.dur_ms, 1000 * {{n_s}} - r.k_age_ms) - greatest(0, 1000 * {{n_s}} - r.p_age_ms))
                  ELSE 0 END) AS poly_stale_ms,
         sum(CASE WHEN r.covered THEN r.dur_ms ELSE 0 END) AS covered_ms,
         sum(CASE WHEN r.covered AND r.suspect THEN r.dur_ms ELSE 0 END) AS suspect_ms
  FROM r GROUP BY r.pair_id)
SELECT a.pair_id, p.kalshi_question, p.rule_status,
       CAST(round(a.positive_ms / 3600000.0, 2) AS DECIMAL(18, 2)) AS gap_hours,
       CAST(round(100.0 * a.kalshi_stale_ms / nullif(a.positive_ms, 0), 1) AS DECIMAL(18, 1)) AS kalshi_stale_pct,
       CAST(round(100.0 * a.poly_stale_ms / nullif(a.positive_ms, 0), 1) AS DECIMAL(18, 1)) AS poly_stale_pct,
       CAST(round(100.0 * (a.kalshi_stale_ms + a.poly_stale_ms) / nullif(a.positive_ms, 0), 1) AS DECIMAL(18, 1)) AS either_stale_pct,
       CAST(round(100.0 * a.suspect_ms / nullif(a.covered_ms, 0), 1) AS DECIMAL(18, 1)) AS suspect_pct
FROM agg a
LEFT JOIN p ON p.pair_id = a.pair_id
WHERE ({{rule_status}} = 'all' OR p.rule_status = {{rule_status}})
ORDER BY either_stale_pct DESC NULLS LAST, a.pair_id
