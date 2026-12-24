# Rule review, 2026-12-24

Do Kalshi and Polymarket resolve each matched pair the same way? This covers the 34 pairs still open and the 8 closed
Taiwan mayors pairs, which were `template-read`. The other 15 closed pairs were not re-read.

**Status: approved by Vihaan and applied to `watchlist.json` on 2026-12-24.** The running system's copy of the pairs file
has not been replaced (last section).

**How.** For every pair: Kalshi's `rules_primary` and `rules_secondary`, the series' contract terms (PDF), and
Polymarket's `description`, all from the venues' public APIs on 2026-12-24. For the 34 open pairs, the Polymarket YES
token and condition ID match `watchlist.json`, and both venues name the same outcome (one wording difference, below).

## Result

| Family | Pairs | Read | Same outcome, except | Status |
|---|---|---|---|---|
| Oscars, all but one | 17 | each pair | a tie; a winner declared after 2027-06-30 | `template-read` → `read-close`, with a new note |
| Oscars, KXOSCARDIR-27-JAV | 1 | yes | the above, plus "and" against "or" for two directors | stays `template-read` (not cleared) |
| French president | 14 | each pair | a result known only after 2027-12-31 | stays `read-close` |
| French ballot | 1 | yes | a candidate listed but then removed; the June 30 cutoff | stays `read-close` |
| NO FAKES Act | 1 | yes | nothing found; the window ends 2026-12-31 | stays `read-close` |
| Taiwan mayors (closed) | 8 | each pair | a winner who never takes office; a result after 2027-06-30 | `template-read` → `read-close` |

All 23 closed pairs settled the same way on both venues. They cover only about 11 separate events, so this is
encouraging but does not show that the rules always agree.

## Which direction each difference hurts

A pair is hedged in one of two directions (`basket`): `P_YES+K_NO` or `P_NO+K_YES`. When the venues disagree, one
direction loses both legs and the other wins both.

| Case | Polymarket | Kalshi | Loses both legs |
|---|---|---|---|
| Oscars tie, our nominee is first alphabetically among the winners | Yes | No | `P_NO+K_YES` |
| Oscars tie, our nominee is a later co-winner | No | No | neither |
| Oscars winner declared 2027-07-01 to 2027-12-31 | No ("Other") | Yes | `P_YES+K_NO` |
| French result known only after 2027-12-31 | No ("Other") | Yes | `P_YES+K_NO` |
| French ballot: on the official list, but not on the ballot voters receive | Yes | may be No | `P_NO+K_YES` |

## Oscars: the tie clause

- **Polymarket:** "In case of a tie for the winner, this market will resolve in favor of the nominated [actor / film]
  whose listed [last name / title] comes first in alphabetical order." The same clause is in all eight categories.
- **Kalshi:** the contract terms do not mention ties. Instead, each of the eight 2027 events is marked mutually
  exclusive and has its own **"Tie"** market (for example `KXOSCARACTO-27-TIE`).
- **It has happened.** The 2026 Live Action Short award was a tie between "The Singers" and "Two People Exchanging
  Saliva". Kalshi settled `KXOSCARLASF-26-TIE` Yes and both films No. Polymarket settled "The Singers" Yes and "Two
  People Exchanging Saliva" No. A `P_NO+K_YES` hedge on "The Singers" would have paid nothing.
- The 2026 Kalshi event said so on its page: "If two nominees tie then the market called 'Tie' will resolve to Yes."
  The 2027 events do not carry that notice yet, so the same treatment is expected, not confirmed.

**How much it matters.** There have been 7 ties in 98 ceremonies. At roughly 22 awards a ceremony (an estimate), that is
about 0.3% per award. The expected cost is at most about 0.3¢ per contract, and less in practice, because our nominee must
also be a co-winner and first alphabetically. It is a small charge against a gap of 1¢ or more, but a total loss when it
happens. Buying the Kalshi "Tie" market removes the risk; it was offered at 1¢ to 2¢, which would use up most gaps.

**Other points**

- Polymarket resolves a nominee No as soon as nominations (2027-01-21) leave them out. Kalshi's rules have no such step,
  so its leg may stay locked until the ceremony (2027-03-14). This affects the return, not the outcome.
- **KXOSCARDIR-27-JAV:** Kalshi asks whether "Javier Calvo **and** Javier Ambrossi" win; Polymarket says "**or**", and
  resolves Yes if either wins individually. If only one is credited, Polymarket pays Yes and Kalshi could pay No.

## French president, French ballot, NO FAKES Act

- **President.** The 14 pairs use one Polymarket description and one Kalshi rule, with only the name changing. Both
  count the next election even if it is held early. Polymarket stops at 2027-12-31, while Kalshi can run to 2028-05-30.
- **Ballot.** Polymarket needs the name on the Constitutional Council's official list. Kalshi needs official
  confirmation and says the candidate "must be listed on the actual ballot that voters receive". Kalshi also requires
  this *before* June 30, 2027; Polymarket's fallback date includes June 30.
- **NO FAKES Act.** Both define the bill by the same content and count signature, no signature or veto override up to
  the end of 2026-12-31 ET.

## Taiwan mayors

Both venues pay on the winner of the 2026-11-28 election. Kalshi's terms also expect the winner to take office. All 8
pairs have settled, and both venues agree on each.

## Changes made

1. The 17 Oscars pairs are now `read-close`, with this `rule_note`: "Rules read on this pair. Tie: Polymarket pays the
   first name alphabetically, Kalshi pays its separate Tie market, so P_NO+K_YES can lose both legs."
2. KXOSCARDIR-27-JAV stays `template-read`, with this note: "Rules read, not cleared: Kalshi says Calvo and Ambrossi,
   Polymarket says or."
3. The 8 Taiwan pairs are now `read-close`: "Rules read on this pair. Both venues settled the same way."
4. The French president note is now: "Rules read on every pair. Polymarket resolves Other if no result by 31 Dec 2027."

**What this will not do by itself.** The running system reads its own copy of the pairs file, and `actionable` was stored
each night from that day's copy. Changing `watchlist.json` therefore does not change the published results for
2026-11-16 to 2026-12-20. For the analysis, apply the same test in SQL to the stored columns of `episodes` instead, and
choose the pairs by this review: `profit_1k >= 1 AND start_excess_pct > 0 AND profit_1000ms > 0 AND NOT continues`.
