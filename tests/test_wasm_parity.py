"""Tests for the DuckDB-WASM parity check (research/wasm_parity.py, tools/wasm/run_queries.mjs): the page's numbers must
equal the laptop's, so every library query is run in DuckDB-WASM (the Node build) and in the laptop's DuckDB and the
rows are compared as text, the way research/check_engines.py compares DuckDB with Athena.

    .venv/bin/python -m unittest tests.test_wasm_parity -v

The real check needs node and the packages of tools/wasm (`npm install` there; node_modules is not committed) and is
skipped without them. The report tests run on fake engines and need neither.

`build_store(folder)` writes the store the check runs on: a local store of Parquet files in the published layout,
holding the hard shapes of the tests/test_queries_* files (ties, holes, suspect time, floating sums that only exact
decimals add the same way in both engines, an incomplete day) in enough rows for all 12 library queries to return rows.
"""
import contextlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
import unittest

import duckdb

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from analysis.data import open_data  # noqa: E402
from research import library, wasm_parity  # noqa: E402
from research.check_engines import normalize  # noqa: E402
from tests.research_fixtures import Fixture, day_ms, fill_baseline, pair, quality  # noqa: E402
from tests.test_queries_episodes import hard_shapes  # noqa: E402
from tests.test_queries_maker import exact_sum_fills, live, trade  # noqa: E402
from tests.test_queries_quotes import H, MIN, SEC, at, mid_row  # noqa: E402

D19, D20, D21, D22, D23, D24 = ("2026-11-%02d" % d for d in range(19, 25))
FROM, TO = D20, D24
NODE = shutil.which("node")


def chosen_version():
    """The DuckDB-WASM version infra/site/js/versions.js names."""
    with open(os.path.join(ROOT, "infra", "site", "js", "versions.js"), encoding="utf-8") as f:
        return re.search(r'^export const DUCKDB_WASM = "([^"]+)";$', f.read(), re.M).group(1)


def chosen_alias():
    """The alias in tools/wasm/package.json of that version; None unless exactly one candidate has it."""
    with open(os.path.join(ROOT, "tools", "wasm", "package.json"), encoding="utf-8") as f:
        found = [a for a, spec in json.load(f)["dependencies"].items()
                 if spec == "npm:@duckdb/duckdb-wasm@" + chosen_version()]
    return found[0] if len(found) == 1 else None


ALIAS = chosen_alias()
MISMATCH = ("infra/site/js/versions.js names DUCKDB_WASM %s, which is not exactly one candidate of "
            "tools/wasm/package.json: change one of the two so they agree" % chosen_version())
# the check needs that package's build, not just some node_modules
INSTALLED = ALIAS is not None and os.path.isdir(os.path.join(ROOT, "tools", "wasm", "node_modules", ALIAS, "dist"))


def started(date, offset_ms):
    return {"recv_ms": day_ms(date) + offset_ms, "venue": "recorder", "event": "started"}


def build_store(folder):
    """The parity store in `folder`, days 11-19 (outside the range checked) to 11-24, manifest written. Pair A is the
    busiest pair of the range (the one the checks pick for Q2), B has the moves of Q6, S and T only episodes."""
    fx = Fixture(folder)
    for day in (D19, D20, D21, D22, D23, D24):
        late = day == D23                      # an incomplete day: every default leaves it out
        fx.add("daily_quality", day, [
            quality(venue="kalshi", markets=47, book_rows=1000, suspect_rows=10, suspect_top_rows=5, disconnects=1,
                    hole_min=30.0, trades=200, complete=not late, incomplete_reason="refetch failed" if late else None),
            quality(venue="poly", markets=45, book_rows=2000, suspect_rows=100, suspect_top_rows=20, repairs=7,
                    disconnects=2, hole_min=90.0, trades=300, trades_untimed=60, complete=not late,
                    incomplete_reason="refetch failed" if late else None)])
        fx.add("pairs", day, [
            pair(pair_id="A", kalshi_question="Will A?", kalshi_ticker="KA", poly_yes_token="YA", family="fam"),
            pair(pair_id="B", kalshi_question="Will B?", kalshi_ticker="KB", poly_yes_token="YB", family="other",
                 rule_status="template-read", rule_note="the close is read from the template"),
            pair(pair_id="S"), pair(pair_id="T")])
    fx.add("coverage", D20, [started(D20, 1000), started(D20, 5_000_000)])
    for row in hard_shapes():                  # Q3, Q4: episodes of A, S and T under the day they start on
        fx.add("episodes", row["start_utc"][:10], [row])

    # Q1, Q2, Q5: six hours of A (a positive tradable hour, negative gaps, a hole, two positive hours that are not
    # tradable, a suspect hour), then stale quotes, then the quotes Q8 reads the spread from
    fx.add("pair_quotes", D19, [at(D19, 0, H, pair_id="A", gap_pyes_kno_c=9.0)])           # outside the range
    fx.add("pair_quotes", D20, [
        at(D20, 0, H, pair_id="A", gap_pyes_kno_c=1.5, size_pyes_kno=100.0, tradable_pyes_kno=True),
        at(D20, H, H, pair_id="A", gap_pyes_kno_c=-1.0, gap_pno_kyes_c=-2.0),
        at(D20, 2 * H, H, pair_id="A", covered=False),
        at(D20, 3 * H, 2 * H, pair_id="A", gap_pyes_kno_c=0.5, size_pyes_kno=10.0),
        at(D20, 5 * H, H, pair_id="A", suspect=True, gap_pyes_kno_c=5.0, size_pyes_kno=50.0),
        at(D20, 6 * H, 100 * SEC, pair_id="A", gap_pyes_kno_c=1.0, k_age_ms=50 * SEC, p_age_ms=5 * SEC),
        at(D20, 6 * H + 100 * SEC, 20 * SEC, pair_id="A", gap_pyes_kno_c=1.0, k_age_ms=0, p_age_ms=70 * SEC),
        at(D20, 7 * H, 30 * SEC, pair_id="A", gap_pyes_kno_c=1.0, size_pyes_kno=5.0),
        at(D20, 7 * H + 2 * MIN, 30 * SEC, pair_id="A", gap_pyes_kno_c=2.0, size_pyes_kno=7.0, changed_venue="kalshi",
           k_age_ms=0)])
    fx.add("pair_quotes", D21, [
        at(D21, 0, H, pair_id="A", k_yes_bid=0.40, k_no_bid=0.55, p_yes_bid=0.41, p_no_bid=0.50),
        at(D21, H, 3 * H, pair_id="A", k_yes_bid=0.40, k_no_bid=0.50, p_yes_bid=0.41, p_no_bid=0.52),
        at(D21, 4 * H, H, pair_id="A", k_yes_bid=0.40, k_no_bid=None)])
    # Q6: midpoints that start at 0.50 / 0.50 and move, the kind of rows where the engines meet equal times
    fx.add("pair_quotes", D20, [
        mid_row(0, 10 * SEC, 0.50, 0.50, pair_id="B"),
        mid_row(10 * SEC, 500, 0.52, 0.50, "kalshi", pair_id="B"),
        mid_row(10_500, 19_500, 0.52, 0.51, "poly", pair_id="B"),
        mid_row(30 * SEC, 10 * SEC, 0.525, 0.51, "kalshi", pair_id="B"),
        mid_row(40 * SEC, 5 * SEC, 0.525, 0.49, "poly", pair_id="B"),
        mid_row(45 * SEC, 155 * SEC, 0.50, 0.49, "kalshi", pair_id="B"),
        mid_row(200 * SEC, 20 * SEC, 0.52, 0.49, "kalshi", pair_id="B")])
    fx.add("pair_quotes", D23, [at(D23, 0, H, pair_id="B", gap_pyes_kno_c=3.0)])           # the incomplete day

    # Q7a, Q7b, Q7c: fills of A, and the exact-sum pairs T, N and D (their sums are the kind a double gets wrong)
    fx.add("maker_fills_live", D20, [
        live(fill_utc=D20 + " 10:00:00", size=10.0, price=0.42, quoted_edge_c=2.0, realized_edge_c=1.0, profit=0.10,
             capital=5.0, annualized_pct=10.0, markout_0s_c=0.5, markout_1s_c=-1.0, markout_10s_c=1.0),
        live(fill_utc=D20 + " 11:00:00", size=30.0, price=0.55, quoted_edge_c=1.0, realized_edge_c=2.0, profit=0.60,
             capital=15.0, annualized_pct=20.0, markout_0s_c=0.5, markout_1s_c=None, markout_10s_c=3.0,
             markout_60s_c=2.0, stale=True, uncertain=True)])
    fx.add("maker_fills_live", D20, exact_sum_fills(
        live, ("quoted_edge_c", "realized_edge_c", "markout_0s_c", "markout_1s_c", "markout_10s_c", "markout_60s_c")))
    fx.add("maker_fills_baseline", D20, [
        fill_baseline(pair_id="A", size=12.37, price=0.5, quoted_edge_c=1.5, realized_edge_c=1.0, profit=0.12,
                      capital=6.0, annualized_pct=9.0),
        fill_baseline(pair_id="A", model="through", size=0.4)])
    fx.add("maker_fills_baseline", D20, exact_sum_fills(
        lambda pair_id, **columns: fill_baseline(pair_id=pair_id, **columns), ("quoted_edge_c", "realized_edge_c")))

    # Q8: trades of A on both venues, with the sums of Q8's exact-sum test
    fx.add("trades", D19, [trade("KA", "buy_yes", 0.5, 1.0, "x")], venue="kalshi")
    fx.add("trades", D20, [trade("KA", "buy_yes", 0.40, 10.0, "t1"), trade("KA", "sell_yes", 0.60, 5.0, "t2"),
                           trade("KA", "buy_yes", 0.12, 17.319, "t3"), trade("KA", "sell_yes", 0.78, 18.576, "t4"),
                           trade("KB", "buy_yes", 0.25, 0.4, "t5")], venue="kalshi")
    fx.add("trades", D21, [trade("YA", "buy_yes", 0.30, 12.37, "t6"), trade("YA", "sell_yes", 0.30, 3.0, "t7")],
           venue="poly")
    fx.finish()
    return folder


@unittest.skipUnless(NODE, "needs node")
@unittest.skipIf(ALIAS is not None and not INSTALLED, "needs `npm install` in tools/wasm (the package versions.js names)")
class FixtureStoreTest(unittest.TestCase):
    def test_fixture_store_matches(self):
        self.assertIsNotNone(ALIAS, MISMATCH)           # a mismatch is a configuration error: fail, do not skip
        with tempfile.TemporaryDirectory() as tmp:
            store = build_store(os.path.join(tmp, "store"))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = wasm_parity.main(["--source", store, "--from", FROM, "--to", TO])
        lines = out.getvalue().splitlines()
        ids = [q.id for q in library.load_all()]
        self.assertEqual(len(ids), 12)
        for qid in ids:                                       # every query is there, and says something
            found = [line for line in lines if line.startswith(qid + "  ")]
            self.assertEqual(len(found), 1, (qid, out.getvalue()))
            self.assertRegex(found[0], r"^\S+  OK  [1-9][0-9]* rows?$", out.getvalue())
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn("12 of 12 queries match", lines)


class VersionTest(unittest.TestCase):
    def test_versions_js_names_one_candidate_of_package_json(self):
        with open(os.path.join(ROOT, "infra", "site", "js", "versions.js"), encoding="utf-8") as f:
            text = f.read()
        chosen = re.search(r'^export const DUCKDB_WASM = "([^"]+)";$', text, re.M).group(1)
        with open(os.path.join(ROOT, "tools", "wasm", "package.json"), encoding="utf-8") as f:
            candidates = json.load(f)["dependencies"]
        self.assertEqual(len([a for a, spec in candidates.items() if spec == "npm:@duckdb/duckdb-wasm@" + chosen]), 1,
                         MISMATCH)
        self.assertIn('export const SHEETJS = "0.20.3";', text)
        self.assertRegex(text, r"(?m)^export const CODEMIRROR = \{")


class ReportTest(unittest.TestCase):
    """The printed report and the exit code, on a fake DuckDB-WASM that answers with the laptop's own rows (changed)."""

    ONLY = "q09,q10"
    IDS = ["q09_data_quality", "q10_pairs"]

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.store = build_store(os.path.join(cls.tmp.name, "store"))
        cls.duck = {}
        data = open_data(cls.store)
        for qid in cls.ONLY.split(","):
            q = library.load(qid)
            columns, rows = library.run(q, {"from": FROM, "to": TO}, data)
            cls.duck[q.id] = {"columns": columns, "rows": [[normalize(v) for v in row] for row in rows]}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def check(self, change=None):
        """(exit code, printed lines) of the check on a fake engine whose answers are the laptop's after `change`."""
        wasm = json.loads(json.dumps(self.duck))
        if change:
            change(wasm)

        def fake(source, from_date, to_date, ids, alias):
            self.assertEqual((source, from_date, to_date, ids, alias), (self.store, FROM, TO, self.IDS, None))
            return wasm

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = wasm_parity.main(["--source", self.store, "--from", FROM, "--to", TO, "--only", self.ONLY],
                                    run_wasm=fake, versions=lambda alias: {"wasm": "9.9.9", "duckdb": "v9.9.9"})
        return code, out.getvalue().splitlines()

    def test_match(self):
        code, lines = self.check()
        self.assertEqual(code, 0)
        self.assertEqual(lines[0], "DuckDB-WASM 9.9.9 (DuckDB v9.9.9) against the laptop's DuckDB %s"
                         % duckdb.__version__)
        self.assertRegex(lines[1], r"^q09_data_quality  OK  [1-9][0-9]* rows?$")
        self.assertRegex(lines[2], r"^q10_pairs  OK  [1-9][0-9]* rows?$")
        self.assertEqual(lines[3:], ["2 of 2 queries match"])

    def test_a_different_cell_prints_the_row_and_both_values(self):
        was = self.duck["q09_data_quality"]
        self.assertGreaterEqual(len(was["rows"]), 5)

        def change(wasm):
            wasm["q09_data_quality"]["rows"][2][3] = "1.5"
            wasm["q09_data_quality"]["rows"][4][7] = ""
        code, lines = self.check(change)
        self.assertEqual(code, 1)
        self.assertEqual(lines[1], "q09_data_quality  DIFF 2 of %d rows" % len(was["rows"]))
        self.assertEqual(lines[2], "  row 3 (%s)  %s: duckdb %s, wasm 1.5" % (was["rows"][2][0], was["columns"][3],
                                                                             was["rows"][2][3]))
        self.assertEqual(lines[3], "  row 5 (%s)  %s: duckdb %s, wasm " % (was["rows"][4][0], was["columns"][7],
                                                                          was["rows"][4][7]))
        self.assertRegex(lines[4], r"^q10_pairs  OK")
        self.assertEqual(lines[-1], "1 of 2 queries match")

    def test_a_missing_row_and_different_columns(self):
        was = self.duck
        change = lambda wasm: (wasm["q09_data_quality"]["rows"].pop(),                      # noqa: E731
                               wasm["q10_pairs"]["columns"].__setitem__(0, "pair"))
        code, lines = self.check(change)
        self.assertEqual(code, 1)
        last = was["q09_data_quality"]["rows"][-1]
        self.assertEqual(lines[1:3], ["q09_data_quality  DIFF 1 of %d rows" % len(was["q09_data_quality"]["rows"]),
                                      "  row %d  wasm missing; duckdb (%s)" % (len(was["q09_data_quality"]["rows"]),
                                                                              ", ".join(last))])
        self.assertEqual(lines[3:6], ["q10_pairs  DIFF columns differ",
                                      "  duckdb: " + ", ".join(was["q10_pairs"]["columns"]),
                                      "  wasm: pair, " + ", ".join(was["q10_pairs"]["columns"][1:])])
        self.assertEqual(lines[-1], "0 of 2 queries match")

    def test_an_engine_that_fails_is_an_error_line(self):
        code, lines = self.check(lambda wasm: wasm.update(q10_pairs={"error": "Catalog Error: view pairs missing"}))
        self.assertEqual(code, 1)
        self.assertIn("q10_pairs  ERROR  wasm: Catalog Error: view pairs missing", lines)
        self.assertEqual(lines[-1], "1 of 2 queries match")


if __name__ == "__main__":
    unittest.main()
