"""Tests for the assistant worker infra/api/assistant_worker.py.

The worker is handed fake S3, DynamoDB (the spend Table) and Bedrock clients, and a fake Athena that fails the test if
it is touched. The questions are made by the real query_api.ask, so the record, the reservation and the ask item are
exactly what the API leaves for the worker; the API's own expire() is the other caller in the races.

    .venv/bin/python -m unittest tests.test_worker
"""
import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from botocore.exceptions import ClientError, ReadTimeoutError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "infra", "api"))

import assistant_worker  # noqa: E402  (the Lambda package is flat)
import common  # noqa: E402
import query_api  # noqa: E402
from tests.test_api import FakeLambda, FakeS3, FakeTable, client_error, worker_function_timeout  # noqa: E402

spec = importlib.util.spec_from_file_location("site_bundle", os.path.join(ROOT, "infra", "site_bundle.py"))
site_bundle = importlib.util.module_from_spec(spec)
spec.loader.exec_module(site_bundle)

ENV = {"BUCKET": "bucket-under-test", "SPEND_TABLE": "spend", "WORKER_FUNCTION": "worker-fn", "CAP_USD": "50",
       "MODEL": "opus-5-5", "OPUS_PROFILE_ARN": "opus-profile-under-test",
       "SONNET_PROFILE_ARN": "sonnet-profile-under-test"}
T0 = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)
MONTH = "month#2026-12"
QUESTION = "How often is Kalshi's best bid above Polymarket's?"
USAGE = {"inputTokens": 1000, "outputTokens": 500, "cacheReadInputTokens": 2000, "cacheWriteInputTokens": 3000,
         "totalTokens": 6500}
COST = 0.0294  # Opus 5.5 on USAGE: 1000 x 4 + 500 x 20 + 2000 x 0.20 + 3000 x 5 millionths of a dollar
SQL = "SELECT count(*) AS n FROM pair_quotes WHERE date BETWEEN '2026-11-24' AND '2026-11-30' ORDER BY 1"

QUERY_FILES = {
    "q01_gap_overview.sql": "-- Q1. Gap overview per pair\n-- asks: How often is there a gap?\n-- engines: both\n"
                            "-- param from: date | From | default: last - 6\n"
                            "SELECT pair_id FROM pair_quotes WHERE date BETWEEN {{from}} AND {{to}} ORDER BY 1\n",
    "q02_gap_by_minute.sql": "-- Q2. Gap by minute for one pair\n-- asks: What happened minute by minute?\n"
                             "-- engines: both\nSELECT ts_ms FROM pair_quotes WHERE pair_id = {{pair}} ORDER BY 1\n"}
INDEX = {"queries": [{"id": "q01_gap_overview", "file": "q01_gap_overview.sql", "title": "Q1. Gap overview per pair"},
                     {"id": "q02_gap_by_minute", "file": "q02_gap_by_minute.sql",
                      "title": "Q2. Gap by minute for one pair"}]}
TABLES = {"tables": [
    {"name": "pair_quotes", "description": "One row per pair each time a best price changes.", "size": "large",
     "partitions": ["date"],
     "columns": [{"name": "pair_id", "type": "string", "description": "The pair: one Kalshi market matched to one "
                                                                        "Polymarket market."},
                 {"name": "gap_pyes_kno_c", "type": "double", "description": "Gap after fees in cents per contract."},
                 {"name": "date", "type": "string", "description": "The UTC date as text yyyy-mm-dd."}]},
    {"name": "pairs", "description": "One row per matched pair and day.", "size": "small", "partitions": ["date"],
     "columns": [{"name": "pair_id", "type": "string", "description": "The pair."}]}]}
RULES = {"forbidden": [{"pattern": "::", "flags": "i", "message": "'::' casts (write CAST(x AS type))"},
                       {"pattern": "\\bASOF\\b", "flags": "i", "message": "ASOF joins"}],
         "moving_frame": {"pattern": "x", "flags": "i",
                          "message": "has a window frame that starts at {start}, not at UNBOUNDED PRECEDING"},
         "no_nullif": {"pattern": "y", "flags": "i",
                       "message": "divides by something that is neither a number nor wrapped in nullif(..., 0)"}}


def tool_reply(sql=SQL, explanation="Counts the rows.", engine="both", usage=None):
    block = {"toolUse": {"toolUseId": "t1", "name": "answer",
                         "input": {"sql": sql, "explanation": explanation, "engine": engine}}}
    return {"output": {"message": {"role": "assistant", "content": [block]}}, "stopReason": "tool_use",
            "usage": dict(usage or USAGE), "metrics": {"latencyMs": 900}}


def text_reply(text="I cannot write that.", usage=None):
    return {"output": {"message": {"role": "assistant", "content": [{"text": text}]}}, "stopReason": "end_turn",
            "usage": dict(usage or USAGE), "metrics": {"latencyMs": 900}}


def put_library(s3, files=QUERY_FILES, index=INDEX, tables=TABLES, rules=RULES):
    s3.objects["library/index.json"] = json.dumps(index).encode()
    for name, text in files.items():
        s3.objects["library/" + name] = text.encode()
    s3.objects["library/tables.json"] = json.dumps(tables).encode()
    s3.objects["library/lint_rules.json"] = json.dumps(rules).encode()


def system_text(request):
    return "".join(block["text"] for block in request["system"] if "text" in block)


def question_text(request):
    return "".join(block["text"] for message in request["messages"] for block in message["content"])


# ----------------------------------------------------------------------------------------------- fakes

class FakeBedrock:
    def __init__(self):
        self.calls = []
        self.response = tool_reply()
        self.error = None
        self.hook = None  # runs while the call is "in flight": the world moves on

    def converse(self, **request):
        self.calls.append(request)
        if self.hook:
            self.hook()
        if self.error:
            raise self.error
        return self.response


class Context:
    """The lambda context: how many milliseconds the function has left."""

    def __init__(self, remaining_ms):
        self.remaining_ms = remaining_ms

    def get_remaining_time_in_millis(self):
        return self.remaining_ms


class UnusableAthena:
    """The worker never queries Athena: any use of this client fails the test."""

    def __getattr__(self, name):
        raise AssertionError(f"the worker touched Athena ({name})")


# ----------------------------------------------------------------------------------------------- base

class WorkerCase(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, ENV)
        env.start()
        self.addCleanup(env.stop)
        self.now, self.t = T0, 1000.0  # the API's wall clock; the worker's monotonic clock
        for target, value in ((query_api, "utcnow"), (assistant_worker, "_clock")):
            patch = mock.patch.object(target, value, (lambda: self.now) if target is query_api else (lambda: self.t))
            patch.start()
            self.addCleanup(patch.stop)
        cache = mock.patch.object(assistant_worker, "_library", None)
        cache.start()
        self.addCleanup(cache.stop)
        self.log = []
        self.s3, self.table, self.bedrock, self.lam = FakeS3(self.log), FakeTable(), FakeBedrock(), FakeLambda(self.log)
        put_library(self.s3)
        self.clients = {"s3": self.s3, "dynamodb": self.table, "bedrock": self.bedrock, "athena": UnusableAthena()}
        self.api = {"s3": self.s3, "dynamodb": self.table, "lambda_": self.lam}  # what the API function is given

    def ask(self, **over):
        body = {"question": QUESTION, "engine": "both", "editor_sql": None, "retry_of": None, "error": None, **over}
        reply = query_api.ask(self.api, body)
        self.assertEqual(reply["statusCode"], 200, reply["body"])
        id = json.loads(reply["body"])["id"]
        self.pending_etag = self.s3.etag(common.record_key(id))  # the version of the record as the API left it
        return id

    def run_worker(self, id, logs=None, clients=None, context=None):
        """Run the handler (it must not raise) and return what it logged. `logs` is the level the run must log at
        (a "WARNING" or "ERROR" line is expected); None: nothing at WARNING or above may be logged."""
        clients = clients or self.clients
        if logs is None:
            with self.assertNoLogs(level="WARNING"):
                self.assertIsNone(assistant_worker.handler({"id": id}, context, clients))
            return []
        with self.assertLogs(level=logs) as captured:
            self.assertIsNone(assistant_worker.handler({"id": id}, context, clients))
        return captured.output

    def record(self, id):
        return json.loads(self.s3.objects[common.record_key(id)])

    def month(self):
        return {k: v for k, v in self.table.items[MONTH].items() if k != "pk"}

    def no_ask_items(self):
        return not [k for k in self.table.items if k.startswith("ask#")]

    def releases(self):
        """How many releases went through: transactions that deleted an ask# item (common.release)."""
        return len([t for t in self.table.transactions if "Delete" in t])


# ----------------------------------------------------------------------------------------------- build_request

class BuildRequestTest(unittest.TestCase):
    LIBRARY = [{"id": "q01_gap_overview", "text": QUERY_FILES["q01_gap_overview.sql"]},
               {"id": "q02_gap_by_minute", "text": QUERY_FILES["q02_gap_by_minute.sql"]}]

    def build(self, question=QUESTION, engine="both", editor_sql=None, retry=None, model_id="model-under-test",
              library=None, tables=TABLES, rules=RULES):
        return assistant_worker.build_request(question, engine, editor_sql, retry,
                                              self.LIBRARY if library is None else library, tables, rules, model_id)

    def test_the_cache_point_follows_the_static_part_and_the_question_is_only_in_the_messages(self):
        request = self.build()
        self.assertEqual(len(request["system"]), 2)
        self.assertIn("text", request["system"][0])
        self.assertEqual(request["system"][1], {"cachePoint": {"type": "default"}})  # last: everything before is cached
        self.assertNotIn(QUESTION, system_text(request))
        [message] = request["messages"]
        self.assertEqual(message["role"], "user")
        self.assertIn(QUESTION, question_text(request))
        self.assertEqual(request["modelId"], "model-under-test")

    def test_the_static_part_holds_the_role_the_tables_the_library_and_the_rules(self):
        text = system_text(self.build())
        self.assertIn("read-only", text)
        self.assertIn("never invent", text.lower())
        for table in TABLES["tables"]:  # every table and column, with its type and description
            self.assertIn(table["name"], text)
            self.assertIn(table["description"], text)
            for column in table["columns"]:
                for part in (column["name"], column["type"], column["description"]):
                    self.assertIn(part, text)
        self.assertIn("large", text)
        for item in self.LIBRARY:  # every library query, header and body
            self.assertIn(item["text"], text)
        self.assertIn("'::' casts (write CAST(x AS type))", text)  # the forbidden list, one by one
        self.assertIn("ASOF joins", text)
        self.assertIn("divides by something that is neither a number nor wrapped in nullif", text)
        self.assertIn("has a window frame that starts at", text)
        self.assertNotIn("{start}", text)

    def test_the_static_part_is_the_same_for_every_question_of_an_engine(self):
        first = self.build(question="One question")
        second = self.build(question="Another", editor_sql="SELECT 1", retry={"sql": "SELECT 2", "error": "bad"})
        self.assertEqual(first["system"], second["system"])  # so the cache is hit

    def test_each_engine_has_its_dialect_note(self):
        both, browser, athena = (system_text(self.build(engine=e)) for e in ("both", "browser", "athena"))
        self.assertIn("portable", both)
        self.assertIn("UNBOUNDED PRECEDING", both)
        self.assertIn("DuckDB", browser)
        self.assertIn("Athena", athena)
        self.assertEqual(len({both, browser, athena}), 3)
        # the answer's engine names, as the tool takes them
        self.assertIn('"duckdb"', browser)
        self.assertIn('"athena"', athena)
        self.assertIn('"both"', both)

    def test_the_browser_dialect_names_no_duckdb_version(self):
        text = system_text(self.build(engine="browser"))
        self.assertIn("the DuckDB-WASM version the page pins", text)
        self.assertNotIn("1.29", text)
        self.assertNotRegex(text, r"DuckDB-WASM\s+v?[0-9]")

    def test_the_question_names_the_engine_and_the_editors_sql(self):
        text = question_text(self.build(engine="athena", editor_sql="SELECT pair_id FROM pairs"))
        self.assertIn("athena", text)
        self.assertIn("SELECT pair_id FROM pairs", text)
        plain = question_text(self.build())
        self.assertNotIn("editor", plain)
        self.assertNotIn("previous", plain)

    def test_a_retry_carries_the_previous_sql_and_its_error(self):
        retry = {"sql": "SELECT x FROM pairs", "error": "line 1:8: Column 'x' cannot be resolved"}
        text = question_text(self.build(retry=retry))
        self.assertIn(QUESTION, text)
        self.assertIn("SELECT x FROM pairs", text)
        self.assertIn("line 1:8: Column 'x' cannot be resolved", text)
        self.assertNotIn("SELECT x FROM pairs", system_text(self.build(retry=retry)))
        only_error = question_text(self.build(retry={"sql": None, "error": "just the error"}))  # previous record gone
        self.assertIn("just the error", only_error)

    def test_the_tool_choice_is_auto_and_the_answer_has_room_for_thinking(self):
        request = self.build()
        [tool] = request["toolConfig"]["tools"]
        spec = tool["toolSpec"]
        self.assertEqual(spec["name"], "answer")
        schema = spec["inputSchema"]["json"]
        self.assertEqual(schema["type"], "object")
        self.assertEqual(sorted(schema["properties"]), ["engine", "explanation", "sql"])
        self.assertEqual(sorted(schema["required"]), ["engine", "explanation", "sql"])
        self.assertEqual(schema["properties"]["sql"]["type"], "string")
        self.assertEqual(schema["properties"]["explanation"]["type"], "string")
        self.assertEqual(schema["properties"]["engine"]["enum"], ["both", "duckdb", "athena"])
        # the 5.5 models reject a forced tool ("tool" or "any"): with auto they call `answer`, as the prompt says
        self.assertEqual(request["toolConfig"]["toolChoice"], {"auto": {}})
        # thinking is always on and counts toward maxTokens (an answer took 2,000 to 3,700 tokens in all)
        self.assertEqual(request["inferenceConfig"], {"maxTokens": 12000})
        self.assertEqual(common.MAX_OUTPUT_TOKENS, 12000)

    def test_a_missing_table_description_or_rule_shape_is_not_fatal(self):
        text = system_text(self.build(tables={"tables": [{"name": "t", "columns": []}]},
                                      rules={"forbidden": [{"message": "x"}], "other": 5}))
        self.assertIn("uses x", text)

    def test_the_whole_request_fits_the_input_the_reservation_pays_for(self):
        """On the real library (research/queries, bundled as the site publishes it) with the real tables.json and
        lint_rules.json when research/site_data has them, else stand-ins of realistic size (9 tables, 120 columns,
        150-character descriptions), for every engine and the largest question the API accepts."""
        with tempfile.TemporaryDirectory() as out:
            written = site_bundle.build(out)
            s3 = FakeS3([])
            for name in written:
                if name.startswith("library/"):
                    with open(os.path.join(out, *name.split("/")), "rb") as f:
                        s3.objects[name] = f.read()
        if "library/tables.json" not in s3.objects:
            names = ["pair_quotes", "pairs", "daily_quality", "episodes", "maker_fills_baseline", "maker_fills_live",
                     "trades", "coverage", "books"]
            tables = {"tables": [{"name": n, "description": ("A table of the research data. " * 8)[:150],
                                  "size": "small", "partitions": ["date"],
                                  "columns": [{"name": f"{n}_column_{c}", "type": "double",
                                               "description": (f"What column {c} holds, in plain words. " * 8)[:150]}
                                              for c in range(120 // 9 + (i < 120 % 9))]}
                                 for i, n in enumerate(names)]}
            self.assertEqual(sum(len(t["columns"]) for t in tables["tables"]), 120)
            s3.objects["library/tables.json"] = json.dumps(tables).encode()
        if "library/lint_rules.json" not in s3.objects:
            s3.objects["library/lint_rules.json"] = json.dumps(RULES).encode()
        with mock.patch.dict(os.environ, ENV), mock.patch.object(assistant_worker, "_library", None):
            library, tables, rules = assistant_worker.load_library(s3)
        self.assertGreaterEqual(len(library), 12)
        worst = {"question": "q" * 2000, "editor_sql": "e" * 20000, "retry": {"sql": "s" * 20000, "error": "x" * 2000}}
        limit = common.MAX_INPUT_TOKENS * 3
        for engine in ("both", "browser", "athena"):
            request = assistant_worker.build_request(worst["question"], engine, worst["editor_sql"], worst["retry"],
                                                     library, tables, rules, "model-under-test")
            self.assertLessEqual(assistant_worker.request_size(request), limit, engine)
            for item in library:
                self.assertIn(item["text"], system_text(request))


# ----------------------------------------------------------------------------------------------- parse_answer

class ParseAnswerTest(unittest.TestCase):
    def test_the_answer_tools_input(self):
        self.assertEqual(assistant_worker.parse_answer(tool_reply("SELECT 1", "One.", "athena")),
                         {"sql": "SELECT 1", "explanation": "One.", "engine": "athena"})

    def test_a_reply_without_the_tool_call_gives_no_sql(self):
        for reply in (text_reply(), {"output": {"message": {"content": []}}}, {"output": {}}, {},
                      tool_reply(sql=""), tool_reply(sql="   "), tool_reply(sql=None)):
            with self.assertRaisesRegex(ValueError, "^The assistant gave no SQL$"):
                assistant_worker.parse_answer(reply)

    def test_another_tool_is_not_the_answer(self):
        reply = tool_reply()
        reply["output"]["message"]["content"][0]["toolUse"]["name"] = "other"
        with self.assertRaisesRegex(ValueError, "no SQL"):
            assistant_worker.parse_answer(reply)

    def test_text_before_the_tool_call_is_ignored(self):
        reply = tool_reply()
        reply["output"]["message"]["content"].insert(0, {"text": "Let me think."})
        self.assertEqual(assistant_worker.parse_answer(reply)["sql"], SQL)

    def test_the_tool_call_after_a_reasoning_block_is_the_answer(self):
        # thinking is always on: the reply carries its reasoning (or redacted reasoning) before the tool call
        for reasoning in ({"reasoningContent": {"reasoningText": {"text": "The user wants...", "signature": "sig"}}},
                          {"reasoningContent": {"redactedContent": b"opaque"}}):
            reply = tool_reply()
            reply["output"]["message"]["content"].insert(0, reasoning)
            with self.subTest(reasoning=list(reasoning["reasoningContent"])):
                self.assertEqual(assistant_worker.parse_answer(reply),
                                 {"sql": SQL, "explanation": "Counts the rows.", "engine": "both"})

    def test_the_tool_call_after_reasoning_and_text_is_the_answer(self):
        reply = tool_reply()
        reply["output"]["message"]["content"][:0] = [
            {"reasoningContent": {"reasoningText": {"text": "Think.", "signature": "sig"}}}, {"text": "Let me write it."}]
        self.assertEqual(assistant_worker.parse_answer(reply)["sql"], SQL)

    def test_reasoning_and_text_without_the_tool_call_give_no_sql(self):
        # (a reply of text alone, stopReason end_turn, is covered by test_a_reply_without_the_tool_call_gives_no_sql)
        reply = text_reply("I would count the rows.")
        reply["output"]["message"]["content"].insert(
            0, {"reasoningContent": {"reasoningText": {"text": "Think.", "signature": "sig"}}})
        self.assertEqual(reply["stopReason"], "end_turn")
        with self.assertRaisesRegex(ValueError, "^The assistant gave no SQL$"):
            assistant_worker.parse_answer(reply)

    def test_an_engine_outside_the_three_is_refused(self):
        with self.assertRaisesRegex(ValueError, "expected form"):
            assistant_worker.parse_answer(tool_reply(engine="postgres"))

    def test_one_trailing_semicolon_and_the_whitespace_around_it_are_dropped(self):
        for sql, expected in (("SELECT 1;", "SELECT 1"), ("SELECT 1 ;", "SELECT 1"), ("  SELECT 1\n;\n", "SELECT 1"),
                              ("SELECT 1\nORDER BY 1 ; ", "SELECT 1\nORDER BY 1"), ("SELECT 1", "SELECT 1"),
                              ("SELECT 1;;", "SELECT 1;"),  # only one: the rest is for the API's one-statement check
                              ("SELECT ';' AS x", "SELECT ';' AS x"), ("SELECT 1; SELECT 2", "SELECT 1; SELECT 2")):
            with self.subTest(sql=sql):
                self.assertEqual(assistant_worker.parse_answer(tool_reply(sql=sql))["sql"], expected)

    def test_a_semicolon_alone_is_no_sql(self):
        with self.assertRaisesRegex(ValueError, "^The assistant gave no SQL$"):
            assistant_worker.parse_answer(tool_reply(sql=" ; "))

    def test_a_reply_that_ran_out_of_tokens_is_a_cut_off_answer_even_with_a_tool_call_in_it(self):
        reply = tool_reply()
        reply["stopReason"] = "max_tokens"
        with self.assertRaises(ValueError) as caught:
            assistant_worker.parse_answer(reply)
        self.assertEqual(str(caught.exception), assistant_worker.CUT_OFF)
        self.assertEqual(assistant_worker.CUT_OFF, "The assistant's answer was cut off (it ran out of room); "
                                                    "try a narrower question")
        reply["stopReason"] = "end_turn"
        self.assertEqual(assistant_worker.parse_answer(reply)["sql"], SQL)

    def test_a_missing_explanation_is_empty(self):
        reply = tool_reply()
        del reply["output"]["message"]["content"][0]["toolUse"]["input"]["explanation"]
        self.assertEqual(assistant_worker.parse_answer(reply)["explanation"], "")


# ----------------------------------------------------------------------------------------------- handler

class HandlerTest(WorkerCase):
    def test_done(self):
        id = self.ask(editor_sql="SELECT 1")
        self.bedrock.hook = lambda: setattr(self, "t", self.t + 4.2)  # Bedrock takes 4.2 s
        self.run_worker(id)
        record = self.record(id)
        self.assertEqual(record["state"], "done")
        self.assertEqual(record["answer"], {"sql": SQL, "explanation": "Counts the rows.", "engine": "both"})
        self.assertEqual(record["usage"], {"input": 1000, "output": 500, "cache_read": 2000, "cache_write": 3000})
        self.assertEqual(record["cost_usd"], common.cost_usd("opus-5-5", record["usage"]))
        self.assertEqual(record["cost_usd"], COST)
        self.assertEqual((record["ms"], record["error"], record["model"]), (4200, None, "opus-5-5"))
        self.assertEqual((record["question"], record["engine"], record["editor_sql"], record["created"]),
                         (QUESTION, "both", "SELECT 1", "2026-12-03T12:00:00Z"))  # the API's fields are kept
        # the reservation (the most it could cost) is replaced by what it cost: charged once, released once
        self.assertEqual(self.month(), {"committed_micros": 29400, "spent_micros": 29400, "inflight": 0})
        self.assertTrue(self.no_ask_items())
        self.assertEqual(self.releases(), 1)  # one transaction: the ask# item deleted with the month's update
        # the record was written over the version read as pending, before the release
        self.assertEqual(self.s3.if_match, [None, self.pending_etag])
        # the Bedrock call: Opus' profile, the answer tool offered with auto choice, the question in the messages
        [call] = self.bedrock.calls
        self.assertEqual(call["modelId"], "opus-profile-under-test")
        self.assertEqual(call["toolConfig"]["toolChoice"], {"auto": {}})
        self.assertIn(QUESTION, question_text(call))
        self.assertIn("SELECT 1", question_text(call))  # the editor's SQL
        self.assertIn(QUERY_FILES["q01_gap_overview.sql"], system_text(call))  # the published library

    def test_the_month_moves_from_the_reservation_to_the_actual_cost(self):
        id = self.ask()
        self.assertEqual(self.month(), {"committed_micros": 540000, "inflight": 1})
        self.run_worker(id)
        self.assertEqual(self.month(), {"committed_micros": 29400, "spent_micros": 29400, "inflight": 0})

    def test_the_record_names_the_model_and_its_prices_apply(self):
        with mock.patch.dict(os.environ, {"MODEL": "sonnet-5-5"}):
            id = self.ask()
        self.run_worker(id)
        record = self.record(id)
        self.assertEqual(record["model"], "sonnet-5-5")
        self.assertEqual(self.bedrock.calls[0]["modelId"], "sonnet-profile-under-test")
        # Sonnet 5.5: 1000 x 2 + 500 x 10 + 2000 x 0.10 + 3000 x 2.50 = 14,700 millionths of a dollar
        self.assertEqual((record["cost_usd"], self.month()["spent_micros"]), (0.0147, 14700))

    def test_missing_cache_counts_are_zero(self):
        id = self.ask()
        self.bedrock.response = tool_reply(usage={"inputTokens": 10, "outputTokens": 5})
        self.run_worker(id)
        self.assertEqual(self.record(id)["usage"], {"input": 10, "output": 5, "cache_read": 0, "cache_write": 0})

    def test_a_retry_sends_the_previous_sql_and_error(self):
        first = self.ask()
        self.bedrock.response = tool_reply(sql="SELECT x FROM pairs")
        self.run_worker(first)
        second = self.ask(retry_of=first, error="line 1:8: Column 'x' cannot be resolved", engine="athena")
        self.bedrock.response = tool_reply(sql="SELECT pair_id FROM pairs", engine="athena")
        self.run_worker(second)
        text = question_text(self.bedrock.calls[1])
        self.assertIn("SELECT x FROM pairs", text)
        self.assertIn("line 1:8: Column 'x' cannot be resolved", text)
        self.assertIn("athena", text)
        self.assertEqual(self.record(second)["answer"]["sql"], "SELECT pair_id FROM pairs")

    def test_a_retry_whose_previous_record_is_gone_still_gets_its_error(self):
        id = self.ask(retry_of="20261203-" + "e" * 32, error="the error")
        self.run_worker(id)
        self.assertIn("the error", question_text(self.bedrock.calls[0]))
        self.assertEqual(self.record(id)["state"], "done")

    def test_bedrock_error(self):
        id = self.ask()
        self.bedrock.error = ClientError({"Error": {"Code": "ThrottlingException",
                                                    "Message": "Too many requests, please wait"}}, "Converse")
        self.run_worker(id, logs="WARNING")
        record = self.record(id)
        self.assertEqual(record["state"], "error")
        self.assertIn("Too many requests, please wait", record["error"])
        self.assertEqual((record["answer"], record["usage"], record["cost_usd"]), (None, None, None))
        # reservation released, nothing charged
        self.assertEqual(self.month(), {"committed_micros": 0, "spent_micros": 0, "inflight": 0})
        self.assertTrue(self.no_ask_items())

    def test_a_bedrock_error_does_not_show_an_arn(self):
        id = self.ask()
        message = ("User: arn:aws:sts::ACCOUNT:assumed-role/worker/fn is not authorized to perform: "
                   "bedrock:InvokeModel on resource: arn:aws:bedrock:us-east-2:ACCOUNT:"
                   "application-inference-profile/abc")
        self.bedrock.error = ClientError({"Error": {"Code": "AccessDeniedException", "Message": message}}, "Converse")
        self.run_worker(id, logs="WARNING")
        error = self.record(id)["error"]
        self.assertIn("is not authorized to perform", error)
        self.assertNotIn("arn:aws", error)
        self.assertNotIn("ACCOUNT", error)

    def test_a_bedrock_timeout_says_the_assistant_did_not_answer_in_time(self):
        id = self.ask()
        self.bedrock.error = ReadTimeoutError(endpoint_url="bedrock-runtime-endpoint")
        self.run_worker(id, logs="WARNING")
        self.assertEqual((self.record(id)["state"], self.record(id)["error"]),
                         ("error", "The assistant did not answer in time"))
        self.assertEqual(self.month(), {"committed_micros": 0, "spent_micros": 0, "inflight": 0})

    def test_no_tool_use(self):
        id = self.ask()
        self.bedrock.response = text_reply("I cannot write that query.")
        self.run_worker(id)
        record = self.record(id)
        self.assertEqual((record["state"], record["error"], record["answer"]), ("error", "The assistant gave no SQL",
                                                                                None))
        # Bedrock answered, so the call is charged: its tokens are in the record and the month
        self.assertEqual((record["usage"]["output"], record["cost_usd"]), (500, COST))
        self.assertEqual(self.month(), {"committed_micros": 29400, "spent_micros": 29400, "inflight": 0})
        self.assertTrue(self.no_ask_items())

    def test_an_answer_cut_off_by_the_token_limit_is_an_error_and_is_charged(self):
        id = self.ask()
        self.bedrock.response = {**tool_reply(sql="SELECT 1 FROM"), "stopReason": "max_tokens"}
        self.run_worker(id)
        record = self.record(id)
        self.assertEqual((record["state"], record["error"], record["answer"]),
                         ("error", assistant_worker.CUT_OFF, None))
        # the call's tokens are charged as for any answer: they are in the record and the month
        self.assertEqual((record["usage"]["output"], record["cost_usd"]), (500, COST))
        self.assertEqual(self.month(), {"committed_micros": 29400, "spent_micros": 29400, "inflight": 0})
        self.assertTrue(self.no_ask_items())

    def test_the_worker_never_calls_athena(self):
        for engine in ("both", "browser", "athena"):
            self.run_worker(self.ask(engine=engine))
        self.bedrock.error = RuntimeError("boom")
        self.run_worker(self.ask(), logs="WARNING")  # the Athena fake fails the test on any use, error paths too

    def test_a_question_no_longer_pending_is_left_alone(self):
        id = self.ask()
        self.now += timedelta(minutes=7)
        query_api.expire(self.api, id, self.now)  # the API gave up before the worker even started
        before = dict(self.s3.objects)
        self.run_worker(id, logs="WARNING")
        self.assertEqual(self.bedrock.calls, [])  # no money spent on a question nobody will read
        self.assertEqual(self.s3.objects, before)
        self.assertEqual(self.record(id)["error"], "The assistant did not answer in time")
        self.assertEqual(self.month(), {"committed_micros": 0, "spent_micros": 0, "inflight": 0})

    def test_a_finished_question_is_not_answered_twice(self):
        id = self.ask()
        self.run_worker(id)
        self.run_worker(id, logs="WARNING")  # a duplicate delivery
        self.assertEqual(len(self.bedrock.calls), 1)
        self.assertEqual(self.month(), {"committed_micros": 29400, "spent_micros": 29400, "inflight": 0})

    def test_a_missing_record_releases_the_reservation(self):
        id = self.ask()
        del self.s3.objects[common.record_key(id)]
        self.run_worker(id, logs="ERROR")
        self.assertEqual(self.bedrock.calls, [])
        self.assertEqual(self.month(), {"committed_micros": 0, "spent_micros": 0, "inflight": 0})

    def test_a_bad_event_does_nothing(self):
        for event in ({}, {"id": None}, {"id": "../../x"}, {"id": 7}):
            with self.assertLogs(level="ERROR"):
                self.assertIsNone(assistant_worker.handler(event, None, self.clients))
        self.assertEqual(self.bedrock.calls, [])

    # ---- the API gives up while the worker is busy (the races)

    def test_the_api_gave_up_during_the_call_the_worker_writes_nothing_and_charges_directly(self):
        id = self.ask()
        self.bedrock.hook = lambda: query_api.expire(self.api, id, self.now + timedelta(minutes=7))
        logs = self.run_worker(id, logs="WARNING")
        record = self.record(id)
        self.assertEqual((record["state"], record["error"], record["answer"], record["cost_usd"]),
                         ("error", "The assistant did not answer in time", None, None))  # the API's record stands
        self.assertEqual(len(self.s3.puts), 2)  # the ask's and the API's; the worker wrote nothing
        # the API released with nothing charged; the worker's real cost is added to the month directly
        self.assertEqual(self.month(), {"committed_micros": 29400, "spent_micros": 29400, "inflight": 0})
        self.assertEqual(self.releases(), 1)  # the API's release only: nothing released twice
        self.assertTrue(any(id in line and "no longer pending" in line for line in logs), logs)

    def test_the_api_released_but_has_not_written_its_error_yet(self):
        id = self.ask()
        self.bedrock.hook = lambda: common.release(self.table, id, 0)  # the API's first step; its write comes later
        self.run_worker(id, logs="WARNING")
        self.assertEqual(self.record(id)["state"], "done")  # the worker's put matched: its answer is the record
        # the API had released with nothing charged: the worker adds its cost, and nothing is released twice
        self.assertEqual(self.month(), {"committed_micros": 29400, "spent_micros": 29400, "inflight": 0})
        self.assertTrue(self.no_ask_items())

    def test_two_workers_for_one_question_both_pay_and_only_one_writes(self):
        id = self.ask()
        other = assistant_worker.handler
        self.bedrock.hook = lambda: other({"id": id}, None, {**self.clients, "bedrock": FakeBedrock()})
        self.run_worker(id, logs="WARNING")  # the inner one finishes first; the outer finds the record changed
        self.assertEqual(self.record(id)["state"], "done")
        self.assertEqual(self.month(), {"committed_micros": 58800, "spent_micros": 58800, "inflight": 0})

    # ---- failures of the worker itself: the reservation is always given back

    def test_a_failure_to_write_the_record_still_releases_the_reservation_with_the_cost(self):
        id = self.ask()
        with mock.patch.object(self.s3, "put_object", side_effect=client_error("InternalError", "PutObject")):
            self.run_worker(id, logs="ERROR")  # does not raise: a retry would answer (and bill) the question again
        self.assertEqual(self.record(id)["state"], "pending")
        self.assertEqual(self.month(), {"committed_micros": 29400, "spent_micros": 29400, "inflight": 0})
        self.assertTrue(self.no_ask_items())

    def test_an_unexpected_failure_before_the_call_gives_an_error_record_and_releases(self):
        id = self.ask()
        del self.s3.objects["library/tables.json"]  # the site's library is not published
        self.run_worker(id, logs="ERROR")
        record = self.record(id)
        self.assertEqual(record["state"], "error")
        self.assertEqual(record["error"], "The assistant failed unexpectedly; try again")
        self.assertEqual(self.bedrock.calls, [])
        self.assertEqual(self.month(), {"committed_micros": 0, "spent_micros": 0, "inflight": 0})

    def test_an_unknown_model_is_an_error_not_a_crash(self):
        id = self.ask()
        record = {**self.record(id), "model": "haiku-9"}
        self.s3.objects[common.record_key(id)] = json.dumps(record).encode()
        self.run_worker(id, logs="ERROR")
        self.assertEqual(self.record(id)["state"], "error")
        self.assertEqual(self.month(), {"committed_micros": 0, "spent_micros": 0, "inflight": 0})

    # ---- the deadline

    def slow_library(self, seconds):
        """The first read of the library takes `seconds` on the worker's clock (a slow bucket, a cold start)."""
        real_get = self.s3.get_object

        def get_object(**kw):
            if kw["Key"] == "library/index.json":
                self.t += seconds
            return real_get(**kw)
        self.s3.get_object = get_object

    def test_the_call_may_start_at_the_latest_moment_that_still_ends_inside_the_deadline(self):
        longest = assistant_worker.BEDROCK_CONNECT_TIMEOUT + assistant_worker.BEDROCK_READ_TIMEOUT
        self.assertEqual(assistant_worker.DEADLINE_SECONDS, 290)  # of the function's 300 s
        self.assertLess(longest, assistant_worker.DEADLINE_SECONDS)
        id = self.ask()
        self.slow_library(assistant_worker.DEADLINE_SECONDS - longest)  # exactly `longest` seconds are left
        self.run_worker(id)
        self.assertEqual(len(self.bedrock.calls), 1)
        self.assertEqual(self.record(id)["state"], "done")

    def test_the_worker_gives_up_when_there_is_no_time_left_for_the_call(self):
        longest = assistant_worker.BEDROCK_CONNECT_TIMEOUT + assistant_worker.BEDROCK_READ_TIMEOUT
        id = self.ask()
        self.slow_library(assistant_worker.DEADLINE_SECONDS - longest + 1)  # a second short
        self.run_worker(id, logs="WARNING")
        self.assertEqual(self.bedrock.calls, [])
        self.assertEqual((self.record(id)["state"], self.record(id)["error"]),
                         ("error", "The assistant did not answer in time"))
        self.assertEqual(self.month(), {"committed_micros": 0, "spent_micros": 0, "inflight": 0})

    def test_the_functions_own_clock_is_a_backstop_for_the_deadline(self):
        """The lambda context knows the real time left (the function's timeout may be set below 300 s): the call
        needs BEDROCK_CONNECT_TIMEOUT + BEDROCK_READ_TIMEOUT seconds, and the same margin as DEADLINE_SECONDS leaves
        of the 300 s (10 s) is kept back for the record and the money."""
        longest = assistant_worker.BEDROCK_CONNECT_TIMEOUT + assistant_worker.BEDROCK_READ_TIMEOUT
        margin = assistant_worker.FUNCTION_MARGIN_SECONDS
        self.assertEqual(margin, worker_function_timeout() - assistant_worker.DEADLINE_SECONDS)
        enough = Context((longest + margin) * 1000)
        id = self.ask()
        self.run_worker(id, context=enough)
        self.assertEqual((len(self.bedrock.calls), self.record(id)["state"]), (1, "done"))
        short = Context((longest + margin) * 1000 - 1)  # a millisecond short, with plenty left by the worker's clock
        id = self.ask()
        self.run_worker(id, logs="WARNING", context=short)
        self.assertEqual(len(self.bedrock.calls), 1)  # no second call
        self.assertEqual((self.record(id)["state"], self.record(id)["error"]),
                         ("error", "The assistant did not answer in time"))
        self.assertEqual(self.month(), {"committed_micros": common.micros(COST), "spent_micros": common.micros(COST),
                                        "inflight": 0})  # the second question cost nothing and gave its reservation back

    def test_the_context_never_extends_the_workers_own_deadline(self):
        longest = assistant_worker.BEDROCK_CONNECT_TIMEOUT + assistant_worker.BEDROCK_READ_TIMEOUT
        id = self.ask()
        self.slow_library(assistant_worker.DEADLINE_SECONDS - longest + 1)  # the worker's clock is a second short
        self.run_worker(id, logs="WARNING", context=Context(600_000))
        self.assertEqual(self.bedrock.calls, [])
        self.assertEqual(self.record(id)["error"], "The assistant did not answer in time")

    def test_a_request_larger_than_the_reservation_pays_for_is_refused_before_the_call(self):
        id = self.ask()
        big = {"id": "q99_big", "file": "q99_big.sql", "title": "Q99. Big"}
        self.s3.objects["library/index.json"] = json.dumps({"queries": [*INDEX["queries"], big]}).encode()
        self.s3.objects["library/q99_big.sql"] = ("-- Q99. Big\nSELECT 1\n" + "-- filler\n" * 20000).encode()
        self.run_worker(id, logs="ERROR")
        self.assertEqual(self.bedrock.calls, [])  # no call is made that could cost more than was reserved
        self.assertEqual(self.record(id)["state"], "error")
        self.assertIn("too large", self.record(id)["error"])
        self.assertEqual(self.month(), {"committed_micros": 0, "spent_micros": 0, "inflight": 0})

    # ---- the library

    def test_the_library_is_read_once_per_container(self):
        reads = []
        real_get = self.s3.get_object
        self.s3.get_object = lambda **kw: reads.append(kw["Key"]) or real_get(**kw)
        self.run_worker(self.ask())
        library_reads = [k for k in reads if k.startswith("library/")]
        self.assertEqual(sorted(library_reads), sorted(["library/index.json", "library/q01_gap_overview.sql",
                                                        "library/q02_gap_by_minute.sql", "library/tables.json",
                                                        "library/lint_rules.json"]))
        self.run_worker(self.ask())
        self.assertEqual([k for k in reads if k.startswith("library/")], library_reads)  # none again
        self.assertEqual(len(self.bedrock.calls), 2)

    def test_a_warm_container_reads_the_library_again_after_5_minutes(self):
        """`update.sh site` publishes a new library: a container that has one already picks it up within 5 minutes."""
        self.assertEqual(assistant_worker.LIBRARY_TTL_SECONDS, 300)
        reads = []
        real_get = self.s3.get_object
        self.s3.get_object = lambda **kw: reads.append(kw["Key"]) or real_get(**kw)
        index_reads = lambda: reads.count("library/index.json")  # noqa: E731
        self.run_worker(self.ask())
        self.assertEqual(index_reads(), 1)
        changed = QUERY_FILES["q01_gap_overview.sql"].replace("SELECT", "SELECT /* changed */", 1)
        self.s3.objects["library/q01_gap_overview.sql"] = changed.encode()   # only a query's SQL: index.json unchanged
        self.t += assistant_worker.LIBRARY_TTL_SECONDS - 1
        self.run_worker(self.ask())
        self.assertEqual(index_reads(), 1)                                   # still the copy it has
        self.assertNotIn("/* changed */", system_text(self.bedrock.calls[-1]))
        self.t += 1
        self.run_worker(self.ask())
        self.assertEqual(index_reads(), 2)                                   # 5 minutes: read again
        self.assertIn("/* changed */", system_text(self.bedrock.calls[-1]))
        self.run_worker(self.ask())
        self.assertEqual(index_reads(), 2)                                   # and kept for the next 5

    def test_the_library_is_read_from_the_data_bucket(self):
        buckets = []
        real_get = self.s3.get_object
        self.s3.get_object = lambda **kw: buckets.append(kw["Bucket"]) or real_get(**kw)
        self.run_worker(self.ask())
        self.assertEqual(set(buckets), {"bucket-under-test"})


# ----------------------------------------------------------------------------------------------- clients

class TimeoutsTest(unittest.TestCase):
    """The limits nest: the Bedrock call fits inside the worker's deadline, which is under the function's Timeout in
    infra/stack.yaml. (That the API outwaits the function is pinned in test_api.py; assistant.test.mjs pins only the
    page's own ANSWER_TIMEOUT_MS of 330_000.)"""

    def test_the_call_fits_inside_the_deadline_which_is_under_the_functions_timeout(self):
        connect, read = assistant_worker.BEDROCK_CONNECT_TIMEOUT, assistant_worker.BEDROCK_READ_TIMEOUT
        deadline, function_timeout = assistant_worker.DEADLINE_SECONDS, worker_function_timeout()
        self.assertEqual(function_timeout, 300)                           # infra/stack.yaml, AssistantWorker
        self.assertLess(deadline, function_timeout)
        # the margin the deadline leaves of the function's clock is the one the lambda-context backstop keeps back
        self.assertEqual(function_timeout - deadline, assistant_worker.FUNCTION_MARGIN_SECONDS)
        # connect + read fits inside the deadline with room to spare: the record and the library's S3 reads (and, on a
        # cold start, the imports and clients, which the lambda context counts) come before the call, and the call is
        # refused unless its whole connect + read still fits in what is left of the deadline
        self.assertGreaterEqual(deadline - (connect + read), 15)
        self.assertEqual((read, deadline), (270, 290))


class ClientsTest(unittest.TestCase):
    def test_the_bedrock_client_gives_up_before_the_deadline(self):
        config = assistant_worker.bedrock_config()
        self.assertEqual(config.read_timeout, assistant_worker.BEDROCK_READ_TIMEOUT)
        self.assertEqual(config.connect_timeout, assistant_worker.BEDROCK_CONNECT_TIMEOUT)
        self.assertEqual(config.retries["total_max_attempts"], 1)  # a retry could not finish inside the deadline
        self.assertLess(config.connect_timeout + config.read_timeout, assistant_worker.DEADLINE_SECONDS)

    def test_the_real_clients_are_made_once_per_container(self):
        fake = {"s3": FakeS3([]), "dynamodb": FakeTable(), "bedrock": FakeBedrock()}
        made = []
        with mock.patch.object(assistant_worker, "make_clients", lambda: made.append(1) or fake), \
                mock.patch.object(assistant_worker, "_clients", None), \
                mock.patch.dict(os.environ, ENV):
            for _ in range(2):
                with self.assertLogs(level="ERROR"):  # no such question: nothing to do, and the error is logged
                    assistant_worker.handler({"id": common.new_id(T0)}, None)
        self.assertEqual(made, [1])

    def test_the_cold_start_check_is_silent_when_this_boto3_can_send_ifmatch(self):
        import boto3
        client = boto3.client("s3", region_name="us-east-2", aws_access_key_id="test", aws_secret_access_key="test")
        with self.assertNoLogs(level="ERROR"):
            assistant_worker.check_conditional_writes(client)

    def test_an_old_boto3_without_ifmatch_is_logged_as_an_error_naming_its_version(self):
        import boto3

        class Shape:
            members = {"Bucket": None, "Key": None, "Body": None}  # put_object before IfMatch existed
        old = types.SimpleNamespace(meta=types.SimpleNamespace(service_model=types.SimpleNamespace(
            operation_model=lambda name: types.SimpleNamespace(input_shape=Shape))))
        with self.assertLogs(level="ERROR") as logs:
            assistant_worker.check_conditional_writes(old)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("boto3 " + boto3.__version__, logs.output[0])
        self.assertIn("IfMatch", logs.output[0])

    def test_the_real_clients_are_checked_once_when_they_are_made(self):
        env = {**ENV, "AWS_DEFAULT_REGION": "us-east-2", "AWS_ACCESS_KEY_ID": "test", "AWS_SECRET_ACCESS_KEY": "test"}
        with mock.patch.dict(os.environ, env), mock.patch.object(assistant_worker, "check_conditional_writes") as check:
            clients = assistant_worker.make_clients()
        check.assert_called_once_with(clients["s3"])

    def test_make_clients_builds_the_three_clients_with_their_timeouts(self):
        env = {**ENV, "AWS_DEFAULT_REGION": "us-east-2", "AWS_ACCESS_KEY_ID": "test", "AWS_SECRET_ACCESS_KEY": "test"}
        with mock.patch.dict(os.environ, env):
            clients = assistant_worker.make_clients()
        self.assertEqual(sorted(clients), ["bedrock", "dynamodb", "s3"])
        config = clients["bedrock"].meta.config
        self.assertEqual((config.read_timeout, config.connect_timeout),
                         (assistant_worker.BEDROCK_READ_TIMEOUT, assistant_worker.BEDROCK_CONNECT_TIMEOUT))
        self.assertEqual(clients["bedrock"].meta.service_model.service_name, "bedrock-runtime")
        self.assertEqual(clients["dynamodb"].name, "spend")


if __name__ == "__main__":
    unittest.main()
