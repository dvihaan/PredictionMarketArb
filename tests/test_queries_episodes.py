"""Tests for the episodes queries of the library (Q3 taker opportunities, Q4 survival by reaction time), on small
made-up results:

    .venv/bin/python -m unittest tests.test_queries_episodes -v

EpisodeCase is the shared base: a store folder with `daily_quality` for the days 11-20 to 11-24 (all complete) and a
`pairs` row for pair A on each of them, and the `put()` helper that files episode rows under their day. The chain of
pair A (direction P_YES+K_NO) built by `chain_a()` is the one the tests are written around:

    11-20  e1 10:00:00 30 s edge_gone, e2 the same second (one opportunity, two episodes); e3 23:00:00 3600 s, midnight
    11-21  e4 continues, 00:00:00, 86400 s, midnight
    11-22  e5 continues, 600 s, edge_gone; e6 01:00:00 50 s coverage_gap, e7 01:01:00 20 s (same opportunity as e6)
    11-24  e8 continues (there is no 11-23 piece); e9 05:00:00 10 s
"""
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from analysis.episodes import _summary_groups  # noqa: E402
from research.library import lint, load, run  # noqa: E402
from tests.research_fixtures import Fixture, as_plain, episode, pair, quality  # noqa: E402

D20, D21, D22, D23, D24 = "2026-11-20", "2026-11-21", "2026-11-22", "2026-11-23", "2026-11-24"
YES_NO, NO_YES = "P_YES+K_NO", "P_NO+K_YES"

Q03_COLUMNS = ["start_utc", "end_utc", "date", "pair_id", "direction", "kalshi_question", "rule_status",
               "duration_s", "episodes", "days", "profit", "size", "capital_kalshi", "capital_poly",
               "total_return_pct", "tbill_pct", "excess_pct", "peak_profit", "end_reason", "actionable"]
Q04_COLUMNS = ["pair_id", "kalshi_question", "rule_status", "opportunities",
               "known_50ms", "still_50ms_pct", "profit_left_50ms_pct",
               "known_250ms", "still_250ms_pct", "profit_left_250ms_pct",
               "known_1s", "still_1s_pct", "profit_left_1s_pct",
               "known_5s", "still_5s_pct", "profit_left_5s_pct"]


def ep(start_utc, duration_s, opp=None, pair_id="A", basket=YES_NO, **changes):
    """An episode of pair A (direction P_YES+K_NO unless said) starting at `start_utc`. Its opportunity id is built
    from `opp` (the start of its day's first episode of that opportunity; the episode's own start by default).
    `actionable` is empty unless given, like a continues piece's. Every other column is empty or false unless given."""
    fields = dict(pair_id=pair_id, basket=basket, start_utc=start_utc, duration_s=duration_s, actionable=None,
                  opportunity_id="%s|%s|%s" % (pair_id, basket, opp or start_utc))
    fields.update(changes)
    return episode(**fields)


def tied(pair_id, key, high, low, high_end="closed", low_end="edge_gone", start="2026-11-20 10:00:00",
         high_continues=False, low_continues=False):
    """Two episodes of one opportunity in one second that differ only in `key`. The first of them in the order of
    start profit, start size, duration, peak profit (each larger first) is the `high` one. The first has capital 111,
    ends as `high_end` and continues if `high_continues`; the other has capital 222, ends as `low_end` and continues
    if `low_continues`."""
    same = dict(pair_id=pair_id, duration_s=30, start_profit=5, start_size=10, peak_profit=7)
    return [ep(start, **{**same, key: high}, start_capital_kalshi=111, end_reason=high_end, continues=high_continues),
            ep(start, **{**same, key: low}, start_capital_kalshi=222, end_reason=low_end, continues=low_continues)]


def chain_a():
    """The episodes of the module docstring: five opportunities of pair A, one of them across two midnights."""
    return [
        ep("2026-11-20 10:00:00", 30, end_reason="edge_gone", start_profit=5, start_size=100, profit_1k=4, size_1k=80,
           profit_10k=4.5, size_10k=90, profit_50k=4.9, size_50k=99, peak_profit=7, actionable=True,
           start_capital_kalshi=100.456, start_capital_poly=200.0, start_total_annualized_pct=12.34, tbill_pct=4.0,
           start_excess_pct=8.34, profit_50ms=5, profit_250ms=4, profit_1000ms=0, profit_5000ms=0),
        ep("2026-11-20 10:00:00", 0.1, start_profit=3, start_size=50, peak_profit=3,
           profit_50ms=3, profit_250ms=3, profit_1000ms=3, profit_5000ms=3),
        ep("2026-11-20 23:00:00", 3600, end_reason="midnight", start_profit=10, start_size=300, profit_1k=8,
           size_1k=250, profit_10k=9, size_10k=280, profit_50k=9.5, size_50k=290, peak_profit=12, actionable=False,
           start_capital_kalshi=500.0, start_capital_poly=600.0, start_total_annualized_pct=7.7, tbill_pct=4.0,
           start_excess_pct=3.7, profit_50ms=10, profit_250ms=9, profit_1000ms=9, profit_5000ms=1),
        ep("2026-11-21 00:00:00", 86400, continues=True, end_reason="midnight", start_profit=9, peak_profit=15),
        ep("2026-11-22 00:00:00", 600, continues=True, end_reason="edge_gone", start_profit=8, peak_profit=6),
        ep("2026-11-22 01:00:00", 50, end_reason="coverage_gap", start_profit=4, start_size=40, peak_profit=4,
           actionable=True, profit_50ms=4, profit_250ms=3, profit_1000ms=2),
        ep("2026-11-22 01:01:00", 20, opp="2026-11-22 01:00:00", end_reason="edge_gone", start_profit=3, start_size=30,
           peak_profit=9, profit_50ms=1, profit_250ms=1, profit_1000ms=1, profit_5000ms=1),
        ep("2026-11-24 00:00:00", 100, continues=True, end_reason="edge_gone", start_profit=2, peak_profit=2),
        ep("2026-11-24 05:00:00", 10, start_profit=6, start_size=60, peak_profit=6, actionable=True,
           profit_50ms=6),
    ]


def hard_shapes():
    """chain_a, the split shape (pair S: a continues piece, a recorder gap under 120 s, a sibling of the same id that
    runs to midnight, and a continues piece on the next day), and a chain whose only actionable episode is in the
    continuation (pair T)."""
    return chain_a() + [
        ep("2026-11-20 23:00:00", 3600, pair_id="S", end_reason="midnight", actionable=True),
        ep("2026-11-21 00:00:00", 300, pair_id="S", continues=True, end_reason="coverage_gap"),
        ep("2026-11-21 00:06:00", 86040, pair_id="S", opp="2026-11-21 00:00:00", end_reason="midnight",
           actionable=False),
        ep("2026-11-22 00:00:00", 100, pair_id="S", continues=True),
        ep("2026-11-20 23:00:00", 3600, pair_id="T", end_reason="midnight", actionable=False),
        ep("2026-11-21 00:00:00", 300, pair_id="T", continues=True, end_reason="coverage_gap"),
        ep("2026-11-21 00:06:00", 100, pair_id="T", opp="2026-11-21 00:00:00", actionable=True)]


class EpisodeCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fx = Fixture(os.path.join(self.tmp.name, "store"))
        for day in (D20, D21, D22, D23, D24):
            self.fx.add("daily_quality", day, [quality(venue="kalshi"), quality(venue="poly")])
            self.fx.add("pairs", day, [pair(pair_id="A", kalshi_question="Will A?")])

    def put(self, *rows):
        """File episode rows under the day their start_utc falls on (a list of rows counts as its rows)."""
        for row in rows:
            for r in (row if isinstance(row, list) else [row]):
                self.fx.add("episodes", r["start_utc"][:10], [r])

    def rows(self, qid, columns, **values):
        """The library query `qid` on the fixture as plain tuples; its column names must be `columns`."""
        self.fx.finish()
        got, rows = run(load(qid), values, self.fx.data())
        self.assertEqual(got, columns)
        return as_plain(rows)

    def both_orders(self, rows, query):
        """`query()` on a fresh fixture holding `rows` written in the given order, and again in the reverse order. The
        two results must be the same (the rows tie, so an engine may meet them in either order); returns it."""
        results = []
        for ordered in (rows, rows[::-1]):
            self.setUp()
            self.put(ordered)
            results.append(query())
        self.assertEqual(results[0], results[1])
        return results[0]

    def q3(self, **values):
        values = {"from": D20, "to": D24, "budget": "full", **values}
        return self.rows("q03", Q03_COLUMNS, **values)

    def q4(self, **values):
        return self.rows("q04", Q04_COLUMNS, **{"from": D20, "to": D24, **values})


class Q03Test(EpisodeCase):
    def test_header(self):
        q = load("q03")
        self.assertEqual(q.title, "Q3. Taker opportunities")
        self.assertEqual([(p.name, p.kind, p.default) for p in q.params],
                         [("from", "date", "last - 6"), ("to", "date", "last"), ("pair", "pair", "all"),
                          ("rule_status", "choice", "all"), ("budget", "choice", "1k"), ("min_profit", "number", "0"),
                          ("actionable_only", "choice", "no"), ("include_incomplete", "choice", "no")])
        self.assertEqual(q.params[4].choices, ("full", "1k", "10k", "50k"))
        self.assertEqual((q.params[5].lo, q.params[5].hi), (0, 1000000))
        for key in ("asks", "why", "row", "data", "caveats", "engines"):
            self.assertTrue(q.meta.get(key), key)

    def test_q03_chains(self):
        self.put(chain_a())
        rows = self.q3()
        self.assertEqual([(r[0], r[7], r[8], r[9], r[10], r[19]) for r in rows], [
            ("2026-11-20 10:00:00", 30.1, 2, 1, 5.0, True),
            ("2026-11-20 23:00:00", 90600.0, 3, 3, 10.0, False),
            ("2026-11-22 01:00:00", 70.0, 2, 1, 4.0, True),
            ("2026-11-24 00:00:00", 100.0, 1, 1, 2.0, None),       # a continues piece with no 11-23 piece before it
            ("2026-11-24 05:00:00", 10.0, 1, 1, 6.0, True)])
        # the first opportunity in full: its fields are the first episode's, its totals those of both episodes
        self.assertEqual(rows[0], ("2026-11-20 10:00:00", "2026-11-20 10:00:30", D20, "A", YES_NO, "Will A?",
                                   "read-close", 30.1, 2, 1, 5.0, 100.0, 100.46, 200.0, 12.3, 4.0, 8.3, 7.0,
                                   "edge_gone", True))
        # from 11-21 the 11-20 openers are gone, and the 11-21 piece does not become an opportunity of its own
        self.assertEqual([r[0] for r in self.q3(**{"from": D21})],
                         ["2026-11-22 01:00:00", "2026-11-24 00:00:00", "2026-11-24 05:00:00"])

    def test_it_counts_opportunities_as_the_episodes_summary_does(self):
        # chain_a, the split shape (a continues piece, a recorder gap under 120 s, a sibling of the same id that runs
        # to midnight, and a continues piece on the next day), and a chain whose only actionable episode is in the
        # continuation: the summary's groups, their episode counts and their actionable answer (judged on the true
        # start) are those of Q3
        episodes = hard_shapes()
        group, joined = _summary_groups(episodes)
        counted = {}
        for e in episodes:
            counted.setdefault(group[id(e)], []).append(e)

        def answer(rs):
            starts = [e["actionable"] for e in rs if id(e) not in joined]
            return True if any(a for a in starts) else None if all(a is None for a in starts) else False
        expected = sorted((min(e["start_utc"] for e in rs), rs[0]["pair_id"], len(rs), answer(rs))
                          for rs in counted.values())
        self.put(episodes)
        self.assertEqual(sorted((r[0], r[3], r[8], r[19]) for r in self.q3()), expected)
        # the shapes themselves: five of chain_a, then S and T as one opportunity each
        self.assertEqual(len(expected), 7)
        self.assertEqual([x for x in expected if x[1] in ("S", "T")],
                         [("2026-11-20 23:00:00", "S", 4, True), ("2026-11-20 23:00:00", "T", 3, False)])

    def test_the_budget_picks_profit_and_size(self):
        self.put(chain_a())
        self.assertEqual([(r[10], r[11]) for r in self.q3(budget="1k")[:2]], [(4.0, 80.0), (8.0, 250.0)])
        self.assertEqual([(r[10], r[11]) for r in self.q3(budget="10k")[:2]], [(4.5, 90.0), (9.0, 280.0)])
        self.assertEqual([(r[10], r[11]) for r in self.q3(budget="50k")[:2]], [(4.9, 99.0), (9.5, 290.0)])
        self.assertEqual([(r[10], r[11]) for r in self.q3(budget="full")[:2]], [(5.0, 100.0), (10.0, 300.0)])
        # an opportunity with no figure at a budget stays, with an empty profit
        self.assertEqual([r[10] for r in self.q3(budget="1k")], [4.0, 8.0, None, None, None])
        # the default budget is $1k
        self.assertEqual([r[10] for r in self.rows("q03", Q03_COLUMNS, **{"from": D20, "to": D24})],
                         [4.0, 8.0, None, None, None])

    def test_the_range_filters_the_start_day_only(self):
        self.put(chain_a())
        # the opportunity that started on 11-20 keeps its episodes on later days, and shows with them
        rows = self.q3(to=D20)
        self.assertEqual([(r[0], r[8], r[9], r[7]) for r in rows],
                         [("2026-11-20 10:00:00", 2, 1, 30.1), ("2026-11-20 23:00:00", 3, 3, 90600.0)])
        # one starting on the last day in range keeps an episode after it
        self.assertEqual([(r[0], r[8]) for r in self.q3(**{"from": D22, "to": D22})], [("2026-11-22 01:00:00", 2)])
        self.assertEqual(self.q3(**{"from": D21, "to": D21}), [])

    def test_the_last_ending_episode_gives_the_end_reason(self):
        self.put(chain_a())
        # e1 (30 s) and e2 (0.1 s) start in the same second: e1 lasts past it, so it is the last to end
        self.assertEqual([r[18] for r in self.q3()],
                         ["edge_gone", "edge_gone", "edge_gone", "edge_gone", "closed"])

    def test_peak_profit_is_the_largest_over_the_episodes(self):
        self.put(chain_a())
        self.assertEqual([r[17] for r in self.q3()], [7.0, 15.0, 9.0, 2.0, 6.0])

    def test_end_utc_is_the_end_of_the_last_episode(self):
        # two episodes of one opportunity split by a 60 s recorder gap: the opportunity ends where the second ends
        # (10:01:30 + 10.5 s, rounded up to the second); the gap between them is not in the duration
        self.put(ep("2026-11-20 10:00:00", 30.2), ep("2026-11-20 10:01:30", 10.5, opp="2026-11-20 10:00:00"))
        row, = self.q3()
        self.assertEqual((row[0], row[1], row[7], row[8]), ("2026-11-20 10:00:00", "2026-11-20 10:01:41", 40.7, 2))

    def test_end_utc_is_the_latest_end_even_if_an_earlier_episode_ends_after_the_last_starting_one(self):
        # starts are cut to the second and durations rounded to 0.1 s, so the episode that starts last need not end
        # last: X starts at 10:00:00.9 (shown 10:00:00) and lasts 2.1 s, ending at 10:00:03; Y starts at 10:00:02.96
        # (shown 10:00:02) and lasts 0.04 s (0.0), ending at 10:00:02. The end is X's; the end reason is still Y's
        # (the latest start)
        self.put(ep("2026-11-20 10:00:00", 2.1, end_reason="edge_gone"),
                 ep("2026-11-20 10:00:02", 0.0, opp="2026-11-20 10:00:00", end_reason="closed"))
        row, = self.q3()
        self.assertEqual((row[0], row[1], row[7], row[8], row[18]), ("2026-11-20 10:00:00", "2026-11-20 10:00:03", 2.1,
                                                                      2, "closed"))
        # the same across midnight: an earlier episode of the day before ends at midnight after a later one starts
        self.setUp()
        self.put(ep("2026-11-20 23:59:58", 2.0, end_reason="midnight"),
                 ep("2026-11-20 23:59:59", 0.0, opp="2026-11-20 23:59:58", end_reason="midnight"))
        row, = self.q3()
        self.assertEqual((row[0], row[1]), ("2026-11-20 23:59:58", "2026-11-21 00:00:00"))

    def test_end_utc_at_midnight_is_the_next_day(self):
        self.put(ep("2026-11-20 23:59:50", 10.0, end_reason="midnight"))
        row, = self.q3()
        self.assertEqual((row[0], row[1]), ("2026-11-20 23:59:50", "2026-11-21 00:00:00"))

    def test_end_utc_follows_a_chain_across_midnight(self):
        self.put(ep("2026-11-20 23:59:00", 60.0, end_reason="midnight"),
                 ep("2026-11-21 00:00:00", 5.2, continues=True))
        row, = self.q3()
        self.assertEqual((row[0], row[1], row[8], row[9]), ("2026-11-20 23:59:00", "2026-11-21 00:00:06", 2, 2))

    def test_end_utc_is_rounded_up_to_the_second_and_padded(self):
        # a whole-second end stays; a fraction goes up; single-digit hours, minutes and seconds keep their zeros, and a
        # carry from 59 to the next minute and hour is the clock's (08:59:59 + 0.3 s is 09:00:00)
        self.put(ep("2026-11-20 01:02:03", 4.0, pair_id="A"), ep("2026-11-20 01:02:03", 4.1, pair_id="B"),
                 ep("2026-11-20 08:59:59", 0.3, pair_id="C"), ep("2026-11-20 00:00:00", 0.1, pair_id="D"),
                 ep("2026-11-20 00:00:00", 86400.0, pair_id="E", end_reason="midnight"),
                 ep("2026-11-20 22:59:59", 0.1, pair_id="F"))
        self.assertEqual({r[3]: r[1] for r in self.q3()},
                         {"A": "2026-11-20 01:02:07", "B": "2026-11-20 01:02:08", "C": "2026-11-20 09:00:00",
                          "D": "2026-11-20 00:00:01", "E": "2026-11-21 00:00:00", "F": "2026-11-20 23:00:00"})

    def test_end_utc_at_midnight_carries_into_the_next_month_and_year(self):
        for day, next_day in (("2026-11-30", "2026-12-01"), ("2026-12-31", "2027-01-01"), ("2028-02-28", "2028-02-29")):
            self.setUp()
            self.fx.add("daily_quality", day, [quality(venue="kalshi"), quality(venue="poly")])
            self.put(ep(day + " 23:59:59", 0.4, end_reason="midnight"))
            row, = self.q3(**{"from": day, "to": day})
            self.assertEqual((row[0], row[1]), (day + " 23:59:59", next_day + " 00:00:00"))

    def test_q03_incomplete_day(self):
        self.put(chain_a())
        self.fx.add("daily_quality", D22, [quality(venue="poly", complete=False, incomplete_reason="refetch failed")])
        # the opportunity that started on the flagged day is left out; the 11-20 one that runs through it stays
        rows = self.q3()
        self.assertEqual([r[0] for r in rows],
                         ["2026-11-20 10:00:00", "2026-11-20 23:00:00", "2026-11-24 00:00:00", "2026-11-24 05:00:00"])
        self.assertEqual(rows[1][9], 3)
        self.assertEqual(len(self.q3(include_incomplete="yes")), 5)

    def test_the_chain_is_built_before_the_range_is_applied(self):
        self.put(chain_a())
        # from 11-22 the 11-22 continues piece must still join the 11-21 one, not start an opportunity
        self.assertEqual([r[0] for r in self.q3(**{"from": D22})],
                         ["2026-11-22 01:00:00", "2026-11-24 00:00:00", "2026-11-24 05:00:00"])
        # and a flagged 11-21 does not break the chain
        self.fx.add("daily_quality", D21, [quality(venue="poly", complete=False)])
        self.assertEqual([r[0] for r in self.q3()][:2], ["2026-11-20 10:00:00", "2026-11-20 23:00:00"])

    def test_min_profit_applies_at_the_chosen_budget(self):
        self.put(chain_a())
        self.assertEqual([r[0] for r in self.q3(min_profit=5)],
                         ["2026-11-20 10:00:00", "2026-11-20 23:00:00", "2026-11-24 05:00:00"])     # start 5, 10, 6
        self.assertEqual([r[0] for r in self.q3(min_profit=5.5)],
                         ["2026-11-20 23:00:00", "2026-11-24 05:00:00"])
        self.assertEqual([r[0] for r in self.q3(budget="1k", min_profit=5)], ["2026-11-20 23:00:00"])     # 4 and 8
        self.assertEqual(len(self.q3(budget="1k", min_profit=0)), 5)          # an empty profit passes a minimum of 0

    def test_actionable_only(self):
        self.put(chain_a())
        self.assertEqual([r[0] for r in self.q3(actionable_only="yes")],
                         ["2026-11-20 10:00:00", "2026-11-22 01:00:00", "2026-11-24 05:00:00"])
        self.assertEqual(len(self.q3(actionable_only="no")), 5)

    def test_pair_and_rule_status_filters(self):
        self.put(chain_a())
        for day in (D20, D24):
            self.fx.add("pairs", day, [pair(pair_id="B", kalshi_question="Will B?", rule_status="template-read")])
        self.put(ep("2026-11-20 12:00:00", 5, pair_id="B", start_profit=1, actionable=False),
                 ep("2026-11-24 12:00:00", 5, pair_id="B", start_profit=2, actionable=False))
        self.assertEqual({r[3] for r in self.q3()}, {"A", "B"})
        self.assertEqual([(r[3], r[5], r[6]) for r in self.q3(pair="B")],
                         [("B", "Will B?", "template-read")] * 2)
        self.assertEqual({r[3] for r in self.q3(rule_status="read-close")}, {"A"})
        self.assertEqual({r[3] for r in self.q3(rule_status="template-read")}, {"B"})
        self.assertEqual(len(self.q3(pair="A", rule_status="template-read")), 0)

    def test_chains_are_per_pair_and_direction(self):
        # B's piece after midnight and A's 11-20 midnight end are different pairs; the other direction of A is a third
        self.put(ep("2026-11-20 23:00:00", 3600, end_reason="midnight", start_profit=1),
                 ep("2026-11-21 00:00:00", 100, continues=True, start_profit=2, pair_id="B"),
                 ep("2026-11-21 00:00:00", 100, continues=True, start_profit=3, basket=NO_YES),
                 ep("2026-11-21 00:00:00", 50, continues=True, start_profit=4))
        rows = self.q3()
        self.assertEqual([(r[0], r[3], r[4], r[8]) for r in rows],
                         [("2026-11-20 23:00:00", "A", YES_NO, 2),
                          ("2026-11-21 00:00:00", "A", NO_YES, 1),
                          ("2026-11-21 00:00:00", "B", YES_NO, 1)])

    def test_a_piece_joins_only_a_midnight_end_of_the_day_before(self):
        self.put(
            # a midnight end followed by a piece that continues two days on: a day is missing, so two opportunities
            ep("2026-11-20 23:00:00", 3600, end_reason="midnight", start_profit=1, pair_id="C"),
            ep("2026-11-22 00:00:00", 100, continues=True, start_profit=2, pair_id="C"),
            # a midnight end followed by a piece that does not continue
            ep("2026-11-20 23:00:00", 3600, end_reason="midnight", start_profit=1, pair_id="D"),
            ep("2026-11-21 00:00:00", 100, start_profit=2, pair_id="D"),
            # a piece that continues a day that did not end at midnight
            ep("2026-11-20 23:00:00", 3600, end_reason="edge_gone", start_profit=1, pair_id="E"),
            ep("2026-11-21 00:00:00", 100, continues=True, start_profit=2, pair_id="E"))
        self.assertEqual([(r[3], r[0], r[8]) for r in self.q3()], [
            ("C", "2026-11-20 23:00:00", 1), ("D", "2026-11-20 23:00:00", 1), ("E", "2026-11-20 23:00:00", 1),
            ("D", "2026-11-21 00:00:00", 1), ("E", "2026-11-21 00:00:00", 1), ("C", "2026-11-22 00:00:00", 1)])

    def test_the_first_and_last_episode_follow_the_tie_order(self):
        # the first episode (larger start profit, size, duration, peak profit) gives the capital. The last to end is
        # the later start, then the longer one: only for equal starts and durations do the remaining keys go the other
        # way, so the "high" episode is the last to end when the keys differ in duration
        self.put(tied("B", "start_profit", 6, 5), tied("C", "start_size", 11, 10), tied("D", "duration_s", 31, 30),
                 tied("F", "peak_profit", 8, 7))
        self.assertEqual([(r[3], r[12], r[18], r[8]) for r in self.q3()],
                         [("B", 111.0, "edge_gone", 2), ("C", 111.0, "edge_gone", 2), ("D", 111.0, "closed", 2),
                          ("F", 111.0, "edge_gone", 2)])

    KEYS = (("start_profit", 6, 5), ("start_size", 11, 10), ("duration_s", 31, 30), ("peak_profit", 8, 7))

    def test_a_part_ends_at_midnight_if_any_of_its_episodes_does(self):
        # a midnight-ending episode with a same-second sibling that is the last of the part in any order still chains
        # to the next day's continues piece
        for n, (key, high, low) in enumerate(self.KEYS):
            self.put(tied("H%d" % n, key, high, low, high_end="midnight", low_end="edge_gone"),
                     tied("L%d" % n, key, high, low, high_end="edge_gone", low_end="midnight"),
                     ep("2026-11-21 00:00:00", 50, continues=True, pair_id="H%d" % n, start_profit=1),
                     ep("2026-11-21 00:00:00", 50, continues=True, pair_id="L%d" % n, start_profit=1),
                     # no midnight episode in the part: the piece starts an opportunity of its own
                     tied("N%d" % n, key, high, low),
                     ep("2026-11-21 00:00:00", 50, continues=True, pair_id="N%d" % n, start_profit=1))
        rows = self.q3()
        self.assertEqual([(r[3], r[0][5:10], r[8]) for r in rows if r[3][0] in "HL"],
                         [("%s%d" % (x, n), "11-20", 3) for x in "HL" for n in range(4)])
        self.assertEqual([(r[3], r[0][5:10], r[8]) for r in rows if r[3][0] == "N"],
                         [("N%d" % n, "11-20", 2) for n in range(4)] + [("N%d" % n, "11-21", 1) for n in range(4)])

    def test_a_part_continues_if_any_of_its_episodes_does(self):
        # the next day's part continues by its first episode, by its last one, or by none
        for n, (key, high, low) in enumerate(self.KEYS):
            day = "2026-11-21 00:00:00"
            self.put(ep("2026-11-20 23:00:00", 3600, end_reason="midnight", pair_id="F%d" % n, start_profit=1),
                     tied("F%d" % n, key, high, low, start=day, high_continues=True),
                     ep("2026-11-20 23:00:00", 3600, end_reason="midnight", pair_id="S%d" % n, start_profit=1),
                     tied("S%d" % n, key, high, low, start=day, low_continues=True),
                     ep("2026-11-20 23:00:00", 3600, end_reason="midnight", pair_id="N%d" % n, start_profit=1),
                     tied("N%d" % n, key, high, low, start=day))
        rows = self.q3()
        self.assertEqual([(r[3], r[8]) for r in rows if r[3][0] in "FS"],
                         [("%s%d" % (x, n), 3) for x in "FS" for n in range(4)])
        self.assertEqual([(r[3], r[0][5:10], r[8]) for r in rows if r[3][0] == "N"],
                         [("N%d" % n, "11-20", 1) for n in range(4)] + [("N%d" % n, "11-21", 2) for n in range(4)])

    def test_actionable_is_judged_on_the_first_part(self):
        # T: the first part is not actionable, a sibling in the continuation is (it appeared after the recorder gap).
        # U: the first part has no answer, the continuation has one
        self.put(ep("2026-11-20 23:00:00", 3600, pair_id="T", end_reason="midnight", actionable=False),
                 ep("2026-11-21 00:00:00", 300, pair_id="T", continues=True, end_reason="coverage_gap"),
                 ep("2026-11-21 00:06:00", 100, pair_id="T", opp="2026-11-21 00:00:00", actionable=True),
                 ep("2026-11-21 00:00:00", 3600, pair_id="U", continues=True, end_reason="midnight"),
                 ep("2026-11-22 00:00:00", 300, pair_id="U", continues=True, end_reason="coverage_gap"),
                 ep("2026-11-22 00:06:00", 100, pair_id="U", opp="2026-11-22 00:00:00", actionable=True))
        self.assertEqual([(r[3], r[0], r[8], r[19]) for r in self.q3()],
                         [("T", "2026-11-20 23:00:00", 3, False), ("U", "2026-11-21 00:00:00", 3, None)])
        self.assertEqual(self.q3(actionable_only="yes"), [])

    # what Q3 reads from an opportunity's first episode besides the five keys of its order, in the order of the
    # tie-break, each larger first with an empty value last: (column, budget that shows it, output column)
    TIE_COLUMNS = (("profit_1k", "1k", 10), ("size_1k", "1k", 11), ("profit_10k", "10k", 10), ("size_10k", "10k", 11),
                   ("profit_50k", "50k", 10), ("size_50k", "50k", 11), ("start_capital_kalshi", "full", 12),
                   ("start_capital_poly", "full", 13), ("start_total_annualized_pct", "full", 14),
                   ("tbill_pct", "full", 15), ("start_excess_pct", "full", 16))

    def test_ties_on_the_keys_of_the_first_episode_are_broken_by_what_is_read_from_it(self):
        # two same-second episodes of one opportunity equal on start profit, size, duration and peak profit: the
        # larger value of the first column that differs wins, an empty value loses, whatever the order they are in
        def pair_of(pair_id, a, b):
            same = dict(pair_id=pair_id, start_profit=5, start_size=10, peak_profit=7)
            return [ep("2026-11-20 10:00:00", 30, **same, **a), ep("2026-11-20 10:00:00", 30, **same, **b)]
        rows = []
        for n, (column, _, _) in enumerate(self.TIE_COLUMNS):
            rows += pair_of("K%d" % n, {column: 1.0}, {column: 2.0})           # the larger one
            rows += pair_of("N%d" % n, {column: None}, {column: 3.0})          # an empty one loses
        # an earlier column outranks a later one, in the opposite direction
        rows += pair_of("X", dict(profit_1k=6, size_1k=50), dict(profit_1k=4, size_1k=90))
        rows += pair_of("Y", dict(profit_1k=4, size_1k=50), dict(profit_1k=4, size_1k=90))

        def by_budget():
            return {b: {r[3]: r for r in self.q3(budget=b)} for b in ("1k", "10k", "50k", "full")}
        got = self.both_orders(rows, by_budget)
        for n, (column, budget, out) in enumerate(self.TIE_COLUMNS):
            self.assertEqual(got[budget]["K%d" % n][out], 2.0, column)
            self.assertEqual(got[budget]["N%d" % n][out], 3.0, column)
        self.assertEqual(got["1k"]["X"][10:12], (6.0, 50.0))
        self.assertEqual(got["1k"]["Y"][10:12], (4.0, 90.0))

    def test_ties_on_the_keys_of_the_last_ending_episode_are_broken_by_its_end_reason(self):
        def pair_of(pair_id, a, b):
            same = dict(pair_id=pair_id, start_profit=5, start_size=10, peak_profit=7)
            return [ep("2026-11-20 10:00:00", 30, **same, end_reason=a), ep("2026-11-20 10:00:00", 30, **same,
                                                                              end_reason=b)]
        rows = pair_of("B", "edge_gone", "closed") + pair_of("C", None, "edge_gone")
        got = self.both_orders(rows, lambda: {r[3]: r[18] for r in self.q3()})
        self.assertEqual(got, {"B": "closed", "C": "edge_gone"})

    def test_the_duration_is_an_exact_sum(self):
        # floating sums depend on the order an engine adds in: 1.3 + 4.85 is 6.1499999999999995 in doubles, which
        # rounds down to 6.1, but the durations total exactly 6.15 s, which is 6.2
        self.put(ep("2026-11-20 10:00:00", 1.3), ep("2026-11-20 10:00:00", 4.85))
        row, = self.q3()
        self.assertEqual((row[7], row[8]), (6.2, 2))

    def test_the_duration_is_summed_beyond_six_decimals(self):
        # a sum rounded to 6 decimals per value first gets 0.0249995 + 0.0249995 wrong: DuckDB rounds each value to
        # 0.025000 (the engines may disagree on such a tie), so the sum shows 0.05 -> 0.1; the durations total exactly
        # 0.049999 s, which is 0.0
        self.put(ep("2026-11-20 10:00:00", 0.0249995), ep("2026-11-20 10:00:00", 0.0249995))
        row, = self.q3()
        self.assertEqual((row[7], row[8]), (0.0, 2))

    def test_lint_clean(self):
        self.assertEqual(lint(load("q03")), [])


class Q04Test(EpisodeCase):
    def test_header(self):
        q = load("q04")
        self.assertEqual(q.title, "Q4. Survival by reaction time")
        self.assertEqual([(p.name, p.kind, p.default) for p in q.params],
                         [("from", "date", "last - 6"), ("to", "date", "last"), ("pair", "pair", "all"),
                          ("rule_status", "choice", "all"), ("min_profit", "number", "0"),
                          ("include_incomplete", "choice", "no")])
        for key in ("asks", "why", "row", "data", "caveats", "engines"):
            self.assertTrue(q.meta.get(key), key)

    def test_q04_survival(self):
        self.put(chain_a())
        row, = self.q4(pair="A")
        # four opportunities: e1, e3, e6, e9 (the e8 piece is not an appearance). After 1 s: e1 0, e3 9, e6 2 known,
        # e9 unknown; two of three still pay, 11 of 19 of their start profit is left
        self.assertEqual(row[:4], ("A", "Will A?", "read-close", 4))
        self.assertEqual(row[10:13], (3, 66.7, 57.9))
        # the other delays, each from its own column: first episodes only (e2 and e7 are not the first)
        self.assertEqual(row[4:10], (4, 100.0, 100.0, 3, 100.0, 84.2))       # 16 of 19
        self.assertEqual(row[13:16], (2, 50.0, 6.7))                         # e1 0, e3 1: 1 of 15

    def test_min_profit_is_on_the_start_profit(self):
        self.put(chain_a())
        row, = self.q4(min_profit=5)               # e1 (5), e3 (10), e9 (6); e6 (4) is out
        self.assertEqual((row[3], row[10], row[11], row[12]), (3, 2, 50.0, 60.0))       # 9 of 15

    def test_range_and_incomplete_days_go_by_the_opportunity_start(self):
        self.put(chain_a())
        self.assertEqual([r[3] for r in self.q4(**{"from": D22})], [2])        # e6 and e9
        self.assertEqual([r[3] for r in self.q4(to=D20)], [2])                 # e1 and e3
        self.fx.add("daily_quality", D22, [quality(venue="poly", complete=False)])
        self.assertEqual([r[3] for r in self.q4()], [3])
        self.assertEqual([r[3] for r in self.q4(include_incomplete="yes")], [4])

    def test_pairs_ordered_by_opportunities_then_id(self):
        self.put(chain_a())
        for pair_id, status in (("B", "template-read"), ("C", "read-close"), ("D", "read-close")):
            self.fx.add("pairs", D20, [pair(pair_id=pair_id, kalshi_question="Will %s?" % pair_id, rule_status=status)])
        self.put(ep("2026-11-20 01:00:00", 5, pair_id="B", start_profit=1, profit_1000ms=1),
                 [ep("2026-11-2%d 01:00:00" % d, 5, pair_id=x, start_profit=1, profit_1000ms=0)
                  for x in "CD" for d in (0, 1, 2)],
                 ep("2026-11-21 00:00:00", 5, pair_id="Z", continues=True, start_profit=1, profit_1000ms=1))
        rows = self.q4()
        self.assertEqual([(r[0], r[3]) for r in rows], [("A", 4), ("C", 3), ("D", 3), ("B", 1)])   # Z: no appearance
        self.assertEqual([(r[0], r[2]) for r in self.q4(rule_status="template-read")], [("B", "template-read")])
        self.assertEqual([r[0] for r in self.q4(pair="C")], ["C"])
        by_pair = {r[0]: r for r in rows}
        self.assertEqual(by_pair["C"][10:13], (3, 0.0, 0.0))                  # known, none still pays, nothing left

    def test_nothing_known_leaves_the_shares_empty(self):
        self.put(ep("2026-11-20 01:00:00", 5, start_profit=3))
        row, = self.q4()
        self.assertEqual(row[3:], (1, 0, None, None, 0, None, None, 0, None, None, 0, None, None))

    def test_a_part_that_holds_a_continues_episode_is_not_an_appearance(self):
        # whichever of its same-id episodes comes first, the part continues from midnight if any of them does
        day = "2026-11-21 00:00:00"
        self.put(tied("G", "start_profit", 6, 5, start=day, high_continues=True),
                 tied("H", "start_profit", 6, 5, start=day, low_continues=True),
                 tied("I", "start_profit", 6, 5, start=day))
        self.assertEqual([(r[0], r[3]) for r in self.q4()], [("I", 1)])

    def test_a_part_that_continues_is_not_an_appearance_even_with_no_earlier_day(self):
        self.put(ep("2026-11-21 00:00:00", 5, continues=True, start_profit=3, profit_1000ms=3))
        self.assertEqual(self.q4(), [])

    def test_ties_on_the_keys_of_the_first_episode_are_broken_by_its_delayed_profits(self):
        # two same-second episodes of one part equal on start profit, size, duration and peak profit: the larger profit
        # at the first delay that differs wins (an unknown one loses), whatever the order they are in
        def pair_of(pair_id, a, b):
            same = dict(pair_id=pair_id, start_profit=10, start_size=10, peak_profit=7)
            return [ep("2026-11-20 10:00:00", 30, **same, **a), ep("2026-11-20 10:00:00", 30, **same, **b)]
        rows = (pair_of("A1", dict(profit_50ms=1, profit_250ms=9), dict(profit_50ms=7, profit_250ms=2))
                + pair_of("A2", dict(profit_50ms=5, profit_250ms=9, profit_1000ms=1),
                          dict(profit_50ms=5, profit_250ms=2, profit_1000ms=8))
                + pair_of("A3", dict(profit_50ms=5, profit_250ms=5, profit_1000ms=5, profit_5000ms=None),
                          dict(profit_50ms=5, profit_250ms=5, profit_1000ms=5, profit_5000ms=3))
                + pair_of("A4", dict(profit_50ms=None), dict(profit_50ms=2))
                + pair_of("A5", dict(profit_50ms=5, profit_250ms=5, profit_1000ms=1),
                          dict(profit_50ms=5, profit_250ms=5, profit_1000ms=8)))
        got = self.both_orders(rows, lambda: {r[0]: r for r in self.q4()})
        self.assertEqual(got["A1"][4:13], (1, 100.0, 70.0, 1, 100.0, 20.0, 0, None, None))     # 7 and 2 of 10
        self.assertEqual(got["A2"][4:13], (1, 100.0, 50.0, 1, 100.0, 90.0, 1, 100.0, 10.0))     # 250 ms outranks 1 s
        self.assertEqual(got["A3"][13:16], (1, 100.0, 30.0))
        self.assertEqual(got["A4"][4:7], (1, 100.0, 20.0))
        self.assertEqual(got["A5"][10:13], (1, 100.0, 80.0))

    def test_profit_left_is_a_ratio_of_exact_sums(self):
        # profit left = 100 x (sum of the profits at the delay) / (sum of the start profits), each rounded to 0.1 at a
        # tie, such as 100 x 1.55 / 4.0 = 38.75 -> 38.8. Doubles add some of these sums slightly wrong (floating sums
        # depend on the order an engine adds in), which tips the tie down (38.7). Each pair has two opportunities: in N
        # the start profits add exactly in doubles and the profits at the delay do not, in D the other way round, so a
        # sum left in doubles is caught whichever of the two it is. Each delay has its own profits.
        def pair_of(pair_id, starts, delayed):
            return [ep("2026-11-20 %02d:00:00" % (10 + i), 30, pair_id=pair_id, start_profit=starts[i],
                       profit_50ms=delayed[0][i], profit_250ms=delayed[1][i], profit_1000ms=delayed[2][i],
                       profit_5000ms=delayed[3][i]) for i in range(2)]
        self.put(pair_of("N", (0.25, 3.75), [(0.15, 1.4), (0.05, 2.3), (0.3, 2.15), (0.55, 2.8)]),
                 pair_of("D", (0.2, 2.2), [(0.2, 0.25), (0.15, 0.6), (0.1, 0.95), (0.05, 1.3)]))
        by_pair = {r[0]: r for r in self.q4()}
        left = lambda pair_id: [by_pair[pair_id][i] for i in (6, 9, 12, 15)]       # noqa: E731
        self.assertEqual(left("N"), [38.8, 58.8, 61.3, 83.8])        # 1.55, 2.35, 2.45, 3.35 of 4.0
        self.assertEqual(left("D"), [18.8, 31.3, 43.8, 56.3])        # 0.45, 0.75, 1.05, 1.35 of 2.4

    def test_profit_left_sums_are_exact_beyond_six_decimals(self):
        # No sum may be rounded to 6 decimals first. Pair S: a profit at the delay of 0.0004995 against a start profit
        # of 1 is 0.04995 % left, which is 0.0; rounded to 6 decimals it is 0.0005 and 0.05 % shows as 0.1. Pair T has
        # weights this small, 0.00000075 left of 0.0000015 (50 %), so that rounding only one of the two sums of a
        # ratio shows 37.5 or 66.7 instead
        self.put([ep("2026-11-20 10:00:00", 30, pair_id="S", start_profit=1.0, profit_50ms=0.0004995,
                     profit_250ms=0.0004995, profit_1000ms=0.0004995, profit_5000ms=0.0004995),
                  ep("2026-11-20 10:00:00", 30, pair_id="T", start_profit=0.0000015, profit_50ms=0.00000075,
                     profit_250ms=0.00000075, profit_1000ms=0.00000075, profit_5000ms=0.00000075)])
        by_pair = {r[0]: r for r in self.q4()}
        left = lambda pair_id: [by_pair[pair_id][i] for i in (6, 9, 12, 15)]       # noqa: E731
        self.assertEqual(left("S"), [0.0, 0.0, 0.0, 0.0])
        self.assertEqual(left("T"), [50.0, 50.0, 50.0, 50.0])

    def test_q04_counts_the_same_opportunities_as_q03(self):
        # the two queries join episodes into opportunities with separate code, so on the hard shapes of the episodes
        # summary test (chain_a, S, T) both are run over the same days, episodes and pairs, and Q4's count of each
        # pair's opportunities must be the number of Q3's rows for it. Q4 counts only those that appeared, so the
        # Q3 rows that only continue from the previous midnight (no earlier piece to join, an opportunity that starts
        # at a day boundary: e8 of chain_a) are not counted
        episodes = hard_shapes()
        self.put(episodes)
        shared = {"include_incomplete": "yes", "min_profit": 0}
        continuing = {(e["pair_id"], e["basket"], e["start_utc"]) for e in episodes if e["continues"]}
        opportunities, continued = {}, {}
        for r in self.q3(**shared):
            side = continued if (r[3], r[4], r[0]) in continuing else opportunities
            side[r[3]] = side.get(r[3], 0) + 1
        self.assertEqual(continued, {"A": 1})          # the shape that tells the two counts apart is there
        self.assertEqual(opportunities, {"A": 4, "S": 1, "T": 1})
        self.assertEqual({r[0]: r[3] for r in self.q4(**shared)}, opportunities)

    def test_lint_clean(self):
        self.assertEqual(lint(load("q04")), [])


if __name__ == "__main__":
    unittest.main()
