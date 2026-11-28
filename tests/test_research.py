"""Tests for analysis/research.py: the research tables (pair_quotes, pairs, daily_quality), docs/RESEARCH_PAGE_DESIGN.md §3.

    .venv/bin/python -m unittest tests.test_research -v
"""
import io
import json
import os
import sys
import tempfile
import unittest

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from analysis import research  # noqa: E402
from recorder.compact import BOOKS_SCHEMA, COVERAGE_SCHEMA, TRADES_SCHEMA, write_manifest  # noqa: E402
from recorder.store import LocalStore  # noqa: E402

D1, D2 = "2026-11-18", "2026-11-19"
T1 = 1_794_960_000_000          # 2026-11-18 00:00:00 UTC
T2 = T1 + 86_400_000
DAY_MS = 86_400_000
START = {D1: T1, D2: T2}
PAIR = {"pair_id": "P", "family": "fam", "rule_status": "read-close", "rule_note": None,
        "est_resolution": "2027-11-18", "kalshi_ticker": "K", "kalshi_question": "Will X?",
        "kalshi_fee_rate": 0.0, "kalshi_maker_fee_rate": 0.0, "poly_market_id": "1", "poly_question": "Will X?",
        "poly_yes_token": "Y", "poly_condition_id": "c", "poly_fee_rate": 0.0, "poly_maker_fee_rate": 0.0,
        "poly_min_order": 0.0}


def lv(*pairs):
    return [{"price": p, "size": s} for p, s in pairs]


def book(ts_ms, market, yes=(), no=(), suspect=False, levels=None, source="delta"):
    return dict(ts_ms=ts_ms, server_ms=None, market=market, yes_bids=lv(*yes), no_bids=lv(*no), source=source,
                suspect=suspect, suspect_levels=[{"side": s, "price": p} for s, p in levels] if levels else None)


class Store:
    """A local store with curated books, coverage, trades and reference files for one or more days."""

    def __init__(self, root, pairs=(PAIR,), days=(D1,)):
        self.store = LocalStore(root)
        self.books = {(d, v): [] for d in days for v in ("kalshi", "poly")}
        self.coverage = {d: [] for d in days}
        self.trades = {}
        self.skip = set()
        for d in days:
            self.store.write(f"ref/pairs/date={d}/pairs.json", json.dumps({"pairs": list(pairs)}).encode())
            self.store.write(f"ref/rates/date={d}/tbill.json", json.dumps({"rate_date": d, "yield_pct": 4.0}).encode())

    def k(self, d, ms, market="K", **kw):
        self.books[(d, "kalshi")].append(book(START[d] + ms, market, **kw))

    def p(self, d, ms, market="Y", **kw):
        self.books[(d, "poly")].append(book(START[d] + ms, market, **kw))

    def cov(self, d, ms, venue, event, **detail):
        self.coverage[d].append(dict(recv_ms=START[d] + ms, venue=venue, event=event,
                                     detail=json.dumps(detail) if detail else None))

    def trade(self, d, venue, ms, recv_ms=None, n=[0]):
        n[0] += 1
        self.trades.setdefault((d, venue), []).append(dict(
            trade_id=f"t{n[0]}", market="K" if venue == "kalshi" else "Y", ts_ms=START[d] + ms, yes_price=0.5,
            size=1.0, taker="yes", source="rest", recv_ms=None if recv_ms is None else START[d] + recv_ms,
            tx_hash=None))

    def _write(self, key, rows, schema):
        buf = io.BytesIO()
        pq.write_table(pa.Table.from_pylist(rows, schema=schema), buf)
        self.store.write(key, buf.getvalue())

    def finish(self):
        for (d, venue), rows in self.books.items():
            if (d, venue) not in self.skip:
                self._write(f"curated/books/venue={venue}/date={d}/part-0.parquet", rows, BOOKS_SCHEMA)
        for d, rows in self.coverage.items():
            self._write(f"curated/coverage/date={d}/part-0.parquet", rows, COVERAGE_SCHEMA)
        for (d, venue), rows in self.trades.items():
            self._write(f"curated/trades/venue={venue}/date={d}/part-0.parquet", rows, TRADES_SCHEMA)
        write_manifest(self.store)
        return self


class TopChangesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "books.parquet")
        self.con = duckdb.connect()

    def write(self, rows):
        pq.write_table(pa.Table.from_pylist(rows, schema=BOOKS_SCHEMA), self.path)

    def test_top_changes_keeps_only_top_changes_and_snapshots(self):
        self.write([
            book(T1 + 0, "K", yes=[(0.5, 10)]),
            book(T1 + 5, "K", yes=[(0.5, 10), (0.4, 7)]),            # deeper level only: top unchanged
            book(T1 + 9, "K", yes=[(0.5, 12)]),                      # top size change...
            book(T1 + 9, "K", yes=[(0.51, 3)]),                      # ...then a new top in the same ms
            book(T1 + 20, "K", yes=[(0.51, 3)], source="snapshot"),  # same top, but a snapshot (after a reconnect)
        ])
        got = [(r["ts_ms"] - T1, r["yb"], r["ys"]) for r in research.top_changes(self.con, self.path)]
        self.assertEqual(got, [(0, 0.5, 10), (9, 0.51, 3), (20, 0.51, 3)])

    def test_top_changes_keeps_suspect_changes(self):
        self.write([
            book(T1 + 0, "Y", no=[(0.6, 10)]),
            book(T1 + 4, "Y", no=[(0.6, 10)], suspect=True, levels=[("no", 0.4)]),
        ])
        got = research.top_changes(self.con, self.path)
        self.assertEqual(len(got), 2)
        self.assertTrue(got[1]["suspect"])
        self.assertEqual(got[1]["suspect_levels"], [("no", 0.4)])
        self.assertEqual((got[0]["nb"], got[0]["ns"], got[0]["yb"]), (0.6, 10, None))

    def test_book_counts(self):
        self.write([
            book(T1 + 0, "Y", no=[(0.6, 10)]),
            book(T1 + 4, "Y", no=[(0.6, 10)], suspect=True, levels=[("no", 0.4)]),
            book(T1 + 8, "Z", yes=[(0.3, 5)], source="rest_repair"),
        ])
        got = research.book_counts(self.con, self.path)
        self.assertEqual({k: got[k] for k in ("book_rows", "suspect_rows", "markets", "rest_repairs")},
                         {"book_rows": 3, "suspect_rows": 1, "markets": 2, "rest_repairs": 1})
        self.assertEqual(len(got["suspect_tops"]), 1)
        self.assertEqual(got["suspect_tops"][0]["suspect_levels"], [("no", 0.4)])


def top(yb=None, ys=None, nb=None, ns=None, suspect=False, levels=None):
    return {"yb": yb, "ys": ys, "nb": nb, "ns": ns, "suspect": suspect, "suspect_levels": levels}


FEE_PAIR = {**PAIR, "kalshi_fee_rate": 0.07, "poly_fee_rate": 0.02, "poly_min_order": 5.0}
K0 = top(yb=0.5, ys=10, nb=0.4, ns=10)
P0 = top(yb=0.45, ys=10, nb=0.5, ns=10)


class QuoteValuesTest(unittest.TestCase):
    def test_gap_and_tradable_match_edge_walk(self):
        from edge import walk
        v = research.quote_values(FEE_PAIR, top(yb=0.47, ys=100), top(nb=0.60, ns=100), T1)
        expected = walk([(0.4, 100)], [(0.53, 100)], 0.02, 0.07, poly_min_size=5.0)
        self.assertEqual(v["gap_pyes_kno_c"], round(expected.top_edge * 100, 4))
        self.assertGreater(v["gap_pyes_kno_c"], 0)
        self.assertEqual(v["size_pyes_kno"], 100)
        self.assertIs(v["tradable_pyes_kno"], True)

    def test_round_up_makes_one_contract_untradable(self):
        pair = {**PAIR, "kalshi_fee_rate": 0.07}
        one = research.quote_values(pair, top(yb=0.47, ys=1), top(nb=0.549, ns=1), T1)
        self.assertGreater(one["gap_pyes_kno_c"], 0)          # 1 - 0.451 - 0.53 - 0.0174 = +0.16 c on paper...
        self.assertIs(one["tradable_pyes_kno"], False)         # ...but Kalshi's fee rounds up to 2 c per order
        many = research.quote_values(pair, top(yb=0.47, ys=100), top(nb=0.549, ns=100), T1)
        self.assertIs(many["tradable_pyes_kno"], True)         # 100 contracts: 1.75 $ of fees, still a profit

    def test_min_order_blocks_tradable(self):
        v = research.quote_values(FEE_PAIR, top(yb=0.47, ys=3), top(nb=0.60, ns=3), T1)
        self.assertGreater(v["gap_pyes_kno_c"], 0)
        self.assertIs(v["tradable_pyes_kno"], False)

    def test_empty_side_gives_empty_gap(self):
        v = research.quote_values(PAIR, top(yb=0.5, ys=10, nb=0.4, ns=10), top(yb=0.45, ys=10), T1)
        self.assertIsNone(v["gap_pyes_kno_c"])
        self.assertIsNone(v["size_pyes_kno"])
        self.assertIs(v["tradable_pyes_kno"], False)
        self.assertEqual(v["gap_pno_kyes_c"], round((1 - 0.55 - 0.6) * 100, 4))

    def test_ann_pct(self):
        from analysis.economics import annualize
        v = research.quote_values(PAIR, top(yb=0.47, ys=10), top(nb=0.60, ns=10), T1)
        gap = 1 - 0.4 - 0.53
        self.assertEqual(v["ann_pyes_kno_pct"], round(annualize(gap / 0.93, T1, "2027-11-18") * 100, 2))
        loss = research.quote_values(PAIR, top(yb=0.40, ys=10), top(nb=0.50, ns=10), T1)
        self.assertLess(loss["gap_pyes_kno_c"], 0)
        self.assertIsNone(loss["ann_pyes_kno_pct"])

    def test_top_suspect(self):
        self.assertTrue(research.top_suspect("kalshi", top(yb=0.5, suspect=True)))
        self.assertTrue(research.top_suspect("poly", top(nb=0.6, suspect=True, levels=None)))
        self.assertTrue(research.top_suspect("poly", top(nb=0.6, suspect=True, levels=[("no", 0.62)])))
        self.assertFalse(research.top_suspect("poly", top(nb=0.6, suspect=True, levels=[("no", 0.30)])))
        self.assertFalse(research.top_suspect("poly", top(nb=0.6)))


def brief(rows):
    return [(r["ts_ms"] - T1, r["covered"], r["changed_venue"]) for r in rows]


class QuoteBuilderTest(unittest.TestCase):
    def covered_builder(self, pairs=(PAIR,)):
        b = research.QuoteBuilder(list(pairs), T1)
        b.apply(T1 + 5, [("kalshi", "K", K0)])
        b.apply(T1 + 10, [("poly", "Y", P0)])
        return b

    def test_rows_durations_and_changed_venue(self):
        b = self.covered_builder()
        b.apply(T1 + 50, [("kalshi", "K", top(yb=0.52, ys=10, nb=0.4, ns=10))])
        b.apply(T1 + 80, [("poly", "Y", top(yb=0.45, ys=20, nb=0.5, ns=10))])
        rows = b.finish(T1 + DAY_MS)
        self.assertEqual(brief(rows), [(0, False, None), (10, True, None), (50, True, "kalshi"), (80, True, "poly")])
        self.assertEqual(sum(r["dur_ms"] for r in rows), DAY_MS)
        self.assertIsNone(rows[0]["k_yes_bid"])
        self.assertEqual((rows[3]["p_yes_size"], rows[3]["k_yes_bid"]), (20, 0.52))

    def test_unchanged_tuple_emits_nothing(self):
        b = self.covered_builder()
        b.apply(T1 + 30, [("kalshi", "K", dict(K0))])
        self.assertEqual(len(b.finish(T1 + DAY_MS)), 2)

    def test_ages_follow_price_not_size(self):
        b = self.covered_builder()
        b.apply(T1 + 50, [("kalshi", "K", top(yb=0.52, ys=10, nb=0.4, ns=10))])
        b.apply(T1 + 70, [("kalshi", "K", top(yb=0.52, ys=99, nb=0.4, ns=10))])
        row = b.finish(T1 + DAY_MS)[-1]
        self.assertEqual((row["ts_ms"] - T1, row["k_age_ms"], row["p_age_ms"]), (70, 20, 60))

    def test_hole_and_recovery(self):
        b = self.covered_builder()
        b.invalidate_venue(T1 + 100, "poly")
        b.apply(T1 + 150, [("poly", "Y", P0)])
        rows = b.finish(T1 + DAY_MS)
        self.assertEqual(brief(rows)[-2:], [(100, False, None), (150, True, None)])
        self.assertIsNone(rows[-2]["k_yes_bid"])
        self.assertIsNone(rows[-2]["tradable_pyes_kno"])

    def test_shared_poly_market_feeds_two_pairs(self):
        p2 = {**PAIR, "pair_id": "P2", "kalshi_ticker": "K2"}
        b = research.QuoteBuilder([PAIR, p2], T1)
        b.apply(T1 + 5, [("kalshi", "K", K0), ("kalshi", "K2", K0)])
        b.apply(T1 + 10, [("poly", "Y", P0)])
        b.apply(T1 + 20, [("poly", "Y", top(yb=0.46, ys=10, nb=0.5, ns=10))])
        rows = b.finish(T1 + DAY_MS)
        for pid in ("P", "P2"):
            self.assertEqual([r["ts_ms"] - T1 for r in rows if r["pair_id"] == pid], [0, 10, 20])

    def test_midnight_split_and_seed(self):
        b = self.covered_builder()
        b.apply(T1 + 50, [("kalshi", "K", top(yb=0.52, ys=10, nb=0.4, ns=10))])
        day1 = b.finish(T2)
        b.midnight(T2, [PAIR])
        b.apply(T2 + 5, [("poly", "Y", top(yb=0.47, ys=10, nb=0.5, ns=10))])
        day2 = b.finish(T2 + DAY_MS)
        first = day2[0]
        self.assertEqual((first["ts_ms"], first["changed_venue"], first["covered"]), (T2, None, True))
        self.assertEqual(first["k_yes_bid"], day1[-1]["k_yes_bid"])
        self.assertEqual(first["k_age_ms"], T2 - (T1 + 50))
        self.assertEqual(sum(r["dur_ms"] for r in day1), DAY_MS)
        self.assertEqual(sum(r["dur_ms"] for r in day2), DAY_MS)

        seeded = research.QuoteBuilder([PAIR], T2, seed=[day1[-1]])
        seeded.apply(T2 + 5, [("poly", "Y", top(yb=0.47, ys=10, nb=0.5, ns=10))])
        self.assertEqual(seeded.finish(T2 + DAY_MS), day2)


if __name__ == "__main__":
    unittest.main()
