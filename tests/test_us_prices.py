"""research/us_prices.py: cleaning the US price history, turning it into books, hedging again, and one small run."""
import argparse
import json
import os
import tempfile
import unittest
from unittest import mock

from research import us_prices as us
from recorder.compact import write_manifest
from tests.research_fixtures import Fixture, day_ms, quality, quote

DAY = "2026-11-24"
START = day_ms(DAY)


class CleanTest(unittest.TestCase):
    def test_a_normal_book_is_kept(self):
        self.assertEqual(us.clean(0.25, 0.76), (0.25, 0.76))

    def test_the_made_up_side_of_an_empty_book_is_dropped(self):
        self.assertEqual(us.clean(0.01, 0.99), (0.01, None))      # a long shot nobody bids for
        self.assertEqual(us.clean(0.99, 0.01), (None, 0.01))

    def test_crossed_settled_and_missing_prices_are_dropped(self):
        self.assertEqual(us.clean(0.40, 0.55), (None, None))
        self.assertEqual(us.clean(1.0, 0.0), (None, None))
        self.assertEqual(us.clean(None, 0.6), (None, 0.6))


class BookRowsTest(unittest.TestCase):
    def test_one_row_per_change_with_offers_as_opposite_bids(self):
        rows = us.book_rows("Y", [(0, 0.25, 0.76), (60_000, 0.25, 0.76), (120_000, 0.30, None)])
        self.assertEqual([r["ts_ms"] for r in rows], [0, 120_000])
        self.assertEqual(rows[0]["yes_bids"], [{"price": 0.24, "size": us.DEPTH}])
        self.assertEqual(rows[0]["no_bids"], [{"price": 0.75, "size": us.DEPTH}])
        self.assertEqual(rows[1]["yes_bids"], [])


class HedgeAgainTest(unittest.TestCase):
    MINUTES = [(0, 0.25, 0.76), (60_000, 0.30, 0.71), (120_000, None, 0.70)]
    FILL = {"side": "yes", "price": 0.20, "size": 100.0}

    def test_the_first_price_after_the_fill_is_used(self):
        got = us.hedge_again(self.FILL, self.MINUTES, 0.1, 1_999)            # buys No at 0.71, not 0.76
        self.assertAlmostEqual(got, 100 * (1 - 0.20 - 0.71 - 0.1 * 0.71 * 0.29))

    def test_a_no_fill_buys_yes_and_unknown_prices_give_none(self):
        no = {**self.FILL, "side": "no"}
        self.assertAlmostEqual(us.hedge_again(no, self.MINUTES, 0.0, 0), 100 * (1 - 0.20 - 0.25))
        self.assertIsNone(us.hedge_again(no, self.MINUTES, 0.0, 61_000))
        self.assertIsNone(us.hedge_again(no, self.MINUTES, 0.0, 121_000))

    def test_fill_time_is_the_end_of_its_second(self):
        self.assertEqual(us.fill_ms({"fill_utc": DAY + " 00:01:00"}), START + 60_999)


class FeeTest(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(us.parse_fee("us:0.0695"), ("us", 0.0695))
        self.assertEqual(us.parse_fee("intl:recorded"), ("intl", None))
        for bad in ("us:recorded", "us:", "kalshi:0.1", "us:x"):
            with self.subTest(bad), self.assertRaises(argparse.ArgumentTypeError):
                us.parse_fee(bad)


class PairsFileTest(unittest.TestCase):
    def test_every_pair_is_on_the_watchlist_once_and_exclusions_say_why(self):
        pairs = us.us_pairs()
        self.assertLessEqual(set(pairs), set(us.verdict.reviewed_statuses()))
        self.assertEqual(len({p["slug"] for p in pairs.values()}), len(pairs))
        for p in pairs.values():
            self.assertEqual("skip_from" in p, "why" in p)


class RunDayTest(unittest.TestCase):
    """A Kalshi bid at 20c with a 24c offer; a seller takes it a minute in, and the hedge is bought on the US venue."""

    def run_day(self, rate, **pair_changes):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        fx = Fixture(os.path.join(tmp.name, "store"))
        lv = lambda *x: [{"price": p, "size": s} for p, s in x]  # noqa: E731
        fx.add("books", DAY, [{"ts_ms": START + 1000, "server_ms": START, "market": "K", "source": "ws",
                               "yes_bids": lv((0.20, 50.0)), "no_bids": lv((0.76, 50.0)), "suspect": False,
                               "suspect_levels": None}], venue="kalshi")
        fx.add("books", DAY, [{"ts_ms": START + 1000, "server_ms": START, "market": "Y", "source": "ws",
                               "yes_bids": lv((0.90, 50.0)), "no_bids": lv((0.05, 50.0)), "suspect": False,
                               "suspect_levels": None}], venue="poly")
        fx.add("trades", DAY, [{"trade_id": "t", "market": "K", "ts_ms": START + 70_000, "yes_price": 0.19,
                                "size": 30.0, "taker": "sell_yes", "source": "ws", "recv_ms": START + 70_000,
                                "tx_hash": None}], venue="kalshi")
        fx.add("coverage", DAY, [{"recv_ms": START, "venue": "recorder", "event": "started", "detail": None},
                                 {"recv_ms": START + 60_000, "venue": "poly", "event": "disconnected",
                                  "detail": None}])
        fx.add("daily_quality", DAY, [quality(venue="kalshi")])
        fx.add("pair_quotes", DAY, [quote(pair_id="A", ts_ms=START)])
        pair = {"pair_id": "A", "family": "fam", "rule_status": "template-read", "est_resolution": "2026-12-24",
                "kalshi_ticker": "K", "kalshi_question": "?", "poly_question": "?", "poly_yes_token": "Y",
                "poly_market_id": "1", "kalshi_fee_rate": 0.07, "poly_fee_rate": 0.01, "poly_min_order": 5.0}
        ref = os.path.join(fx.root, "ref", "pairs", "date=" + DAY)
        os.makedirs(ref)
        with open(os.path.join(ref, "pairs.json"), "w", encoding="utf-8") as f:
            json.dump({"pairs": [pair, {**pair, "pair_id": "NOT-ON-US", "kalshi_ticker": "K2"}]}, f)
        write_manifest(fx.store)
        cache = os.path.join(tmp.name, "us")
        os.makedirs(os.path.join(cache, DAY))
        with open(os.path.join(cache, DAY, "A.json"), "w", encoding="utf-8") as f:
            json.dump([[START // 1000 + 60 * i, 0.30, 0.71 if i < 2 else 0.73] for i in range(1441)], f)
        with mock.patch.object(us, "us_pairs", return_value={"A": {"slug": "a", **pair_changes}}), \
                mock.patch.object(us.verdict, "reviewed_statuses", return_value={"A": "read-close"}):
            return us.run_day(("us", rate, DAY, cache, fx.root, 1000))

    def test_the_fill_is_hedged_at_the_next_us_price(self):
        got = self.run_day(0.02)
        self.assertEqual([(f["side"], f["price"], f["date"]) for f in got], [("yes", 0.20, DAY)])
        size = got[0]["size"]
        self.assertGreater(size, 0)
        self.assertAlmostEqual(got[0]["profit"], size * (1 - 0.20 - 0.73 - 0.02 * 0.73 * 0.27))
        self.assertGreater(got[0]["model_profit"], got[0]["profit"])       # the model saw the older, better price

    def test_a_high_fee_leaves_nothing_to_quote(self):
        self.assertEqual(self.run_day(0.5), [])

    def test_a_pair_is_left_out_from_its_day(self):
        self.assertEqual(self.run_day(0.02, skip_from=DAY, why="result"), [])

    def test_missing_prices_say_what_to_do(self):
        with tempfile.TemporaryDirectory() as tmp, self.assertRaisesRegex(FileNotFoundError, "fetch"):
            us.us_minutes(tmp, "A", DAY)


class SummaryTest(unittest.TestCase):
    def test_fills_without_a_price_are_counted_not_added(self):
        f = {"date": DAY, "fill_utc": DAY + " 01:00:00", "pair_id": "A", "family": "fam", "size": 100.0,
             "profit": 2.0, "est_resolution": "2026-12-24"}
        got = us.summary([f, {**f, "profit": None}], [DAY])
        self.assertEqual((got["fills"], got["no_price_to_hedge"], got["profit"]), (1, 1, 2.0))
        self.assertEqual(got["bankroll"]["capital"], 98.0)


if __name__ == "__main__":
    unittest.main()
