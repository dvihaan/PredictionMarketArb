"""Tests for research/library.py: the query-file header parser and the filling of {{blanks}}.

    .venv/bin/python -m unittest tests.test_library -v
"""
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from research import library  # noqa: E402
from research.library import FillError, Param, fill, load, load_all, parse, resolve_defaults  # noqa: E402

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
        ]:
            with self.subTest(label):
                with self.assertRaises(ValueError):
                    parse(text)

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


if __name__ == "__main__":
    unittest.main()
