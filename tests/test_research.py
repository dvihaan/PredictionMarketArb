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


if __name__ == "__main__":
    unittest.main()
