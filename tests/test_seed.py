"""Tests for analysis/seed.py: a day's starting books and current markets from the previous day's end state
(docs/RESEARCH_PAGE_DESIGN.md §4.5).

    .venv/bin/python -m unittest tests.test_seed -v
"""
import io
import os
import sys
import tempfile
import unittest

import pyarrow as pa
import pyarrow.parquet as pq

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from analysis import research  # noqa: E402
from analysis.data import open_data  # noqa: E402
from analysis.seed import day_seed  # noqa: E402
from recorder.books import KalshiBook, PolyBook  # noqa: E402
from recorder.compact import dump_state, state_key, write_manifest  # noqa: E402
from tests.test_research import D1, D2, PAIR, T2, Store  # noqa: E402

P2 = {**PAIR, "pair_id": "P2", "kalshi_ticker": "K2", "poly_yes_token": "Y2"}
P3 = {**PAIR, "pair_id": "P3", "kalshi_ticker": "K3"}             # shares Polymarket token Y with P


def kalshi_book(n):
    b = KalshiBook()
    b.yes = {round(0.01 * i, 2): 10.0 + i for i in range(1, n + 1)}
    b.no = {0.4: 5.0}
    return b


def poly_book():
    b = PolyBook()
    b.bid, b.ask = {0.45: 10.0}, {0.5: 10.0}
    return b


def pair_quotes_bytes(covered_by_pair):
    rows = [{c: None for c in research.COLUMNS} | {"pair_id": pid, "ts_ms": T2 - 1000, "dur_ms": 1000,
                                                   "covered": covered}
            for pid, covered in covered_by_pair.items()]
    buf = io.BytesIO()
    pq.write_table(pa.Table.from_pylist(rows, schema=research.PAIR_QUOTES_SCHEMA), buf)
    return buf.getvalue()


class DaySeedTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.s = Store(self.tmp.name, pairs=(PAIR, P2, P3), days=(D1, D2))
        self.s.k(D2, 1000)                       # D2 needs book files to be a day at all
        self.s.p(D2, 1000)
        self.s.finish()
        self.store = self.s.store
        self.store.write(state_key(D1), dump_state({"K": kalshi_book(30), "K2": kalshi_book(2), "K3": kalshi_book(2)},
                                                   {"Y": poly_book(), "Y2": poly_book()}))
        self.pq_key = f"curated/results/pair_quotes/date={D1}/part-0.parquet"
        self.store.write(self.pq_key, pair_quotes_bytes({"P": True, "P2": False, "P3": False}))
        write_manifest(self.store)

    def seed(self, d=D2, results_dir=None):
        return day_seed(open_data(self.tmp.name), d, results_dir)

    def test_rows_match_compaction_levels(self):
        seed = self.seed()
        row = seed.rows[("kalshi", "K")]
        self.assertEqual(row["yes_bids"], kalshi_book(30).yes_bids())            # the 25 levels compaction keeps
        self.assertEqual(len(row["yes_bids"]), 25)
        self.assertEqual(seed.rows[("poly", "Y")]["no_bids"], poly_book().no_bids())
        self.assertEqual((row["ts_ms"], row["source"], row["suspect"], seed.day_start_ms), (T2, "seed", False, T2))

    def test_covered_pair_markets_are_valid(self):
        valid = self.seed().valid
        self.assertIn(("kalshi", "K"), valid)
        self.assertIn(("poly", "Y"), valid)
        self.assertNotIn(("kalshi", "K2"), valid)
        self.assertNotIn(("poly", "Y2"), valid)

    def test_shared_market_valid_if_any_pair_covered(self):
        valid = self.seed().valid
        self.assertIn(("poly", "Y"), valid)                   # P is covered; P3 (same token) is not
        self.assertNotIn(("kalshi", "K3"), valid)

    def test_missing_inputs_give_none(self):
        self.assertIsNone(self.seed(d=D1))                    # no end state for the day before D1
        os.remove(os.path.join(self.tmp.name, *self.pq_key.split("/")))
        write_manifest(self.store)
        self.assertIsNone(self.seed())                        # end state, but no pair_quotes: not validated

    def test_pair_quotes_from_results_dir(self):
        os.remove(os.path.join(self.tmp.name, *self.pq_key.split("/")))
        write_manifest(self.store)
        out = os.path.join(self.tmp.name, "out")
        path = research._table_path(out, "pair_quotes", D1)
        os.makedirs(os.path.dirname(path))
        with open(path, "wb") as f:
            f.write(pair_quotes_bytes({"P": False, "P2": True, "P3": False}))
        valid = self.seed(results_dir=out).valid
        self.assertEqual(valid, {("kalshi", "K2"), ("poly", "Y2")})


if __name__ == "__main__":
    unittest.main()
