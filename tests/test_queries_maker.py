"""Tests for the maker and market-activity queries of the library (Q7a fills, Q7b summary, Q7c Vihaan's baseline
models, Q8 market activity), on small made-up results:

    .venv/bin/python -m unittest tests.test_queries_maker -v
"""
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from research.library import FillError, lint, load, run  # noqa: E402
from tests.research_fixtures import (Fixture, as_plain, day_ms, fill_baseline, fill_live, pair, quality,  # noqa: E402
                                     quote)

D19, D20, D21 = "2026-11-19", "2026-11-20", "2026-11-21"
H = 3_600_000

Q07A_COLUMNS = ["fill_utc", "date", "pair_id", "kalshi_question", "rule_status", "maker_venue", "side", "kind", "price",
                "size", "quoted_edge_c", "realized_edge_c", "profit", "capital", "annualized_pct", "markout_1s_c",
                "markout_10s_c", "markout_60s_c", "stale", "uncertain"]
Q07B_COLUMNS = ["pair_id", "maker_venue", "kalshi_question", "rule_status", "fills", "contracts", "quoted_edge_c",
                "realized_edge_c", "profit", "annualized_pct", "markout_0s_c", "markout_1s_c", "markout_10s_c",
                "markout_60s_c"]
Q07C_COLUMNS = ["pair_id", "model", "maker_venue", "kalshi_question", "rule_status", "fills", "contracts",
                "quoted_edge_c", "realized_edge_c", "profit", "annualized_pct"]
Q08_COLUMNS = ["date", "pair_id", "venue", "kalshi_question", "trades", "contracts", "dollar_volume",
               "typical_spread_c", "both_sides_pct"]


def live(pair_id="A", **changes):
    """A maker_fills_live row of the default model of the queries (pessimistic cancels, 1000 ms) unless said; its kind
    is what the writer emits, `touch` or `through`."""
    return fill_live(**{"pair_id": pair_id, "latency_ms": 1000, "kind": "touch", **changes})


def trade(market, taker, price, size, trade_id=None, **changes):
    """A trades row (YES price, contracts, who took: buy_yes or sell_yes)."""
    return {"trade_id": trade_id, "market": market, "ts_ms": 0, "yes_price": price, "size": size, "taker": taker,
            **changes}


def at(date, start_ms, dur_ms, pair_id="A", **changes):
    """A pair_quotes row of a pair that starts `start_ms` into the day `date` and lasts `dur_ms`."""
    return quote(pair_id=pair_id, ts_ms=day_ms(date) + start_ms, dur_ms=dur_ms, **changes)


def exact_sum_fills(make, edge_columns):
    """Two fills each of the pairs T, N and D, built by `make(pair_id, size=..., **columns)`, whose sums doubles get
    slightly wrong (floating sums depend on the order an engine adds in) so that a value at a rounding tie tips the
    wrong way. Exact decimal sums give the answers noted here; the edge columns all hold the same values.

    T: contracts 17.319 + 18.576 = 35.895 -> 35.9 (doubles: 35.89); profit 1.846 + 2.889 = 4.735 -> 4.74 (4.73)
    N: the weights add exactly in doubles, the weighted sums do not: sizes 10 and 30 give the edge average
       (0.15 x 10 + 2.05 x 30) / 40 = 1.575 -> 1.58 (1.57); capitals 5 and 15 give the return average
       (1.0 x 5 + 16.4 x 15) / 20 = 12.55 -> 12.6 (12.5)
    D: the weights do not add exactly (0.1 + 1.1), so a weight sum left in doubles is caught: the edge average is
       (0.05 x 0.1 + 0.35 x 1.1) / 1.2 = 0.325 -> 0.33 (0.32), the return average (1.0 x 0.1 + 4.0 x 1.1) / 1.2 =
       3.75 -> 3.8 (3.7)"""
    def edges(*values):
        return [{c: v for c in edge_columns} for v in values]
    t = [make("T", size=17.319, profit=1.846), make("T", size=18.576, profit=2.889)]
    n = [make("N", size=size, capital=capital, annualized_pct=annualized, **edge)
         for size, capital, annualized, edge in zip((10.0, 30.0), (5.0, 15.0), (1.0, 16.4), edges(0.15, 2.05))]
    d = [make("D", size=size, capital=capital, annualized_pct=annualized, **edge)
         for size, capital, annualized, edge in zip((0.1, 1.1), (0.1, 1.1), (1.0, 4.0), edges(0.05, 0.35))]
    return t + n + d


class MakerCase(unittest.TestCase):
    """A store folder with daily_quality for two complete days (so the dates are known), and `rows()`."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fx = Fixture(os.path.join(self.tmp.name, "store"))
        for day in (D19, D20):
            self.fx.add("daily_quality", day, [quality(venue="kalshi"), quality(venue="poly")])

    def incomplete_day(self, day=D21):
        self.fx.add("daily_quality", day, [quality(venue="kalshi", complete=False, incomplete_reason="refetch failed"),
                                           quality(venue="poly", complete=False, incomplete_reason="refetch failed")])

    def rows(self, qid, columns, **values):
        """The library query `qid` on the fixture, as plain tuples; its column names must be `columns`."""
        self.fx.finish()
        got, rows = run(load(qid), values, self.fx.data())
        self.assertEqual(got, columns)
        return as_plain(rows)


class MakerFillsTest(MakerCase):
    DAY = {"from": D20, "to": D20}

    def q07a(self, **values):
        return self.rows("q07a", Q07A_COLUMNS, **values)

    def q07b(self, **values):
        return self.rows("q07b", Q07B_COLUMNS, **values)

    def two_fills(self, date=D20):
        """Two kalshi fills of A (pessimistic, 1000 ms) and two that no default filter counts: a pro-rata one and a
        250 ms one."""
        self.fx.add("maker_fills_live", date, [
            live(fill_utc=date + " 10:00:00", size=10.0, price=0.42, quoted_edge_c=2.0, realized_edge_c=1.0, profit=0.10,
                 capital=5.0, annualized_pct=10.0, markout_0s_c=0.5, markout_1s_c=-1.0, markout_10s_c=1.0),
            live(fill_utc=date + " 11:00:00", size=30.0, price=0.55, quoted_edge_c=1.0, realized_edge_c=2.0,
                 profit=0.60, capital=15.0, annualized_pct=20.0, markout_0s_c=0.5, markout_1s_c=None,
                 markout_10s_c=3.0, markout_60s_c=2.0, stale=True, uncertain=True),
            live(cancel_model="pro-rata", size=100.0, quoted_edge_c=9.0, realized_edge_c=9.0, profit=9.0, capital=50.0),
            live(latency_ms=250, size=100.0, quoted_edge_c=8.0, realized_edge_c=8.0, profit=8.0, capital=50.0)])

    # ---- headers -----------------------------------------------------------------------------------------------

    def test_headers(self):
        common = [("from", "date", "last - 6"), ("to", "date", "last"), ("pair", "pair", "all"),
                  ("rule_status", "choice", "all"), ("maker_venue", "choice", "all")]
        tail = [("include_incomplete", "choice", "no")]
        fills = [("cancel_model", "choice", "pessimistic"), ("latency_ms", "choice", "1000")]
        want = {"q07a": common + fills + tail, "q07b": common + fills + tail,
                "q07c": common + [("model", "choice", "all")] + tail}
        for qid, params in want.items():
            q = load(qid)
            with self.subTest(qid):
                self.assertEqual([(p.name, p.kind, p.default) for p in q.params], params)
                for key in ("asks", "why", "row", "data", "caveats", "engines"):
                    self.assertTrue(q.meta.get(key), (qid, key))
                self.assertEqual(q.meta["engines"], "both")
        q = load("q07a")
        self.assertEqual({p.name: p.choices for p in q.params if p.kind == "choice"}, {
            "rule_status": ("all", "read-close", "template-read"), "maker_venue": ("all", "kalshi", "poly"),
            "cancel_model": ("pessimistic", "pro-rata"), "latency_ms": ("250", "1000", "5000"),
            "include_incomplete": ("no", "yes")})
        self.assertEqual([p.choices for p in load("q07c").params if p.name == "model"], [("all", "queue", "through")])
        self.assertEqual(q.title, "Q7a. Maker fills")
        self.assertEqual(load("q07b").title, "Q7b. Maker results per pair and resting venue")
        self.assertEqual(load("q07c").title, "Q7c. Vihaan's baseline maker models")
        self.assertEqual(load("q07a").meta["data"], "maker_fills_live, pairs, daily_quality")
        self.assertEqual(load("q07c").meta["data"], "maker_fills_baseline, pairs, daily_quality")

    # ---- Q7a ---------------------------------------------------------------------------------------------------

    def test_q07a_rows(self):
        self.fx.add("pairs", D20, [pair(pair_id="A", kalshi_question="Will A?")])
        self.two_fills()
        self.assertEqual(self.q07a(**self.DAY), [
            (D20 + " 10:00:00", D20, "A", "Will A?", "read-close", "kalshi", "yes", "touch", 0.42, 10.0, 2.0, 1.0, 0.1,
             5.0, 10.0, -1.0, 1.0, None, False, False),
            (D20 + " 11:00:00", D20, "A", "Will A?", "read-close", "kalshi", "yes", "touch", 0.55, 30.0, 1.0, 2.0, 0.6,
             15.0, 20.0, None, 3.0, 2.0, True, True)])
        # the other model and latency are one choice away
        pro_rata = self.q07a(cancel_model="pro-rata", **self.DAY)
        self.assertEqual([(r[9], r[12]) for r in pro_rata], [(100.0, 9.0)])
        fast = self.q07a(latency_ms=250, **self.DAY)
        self.assertEqual([(r[9], r[12]) for r in fast], [(100.0, 8.0)])

    def test_q07a_rounding(self):
        self.fx.add("pairs", D20, [pair(pair_id="A")])
        self.fx.add("maker_fills_live", D20, [
            live(fill_utc=D20 + " 10:00:00", price=0.123456, size=12.37, quoted_edge_c=1.23456,
                 realized_edge_c=-0.00456, profit=0.123456, capital=4.56789, annualized_pct=12.3456,
                 markout_1s_c=0.6666, markout_10s_c=-0.3333, markout_60s_c=1.2),
            live(fill_utc=D20 + " 11:00:00", size=0.4)])
        # a fill's size keeps 2 decimals (fills are often fractional): a 0.4 contract fill is not 0
        self.assertEqual([r[8:18] for r in self.q07a(**self.DAY)],
                         [(0.123, 12.37, 1.23, -0.0, 0.12, 4.57, 12.3, 0.67, -0.33, 1.2),
                          (None, 0.4, None, None, None, None, None, None, None, None)])

    def test_q07a_order(self):
        # by fill time, pair, venue, side; then the rest (date, names, kind, price, size, ...)
        self.fx.add("pairs", D20, [pair(pair_id="A"), pair(pair_id="B")])
        t1, t2 = D20 + " 09:00:00", D20 + " 10:00:00"
        self.fx.add("maker_fills_live", D20, [
            live("B", fill_utc=t1, maker_venue="kalshi", side="yes"),
            live("A", fill_utc=t2, maker_venue="poly", side="yes"),
            live("A", fill_utc=t2, maker_venue="kalshi", side="no"),
            live("A", fill_utc=t2, maker_venue="kalshi", side="yes", kind="touch", price=0.50, size=2.0),
            live("A", fill_utc=t2, maker_venue="kalshi", side="yes", kind="touch", price=0.40, size=9.0),
            live("A", fill_utc=t2, maker_venue="kalshi", side="yes", kind="through", price=0.60, size=1.0),
            live("A", fill_utc=t2, maker_venue="kalshi", side="yes", kind="touch", price=0.40, size=3.0)])
        got = self.q07a(**self.DAY)
        # the kind comes before the price: the through fill has the highest price and still comes first
        self.assertEqual([(r[0][11:], r[2], r[5], r[6], r[7], r[8], r[9]) for r in got], [
            ("09:00:00", "B", "kalshi", "yes", "touch", None, None),
            ("10:00:00", "A", "kalshi", "no", "touch", None, None),
            ("10:00:00", "A", "kalshi", "yes", "through", 0.60, 1.0),
            ("10:00:00", "A", "kalshi", "yes", "touch", 0.40, 3.0),
            ("10:00:00", "A", "kalshi", "yes", "touch", 0.40, 9.0),
            ("10:00:00", "A", "kalshi", "yes", "touch", 0.50, 2.0),
            ("10:00:00", "A", "poly", "yes", "touch", None, None)])

    def test_q07a_no_pairs_row_keeps_the_fill_with_empty_names(self):
        self.fx.add("pairs", D20, [pair(pair_id="A", kalshi_question="Will A?")])
        self.fx.add("maker_fills_live", D20, [live("Z", fill_utc=D20 + " 10:00:00", size=1.0)])
        self.assertEqual([(r[2], r[3], r[4]) for r in self.q07a(**self.DAY)], [("Z", None, None)])
        # a rule status filter on a specific status drops a pair whose status is unknown; 'all' keeps it
        self.assertEqual(self.q07a(rule_status="read-close", **self.DAY), [])
        self.assertEqual(len(self.q07a(rule_status="all", **self.DAY)), 1)

    def test_q07a_filters(self):
        self.fx.add("pairs", D20, [pair(pair_id="A", rule_status="read-close"),
                                   pair(pair_id="B", rule_status="template-read")])
        self.fx.add("maker_fills_live", D20, [
            live("A", fill_utc=D20 + " 01:00:00", maker_venue="kalshi", size=1.0),
            live("A", fill_utc=D20 + " 02:00:00", maker_venue="poly", size=2.0),
            live("B", fill_utc=D20 + " 03:00:00", maker_venue="kalshi", size=3.0)])
        self.fx.add("maker_fills_live", D19, [live("A", fill_utc=D19 + " 04:00:00", maker_venue="kalshi", size=4.0)])

        def sizes(**values):
            return [r[9] for r in self.q07a(**values)]

        self.assertEqual(sizes(**self.DAY), [1.0, 2.0, 3.0])
        self.assertEqual(sizes(**{"from": D19, "to": D20}), [4.0, 1.0, 2.0, 3.0])
        self.assertEqual(sizes(pair="B", **self.DAY), [3.0])
        self.assertEqual(sizes(rule_status="template-read", **self.DAY), [3.0])
        self.assertEqual(sizes(maker_venue="poly", **self.DAY), [2.0])
        self.assertEqual(sizes(maker_venue="kalshi", rule_status="read-close", **self.DAY), [1.0])

    def test_q07a_incomplete_days(self):
        self.incomplete_day(D21)
        self.fx.add("pairs", D21, [pair(pair_id="A")])
        self.fx.add("maker_fills_live", D21, [live("A", fill_utc=D21 + " 01:00:00", size=5.0)])
        self.fx.add("maker_fills_live", D20, [live("A", fill_utc=D20 + " 01:00:00", size=6.0)])
        both = {"from": D20, "to": D21}
        self.assertEqual([r[9] for r in self.q07a(**both)], [6.0])
        self.assertEqual([r[9] for r in self.q07a(include_incomplete="yes", **both)], [6.0, 5.0])

    def test_q07a_bad_choices(self):
        self.fx.add("pairs", D20, [pair(pair_id="A")])
        for bad in ({"latency_ms": 300}, {"cancel_model": "all"}, {"maker_venue": "other"}):
            with self.subTest(bad):
                with self.assertRaises(FillError):
                    self.q07a(**bad, **self.DAY)

    # ---- Q7b ---------------------------------------------------------------------------------------------------

    def test_q07b_weights(self):
        self.fx.add("pairs", D20, [pair(pair_id="A", kalshi_question="Will A?")])
        self.two_fills()
        # size 10 and 30: quoted (2 * 10 + 1 * 30) / 40 = 1.25, realized (10 + 60) / 40 = 1.75; return weighted by
        # capital (10 * 5 + 20 * 15) / 20 = 17.5; the 1 s markout is known for the first fill only (-1.00); the 10 s one
        # is (1 * 10 + 3 * 30) / 40 = 2.5; the 60 s one belongs to the second fill alone; the pro-rata and the 250 ms
        # fills are not counted
        self.assertEqual(self.q07b(**self.DAY),
                         [("A", "kalshi", "Will A?", "read-close", 2, 40.0, 1.25, 1.75, 0.7, 17.5,
                           0.5, -1.0, 2.5, 2.0)])

    def test_q07b_empty_values_are_left_out_of_the_weights(self):
        self.fx.add("pairs", D20, [pair(pair_id="A")])
        self.fx.add("maker_fills_live", D20, [
            live(size=10.0, quoted_edge_c=2.0, realized_edge_c=None, profit=0.0, capital=5.0, annualized_pct=None),
            live(size=30.0, quoted_edge_c=4.0, realized_edge_c=1.0, profit=0.3, capital=15.0, annualized_pct=8.0)])
        # the unhedged fill has no realized edge or return: those are the other fill's alone, quoted counts both
        self.assertEqual([r[4:] for r in self.q07b(**self.DAY)],
                         [(2, 40.0, 3.5, 1.0, 0.3, 8.0, None, None, None, None)])

    def test_q07b_groups_and_order(self):
        self.fx.add("pairs", D20, [pair(pair_id="A", kalshi_question="Will A?"),
                                   pair(pair_id="B", kalshi_question="Will B?")])
        self.fx.add("maker_fills_live", D20, [
            live("A", maker_venue="kalshi", size=1.0, profit=0.10),
            live("A", maker_venue="poly", size=1.0, profit=0.30),
            live("A", maker_venue="poly", size=1.0, profit=0.30),
            live("B", maker_venue="kalshi", size=1.0, profit=0.60),
            live("B", maker_venue="poly", size=1.0, profit=0.10)])
        got = self.q07b(**self.DAY)
        # by profit, largest first; equal profits by pair, then venue
        self.assertEqual([(r[0], r[1], r[4], r[8]) for r in got],
                         [("A", "poly", 2, 0.6), ("B", "kalshi", 1, 0.6), ("A", "kalshi", 1, 0.1), ("B", "poly", 1, 0.1)])
        self.assertEqual([(r[0], r[1]) for r in self.q07b(maker_venue="poly", **self.DAY)], [("A", "poly"), ("B", "poly")])
        self.assertEqual([(r[0], r[1]) for r in self.q07b(pair="B", **self.DAY)], [("B", "kalshi"), ("B", "poly")])

    def test_q07b_a_pair_with_no_profit_ranks_last(self):
        self.fx.add("pairs", D20, [pair(pair_id="A"), pair(pair_id="B")])
        self.fx.add("maker_fills_live", D20, [live("A", size=1.0, profit=None), live("B", size=1.0, profit=-0.5)])
        self.assertEqual([(r[0], r[8]) for r in self.q07b(**self.DAY)], [("B", -0.5), ("A", None)])

    def test_q07b_names_come_from_the_latest_pairs_row_in_range(self):
        self.fx.add("pairs", D19, [pair(pair_id="A", kalshi_question="Old?", rule_status="template-read")])
        self.fx.add("pairs", D20, [pair(pair_id="A", kalshi_question="New?", rule_status="read-close")])
        self.fx.add("maker_fills_live", D19, [live("A", size=1.0, profit=0.1)])
        self.fx.add("maker_fills_live", D20, [live("A", size=1.0, profit=0.2, rule_status="template-read",
                                                   kalshi_question="Own?")])
        self.assertEqual([r[2:6] for r in self.q07b(**{"from": D19, "to": D20})], [("New?", "read-close", 2, 2.0)])
        self.assertEqual([r[2:6] for r in self.q07b(**{"from": D19, "to": D19})], [("Old?", "template-read", 1, 1.0)])
        # a rule status filter uses that row too, not the fill's own copy
        self.assertEqual(len(self.q07b(rule_status="template-read", **{"from": D19, "to": D20})), 0)
        self.assertEqual(len(self.q07b(rule_status="read-close", **{"from": D19, "to": D20})), 1)

    def test_q07b_incomplete_days(self):
        self.incomplete_day(D21)
        self.fx.add("pairs", D21, [pair(pair_id="A")])
        self.fx.add("maker_fills_live", D21, [live("A", size=5.0, profit=0.5)])
        self.fx.add("maker_fills_live", D20, [live("A", size=6.0, profit=0.6)])
        both = {"from": D20, "to": D21}
        self.assertEqual([r[4:6] for r in self.q07b(**both)], [(1, 6.0)])
        self.assertEqual([r[4:6] for r in self.q07b(include_incomplete="yes", **both)], [(2, 11.0)])

    def test_q07b_totals_equal_the_sums_over_q07a(self):
        self.fx.add("pairs", D20, [pair(pair_id="A")])
        self.two_fills()
        fills = self.q07a(**self.DAY)
        summary = self.q07b(**self.DAY)
        self.assertEqual(summary[0][4], len(fills))
        self.assertEqual(summary[0][5], sum(r[9] for r in fills))
        self.assertAlmostEqual(summary[0][8], sum(r[12] for r in fills), places=2)

    def test_q07b_contracts_keep_two_decimals_and_match_the_sizes_of_q07a(self):
        self.fx.add("pairs", D20, [pair(pair_id="A")])
        sizes = [0.4, 12.37, 0.05, 3.2]
        self.fx.add("maker_fills_live", D20, [live(fill_utc=D20 + " 0%d:00:00" % i, size=size, profit=0.1)
                                              for i, size in enumerate(sizes)])
        fills = self.q07a(**self.DAY)
        self.assertEqual([r[9] for r in fills], sizes)
        summary = self.q07b(**self.DAY)
        self.assertEqual(summary[0][5], 16.02)
        self.assertAlmostEqual(summary[0][5], sum(r[9] for r in fills), places=2)

    def test_q07b_sums_are_exact(self):
        self.fx.add("pairs", D20, [pair(pair_id=p) for p in "TND"])
        self.fx.add("maker_fills_live", D20, exact_sum_fills(
            live, ("quoted_edge_c", "realized_edge_c", "markout_0s_c", "markout_1s_c", "markout_10s_c",
                   "markout_60s_c")))
        got = {r[0]: r[4:] for r in self.q07b(**self.DAY)}
        # fills, contracts, quoted, realized, profit, annualized, markouts at 0, 1, 10 and 60 s
        self.assertEqual(got["T"], (2, 35.9, None, None, 4.74, None, None, None, None, None))
        self.assertEqual(got["N"], (2, 40.0, 1.58, 1.58, None, 12.6, 1.58, 1.58, 1.58, 1.58))
        self.assertEqual(got["D"], (2, 1.2, 0.33, 0.33, None, 3.8, 0.33, 0.33, 0.33, 0.33))

    def test_q07b_sums_are_exact_beyond_six_decimals(self):
        # No sum may be rounded to 6 decimals first. Pair S: contracts and profit of 0.0049995 total 0.00; rounded to 6
        # decimals each is 0.005 and shows 0.01. Pair W has weights this small (size and capital 0.0000015, every
        # value 0.5), so that rounding only one of the two sums of a ratio shows 0.38 or 0.67 instead of 0.5
        self.fx.add("pairs", D20, [pair(pair_id=p) for p in "SW"])
        self.fx.add("maker_fills_live", D20, [
            live("S", size=0.0049995, profit=0.0049995),
            live("W", size=0.0000015, capital=0.0000015, quoted_edge_c=0.5, realized_edge_c=0.5, annualized_pct=0.5,
                 markout_0s_c=0.5, markout_1s_c=0.5, markout_10s_c=0.5, markout_60s_c=0.5)])
        got = {r[0]: r[4:] for r in self.q07b(**self.DAY)}
        # fills, contracts, quoted, realized, profit, annualized, markouts at 0, 1, 10 and 60 s
        self.assertEqual(got["S"], (1, 0.0, None, None, 0.0, None, None, None, None, None))
        self.assertEqual(got["W"], (1, 0.0, 0.5, 0.5, None, 0.5, 0.5, 0.5, 0.5, 0.5))

    def test_q07b_no_pairs_row_keeps_the_pair_with_empty_names(self):
        self.fx.add("pairs", D20, [pair(pair_id="A", kalshi_question="Will A?")])
        self.fx.add("maker_fills_live", D20, [live("Z", size=1.0, profit=0.1), live("A", size=1.0, profit=0.2)])
        self.assertEqual([r[:4] for r in self.q07b(**self.DAY)],
                         [("A", "kalshi", "Will A?", "read-close"), ("Z", "kalshi", None, None)])
        # a rule status filter on a specific status drops the pair whose status is unknown; 'all' keeps it
        self.assertEqual([r[0] for r in self.q07b(rule_status="read-close", **self.DAY)], ["A"])
        self.assertEqual([r[0] for r in self.q07b(rule_status="all", **self.DAY)], ["A", "Z"])

    # ---- Q7c ---------------------------------------------------------------------------------------------------

    def q07c(self, **values):
        return self.rows("q07c", Q07C_COLUMNS, **values)

    def baseline(self):
        self.fx.add("pairs", D20, [pair(pair_id="A", kalshi_question="Will A?")])
        self.fx.add("maker_fills_baseline", D20, [
            fill_baseline(pair_id="A", model="queue", size=10.0, quoted_edge_c=2.0, realized_edge_c=1.0, profit=0.10,
                          capital=5.0, annualized_pct=10.0, kalshi_question="Own?"),
            fill_baseline(pair_id="A", model="queue", size=30.0, quoted_edge_c=1.0, realized_edge_c=2.0, profit=0.60,
                          capital=15.0, annualized_pct=20.0),
            fill_baseline(pair_id="A", model="through", size=20.0, quoted_edge_c=3.0, realized_edge_c=2.5, profit=0.50,
                          capital=10.0, annualized_pct=None)])

    def test_q07c_models(self):
        self.baseline()
        self.assertEqual(self.q07c(**self.DAY), [
            ("A", "queue", "kalshi", "Will A?", "read-close", 2, 40.0, 1.25, 1.75, 0.7, 17.5),
            ("A", "through", "kalshi", "Will A?", "read-close", 1, 20.0, 3.0, 2.5, 0.5, None)])
        self.assertEqual([r[1] for r in self.q07c(model="through", **self.DAY)], ["through"])
        self.assertEqual([r[1] for r in self.q07c(model="queue", **self.DAY)], ["queue"])

    def test_q07c_groups_order_and_filters(self):
        self.fx.add("pairs", D20, [pair(pair_id="A", rule_status="read-close"),
                                   pair(pair_id="B", rule_status="template-read")])
        self.fx.add("maker_fills_baseline", D20, [
            fill_baseline(pair_id="B", model="queue", maker_venue="poly", size=1.0, profit=0.2),
            fill_baseline(pair_id="B", model="queue", maker_venue="kalshi", size=1.0, profit=0.2),
            fill_baseline(pair_id="A", model="through", maker_venue="kalshi", size=1.0, profit=0.2),
            fill_baseline(pair_id="A", model="queue", maker_venue="kalshi", size=1.0, profit=0.2),
            fill_baseline(pair_id="A", model="queue", maker_venue="kalshi", size=1.0, profit=0.3)])
        self.fx.add("maker_fills_baseline", D19, [fill_baseline(pair_id="A", model="queue", size=1.0, profit=5.0)])
        keys = lambda **values: [r[:3] for r in self.q07c(**values)]       # noqa: E731
        self.assertEqual(keys(**self.DAY), [("A", "queue", "kalshi"), ("A", "through", "kalshi"), ("B", "queue", "kalshi"),
                                             ("B", "queue", "poly")])
        self.assertEqual(self.q07c(**self.DAY)[0][9], 0.5)
        self.assertEqual(keys(maker_venue="poly", **self.DAY), [("B", "queue", "poly")])
        self.assertEqual(keys(pair="A", **self.DAY), [("A", "queue", "kalshi"), ("A", "through", "kalshi")])
        self.assertEqual(keys(rule_status="template-read", **self.DAY), [("B", "queue", "kalshi"), ("B", "queue", "poly")])
        self.assertEqual(keys(**{"from": D19, "to": D20})[0], ("A", "queue", "kalshi"))
        self.assertEqual(self.q07c(**{"from": D19, "to": D20})[0][9], 5.5)

    def test_q07c_no_pairs_row_keeps_the_pair_with_empty_names(self):
        self.fx.add("pairs", D20, [pair(pair_id="A")])
        self.fx.add("maker_fills_baseline", D20, [fill_baseline(pair_id="Z", size=1.0, kalshi_question="Own?")])
        self.assertEqual([r[:5] for r in self.q07c(**self.DAY)], [("Z", "queue", "kalshi", None, None)])
        self.assertEqual(self.q07c(rule_status="read-close", **self.DAY), [])

    def test_q07c_contracts_keep_two_decimals(self):
        self.fx.add("pairs", D20, [pair(pair_id="A")])
        self.fx.add("maker_fills_baseline", D20, [fill_baseline(pair_id="A", size=0.4),
                                                  fill_baseline(pair_id="A", size=12.37)])
        self.assertEqual([r[5:7] for r in self.q07c(**self.DAY)], [(2, 12.77)])

    def test_q07c_sums_are_exact(self):
        self.fx.add("pairs", D20, [pair(pair_id=p) for p in "TND"])
        self.fx.add("maker_fills_baseline", D20, exact_sum_fills(
            lambda pair_id, **columns: fill_baseline(pair_id=pair_id, **columns), ("quoted_edge_c", "realized_edge_c")))
        got = {r[0]: r[5:] for r in self.q07c(**self.DAY)}
        # fills, contracts, quoted, realized, profit, annualized
        self.assertEqual(got["T"], (2, 35.9, None, None, 4.74, None))
        self.assertEqual(got["N"], (2, 40.0, 1.58, 1.58, None, 12.6))
        self.assertEqual(got["D"], (2, 1.2, 0.33, 0.33, None, 3.8))

    def test_q07c_sums_are_exact_beyond_six_decimals(self):
        # as for Q7b: pair S's contracts and profit of 0.0049995 total 0.00, not the 0.01 of values rounded to 6
        # decimals first; pair W's weights are so small that rounding one sum of a ratio shows 0.38 or 0.67, not 0.5
        self.fx.add("pairs", D20, [pair(pair_id=p) for p in "SW"])
        self.fx.add("maker_fills_baseline", D20, [
            fill_baseline(pair_id="S", size=0.0049995, profit=0.0049995),
            fill_baseline(pair_id="W", size=0.0000015, capital=0.0000015, quoted_edge_c=0.5, realized_edge_c=0.5,
                          annualized_pct=0.5)])
        got = {r[0]: r[5:] for r in self.q07c(**self.DAY)}
        # fills, contracts, quoted, realized, profit, annualized
        self.assertEqual(got["S"], (1, 0.0, None, None, 0.0, None))
        self.assertEqual(got["W"], (1, 0.0, 0.5, 0.5, None, 0.5))

    def test_q07c_incomplete_days(self):
        self.incomplete_day(D21)
        self.fx.add("pairs", D21, [pair(pair_id="A")])
        self.fx.add("maker_fills_baseline", D21, [fill_baseline(pair_id="A", size=5.0)])
        self.fx.add("maker_fills_baseline", D20, [fill_baseline(pair_id="A", size=6.0)])
        both = {"from": D20, "to": D21}
        self.assertEqual([r[5:7] for r in self.q07c(**both)], [(1, 6.0)])
        self.assertEqual([r[5:7] for r in self.q07c(include_incomplete="yes", **both)], [(2, 11.0)])

    def test_q07c_bad_model(self):
        self.baseline()
        with self.assertRaises(FillError):
            self.q07c(model="other", **self.DAY)

    def test_lint_clean(self):
        for qid in ("q07a", "q07b", "q07c"):
            with self.subTest(qid):
                self.assertEqual(lint(load(qid)), [])


class ActivityTest(MakerCase):
    DAY = {"from": D20, "to": D20}

    def setUp(self):
        super().setUp()
        # the tables a query reads must exist (empty is fine), as they do in the real results
        self.fx.add("pair_quotes", D19, [])
        for venue in ("kalshi", "poly"):
            self.fx.add("trades", D19, [], venue=venue)

    def q08(self, **values):
        return self.rows("q08", Q08_COLUMNS, **values)

    def trades_day(self, date=D20, ticker="KA"):
        self.fx.add("trades", date, [trade(ticker, "buy_yes", 0.40, 10.0, "t1"),
                                     trade(ticker, "sell_yes", 0.60, 5.0, "t2")], venue="kalshi")

    def quotes_day(self, date=D20, pair_id="A"):
        """Five hours of A: 1 h of a 5 cent Kalshi spread, 3 h of a 10 cent one, 1 h with no NO bid."""
        self.fx.add("pair_quotes", date, [
            at(date, 0, H, pair_id, k_yes_bid=0.40, k_no_bid=0.55),
            at(date, H, 3 * H, pair_id, k_yes_bid=0.40, k_no_bid=0.50),
            at(date, 4 * H, H, pair_id, k_yes_bid=0.40, k_no_bid=None)])

    def test_header(self):
        q = load("q08")
        self.assertEqual(q.title, "Q8. Market activity")
        self.assertEqual([(p.name, p.kind, p.default) for p in q.params],
                         [("from", "date", "last - 6"), ("to", "date", "last"), ("pair", "pair", "all"),
                          ("venue", "choice", "all"), ("include_suspect", "choice", "no"),
                          ("include_incomplete", "choice", "no")])
        self.assertEqual(q.params[3].choices, ("all", "kalshi", "poly"))
        for key in ("asks", "why", "row", "data", "caveats", "engines"):
            self.assertTrue(q.meta.get(key), key)
        self.assertEqual(q.meta["data"], "trades, pair_quotes, pairs, daily_quality")
        self.assertEqual(q.meta["engines"], "both")

    def test_q08_activity(self):
        self.fx.add("pairs", D20, [pair(pair_id="A", kalshi_question="Will A?", kalshi_ticker="KA", poly_yes_token="YA")])
        self.trades_day()
        self.quotes_day()
        # 2 trades, 15 contracts, 10 * 0.40 + 5 * (1 - 0.60) = $6.00; of 5 counted hours 4 had both bids (80%) and the
        # spread was 5 cents for 1 h and 10 cents for 3 h, so the time-weighted median is 10; Polymarket had no trades
        # and no bids
        self.assertEqual(self.q08(**self.DAY), [
            (D20, "A", "kalshi", "Will A?", 2, 15.0, 6.0, 10.0, 80.0),
            (D20, "A", "poly", "Will A?", 0, 0.0, 0.0, None, 0.0)])

    def test_q08_contracts_keep_two_decimals(self):
        self.fx.add("pairs", D20, [pair(pair_id="A", kalshi_ticker="KA")])
        self.fx.add("trades", D20, [trade("KA", "buy_yes", 0.40, 0.4, "t1"), trade("KA", "buy_yes", 0.40, 12.37, "t2")],
                    venue="kalshi")
        # 0.4 + 12.37 contracts, each paid 0.40
        self.assertEqual([r[4:7] for r in self.q08(venue="kalshi", **self.DAY)], [(2, 12.77, 5.11)])

    def test_q08_median_is_the_lower_one_when_even(self):
        self.fx.add("pairs", D20, [pair(pair_id="A", kalshi_ticker="KA")])
        self.fx.add("pair_quotes", D20, [at(D20, 0, H, k_yes_bid=0.40, k_no_bid=0.55),
                                         at(D20, H, H, k_yes_bid=0.40, k_no_bid=0.50)])
        self.assertEqual([r[7:] for r in self.q08(venue="kalshi", **self.DAY)], [(5.0, 100.0)])

    def test_q08_dollar_volume_by_who_took(self):
        self.fx.add("pairs", D20, [pair(pair_id="A", kalshi_ticker="KA")])
        self.fx.add("trades", D20, [trade("KA", "buy_yes", 0.25, 4.0, "t1"), trade("KA", "sell_yes", 0.25, 4.0, "t2")],
                    venue="kalshi")
        # 4 * 0.25 + 4 * 0.75
        self.assertEqual([r[4:7] for r in self.q08(venue="kalshi", **self.DAY)], [(2, 8.0, 4.0)])

    def test_q08_sums_are_exact(self):
        self.fx.add("pairs", D20, [pair(pair_id="A", kalshi_ticker="KA")])
        self.fx.add("trades", D20, [trade("KA", "buy_yes", 0.12, 17.319, "t1"),
                                    trade("KA", "sell_yes", 0.78, 18.576, "t2")], venue="kalshi")
        # floating sums depend on the order an engine adds in; each of these is a tie that doubles tip the wrong way:
        # 17.319 + 18.576 = 35.895 -> 35.9 (doubles: 35.89); 17.319 x 0.12 + 18.576 x (1 - 0.78) = 2.07828 + 4.08672 =
        # 6.165 -> 6.17 (6.16)
        self.assertEqual([r[4:7] for r in self.q08(venue="kalshi", **self.DAY)], [(2, 35.9, 6.17)])

    def test_q08_sums_are_exact_beyond_six_decimals(self):
        # a trade of 0.0049995 contracts at the price 1 is 0.0049995 dollars: both total 0.00, where rounding each
        # value to 6 decimals first gives 0.005 and shows 0.01
        self.fx.add("pairs", D20, [pair(pair_id="A", kalshi_ticker="KA")])
        self.fx.add("trades", D20, [trade("KA", "buy_yes", 1.0, 0.0049995, "t1")], venue="kalshi")
        self.assertEqual([r[4:7] for r in self.q08(venue="kalshi", **self.DAY)], [(1, 0.0, 0.0)])

    def test_q08_trades_match_that_days_ticker_and_token(self):
        self.fx.add("pairs", D19, [pair(pair_id="A", kalshi_question="Old?", kalshi_ticker="K1", poly_yes_token="Y1")])
        self.fx.add("pairs", D20, [pair(pair_id="A", kalshi_question="New?", kalshi_ticker="K2", poly_yes_token="Y2")])
        # on each day: a trade of that day's ticker (or token), and one of the other day's (or of a NO token)
        for day, ticker, other, token, no_token in ((D19, "K1", "K2", "Y1", "NY1"), (D20, "K2", "K1", "Y2", "NY2")):
            self.fx.add("trades", day, [trade(ticker, "buy_yes", 0.5, 2.0, "k"), trade(other, "buy_yes", 0.5, 100.0, "x")],
                        venue="kalshi")
            self.fx.add("trades", day, [trade(token, "buy_yes", 0.5, 3.0, "p"), trade(no_token, "buy_yes", 0.5, 100.0, "y")],
                        venue="poly")
        got = self.q08(**{"from": D19, "to": D20})
        # each day's trades join that day's pairs row (the other day's ticker and a token that is no pair's match
        # nothing), and the names are those of the latest row in range
        self.assertEqual([(r[0], r[2], r[3], r[4], r[5]) for r in got], [
            (D19, "kalshi", "New?", 1, 2.0), (D19, "poly", "New?", 1, 3.0),
            (D20, "kalshi", "New?", 1, 2.0), (D20, "poly", "New?", 1, 3.0)])

    def test_q08_a_venue_is_matched_by_its_own_column(self):
        # a Polymarket trade whose market equals the Kalshi ticker is nobody's
        self.fx.add("pairs", D20, [pair(pair_id="A", kalshi_ticker="KA", poly_yes_token="YA")])
        self.fx.add("trades", D20, [trade("KA", "buy_yes", 0.5, 7.0, "x")], venue="poly")
        self.fx.add("trades", D20, [trade("YA", "buy_yes", 0.5, 7.0, "y")], venue="kalshi")
        self.assertEqual(self.q08(**self.DAY), [])

    def test_q08_trades_without_quotes_and_quotes_without_trades(self):
        self.fx.add("pairs", D20, [pair(pair_id="A", kalshi_question="Will A?", kalshi_ticker="KA"),
                                   pair(pair_id="B", kalshi_question="Will B?", kalshi_ticker="KB")])
        self.fx.add("trades", D20, [trade("KB", "buy_yes", 0.10, 20.0, "t")], venue="kalshi")
        self.quotes_day()                                               # A: quotes only
        got = self.q08(venue="kalshi", **self.DAY)
        self.assertEqual(got, [(D20, "A", "kalshi", "Will A?", 0, 0.0, 0.0, 10.0, 80.0),
                               (D20, "B", "kalshi", "Will B?", 1, 20.0, 2.0, None, None)])

    def test_q08_a_trade_with_no_pairs_row_that_day_is_left_out(self):
        self.fx.add("pairs", D19, [pair(pair_id="A", kalshi_ticker="KA")])
        self.fx.add("pairs", D20, [pair(pair_id="B", kalshi_ticker="KB")])
        self.fx.add("trades", D20, [trade("KA", "buy_yes", 0.5, 1.0, "t")], venue="kalshi")
        self.assertEqual(self.q08(**self.DAY), [])

    def test_q08_polymarket_side_uses_its_own_bids(self):
        self.fx.add("pairs", D20, [pair(pair_id="A", kalshi_ticker="KA", poly_yes_token="YA")])
        self.fx.add("trades", D20, [trade("YA", "sell_yes", 0.30, 10.0, "t")], venue="poly")
        self.fx.add("pair_quotes", D20, [
            at(D20, 0, H, k_yes_bid=0.40, k_no_bid=0.55, p_yes_bid=0.30, p_no_bid=0.60),
            at(D20, H, H, k_yes_bid=0.40, k_no_bid=0.55, p_yes_bid=None, p_no_bid=0.60)])
        self.assertEqual([(r[2],) + r[4:] for r in self.q08(**self.DAY)],
                         [("kalshi", 0, 0.0, 0.0, 5.0, 100.0), ("poly", 1, 10.0, 7.0, 10.0, 50.0)])

    def test_q08_filters(self):
        self.fx.add("pairs", D20, [pair(pair_id="A", kalshi_ticker="KA", poly_yes_token="YA"),
                                   pair(pair_id="B", kalshi_ticker="KB", poly_yes_token="YB")])
        self.fx.add("trades", D20, [trade("KA", "buy_yes", 0.5, 1.0, "a"), trade("KB", "buy_yes", 0.5, 2.0, "b")],
                    venue="kalshi")
        self.fx.add("trades", D20, [trade("YA", "buy_yes", 0.5, 4.0, "c")], venue="poly")
        self.fx.add("trades", D19, [trade("KA", "buy_yes", 0.5, 8.0, "d")], venue="kalshi")
        self.fx.add("pairs", D19, [pair(pair_id="A", kalshi_ticker="KA")])
        self.quotes_day(pair_id="A")

        def keys(**values):
            return [(r[0], r[1], r[2], r[5]) for r in self.q08(**values)]

        self.assertEqual(keys(**self.DAY), [(D20, "A", "kalshi", 1.0), (D20, "A", "poly", 4.0),
                                            (D20, "B", "kalshi", 2.0)])
        self.assertEqual(keys(pair="B", **self.DAY), [(D20, "B", "kalshi", 2.0)])
        self.assertEqual(keys(venue="poly", **self.DAY), [(D20, "A", "poly", 4.0)])
        self.assertEqual(keys(venue="kalshi", pair="A", **self.DAY), [(D20, "A", "kalshi", 1.0)])
        self.assertEqual(keys(**{"from": D19, "to": D20})[0], (D19, "A", "kalshi", 8.0))

    def test_q08_order_is_date_pair_venue(self):
        self.fx.add("pairs", D19, [pair(pair_id="B", kalshi_ticker="KB"), pair(pair_id="A", kalshi_ticker="KA")])
        self.fx.add("pairs", D20, [pair(pair_id="B", kalshi_ticker="KB"), pair(pair_id="A", kalshi_ticker="KA")])
        for day in (D20, D19):
            self.fx.add("pair_quotes", day, [at(day, 0, H, "B"), at(day, 0, H, "A")])
        self.assertEqual([r[:3] for r in self.q08(**{"from": D19, "to": D20})],
                         [(D19, "A", "kalshi"), (D19, "A", "poly"), (D19, "B", "kalshi"), (D19, "B", "poly"),
                          (D20, "A", "kalshi"), (D20, "A", "poly"), (D20, "B", "kalshi"), (D20, "B", "poly")])

    def test_q08_suspect_rows_and_holes_are_not_counted_time(self):
        self.fx.add("pairs", D20, [pair(pair_id="A", kalshi_ticker="KA")])
        self.fx.add("pair_quotes", D20, [
            at(D20, 0, H, k_yes_bid=0.40, k_no_bid=0.55),                                    # 5 cents
            at(D20, H, H, k_yes_bid=0.40, k_no_bid=0.30, suspect=True),                       # 30 cents, suspect
            at(D20, 2 * H, H, k_yes_bid=0.40, k_no_bid=0.30, covered=False),                  # a hole
            at(D20, 3 * H, H, k_yes_bid=0.40, k_no_bid=None)])
        self.assertEqual([r[7:] for r in self.q08(venue="kalshi", **self.DAY)], [(5.0, 50.0)])
        # with the suspect hour: 3 counted hours, 2 with both bids; the 5 and 30 cent hours weigh the same, the lower wins
        self.assertEqual([r[7:] for r in self.q08(venue="kalshi", include_suspect="yes", **self.DAY)], [(5.0, 66.7)])

    def test_q08_suspect_rows_do_not_change_the_trades(self):
        self.fx.add("pairs", D20, [pair(pair_id="A", kalshi_ticker="KA")])
        self.trades_day()
        self.fx.add("pair_quotes", D20, [at(D20, 0, H, suspect=True, k_yes_bid=0.40, k_no_bid=0.55)])
        self.assertEqual([r[4:] for r in self.q08(venue="kalshi", **self.DAY)], [(2, 15.0, 6.0, None, None)])

    def test_q08_incomplete_days(self):
        self.incomplete_day(D21)
        self.fx.add("pairs", D20, [pair(pair_id="A", kalshi_ticker="KA")])
        self.fx.add("pairs", D21, [pair(pair_id="A", kalshi_ticker="KA")])
        for day in (D20, D21):
            self.trades_day(day)
            self.quotes_day(day)
        both = {"from": D20, "to": D21, "venue": "kalshi"}
        self.assertEqual([(r[0], r[4]) for r in self.q08(**both)], [(D20, 2)])
        self.assertEqual([(r[0], r[4]) for r in self.q08(include_incomplete="yes", **both)], [(D20, 2), (D21, 2)])

    def test_q08_bad_venue(self):
        self.fx.add("pairs", D20, [pair(pair_id="A")])
        with self.assertRaises(FillError):
            self.q08(venue="other", **self.DAY)

    def test_lint_clean(self):
        self.assertEqual(lint(load("q08")), [])


if __name__ == "__main__":
    unittest.main()
