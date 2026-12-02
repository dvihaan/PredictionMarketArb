"""Tests for the reference queries of the library, Q9 (data quality) and Q10 (pairs), on small made-up results:

    .venv/bin/python -m unittest tests.test_queries_reference -v
"""
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from research.library import FillError, lint, load, run  # noqa: E402
from tests.research_fixtures import Fixture, as_plain, day_ms, pair, quality  # noqa: E402

D19, D20, D21, D22 = "2026-11-19", "2026-11-20", "2026-11-21", "2026-11-22"

Q09_COLUMNS = ["date", "venue", "markets", "feed_up_hours", "disconnects", "restarts", "suspect_pct", "suspect_top_pct",
               "repairs", "trades", "untimed_pct", "complete", "incomplete_reason"]
Q10_COLUMNS = ["pair_id", "kalshi_question", "poly_question", "family", "rule_status", "rule_note", "kalshi_fee_rate",
               "poly_fee_rate", "poly_min_order", "est_resolution", "first_date", "last_date", "still_recorded"]


def started(date, offset_ms=0, venue="recorder", event="started"):
    return {"recv_ms": day_ms(date) + offset_ms, "venue": venue, "event": event}


class Q09Test(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fx = Fixture(os.path.join(self.tmp.name, "store"))
        self.q = load("q09")

    def day_20(self):
        self.fx.add("daily_quality", D20, [
            quality(venue="kalshi", markets=47, book_rows=1000, suspect_rows=10, suspect_top_rows=5, repairs=0,
                    disconnects=1, hole_min=30.0, trades=200, trades_untimed=0, complete=True),
            quality(venue="poly", markets=45, book_rows=2000, suspect_rows=100, suspect_top_rows=20, repairs=7,
                    disconnects=2, hole_min=90.0, trades=300, trades_untimed=60, complete=False,
                    incomplete_reason="refetch failed")])
        self.fx.add("coverage", D20, [started(D20, 1000), started(D20, 5_000_000)])

    def rows(self, **values):
        self.fx.finish()
        columns, rows = run(self.q, values, self.fx.data())
        self.assertEqual(columns, Q09_COLUMNS)
        return as_plain(rows)

    def test_header(self):
        self.assertEqual(self.q.title, "Q9. Data quality per day and venue")
        self.assertEqual([(p.name, p.kind, p.default) for p in self.q.params],
                         [("from", "date", "last - 6"), ("to", "date", "last"), ("venue", "choice", "all")])
        self.assertEqual(self.q.params[2].choices, ("all", "kalshi", "poly"))
        for key in ("asks", "why", "row", "data", "caveats", "engines"):
            self.assertTrue(self.q.meta.get(key), key)

    def test_q09(self):
        self.day_20()
        kalshi = ("2026-11-20", "kalshi", 47, 23.5, 1, 2, 1.0, 0.5, 0, 200, 0.0, True, None)
        poly = ("2026-11-20", "poly", 45, 22.5, 2, 2, 5.0, 1.0, 7, 300, 20.0, False, "refetch failed")
        self.assertEqual(self.rows(**{"from": D20, "to": D20}), [kalshi, poly])
        self.assertEqual(self.rows(**{"from": D20, "to": D20, "venue": "poly"}), [poly])
        self.assertEqual(self.rows(**{"from": D20, "to": D20, "venue": "kalshi"}), [kalshi])
        self.assertEqual(self.rows(), [kalshi, poly])      # the defaults fall on the one day with results

    def test_days_in_range_in_order_with_restarts_per_day(self):
        self.day_20()
        # a day that was never restarted, with a zero denominator, and other coverage rows that are not restarts
        self.fx.add("daily_quality", D21, [
            quality(venue="poly", markets=3, book_rows=0, trades=0, hole_min=7.0),
            quality(venue="kalshi", markets=4, book_rows=3, suspect_rows=1, suspect_top_rows=2, trades=3,
                    trades_untimed=1)])
        self.fx.add("coverage", D21, [started(D21, 1, venue="kalshi", event="disconnected"),
                                      started(D21, 2, event="stopped"),
                                      started(D21, 3, venue="poly", event="started")])
        # outside the range: neither its quality row nor its restarts show
        self.fx.add("daily_quality", D19, [quality(venue="kalshi"), quality(venue="poly")])
        self.fx.add("coverage", D19, [started(D19)])
        self.fx.add("daily_quality", D22, [quality(venue="kalshi"), quality(venue="poly")])
        self.fx.add("coverage", D22, [started(D22), started(D22, 9), started(D22, 99)])
        rows = self.rows(**{"from": D20, "to": D21})
        self.assertEqual([(r[0], r[1], r[5]) for r in rows],
                         [(D20, "kalshi", 2), (D20, "poly", 2), (D21, "kalshi", 0), (D21, "poly", 0)])
        # no book rows or trades: the shares are empty, not an error
        self.assertEqual(rows[3], (D21, "poly", 3, 23.88, 0, 0, None, None, 0, 0, None, True, None))
        # 1 / 3 and 2 / 3 of the book rows, 1 / 3 of the trades, rounded to one decimal
        self.assertEqual(rows[2], (D21, "kalshi", 4, 24.0, 0, 0, 33.3, 66.7, 0, 3, 33.3, True, None))

    def test_a_day_without_coverage_rows_has_no_restarts(self):
        self.fx.add("daily_quality", D20, [quality(venue="kalshi"), quality(venue="poly")])
        self.fx.add("coverage", D21, [started(D21)])
        self.fx.add("daily_quality", D21, [quality(venue="kalshi")])
        rows = self.rows(**{"from": D20, "to": D21})
        self.assertEqual([(r[0], r[1], r[5]) for r in rows], [(D20, "kalshi", 0), (D20, "poly", 0), (D21, "kalshi", 1)])

    def test_rejects_a_venue_that_is_not_listed(self):
        self.day_20()
        self.fx.finish()
        with self.assertRaises(FillError):
            run(self.q, {"venue": "recorder"}, self.fx.data())


class Q10Test(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fx = Fixture(os.path.join(self.tmp.name, "store"))
        self.q = load("q10")
        for day in (D19, D20):
            self.fx.add("daily_quality", day, [quality(venue="kalshi"), quality(venue="poly")])
        # A: template-read on the 19th, read-close and a new name on the 20th. B: the 19th only.
        self.fx.add("pairs", D19, [
            pair(pair_id="A", family="oscars", rule_status="template-read", rule_note="sibling rules",
                 kalshi_question="Will Obrien win?", poly_question="Will Obrien win?", kalshi_fee_rate=0.05),
            pair(pair_id="B", family="emmys", rule_status="template-read", poly_question="Will Smith win?")])
        self.fx.add("pairs", D20, [
            pair(pair_id="A", family="oscars", rule_status="read-close", rule_note="rules read",
                 kalshi_question="Will O'Brien win?", poly_question="Will Obrien win?", kalshi_fee_rate=0.01,
                 poly_fee_rate=0.04, poly_min_order=5.0, est_resolution="2027-03-01"),
            pair(pair_id="C", family="emmys", rule_status="read-close", kalshi_question=None, poly_question=None)])
        self.fx.finish()
        self.data = self.fx.data()

    def run_q(self, **values):
        columns, rows = run(self.q, values, self.data)
        self.assertEqual(columns, Q10_COLUMNS)
        return as_plain(rows)

    def by_id(self, **values):
        return {r[0]: r for r in self.run_q(**values)}

    def test_header(self):
        self.assertEqual(self.q.title, "Q10. Pairs reference")
        self.assertEqual([(p.name, p.kind, p.default) for p in self.q.params],
                         [("from", "date", "last - 6"), ("to", "date", "last"), ("rule_status", "choice", "all"),
                          ("family", "family", "all"), ("search", "text", "")])
        self.assertEqual(self.q.params[2].choices, ("all", "read-close", "template-read"))
        for key in ("asks", "why", "row", "data", "caveats", "engines"):
            self.assertTrue(self.q.meta.get(key), key)

    def test_q10(self):
        rows = self.by_id(**{"from": D19, "to": D20})
        self.assertEqual(rows["A"], ("A", "Will O'Brien win?", "Will Obrien win?", "oscars", "read-close", "rules read",
                                     0.01, 0.04, 5.0, "2027-03-01", D19, D20, True))
        self.assertEqual(rows["B"][1:], ("Will X?", "Will Smith win?", "emmys", "template-read", None, 0.01, 0.01, 0.0,
                                         "2027-11-18", D19, D19, False))
        self.assertEqual(rows["C"][1:3], (None, None))
        self.assertEqual(rows["C"][-3:], (D20, D20, True))

    def test_one_row_per_pair_ordered_by_family_then_pair(self):
        self.assertEqual([(r[3], r[0]) for r in self.run_q(**{"from": D19, "to": D20})],
                         [("emmys", "B"), ("emmys", "C"), ("oscars", "A")])

    def test_the_range_picks_the_latest_row_in_it(self):
        # on the 19th alone A is still template-read and carries its old fee; its dates still span all the days
        rows = self.by_id(**{"from": D19, "to": D19})
        self.assertEqual(sorted(rows), ["A", "B"])
        self.assertEqual(rows["A"][4:], ("template-read", "sibling rules", 0.05, 0.01, 0.0, "2027-11-18", D19, D20, True))
        self.assertEqual(rows["B"][-3:], (D19, D19, False))     # still_recorded compares with the latest pairs day

    def test_rule_status_filter_uses_the_latest_row_in_the_range(self):
        self.assertEqual(sorted(self.by_id(rule_status="template-read", **{"from": D19, "to": D19})), ["A", "B"])
        self.assertEqual(sorted(self.by_id(rule_status="template-read", **{"from": D19, "to": D20})), ["B"])
        self.assertEqual(sorted(self.by_id(rule_status="read-close", **{"from": D19, "to": D20})), ["A", "C"])

    def test_family_filter(self):
        self.assertEqual(sorted(self.by_id(family="emmys", **{"from": D19, "to": D20})), ["B", "C"])
        self.assertEqual(sorted(self.by_id(family="oscars", **{"from": D19, "to": D20})), ["A"])
        with self.assertRaises(FillError):
            self.run_q(family="no-such-family")

    def test_search(self):
        days = {"from": D19, "to": D20}
        self.assertEqual(sorted(self.by_id(search="o'brien", **days)), ["A"])         # a quote, any case
        self.assertEqual(sorted(self.by_id(search="SMITH", **days)), ["B"])           # the Polymarket question
        self.assertEqual(sorted(self.by_id(search="c", **days)), ["C"])               # the pair id; empty questions
        self.assertEqual(sorted(self.by_id(search="", **days)), ["A", "B", "C"])
        self.assertEqual(sorted(self.by_id(**days)), ["A", "B", "C"])                 # no search given
        self.assertEqual(self.run_q(search="50%", **days), [])                        # a % in the text: no error
        self.assertEqual(self.run_q(search="zzz", **days), [])

    def test_search_cannot_hold_a_semicolon(self):
        with self.assertRaises(FillError):
            self.run_q(search="a; DROP TABLE pairs")


class LintTest(unittest.TestCase):
    def test_lint_clean(self):
        for qid in ("q09", "q10"):
            with self.subTest(qid):
                self.assertEqual(lint(load(qid)), [])


if __name__ == "__main__":
    unittest.main()
