"""Tests for analysis/research.py: the research tables (pair_quotes, pairs, daily_quality), docs/RESEARCH_PAGE_DESIGN.md §3.

    .venv/bin/python -m unittest tests.test_research -v
"""
import contextlib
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
        self.skip, self.legacy = set(), set()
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
                name = "part-legacy.parquet" if d in self.legacy else "part-0.parquet"
                self._write(f"curated/books/venue={venue}/date={d}/{name}", rows, BOOKS_SCHEMA)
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

    def test_snapshot_followed_by_delta_in_same_ms_is_kept(self):
        self.write([
            book(T1 + 0, "K", yes=[(0.5, 10)]),
            book(T1 + 7, "K", yes=[(0.5, 10)], source="snapshot"),   # reconnect: same top...
            book(T1 + 7, "K", yes=[(0.5, 10), (0.3, 1)]),            # ...and a delta in the same ms, top unchanged
        ])
        self.assertEqual([r["ts_ms"] - T1 for r in research.top_changes(self.con, self.path)], [0, 7])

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


QUIET = lambda s: None  # noqa: E731
KB = dict(yes=[(0.5, 10)], no=[(0.4, 10)])
PB = dict(yes=[(0.45, 10)], no=[(0.5, 10)])
H10, H10_30 = 36_000_000, 37_800_000           # 10:00 and 10:30 UTC, ms after midnight


class RunResearchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def run_store(self, s, **kw):
        from analysis.data import open_data
        s.finish()
        return research.run_research(open_data(self.tmp.name), today=kw.pop("today", "2026-12-31"), log=QUIET, **kw)

    def test_two_day_run_end_to_end(self):
        s = Store(self.tmp.name, days=(D1, D2))
        s.k(D1, 1000, **KB)
        s.p(D1, 2000, **PB)
        s.cov(D1, H10, "poly", "disconnected")
        s.cov(D1, H10 + 299_000, "poly", "connected")
        s.p(D1, H10 + 300_000, source="snapshot", **PB)
        s.k(D2, 5000, yes=[(0.52, 10)], no=[(0.4, 10)])
        res = self.run_store(s)
        day1, day2 = res[D1]["pair_quotes"], res[D2]["pair_quotes"]
        self.assertEqual([(r["ts_ms"] - T1, r["covered"]) for r in day1],
                         [(0, False), (2000, True), (H10, False), (H10 + 300_000, True)])
        self.assertEqual(sum(r["dur_ms"] for r in day1), DAY_MS)
        self.assertEqual((day2[0]["ts_ms"], day2[0]["changed_venue"], day2[0]["covered"]), (T2, None, True))
        self.assertEqual((day2[1]["ts_ms"] - T2, day2[1]["changed_venue"]), (5000, "kalshi"))
        self.assertEqual(sum(r["dur_ms"] for r in day2), DAY_MS)

    def test_recorder_started_without_stop(self):
        s = Store(self.tmp.name)
        s.k(D1, 1000, **KB)
        s.p(D1, 2000, **PB)
        s.k(D1, 3000, yes=[(0.51, 10)], no=[(0.4, 10)])
        s.cov(D1, 5000, "recorder", "started")             # no "stopped" first: the recorder died after 3000
        s.k(D1, 6000, source="snapshot", **KB)              # after a (re)start, each book begins with a snapshot
        s.p(D1, 6000, source="snapshot", **PB)
        rows = self.run_store(s)[D1]["pair_quotes"]
        self.assertEqual([(r["ts_ms"] - T1, r["covered"], r["dur_ms"]) for r in rows[:3]],
                         [(0, False, 2000), (2000, True, 1000), (3000, False, 3000)])
        self.assertTrue(rows[3]["covered"])

    def test_market_never_seen_is_one_hole(self):
        p2 = {**PAIR, "pair_id": "P2", "kalshi_ticker": "K2", "poly_yes_token": "Y2"}
        s = Store(self.tmp.name, pairs=(PAIR, p2))
        s.k(D1, 1000, **KB)
        s.p(D1, 2000, **PB)
        rows = [r for r in self.run_store(s)[D1]["pair_quotes"] if r["pair_id"] == "P2"]
        self.assertEqual([(r["ts_ms"], r["covered"], r["dur_ms"]) for r in rows], [(T1, False, DAY_MS)])

    def test_missing_venue_file(self):
        s = Store(self.tmp.name)
        s.k(D1, 1000, **KB)
        s.skip.add((D1, "poly"))
        rows = self.run_store(s)[D1]["pair_quotes"]
        self.assertTrue(rows)
        self.assertFalse(any(r["covered"] for r in rows))

    def test_legacy_day_skipped(self):
        s = Store(self.tmp.name)
        s.k(D1, 1000, **KB)
        s.p(D1, 2000, **PB)
        s.legacy.add(D1)
        self.assertNotIn(D1, self.run_store(s))

    def test_pairs_table(self):
        s = Store(self.tmp.name)
        s.k(D1, 1000, **KB)
        got = self.run_store(s)[D1]["pairs"]
        self.assertEqual(got, [{**{f: PAIR.get(f) for f in research.PAIR_FIELDS[:-1]}, "tbill_pct": 4.0}])

    def test_daily_quality(self):
        s = Store(self.tmp.name)
        s.k(D1, 1000, **KB)
        s.k(D1, 2000, suspect=True, **KB)
        s.k(D1, 3000, yes=[(0.51, 10)], no=[(0.4, 10)])
        s.p(D1, 1000, **PB)
        s.p(D1, 2000, suspect=True, levels=[("no", 0.5)], **PB)      # the best NO level itself is marked
        s.p(D1, 3000, source="rest_repair", **PB)
        s.cov(D1, 100, "kalshi", "resync")
        s.cov(D1, 200, "kalshi", "resync")
        s.cov(D1, H10, "poly", "disconnected")
        s.cov(D1, H10_30, "poly", "connected")
        for ms, recv in ((10, 11), (20, None), (30, 31)):
            s.trade(D1, "poly", ms, recv)
        q = {r["venue"]: r for r in self.run_store(s)[D1]["daily_quality"]}
        self.assertEqual(q["kalshi"], {"venue": "kalshi", "markets": 1, "book_rows": 3, "suspect_rows": 1,
                                       "suspect_top_rows": 1, "repairs": 2, "disconnects": 0, "hole_min": 0.0,
                                       "trades": 0, "trades_untimed": 0, "complete": True,
                                       "incomplete_reason": None})
        self.assertEqual(q["poly"], {"venue": "poly", "markets": 1, "book_rows": 3, "suspect_rows": 1,
                                     "suspect_top_rows": 1, "repairs": 1, "disconnects": 1, "hole_min": 30.0,
                                     "trades": 3, "trades_untimed": 1, "complete": True,
                                     "incomplete_reason": None})

    def test_today_ends_at_last_event(self):
        s = Store(self.tmp.name)
        s.k(D1, 1000, **KB)
        s.p(D1, 5000, **PB)
        rows = self.run_store(s, today=D1)[D1]["pair_quotes"]
        self.assertEqual(sum(r["dur_ms"] for r in rows), 5000)


class OutputAndCheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store_dir = os.path.join(self.tmp.name, "store")
        self.out = os.path.join(self.tmp.name, "out")

    def data(self):
        from analysis.data import open_data
        return open_data(self.store_dir)

    def two_days(self):
        s = Store(self.store_dir, days=(D1, D2))
        s.k(D1, 1000, **KB)
        s.p(D1, 2000, **PB)
        s.k(D1, 9000, yes=[(0.53, 10)], no=[(0.4, 10)])
        s.p(D2, 5000, yes=[(0.47, 10)], no=[(0.5, 10)])
        return s.finish()

    def test_write_and_seed_roundtrip(self):
        self.two_days()
        both = research.run_research(self.data(), today="2026-12-31", log=QUIET)
        research.write_tables(self.out, {D1: both[D1]})
        seed = research.load_seed(self.out, D2)
        self.assertEqual([r["pair_id"] for r in seed], ["P"])
        alone = research.run_research(self.data(), from_date=D2, to_date=D2, seed=seed, today="2026-12-31", log=QUIET)
        self.assertEqual(alone[D2]["pair_quotes"], both[D2]["pair_quotes"])
        self.assertIsNone(research.load_seed(self.out, D1))

    def test_incomplete_flags(self):
        """daily_quality says whether a day's results are complete (design §4.3): flagged by the caller (e.g. a
        failed Polymarket re-fetch), or by the research run itself when the previous live day's results are missing."""
        from analysis import run as run_cli
        self.two_days()

        def quality(out, d, *extra):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                run_cli.main(["research", "--source", self.store_dir, "--from", d, "--to", d, "--out", out, *extra])
            rows = pq.ParquetFile(research._table_path(out, "daily_quality", d)).read().to_pylist()
            return {(r["complete"], r["incomplete_reason"]) for r in rows}

        self.assertEqual(quality(self.out, D1, "--incomplete", "polymarket re-fetch failed"),
                         {(False, "polymarket re-fetch failed")})
        self.assertEqual(quality(os.path.join(self.tmp.name, "empty"), D2),
                         {(False, "previous day's results missing: started from empty books")})
        self.assertEqual(quality(self.out, D2), {(True, None)})              # seeded from D1's results in --out
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(run_cli.main(["research", "--source", self.store_dir, "--from", D2, "--to", D2,
                                           "--out", os.path.join(self.tmp.name, "empty2")]), 3)   # machine-readable
            self.assertEqual(run_cli.main(["research", "--source", self.store_dir, "--from", D2, "--to", D2,
                                           "--out", self.out]), 0)

    def test_load_seed_falls_back_to_source(self):
        """Nothing in --out (a fresh job machine): the previous day's pair_quotes come from the store."""
        from recorder.compact import write_manifest
        self.two_days()
        both = research.run_research(self.data(), today="2026-12-31", log=QUIET)
        store_out = os.path.join(self.store_dir)                  # publish D1's tables into the store itself
        research.write_tables(os.path.join(store_out, "curated"), {D1: both[D1]})
        write_manifest(LocalStore(self.store_dir))
        seed = research.load_seed(os.path.join(self.tmp.name, "empty"), D2, data=self.data())
        self.assertEqual([r["pair_id"] for r in seed], ["P"])
        self.assertIsNone(research.load_seed(os.path.join(self.tmp.name, "empty"), D2))

    def test_seeded_day_after_crash_before_midnight_matches_multi_day(self):
        """The recorder died on D1 (no stop) and restarted at 00:30 on D2: D2 is a hole until then, seeded or not."""
        s = Store(self.store_dir, days=(D1, D2))
        s.k(D1, 1000, **KB)
        s.p(D1, 2000, **PB)
        s.cov(D2, 1_800_000, "recorder", "started")
        s.k(D2, 1_801_000, source="snapshot", **KB)
        s.p(D2, 1_801_000, source="snapshot", **PB)
        s.finish()
        both = research.run_research(self.data(), today="2026-12-31", log=QUIET)
        research.write_tables(self.out, {D1: both[D1]})
        alone = research.run_research(self.data(), from_date=D2, to_date=D2, seed=research.load_seed(self.out, D2),
                                      today="2026-12-31", log=QUIET)
        first = both[D2]["pair_quotes"][0]
        self.assertEqual((first["ts_ms"], first["covered"], first["dur_ms"]), (T2, False, 1_801_000))
        self.assertEqual(alone[D2]["pair_quotes"], both[D2]["pair_quotes"])

    def test_load_seed_uses_little_memory(self):
        """The nightly run loads the seed on a server with ~520 MB free; a day can hold 300k+ rows."""
        import tracemalloc
        pids, per = [f"P{i:02d}" for i in range(57)], 2_100            # ~120k rows
        n = len(pids) * per
        cols = {f.name: pa.nulls(n, f.type) for f in research.PAIR_QUOTES_SCHEMA}
        cols.update(pair_id=pa.array([p for p in pids for _ in range(per)]),
                    ts_ms=pa.array([T1 + i for _ in pids for i in range(per)], pa.int64()),
                    covered=pa.array([True] * n))
        path = research._table_path(self.out, "pair_quotes", D1)
        os.makedirs(os.path.dirname(path))
        pq.write_table(pa.Table.from_arrays([cols[c] for c in research.COLUMNS], schema=research.PAIR_QUOTES_SCHEMA),
                       path)
        tracemalloc.start()
        seed = research.load_seed(self.out, D2)
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        self.assertEqual([(r["pair_id"], r["ts_ms"]) for r in seed], [(p, T1 + per - 1) for p in pids])
        self.assertLess(peak, 20_000_000)

    def test_check_against_episodes_clean(self):
        from analysis.episodes import Run
        s = Store(self.store_dir)
        s.k(D1, 1000, yes=[(0.5, 10)], no=[(0.4, 10)])
        s.p(D1, 2000, yes=[(0.3, 10)], no=[(0.6, 10)])       # YES on Polymarket at 0.40 + NO on Kalshi at 0.50
        s.p(D1, 5000, yes=[(0.3, 10)], no=[(0.4, 10)])       # gap gone
        s.finish()
        data = self.data()
        quotes = research.run_research(data, today="2026-12-31", log=QUIET)[D1]["pair_quotes"]
        run = Run(data, log=QUIET)
        run.run([D1])
        got = research.check_against_episodes(quotes, run.tracker.done)
        self.assertEqual({k: got[k] for k in ("episodes", "outside_episode", "start_without_gap")},
                         {"episodes": 1, "outside_episode": 0, "start_without_gap": 0})
        self.assertEqual(got["tradable_rows"], 1)

    def test_cli_research_writes_partitions(self):
        from analysis import run as run_cli
        self.two_days()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            run_cli.main(["research", "--source", self.store_dir, "--from", D1, "--to", D1, "--out", self.out])
        for table in ("pair_quotes", "pairs", "daily_quality"):
            self.assertTrue(os.path.exists(os.path.join(self.out, "results", table, f"date={D1}", "part-0.parquet")))

    def test_cli_logs_pairs_starting_in_a_hole(self):
        """Seeding forgets the current venue of a pair in a hole at midnight (accepted limit): the log counts them."""
        from analysis import run as run_cli
        s = Store(self.store_dir, days=(D1, D2))
        s.k(D1, 1000, **KB)
        s.p(D1, 2000, **PB)
        s.cov(D1, DAY_MS - 60_000, "poly", "disconnected")      # still out at midnight
        s.p(D2, 60_000, source="snapshot", **PB)
        s.finish()
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            run_cli.main(["research", "--source", self.store_dir, "--from", D1, "--to", D1, "--out", self.out])
            run_cli.main(["research", "--source", self.store_dir, "--from", D2, "--to", D2, "--out", self.out])
        self.assertIn("1 pair in a coverage hole at midnight: P", err.getvalue())

    def test_cli_check_leaves_published_tables_alone(self):
        """--check runs unseeded (like the episodes), so it must not replace a published, seeded day."""
        from analysis import run as run_cli
        self.two_days()
        path = research._table_path(self.out, "pair_quotes", D2)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            run_cli.main(["research", "--source", self.store_dir, "--from", D1, "--to", D2, "--out", self.out])
            published = pq.ParquetFile(path).read().to_pylist()
            self.assertTrue(published[0]["covered"])        # D2 starts from D1's state; unseeded it would be a hole
            run_cli.main(["research", "--source", self.store_dir, "--from", D2, "--to", D2, "--out", self.out,
                          "--check"])
        self.assertEqual(pq.ParquetFile(path).read().to_pylist(), published)


class FileSinkTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store_dir = os.path.join(self.tmp.name, "store")
        self.out = os.path.join(self.tmp.name, "out")

    def test_streamed_files_match_memory(self):
        from analysis.data import open_data
        s = Store(self.store_dir, days=(D1, D2))
        s.k(D1, 1000, **KB)
        s.p(D1, 2000, **PB)
        for i in range(10):                               # enough rows to cross a tiny flush threshold
            s.k(D1, 3000 + i, yes=[(0.50 + i / 1000, 10)], no=[(0.4, 10)])
        s.cov(D1, H10, "poly", "disconnected")
        s.p(D1, H10 + 5, source="snapshot", **PB)
        s.p(D2, 5000, yes=[(0.47, 10)], no=[(0.5, 10)])
        s.finish()
        memory = research.run_research(open_data(self.store_dir), today="2026-12-31", log=QUIET)
        sink = research.FileSink(self.out)
        done = research.run_research(open_data(self.store_dir), today="2026-12-31", log=QUIET, sink=sink,
                                     flush_rows=3)
        self.assertEqual(done, [D1, D2])
        for d in (D1, D2):
            for table in ("pair_quotes", "pairs", "daily_quality"):
                path = os.path.join(self.out, "results", table, f"date={d}", "part-0.parquet")
                self.assertEqual(pq.ParquetFile(path).read().to_pylist(), memory[d][table], (d, table))   # no path partitions
            self.assertEqual(os.listdir(os.path.join(self.out, "results", "pair_quotes", f"date={d}")),
                             ["part-0.parquet"])
        lines = research.summary_from_files(self.out, [D1, D2])
        self.assertEqual(len(lines), 3)
        self.assertIn("beats T-bill %", lines[0])


if __name__ == "__main__":
    unittest.main()
