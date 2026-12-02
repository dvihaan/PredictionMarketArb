"""Tests for the pair_quotes queries of the library (Q1 gap overview, Q2 gap by minute, Q5 stale quotes; the rest of the
pair_quotes queries are added as their tasks land), on small made-up results:

    .venv/bin/python -m unittest tests.test_queries_quotes -v

QuoteCase is the shared base: a store folder with `daily_quality` for two complete days (so the default dates fall on
them), the `at()` row builder (time as an offset into a day) and `rows()` to run a library query.
"""
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from research.library import FillError, lint, load, run  # noqa: E402
from tests.research_fixtures import Fixture, as_plain, day_ms, pair, quality, quote  # noqa: E402

D19, D20, D21 = "2026-11-19", "2026-11-20", "2026-11-21"
SEC, MIN, H = 1000, 60_000, 3_600_000

Q01_COLUMNS = ["pair_id", "kalshi_question", "family", "rule_status", "hours_covered", "positive_pct", "tradable_pct",
               "max_gap_c", "typical_size", "suspect_pct"]
Q02_COLUMNS = ["minute_utc", "covered_s", "max_gap_pyes_kno_c", "max_gap_pno_kyes_c", "size_at_max_pyes_kno",
               "size_at_max_pno_kyes", "kalshi_price_changes", "poly_price_changes"]
Q05_COLUMNS = ["pair_id", "kalshi_question", "rule_status", "gap_hours", "kalshi_stale_pct", "poly_stale_pct",
               "either_stale_pct", "suspect_pct"]


def at(date, start_ms, dur_ms, **changes):
    """A pair_quotes row (pair P unless said) that starts `start_ms` into the day `date` and lasts `dur_ms`."""
    return quote(ts_ms=day_ms(date) + start_ms, dur_ms=dur_ms, **changes)


class QuoteCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fx = Fixture(os.path.join(self.tmp.name, "store"))
        for day in (D19, D20):
            self.fx.add("daily_quality", day, [quality(venue="kalshi"), quality(venue="poly")])

    def rows(self, qid, columns, **values):
        """The library query `qid` on the fixture, as plain tuples; its column names must be `columns`."""
        self.fx.finish()
        got, rows = run(load(qid), values, self.fx.data())
        self.assertEqual(got, columns)
        return as_plain(rows)


class GapTest(QuoteCase):
    DAY = {"from": D20, "to": D20}

    def shares_day(self, date=D20):
        """P over six hours: a positive tradable hour, an hour of negative gaps, a hole, two positive hours that are
        not tradable, and a suspect hour with a big gap."""
        self.fx.add("pair_quotes", date, [
            at(date, 0, H, gap_pyes_kno_c=1.5, size_pyes_kno=100.0, tradable_pyes_kno=True),
            at(date, H, H, gap_pyes_kno_c=-1.0, gap_pno_kyes_c=-2.0),
            at(date, 2 * H, H, covered=False),
            at(date, 3 * H, 2 * H, gap_pyes_kno_c=0.5, size_pyes_kno=10.0),
            at(date, 5 * H, H, suspect=True, gap_pyes_kno_c=5.0, size_pyes_kno=50.0)])

    def q01(self, **values):
        return self.rows("q01", Q01_COLUMNS, **values)

    def q02(self, **values):
        return self.rows("q02", Q02_COLUMNS, **values)

    def test_headers(self):
        q1, q2 = load("q01"), load("q02")
        self.assertEqual(q1.title, "Q1. Gap overview per pair")
        self.assertEqual([(p.name, p.kind, p.default) for p in q1.params],
                         [("from", "date", "last - 6"), ("to", "date", "last"), ("rule_status", "choice", "all"),
                          ("family", "family", "all"), ("direction", "choice", "both"), ("min_gap_c", "number", "0"),
                          ("include_suspect", "choice", "no"), ("include_incomplete", "choice", "no")])
        self.assertEqual(q1.params[4].choices, ("both", "P_YES+K_NO", "P_NO+K_YES"))
        self.assertEqual((q1.params[5].lo, q1.params[5].hi), (0, 100))
        self.assertEqual(q2.title, "Q2. Gap by minute for one pair")
        self.assertEqual([(p.name, p.kind, p.default) for p in q2.params],
                         [("pair", "pair", ""), ("from", "date", "last"), ("to", "date", "last"),
                          ("include_suspect", "choice", "no"), ("include_incomplete", "choice", "no")])
        for q in (q1, q2):
            for key in ("asks", "why", "row", "data", "caveats", "engines"):
                self.assertTrue(q.meta.get(key), (q.id, key))

    # ---- Q1 ----------------------------------------------------------------------------------------------------

    def test_q01_shares(self):
        self.fx.add("pairs", D20, [pair(pair_id="P", kalshi_question="Will X?", family="fam", rule_status="read-close")])
        self.shares_day()
        # four counted hours (the hole and the suspect hour are out): 3 of 4 positive, 1 of 4 tradable; the suspect
        # hour is a fifth of the 5 covered hours; the typical size is that of the two long positive hours
        self.assertEqual(self.q01(**self.DAY),
                         [("P", "Will X?", "fam", "read-close", 4.0, 75.0, 25.0, 1.5, 10.0, 20.0)])
        # a minimum of 1 cent leaves only the first hour
        self.assertEqual(self.q01(min_gap_c=1, **self.DAY),
                         [("P", "Will X?", "fam", "read-close", 4.0, 25.0, 25.0, 1.5, 100.0, 20.0)])
        # the suspect hour counts when asked, its share stays 20 whatever is asked
        self.assertEqual(self.q01(include_suspect="yes", **self.DAY),
                         [("P", "Will X?", "fam", "read-close", 5.0, 80.0, 20.0, 5.0, 10.0, 20.0)])

    def test_q01_direction(self):
        self.fx.add("pairs", D20, [pair(pair_id="P")])
        self.fx.add("pair_quotes", D20, [
            at(D20, 0, H, gap_pyes_kno_c=1.0, size_pyes_kno=10.0, tradable_pyes_kno=True,
               gap_pno_kyes_c=3.0, size_pno_kyes=40.0),
            at(D20, H, H, gap_pno_kyes_c=0.5, size_pno_kyes=20.0, tradable_pno_kyes=True),     # one side empty
            at(D20, 2 * H, H, gap_pyes_kno_c=2.0, size_pyes_kno=30.0)])
        tail = ("Will X?", "fam", "read-close")

        def row(*numbers):
            return [("P",) + tail + numbers]

        # both: the larger gap each hour (3.0 then 0.5 then 2.0) and its size (40, 20, 30: the median is 30);
        # tradable is either direction being positive and tradable (hours 1 and 2)
        self.assertEqual(self.q01(**self.DAY), row(3.0, 100.0, 66.7, 3.0, 30.0, 0.0))
        self.assertEqual(self.q01(direction="both", **self.DAY), row(3.0, 100.0, 66.7, 3.0, 30.0, 0.0))
        self.assertEqual(self.q01(direction="P_YES+K_NO", **self.DAY), row(3.0, 66.7, 33.3, 2.0, 10.0, 0.0))
        self.assertEqual(self.q01(direction="P_NO+K_YES", **self.DAY), row(3.0, 66.7, 33.3, 3.0, 20.0, 0.0))

    def test_q01_no_covered_time_and_no_pairs_row(self):
        self.fx.add("pairs", D20, [pair(pair_id="X")])           # the table exists, H is not in it
        self.fx.add("pair_quotes", D20, [at(D20, 0, H, pair_id="H", covered=False),
                                         at(D20, H, 2 * H, pair_id="H", covered=False)])
        self.assertEqual(self.q01(**self.DAY), [("H", None, None, None, 0.0, None, None, None, None, None)])

    def test_q01_only_suspect_time(self):
        # nothing counted, so no shares; but all of the covered time is suspect
        self.fx.add("pairs", D20, [pair(pair_id="P")])
        self.fx.add("pair_quotes", D20, [at(D20, 0, H, suspect=True, gap_pyes_kno_c=1.0, size_pyes_kno=5.0),
                                         at(D20, H, H, covered=False)])
        self.assertEqual(self.q01(**self.DAY),
                         [("P", "Will X?", "fam", "read-close", 0.0, None, None, None, None, 100.0)])

    def test_q01_empty_book_side(self):
        # a covered row with both gaps empty counts in the time, not as positive
        self.fx.add("pairs", D20, [pair(pair_id="P")])
        self.fx.add("pair_quotes", D20, [at(D20, 0, H),
                                         at(D20, H, H, gap_pyes_kno_c=1.0, size_pyes_kno=7.0)])
        self.assertEqual(self.q01(**self.DAY), [("P", "Will X?", "fam", "read-close", 2.0, 50.0, 0.0, 1.0, 7.0, 0.0)])
        # and with nothing but empty rows there is still a row, with 0 positive time (not an empty share)
        self.assertEqual(self.q01(direction="P_NO+K_YES", **self.DAY),
                         [("P", "Will X?", "fam", "read-close", 2.0, 0.0, 0.0, None, None, 0.0)])

    def test_q01_both_directions_empty_gives_no_gap(self):
        # direction both on counted rows whose two gaps are both empty: the largest gap is empty, not a very low number
        self.fx.add("pairs", D20, [pair(pair_id="P")])
        self.fx.add("pair_quotes", D20, [at(D20, 0, H), at(D20, H, H)])
        self.assertEqual(self.q01(direction="both", **self.DAY),
                         [("P", "Will X?", "fam", "read-close", 2.0, 0.0, 0.0, None, None, 0.0)])

    def test_q01_gap_equal_to_the_minimum_is_not_positive(self):
        self.fx.add("pairs", D20, [pair(pair_id="P")])
        self.fx.add("pair_quotes", D20, [
            at(D20, 0, H, gap_pyes_kno_c=1.0, size_pyes_kno=10.0, tradable_pyes_kno=True),
            at(D20, H, H, gap_pyes_kno_c=1.5, size_pyes_kno=20.0, tradable_pyes_kno=True)])
        tail = ("P", "Will X?", "fam", "read-close")
        # positive means strictly above: with a minimum of 1 only the second hour is positive (and tradable)
        self.assertEqual(self.q01(min_gap_c=1, **self.DAY), [tail + (2.0, 50.0, 50.0, 1.5, 20.0, 0.0)])
        self.assertEqual(self.q01(min_gap_c=1, direction="P_YES+K_NO", **self.DAY),
                         [tail + (2.0, 50.0, 50.0, 1.5, 20.0, 0.0)])
        # a minimum equal to the largest gap leaves nothing positive, though the gap is still the largest
        self.assertEqual(self.q01(min_gap_c=1.5, **self.DAY), [tail + (2.0, 0.0, 0.0, 1.5, None, 0.0)])

    def test_q01_incomplete_day_left_out(self):
        self.fx.add("pairs", D20, [pair(pair_id="P")])
        self.fx.add("pairs", D21, [pair(pair_id="P")])
        self.fx.add("daily_quality", D21, [quality(venue="kalshi", complete=False), quality(venue="poly")])
        self.shares_day(D20)
        self.shares_day(D21)
        days = {"from": D20, "to": D21}
        self.assertEqual(self.q01(**days)[0][4:], (4.0, 75.0, 25.0, 1.5, 10.0, 20.0))
        self.assertEqual(self.q01(include_incomplete="no", **days)[0][4:], (4.0, 75.0, 25.0, 1.5, 10.0, 20.0))
        self.assertEqual(self.q01(include_incomplete="yes", **days)[0][4:], (8.0, 75.0, 25.0, 1.5, 10.0, 20.0))
        # a pair seen only on the incomplete day is left out with it
        self.fx.add("pair_quotes", D21, [at(D21, 0, H, pair_id="Z", gap_pyes_kno_c=1.0)])
        self.assertEqual([r[0] for r in self.q01(**days)], ["P"])
        self.assertEqual([r[0] for r in self.q01(include_incomplete="yes", **days)], ["Z", "P"])   # Z is 100 % positive

    def test_q01_order_and_filters(self):
        self.fx.add("pairs", D20, [pair(pair_id="A", family="f1", rule_status="read-close"),
                                   pair(pair_id="B", family="f2", rule_status="template-read"),
                                   pair(pair_id="C", family="f1", rule_status="template-read")])
        good = dict(gap_pyes_kno_c=1.0)
        self.fx.add("pair_quotes", D20, [
            at(D20, 0, H, pair_id="A", **good), at(D20, 0, H, pair_id="B", **good),
            at(D20, 0, H, pair_id="C", **good), at(D20, H, H, pair_id="C", gap_pyes_kno_c=-1.0),
            at(D20, 0, H, pair_id="H", covered=False)])             # H: no pairs row, no covered time
        # share descending (A and B tie, so by id), the pair with no share last
        self.assertEqual([(r[0], r[5]) for r in self.q01(**self.DAY)], [("A", 100.0), ("B", 100.0), ("C", 50.0), ("H", None)])
        # a filter drops a pair that has no pairs row; 'all' keeps it
        self.assertEqual([r[0] for r in self.q01(rule_status="template-read", **self.DAY)], ["B", "C"])
        self.assertEqual([r[0] for r in self.q01(family="f1", **self.DAY)], ["A", "C"])
        self.assertEqual([r[0] for r in self.q01(family="f1", rule_status="template-read", **self.DAY)], ["C"])
        self.assertEqual([r[0] for r in self.q01(family="all", rule_status="all", **self.DAY)], ["A", "B", "C", "H"])
        with self.assertRaises(FillError):
            self.q01(family="no-such-family", **self.DAY)
        with self.assertRaises(FillError):
            self.q01(min_gap_c=101, **self.DAY)

    def test_q01_names_come_from_the_latest_pairs_row_in_the_range(self):
        self.fx.add("pairs", D19, [pair(pair_id="P", kalshi_question="Old?", family="old", rule_status="template-read")])
        self.fx.add("pairs", D20, [pair(pair_id="P", kalshi_question="New?", family="new", rule_status="read-close")])
        self.fx.add("pair_quotes", D19, [at(D19, 0, H, gap_pyes_kno_c=1.0)])
        self.fx.add("pair_quotes", D20, [at(D20, 0, H)])
        self.assertEqual(self.q01(**{"from": D19, "to": D20}),
                         [("P", "New?", "new", "read-close", 2.0, 50.0, 0.0, 1.0, None, 0.0)])
        self.assertEqual(self.q01(**{"from": D19, "to": D19}),
                         [("P", "Old?", "old", "template-read", 1.0, 100.0, 0.0, 1.0, None, 0.0)])

    # ---- Q2 ----------------------------------------------------------------------------------------------------

    def test_q02_minutes(self):
        self.fx.add("pairs", D20, [pair(pair_id="P")])
        self.fx.add("pair_quotes", D20, [
            at(D20, 30 * SEC, 90 * SEC, gap_pyes_kno_c=1.0, size_pyes_kno=5.0),
            at(D20, 2 * MIN, 30 * SEC, gap_pyes_kno_c=2.0, size_pyes_kno=7.0, changed_venue="kalshi", k_age_ms=0),
            at(D20, 2 * MIN + 30 * SEC, 10 * SEC, gap_pyes_kno_c=0.5, changed_venue="poly", p_age_ms=0)])
        # the first row spans minutes 0 and 1 (30 s and 60 s); minute 2 has 30 s and 10 s and the larger gap's size
        self.assertEqual(self.q02(pair="P", **self.DAY), [
            ("2026-11-20 00:00", 30.0, 1.0, None, 5.0, None, 0, 0),
            ("2026-11-20 00:01", 60.0, 1.0, None, 5.0, None, 0, 0),
            ("2026-11-20 00:02", 40.0, 2.0, None, 7.0, None, 1, 1)])
        # from and to default to the last day with results
        self.assertEqual(len(self.q02(pair="P")), 3)

    def test_q02_both_directions_and_ties(self):
        self.fx.add("pairs", D20, [pair(pair_id="P")])
        self.fx.add("pair_quotes", D20, [
            at(D20, 13 * H + 7 * MIN, 10 * SEC, gap_pyes_kno_c=1.0, size_pyes_kno=10.0, gap_pno_kyes_c=2.0,
               size_pno_kyes=5.0),
            at(D20, 13 * H + 7 * MIN + 10 * SEC, 10 * SEC, gap_pyes_kno_c=1.0, size_pyes_kno=30.0,
               gap_pno_kyes_c=2.0, size_pno_kyes=8.0),
            at(D20, 13 * H + 7 * MIN + 20 * SEC, 10 * SEC, gap_pyes_kno_c=0.5, size_pyes_kno=99.0,
               gap_pno_kyes_c=-1.0, size_pno_kyes=77.0)])
        # ties in the largest gap take the larger size; the hour and minute are zero-padded
        self.assertEqual(self.q02(pair="P", **self.DAY), [("2026-11-20 13:07", 30.0, 1.0, 2.0, 30.0, 8.0, 0, 0)])

    def test_q02_what_counts(self):
        self.fx.add("pairs", D20, [pair(pair_id="P")])
        self.fx.add("pair_quotes", D20, [
            at(D20, 0, 30 * SEC, gap_pyes_kno_c=1.0),
            at(D20, 30 * SEC, 30 * SEC, covered=False),                                   # a hole is no time
            at(D20, 1 * MIN, 20 * SEC, suspect=True, gap_pyes_kno_c=9.0, size_pyes_kno=1.0),
            at(D20, 2 * MIN, 20 * SEC, pair_id="OTHER", gap_pyes_kno_c=8.0),
            at(D20, 3 * MIN + 50 * SEC, 30 * SEC, gap_pyes_kno_c=1.0, changed_venue="kalshi", k_age_ms=0),
            at(D20, 4 * MIN + 20 * SEC, 5 * SEC, changed_venue="kalshi", k_age_ms=1000),   # age not 0: not a change
            at(D20, 4 * MIN + 30 * SEC, 5 * SEC, changed_venue="poly", k_age_ms=0, p_age_ms=1000)])
        # minutes 1 (suspect only) and 2 (another pair) are absent; the change at 00:03:50 counts once, in minute 3,
        # although the row runs 20 s into minute 4, which also has the two later rows and no changes
        self.assertEqual(self.q02(pair="P", **self.DAY), [
            ("2026-11-20 00:00", 30.0, 1.0, None, None, None, 0, 0),
            ("2026-11-20 00:03", 10.0, 1.0, None, None, None, 1, 0),
            ("2026-11-20 00:04", 30.0, 1.0, None, None, None, 0, 0)])
        withs = self.q02(pair="P", include_suspect="yes", **self.DAY)
        self.assertEqual(withs[1], ("2026-11-20 00:01", 20.0, 9.0, None, 1.0, None, 0, 0))
        self.assertEqual([r[0][-5:] for r in withs], ["00:00", "00:01", "00:03", "00:04"])

    def test_q02_zero_length_row_makes_no_minute(self):
        self.fx.add("pairs", D20, [pair(pair_id="P")])
        self.fx.add("pair_quotes", D20, [
            at(D20, 0, 30 * SEC, gap_pyes_kno_c=1.0),
            at(D20, MIN + 20 * SEC, 0, gap_pyes_kno_c=9.0, changed_venue="kalshi", k_age_ms=0),   # inside minute 1
            at(D20, 2 * MIN, 0, gap_pyes_kno_c=9.0)])                                             # on a minute's start
        # no time, so no minute 1 (with 0 seconds covered) and no minute 2
        self.assertEqual(self.q02(pair="P", **self.DAY), [("2026-11-20 00:00", 30.0, 1.0, None, None, None, 0, 0)])

    def test_q02_days_and_incomplete_days(self):
        self.fx.add("pairs", D20, [pair(pair_id="P")])
        self.fx.add("daily_quality", D21, [quality(venue="kalshi", complete=False), quality(venue="poly")])
        self.fx.add("pair_quotes", D20, [at(D20, 23 * H + 59 * MIN, MIN, gap_pyes_kno_c=1.0)])
        self.fx.add("pair_quotes", D21, [at(D21, 0, 5 * SEC, gap_pyes_kno_c=2.0)])
        days = {"from": D20, "to": D21}
        self.assertEqual([(r[0], r[1]) for r in self.q02(pair="P", **days)], [("2026-11-20 23:59", 60.0)])
        self.assertEqual([(r[0], r[1]) for r in self.q02(pair="P", include_incomplete="yes", **days)],
                         [("2026-11-20 23:59", 60.0), ("2026-11-21 00:00", 5.0)])

    def test_q02_needs_one_pair(self):
        self.fx.add("pair_quotes", D20, [at(D20, 0, MIN, gap_pyes_kno_c=1.0)])
        with self.assertRaises(FillError):
            self.q02(**self.DAY)                       # no pair given
        with self.assertRaises(FillError):
            self.q02(pair="NOPE", **self.DAY)          # not a pair of the data: the pairs table has none yet
        self.fx.add("pairs", D20, [pair(pair_id="P")])
        self.assertEqual(len(self.q02(pair="P", **self.DAY)), 1)

    def test_lint_clean(self):
        for qid in ("q01", "q02"):
            with self.subTest(qid):
                self.assertEqual(lint(load(qid)), [])


class StaleTest(QuoteCase):
    DAY = {"from": D20, "to": D20}

    def q05(self, **values):
        return self.rows("q05", Q05_COLUMNS, **values)

    def test_header(self):
        q = load("q05")
        self.assertEqual(q.title, "Q5. Stale quotes")
        self.assertEqual([(p.name, p.kind, p.default) for p in q.params],
                         [("from", "date", "last - 6"), ("to", "date", "last"), ("rule_status", "choice", "all"),
                          ("direction", "choice", "both"), ("min_gap_c", "number", "0"), ("n_s", "number", "60"),
                          ("include_suspect", "choice", "no"), ("include_incomplete", "choice", "no")])
        self.assertEqual(q.params[3].choices, ("both", "P_YES+K_NO", "P_NO+K_YES"))
        self.assertEqual((q.params[4].lo, q.params[4].hi), (0, 100))
        self.assertEqual((q.params[5].lo, q.params[5].hi), (1, 3600))
        for key in ("asks", "why", "row", "data", "caveats", "engines"):
            self.assertTrue(q.meta.get(key), key)

    def test_q05_interval(self):
        self.fx.add("pairs", D20, [pair(pair_id="P", kalshi_question="Will X?", rule_status="read-close")])
        self.fx.add("pair_quotes", D20, [
            at(D20, 0, 100 * SEC, gap_pyes_kno_c=1.0, k_age_ms=50 * SEC, p_age_ms=5 * SEC),
            at(D20, 100 * SEC, 20 * SEC, gap_pyes_kno_c=1.0, k_age_ms=0, p_age_ms=70 * SEC),
            at(D20, 120 * SEC, 60 * SEC, gap_pyes_kno_c=-1.0, k_age_ms=300 * SEC, p_age_ms=0),     # no gap: left out
            at(D20, 180 * SEC, 60 * SEC, covered=False, k_age_ms=None, p_age_ms=None),            # a hole: left out
            at(D20, 240 * SEC, 40 * SEC, suspect=True, gap_pyes_kno_c=1.0, k_age_ms=300 * SEC, p_age_ms=0)])  # left out
        # N = 60 s over 120 s of positive time. Row 1: Kalshi is older than 60 s from 10 s on, Polymarket until 55 s,
        # so Kalshi alone is stale from 10 to 55 s = 45 s. Row 2: Polymarket is older than 60 s from the start while
        # Kalshi stays fresh until 60 s = 20 s of the row. Kalshi 45 / 120, Polymarket 20 / 120, together 65 / 120.
        # The suspect row is 40 s of the 220 s covered (the hole is not covered): 18.2 %, in every answer below.
        want = [("P", "Will X?", "read-close", 0.03, 37.5, 16.7, 54.2, 18.2)]
        self.assertEqual(self.q05(**self.DAY), want)
        self.assertEqual(self.q05(n_s=60, **self.DAY), want)                     # 60 is the default
        # N = 10 s. Row 1: Kalshi was already older, Polymarket is fresh for its first 5 s = 5 s. Row 2: Polymarket
        # older than 10 s from the start, Kalshi fresh for 10 s = 10 s. 5 / 120, 10 / 120, 15 / 120.
        self.assertEqual(self.q05(n_s=10, **self.DAY), [("P", "Will X?", "read-close", 0.03, 4.2, 8.3, 12.5, 18.2)])
        # N = 1 s: only row 2's first second (Polymarket old, Kalshi still 1 s old); N = 3600 s: nothing is that old
        self.assertEqual(self.q05(n_s=1, **self.DAY), [("P", "Will X?", "read-close", 0.03, 0.0, 0.8, 0.8, 18.2)])
        self.assertEqual(self.q05(n_s=3600, **self.DAY), [("P", "Will X?", "read-close", 0.03, 0.0, 0.0, 0.0, 18.2)])

    def test_q05_one_row_each(self):
        # N = 60 s. A row (duration, Kalshi age, Polymarket age, all in s) gives the Kalshi-stale and Polymarket-stale
        # seconds below: the ages grow through the row, and only the part where exactly one venue is older than N counts
        cases = {
            "A": ((100, 40, 10), 30, 0),      # Kalshi is older from 20 s, Polymarket from 50 s: 20 to 50 s
            "B": ((100, 100, 0), 60, 0),      # Kalshi old from the start, Polymarket from 60 s: both old after that
            "C": ((50, 0, 0), 0, 0),          # both fresh all through
            "F": ((10, 70, 0), 10, 0),        # Kalshi old when the row starts, the whole row
            "G": ((100, 10, 40), 0, 30),      # the same as A the other way round
            "H": ((100, 70, 70), 0, 0),       # both old from the start: neither is stale against the other
            "I": ((100, 20, 80), 0, 40)}      # Polymarket old from the start, Kalshi until 40 s, then both old
        self.fx.add("pairs", D20, [pair(pair_id=pid) for pid in cases])
        self.fx.add("pair_quotes", D20, [
            at(D20, i * MIN, d * SEC, pair_id=pid, gap_pyes_kno_c=1.0, k_age_ms=k * SEC, p_age_ms=p * SEC)
            for i, (pid, ((d, k, p), _, _)) in enumerate(cases.items())])
        want = []
        for pid, ((d, _, _), k_s, p_s) in cases.items():
            want.append((pid, round(d / 3600.0, 2), round(100.0 * k_s / d, 1), round(100.0 * p_s / d, 1),
                         round(100.0 * (k_s + p_s) / d, 1), 0.0))
        want.sort(key=lambda r: (-r[4], r[0]))
        self.assertEqual([(r[0],) + r[3:] for r in self.q05(**self.DAY)], want)
        self.assertEqual([r[0] for r in want], ["F", "B", "I", "A", "G", "C", "H"])        # the order is as intended

    def test_q05_direction_and_minimum(self):
        self.fx.add("pairs", D20, [pair(pair_id="P")])
        fresh = dict(k_age_ms=0, p_age_ms=0)
        self.fx.add("pair_quotes", D20, [
            at(D20, 0, MIN, gap_pyes_kno_c=2.0, k_age_ms=120 * SEC, p_age_ms=0),                # Kalshi stale all through
            at(D20, MIN, MIN, gap_pno_kyes_c=2.0, k_age_ms=0, p_age_ms=120 * SEC),              # Polymarket stale
            at(D20, 2 * MIN, MIN, gap_pyes_kno_c=1.0, gap_pno_kyes_c=1.0, **fresh),
            at(D20, 3 * MIN, MIN, gap_pyes_kno_c=3.0, gap_pno_kyes_c=-1.0, **fresh)])
        tail = ("P", "Will X?", "read-close")

        def row(*numbers):
            return [tail + numbers]

        # both: the larger of the two gaps decides (all four minutes are positive)
        self.assertEqual(self.q05(**self.DAY), row(0.07, 25.0, 25.0, 50.0, 0.0))
        self.assertEqual(self.q05(direction="both", **self.DAY), row(0.07, 25.0, 25.0, 50.0, 0.0))
        # one direction: a row where that side has no gap is not positive
        self.assertEqual(self.q05(direction="P_YES+K_NO", **self.DAY), row(0.05, 33.3, 0.0, 33.3, 0.0))
        self.assertEqual(self.q05(direction="P_NO+K_YES", **self.DAY), row(0.03, 0.0, 50.0, 50.0, 0.0))
        # positive is strictly above the minimum: the third minute (gap 1.0 in both) drops out at 1
        self.assertEqual(self.q05(min_gap_c=1, **self.DAY), row(0.05, 33.3, 33.3, 66.7, 0.0))
        self.assertEqual(self.q05(min_gap_c=1, direction="P_YES+K_NO", **self.DAY), row(0.03, 50.0, 0.0, 50.0, 0.0))
        # nothing above 3: the pair stays, with no positive time and so no shares
        self.assertEqual(self.q05(min_gap_c=3, **self.DAY), row(0.0, None, None, None, 0.0))

    def test_q05_what_counts(self):
        self.fx.add("pairs", D20, [pair(pair_id="P")])
        stale = dict(gap_pyes_kno_c=1.0, k_age_ms=120 * SEC, p_age_ms=0)
        self.fx.add("pair_quotes", D20, [
            at(D20, 0, MIN, gap_pyes_kno_c=1.0, k_age_ms=0, p_age_ms=0),
            at(D20, MIN, MIN, suspect=True, **stale),
            at(D20, 2 * MIN, MIN, covered=False, **stale)])
        tail = ("P", "Will X?", "read-close")
        # the suspect row and the row that is not covered are left out of the time and of the stale part; the suspect
        # share is of all covered time (one of two minutes), whatever is asked
        self.assertEqual(self.q05(**self.DAY), [tail + (0.02, 0.0, 0.0, 0.0, 50.0)])
        self.assertEqual(self.q05(include_suspect="no", **self.DAY), [tail + (0.02, 0.0, 0.0, 0.0, 50.0)])
        self.assertEqual(self.q05(include_suspect="yes", **self.DAY), [tail + (0.03, 50.0, 0.0, 50.0, 50.0)])

    def test_q05_only_suspect_time(self):
        # nothing counted, so no shares; but all of the covered time is suspect
        self.fx.add("pairs", D20, [pair(pair_id="P")])
        self.fx.add("pair_quotes", D20, [at(D20, 0, MIN, suspect=True, gap_pyes_kno_c=1.0, k_age_ms=120 * SEC, p_age_ms=0),
                                         at(D20, MIN, MIN, covered=False, k_age_ms=None, p_age_ms=None)])
        self.assertEqual(self.q05(**self.DAY), [("P", "Will X?", "read-close", 0.0, None, None, None, 100.0)])

    def test_q05_incomplete_day_left_out(self):
        self.fx.add("pairs", D20, [pair(pair_id="P")])
        self.fx.add("pairs", D21, [pair(pair_id="P")])
        self.fx.add("daily_quality", D21, [quality(venue="kalshi", complete=False), quality(venue="poly")])
        self.fx.add("pair_quotes", D20, [at(D20, 0, MIN, gap_pyes_kno_c=1.0, k_age_ms=0, p_age_ms=0)])
        self.fx.add("pair_quotes", D21, [at(D21, 0, MIN, gap_pyes_kno_c=1.0, k_age_ms=120 * SEC, p_age_ms=0)])
        days = {"from": D20, "to": D21}
        self.assertEqual([r[3:] for r in self.q05(**days)], [(0.02, 0.0, 0.0, 0.0, 0.0)])
        self.assertEqual([r[3:] for r in self.q05(include_incomplete="no", **days)], [(0.02, 0.0, 0.0, 0.0, 0.0)])
        self.assertEqual([r[3:] for r in self.q05(include_incomplete="yes", **days)], [(0.03, 50.0, 0.0, 50.0, 0.0)])
        # a pair seen only on the incomplete day is left out with it
        self.fx.add("pair_quotes", D21, [at(D21, 0, MIN, pair_id="Z", gap_pyes_kno_c=1.0)])
        self.assertEqual([r[0] for r in self.q05(**days)], ["P"])
        self.assertEqual([r[0] for r in self.q05(include_incomplete="yes", **days)], ["P", "Z"])

    def test_q05_order_and_filters(self):
        self.fx.add("pairs", D20, [pair(pair_id="A", rule_status="read-close"),
                                   pair(pair_id="B", rule_status="template-read"),
                                   pair(pair_id="C", rule_status="read-close"),
                                   pair(pair_id="N", rule_status="read-close")])
        stale = dict(gap_pyes_kno_c=1.0, k_age_ms=120 * SEC, p_age_ms=0)
        self.fx.add("pair_quotes", D20, [
            at(D20, 0, MIN, pair_id="A", **stale), at(D20, 0, MIN, pair_id="C", **stale),
            at(D20, 0, MIN, pair_id="B", gap_pyes_kno_c=1.0, k_age_ms=0, p_age_ms=0),
            at(D20, 0, MIN, pair_id="N", gap_pyes_kno_c=-1.0, k_age_ms=120 * SEC, p_age_ms=0),   # no positive time
            at(D20, 0, MIN, pair_id="H", covered=False, k_age_ms=None, p_age_ms=None)])           # no pairs row
        # share descending (A and C tie, so by id), then the pairs with no share, by id
        self.assertEqual([(r[0], r[6], r[7]) for r in self.q05(**self.DAY)],
                         [("A", 100.0, 0.0), ("C", 100.0, 0.0), ("B", 0.0, 0.0), ("H", None, None), ("N", None, 0.0)])
        self.assertEqual([r[0] for r in self.q05(rule_status="read-close", **self.DAY)], ["A", "C", "N"])
        self.assertEqual([r[0] for r in self.q05(rule_status="template-read", **self.DAY)], ["B"])
        self.assertEqual([r[0] for r in self.q05(rule_status="all", **self.DAY)], ["A", "C", "B", "H", "N"])
        for bad in ({"n_s": 0}, {"n_s": 3601}, {"min_gap_c": -1}, {"direction": "up"}, {"include_suspect": "maybe"}):
            with self.subTest(bad):
                with self.assertRaises(FillError):
                    self.q05(**bad, **self.DAY)

    def test_q05_names_come_from_the_latest_pairs_row_in_the_range(self):
        self.fx.add("pairs", D19, [pair(pair_id="P", kalshi_question="Old?", rule_status="template-read")])
        self.fx.add("pairs", D20, [pair(pair_id="P", kalshi_question="New?", rule_status="read-close")])
        self.fx.add("pair_quotes", D19, [at(D19, 0, MIN, gap_pyes_kno_c=1.0)])
        self.fx.add("pair_quotes", D20, [at(D20, 0, MIN, gap_pyes_kno_c=1.0)])
        self.assertEqual([r[:3] for r in self.q05(**{"from": D19, "to": D20})], [("P", "New?", "read-close")])
        self.assertEqual([r[:3] for r in self.q05(**{"from": D19, "to": D19})], [("P", "Old?", "template-read")])

    def test_lint_clean(self):
        self.assertEqual(lint(load("q05")), [])


if __name__ == "__main__":
    unittest.main()
