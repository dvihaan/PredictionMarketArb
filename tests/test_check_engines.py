"""Tests for research/check_engines.py: the DuckDB-vs-Athena comparison of the query library. Nothing here touches AWS:
the Athena client is a fake (FakeAthena runs the SQL it is given in DuckDB over the same fixture, so what it gets is
what a real run would send) and the stack outputs are given to main.

    .venv/bin/python -m unittest tests.test_check_engines -v
"""
import contextlib
import decimal
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

import duckdb

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from research import check_engines, library  # noqa: E402
from research.check_engines import AthenaError, athena_rows, busiest_pair, compare, main, normalize  # noqa: E402
from tests.research_fixtures import Fixture, day_ms, pair, quality, quote  # noqa: E402

DAY1, DAY2, DAY3 = "2026-11-19", "2026-11-20", "2026-11-21"

HEADER = """\
-- {title}
-- asks: A test.
-- why: A test.
-- row: one date
-- data: pair_quotes
-- caveats: none
-- engines: both
-- param from: date | From | default: last - 6
-- param to: date | To | default: last
-- param pair: pair | Pair | default: {pair_default}
-- param min_gap_c: number(0, 100) | Minimum gap (c) | default: 0
"""

# the gap is NULL on rows without one; "several" is a boolean
Q98 = HEADER.format(title="Q98. Rows per day", pair_default="all") + """
SELECT q.date AS date, count(*) AS n, CAST(round(avg(q.gap_pyes_kno_c), 2) AS DECIMAL(18, 2)) AS avg_gap,
       count(*) > 1 AS several
FROM pair_quotes q
WHERE q.date BETWEEN {{from}} AND {{to}}
  AND ({{pair}} = 'all' OR q.pair_id = {{pair}})
  AND coalesce(q.gap_pyes_kno_c, 0) >= {{min_gap_c}}
GROUP BY q.date
ORDER BY q.date
"""

# a pair is required
Q97 = HEADER.format(title="Q97. One pair", pair_default="") + """
SELECT q.pair_id AS pair_id, count(*) AS n
FROM pair_quotes q
WHERE q.date BETWEEN {{from}} AND {{to}} AND q.pair_id = {{pair}} AND coalesce(q.gap_pyes_kno_c, 0) >= {{min_gap_c}}
GROUP BY q.pair_id
ORDER BY q.pair_id
"""

# no pair filter and no min_gap_c
Q96 = """\
-- Q96. Days
-- asks: A test.
-- why: A test.
-- row: one date
-- data: daily_quality
-- caveats: none
-- engines: both
-- param from: date | From | default: last - 6
-- param to: date | To | default: last

SELECT d.date AS date, count(*) AS venues
FROM daily_quality d
WHERE d.date BETWEEN {{from}} AND {{to}}
GROUP BY d.date
ORDER BY d.date
"""

OUTPUTS = {"AthenaWorkGroupName": "wg-secret-name", "GlueDatabaseName": "db-secret-name",
           "DataBucketName": "bucket-secret-name"}
SECRETS = tuple(OUTPUTS.values())


def make_fixture(root):
    """pair_quotes: pair A has 1, 2 and 1 rows on the three days, pair B 1 row on the second; a gap on most rows (the
    average gap per day is 1.50, 1.50 and 3.00)."""
    fx = Fixture(root)
    fx.add("pair_quotes", DAY1, [quote(pair_id="A", gap_pyes_kno_c=1.5)])
    fx.add("pair_quotes", DAY2, [quote(pair_id="A", gap_pyes_kno_c=2.0), quote(pair_id="A"),
                                 quote(pair_id="B", ts_ms=day_ms(DAY2) + 5, gap_pyes_kno_c=1.0)])
    fx.add("pair_quotes", DAY3, [quote(pair_id="A", gap_pyes_kno_c=3.0)])
    for day in (DAY1, DAY2, DAY3):
        fx.add("daily_quality", day, [quality(venue="kalshi"), quality(venue="poly")])
    fx.add("pairs", DAY2, [pair(pair_id="A", family="oscars"), pair(pair_id="B", family="emmys")])
    fx.finish()
    return fx


def as_text(v):
    """How Athena writes a value in a result page (independent of check_engines.normalize); None has no text."""
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def change_cell(row, column, text):
    def mutate(columns, rows):
        rows[row][column] = text
    return mutate


class FakeAthena:
    """The part of boto3's Athena client the check uses. A query runs in DuckDB over the fixture; its results come in
    pages of `page_size` rows, the header on the first page only. `mutate(columns, rows)` may change what Athena
    answers, `fail` is a reason that makes every query FAILED."""

    def __init__(self, data, page_size=2, mutate=None, fail=None, scanned=5_000_000):
        self.con = duckdb.connect()
        library.views(self.con, data, *library.data_dates(data))
        self.page_size, self.mutate, self.fail, self.scanned = page_size, mutate, fail, scanned
        self.started = []                      # (sql, database, workgroup) of each start_query_execution
        self.stopped = []                      # ids given to stop_query_execution
        self.results = {}
        self.polls = {}

    def close(self):
        self.con.close()

    def start_query_execution(self, QueryString, QueryExecutionContext, WorkGroup):
        self.started.append((QueryString, QueryExecutionContext["Database"], WorkGroup))
        qid = "id-%d" % len(self.started)
        if not self.fail:
            cursor = self.con.execute(QueryString)
            columns = [d[0] for d in cursor.description]
            rows = [[as_text(v) for v in row] for row in cursor.fetchall()]
            if self.mutate:
                self.mutate(columns, rows)
            self.results[qid] = (columns, rows)
        return {"QueryExecutionId": qid}

    def stop_query_execution(self, QueryExecutionId):
        self.stopped.append(QueryExecutionId)

    def get_query_execution(self, QueryExecutionId):
        polls = self.polls[QueryExecutionId] = self.polls.get(QueryExecutionId, 0) + 1
        if polls == 1:
            return {"QueryExecution": {"Status": {"State": "QUEUED"}}}
        if self.fail:
            return {"QueryExecution": {"Status": {"State": "FAILED", "StateChangeReason": self.fail}}}
        return {"QueryExecution": {"Status": {"State": "SUCCEEDED"},
                                   "Statistics": {"DataScannedInBytes": self.scanned}}}

    def get_query_results(self, QueryExecutionId, NextToken=None, MaxResults=1000):
        columns, rows = self.results[QueryExecutionId]
        start = int(NextToken or 0)
        page = [{"Data": [{"VarCharValue": c} for c in columns]}] if start == 0 else []
        for row in rows[start:start + self.page_size]:
            page.append({"Data": [{} if v is None else {"VarCharValue": v} for v in row]})
        out = {"ResultSet": {"Rows": page}}
        if start + self.page_size < len(rows):
            out["NextToken"] = str(start + self.page_size)
        return out


class NormalizeCompareTest(unittest.TestCase):
    def test_normalize(self):
        for value, text in [(None, ""), (True, "true"), (False, "false"), (decimal.Decimal("1.50"), "1.50"),
                            (57, "57"), ("2026-11-20", "2026-11-20"), (0.1, "0.1"), (1e-05, "1e-05"), (0, "0")]:
            with self.subTest(value=value):
                self.assertEqual(normalize(value), text)

    def test_normalize_and_compare(self):
        duck = [("2026-11-20", 3, decimal.Decimal("1.50"), True, None)]
        athena = [["2026-11-20", "3", "1.50", "true", ""]]
        self.assertEqual(compare(duck, athena), [])
        self.assertEqual(compare([], []), [])

    def test_one_differing_cell(self):
        duck = [("a", 1), ("b", decimal.Decimal("2.00")), ("c", 3)]
        athena = [["a", "1"], ["b", "2.01"], ["c", "3"]]
        self.assertEqual(compare(duck, athena), [(1, ("b", "2.00"), ("b", "2.01"))])

    def test_decimal_scale_matters(self):
        self.assertEqual(len(compare([(decimal.Decimal("1.5"),)], [["1.50"]])), 1)

    def test_an_extra_athena_row(self):
        self.assertEqual(compare([("a", 1)], [["a", "1"], ["b", "2"]]), [(1, (), ("b", "2"))])

    def test_an_extra_duckdb_row(self):
        self.assertEqual(compare([("a", 1), ("b", None)], [["a", "1"]]), [(1, ("b", ""), ())])

    def test_rows_in_a_different_order_differ(self):
        self.assertEqual([d[0] for d in compare([("a",), ("b",)], [["b"], ["a"]])], [0, 1])


def result_page(rows, header=None, token=None):
    page = {"ResultSet": {"Rows": ([{"Data": [{"VarCharValue": c} for c in header]}] if header else [])
                          + [{"Data": [{"VarCharValue": v} if v is not None else {} for v in row]} for row in rows]}}
    if token:
        page["NextToken"] = token
    return page


class ScriptedClient:
    """A client whose answers are given up front; calls are recorded."""

    def __init__(self, states, pages, scanned=1234, stop_error=None):
        self.states, self.pages, self.scanned, self.stop_error = list(states), list(pages), scanned, stop_error
        self.calls = []

    def start_query_execution(self, **kwargs):
        self.calls.append(("start", kwargs))
        return {"QueryExecutionId": "qid-1"}

    def get_query_execution(self, QueryExecutionId):
        self.calls.append(("poll", QueryExecutionId))
        state = self.states.pop(0)
        status = {"State": state[0]}
        if len(state) > 1:
            status["StateChangeReason"] = state[1]
        return {"QueryExecution": {"Status": status, "Statistics": {"DataScannedInBytes": self.scanned}}}

    def get_query_results(self, **kwargs):
        self.calls.append(("results", kwargs))
        return self.pages.pop(0)

    def stop_query_execution(self, QueryExecutionId):
        self.calls.append(("stop", QueryExecutionId))
        if self.stop_error:
            raise self.stop_error


class FakeClock:
    """A clock that only moves when its sleep is called."""

    def __init__(self):
        self.now = 0.0

    def sleep(self, seconds):
        self.now += seconds

    def __call__(self):
        return self.now


class AthenaRowsTest(unittest.TestCase):
    def test_athena_rows_pages(self):
        client = ScriptedClient(
            [("QUEUED",), ("RUNNING",), ("SUCCEEDED",)],
            [result_page([["a", "1"], ["b", None]], header=["name", "n"], token="t1"),
             result_page([["c", "3"]])])
        sleeps = []
        columns, rows, scanned = athena_rows(client, "SELECT 1", "db", "wg", poll_s=0.5, sleep=sleeps.append)
        self.assertEqual(columns, ["name", "n"])
        self.assertEqual(rows, [["a", "1"], ["b", ""], ["c", "3"]])        # a NULL has no text: ""
        self.assertEqual(scanned, 1234)
        self.assertEqual(sleeps, [0.5, 0.5])
        self.assertEqual(client.calls[0], ("start", {"QueryString": "SELECT 1",
                                                     "QueryExecutionContext": {"Database": "db"},
                                                     "WorkGroup": "wg"}))
        results = [kw for name, kw in client.calls if name == "results"]
        self.assertEqual(len(results), 2)
        self.assertNotIn("NextToken", results[0])
        self.assertEqual(results[1]["NextToken"], "t1")
        self.assertTrue(all(kw["QueryExecutionId"] == "qid-1" for kw in results))
        self.assertFalse(any(name == "stop" for name, _ in client.calls))          # a finished query is not stopped

    def test_no_rows_is_just_the_header(self):
        client = ScriptedClient([("SUCCEEDED",)], [result_page([], header=["name", "n"])])
        self.assertEqual(athena_rows(client, "SELECT 1", "db", "wg", sleep=lambda s: None),
                         (["name", "n"], [], 1234))

    def test_athena_failure(self):
        for state in ("FAILED", "CANCELLED"):
            with self.subTest(state):
                reason = "SYNTAX_ERROR: line 2:3: Column 'x' cannot be resolved"
                client = ScriptedClient([("RUNNING",), (state, reason)], [])
                with self.assertRaises(AthenaError) as ctx:
                    athena_rows(client, "SELECT x", "db", "wg", sleep=lambda s: None)
                self.assertIn("Column 'x' cannot be resolved", str(ctx.exception))
                self.assertIn(state, str(ctx.exception))
                self.assertIn("qid-1", str(ctx.exception))
                self.assertFalse(any(name == "results" for name, _ in client.calls))
                self.assertFalse(any(name == "stop" for name, _ in client.calls))

    def test_failure_without_a_reason(self):
        client = ScriptedClient([("FAILED",)], [])
        with self.assertRaises(AthenaError) as ctx:
            athena_rows(client, "SELECT x", "db", "wg", sleep=lambda s: None)
        self.assertIn("FAILED", str(ctx.exception))


    def test_a_query_that_never_finishes_is_stopped(self):
        client = ScriptedClient([("RUNNING",)] * 100, [])
        clock = FakeClock()
        with self.assertRaises(AthenaError) as ctx:
            athena_rows(client, "SELECT 1", "db", "wg", poll_s=1.0, sleep=clock.sleep, max_wait_s=5, clock=clock)
        self.assertIn("qid-1", str(ctx.exception))
        self.assertIn("5 s", str(ctx.exception))
        self.assertEqual([call for call in client.calls if call[0] == "stop"], [("stop", "qid-1")])
        self.assertEqual(clock.now, 5.0)                           # it waited the maximum, not longer
        self.assertEqual(len([call for call in client.calls if call[0] == "poll"]), 6)

    def test_a_query_that_finishes_within_the_wait_is_not_stopped(self):
        client = ScriptedClient([("RUNNING",)] * 3 + [("SUCCEEDED",)], [result_page([["1"]], header=["n"])])
        clock = FakeClock()
        self.assertEqual(athena_rows(client, "SELECT 1", "db", "wg", poll_s=1.0, sleep=clock.sleep, max_wait_s=5,
                                     clock=clock)[:2], (["n"], [["1"]]))
        self.assertFalse(any(name == "stop" for name, _ in client.calls))

    def test_an_interrupted_wait_stops_the_query_and_goes_on_interrupting(self):
        client = ScriptedClient([("RUNNING",)] * 3, [])

        def interrupted(seconds):
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            athena_rows(client, "SELECT 1", "db", "wg", sleep=interrupted)
        self.assertEqual([call for call in client.calls if call[0] == "stop"], [("stop", "qid-1")])

    def test_a_stop_that_fails_does_not_hide_the_timeout(self):
        client = ScriptedClient([("RUNNING",)] * 100, [], stop_error=RuntimeError("AccessDenied"))
        clock = FakeClock()
        with self.assertRaises(AthenaError) as ctx:
            athena_rows(client, "SELECT 1", "db", "wg", sleep=clock.sleep, max_wait_s=2, clock=clock)
        self.assertIn("did not finish", str(ctx.exception))
        self.assertEqual(len([call for call in client.calls if call[0] == "stop"]), 1)

    def test_the_default_maximum_wait_is_ten_minutes(self):
        client = ScriptedClient([("RUNNING",)] * 1000, [])
        clock = FakeClock()
        with self.assertRaises(AthenaError):
            athena_rows(client, "SELECT 1", "db", "wg", poll_s=1.0, sleep=clock.sleep, clock=clock)
        self.assertEqual(clock.now, 600.0)


class BusiestPairTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = make_fixture(os.path.join(self.tmp.name, "store")).data()
        self.con = duckdb.connect()
        self.addCleanup(self.con.close)

    def view(self, fx, first, last):
        library.views(self.con, fx.data(), first, last, tables=("pair_quotes",))

    def small_fixture(self, name, quotes_by_day):
        fx = Fixture(os.path.join(self.tmp.name, name))
        for day, pairs in quotes_by_day.items():
            fx.add("pair_quotes", day, [quote(pair_id=p) for p in pairs])
            fx.add("daily_quality", day, [quality()])
        fx.finish()
        return fx

    def test_most_rows_in_range(self):
        library.views(self.con, self.data, DAY1, DAY3, tables=("pair_quotes",))
        self.assertEqual(busiest_pair(self.con, DAY1, DAY3), "A")           # A 4 rows, B 1
        self.assertEqual(busiest_pair(self.con, DAY2, DAY2), "A")           # A 2 rows, B 1

    def test_range_is_respected(self):
        self.view(self.small_fixture("r", {DAY1: ["A", "A"], DAY2: ["B"]}), DAY1, DAY2)
        self.assertEqual(busiest_pair(self.con, DAY1, DAY2), "A")
        self.assertEqual(busiest_pair(self.con, DAY2, DAY2), "B")

    def test_a_tie_takes_the_lower_id(self):
        self.view(self.small_fixture("t", {DAY1: ["Z", "M"]}), DAY1, DAY1)
        self.assertEqual(busiest_pair(self.con, DAY1, DAY1), "M")

    def test_no_rows_is_an_error(self):
        library.views(self.con, self.data, DAY1, DAY1, tables=("pair_quotes",))      # the view holds DAY1 only
        with self.assertRaises(ValueError) as ctx:
            busiest_pair(self.con, DAY2, DAY3)
        self.assertIn("pair_quotes", str(ctx.exception))


class MainTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fx = make_fixture(os.path.join(self.tmp.name, "store"))
        self.data = self.fx.data()
        self.folder = os.path.join(self.tmp.name, "queries")
        os.mkdir(self.folder)
        self.write("q98_rows.sql", Q98)

    def write(self, name, text):
        with open(os.path.join(self.folder, name), "w", encoding="utf-8") as f:
            f.write(text)

    def athena(self, **kwargs):
        fake = FakeAthena(self.data, **kwargs)
        self.addCleanup(fake.close)
        return fake

    def check(self, *argv, athena=None, outputs=OUTPUTS, data=True, sleep=lambda s: None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(argv), athena=athena, data=self.data if data is True else data, folder=self.folder,
                        outputs=outputs, sleep=sleep)
        return code, out.getvalue(), err.getvalue()

    def assertNoSecrets(self, *texts):
        for text in texts:
            for secret in SECRETS:
                self.assertNotIn(secret, text)

    def test_main_with_fakes(self):
        fake = self.athena()
        code, out, err = self.check("--from", DAY1, "--to", DAY3, athena=fake)
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("q98_rows  OK  3 rows", out)
        self.assertNotIn("DIFF", out)
        self.assertNotIn("empty", out)
        self.assertNoSecrets(out, err)
        self.assertEqual(len(fake.started), 1)
        sql, database, workgroup = fake.started[0]
        self.assertEqual((database, workgroup), ("db-secret-name", "wg-secret-name"))
        self.assertIn("q.date BETWEEN '2026-11-19' AND '2026-11-21'", sql)       # from and to overridden
        self.assertIn("'all' = 'all'", sql)                                      # the other defaults
        self.assertIn("coalesce(q.gap_pyes_kno_c, 0) >= 0", sql)
        # the SQL Athena got is the body DuckDB ran
        self.assertEqual(sql, library.filled(library.load("q98", self.folder),
                                             {"from": DAY1, "to": DAY3}, self.data)[0])

    def test_a_changed_cell_is_a_difference(self):
        code, out, err = self.check("--from", DAY1, "--to", DAY3, athena=self.athena(mutate=change_cell(1, 2, "2.30")))
        self.assertEqual((code, err), (1, ""), out)
        self.assertIn("q98_rows  DIFF 1 of 3 rows", out)
        self.assertNotIn("OK", out)
        shown = [line for line in out.splitlines() if line.lstrip().startswith("row ")]
        self.assertEqual(len(shown), 1)
        self.assertIn("row 2 ", shown[0])                        # 1-based, as in a table of the rows
        self.assertIn("2026-11-20", shown[0])                    # the row's first cell, to find it by
        self.assertIn("avg_gap", shown[0])                       # the column is named
        self.assertIn("duckdb 1.50", shown[0])
        self.assertIn("athena 2.30", shown[0])
        self.assertNoSecrets(out, err)

    def test_the_first_three_differences_are_shown(self):
        def every_count_differs(columns, rows):
            for row in rows:
                row[1] = "99"

        fake = self.athena(mutate=every_count_differs)
        code, out, _ = self.check("--from", DAY1, "--to", DAY3, athena=fake)
        self.assertEqual(code, 1)
        self.assertIn("DIFF 3 of 3 rows", out)
        self.assertEqual(len([line for line in out.splitlines() if line.lstrip().startswith("row ")]), 3)
        # with more differences than three the first three are shown and the count is the whole count
        fx = Fixture(os.path.join(self.tmp.name, "wide"))
        days = ["2026-11-%02d" % d for d in range(10, 17)]
        for day in days:
            fx.add("pair_quotes", day, [quote(pair_id="A", gap_pyes_kno_c=1.0)])
            fx.add("daily_quality", day, [quality()])
        fx.finish()
        self.data = fx.data()
        code, out, _ = self.check("--from", days[0], "--to", days[-1], athena=self.athena(mutate=every_count_differs))
        self.assertEqual(code, 1)
        self.assertIn("DIFF 7 of 7 rows", out)
        shown = [line for line in out.splitlines() if line.lstrip().startswith("row ")]
        self.assertEqual([line.split()[1] for line in shown], ["1", "2", "3"])

    def test_an_extra_athena_row_is_a_difference(self):
        def extra_row(columns, rows):
            rows.append(["2026-11-22", "9", "1.00", "true"])

        code, out, _ = self.check("--from", DAY1, "--to", DAY3, athena=self.athena(mutate=extra_row))
        self.assertEqual(code, 1)
        self.assertIn("q98_rows  DIFF 1 of 4 rows", out)
        self.assertIn("row 4", out)
        self.assertIn("duckdb missing", out)

    def test_a_missing_athena_row_is_a_difference(self):
        code, out, _ = self.check("--from", DAY1, "--to", DAY3, athena=self.athena(mutate=lambda c, rows: rows.pop()))
        self.assertEqual(code, 1)
        self.assertIn("q98_rows  DIFF 1 of 3 rows", out)
        self.assertIn("athena missing", out)

    def test_columns_with_different_names_are_a_difference(self):
        def rename(columns, rows):
            columns[1] = "count"

        code, out, _ = self.check("--from", DAY1, "--to", DAY3, athena=self.athena(mutate=rename))
        self.assertEqual(code, 1)
        self.assertIn("q98_rows  DIFF columns differ", out)
        self.assertIn("duckdb: date, n, avg_gap, several", out)
        self.assertIn("athena: date, count, avg_gap, several", out)

    def test_column_names_compare_without_case(self):
        def upper(columns, rows):
            columns[0] = "DATE"

        self.assertEqual(self.check("--from", DAY1, "--to", DAY3, athena=self.athena(mutate=upper))[0], 0)

    def test_totals(self):
        self.write("q96_days.sql", Q96)
        code, out, _ = self.check("--from", DAY1, "--to", DAY3, athena=self.athena(scanned=5_000_000))
        self.assertEqual(code, 0, out)
        self.assertIn("q96_days  OK  3 rows  5.0 MB", out)
        self.assertIn("q98_rows  OK  3 rows  5.0 MB", out)
        self.assertIn("2 of 2 queries match", out)
        self.assertIn("scanned 10.0 MB", out)                      # 2 queries x 5 MB
        self.assertIn("about $0.000050 at $5/TB, before Athena's 10 MB minimum per query", out)   # 10 MB: $0.00005

    def test_an_empty_result_in_both_engines_is_marked(self):
        self.write("q96_days.sql", Q96)
        code, out, _ = self.check("--from", DAY1, "--to", DAY3, "--set", "min_gap_c=100", athena=self.athena())
        self.assertEqual(code, 0, out)                              # still a match
        self.assertIn("q98_rows  OK  0 rows (empty in both)  5.0 MB", out)
        self.assertIn("q96_days  OK  3 rows  5.0 MB", out)
        self.assertIn("2 of 2 queries match", out)

    def test_cost_is_five_dollars_per_terabyte(self):
        self.assertAlmostEqual(check_engines.cost_usd(10 ** 12), 5.0)
        self.assertAlmostEqual(check_engines.cost_usd(0), 0.0)

    def test_every_query_runs_in_id_order_and_only_selects(self):
        self.write("q97_one.sql", Q97)
        self.write("q96_days.sql", Q96)
        code, out, _ = self.check("--from", DAY1, "--to", DAY3, athena=self.athena())
        self.assertEqual(code, 0, out)
        self.assertEqual([line.split()[0] for line in out.splitlines() if "  OK  " in line],
                         ["q96_days", "q97_one", "q98_rows"])
        fake = self.athena()
        code, out, _ = self.check("--from", DAY1, "--to", DAY3, "--only", "q98,q96", athena=fake)
        self.assertEqual(code, 0, out)
        self.assertEqual([line.split()[0] for line in out.splitlines() if "  OK  " in line], ["q98_rows", "q96_days"])
        self.assertEqual(len(fake.started), 2)

    def test_a_required_pair_is_the_busiest(self):
        self.write("q97_one.sql", Q97)
        fake = self.athena()
        code, out, err = self.check("--from", DAY1, "--to", DAY3, "--only", "q97", athena=fake)
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("q97_one  OK  1 row ", out)
        self.assertIn("q.pair_id = 'A'", fake.started[0][0])

    def test_the_busiest_pair_follows_the_range(self):
        fx = Fixture(os.path.join(self.tmp.name, "shift"))
        fx.add("pair_quotes", DAY1, [quote(pair_id="A"), quote(pair_id="A"), quote(pair_id="B")])
        fx.add("pair_quotes", DAY2, [quote(pair_id="B"), quote(pair_id="B")])
        for day in (DAY1, DAY2):
            fx.add("daily_quality", day, [quality()])
        fx.add("pairs", DAY1, [pair(pair_id="A"), pair(pair_id="B")])
        fx.finish()
        self.data = fx.data()
        self.write("q97_one.sql", Q97)
        for first, last, expected in [(DAY1, DAY1, "A"), (DAY1, DAY2, "B"), (DAY2, DAY2, "B")]:
            with self.subTest(first=first, last=last):
                fake = self.athena()
                code, out, _ = self.check("--from", first, "--to", last, "--only", "q97", athena=fake)
                self.assertEqual(code, 0, out)
                self.assertIn("q.pair_id = '%s'" % expected, fake.started[0][0])

    def test_no_busiest_pair_fails_only_the_queries_that_need_one(self):
        self.write("q97_one.sql", Q97)
        self.write("q96_days.sql", Q96)
        fx = Fixture(os.path.join(self.tmp.name, "nopairs"))            # pair_quotes on DAY1 only
        fx.add("pair_quotes", DAY1, [quote(pair_id="A")])
        for day in (DAY1, DAY2):
            fx.add("daily_quality", day, [quality()])
        fx.finish()
        self.data = fx.data()
        fake = self.athena()
        code, out, _ = self.check("--from", DAY2, "--to", DAY2, "--only", "q96,q97", athena=fake)
        self.assertEqual(code, 1)
        self.assertIn("q96_days  OK  1 row ", out)
        self.assertRegex(out, r"q97_one  ERROR .*pair_quotes")
        self.assertEqual(len(fake.started), 1)                          # q97 never reached Athena

    def test_set_applies_to_queries_that_have_the_param(self):
        self.write("q96_days.sql", Q96)
        fake = self.athena()
        code, out, err = self.check("--from", DAY1, "--to", DAY3, "--set", "pair=B", "--set", "min_gap_c=0.5",
                                    athena=fake)
        self.assertEqual((code, err), (0, ""), out)
        sent = {"q98" if "pair_quotes" in sql else "q96": sql for sql, _, _ in fake.started}
        self.assertEqual(len(sent), 2)
        self.assertIn("('B' = 'all' OR q.pair_id = 'B')", sent["q98"])
        self.assertIn(">= 0.5", sent["q98"])
        self.assertNotIn("'B'", sent["q96"])                             # q96 has no such param: ignored
        self.assertIn("q98_rows  OK  1 row ", out)                       # only pair B's day
        self.assertIn("q96_days  OK  3 rows", out)

    def test_set_comes_on_top_of_from_and_to(self):
        fake = self.athena()
        code, out, _ = self.check("--from", DAY1, "--to", DAY3, "--set", "from=" + DAY2, athena=fake)
        self.assertEqual(code, 0, out)
        self.assertIn("q.date BETWEEN '2026-11-20' AND '2026-11-21'", fake.started[0][0])

    def test_set_overrides_the_busiest_pair(self):
        self.write("q97_one.sql", Q97)
        fake = self.athena()
        code, out, _ = self.check("--from", DAY1, "--to", DAY3, "--only", "q97", "--set", "pair=B", athena=fake)
        self.assertEqual(code, 0, out)
        self.assertIn("q.pair_id = 'B'", fake.started[0][0])

    def test_set_with_a_name_no_selected_query_has_is_an_error(self):
        self.write("q96_days.sql", Q96)
        fake = self.athena()
        code, out, err = self.check("--from", DAY1, "--to", DAY3, "--set", "n_s=1.5", athena=fake)
        self.assertEqual(code, 2)
        self.assertIn("n_s", err)
        self.assertEqual(fake.started, [])
        # a name that only another (unselected) query has counts as unknown too
        code, out, err = self.check("--from", DAY1, "--to", DAY3, "--only", "q96", "--set", "pair=B", athena=fake)
        self.assertEqual(code, 2)
        self.assertIn("pair", err)

    def test_set_needs_name_equals_value(self):
        for bad in ("pair", "=B"):
            with self.subTest(bad):
                with contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit) as ctx:
                        self.check("--from", DAY1, "--to", DAY3, "--set", bad, athena=self.athena())
                self.assertEqual(ctx.exception.code, 2)

    def test_a_value_that_cannot_be_filled_fails_only_that_query(self):
        self.write("q96_days.sql", Q96)
        fake = self.athena()
        code, out, _ = self.check("--from", DAY1, "--to", DAY3, "--set", "min_gap_c=500", athena=fake)
        self.assertEqual(code, 1)
        self.assertRegex(out, r"q98_rows  ERROR .*Minimum gap")
        self.assertIn("q96_days  OK  3 rows", out)                       # the others still run
        self.assertIn("1 of 2 queries match", out)
        self.assertEqual(len(fake.started), 1)

    def test_athena_failure_is_reported_without_secrets(self):
        self.write("q96_days.sql", Q96)
        reason = ("TABLE_NOT_FOUND: Table 'db-secret-name.pair_quotes' at s3://bucket-secret-name/curated/x; "
                  "123456789012")
        code, out, err = self.check("--from", DAY1, "--to", DAY3, athena=self.athena(fail=reason))
        self.assertEqual(code, 1)
        self.assertRegex(out, r"q96_days  ERROR .*TABLE_NOT_FOUND")
        self.assertRegex(out, r"q98_rows  ERROR ")                       # the check goes on to the next query
        self.assertNoSecrets(out, err)
        self.assertNotIn("123456789012", out + err)

    def test_a_secret_across_the_cut_of_a_long_error_is_still_scrubbed(self):
        # "AthenaError: Athena query id-1 FAILED: " is 39 characters, so the secret starts at 289 and the 300-character
        # cut falls inside it
        for secret in ("bucket-secret-name", "db-secret-name", "123456789012", "s3://bucket-secret-name/x/y"):
            with self.subTest(secret):
                reason = "x" * 250 + secret + " and more text after it, long enough to be cut " + "y" * 100
                code, out, err = self.check("--from", DAY1, "--to", DAY3, athena=self.athena(fail=reason))
                self.assertEqual(code, 1)
                line = out.splitlines()[0]
                self.assertTrue(line.startswith("q98_rows  ERROR  AthenaError: "), line)
                self.assertIn("***", line)
                self.assertLessEqual(len(line), len("q98_rows  ERROR  ") + 300)
                for leftover in ("bucket-s", "db-secr", "12345678", "s3://b"):
                    self.assertNotIn(leftover, out + err)

    def test_interrupt_stops_the_athena_query(self):
        def interrupted(seconds):
            raise KeyboardInterrupt

        fake = self.athena()
        code, out, err = self.check("--from", DAY1, "--to", DAY3, athena=fake, sleep=interrupted)
        self.assertEqual(code, 130)
        self.assertEqual(fake.stopped, ["id-1"])
        self.assertIn("interrupted", err)

    def test_duckdb_error_is_reported_and_athena_not_asked(self):
        self.write("q95_bad.sql", Q96.replace("daily_quality d", "no_such_table d").replace("Q96", "Q95"))
        fake = self.athena()
        code, out, _ = self.check("--from", DAY1, "--to", DAY3, "--only", "q95", athena=fake)
        self.assertEqual(code, 1)
        self.assertRegex(out, r"q95_bad  ERROR .*no_such_table")
        self.assertEqual(fake.started, [])

    def test_unknown_query_id(self):
        code, out, err = self.check("--from", DAY1, "--to", DAY3, "--only", "q42", athena=self.athena())
        self.assertEqual(code, 2)
        self.assertIn("q42", err)

    def test_from_after_to(self):
        code, out, err = self.check("--from", DAY3, "--to", DAY1, athena=self.athena())
        self.assertEqual(code, 2)
        self.assertIn("after", err)

    def test_dates_are_required(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                self.check(athena=self.athena())
        self.assertEqual(ctx.exception.code, 2)

    def test_a_stack_without_the_outputs_is_an_error(self):
        code, out, err = self.check("--from", DAY1, "--to", DAY3, athena=self.athena(),
                                    outputs={"GlueDatabaseName": "db-secret-name"})
        self.assertEqual(code, 2)
        self.assertIn("AthenaWorkGroupName", err)
        self.assertNoSecrets(out, err)

    def test_the_source_comes_from_the_stack_when_not_given(self):
        # no data object and no --source: the source is s3://<DataBucketName>, never printed
        with mock.patch.object(check_engines, "open_data", return_value=self.data) as opened:
            code, out, err = self.check("--from", DAY1, "--to", DAY3, "--region", "eu-west-1", athena=self.athena(),
                                        data=None)
        self.assertEqual(code, 0, out)
        self.assertEqual(opened.call_args.args[0], "s3://bucket-secret-name")
        self.assertEqual(opened.call_args.args[-1], "eu-west-1")
        self.assertNoSecrets(out, err)

    def test_an_explicit_source_wins_and_needs_no_bucket_output(self):
        with mock.patch.object(check_engines, "open_data", return_value=self.data) as opened:
            code, out, _ = self.check("--from", DAY1, "--to", DAY3, "--source", self.fx.root, athena=self.athena(),
                                      data=None, outputs={"AthenaWorkGroupName": "w", "GlueDatabaseName": "d"})
        self.assertEqual(code, 0, out)
        self.assertEqual(opened.call_args.args[0], self.fx.root)

    def test_a_missing_bucket_output_is_an_error_only_when_it_is_needed(self):
        outputs = {"AthenaWorkGroupName": "w", "GlueDatabaseName": "d"}
        with mock.patch.object(check_engines, "open_data", return_value=self.data):
            code, out, err = self.check("--from", DAY1, "--to", DAY3, athena=self.athena(), data=None, outputs=outputs)
        self.assertEqual(code, 2)
        self.assertIn("DataBucketName", err)

    def test_a_failure_to_open_the_data_does_not_print_the_source(self):
        failure = OSError("cannot read s3://bucket-secret-name/x")
        with mock.patch.object(check_engines, "open_data", side_effect=failure):
            code, out, err = self.check("--from", DAY1, "--to", DAY3, athena=self.athena(), data=None)
        self.assertEqual(code, 2)
        self.assertIn("error", err)
        self.assertNoSecrets(out, err)

    def open_fails(self, source, message, env=None):
        """main with --source and an open_data that raises OSError(message): (code, stdout, stderr)."""
        with mock.patch.object(check_engines, "open_data", side_effect=OSError(message)):
            with mock.patch.dict(os.environ, env or {}):
                return self.check("--from", DAY1, "--to", DAY3, "--source", source, athena=self.athena(), data=None,
                                  outputs={k: v for k, v in OUTPUTS.items() if k != "DataBucketName"})

    def test_the_source_its_host_and_the_password_are_scrubbed_from_errors(self):
        web, bucket = "https://d111secret.cloudfront.example/store", "s3://my-secret-bucket"
        for source, message, leaked, env in [
            (web, "GET https://d111secret.cloudfront.example/store/curated/manifest.json failed", "d111secret", None),
            (web, "name resolution failed for d111secret.cloudfront.example", "d111secret", None),
            (web, "401 Unauthorized, password was hunter2-secret", "hunter2-secret",
             {"PMA_PASSWORD": "hunter2-secret"}),
            (bucket, "no files in /home/x/.cache/pma/my-secret-bucket/curated", "my-secret-bucket", None),
            (bucket + "/prefix", "cannot list s3://my-secret-bucket/prefix", "my-secret-bucket", None),
        ]:
            with self.subTest(source=source, message=message):
                code, out, err = self.open_fails(source, message, env)
                self.assertEqual(code, 2)
                self.assertIn("error: OSError", err)
                self.assertNotIn(leaked, out + err)

    def test_a_local_source_is_not_scrubbed(self):
        # a relative path like data/raw-local has no host: "data" stays readable in later errors
        code, out, err = self.open_fails("data/raw-local", "no data in data/raw-local/curated")
        self.assertEqual(code, 2)
        self.assertIn("no data in data/raw-local/curated", err)

    def test_the_password_is_scrubbed_when_the_data_is_given_too(self):
        athena = self.athena(fail="rejected hunter2-secret")
        with mock.patch.dict(os.environ, {"PMA_PASSWORD": "hunter2-secret"}):
            code, out, err = self.check("--from", DAY1, "--to", DAY3, athena=athena)
        self.assertEqual(code, 1)
        self.assertIn("q98_rows  ERROR", out)
        self.assertNotIn("hunter2-secret", out + err)

    def test_stack_outputs_are_read_through_cloudformation(self):
        fake_cf = mock.Mock()
        fake_cf.describe_stacks.return_value = {"Stacks": [{"Outputs": [
            {"OutputKey": "GlueDatabaseName", "OutputValue": "d"},
            {"OutputKey": "AthenaWorkGroupName", "OutputValue": "w"}]}]}
        fake_boto3 = mock.Mock()
        fake_boto3.client.return_value = fake_cf
        with mock.patch.dict(sys.modules, {"boto3": fake_boto3}):
            self.assertEqual(check_engines.stack_outputs("us-east-2", "some-stack"),
                             {"GlueDatabaseName": "d", "AthenaWorkGroupName": "w"})
        fake_boto3.client.assert_called_once_with("cloudformation", region_name="us-east-2")
        fake_cf.describe_stacks.assert_called_once_with(StackName="some-stack")


class ScrubTest(unittest.TestCase):
    def test_scrub(self):
        text = "Table 'db-x.t' in s3://bkt-y/a/b failed for account 123456789012 (wg-z); 1234567 stays"
        out = check_engines.scrub(text, ["db-x", "wg-z", "bkt-y"])
        for gone in ("db-x", "wg-z", "bkt-y", "123456789012", "a/b"):
            self.assertNotIn(gone, out)
        self.assertIn("1234567 stays", out)

    def test_scrub_ignores_empty_values(self):
        self.assertEqual(check_engines.scrub("abc", ["", None]), "abc")


if __name__ == "__main__":
    unittest.main()
