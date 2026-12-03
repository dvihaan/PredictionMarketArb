-- Q10. Pairs reference
-- asks: Which pairs were recorded in the chosen dates, with both questions, family, rule status and note, the fee rates
--   the analyses used, the minimum order, the expected resolution date, the first and last day recorded, and whether
--   each is still recorded?
-- why: Gives the names used in every filter, and shows which pairs are template-read (rules read on a sibling market
--   only, so the hedge may not hold).
-- row: one pair
-- data: pairs
-- caveats: Names, family, rule status, note, fees, minimum order and resolution date come from the pair's latest row in
--   the chosen dates. The fee rates are those the analyses used for that day: the venue's published rate, or the pairs
--   file's where the venue publishes none. Results from 2026-11-21 on were rebuilt with the published rates on
--   2026-12-02; earlier days used the pairs file's rates, which equal the published ones on those days. First and last
--   day cover every day the pair was recorded, not only the chosen ones; still recorded means present on the latest
--   day with results. The search matches the pair id and both questions, in any case; a % or _ in it stands for any
--   text or any one character. The minimum order is Polymarket's, in contracts.
-- engines: both
-- short: Pairs
-- group: Activity and data
-- tests: none
-- param from: date | From | default: last - 6
-- param to: date | To | default: last
-- param rule_status: choice(all, read-close, template-read) | Rule status | default: all
-- param family: family | Family | default: all
-- param search: text | Name contains | default:
WITH p AS (SELECT * FROM (SELECT pr.*, row_number() OVER (PARTITION BY pr.pair_id ORDER BY pr.date DESC) AS rn
                          FROM pairs pr WHERE pr.date BETWEEN {{from}} AND {{to}}) x WHERE x.rn = 1),
-- first and last day of each pair over all days, and the latest day any pair was recorded
span AS (SELECT s.pair_id, min(s.date) AS first_date, max(s.date) AS last_date FROM pairs s GROUP BY s.pair_id),
newest AS (SELECT max(n.date) AS latest_date FROM pairs n)
SELECT p.pair_id, p.kalshi_question, p.poly_question, p.family, p.rule_status, p.rule_note,
       CAST(round(p.kalshi_fee_rate, 3) AS DECIMAL(18, 3)) AS kalshi_fee_rate,
       CAST(round(p.poly_fee_rate, 3) AS DECIMAL(18, 3)) AS poly_fee_rate,
       CAST(round(p.poly_min_order, 0) AS DECIMAL(18, 0)) AS poly_min_order,
       p.est_resolution, span.first_date, span.last_date,
       (span.last_date = newest.latest_date) AS still_recorded
FROM p
JOIN span ON span.pair_id = p.pair_id
CROSS JOIN newest
WHERE ({{rule_status}} = 'all' OR p.rule_status = {{rule_status}})
  AND ({{family}} = 'all' OR p.family = {{family}})
  AND lower(p.pair_id || ' ' || coalesce(p.kalshi_question, '') || ' ' || coalesce(p.poly_question, ''))
      LIKE '%' || lower({{search}}) || '%'
ORDER BY p.family, p.pair_id
