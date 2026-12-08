"""Tests for research/library.py: the query-file header parser and the filling of {{blanks}}.

    .venv/bin/python -m unittest tests.test_library -v
"""
import contextlib
import io
import json
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

import duckdb

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from research import library, query  # noqa: E402
from research.library import (FillError, Param, data_dates, encoded_length, families, fill, lint, load,  # noqa: E402
                              load_all, pair_ids, parse, resolve_defaults, run, views)
from tests.research_fixtures import (Fixture, as_plain, day_ms, episode, fill_baseline, fill_live, pair,  # noqa: E402
                                     quality, quote)

SAMPLE = """\
-- Q9. Sample
-- asks: What is the gap?
-- why: The base rate.
-- row: one pair
-- data: pair_quotes, pairs
-- caveats: Best prices only,
--   so the size can be small.
-- engines: both
-- param from: date | From date | default: last - 6
-- param min_gap_c: number(0, 100) | Minimum gap (¢) | default: 0
-- param rule_status: choice(all, read-close, template-read) | Rule status | default: all
-- param to: date | To date | default: last
-- param pair: pair | Pair | default: all
-- param family: family | Family | default: all
-- param search: text | Name contains | default:

SELECT {{from}} AS d1, {{to}} AS d2, {{min_gap_c}} AS gap, {{rule_status}} AS status,
       {{pair}} AS pair_id, {{family}} AS fam, {{search}} AS term

"""

DATES = ("2026-11-20", "2026-11-30")
VALUES = {"from": "2026-11-24", "to": "2026-11-30", "min_gap_c": "1", "rule_status": "read-close",
          "pair": "A", "family": "oscars", "search": "O'Brien"}


def fill_sample(**changes):
    values = dict(VALUES)
    for name, value in changes.items():
        if value is None:
            values.pop(name, None)
        else:
            values[name] = value
    return fill(parse(SAMPLE), values, DATES, pairs={"A", "B"}, families={"oscars"})


class ParseFillTest(unittest.TestCase):
    def test_parses_header(self):
        q = parse(SAMPLE, "/some/folder/q09_sample.sql")
        self.assertEqual(q.id, "q09_sample")
        self.assertEqual(q.path, "/some/folder/q09_sample.sql")
        self.assertEqual(q.title, "Q9. Sample")
        self.assertEqual(q.meta, {
            "asks": "What is the gap?", "why": "The base rate.", "row": "one pair",
            "data": "pair_quotes, pairs", "caveats": "Best prices only, so the size can be small.",
            "engines": "both"})
        self.assertEqual([p.name for p in q.params],
                         ["from", "min_gap_c", "rule_status", "to", "pair", "family", "search"])
        self.assertEqual([p.kind for p in q.params],
                         ["date", "number", "choice", "date", "pair", "family", "text"])
        self.assertEqual(q.params[0], Param("from", "date", "From date", "last - 6"))
        self.assertEqual(q.params[1].label, "Minimum gap (¢)")
        self.assertEqual((q.params[1].lo, q.params[1].hi), (0, 100))
        self.assertEqual(q.params[1].default, "0")
        self.assertEqual(q.params[2].choices, ("all", "read-close", "template-read"))
        self.assertEqual(q.params[6].default, "")
        self.assertTrue(q.body.startswith("SELECT {{from}}"))
        self.assertTrue(q.body.endswith("AS term"))

    def test_id_is_empty_without_a_path(self):
        self.assertEqual(parse(SAMPLE).id, "")

    def test_body_keeps_inner_comments_and_blank_lines(self):
        q = parse("-- Q1. T\n\n\nSELECT 1\n\n-- step two\nFROM t\n\n")
        self.assertEqual(q.body, "SELECT 1\n\n-- step two\nFROM t")

    def test_windows_line_endings(self):
        q = parse(SAMPLE.replace("\n", "\r\n"))
        self.assertEqual(q.title, "Q9. Sample")
        self.assertEqual(q.meta["caveats"], "Best prices only, so the size can be small.")
        self.assertFalse("\r" in q.body)

    def test_rejects_malformed_headers(self):
        for label, text in [
            ("no title", "SELECT 1"),
            ("title without an id", "-- Sample\nSELECT 1"),
            ("unknown key", "-- Q1. T\n-- colour: red\nSELECT 1"),
            ("one-space continuation", "-- Q1. T\n-- asks: a\n-- b\nSELECT 1"),
            ("continuation of nothing", "-- Q1. T\n--  b\nSELECT 1"),
            ("continuation of a param", "-- Q1. T\n-- param a: text | A | default: x\n--  b\nSELECT 1"),
            ("unknown type", "-- Q1. T\n-- param a: colour | A | default: x\nSELECT 1"),
            ("missing default", "-- Q1. T\n-- param a: text | A\nSELECT 1"),
            ("bad number range", "-- Q1. T\n-- param a: number(1) | A | default: 1\nSELECT 1"),
            ("empty choice", "-- Q1. T\n-- param a: choice() | A | default: x\nSELECT 1"),
            ("bare dashes", "-- Q1. T\n--\nSELECT 1"),
            ("dashes and spaces only", "-- Q1. T\n--   \nSELECT 1"),
            ("bare dashes after a key", "-- Q1. T\n-- asks: a\n--\nSELECT 1"),
        ]:
            with self.subTest(label):
                with self.assertRaises(ValueError):
                    parse(text)

    def test_rejects_a_param_declared_twice(self):
        text = ("-- Q1. T\n-- param a: text | A | default: x\n-- param b: text | B | default: y\n"
                "-- param a: number(0, 1) | A again | default: 0\nSELECT {{a}}")
        with self.assertRaises(ValueError) as ctx:
            parse(text)
        self.assertIn("param a", str(ctx.exception))

    def test_defaults(self):
        d = resolve_defaults(parse(SAMPLE), "2026-11-30")
        self.assertEqual(d["from"], "2026-11-24")
        self.assertEqual(d["to"], "2026-11-30")
        self.assertEqual((d["min_gap_c"], d["rule_status"], d["pair"], d["family"]), ("0", "all", "all", "all"))
        self.assertEqual(d["search"], "")

    def test_defaults_clamp_to_the_first_day(self):
        q = parse(SAMPLE)
        self.assertEqual(resolve_defaults(q, "2026-11-30")["from"], "2026-11-24")
        self.assertEqual(resolve_defaults(q, "2026-11-30", None)["from"], "2026-11-24")
        d = resolve_defaults(q, "2026-11-30", "2026-11-28")
        self.assertEqual((d["from"], d["to"]), ("2026-11-28", "2026-11-30"))
        d = resolve_defaults(q, "2026-11-30", "2026-11-24")          # a first day equal to the default
        self.assertEqual(d["from"], "2026-11-24")
        d = resolve_defaults(q, "2026-11-30", "2026-11-01")          # a first day before it changes nothing
        self.assertEqual((d["from"], d["to"]), ("2026-11-24", "2026-11-30"))
        self.assertEqual(d["min_gap_c"], "0")

    def test_fill_clamps_default_dates_but_not_given_ones(self):
        dates = ("2026-11-28", "2026-11-30")
        out = fill(parse(SAMPLE), {"search": "x"}, dates, families={"oscars"})
        self.assertTrue(out.startswith("SELECT '2026-11-28' AS d1, '2026-11-30' AS d2"))
        with self.assertRaises(FillError) as ctx:
            fill(parse(SAMPLE), {"search": "x", "from": "2026-11-27"}, dates)
        self.assertIn("From date", str(ctx.exception))

    def test_default_subtracts_calendar_days_across_months(self):
        q = parse("-- Q1. T\n-- param from: date | From | default: last - 40\nSELECT {{from}}")
        self.assertEqual(resolve_defaults(q, "2026-12-02"), {"from": "2026-10-23"})

    def test_fill_renders_each_type(self):
        self.assertEqual(
            fill_sample(),
            "SELECT '2026-11-24' AS d1, '2026-11-30' AS d2, 1 AS gap, 'read-close' AS status,\n"
            "       'A' AS pair_id, 'oscars' AS fam, 'O''Brien' AS term")
        self.assertIn("0.5 AS gap", fill_sample(min_gap_c="0.5"))
        self.assertIn("1 AS gap", fill_sample(min_gap_c="1.0"))
        self.assertIn("2.5 AS gap", fill_sample(min_gap_c="2.50"))
        self.assertIn("0.5 AS gap", fill_sample(min_gap_c=0.5))
        self.assertIn("1 AS gap", fill_sample(min_gap_c=1))
        self.assertIn("100 AS gap", fill_sample(min_gap_c="100"))
        self.assertIn("'all' AS pair_id", fill_sample(pair="all"))
        self.assertIn("'all' AS fam", fill_sample(family="all"))

    def test_fill_uses_defaults_for_absent_values(self):
        out = fill_sample(**{"from": None, "to": None, "min_gap_c": None, "rule_status": None,
                             "pair": None, "family": None})
        self.assertEqual(
            out,
            "SELECT '2026-11-24' AS d1, '2026-11-30' AS d2, 0 AS gap, 'all' AS status,\n"
            "       'all' AS pair_id, 'all' AS fam, 'O''Brien' AS term")

    def test_empty_text_default_fills_as_an_empty_string(self):
        q = parse("-- Q1. T\n-- param search: text | Search | default:\nSELECT {{search}}")
        self.assertEqual(fill(q, {}, DATES), "SELECT ''")
        self.assertEqual(fill(q, {"search": "x"}, DATES), "SELECT 'x'")
        self.assertEqual(resolve_defaults(q, "2026-11-30"), {"search": ""})

    def test_empty_default_of_any_other_type_is_required(self):
        for kind, label in [("date", "Day"), ("number(0, 10)", "Count"), ("choice(a, b)", "Letter"),
                            ("pair", "Which pair"), ("family", "Which family")]:
            with self.subTest(kind):
                q = parse("-- Q1. T\n-- param x: %s | %s | default:\nSELECT {{x}}" % (kind, label))
                with self.assertRaises(FillError) as ctx:
                    fill(q, {}, DATES)
                self.assertIn(label, str(ctx.exception))

    def test_fill_replaces_every_occurrence_once(self):
        q = parse("-- Q1. T\n-- param a: text | A | default: x\n-- param b: text | B | default: y\n"
                  "SELECT {{a}}, {{a}}, {{b}}")
        self.assertEqual(fill(q, {"a": "{{b}}"}, DATES), "SELECT '{{b}}', '{{b}}', 'y'")

    def test_fill_errors(self):
        cases = [
            ("From date", {"from": "2026-13-01"}),
            ("From date", {"from": "2026-11-5"}),
            ("From date", {"from": "2026-02-30"}),
            ("From date", {"from": "2026-11-19"}),
            ("To date", {"to": "2026-12-01"}),
            ("From date", {"from": "2026-11-29", "to": "2026-11-28"}),
            ("Minimum gap (¢)", {"min_gap_c": "101"}),
            ("Minimum gap (¢)", {"min_gap_c": "-1"}),
            ("Minimum gap (¢)", {"min_gap_c": "abc"}),
            ("Minimum gap (¢)", {"min_gap_c": ""}),
            ("Rule status", {"rule_status": "maybe"}),
            ("Pair", {"pair": "NOPE"}),
            ("Family", {"family": "NOPE"}),
            ("Name contains", {"search": "a;b"}),
            ("zzz", {"zzz": "1"}),
        ]
        for label, changes in cases:
            with self.subTest(label=label, changes=changes):
                with self.assertRaises(FillError) as ctx:
                    fill_sample(**changes)
                self.assertIn(label, str(ctx.exception))

    def test_pair_not_in_the_given_set(self):
        with self.assertRaises(FillError) as ctx:
            fill(parse(SAMPLE), VALUES, DATES, pairs={"B"}, families={"oscars"})
        self.assertIn("Pair", str(ctx.exception))

    def test_blank_without_a_param_fails(self):
        q = parse("-- Q1. T\nSELECT {{nope}}")
        with self.assertRaises(FillError) as ctx:
            fill(q, {}, DATES)
        self.assertIn("nope", str(ctx.exception))

    def test_shared_fill_cases(self):
        with open(os.path.join(ROOT, "research", "fill_cases.json"), encoding="utf-8") as f:
            cases = json.load(f)
        self.assertGreaterEqual(len(cases), 8)
        for i, case in enumerate(cases):
            with self.subTest(case.get("name", i)):
                q = parse(case["query"])
                args = (q, case["values"], tuple(case["dates"]), set(case.get("pairs", [])),
                        set(case.get("families", [])))
                if "error" in case:
                    with self.assertRaises(FillError) as ctx:
                        fill(*args)
                    self.assertIn(case["error"], str(ctx.exception))
                else:
                    self.assertEqual(fill(*args), case["expected"])


class LoadTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for stem, title in [("q02_second", "Q2. Second"), ("q01_first", "Q1. First"), ("q07a_one", "Q7a. One"),
                            ("q07b_two", "Q7b. Two"), ("q03_x", "Q3. X"), ("q03_y", "Q3. Y")]:
            with open(os.path.join(self.tmp.name, stem + ".sql"), "w", encoding="utf-8") as f:
                f.write("-- %s\nSELECT 1\n" % title)
        with open(os.path.join(self.tmp.name, "notes.txt"), "w", encoding="utf-8") as f:
            f.write("not a query")

    def test_queries_dir(self):
        self.assertEqual(library.QUERIES_DIR, os.path.join(ROOT, "research", "queries"))

    def test_load_by_stem_or_prefix(self):
        for qid, stem in [("q01", "q01_first"), ("q01_first", "q01_first"), ("q07a", "q07a_one"),
                          ("q07b", "q07b_two"), ("q07b_two", "q07b_two")]:
            with self.subTest(qid):
                q = load(qid, self.tmp.name)
                self.assertEqual(q.id, stem)
                self.assertEqual(q.path, os.path.join(self.tmp.name, stem + ".sql"))
        self.assertEqual(load("q01", self.tmp.name).title, "Q1. First")

    def test_load_without_a_match_or_with_two(self):
        for qid in ["q99", "q07", "q0", "q01_"]:
            with self.subTest(qid):
                with self.assertRaises(FileNotFoundError):
                    load(qid, self.tmp.name)
        with self.assertRaises(ValueError):
            load("q03", self.tmp.name)

    def test_load_all_is_sorted_by_id(self):
        self.assertEqual([q.id for q in load_all(self.tmp.name)],
                         ["q01_first", "q02_second", "q03_x", "q03_y", "q07a_one", "q07b_two"])


PAGE_KEYS = "-- short: Sample count\n-- group: Quotes\n-- tests: none\n"

Q99 = """\
-- Q99. Sample count
-- asks: How many quote rows per day?
-- why: A test.
-- row: one date
-- data: pair_quotes
-- caveats: none
-- engines: both
""" + PAGE_KEYS + """\
-- param from: date | From | default: last - 6
-- param to: date | To | default: last
-- param pair: pair | Pair | default: all

SELECT q.date AS date, count(*) AS n
FROM pair_quotes q
WHERE q.date BETWEEN {{from}} AND {{to}}
  AND ({{pair}} = 'all' OR q.pair_id = {{pair}})
GROUP BY q.date
ORDER BY q.date
"""

DAY1, DAY2, DAY3 = "2026-11-19", "2026-11-20", "2026-11-21"
ONLY_DAY2 = {"from": DAY2, "to": DAY2}


def make_fixture(root):
    """pair_quotes on three days (1, 2 and 1 rows), the small tables on all three, books/trades/coverage on two."""
    fx = Fixture(root)
    fx.add("pair_quotes", DAY1, [quote(pair_id="A")])
    fx.add("pair_quotes", DAY2, [quote(pair_id="A"), quote(pair_id="B", ts_ms=day_ms(DAY2) + 5)])
    fx.add("pair_quotes", DAY3, [quote(pair_id="A")])
    for day in (DAY1, DAY2, DAY3):
        fx.add("episodes", day, [episode(pair_id="A", start_utc=day + " 01:00:00")])
        fx.add("daily_quality", day, [quality(venue="kalshi"), quality(venue="poly")])
    fx.add("pairs", DAY1, [pair(pair_id="B", family="emmys")])
    fx.add("pairs", DAY2, [pair(pair_id="A", family="oscars"), pair(pair_id="B", family="emmys")])
    for day in (DAY2, DAY3):
        fx.add("books", day, [{"ts_ms": day_ms(day), "market": "K"}], venue="kalshi")
        fx.add("books", day, [{"ts_ms": day_ms(day), "market": "Y"}], venue="poly")
    fx.add("trades", DAY2, [{"trade_id": "t1", "market": "K", "ts_ms": day_ms(DAY2)}], venue="kalshi")
    fx.add("coverage", DAY2, [{"recv_ms": day_ms(DAY2), "venue": "recorder", "event": "started"}])
    fx.finish()
    return fx


class FixtureTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_day_ms_and_as_plain(self):
        self.assertEqual(day_ms("2026-11-18"), 1_794_960_000_000)
        self.assertEqual(day_ms("2026-11-19") - day_ms("2026-11-18"), 86_400_000)
        import decimal
        self.assertEqual(as_plain([(decimal.Decimal("1.50"), 3, "x", None, True)]), [(1.5, 3, "x", None, True)])

    def test_builder_defaults(self):
        q = quote()
        self.assertTrue(q["covered"])
        self.assertFalse(q["suspect"])
        self.assertIsNone(q["changed_venue"])
        self.assertEqual((q["k_age_ms"], q["p_age_ms"]), (1000, 1000))
        self.assertTrue(all(q[c] is None for c in ("k_yes_bid", "p_no_size", "gap_pyes_kno_c", "size_pno_kyes")))
        self.assertEqual(quote(gap_pyes_kno_c=2.0)["gap_pyes_kno_c"], 2.0)
        self.assertEqual(len(quote()), 24)
        for build in (episode, fill_live, fill_baseline, pair, quality):
            with self.subTest(build=build):
                self.assertIsInstance(build(), dict)

    def test_unknown_column_is_an_error(self):
        with self.assertRaises(TypeError) as ctx:
            quote(gap_pyes_kno=1.0)
        self.assertIn("gap_pyes_kno", str(ctx.exception))

    def test_adding_twice_keeps_both(self):
        fx = Fixture(self.tmp.name)
        fx.add("pair_quotes", DAY2, [quote(pair_id="A")])
        fx.add("pair_quotes", DAY2, [quote(pair_id="B")])
        fx.add("daily_quality", DAY2, [quality()])
        fx.finish()
        data = fx.data()
        self.assertEqual(data.con.execute("SELECT count(*) FROM results_pair_quotes").fetchall(), [(2,)])
        with open(os.path.join(self.tmp.name, "curated", "manifest.json"), encoding="utf-8") as f:
            self.assertEqual(sorted(json.load(f)["tables"]), ["ref", "results/daily_quality", "results/pair_quotes"])

    def test_layout_is_checked(self):
        fx = Fixture(self.tmp.name)
        for table, venue in [("books", None), ("pair_quotes", "kalshi"), ("coverage", "kalshi"), ("nope", None)]:
            with self.subTest(table=table, venue=venue):
                with self.assertRaises(ValueError):
                    fx.add(table, DAY2, [], venue=venue)


class ViewsLintTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fx = make_fixture(os.path.join(self.tmp.name, "store"))
        self.data = self.fx.data()
        self.con = duckdb.connect()
        self.addCleanup(self.con.close)
        self.folder = os.path.join(self.tmp.name, "queries")
        os.mkdir(self.folder)
        self.write_query("q99_sample.sql", Q99)

    def write_query(self, name, text):
        with open(os.path.join(self.folder, name), "w", encoding="utf-8") as f:
            f.write(text)

    def rows(self, sql):
        return self.con.execute(sql).fetchall()

    def test_table_lists(self):
        self.assertEqual(library.SMALL_TABLES,
                         ("pairs", "daily_quality", "episodes", "maker_fills_baseline", "maker_fills_live"))
        self.assertEqual(library.LARGE_TABLES, ("pair_quotes", "trades", "coverage", "books"))

    def test_views_by_range(self):
        views(self.con, self.data, DAY2, DAY2)
        self.assertEqual(self.rows("SELECT DISTINCT date FROM pair_quotes"), [(DAY2,)])
        self.assertEqual(self.rows("SELECT count(DISTINCT date) FROM episodes"), [(3,)])
        self.assertEqual(self.rows("SELECT count(DISTINCT date) FROM daily_quality"), [(3,)])
        self.assertEqual(self.rows("SELECT typeof(date) FROM pair_quotes LIMIT 1"), [("VARCHAR",)])
        self.assertEqual(self.rows("SELECT typeof(date) FROM episodes LIMIT 1"), [("VARCHAR",)])
        self.assertEqual(self.rows("SELECT typeof(ts_ms), typeof(covered), typeof(gap_pyes_kno_c) "
                                   "FROM pair_quotes LIMIT 1"), [("BIGINT", "BOOLEAN", "DOUBLE")])

    def test_views_are_rebuilt_for_a_new_range(self):
        views(self.con, self.data, DAY1, DAY3)
        self.assertEqual(self.rows("SELECT count(*) FROM pair_quotes"), [(4,)])
        views(self.con, self.data, DAY3, DAY3)
        self.assertEqual(self.rows("SELECT count(*) FROM pair_quotes"), [(1,)])

    def test_partitioned_tables(self):
        views(self.con, self.data, DAY2, DAY2)
        self.assertEqual(self.rows("SELECT date, venue, typeof(venue) FROM books ORDER BY venue"),
                         [(DAY2, "kalshi", "VARCHAR"), (DAY2, "poly", "VARCHAR")])
        self.assertEqual(self.rows("SELECT date, venue, trade_id FROM trades"), [(DAY2, "kalshi", "t1")])
        # coverage has no venue folder: its venue is a column of the file
        self.assertEqual(self.rows("SELECT date, venue, event FROM coverage"), [(DAY2, "recorder", "started")])
        views(self.con, self.data, DAY3, DAY3)
        self.assertEqual(self.rows("SELECT date, venue FROM books ORDER BY venue"),
                         [(DAY3, "kalshi"), (DAY3, "poly")])
        self.assertEqual(self.rows("SELECT count(*) FROM trades"), [(0,)])

    def test_empty_range_view(self):
        views(self.con, self.data, "2026-11-25", "2026-11-25")
        self.assertEqual(self.rows("SELECT count(*) FROM pair_quotes"), [(0,)])
        columns = [r[0] for r in self.con.execute("DESCRIBE pair_quotes").fetchall()]
        self.assertIn("gap_pyes_kno_c", columns)
        self.assertIn("date", columns)
        self.assertEqual(self.rows("SELECT count(*) FROM books"), [(0,)])
        self.assertLessEqual({"market", "yes_bids", "venue", "date"},
                             {r[0] for r in self.con.execute("DESCRIBE books").fetchall()})

    def test_a_table_with_no_files_has_no_view(self):
        views(self.con, self.data, DAY2, DAY2)
        for table in ("maker_fills_live", "maker_fills_baseline"):
            with self.subTest(table):
                with self.assertRaises(duckdb.CatalogException):
                    self.con.execute("SELECT * FROM %s" % table)

    def test_dates_pairs_and_families(self):
        self.assertEqual(data_dates(self.data), (DAY1, DAY3))
        views(self.con, self.data, DAY2, DAY2)
        self.assertEqual(pair_ids(self.con), {"A", "B"})
        self.assertEqual(families(self.con), {"oscars", "emmys"})

    def test_data_dates_without_results(self):
        empty = Fixture(os.path.join(self.tmp.name, "empty"))
        empty.add("pair_quotes", DAY2, [quote()])
        empty.finish()
        with self.assertRaises(ValueError):
            data_dates(empty.data())

    def test_pairs_and_families_without_a_pairs_table(self):
        self.assertEqual((pair_ids(self.con), families(self.con)), (set(), set()))

    def test_run_sample_query(self):
        q = load("q99", self.folder)
        self.assertEqual(run(q, ONLY_DAY2, self.data), (["date", "n"], [(DAY2, 2)]))
        self.assertEqual(run(q, {**ONLY_DAY2, "pair": "A"}, self.data), (["date", "n"], [(DAY2, 1)]))

    def test_run_defaults_clamp_to_the_first_day(self):
        q = load("q99", self.folder)
        self.assertEqual(run(q, {}, self.data)[1], [(DAY1, 1), (DAY2, 2), (DAY3, 1)])
        self.assertEqual(run(q, {"from": DAY2}, self.data)[1], [(DAY2, 2), (DAY3, 1)])

    def test_run_checks_the_values(self):
        q = load("q99", self.folder)
        for changes in ({"from": "2026-11-18"}, {"to": "2026-11-22"}, {"pair": "ZZ"}, {"nope": "1"}):
            with self.subTest(changes):
                with self.assertRaises(FillError):
                    run(q, changes, self.data)

    def test_run_uses_the_given_connection_and_leaves_it_open(self):
        q = load("q99", self.folder)
        self.assertEqual(run(q, ONLY_DAY2, self.data, self.con)[1], [(DAY2, 2)])
        self.assertEqual(self.rows("SELECT count(*) FROM pair_quotes"), [(2,)])

    def test_run_views_only_the_large_tables_the_sql_names(self):
        q = load("q99", self.folder)
        run(q, ONLY_DAY2, self.data, self.con)
        self.assertEqual(self.rows("SELECT count(*) FROM pair_quotes"), [(2,)])
        self.assertEqual(self.rows("SELECT count(*) FROM episodes"), [(3,)])           # small tables: always
        for table in ("books", "trades", "coverage"):
            with self.subTest(table):
                with self.assertRaises(duckdb.CatalogException):
                    self.con.execute("SELECT * FROM %s" % table)
        books = Q99.replace("Q99.", "Q97.").replace("FROM pair_quotes q", "FROM books q")
        self.write_query("q97_books.sql", books.replace("q.pair_id = {{pair}}", "q.market = {{pair}}"))
        self.assertEqual(run(load("q97", self.folder), ONLY_DAY2, self.data, self.con)[1], [(DAY2, 2)])

    def test_run_without_a_pairs_table(self):
        fx = Fixture(os.path.join(self.tmp.name, "nopairs"))
        fx.add("pair_quotes", DAY2, [quote(pair_id="A")])
        fx.add("daily_quality", DAY2, [quality()])
        fx.finish()
        self.assertEqual(run(load("q99", self.folder), {}, fx.data())[1], [(DAY2, 1)])

    def test_lint_clean_sample(self):
        self.assertEqual(lint(parse(Q99)), [])

    def lint_variant(self, old="", new="", header=None):
        text = Q99
        if old:
            self.assertIn(old, Q99)
            text = Q99.replace(old, new)
        if header:
            text = text.replace("\nSELECT q.date", header + "\nSELECT q.date", 1)
        return lint(parse(text))

    def assertOneProblem(self, problems, word):
        self.assertEqual(len(problems), 1, problems)
        self.assertIn(word, problems[0])

    def test_lint(self):
        select = "count(*) AS n"
        for old, new, word in [
            (select, select + ", q.ts_ms::INT AS t", "::"),
            (select, select + ", q.ts_ms // 2 AS t", "//"),
            ("GROUP BY q.date", "GROUP BY q.date QUALIFY n > 1", "QUALIFY"),
            ("FROM pair_quotes q", "FROM pair_quotes q ASOF JOIN pairs p ON q.ts_ms >= p.x", "ASOF"),
            (select, select + ", list_sort(x) AS t", "list_"),
            (select, select + ", struct_pack(a := 1) AS t", "struct_"),
            (select, select + ", median(q.ts_ms) AS m", "median"),
            (select, select + ", quantile_cont(q.ts_ms, 0.5) AS m", "quantile"),
            (select, select + ", approx_count_distinct(q.ts_ms) AS m", "approx_"),
            (select, select + ", epoch_ms(q.ts_ms) AS m", "epoch_ms"),
            (select, select + ", strftime(x, '%Y') AS m", "strftime"),
            (select, select + ", string_agg(q.pair_id, ',') AS m", "string_agg"),
            ("q.pair_id = {{pair}}", "q.pair_id ILIKE {{pair}}", "ILIKE"),
            ("ORDER BY q.date", "WINDOW w AS (ORDER BY q.ts_ms)\nORDER BY q.date", "WINDOW"),
            ("q.date BETWEEN {{from}} AND {{to}}", "q.date >= {{from}} AND q.date <= {{to}}", "BETWEEN"),
            ("\nORDER BY q.date", "", "ORDER BY"),
            ("ORDER BY q.date", "ORDER BY q.date;", ";"),
            ("AND ({{pair}} = 'all'", "AND {{nope}} = 1 AND ({{pair}} = 'all'", "nope"),
            ("SELECT q.date AS date", "EXPLAIN SELECT q.date AS date", "WITH or SELECT"),
        ]:
            with self.subTest(word):
                self.assertOneProblem(self.lint_variant(old, new), word)

    def test_lint_window_frames_start_at_unbounded_preceding(self):
        # Athena recomputes a frame whose start moves with each row (quadratic per partition), so every frame must
        # start at UNBOUNDED PRECEDING; the "first later row" is written with ORDER BY ... DESC and a frame that ends
        # at 1 PRECEDING instead
        select = "count(*) AS n"
        over = "min(q.ts_ms) OVER (PARTITION BY q.pair_id ORDER BY q.ts_ms %s) AS m"
        for frame in ("RANGE BETWEEN 1 FOLLOWING AND UNBOUNDED FOLLOWING", "ROWS BETWEEN CURRENT ROW AND 2 FOLLOWING",
                      "ROWS BETWEEN 3 PRECEDING AND CURRENT ROW", "range  between\n  1 following and unbounded following",
                      "ROWS BETWEEN UNBOUNDED FOLLOWING AND UNBOUNDED FOLLOWING",
                      "GROUPS BETWEEN 1 PRECEDING AND CURRENT ROW"):
            with self.subTest(frame):
                problems = self.lint_variant(select, select + ", " + over % frame)
                self.assertOneProblem(problems, "UNBOUNDED PRECEDING")
        # the short forms have no BETWEEN, and their start moves with each row just the same
        for frame, start in (("ROWS 5 PRECEDING", "5 PRECEDING"), ("RANGE 1 PRECEDING", "1 PRECEDING"),
                             ("GROUPS 2 PRECEDING", "2 PRECEDING"), ("ROWS CURRENT ROW", "CURRENT ROW"),
                             ("range\n  current  row", "CURRENT ROW"), ("rows 10\n  preceding", "10 PRECEDING")):
            with self.subTest(frame):
                problems = self.lint_variant(select, select + ", " + over % frame)
                self.assertEqual(len(problems), 1, problems)
                self.assertIn("starts at " + start.lower(), problems[0].lower())
        for frame in ("ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW",
                      "RANGE BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING", "rows between unbounded preceding and current row",
                      "ROWS BETWEEN\n  UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING",
                      "ROWS UNBOUNDED PRECEDING", "range  unbounded\n  preceding", "GROUPS UNBOUNDED PRECEDING"):
            with self.subTest(frame):
                self.assertEqual(self.lint_variant(select, select + ", " + over % frame), [])
        # one problem however many frames are wrong; a frame in a comment or a string does not count
        two = select + ", " + over % "ROWS BETWEEN 1 PRECEDING AND CURRENT ROW" + ", " + over % "RANGE BETWEEN CURRENT ROW AND 1 FOLLOWING"
        self.assertOneProblem(self.lint_variant(select, two), "UNBOUNDED PRECEDING")
        hidden = select + ", 'ROWS BETWEEN 1 PRECEDING AND CURRENT ROW' AS label"
        self.assertEqual(self.lint_variant(select, hidden), [])
        commented = "-- ROWS BETWEEN 1 PRECEDING AND CURRENT ROW\nSELECT q.date AS date"
        self.assertEqual(self.lint_variant("SELECT q.date AS date", commented), [])

    def test_lint_division_needs_a_number_or_nullif(self):
        # a zero denominator is an error (or an infinite value) on Athena and an empty value in DuckDB
        select = "count(*) AS n"
        for denominator in ("q.dur_ms", "(q.dur_ms + 1)", "count(*)", "CAST(q.dur_ms AS DOUBLE)", "q.dur_ms * 2.0",
                            "\n    q.dur_ms", "nullifx(q.dur_ms, 0)"):
            with self.subTest(denominator):
                problems = self.lint_variant(select, select + ", sum(q.ts_ms) / %s AS r" % denominator)
                self.assertOneProblem(problems, "nullif")
        for denominator in ("3600000.0", "3", ".5", "1e3", "-2.0", "+ 2", "nullif(q.dur_ms, 0)", "NULLIF (q.dur_ms, 0)",
                            "nullif(sum(q.dur_ms), 0)", "\n    nullif(q.dur_ms, 0)", "{{pair}}"):
            with self.subTest(denominator):
                self.assertEqual(self.lint_variant(select, select + ", sum(q.ts_ms) / %s AS r" % denominator), [])
        # every division is looked at: the second one has no nullif
        two = select + ", 100.0 * sum(q.ts_ms) / nullif(count(*), 0) / sum(q.dur_ms) AS r"
        self.assertOneProblem(self.lint_variant(select, two), "nullif")
        # '//' is its own rule (one problem, not two); strings, comments and '/*' are not divisions
        self.assertOneProblem(self.lint_variant(select, select + ", q.ts_ms // 2 AS t"), "//")
        self.assertEqual(self.lint_variant(select, select + ", 'a / b' AS label -- x / y\n"), [])
        self.assertEqual(self.lint_variant(select, select + ", 1 /* a */ AS one"), [])

    def test_lint_rules_are_data_both_engines_can_read(self):
        # research/site_data/lint_rules.json is read by library.lint and by the page's checks.js, so a pattern may use
        # only what Python's re and JavaScript's RegExp read the same way
        with open(os.path.join(ROOT, "research", "site_data", "lint_rules.json"), encoding="utf-8") as f:
            rules = json.load(f)
        self.assertEqual(set(rules), {"forbidden", "moving_frame", "no_nullif"})
        specs = rules["forbidden"] + [rules["moving_frame"], rules["no_nullif"]]
        self.assertEqual(len(rules["forbidden"]), 14)
        for spec in specs:
            with self.subTest(spec["pattern"]):
                self.assertEqual(set(spec), {"pattern", "flags", "message"})
                self.assertEqual(spec["flags"], "i")
                self.assertTrue(spec["pattern"] and spec["message"])
                re.compile(spec["pattern"], re.I)
                for token in ("(?P", "(?i", "(?s", "(?x", "(?m", "(?a", "(?L", "(?u", "(?#", "(?(", "(?>", "\\A", "\\Z",
                              "\\d", "\\D", "\\h", "[[:"):
                    self.assertNotIn(token, spec["pattern"])
        self.assertIn("{start}", rules["moving_frame"]["message"])
        # lint reads them: the compiled patterns and messages are the file's
        self.assertEqual([(p.pattern, m) for p, m in library.FORBIDDEN],
                         [(r["pattern"], r["message"]) for r in rules["forbidden"]])
        self.assertEqual(library.MOVING_FRAME.pattern, rules["moving_frame"]["pattern"])
        self.assertEqual(library.NO_NULLIF.pattern, rules["no_nullif"]["pattern"])

    def test_lint_unused_param(self):
        problems = self.lint_variant("AND ({{pair}} = 'all' OR q.pair_id = {{pair}})", "")
        self.assertOneProblem(problems, "pair")
        self.assertIn("never used", problems[0])
        problems = self.lint_variant(header="-- param min_n: number(0, 10) | Min | default: 0")
        self.assertOneProblem(problems, "min_n")

    def test_lint_ignores_comments_and_string_literals(self):
        with_comment = "-- median(x), x::INT and QUALIFY are not used here\nSELECT q.date AS date"
        self.assertEqual(self.lint_variant("SELECT q.date AS date", with_comment), [])
        # a comment that holds the filter does not count as the filter
        commented = "-- q.date BETWEEN {{from}} AND {{to}}\n  AND q.date >= {{from}} AND q.date <= {{to}}"
        self.assertOneProblem(self.lint_variant("q.date BETWEEN {{from}} AND {{to}}", commented), "BETWEEN")
        select = "count(*) AS n"
        self.assertEqual(self.lint_variant(select, select + ", 'median(x) ILIKE ::' AS label"), [])
        self.assertOneProblem(self.lint_variant(select, select + ", '--' AS dashes, median(q.ts_ms) AS m"), "median")

    def test_code_blanks_block_comments_and_strings(self):
        # a block comment is blanked (newlines kept, so line numbers stay): `--` and quotes inside it mean nothing, and
        # one without its end swallows the rest. The page's checks.js blanks the same way (see checks.test.mjs).
        sql = "a/*c ' d\n e*/b -- f\n'g'"
        self.assertEqual(library._code(sql, True), "a" + " " * 7 + "\n" + " " * 4 + "b " + "\n" + "' '")
        self.assertEqual(library._code(sql, False), "a" + " " * 7 + "\n" + " " * 4 + "b " + "\n" + "'g'")
        self.assertEqual(library._code("SELECT 1 /* x -- y */ AS one", True), "SELECT 1 " + " " * 12 + " AS one")
        self.assertEqual(library._code("SELECT 1 /* x\n'", True), "SELECT 1 " + " " * 4 + "\n ")
        self.assertEqual(library._code("'/* not a comment */' AS s -- /* nor this\n/* nor\n*/", True),
                         "'" + " " * 19 + "' AS s \n" + " " * 6 + "\n" + " " * 2)
        self.assertEqual(library._code("a /*/ b", True), "a " + " " * 5)      # '/*/' does not close itself

    def test_lint_ignores_block_comments(self):
        select = "count(*) AS n"
        # a division, a median and a frame inside a block comment are not looked at
        self.assertEqual(self.lint_variant(select, select + ", 1 /* a / b */ AS one"), [])
        self.assertEqual(self.lint_variant(select, select + ", 1 AS one /* median(x) ::INT\n ILIKE QUALIFY */"), [])
        self.assertEqual(self.lint_variant(select, select + "\n/* ROWS BETWEEN 1 PRECEDING AND CURRENT ROW */"), [])
        # a quote inside one does not open a string that would hide the SQL after it
        self.assertOneProblem(self.lint_variant(select, "/* it's */ " + select + ", median(q.ts_ms) AS m"), "median")
        self.assertEqual(self.lint_variant("SELECT q.date AS date", "/* it's */\nSELECT q.date AS date"), [])
        # `--` inside one is not a line comment, and a comment that holds the filter does not count as the filter
        self.assertOneProblem(self.lint_variant(select, select + ", median(q.ts_ms) /* -- */ AS m"), "median")
        block = "/* q.date BETWEEN {{from}} AND {{to}} */\n  AND q.date >= {{from}} AND q.date <= {{to}}"
        self.assertOneProblem(self.lint_variant("q.date BETWEEN {{from}} AND {{to}}", block), "BETWEEN")
        # the division after the comment is still looked at, on the same line count
        self.assertOneProblem(self.lint_variant(select, select + ", 1 /* a */ / q.ts_ms AS r"), "nullif")
        # a ';' in a block comment still counts (the Athena endpoint rejects any ';')
        self.assertOneProblem(self.lint_variant("GROUP BY q.date", "GROUP BY q.date /* a; b */"), ";")

    def test_lint_semicolon_in_a_comment_still_counts(self):
        self.assertOneProblem(self.lint_variant("GROUP BY q.date", "GROUP BY q.date -- a; b"), ";")

    def test_lint_order_by_must_be_the_final_one(self):
        windowed = ("SELECT row_number() OVER (ORDER BY q.ts_ms) AS r FROM pair_quotes q\n"
                    "WHERE q.date BETWEEN {{from}} AND {{to}}")
        subquery = ("SELECT x.date FROM (SELECT q.date AS date FROM pair_quotes q ORDER BY q.ts_ms) x\n"
                    "WHERE x.date BETWEEN {{from}} AND {{to}}")
        union = ("SELECT q.date FROM pair_quotes q WHERE q.date BETWEEN {{from}} AND {{to}}\n"
                 "UNION ALL SELECT d.date FROM daily_quality d ORDER BY 1")
        header = ("-- Q1. T\n" + PAGE_KEYS + "-- param from: date | F | default: last\n"
                  "-- param to: date | T | default: last\n")
        self.assertOneProblem(lint(parse(header + windowed)), "ORDER BY")
        self.assertOneProblem(lint(parse(header + subquery)), "ORDER BY")
        self.assertEqual(lint(parse(header + union)), [])
        self.assertEqual(lint(parse(header + "WITH w AS (SELECT 1 AS a ORDER BY a)\n" + union)), [])

    def test_lint_reports_every_problem(self):
        text = "-- Q1. T\n-- param a: text | A | default: x\nVALUES ({{b}});"
        # start, date filter, ORDER BY, ";", {{b}}, param a, and the three page keys
        self.assertEqual(len(lint(parse(text))), 9)

    def test_lint_requires_the_page_keys(self):
        for key in ("short", "group", "tests"):
            with self.subTest("missing " + key):
                line = [ln for ln in PAGE_KEYS.splitlines(True) if ln.startswith("-- %s:" % key)][0]
                self.assertOneProblem(self.lint_variant(line, ""), key)
        for key, bad in (("short", "One two three four"), ("short", ""), ("group", "Elsewhere"),
                         ("tests", "claim 3"), ("tests", "")):
            with self.subTest("%s: %r" % (key, bad)):
                old = [ln for ln in PAGE_KEYS.splitlines() if ln.startswith("-- %s:" % key)][0]
                self.assertOneProblem(self.lint_variant(old, "-- %s: %s" % (key, bad)), key)
        for short in ("Gap", "Gap overview", "Who moves first"):
            with self.subTest("short: " + short):
                self.assertEqual(self.lint_variant("-- short: Sample count", "-- short: " + short), [])

    def test_encoded_length(self):
        self.assertEqual(encoded_length("a b'"), 6)
        self.assertEqual(encoded_length("é"), 6)               # two UTF-8 bytes, as encodeURIComponent
        self.assertEqual(encoded_length("a-_.!~*'()"), 10)
        self.assertEqual(encoded_length("{{x}}\n,;"), 22)         # %7B%7Bx%7D%7D%0A%2C%3B

    def run_command(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = query.main(list(argv), folder=self.folder)
        return code, out.getvalue(), err.getvalue()

    def test_query_command(self):
        code, out, err = self.run_command("q99", "--sql", "--source", self.fx.root, "--set", "from=" + DAY2,
                                          "--set", "to=" + DAY2)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("'2026-11-20'", out)
        self.assertTrue(out.startswith("SELECT q.date AS date, count(*) AS n"))
        self.assertNotIn("{{", out)
        self.assertNotIn("-- Q99", out)                           # the body only, not the header

    def test_query_command_sql_uses_defaults_and_checks_pairs(self):
        code, out, _ = self.run_command("q99", "--sql", "--source", self.fx.root)
        self.assertEqual(code, 0)
        self.assertIn("BETWEEN '2026-11-19' AND '2026-11-21'", out)        # last - 6, clamped to the first day
        code, out, err = self.run_command("q99", "--sql", "--source", self.fx.root, "--set", "pair=ZZ")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("Pair", err)

    def test_query_command_runs_and_prints_rows(self):
        code, out, err = self.run_command("q99", "--source", self.fx.root, "--set", "from=" + DAY2)
        self.assertEqual((code, err), (0, ""))
        lines = out.splitlines()
        self.assertEqual(lines[0].split(), ["date", "n"])
        self.assertEqual(lines[2].split(), [DAY2, "2"])
        self.assertEqual(lines[3].split(), [DAY3, "1"])
        self.assertEqual(lines[-1], "2 rows")

    def test_query_command_row_limit_and_csv(self):
        many = os.path.join(self.tmp.name, "many")
        fx = Fixture(many)
        fx.add("pair_quotes", DAY2, [quote(pair_id="P%03d" % i) for i in range(60)])
        fx.add("daily_quality", DAY2, [quality()])
        fx.finish()
        self.write_query("q98_many.sql", Q99.replace("Q99. Sample count", "Q98. Many rows")
                         .replace("count(*) AS n", "q.pair_id AS pair_id")
                         .replace("GROUP BY q.date\nORDER BY q.date", "ORDER BY q.pair_id"))
        csv_path = os.path.join(self.tmp.name, "out.csv")
        code, out, _ = self.run_command("q98", "--source", many, "--csv", csv_path)
        self.assertEqual(code, 0)
        self.assertEqual(len(out.splitlines()), 2 + 50 + 1)
        self.assertEqual(out.splitlines()[-1], "60 rows (the first 50 shown)")
        with open(csv_path, encoding="utf-8", newline="") as f:
            lines = f.read().splitlines()
        self.assertEqual((lines[0], lines[1], len(lines)), ("date,pair_id", DAY2 + ",P000", 61))

    def test_query_command_opens_the_data_without_viewing_any_file(self):
        # open_data builds views over (and downloads) every file in its range; the command's range holds no day
        data = query.open_data(self.fx.root, None, *query.NO_DAYS, None)
        self.assertEqual((data.tables, data.source.downloaded), ({}, 0))
        self.assertEqual(data_dates(data), (DAY1, DAY3))

    def test_query_command_errors(self):
        for argv, word in [(["q99", "--source", self.fx.root, "--set", "from=2026-11-01"], "From"),
                           (["q99", "--source", self.fx.root, "--set", "nope=1"], "nope"),
                           (["q77", "--source", self.fx.root], "q77")]:
            with self.subTest(argv):
                code, out, err = self.run_command(*argv)
                self.assertEqual((code, out), (2, ""))
                self.assertIn(word, err)

    def test_query_command_prints_a_duckdb_error_scrubbed_and_exits_2(self):
        # for a web source the cache folder, and so a DuckDB file error, is named after the host
        host = "secret.example.com"
        text = ("No files found that match the pattern '/home/x/.cache/prediction-market-arb/%s/curated/results/pairs/"
                "date=1/part-0.parquet' (sent password hunter2 to https://%s/data)" % (host, host))
        for error in (duckdb.IOException("IO Error: " + text), ValueError("not a value: " + text)):
            for argv, env in [(["q99", "--source", "https://%s/data" % host], {"PMA_PASSWORD": "hunter2"}),
                              (["q99"], {"PMA_URL": "https://%s/data" % host, "PMA_PASSWORD": "hunter2"}),
                              (["q99", "--sql", "--source", "https://%s/data" % host], {"PMA_PASSWORD": "hunter2"})]:
                with self.subTest(type(error).__name__, argv=argv):
                    with mock.patch.dict(os.environ, env), \
                            mock.patch.object(query, "open_data", return_value=self.data), \
                            mock.patch.object(library, "run", side_effect=error), \
                            mock.patch.object(library, "filled", side_effect=error):
                        code, out, err = self.run_command(*argv)
                    self.assertEqual((code, out), (2, ""))
                    self.assertTrue(err.startswith("error: "), err)
                    self.assertIn("No files found", err)
                    for secret in (host, "hunter2"):
                        self.assertNotIn(secret, err)

    def test_query_command_no_source_or_no_password_exits_2_with_the_message(self):
        # open_data stops with SystemExit(message) for these; the documented exit code is 2, not Python's 1
        for argv, word in ((["q99"], "No data source"), (["q99", "--sql"], "No data source"),
                           (["q99", "--source", "https://secret.example.com/data"], "password")):
            with self.subTest(argv):
                with mock.patch.dict(os.environ):
                    os.environ.pop("PMA_URL", None)
                    os.environ.pop("PMA_PASSWORD", None)
                    code, out, err = self.run_command(*argv)
                self.assertEqual((code, out), (2, ""))
                self.assertTrue(err.startswith("error: "), err)
                self.assertIn(word, err)
                self.assertNotIn("secret.example.com", err)

    def test_source_secrets(self):
        self.assertEqual(query.source_secrets("https://x.example.com/data"),
                         ["https://x.example.com/data", "x.example.com"])
        self.assertEqual(query.source_secrets("s3://bkt-y/a"), ["s3://bkt-y/a", "bkt-y"])
        self.assertEqual(query.source_secrets("data/raw-local"), [])         # a local path stays readable
        self.assertEqual((query.source_secrets(None), query.source_secrets("")), ([], []))

    def test_query_command_usage_errors(self):
        for argv in (["q99", "--source", self.fx.root, "--set", "from"], []):
            with self.subTest(argv):
                with self.assertRaises(SystemExit) as ctx:
                    self.run_command(*argv)
                self.assertEqual(ctx.exception.code, 2)

    def test_lint_command(self):
        code, out, err = self.run_command("--lint")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("q99_sample", out)
        self.assertIn("%d characters encoded" % encoded_length(load("q99", self.folder).body), out)
        self.write_query("q98_bad.sql", Q99.replace("Q99.", "Q98.").replace("ORDER BY q.date", ""))
        code, out, _ = self.run_command("--lint")
        self.assertEqual(code, 1)
        self.assertIn("q98_bad", out)
        self.assertIn("ORDER BY", out)
        code, out, _ = self.run_command("--lint", "q99")
        self.assertEqual(code, 0)
        self.assertNotIn("q98_bad", out)


PAGE_KEYS_BY_QUERY = {       # id prefix: (short, group, tests)
    "q01": ("Gap overview", "Taker gaps", "claim 1"),
    "q02": ("Gap by minute", "Taker gaps", "claim 1"),
    "q03": ("Opportunities", "Taker gaps", "both"),
    "q04": ("Survival", "Taker gaps", "claim 2"),
    "q05": ("Stale quotes", "Quotes", "both"),
    "q06": ("Who moves first", "Quotes", "claim 2"),
    "q07a": ("Maker fills", "Maker", "claim 2"),
    "q07b": ("Maker results", "Maker", "claim 2"),
    "q07c": ("Baseline models", "Maker", "claim 2"),
    "q08": ("Market activity", "Activity and data", "claim 2"),
    "q09": ("Data quality", "Activity and data", "none"),
    "q10": ("Pairs", "Activity and data", "none"),
    "q11": ("Early exits", "Taker gaps", "claim 2"),
}


class LibraryFilesTest(unittest.TestCase):
    def test_every_query_has_short_group_and_tests(self):
        queries = load_all()
        self.assertEqual([q.id.split("_")[0] for q in queries], list(PAGE_KEYS_BY_QUERY))
        for q in queries:
            with self.subTest(q.id):
                short, group, tests = q.meta["short"], q.meta["group"], q.meta["tests"]
                self.assertIn(len(short.split()), (1, 2, 3))
                self.assertIn(group, ("Taker gaps", "Quotes", "Maker", "Activity and data"))
                self.assertIn(tests, ("claim 1", "claim 2", "both", "none"))
                self.assertEqual((short, group, tests), PAGE_KEYS_BY_QUERY[q.id.split("_")[0]])

    def test_every_library_file_lints_clean(self):
        queries = load_all()
        self.assertEqual(len(queries), 13)
        for q in queries:
            with self.subTest(q.id):
                self.assertEqual(lint(q), [])

    def test_a_data_line_lists_every_table_the_query_reads(self):
        # the incomplete-day filter reads daily_quality in most queries: it belongs in their `data:` line too
        tables = library.SMALL_TABLES + library.LARGE_TABLES
        for q in load_all():
            with self.subTest(q.id):
                code = library._code(q.body, True)
                read = {t for t in tables if re.search(r"\b(?:FROM|JOIN)\s+%s\b" % t, code, re.I)}
                self.assertEqual({t.strip() for t in q.meta["data"].split(",")}, read)


if __name__ == "__main__":
    unittest.main()
