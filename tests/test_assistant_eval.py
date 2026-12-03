"""Tests for research/assistant_eval.py, the Opus 5.5 / Sonnet 5.5 comparison, and its questions file.

The script is handed a fake Bedrock client (no AWS call is made), a small local store of published results for the
laptop's DuckDB, a folder of query files and a folder holding stand-ins of tables.json and lint_rules.json (the real
ones are built in another lane).

    .venv/bin/python -m unittest tests.test_assistant_eval
"""
import contextlib
import csv
import io
import json
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "infra", "api"))

import assistant_worker  # noqa: E402  (the Lambda package is flat)
import common  # noqa: E402
from research import assistant_eval  # noqa: E402
from tests.research_fixtures import Fixture, day_ms, pair, quality, quote  # noqa: E402
from tests.test_worker import RULES, TABLES, question_text, system_text, text_reply, tool_reply  # noqa: E402

DAYS = ["2026-11-%02d" % d for d in range(20, 29)]      # nine days with results; the newest seven are 22nd to 28th
GOOD = "SELECT pair_id FROM pair_quotes ORDER BY 1"
BAD = "SELECT nope FROM pair_quotes ORDER BY 1"
ALSO_BAD = "SELECT pair_id, nada FROM pairs ORDER BY 1"
QUERY_FILES = {"q01_gap_overview.sql": "-- Q1. Gap overview\nSELECT pair_id FROM pair_quotes WHERE date >= {{from}}\n",
               "q02_gap_by_minute.sql": "-- Q2. Gap by minute\nSELECT ts_ms FROM pair_quotes\n",
               "notes.txt": "not a query"}
RETRY_USAGE = {"inputTokens": 10, "outputTokens": 20, "cacheReadInputTokens": 3000, "cacheWriteInputTokens": 0}
COLUMNS = ["question", "model", "compiled_first", "compiled_after_retry", "seconds", "input_tokens", "output_tokens",
           "cost_usd", "sql", "answered"]


class FakeBedrock:
    """Converse answers in turn (a callable is called with the request); the last one repeats."""

    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    def converse(self, **request):
        self.calls.append(request)
        reply = self.replies[min(len(self.calls), len(self.replies)) - 1]
        return reply(request) if callable(reply) else reply


def make_store(root):
    fx = Fixture(root)
    for day in DAYS:
        fx.add("pair_quotes", day, [quote(pair_id="A", ts_ms=day_ms(day))])
        fx.add("daily_quality", day, [quality(venue="kalshi"), quality(venue="poly")])
    fx.add("pairs", DAYS[-1], [pair(pair_id="A", family="oscars")])
    fx.finish()
    return fx


def row_question(n):
    with open(os.path.join(ROOT, "research", "assistant_eval_questions.json"), encoding="utf-8") as f:
        return json.load(f)[n - 1]["question"]


class EvalCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.store = os.path.join(cls.tmp.name, "store")
        make_store(cls.store)
        cls.queries = os.path.join(cls.tmp.name, "queries")
        cls.site_data = os.path.join(cls.tmp.name, "site_data")
        os.makedirs(cls.queries)
        os.makedirs(cls.site_data)
        for name, text in QUERY_FILES.items():
            with open(os.path.join(cls.queries, name), "w", encoding="utf-8") as f:
                f.write(text)
        for name, content in (("tables.json", TABLES), ("lint_rules.json", RULES)):
            with open(os.path.join(cls.site_data, name), "w", encoding="utf-8") as f:
                json.dump(content, f)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.out = os.path.join(tempfile.mkdtemp(dir=self.tmp.name), "results.csv")
        self.now = 100.0
        clock = mock.patch.object(assistant_eval, "_clock", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)

    def run_eval(self, client, *argv):
        """main() with the fixtures; its progress lines go to a buffer. Returns the CSV's rows as dicts."""
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code = assistant_eval.main(["--source", self.store, "--out", self.out, *argv], client=client,
                                       folder=self.queries, site_data=self.site_data)
        self.assertEqual(code, 0)
        self.progress = stderr.getvalue()
        return self.rows()

    def rows(self):
        with open(self.out, encoding="utf-8", newline="") as f:
            return list(csv.DictReader(f))

    def only(self, client, n=1, models="opus-5-5", *argv):
        return self.run_eval(client, "--only", str(n), "--models", models, *argv)


class OneRowPerQuestionAndModelTest(EvalCase):
    def test_every_question_is_asked_of_every_model_and_each_combination_is_a_row(self):
        client = FakeBedrock(tool_reply(GOOD))
        rows = self.run_eval(client, "--models", "opus-5-5,sonnet-5-5")
        with open(os.path.join(ROOT, "research", "assistant_eval_questions.json"), encoding="utf-8") as f:
            questions = json.load(f)
        self.assertEqual(len(questions), 20)
        self.assertEqual([(r["question"], r["model"]) for r in rows],
                         [(q["question"], m) for q in questions for m in ("opus-5-5", "sonnet-5-5")])
        self.assertEqual(len(client.calls), 40)  # everything compiled: no retry
        self.assertEqual({(r["compiled_first"], r["compiled_after_retry"], r["sql"]) for r in rows},
                         {("true", "true", GOOD)})

    def test_the_columns_are_the_briefs_with_the_blank_answered_column_last(self):
        rows = self.only(FakeBedrock(tool_reply(GOOD)))
        with open(self.out, encoding="utf-8", newline="") as f:
            self.assertEqual(next(csv.reader(f)), COLUMNS)
        self.assertEqual(rows[0]["answered"], "")

    def test_each_model_is_called_through_its_global_profile(self):
        client = FakeBedrock(tool_reply(GOOD))
        self.only(client, 1, "opus-5-5,sonnet-5-5")
        self.assertEqual([call["modelId"] for call in client.calls],
                         ["global.anthropic.claude-opus-5-5", "global.anthropic.claude-sonnet-5-5"])

    def test_only_runs_one_question(self):
        client = FakeBedrock(tool_reply(GOOD))
        with open(os.path.join(ROOT, "research", "assistant_eval_questions.json"), encoding="utf-8") as f:
            questions = json.load(f)
        rows = self.only(client, 7, "opus-5-5,sonnet-5-5")
        self.assertEqual([(r["question"], r["model"]) for r in rows],
                         [(questions[6]["question"], "opus-5-5"), (questions[6]["question"], "sonnet-5-5")])
        self.assertEqual(len(client.calls), 2)

    def test_arguments_are_checked_before_anything_is_asked(self):
        for argv in (["--only", "21"], ["--only", "0"], ["--models", "opus-5-5,haiku-9"], ["--engine", "oracle"]):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit) as stop:
                assistant_eval.main(["--source", self.store, "--out", self.out, *argv], client=FakeBedrock(),
                                    folder=self.queries, site_data=self.site_data)
            self.assertEqual(stop.exception.code, 2)
        self.assertFalse(os.path.exists(self.out))

    def test_multiline_sql_survives_the_csv(self):
        sql = "SELECT pair_id,\n       'a, \"b\"' AS note\nFROM pair_quotes\nORDER BY 1"
        self.assertEqual(self.only(FakeBedrock(tool_reply(sql)))[0]["sql"], sql)


class RetryTest(EvalCase):
    def test_a_failing_explain_triggers_exactly_one_retry_carrying_the_sql_and_the_error(self):
        client = FakeBedrock(tool_reply(BAD), tool_reply(GOOD))
        [row] = self.only(client)
        self.assertEqual(len(client.calls), 2)
        first, second = (question_text(call) for call in client.calls)
        self.assertNotIn(BAD, first)
        self.assertIn(BAD, second)  # the previous SQL
        self.assertIn("nope", second)  # DuckDB's own message names the column
        self.assertIn("Binder Error", second)
        self.assertIn(row_question(1), second)
        self.assertEqual(client.calls[0]["system"], client.calls[1]["system"])  # the cached part is the same
        self.assertEqual((row["compiled_first"], row["compiled_after_retry"], row["sql"]), ("false", "true", GOOD))

    def test_a_retry_that_still_fails_is_not_retried_again(self):
        client = FakeBedrock(tool_reply(BAD), tool_reply(ALSO_BAD), tool_reply(GOOD))
        [row] = self.only(client)
        self.assertEqual(len(client.calls), 2)
        self.assertEqual((row["compiled_first"], row["compiled_after_retry"], row["sql"]),
                         ("false", "false", ALSO_BAD))  # the last SQL is the one to read

    def test_a_first_answer_that_compiles_is_not_retried(self):
        client = FakeBedrock(tool_reply(GOOD), tool_reply(BAD))
        [row] = self.only(client)
        self.assertEqual(len(client.calls), 1)
        self.assertEqual((row["compiled_first"], row["compiled_after_retry"]), ("true", "true"))

    def test_a_retry_with_no_usable_answer_keeps_the_first_sql_and_counts_as_not_compiling(self):
        client = FakeBedrock(tool_reply(BAD), text_reply("I cannot fix that."))
        [row] = self.only(client)
        self.assertEqual((row["compiled_first"], row["compiled_after_retry"], row["sql"]), ("false", "false", BAD))

    def test_each_question_gets_its_own_retry(self):
        # first question's answer fails and is fixed; the second compiles at once
        client = FakeBedrock(tool_reply(BAD), tool_reply(GOOD), tool_reply(GOOD))
        rows = self.run_eval(client, "--models", "opus-5-5")
        self.assertEqual(len(client.calls), 2 + 19)
        self.assertEqual([r["compiled_first"] for r in rows[:2]], ["false", "true"])


class NoAnswerTest(EvalCase):
    def test_a_reply_without_sql_is_a_row_that_did_not_compile_and_is_not_retried(self):
        client = FakeBedrock(text_reply("I cannot write that query."))
        [row] = self.only(client)
        self.assertEqual(len(client.calls), 1)
        self.assertEqual((row["compiled_first"], row["compiled_after_retry"], row["sql"]), ("false", "false", ""))
        self.assertEqual((row["input_tokens"], row["output_tokens"], row["cost_usd"]),
                         ("6000", "500", str(common.cost_usd("opus-5-5", assistant_worker.usage_of(text_reply())))))
        self.assertIn("gave no SQL", self.progress)

    def test_an_answer_cut_off_by_the_token_limit_is_not_compiled_either(self):
        client = FakeBedrock({**tool_reply(GOOD), "stopReason": "max_tokens"})
        [row] = self.only(client)
        self.assertEqual((len(client.calls), row["compiled_first"], row["sql"]), (1, "false", ""))
        self.assertIn("cut off", self.progress)


class CostAndTimeTest(EvalCase):
    def test_tokens_and_cost_add_the_first_call_and_the_retry(self):
        bad, fixed = tool_reply(BAD), tool_reply(GOOD, usage=RETRY_USAGE)
        client = FakeBedrock(bad, fixed, bad, fixed)  # each model fails once and is fixed
        [opus, sonnet] = self.only(client, 1, "opus-5-5,sonnet-5-5")
        first, retry = assistant_worker.usage_of(bad), assistant_worker.usage_of(fixed)
        for row, model in ((opus, "opus-5-5"), (sonnet, "sonnet-5-5")):
            self.assertEqual(row["model"], model)
            self.assertEqual(float(row["cost_usd"]),
                             round(common.cost_usd(model, first) + common.cost_usd(model, retry), 6))
            self.assertEqual(int(row["input_tokens"]), (1000 + 2000 + 3000) + (10 + 3000 + 0))  # all input, cached too
            self.assertEqual(int(row["output_tokens"]), 500 + 20)
        self.assertEqual((opus["cost_usd"], sonnet["cost_usd"]), ("0.03044", "0.01522"))  # each model's own prices

    def test_a_single_call_costs_what_common_says(self):
        [row] = self.only(FakeBedrock(tool_reply(GOOD)))
        self.assertEqual(float(row["cost_usd"]), common.cost_usd("opus-5-5", assistant_worker.usage_of(tool_reply())))
        self.assertEqual(float(row["cost_usd"]), 0.0294)  # 1000 x 4 + 500 x 20 + 2000 x 0.20 + 3000 x 5 per million
        self.assertEqual((row["input_tokens"], row["output_tokens"]), ("6000", "500"))

    def test_seconds_is_the_wall_time_of_the_first_call_only(self):
        def slow(seconds):
            def reply(request):
                self.now += seconds
                return tool_reply(BAD if seconds == 4.25 else GOOD)
            return reply
        [row] = self.only(FakeBedrock(slow(4.25), slow(60)))  # the retry's minute is not counted
        self.assertEqual(float(row["seconds"]), 4.25)


class LaptopDataTest(EvalCase):
    def test_the_views_cover_the_newest_seven_data_days(self):
        con, start, end = assistant_eval.open_views(self.store)
        self.addCleanup(con.close)
        self.assertEqual((start, end), (DAYS[2], DAYS[-1]))
        self.assertEqual(con.execute("SELECT min(date), max(date), count(DISTINCT date) FROM pair_quotes").fetchall(),
                         [(DAYS[2], DAYS[-1], 7)])
        self.assertEqual(con.execute("SELECT count(DISTINCT date) FROM daily_quality").fetchall(), [(9,)])  # small: all

    def test_the_views_start_at_the_first_day_when_there_are_fewer_than_seven(self):
        with tempfile.TemporaryDirectory() as root:
            fx = Fixture(root)
            for day in DAYS[:3]:
                fx.add("pair_quotes", day, [quote(pair_id="A")])
                fx.add("daily_quality", day, [quality(venue="kalshi")])
            fx.finish()
            con, start, end = assistant_eval.open_views(root)
            self.addCleanup(con.close)
        self.assertEqual((start, end), (DAYS[0], DAYS[2]))

    def test_compile_error_is_none_for_sql_duckdb_plans_and_its_message_otherwise(self):
        con, _, _ = assistant_eval.open_views(self.store)
        self.addCleanup(con.close)
        self.assertIsNone(assistant_eval.compile_error(con, GOOD))
        self.assertIsNone(assistant_eval.compile_error(con, "WITH d AS (SELECT date FROM daily_quality) "
                                                            "SELECT count(*) FROM d"))
        self.assertIn("nope", assistant_eval.compile_error(con, BAD))
        self.assertIn("Parser Error", assistant_eval.compile_error(con, "SELEC 1"))
        self.assertIsNotNone(assistant_eval.compile_error(con, "SELECT {{from}}"))  # a blank is not SQL

    def test_explain_plans_the_query_it_does_not_run_it(self):
        con, _, _ = assistant_eval.open_views(self.store)
        self.addCleanup(con.close)
        self.assertIsNone(assistant_eval.compile_error(con, "SELECT 1 / 0 FROM pair_quotes"))


class PromptTest(EvalCase):
    def test_the_prompt_is_the_workers_own_with_every_query_file_the_tables_and_the_rules(self):
        client = FakeBedrock(tool_reply(GOOD))
        self.only(client)
        [call] = client.calls
        expected = assistant_worker.build_request(
            row_question(1), "both", None, None,
            [{"id": "q01_gap_overview", "text": QUERY_FILES["q01_gap_overview.sql"]},
             {"id": "q02_gap_by_minute", "text": QUERY_FILES["q02_gap_by_minute.sql"]}],  # sorted, .sql files only
            TABLES, RULES, "global.anthropic.claude-opus-5-5")
        self.assertEqual(call, expected)
        self.assertNotIn("not a query", system_text(call))

    def test_the_engine_defaults_to_both_and_can_be_changed(self):
        client = FakeBedrock(tool_reply(GOOD))
        self.only(client)
        self.only(client, 1, "opus-5-5", "--engine", "browser")
        self.only(client, 1, "opus-5-5", "--engine", "athena")
        self.assertEqual([re.search(r"Engine: (\w+)", question_text(call)).group(1) for call in client.calls],
                         ["both", "browser", "athena"])

    def test_no_editor_sql_is_sent(self):
        client = FakeBedrock(tool_reply(GOOD))
        self.only(client)
        self.assertNotIn("editor", question_text(client.calls[0]))

    def test_missing_site_data_stops_with_the_path_and_asks_nothing(self):
        client = FakeBedrock(tool_reply(GOOD))
        for name in ("tables.json", "lint_rules.json"):
            with tempfile.TemporaryDirectory() as empty:
                for other in {"tables.json", "lint_rules.json"} - {name}:
                    with open(os.path.join(self.site_data, other), encoding="utf-8") as src, \
                            open(os.path.join(empty, other), "w", encoding="utf-8") as dst:
                        dst.write(src.read())
                with self.subTest(missing=name), contextlib.redirect_stderr(io.StringIO()), \
                        self.assertRaises(SystemExit) as stop:
                    assistant_eval.main(["--source", self.store, "--out", self.out], client=client,
                                        folder=self.queries, site_data=empty)
                message = str(stop.exception.code)
                self.assertIn(os.path.join(empty, name), message)
                self.assertIn("missing", message)
        self.assertEqual(client.calls, [])
        self.assertFalse(os.path.exists(self.out))


class OutputTest(EvalCase):
    def test_a_failing_call_stops_the_run_but_keeps_the_rows_made_before_it(self):
        # a run costs money: what was paid for stays in the file
        def reply(request):
            if len(client.calls) == 3:
                raise RuntimeError("throttled for good")
            return tool_reply(GOOD)
        client = FakeBedrock(reply)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaisesRegex(RuntimeError, "throttled"):
            assistant_eval.main(["--source", self.store, "--out", self.out, "--models", "opus-5-5"], client=client,
                                folder=self.queries, site_data=self.site_data)
        self.assertEqual([r["question"] for r in self.rows()], [row_question(1), row_question(2)])

    def test_progress_and_the_total_go_to_stderr_not_into_the_file(self):
        self.only(FakeBedrock(tool_reply(GOOD)))
        self.assertIn("opus-5-5", self.progress)
        self.assertIn("$0.0294", self.progress)


class ClientAndModelsTest(unittest.TestCase):
    def test_the_client_is_bedrock_runtime_in_us_east_2(self):
        env = {"AWS_ACCESS_KEY_ID": "test", "AWS_SECRET_ACCESS_KEY": "test"}
        with mock.patch.dict(os.environ, env):
            client = assistant_eval.make_client()
        self.assertEqual((client.meta.service_model.service_name, client.meta.region_name),
                         ("bedrock-runtime", "us-east-2"))
        self.assertGreaterEqual(client.meta.config.read_timeout, 120)  # a large model's answer takes a while

    def test_the_model_ids_are_the_global_profiles_the_stack_copies(self):
        with open(os.path.join(ROOT, "infra", "stack.yaml"), encoding="utf-8") as f:
            copied = set(re.findall(r"CopyFrom:.*inference-profile/(\S+?)\"?\s*$", f.read(), re.M))
        self.assertEqual(copied, set(assistant_eval.MODEL_IDS.values()))
        self.assertEqual(sorted(assistant_eval.MODEL_IDS), sorted(common.PRICES))  # every model has prices


class QuestionsFileTest(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(ROOT, "research", "assistant_eval_questions.json"), encoding="utf-8") as f:
            self.questions = json.load(f)

    def test_twenty_numbered_questions_with_their_source(self):
        self.assertEqual([q["n"] for q in self.questions], list(range(1, 21)))
        for q in self.questions:
            self.assertEqual(sorted(q), ["n", "question", "source"])
            self.assertTrue(q["source"].strip() and q["question"].strip())
        self.assertEqual(len({q["question"] for q in self.questions}), 20)

    def test_the_sources_are_the_ten_questions_the_five_points_and_the_five_mockup_shapes(self):
        sources = [q["source"] for q in self.questions]
        self.assertEqual(sources[:10], ["Q%d" % n for n in range(1, 11)])
        self.assertEqual([s.split(" ")[0] for s in sources[10:15]], ["§7"] * 5)
        self.assertEqual(len({s for s in sources[10:15]}), 5)
        self.assertEqual(sources[15:], ["§6.4 mockup"] * 5)
        self.assertIn("Which pairs had a tradable gap for more than an hour in total last week, and how big did it "
                      "get?", [q["question"] for q in self.questions[15:]])

    def test_the_questions_are_plain_words_with_no_query_id_and_no_table_name(self):
        for q in self.questions:
            with self.subTest(n=q["n"]):
                self.assertNotRegex(q["question"], r"\b[Qq][0-9]{1,2}[a-c]?\b")
                self.assertNotRegex(q["question"], r"\w_\w")  # no snake_case name: a table or a column
                for name in ("pair_quotes", "daily_quality", "maker_fills", "episodes", "select", "sql"):
                    self.assertNotIn(name.lower(), q["question"].lower())
                self.assertTrue(q["question"].endswith("?"))


if __name__ == "__main__":
    unittest.main()
