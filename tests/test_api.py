"""Tests for the API function infra/api/query_api.py and its shared helpers infra/api/common.py.

The function is handed fake Athena, S3, DynamoDB and Lambda clients. The DynamoDB fake evaluates the condition and
update expressions the code sends (a missing attribute fails a comparison, ADD starts from zero, reserved words must
be aliased, floats are refused as boto3 refuses them), so the spend and rate-limit rules are exercised for real.

    .venv/bin/python -m unittest tests.test_api
"""
import base64
import io
import json
import os
import re
import sys
import types
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from botocore.exceptions import ClientError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "infra", "api"))

import common  # noqa: E402  (the Lambda package is flat: query_api.py imports common)
import query_api  # noqa: E402

ENV = {"WORKGROUP": "wg", "DATABASE": "db", "MAX_RUNNING": "2", "BUCKET": "bucket-under-test",
       "SPEND_TABLE": "spend", "WORKER_FUNCTION": "worker-fn", "CAP_USD": "50", "MODEL": "opus-5-5"}
T0 = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)
QID = "11111111-2222-3333-4444-555555555555"
TOO_MANY_STATEMENTS = "Only one SELECT, WITH, SHOW, DESCRIBE or EXPLAIN statement is allowed."
ASK = {"question": "How often is Kalshi's best bid above Polymarket's?", "engine": "both",
       "editor_sql": None, "retry_of": None, "error": None}
MONTH = "month#2026-12"


def client_error(code, op):
    return ClientError({"Error": {"Code": code, "Message": code}}, op)


# ----------------------------------------------------------------------------------------------- fakes

class InvalidRequestException(Exception):
    pass


class FakeAthena:
    exceptions = types.SimpleNamespace(InvalidRequestException=InvalidRequestException)

    def __init__(self, running_states=()):
        self.running_states = list(running_states)
        self.started = []
        self.stopped = []
        self.start_error = None

    def list_query_executions(self, **kw):
        return {"QueryExecutionIds": [f"id-{i}" for i in range(len(self.running_states))]}

    def batch_get_query_execution(self, QueryExecutionIds):
        return {"QueryExecutions": [{"Status": {"State": s}} for s in self.running_states]}

    def start_query_execution(self, **kw):
        if self.start_error:
            raise self.start_error
        self.started.append(kw)
        return {"QueryExecutionId": QID}

    def stop_query_execution(self, QueryExecutionId):
        self.stopped.append(QueryExecutionId)

    def get_query_execution(self, QueryExecutionId):
        return {"QueryExecution": {"WorkGroup": "wg", "Status": {"State": "SUCCEEDED"},
                                   "Statistics": {"DataScannedInBytes": 123, "TotalExecutionTimeInMillis": 456}}}

    def get_query_results(self, QueryExecutionId, MaxResults):
        return {"ResultSet": {"ResultSetMetadata": {"ColumnInfo": [{"Name": "n"}]},
                              "Rows": [{"Data": [{"VarCharValue": "n"}]}, {"Data": [{"VarCharValue": "7"}]}]}}


class FakeS3:
    def __init__(self, log):
        self.objects = {}
        self.puts = []
        self.log = log

    def put_object(self, Bucket, Key, Body, ContentType=None, **kw):
        self.log.append("s3.put")
        self.puts.append({"Bucket": Bucket, "Key": Key, "ContentType": ContentType})
        self.objects[Key] = Body

    def get_object(self, Bucket, Key, **kw):
        if Key not in self.objects:
            raise client_error("NoSuchKey", "GetObject")
        return {"Body": io.BytesIO(self.objects[Key])}


class FakeLambda:
    def __init__(self, log):
        self.calls = []
        self.error = None
        self.log = log

    def invoke(self, **kw):
        self.log.append("lambda.invoke")
        if self.error:
            raise self.error
        self.calls.append(kw)
        return {"StatusCode": 202}


RESERVED = {"ttl", "state", "name", "status", "time", "month", "year", "key", "value", "data"}


class Missing:
    """A comparison with an attribute the item lacks is false, as in DynamoDB."""

    def _no(self, other):
        return False
    __lt__ = __le__ = __gt__ = __ge__ = __eq__ = _no


class FakeTable:
    """A boto3 DynamoDB Table over a dict, evaluating the expression subset the API uses."""

    def __init__(self):
        self.items = {}
        self.updates = []
        self.page_size = 1000  # items read per scan page, before the filter

    @staticmethod
    def _check(expression, names, values):
        for word in re.findall(r"(?<![#:\w])[A-Za-z_]\w*", expression or ""):
            if word.lower() in RESERVED:
                raise ValueError(f"reserved word {word!r} must be aliased with #name")
        for v in (values or {}).values():
            if isinstance(v, float):
                raise TypeError("Float types are not supported; use int or Decimal")

    def _condition(self, expression, item, names, values):
        if not expression:
            return True

        def tokenize(m):
            if m.group("bw_name"):
                return f"item.get({names.get(m.group('bw_name'), m.group('bw_name'))!r}, '').startswith(" \
                       f"values[{m.group('bw_value')!r}])"
            if m.group("not_exists"):
                return f"({names.get(m.group('not_exists'), m.group('not_exists'))!r} not in item)"
            if m.group("exists"):
                return f"({names.get(m.group('exists'), m.group('exists'))!r} in item)"
            if m.group("value"):
                return f"values[{m.group('value')!r}]"
            if m.group("op"):
                return {"=": "==", "<>": "!="}.get(m.group("op"), m.group("op"))
            word = m.group("word")
            if word.isdigit():
                return word
            if word.upper() in ("AND", "OR", "NOT"):
                return word.lower()
            return f"attr({names.get(word, word)!r})"
        python = re.sub(r"begins_with\((?P<bw_name>[#\w]+),\s*(?P<bw_value>:\w+)\)"
                        r"|attribute_not_exists\((?P<not_exists>[#\w]+)\)|attribute_exists\((?P<exists>[#\w]+)\)"
                        r"|(?P<value>:\w+)|(?P<op><=|>=|<>|<|>|=)|(?P<word>#?\w+)", tokenize, expression)
        return bool(eval(python, {"__builtins__": {}},
                         {"item": item, "values": values or {}, "attr": lambda n: item.get(n, Missing())}))

    def _guard(self, pk, condition, names, values):
        self._check(condition, names, values)
        if not self._condition(condition, self.items.get(pk, {}), names or {}, values or {}):
            raise client_error("ConditionalCheckFailedException", "UpdateItem")

    def get_item(self, Key, ConsistentRead=False):
        item = self.items.get(Key["pk"])
        return {"Item": dict(item)} if item is not None else {}

    def put_item(self, Item, ConditionExpression=None, **kw):
        self._check(None, None, Item)
        self._guard(Item["pk"], ConditionExpression, kw.get("ExpressionAttributeNames"),
                    kw.get("ExpressionAttributeValues"))
        self.items[Item["pk"]] = dict(Item)

    def update_item(self, Key, UpdateExpression, ConditionExpression=None, ExpressionAttributeNames=None,
                    ExpressionAttributeValues=None, **kw):
        self._check(UpdateExpression, ExpressionAttributeNames, ExpressionAttributeValues)
        self._guard(Key["pk"], ConditionExpression, ExpressionAttributeNames, ExpressionAttributeValues)
        names, values = ExpressionAttributeNames or {}, ExpressionAttributeValues or {}
        item = self.items.setdefault(Key["pk"], {"pk": Key["pk"]})
        for verb, body in re.findall(r"\b(ADD|SET)\b(.*?)(?=\b(?:ADD|SET)\b|$)", UpdateExpression):
            for part in body.split(","):
                if verb == "ADD":
                    name, value = part.split()
                    name = names.get(name, name)
                    item[name] = item.get(name, 0) + values[value]
                else:
                    name, value = (p.strip() for p in part.split("="))
                    item[names.get(name, name)] = values[value]
        self.updates.append((Key["pk"], UpdateExpression))
        return {}

    def scan(self, FilterExpression=None, ExpressionAttributeNames=None, ExpressionAttributeValues=None,
             ExclusiveStartKey=None, **kw):
        """One page of up to page_size items, the filter applied after the page is read (as DynamoDB does)."""
        self._check(FilterExpression, ExpressionAttributeNames, ExpressionAttributeValues)
        keys = sorted(self.items)
        start = keys.index(ExclusiveStartKey["pk"]) + 1 if ExclusiveStartKey else 0
        page = keys[start:start + self.page_size]
        response = {"Items": [{"pk": k} for k in page if self._condition(
            FilterExpression, self.items[k], ExpressionAttributeNames or {}, ExpressionAttributeValues or {})]}
        if start + self.page_size < len(keys):
            response["LastEvaluatedKey"] = {"pk": page[-1]}
        return response

    def delete_item(self, Key, ConditionExpression=None, ReturnValues="NONE", **kw):
        self._guard(Key["pk"], ConditionExpression, kw.get("ExpressionAttributeNames"),
                    kw.get("ExpressionAttributeValues"))
        old = self.items.pop(Key["pk"], None)
        return {"Attributes": old} if ReturnValues == "ALL_OLD" and old is not None else {}


# ----------------------------------------------------------------------------------------------- base

class ApiCase(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, ENV)
        env.start()
        self.addCleanup(env.stop)
        self.now = T0
        clock = mock.patch.object(query_api, "utcnow", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.log = []
        self.athena, self.s3, self.table, self.lam = FakeAthena(), FakeS3(self.log), FakeTable(), FakeLambda(self.log)
        self.clients = {"athena": self.athena, "s3": self.s3, "dynamodb": self.table, "lambda_": self.lam}

    def call(self, method, path, query=None, body=None, encoded=False):
        event = {"rawPath": path, "requestContext": {"http": {"method": method}}, "queryStringParameters": query}
        if body is not None:
            raw = body if isinstance(body, str) else json.dumps(body)
            event["body"] = base64.b64encode(raw.encode()).decode() if encoded else raw
            event["isBase64Encoded"] = encoded
        r = query_api.handler(event, None, self.clients)
        self.assertEqual(r["headers"]["content-type"], "application/json")
        return r["statusCode"], json.loads(r["body"])

    def ask(self, **over):
        return self.call("POST", "/api/ask", body={**ASK, **over})

    def month(self):
        return self.table.items.get(MONTH, {})

    def record(self, id):
        return json.loads(self.s3.objects[common.record_key(id)])

    def assertNothingStarted(self):
        self.assertEqual((self.table.items, self.s3.objects, self.lam.calls), ({}, {}, []))


# ----------------------------------------------------------------------------------------------- common

class CommonTest(unittest.TestCase):
    def test_new_id_and_record_key(self):
        id = common.new_id(T0)
        self.assertRegex(id, r"^20261203-[0-9a-f]{32}$")
        self.assertNotEqual(id, common.new_id(T0))
        self.assertEqual(common.record_key(id), f"assistant/2026/12/03/{id}.json")

    def test_micros(self):
        self.assertEqual(common.micros(0.32), 320000)
        self.assertEqual(common.micros(0.0294), 29400)
        self.assertIsInstance(common.micros(50), int)

    def test_cost_usd_uses_each_price(self):
        usage = {"input": 1000, "output": 500, "cache_read": 2000, "cache_write": 3000}
        # Opus 5.5: 1000 x 4 + 500 x 20 + 2000 x 0.20 + 3000 x 5 = 29,400 millionths of a dollar
        self.assertEqual(common.cost_usd("opus-5-5", usage), 0.0294)
        # Sonnet 5.5: 1000 x 2 + 500 x 10 + 2000 x 0.10 + 3000 x 2.50 = 14,700
        self.assertEqual(common.cost_usd("sonnet-5-5", usage), 0.0147)
        self.assertEqual(common.cost_usd("opus-5-5", {"input": 10}), 0.00004)
        self.assertEqual(common.cost_usd("opus-5-5", {}), 0)

    def test_max_cost_is_both_maxima_at_the_uncached_input_price(self):
        self.assertEqual((common.MAX_INPUT_TOKENS, common.MAX_OUTPUT_TOKENS), (60000, 4000))
        self.assertEqual(common.max_cost_usd("opus-5-5"), 0.32)
        self.assertEqual(common.max_cost_usd("sonnet-5-5"), 0.16)


# ----------------------------------------------------------------------------------------------- queries

class QueryTest(ApiCase):
    def test_get_query_starts_read_only_query(self):
        code, body = self.call("GET", "/api/query", {"sql": "SELECT count(*) FROM books;"})
        self.assertEqual((code, body), (200, {"id": QID}))
        self.assertEqual(self.athena.started, [{"QueryString": "SELECT count(*) FROM books", "WorkGroup": "wg",
                                                "QueryExecutionContext": {"Database": "db"}}])

    def test_post_query_reads_json_body(self):
        code, body = self.call("POST", "/api/query", body={"sql": "  WITH t AS (SELECT 1) SELECT * FROM t;  "})
        self.assertEqual((code, body), (200, {"id": QID}))
        self.assertEqual(self.athena.started[0]["QueryString"], "WITH t AS (SELECT 1) SELECT * FROM t")
        self.assertEqual(self.athena.started[0]["WorkGroup"], "wg")

    def test_post_query_reads_a_base64_body(self):
        code, body = self.call("POST", "/api/query", body={"sql": "SELECT 2"}, encoded=True)
        self.assertEqual((code, body), (200, {"id": QID}))
        self.assertEqual(self.athena.started[0]["QueryString"], "SELECT 2")

    def test_post_query_rejects_bad_bodies(self):
        for body in ("not json", "[]", '"SELECT 1"', "{}", '{"sql": 5}', '{"sql": null}'):
            code, _ = self.call("POST", "/api/query", body=body)
            self.assertEqual(code, 400, body)
        code, _ = self.call("POST", "/api/query")  # no body at all
        self.assertEqual(code, 400)
        self.assertEqual(self.athena.started, [])

    def test_query_rejects_two_statements_and_writes(self):
        for sql in ("DROP TABLE x", "SELECT 1; SELECT 2", "CREATE TABLE x AS SELECT 1", "SELECT 1; DROP TABLE books",
                    ""):
            for code, body in (self.call("GET", "/api/query", {"sql": sql}),
                               self.call("POST", "/api/query", body={"sql": sql})):
                self.assertEqual((code, body), (400, {"error": TOO_MANY_STATEMENTS}), sql)
        self.assertEqual(self.athena.started, [])

    def test_query_limits_concurrent_queries(self):
        self.athena.running_states = ["RUNNING", "QUEUED"]
        for code, body in (self.call("GET", "/api/query", {"sql": "SELECT 1"}),
                           self.call("POST", "/api/query", body={"sql": "SELECT 1"})):
            self.assertEqual((code, body), (429, {"error": "2 queries are already running; try again shortly."}))
        self.athena.running_states = ["SUCCEEDED", "FAILED"]
        self.assertEqual(self.call("GET", "/api/query", {"sql": "SELECT 1"})[0], 200)

    def test_athena_rejection_is_a_400_with_its_message(self):
        self.athena.start_error = InvalidRequestException("line 1:8: Column 'x' cannot be resolved")
        self.assertEqual(self.call("POST", "/api/query", body={"sql": "SELECT x"}),
                         (400, {"error": "line 1:8: Column 'x' cannot be resolved"}))

    def test_status_results_and_cancel_are_unchanged(self):
        code, body = self.call("GET", "/api/status", {"id": QID})
        self.assertEqual((code, body), (200, {"state": "SUCCEEDED", "error": None, "scanned_bytes": 123, "ms": 456,
                                              "csv": f"/athena-results/{QID}.csv"}))
        self.assertEqual(self.call("GET", "/api/results", {"id": QID}),
                         (200, {"columns": ["n"], "rows": [["7"]], "truncated": False}))
        self.assertEqual(self.call("GET", "/api/cancel", {"id": QID}), (200, {"cancelled": QID}))
        self.assertEqual(self.athena.stopped, [QID])

    def test_ids_are_checked_and_unknown_endpoints_are_404(self):
        for id in ("../etc", "", "11111111-2222-3333-4444-55555555555G"):
            code, body = self.call("GET", "/api/status", {"id": id})
            self.assertEqual((code, body), (400, {"error": "missing or invalid id"}), id)
        self.assertEqual(self.call("GET", "/api/status", None)[0], 400)
        self.assertEqual(self.call("GET", "/api/nope", {"id": QID}), (404, {"error": "unknown endpoint"}))

    def test_a_status_from_another_workgroup_is_unknown(self):
        self.athena.get_query_execution = lambda QueryExecutionId: {"QueryExecution": {"WorkGroup": "other"}}
        self.assertEqual(self.call("GET", "/api/status", {"id": QID}), (404, {"error": "unknown query"}))

    def test_clients_are_made_once_per_container(self):
        made = []
        with mock.patch.object(query_api, "make_clients", lambda: made.append(1) or self.clients), \
                mock.patch.object(query_api, "_clients", None):
            for _ in range(2):
                r = query_api.handler({"rawPath": "/api/query", "queryStringParameters": {"sql": "SELECT 1"}}, None)
                self.assertEqual(r["statusCode"], 200)
        self.assertEqual(made, [1])

    def test_an_unexpected_failure_is_a_json_500(self):
        self.athena.list_query_executions = mock.Mock(side_effect=RuntimeError("boom"))
        with self.assertLogs(level="ERROR"):
            self.assertEqual(self.call("GET", "/api/query", {"sql": "SELECT 1"}), (500, {"error": "internal error"}))


# ----------------------------------------------------------------------------------------------- ask

class AskTest(ApiCase):
    def test_ask_happy_path(self):
        code, body = self.ask(editor_sql="SELECT 1", retry_of=None)
        self.assertEqual(code, 200)
        id = body["id"]
        self.assertEqual(set(body), {"id"})
        self.assertRegex(id, r"^20261203-[0-9a-f]{32}$")

        # the record is written first, then the worker is started with the id
        self.assertEqual(self.log, ["s3.put", "lambda.invoke"])
        self.assertEqual(self.s3.puts, [{"Bucket": "bucket-under-test", "Key": common.record_key(id),
                                         "ContentType": "application/json"}])
        rec = self.record(id)
        self.assertEqual((rec["id"], rec["state"], rec["question"], rec["engine"], rec["editor_sql"]),
                         (id, "pending", ASK["question"], "both", "SELECT 1"))
        self.assertEqual((rec["model"], rec["created"], rec["retry_of"], rec["retry_error"]),
                         ("opus-5-5", "2026-12-03T12:00:00Z", None, None))
        self.assertEqual([c["FunctionName"] for c in self.lam.calls], ["worker-fn"])
        self.assertEqual(self.lam.calls[0]["InvocationType"], "Event")
        self.assertEqual(json.loads(self.lam.calls[0]["Payload"]), {"id": id})

        # the reservation is the largest the call could cost
        reserved = common.micros(common.max_cost_usd("opus-5-5"))
        self.assertEqual(reserved, 320000)
        self.assertEqual(self.table.items[f"ask#{id}"]["max_micros"], reserved)
        self.assertEqual(self.month()["committed_micros"], reserved)
        self.assertEqual(self.month()["inflight"], 1)
        self.assertEqual(self.month().get("spent_micros", 0), 0)
        minute = self.table.items["minute#2026-12-03T12:00"]
        self.assertEqual(minute["asks"], 1)
        self.assertGreater(minute["ttl"], int(T0.timestamp()))
        self.assertGreater(self.table.items[f"ask#{id}"]["ttl"], int(T0.timestamp()))
        self.assertEqual(self.table.items[f"ask#{id}"]["asked_ms"], int(T0.timestamp() * 1000))  # for the sweep

    def test_a_retry_keeps_the_previous_id_and_error(self):
        first = self.ask()[1]["id"]
        code, body = self.ask(retry_of=first, error="line 1:8: Column 'x' cannot be resolved", engine="athena")
        self.assertEqual(code, 200)
        rec = self.record(body["id"])
        self.assertEqual((rec["retry_of"], rec["retry_error"], rec["engine"]),
                         (first, "line 1:8: Column 'x' cannot be resolved", "athena"))

    def test_ask_rate_limit(self):
        for _ in range(5):
            code, body = self.ask()
            self.assertEqual(code, 200)
            self.assertTrue(common.release(self.table, body["id"], 0, self.now))  # answered: none in flight
        code, body = self.ask()
        self.assertEqual(code, 429)
        self.assertIn("a minute", body["error"])
        self.assertEqual(len(self.lam.calls), 5)
        self.assertEqual(self.month()["committed_micros"], 0)  # the refused call reserved nothing
        self.now += timedelta(minutes=1)
        self.assertEqual(self.ask()[0], 200)

    def test_ask_two_in_flight(self):
        self.assertEqual(self.ask()[0], 200)
        self.assertEqual(self.ask()[0], 200)
        code, body = self.ask()
        self.assertEqual(code, 429)
        self.assertIn("2 questions", body["error"])
        self.assertEqual(len(self.lam.calls), 2)
        self.assertEqual((self.month()["inflight"], self.month()["committed_micros"]), (2, 640000))
        # one finishes, and the next goes through
        done = self.lam.calls[0]["Payload"]
        common.release(self.table, json.loads(done)["id"], 100000, self.now)
        self.assertEqual(self.ask()[0], 200)

    def test_ask_cap(self):
        self.table.items[MONTH] = {"pk": MONTH, "committed_micros": 49_900_000, "spent_micros": 49_500_000,
                                   "inflight": 0}
        code, body = self.ask()
        self.assertEqual(code, 402)
        self.assertEqual((body["cap_usd"], body["month_spent_usd"]), (50, 49.5))
        self.assertIn("budget", body["error"])
        self.assertEqual((self.s3.objects, self.lam.calls), ({}, []))
        self.assertEqual(self.month()["committed_micros"], 49_900_000)  # nothing reserved

    def test_ask_cap_allows_exactly_the_cap(self):
        self.table.items[MONTH] = {"pk": MONTH, "committed_micros": 49_680_000, "spent_micros": 49_000_000}
        self.assertEqual(self.ask()[0], 200)
        self.assertEqual(self.month()["committed_micros"], 50_000_000)
        self.assertEqual(self.ask()[0], 402)  # one more micro-dollar would not fit

    def test_ask_cap_wins_over_in_flight_in_the_message(self):
        self.table.items[MONTH] = {"pk": MONTH, "committed_micros": 49_900_000, "spent_micros": 49_000_000,
                                   "inflight": 2}
        self.assertEqual(self.ask()[0], 402)

    def test_ask_uses_the_configured_cap(self):
        with mock.patch.dict(os.environ, {"CAP_USD": "0.30"}):
            code, body = self.ask()
        self.assertEqual((code, body["cap_usd"]), (402, 0.3))  # a $0.32 reservation does not fit in $0.30

    def test_each_month_has_its_own_total(self):
        self.table.items[MONTH] = {"pk": MONTH, "committed_micros": 49_900_000, "spent_micros": 49_900_000}
        self.now = datetime(2027, 1, 1, 0, 0, 5, tzinfo=timezone.utc)
        code, body = self.ask()
        self.assertEqual(code, 200)
        self.assertEqual(self.table.items["month#2027-01"]["committed_micros"], 320000)
        self.assertRegex(body["id"], r"^20270101-")

    def test_bad_body(self):
        long_question = "x" * 2001
        bad = ["not json", "[]", "null", "{}",
               {**ASK, "question": long_question},
               {**ASK, "question": ""}, {**ASK, "question": "   "}, {**ASK, "question": 5},
               {**ASK, "engine": "duckdb"}, {**ASK, "engine": None}, {"question": "q"},
               {**ASK, "editor_sql": "x" * 20001}, {**ASK, "editor_sql": 5},
               {**ASK, "retry_of": "../../secret"}, {**ASK, "retry_of": 7},
               {**ASK, "error": "e" * 2001}, {**ASK, "error": 3}]
        for body in bad:
            code, answer = self.call("POST", "/api/ask", body=body)
            self.assertEqual(code, 400, body if isinstance(body, str) else {k: str(v)[:20] for k, v in body.items()})
            self.assertEqual(list(answer), ["error"])
        self.assertNothingStarted()

    def test_limits_of_the_body_are_inclusive(self):
        code, body = self.ask(question="x" * 2000, editor_sql="y" * 20000, error="e" * 2000,
                              retry_of="20261203-" + "a" * 32, engine="browser")
        self.assertEqual(code, 200)
        self.assertEqual(self.record(body["id"])["engine"], "browser")

    def test_ask_needs_post(self):
        self.assertEqual(self.call("GET", "/api/ask", {"question": "q"})[0], 405)
        self.assertNothingStarted()

    def test_a_base64_body_is_read(self):
        code, body = self.call("POST", "/api/ask", body=ASK, encoded=True)
        self.assertEqual(code, 200)
        self.assertEqual(self.record(body["id"])["question"], ASK["question"])

    def test_failure_to_start_the_worker_releases_the_reservation(self):
        self.lam.error = RuntimeError("throttled")
        with self.assertLogs(level="ERROR"):
            code, body = self.ask()
        self.assertEqual(code, 500)
        self.assertEqual((self.month()["committed_micros"], self.month()["inflight"],
                          self.month().get("spent_micros", 0)), (0, 0, 0))
        self.assertFalse([k for k in self.table.items if k.startswith("ask#")])
        [(key, rec)] = self.s3.objects.items()
        rec = json.loads(rec)
        self.assertEqual(rec["state"], "error")  # no orphan pending record

    def test_failure_to_write_the_record_releases_the_reservation(self):
        self.s3.put_object = mock.Mock(side_effect=client_error("InternalError", "PutObject"))
        with self.assertLogs(level="ERROR"):
            self.assertEqual(self.ask()[0], 500)
        self.assertEqual((self.month()["committed_micros"], self.month()["inflight"]), (0, 0))
        self.assertEqual(self.lam.calls, [])

    def test_failure_to_write_the_ask_item_gives_the_month_its_reservation_back(self):
        # release() finds no ask# item to delete, so the cleanup must reverse the month's reservation itself
        for _ in range(2):
            with mock.patch.object(self.table, "put_item",
                                   side_effect=client_error("InternalServerError", "PutItem")), \
                    self.assertLogs(level="ERROR"):
                self.assertEqual(self.ask()[0], 500)
            self.assertEqual((self.month()["committed_micros"], self.month()["inflight"]), (0, 0))
        self.assertEqual(self.lam.calls, [])
        self.assertEqual(self.ask()[0], 200)  # not locked out at "2 in flight"
        self.assertEqual((self.month()["committed_micros"], self.month()["inflight"]), (320000, 1))


# ----------------------------------------------------------------------------------------------- sweep

class SweepTest(ApiCase):
    """A question nobody polls is never timed out by /api/answer, so a refused ask first gives back the
    reservations of questions asked more than 5 minutes ago and tries once more."""

    def ask_id(self):
        code, body = self.ask()
        self.assertEqual(code, 200)
        return body["id"]

    def test_two_stale_asks_no_longer_block_a_new_ask(self):
        first, second = self.ask_id(), self.ask_id()
        self.assertEqual(self.ask()[0], 429)  # while they are fresh
        self.table.page_size = 1  # the sweep reads every page of the scan
        self.now += timedelta(minutes=6)  # never polled
        code, body = self.ask()
        self.assertEqual(code, 200)
        for id in (first, second):
            self.assertEqual((self.record(id)["state"], self.record(id)["error"]),
                             ("error", "The assistant did not answer in time"))
            self.assertNotIn(f"ask#{id}", self.table.items)
        self.assertIn(f"ask#{body['id']}", self.table.items)
        self.assertEqual((self.month()["committed_micros"], self.month()["inflight"],
                          self.month()["spent_micros"]), (320000, 1, 0))
        self.assertEqual(len(self.lam.calls), 3)

    def test_a_fresh_in_flight_ask_is_not_swept(self):
        first = self.ask_id()
        self.now += timedelta(minutes=6)
        second = self.ask_id()  # one place was free: nothing to sweep yet
        self.assertEqual(self.record(first)["state"], "pending")
        third_code, third = self.ask()  # refused at 2 in flight: only the 6-minute-old one is swept
        self.assertEqual(third_code, 200)
        self.assertEqual(self.record(first)["state"], "error")
        self.assertEqual(self.record(second)["state"], "pending")
        self.assertIn(f"ask#{second}", self.table.items)
        self.assertNotIn(f"ask#{first}", self.table.items)
        self.assertEqual((self.month()["committed_micros"], self.month()["inflight"]), (640000, 2))

    def test_nothing_is_swept_within_five_minutes(self):
        first, second = self.ask_id(), self.ask_id()
        self.now += timedelta(minutes=5)  # "more than 5 minutes" is the rule
        self.assertEqual(self.ask()[0], 429)
        self.assertEqual((self.record(first)["state"], self.record(second)["state"]), ("pending", "pending"))
        self.assertEqual((self.month()["committed_micros"], self.month()["inflight"]), (640000, 2))

    def test_the_sweep_never_overwrites_a_finished_record(self):
        first, second = self.ask_id(), self.ask_id()
        answer = {"sql": "SELECT 1", "explanation": "One.", "engine": "both"}
        done = {**self.record(first), "state": "done", "answer": answer, "ms": 900, "cost_usd": 0.02}
        self.s3.objects[common.record_key(first)] = json.dumps(done).encode()  # written, not yet released
        self.now += timedelta(minutes=6)
        self.assertEqual(self.ask()[0], 200)
        self.assertEqual(self.record(first), done)
        self.assertEqual(self.record(second)["state"], "error")
        self.assertEqual((self.month()["committed_micros"], self.month()["inflight"]), (320000, 1))

    def test_the_sweep_also_frees_a_cap_held_by_stale_reservations(self):
        stale = self.ask_id()
        self.table.items[MONTH].update(committed_micros=49_700_000, spent_micros=49_380_000)  # 0.32 is `stale`'s
        self.assertEqual(self.ask()[0], 402)  # while it is fresh the cap really is reached
        self.now += timedelta(minutes=6)
        self.assertEqual(self.ask()[0], 200)
        self.assertEqual(self.record(stale)["state"], "error")
        self.assertEqual((self.month()["committed_micros"], self.month()["spent_micros"], self.month()["inflight"]),
                         (49_700_000, 49_380_000, 1))

    def test_a_failing_sweep_does_not_break_the_ask(self):
        self.ask_id(), self.ask_id()
        self.now += timedelta(minutes=6)
        with mock.patch.object(self.table, "scan", side_effect=RuntimeError("no scan permission")), \
                self.assertLogs(level="ERROR"):
            code, body = self.ask()
        self.assertEqual(code, 429)  # as before the sweep existed
        self.assertEqual(self.month()["inflight"], 2)

    def test_a_stale_ask_whose_record_is_missing_is_still_released(self):
        first = self.ask_id()
        self.ask_id()
        del self.s3.objects[common.record_key(first)]
        self.now += timedelta(minutes=6)
        self.assertEqual(self.ask()[0], 200)
        self.assertNotIn(f"ask#{first}", self.table.items)
        self.assertNotIn(common.record_key(first), self.s3.objects)  # no record is invented


# ----------------------------------------------------------------------------------------------- release

class ReleaseTest(unittest.TestCase):
    def table_with_ask(self, id="20261203-" + "a" * 32, max_micros=320000):
        table = FakeTable()
        table.items["month#2026-12"] = {"pk": "month#2026-12", "committed_micros": 1_000_000 + max_micros,
                                        "spent_micros": 1_000_000, "inflight": 1}
        table.items[f"ask#{id}"] = {"pk": f"ask#{id}", "max_micros": max_micros, "ttl": 1}
        return table, id

    def test_release_is_idempotent(self):
        table, id = self.table_with_ask()
        self.assertTrue(common.release(table, id, 41_200, T0))
        self.assertFalse(common.release(table, id, 41_200, T0))
        self.assertFalse(common.release(table, id, 0, T0))
        self.assertEqual(table.items["month#2026-12"],
                         {"pk": "month#2026-12", "committed_micros": 1_041_200, "spent_micros": 1_041_200,
                          "inflight": 0})
        self.assertNotIn(f"ask#{id}", table.items)

    def test_release_with_nothing_charged_gives_the_whole_reservation_back(self):
        table, id = self.table_with_ask()
        common.release(table, id, 0, T0)
        self.assertEqual(table.items["month#2026-12"]["committed_micros"], 1_000_000)
        self.assertEqual(table.items["month#2026-12"]["spent_micros"], 1_000_000)

    def test_release_of_a_cost_above_the_reservation_adds_the_difference(self):
        table, id = self.table_with_ask(max_micros=320000)
        common.release(table, id, 350_000, T0)
        self.assertEqual((table.items["month#2026-12"]["committed_micros"],
                          table.items["month#2026-12"]["spent_micros"]), (1_350_000, 1_350_000))

    def test_release_charges_the_month_of_the_id_not_of_the_clock(self):
        table, id = self.table_with_ask()
        common.release(table, id, 100_000, datetime(2027, 1, 1, 0, 0, 1, tzinfo=timezone.utc))
        self.assertEqual(table.items["month#2026-12"]["spent_micros"], 1_100_000)
        self.assertNotIn("month#2027-01", table.items)

    def test_unknown_id_changes_nothing(self):
        table = FakeTable()
        self.assertFalse(common.release(table, "20261203-" + "b" * 32, 5, T0))
        self.assertEqual(table.items, {})

    def test_other_errors_are_not_swallowed(self):
        table, id = self.table_with_ask()
        table.delete_item = mock.Mock(side_effect=client_error("ProvisionedThroughputExceededException", "DeleteItem"))
        with self.assertRaises(ClientError):
            common.release(table, id, 0, T0)


# ----------------------------------------------------------------------------------------------- answer

class AnswerTest(ApiCase):
    def test_answer_pending(self):
        id = self.ask()[1]["id"]
        self.now += timedelta(seconds=299)
        code, body = self.call("GET", "/api/answer", {"id": id})
        self.assertEqual(code, 200)
        self.assertEqual(body, {"state": "pending", "answer": None, "error": None, "model": "opus-5-5", "ms": None,
                                "cost_usd": None, "month_spent_usd": 0, "cap_usd": 50})
        self.assertEqual(self.month()["inflight"], 1)

    def test_answer_done(self):
        id = self.ask()[1]["id"]
        answer = {"sql": "SELECT 1", "explanation": "One.", "engine": "both"}
        rec = {**self.record(id), "state": "done", "answer": answer, "ms": 4200, "cost_usd": 0.0412,
               "usage": {"input": 9000, "output": 150, "cache_read": 0, "cache_write": 0}}
        self.s3.objects[common.record_key(id)] = json.dumps(rec).encode()
        common.release(self.table, id, 41_200, self.now)
        code, body = self.call("GET", "/api/answer", {"id": id})
        self.assertEqual(code, 200)
        self.assertEqual(body, {"state": "done", "answer": answer, "error": None, "model": "opus-5-5", "ms": 4200,
                                "cost_usd": 0.0412, "month_spent_usd": 0.0412, "cap_usd": 50})

    def test_answer_error_from_the_worker(self):
        id = self.ask()[1]["id"]
        rec = {**self.record(id), "state": "error", "error": "The assistant gave no SQL"}
        self.s3.objects[common.record_key(id)] = json.dumps(rec).encode()
        code, body = self.call("GET", "/api/answer", {"id": id})
        self.assertEqual((code, body["state"], body["error"], body["answer"]), (200, "error",
                                                                                "The assistant gave no SQL", None))

    def test_answer_pending_times_out(self):
        id = self.ask()[1]["id"]
        self.now += timedelta(minutes=5, seconds=1)
        code, body = self.call("GET", "/api/answer", {"id": id})
        self.assertEqual(code, 200)
        self.assertEqual((body["state"], body["error"], body["answer"]), ("error",
                                                                         "The assistant did not answer in time", None))
        # the reservation was released: nothing charged, nothing in flight, the ask item gone
        self.assertEqual((self.month()["committed_micros"], self.month()["inflight"],
                          self.month()["spent_micros"]), (0, 0, 0))
        self.assertNotIn(f"ask#{id}", self.table.items)
        # the record says so too, and polling again neither changes it nor releases twice
        self.assertEqual((self.record(id)["state"], self.record(id)["error"]),
                         ("error", "The assistant did not answer in time"))
        self.assertEqual(self.call("GET", "/api/answer", {"id": id}), (code, body))
        self.assertEqual((self.month()["committed_micros"], self.month()["inflight"]), (0, 0))

    def test_a_timeout_that_loses_to_the_worker_returns_the_workers_record(self):
        id = self.ask()[1]["id"]
        answer = {"sql": "SELECT 1", "explanation": "One.", "engine": "both"}
        done = {**self.record(id), "state": "done", "answer": answer, "ms": 1, "cost_usd": 0.01}
        self.now += timedelta(minutes=6)
        real_get = self.s3.get_object
        reads = []

        def get_object(**kw):
            reads.append(1)
            if len(reads) == 2:  # the worker finishes between our two reads: it wrote the record and released first
                self.s3.objects[common.record_key(id)] = json.dumps(done).encode()
            return real_get(**kw)
        self.s3.get_object = get_object
        common.release(self.table, id, 10_000, self.now)
        code, body = self.call("GET", "/api/answer", {"id": id})
        self.assertEqual((code, body["state"], body["answer"]), (200, "done", answer))
        self.assertEqual(self.month()["spent_micros"], 10_000)  # charged once, by the worker

    def test_answer_unknown_id(self):
        code, body = self.call("GET", "/api/answer", {"id": "20261203-" + "c" * 32})
        self.assertEqual((code, body), (404, {"error": "unknown question"}))

    def test_answer_bad_id(self):
        for id in (None, "", "../../x", "20261203-abc", QID, "20261203-" + "C" * 32):
            code, body = self.call("GET", "/api/answer", {"id": id} if id is not None else None)
            self.assertEqual((code, body), (400, {"error": "missing or invalid id"}), id)

    def test_answer_reads_only_its_own_record(self):
        id = self.ask()[1]["id"]
        gets = []
        real_get = self.s3.get_object
        self.s3.get_object = lambda **kw: gets.append(kw) or real_get(**kw)
        self.call("GET", "/api/answer", {"id": id})
        self.assertEqual(gets, [{"Bucket": "bucket-under-test", "Key": common.record_key(id)}])


if __name__ == "__main__":
    unittest.main()
