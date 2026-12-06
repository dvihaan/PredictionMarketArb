"""Tests for the pair explorer's own reads (infra/site/js/explore-data.js READS) in DuckDB-WASM:
tools/wasm/run_explorer.mjs runs them, as the research page does, over the parity store (tests/test_wasm_parity.py
build_store) with a few quick changes added for pair A, and the rows are checked against the tables and against Q2 run
by the laptop's DuckDB (research/library.py run).

    .venv/bin/python -m unittest tests.test_explorer_reads -v

Needs node and the packages of tools/wasm (`npm install` there; node_modules is not committed), and is skipped without
them, as test_wasm_parity is.
"""
import datetime
import json
import os
import subprocess
import sys
import tempfile
import unittest

import duckdb
import pyarrow.parquet as pq

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from analysis.data import open_data  # noqa: E402
from research import library  # noqa: E402
from tests.research_fixtures import Fixture, day_ms  # noqa: E402
from tests.test_queries_maker import trade  # noqa: E402
from tests.test_queries_quotes import H, MIN, SEC, at  # noqa: E402
from tests.test_wasm_parity import (ALIAS, D19, D22, D23, D24, FROM, INSTALLED, MISMATCH, NODE, TO,  # noqa: E402
                                    build_store)

RUN_EXPLORER = os.path.join(ROOT, "tools", "wasm", "run_explorer.mjs")
PAIR = "A"
TEN = 10 * H                                       # 10:00 on D22, where the quick changes are
BIDS = ("k_yes_bid", "k_no_bid", "p_yes_bid", "p_no_bid")
HOLE = dict(covered=False, suspect=None, k_age_ms=None, p_age_ms=None, tradable_pyes_kno=None,
            tradable_pno_kyes=None)
SUSPECT = dict(k_yes_bid=0.30, k_no_bid=0.30, p_yes_bid=0.70, p_no_bid=0.20, suspect=True)


def bids(k_yes, k_no, p_yes, p_no):
    return dict(zip(BIDS, (k_yes, k_no, p_yes, p_no)))


def quick(start_ms, dur_ms, **changes):
    """A pair_quotes row of A that starts `start_ms` after 10:00 on D22."""
    return at(D22, TEN + start_ms, dur_ms, pair_id=PAIR, **changes)


def add_quick_changes(store):
    """Adds to build_store's store: A's quick changes at 10:00 on D22 (several rows a minute, a suspect row, two holes
    in a row, minutes with no row, suspect rows split by a counted row and by a minute with no row), a row of B there, a
    row of A beside B's on the incomplete day D23, a rule note for A on its last day in the pairs file, and trades of A's
    and B's markets on both venues on D22; then writes the manifest again."""
    fx = Fixture(store)
    fx.add("pair_quotes", D22, [
        quick(0, 20 * SEC, **bids(0.40, 0.55, 0.41, 0.50), gap_pyes_kno_c=1.0, gap_pno_kyes_c=-2.0,
              size_pyes_kno=10.0, size_pno_kyes=20.0),
        quick(20 * SEC, 30 * SEC, **bids(0.42, 0.53, 0.41, 0.50), gap_pyes_kno_c=1.5, gap_pno_kyes_c=-1.0),
        quick(50 * SEC, 25 * SEC, **bids(0.43, 0.52, 0.44, 0.49), gap_pyes_kno_c=0.5, gap_pno_kyes_c=0.75),
        quick(75 * SEC, 30 * SEC, **dict(SUSPECT, k_yes_bid=0.10), gap_pyes_kno_c=40.0, gap_pno_kyes_c=40.0),
        quick(105 * SEC, 5 * SEC, **HOLE),
        quick(110 * SEC, 5 * SEC, **HOLE),
        quick(115 * SEC, 65 * SEC, **bids(0.45, 0.50, 0.46, 0.48), gap_pyes_kno_c=2.25, gap_pno_kyes_c=0.25),
        quick(300 * SEC, 10 * SEC, **SUSPECT, gap_pyes_kno_c=9.0),
        quick(310 * SEC, 10 * SEC, **bids(0.47, 0.49, 0.48, 0.47), gap_pyes_kno_c=3.0, gap_pno_kyes_c=1.0),
        quick(320 * SEC, 10 * SEC, **SUSPECT),
        quick(330 * SEC, 30 * SEC, **dict(SUSPECT, k_yes_bid=0.31)),
        quick(420 * SEC, 10 * SEC, **SUSPECT),
        at(D22, TEN, H, pair_id="B", gap_pyes_kno_c=50.0)])
    beside_b = os.path.join(store, "curated", "results", "pair_quotes", "date=" + D23, "part-0.parquet")
    fx.add("pair_quotes", D23, pq.ParquetFile(beside_b).read().to_pylist() + [
        at(D23, TEN, H, pair_id=PAIR, **bids(0.40, 0.55, 0.41, 0.50), gap_pyes_kno_c=7.0)])
    last_pairs = os.path.join(store, "curated", "results", "pairs", "date=" + D24, "part-0.parquet")
    fx.add("pairs", D24, [dict(p, rule_note="the latest note") if p["pair_id"] == PAIR else p
                          for p in pq.ParquetFile(last_pairs).read().to_pylist()])
    t = lambda offset: day_ms(D22) + TEN + offset                                                 # noqa: E731
    fx.add("trades", D22, [trade("KA", "buy_yes", 0.43, 3.0, "k1", ts_ms=t(30 * SEC)),
                           trade("KB", "buy_yes", 0.20, 1.0, "k2", ts_ms=t(31 * SEC))], venue="kalshi")
    fx.add("trades", D22, [trade("YA", "sell_yes", 0.45, 2.5, "p1", ts_ms=t(40 * SEC)),
                           trade("YB", "buy_yes", 0.50, 1.0, "p2", ts_ms=t(41 * SEC))], venue="poly")
    fx.finish()


def explorer_reads(store, pair, from_date, to_date):
    """{read: {"columns", "rows"}} that run_explorer.mjs prints, every value as text; a read that failed fails the
    test."""
    done = subprocess.run([NODE, RUN_EXPLORER, store, pair, from_date, to_date], capture_output=True, text=True,
                          timeout=600)
    if done.returncode != 0:
        raise AssertionError("run_explorer.mjs failed: " + done.stderr.strip())
    out = json.loads(done.stdout)
    errors = {name: read["error"] for name, read in out.items() if "error" in read}
    if errors:
        raise AssertionError("reads that failed in DuckDB-WASM: %s" % errors)
    return out


def records(read):
    """The rows of a read as dicts by column."""
    return [dict(zip(read["columns"], row)) for row in read["rows"]]


def number(text):
    return None if text == "" else float(text)


def utc_text(ms, form):
    return datetime.datetime.fromtimestamp(ms / 1000, datetime.timezone.utc).strftime(form)


def minute_text(ms):
    return utc_text(ms, "%Y-%m-%d %H:%M")


def minutes(ts_ms, dur_ms):
    """The minutes (since the epoch) a row overlaps: from the one it starts in to the one of its last millisecond."""
    return range(ts_ms // MIN, (ts_ms + dur_ms - 1) // MIN + 1)


@unittest.skipUnless(NODE, "needs node")
@unittest.skipIf(ALIAS is not None and not INSTALLED,
                 "needs `npm install` in tools/wasm (the package versions.js names)")
class ExplorerReadsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if ALIAS is None:                                   # a configuration error: fail, do not skip
            raise AssertionError(MISMATCH)
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.store = build_store(os.path.join(tmp.name, "store"))
        add_quick_changes(cls.store)
        cls.out = explorer_reads(cls.store, PAIR, FROM, TO)
        cls.data = open_data(cls.store)
        cls.con = duckdb.connect()
        cls.addClassCleanup(cls.con.close)
        library.views(cls.con, cls.data, FROM, TO)
        cls.incomplete = {d for (d,) in cls.con.execute(
            "SELECT DISTINCT date FROM daily_quality WHERE NOT complete").fetchall()}
        columns, rows = library.run(library.load("q02_gap_by_minute"), {"pair": PAIR, "from": FROM, "to": TO},
                                    cls.data)
        cls.q2 = {row[0]: dict(zip(columns, row)) for row in rows}

    def table_rows(self, columns):
        """`columns` of A's pair_quotes rows from FROM to TO, in time order, from the laptop's DuckDB."""
        return self.con.execute("SELECT %s FROM pair_quotes WHERE pair_id = ? AND date BETWEEN ? AND ? "
                                "ORDER BY ts_ms" % columns, [PAIR, FROM, TO]).fetchall()

    def test_detail_rows_agree_with_q2(self):
        detail = records(self.out["rows"])
        # the read is every row of the pair in the range, in time order, and `count` counts them
        self.assertEqual([(int(r["ts_ms"]), int(r["dur_ms"])) for r in detail], self.table_rows("ts_ms, dur_ms"))
        self.assertEqual(self.out["count"]["rows"], [[str(len(detail))]])
        # per minute, the largest gap in each direction over the rows Q2 counts (covered, not suspect, not on an
        # incomplete day, with a length) is Q2's
        self.assertIn(D23, self.incomplete)                 # the store has a day for the rule to leave out
        top = {}
        for row in detail:
            ts, dur = int(row["ts_ms"]), int(row["dur_ms"])
            if (row["covered"] != "true" or row["suspect"] == "true" or dur <= 0
                    or utc_text(ts, "%Y-%m-%d") in self.incomplete):
                continue
            for m in minutes(ts, dur):
                best = top.setdefault(minute_text(m * MIN), [None, None])
                for i, column in enumerate(("gap_pyes_kno_c", "gap_pno_kyes_c")):
                    gap = number(row[column])
                    if gap is not None and (best[i] is None or gap > best[i]):
                        best[i] = gap
        self.assertEqual(sorted(top), sorted(self.q2))
        for minute, best in top.items():
            for i, column in enumerate(("max_gap_pyes_kno_c", "max_gap_pno_kyes_c")):
                theirs = self.q2[minute][column]
                if theirs is None:
                    self.assertIsNone(best[i], (minute, column))
                else:
                    self.assertAlmostEqual(best[i], float(theirs), places=2, msg=(minute, column))
        self.assertEqual(top[D22 + " 10:01"], [2.25, 0.75])     # the suspect row's 40 is left out, as in Q2

    def test_minute_prices_are_the_row_at_the_minute_end(self):
        # the row in effect at a minute's last recorded instant: of the rows Q2 counts, the one whose recorded time
        # reaches furthest into the minute
        expected = {}
        rows = self.table_rows("date, ts_ms, dur_ms, covered, suspect, " + ", ".join(BIDS))
        for date, ts, dur, covered, suspect, *prices in rows:
            if not covered or suspect or date in self.incomplete or dur <= 0:
                continue
            for m in minutes(ts, dur):
                reach = min(ts + dur, (m + 1) * MIN)
                key = minute_text(m * MIN)
                if key not in expected or reach > expected[key][0]:
                    expected[key] = (reach, prices)
        got = {r["minute_utc"]: [number(r[c]) for c in BIDS] for r in records(self.out["minutePrices"])}
        self.assertEqual(got, {key: prices for key, (_, prices) in expected.items()})
        self.assertEqual(sorted(got), sorted(self.q2))                 # the minutes Q2 shows
        self.assertEqual(got[D22 + " 10:00"], [0.43, 0.52, 0.44, 0.49])  # the minute's last row, not its first
        self.assertEqual(got[D22 + " 10:01"], [0.45, 0.50, 0.46, 0.48])  # past the suspect row and the holes
        self.assertEqual(got[D22 + " 10:05"], [0.47, 0.49, 0.48, 0.47])  # the counted row between suspect ones
        self.assertNotIn(D22 + " 10:03", got)                          # no row: no minute

    def test_trades_and_stretches_match_the_tables(self):
        # the trades of A's two markets (KA on Kalshi, YA on Polymarket in build_store's pairs file) in the range
        expected = self.con.execute(
            "SELECT venue, ts_ms, yes_price, size, taker FROM trades WHERE date BETWEEN ? AND ? "
            "AND ((venue = 'kalshi' AND market = 'KA') OR (venue = 'poly' AND market = 'YA'))",
            [FROM, TO]).fetchall()
        got = [(r["venue"], int(r["ts_ms"]), float(r["yes_price"]), float(r["size"]), r["taker"])
               for r in records(self.out["trades"])]
        self.assertEqual(sorted(got), sorted(expected))
        self.assertEqual(len(got), 8)                                  # 4 + 1 on Kalshi, 2 + 1 on Polymarket
        self.assertEqual([t for _, t, *_ in got], sorted(t for _, t, *_ in got))
        # the stretches: runs of hole rows (covered false) and of suspect rows, each row starting where the one
        # before it ended (a row with no length is skipped)
        stretches = []
        for ts, dur, covered, suspect in self.table_rows("ts_ms, dur_ms, covered, suspect"):
            kind = "hole" if not covered else "suspect" if suspect else None
            if dur <= 0 or kind is None:
                continue
            if stretches and stretches[-1][0] == kind and stretches[-1][2] == ts:
                stretches[-1][2] = ts + dur
            else:
                stretches.append([kind, ts, ts + dur])
        ten = day_ms(D22) + TEN
        self.assertIn(["hole", ten + 105 * SEC, ten + 115 * SEC], stretches)      # two hole rows, one stretch
        self.assertIn(["suspect", ten + 75 * SEC, ten + 105 * SEC], stretches)    # a suspect row, then a hole
        self.assertIn(["suspect", ten + 320 * SEC, ten + 360 * SEC], stretches)   # apart from 300-310: a counted row
        self.assertIn(["suspect", ten + 420 * SEC, ten + 430 * SEC], stretches)   # and from this: no row between
        got = [[r["kind"], int(r["start_ms"]), int(r["end_ms"])] for r in records(self.out["stretches"])]
        self.assertEqual(got, stretches)

    def test_pair_info_is_the_latest_row_and_the_days(self):
        self.assertEqual(records(self.out["pairInfo"]), [{
            "kalshi_question": "Will A?", "poly_question": "Will X?", "family": "fam", "rule_status": "read-close",
            "rule_note": "the latest note", "first_day": D19, "last_day": D24}])


if __name__ == "__main__":
    unittest.main()
