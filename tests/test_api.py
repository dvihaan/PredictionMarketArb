"""Tests for the API function infra/api/query_api.py and its shared helpers infra/api/common.py.

The function is handed fake Athena, S3, DynamoDB and Lambda clients. The DynamoDB fake evaluates the condition and
update expressions the code sends (a missing attribute fails a comparison, ADD starts from zero, reserved words must
be aliased, floats are refused as boto3 refuses them), so the spend and rate-limit rules are exercised for real.

    .venv/bin/python -m unittest tests.test_api
"""
import base64
import hashlib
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
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "infra", "api"))

import common  # noqa: E402  (the Lambda package is flat: query_api.py imports common)
import query_api  # noqa: E402
from tests.test_infra import template  # noqa: E402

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


def worker_function_timeout():
    """The AssistantWorker function's Timeout in infra/stack.yaml, in seconds: what the worker's and the API's
    timeouts are measured against."""
    return template()["Resources"]["AssistantWorker"]["Properties"]["Timeout"]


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
    """Objects with an ETag that is the MD5 of the body (as S3's is, for a plain upload); put_object honours IfMatch
    as S3 does: a mismatch is a ClientError PreconditionFailed, and no such object is NoSuchKey."""

    def __init__(self, log):
        self.objects = {}
        self.puts = []
        self.if_match = []  # the IfMatch of each put, in step with `puts` (None for an unconditional one)
        self.log = log

    def etag(self, Key):
        return '"%s"' % hashlib.md5(self.objects[Key], usedforsecurity=False).hexdigest()

    def put_object(self, Bucket, Key, Body, ContentType=None, IfMatch=None, **kw):
        self.log.append("s3.put")
        if IfMatch is not None:
            if Key not in self.objects:
                raise client_error("NoSuchKey", "PutObject")
            if IfMatch != self.etag(Key):
                raise client_error("PreconditionFailed", "PutObject")
        self.puts.append({"Bucket": Bucket, "Key": Key, "ContentType": ContentType})
        self.if_match.append(IfMatch)
        self.objects[Key] = Body

    def get_object(self, Bucket, Key, **kw):
        if Key not in self.objects:
            raise client_error("NoSuchKey", "GetObject")
        return {"Body": io.BytesIO(self.objects[Key]), "ETag": self.etag(Key)}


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
    """A boto3 DynamoDB Table over a dict, evaluating the expression subset the API uses. Its `meta.client` has
    transact_write_items (TransactWriteItems as the client of a boto3 resource takes it: plain Python values): every
    item's condition is checked first, and then either all the writes happen or, when one condition fails, none, and a
    TransactionCanceledException carries each item's reason in CancellationReasons, as DynamoDB sends them.
    `transactions` lists each transaction asked for (the kinds of its items, in order); `conflicts` is how many of the
    next transactions are cancelled for a TransactionConflict (another transaction on the same items)."""

    name = "spend"

    def __init__(self):
        self.items = {}
        self.updates = []
        self.page_size = 1000  # items read per scan page, before the filter
        self.transactions = []
        self.conflicts = 0
        # through the table at each call, so a test can patch the table's transact_write_items
        self.meta = types.SimpleNamespace(client=types.SimpleNamespace(
            transact_write_items=lambda **kw: self.transact_write_items(**kw)))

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

    def _holds(self, pk, condition, names, values):
        self._check(condition, names, values)
        return self._condition(condition, self.items.get(pk, {}), names or {}, values or {})

    def _guard(self, pk, condition, names, values):
        if not self._holds(pk, condition, names, values):
            raise client_error("ConditionalCheckFailedException", "UpdateItem")

    def get_item(self, Key, ConsistentRead=False):
        item = self.items.get(Key["pk"])
        return {"Item": dict(item)} if item is not None else {}

    def put_item(self, Item, ConditionExpression=None, **kw):
        self._check(None, None, Item)
        self._guard(Item["pk"], ConditionExpression, kw.get("ExpressionAttributeNames"),
                    kw.get("ExpressionAttributeValues"))
        self.items[Item["pk"]] = dict(Item)

    def transact_write_items(self, TransactItems, **kw):
        kinds = []
        for entry in TransactItems:
            [(kind, body)] = entry.items()
            if kind not in ("Put", "Update", "Delete", "ConditionCheck") or body.get("TableName") != self.name:
                raise client_error("ValidationException", "TransactWriteItems")
            kinds.append((kind, body["Item"]["pk"] if kind == "Put" else body["Key"]["pk"], body))
        self.transactions.append([kind for kind, _, _ in kinds])
        if len({pk for _, pk, _ in kinds}) != len(kinds):  # DynamoDB refuses two actions on one item
            raise client_error("ValidationException", "TransactWriteItems")
        if self.conflicts:
            self.conflicts -= 1
            reasons = [{"Code": "TransactionConflict", "Message": "Transaction is ongoing for the item"}
                       for _ in kinds]
        else:
            reasons = [{"Code": "None"} if self._holds(pk, body.get("ConditionExpression"),
                                                       body.get("ExpressionAttributeNames"),
                                                       body.get("ExpressionAttributeValues"))
                       else {"Code": "ConditionalCheckFailed", "Message": "The conditional request failed"}
                       for _, pk, body in kinds]
        if any(r["Code"] != "None" for r in reasons):
            raise ClientError({"Error": {"Code": "TransactionCanceledException",
                                         "Message": "Transaction cancelled, please refer cancellation reasons for "
                                                    "specific reasons [%s]" % ", ".join(r["Code"] for r in reasons)},
                               "CancellationReasons": reasons}, "TransactWriteItems")
        before = {pk: dict(item) for pk, item in self.items.items()}
        try:
            for kind, pk, body in kinds:
                names, values = body.get("ExpressionAttributeNames"), body.get("ExpressionAttributeValues")
                if kind == "Put":
                    self._check(None, None, body["Item"])
                    self.items[pk] = dict(body["Item"])
                elif kind == "Update":
                    self._update(pk, body["UpdateExpression"], names, values)
                elif kind == "Delete":
                    self.items.pop(pk, None)
        except Exception:
            self.items = before  # all or nothing
            raise
        return {}

    def update_item(self, Key, UpdateExpression, ConditionExpression=None, ExpressionAttributeNames=None,
                    ExpressionAttributeValues=None, **kw):
        self._check(UpdateExpression, ExpressionAttributeNames, ExpressionAttributeValues)
        self._guard(Key["pk"], ConditionExpression, ExpressionAttributeNames, ExpressionAttributeValues)
        self._update(Key["pk"], UpdateExpression, ExpressionAttributeNames, ExpressionAttributeValues)
        return {}

    def _update(self, pk, UpdateExpression, ExpressionAttributeNames, ExpressionAttributeValues):
        self._check(UpdateExpression, ExpressionAttributeNames, ExpressionAttributeValues)
        names, values = ExpressionAttributeNames or {}, ExpressionAttributeValues or {}
        item = self.items.setdefault(pk, {"pk": pk})
        for verb, body in re.findall(r"\b(ADD|SET)\b(.*?)(?=\b(?:ADD|SET)\b|$)", UpdateExpression):
            for part in body.split(","):
                if verb == "ADD":
                    name, value = part.split()
                    name = names.get(name, name)
                    item[name] = item.get(name, 0) + values[value]
                else:
                    name, value = (p.strip() for p in part.split("="))
                    item[names.get(name, name)] = values[value]
        self.updates.append((pk, UpdateExpression))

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

    def test_max_cost_is_both_maxima_with_input_at_the_higher_of_the_input_and_cache_write_prices(self):
        # the output maximum has room for the model's thinking, which counts toward it
        self.assertEqual((common.MAX_INPUT_TOKENS, common.MAX_OUTPUT_TOKENS), (60000, 12000))
        # a first call writes the cache, so every input token may cost the cache-write price:
        # Opus 5.5: 60,000 x 5.00 + 12,000 x 20.00 = 540,000 millionths of a dollar
        self.assertEqual(common.max_cost_usd("opus-5-5"), 0.54)
        # Sonnet 5.5: 60,000 x 2.50 + 12,000 x 10.00 = 270,000
        self.assertEqual(common.max_cost_usd("sonnet-5-5"), 0.27)
        # a model whose uncached input is the dearer one is priced at that
        prices = {"input": 3.00, "output": 10.00, "cache_write": 1.00, "cache_read": 0.10}
        with mock.patch.dict(common.PRICES, {"made-up": prices}):
            self.assertEqual(common.max_cost_usd("made-up"), 0.3)  # 60,000 x 3.00 + 12,000 x 10.00


class RecordIoTest(unittest.TestCase):
    """common.read_record and common.put_record: the ETag a record is read with is what a conditional write checks."""

    ID = "20261203-" + "d" * 32

    def setUp(self):
        self.s3 = FakeS3([])
        self.record = {"id": self.ID, "state": "pending"}

    def test_read_gives_the_record_and_its_etag(self):
        self.assertEqual(common.read_record(self.s3, "b", self.ID), (None, None))
        common.put_record(self.s3, "b", self.record)
        record, etag = common.read_record(self.s3, "b", self.ID)
        self.assertEqual((record, etag), (self.record, self.s3.etag(common.record_key(self.ID))))
        self.assertEqual(self.s3.puts, [{"Bucket": "b", "Key": common.record_key(self.ID),
                                         "ContentType": "application/json"}])

    def test_a_conditional_put_writes_only_over_the_version_that_was_read(self):
        common.put_record(self.s3, "b", self.record)
        _, etag = common.read_record(self.s3, "b", self.ID)
        self.assertTrue(common.put_record(self.s3, "b", {**self.record, "state": "done"}, if_match=etag))
        self.assertEqual(self.s3.if_match, [None, etag])
        # the same ETag again no longer matches: nothing is written, and the caller is told
        self.assertFalse(common.put_record(self.s3, "b", {**self.record, "state": "error"}, if_match=etag))
        self.assertEqual(common.read_record(self.s3, "b", self.ID)[0]["state"], "done")

    def test_a_write_in_progress_by_someone_else_counts_as_lost(self):
        self.s3.put_object = mock.Mock(side_effect=client_error("ConditionalRequestConflict", "PutObject"))
        self.assertFalse(common.put_record(self.s3, "b", self.record, if_match='"x"'))

    def test_other_errors_are_not_swallowed(self):
        self.s3.put_object = mock.Mock(side_effect=client_error("InternalError", "PutObject"))
        with self.assertRaises(ClientError):
            common.put_record(self.s3, "b", self.record, if_match='"x"')
        with self.assertRaises(ClientError):  # an unconditional write has no "lost" outcome either
            common.put_record(self.s3, "b", self.record)
        self.s3.get_object = mock.Mock(side_effect=client_error("AccessDenied", "GetObject"))
        with self.assertRaises(ClientError):
            common.read_record(self.s3, "b", self.ID)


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

    def test_query_accepts_leading_comments_before_the_keyword(self):
        for sql in ("-- what this does\nSELECT 1", "/* a note */ WITH t AS (SELECT 1) SELECT * FROM t",
                    "  \n-- one\n-- two\r\n/* three\n   lines */\n\tselect 2", "/**/SHOW TABLES", "--\nDESCRIBE pairs",
                    "/* -- inside */ EXPLAIN SELECT 1", "-- x\nSELECT 3;"):
            for code, body in (self.call("GET", "/api/query", {"sql": sql}),
                               self.call("POST", "/api/query", body={"sql": sql})):
                self.assertEqual((code, body), (200, {"id": QID}), sql)
        # the SQL goes to Athena as written (but for the final ;), comments and all
        self.assertEqual(self.athena.started[0]["QueryString"], "-- what this does\nSELECT 1")
        self.assertEqual(self.athena.started[-1]["QueryString"], "-- x\nSELECT 3")

    def test_query_still_refuses_what_hides_behind_a_comment(self):
        for sql in ("-- a comment\nSELECT 1; SELECT 2", "-- looks harmless\nINSERT INTO pairs SELECT * FROM pairs",
                    "/* SELECT */ DROP TABLE x", "/* unclosed SELECT 1", "-- SELECT 1", "SELECT 1; -- done\n",
                    "-- note; with a semicolon\nSELECT 1", "SELECT 1 /* ; */ FROM t", "/* x */ CREATE TABLE y AS SELECT 1",
                    "--\n--\n", "/* */"):
            for code, body in (self.call("GET", "/api/query", {"sql": sql}),
                               self.call("POST", "/api/query", body={"sql": sql})):
                self.assertEqual((code, body), (400, {"error": TOO_MANY_STATEMENTS}), sql)
        self.assertEqual(self.athena.started, [])

    def test_a_carriage_return_ends_a_line_comment_as_it_does_for_athena(self):
        """Trino ends a -- comment at \\r as well as \\n: what follows a \\r is a statement to Athena, never a comment that
        runs on to a later SELECT."""
        for sql in ("-- x\rDROP TABLE t /*\nSELECT 1 */", "-- x\rUNLOAD (SELECT 1) TO 's3://b/p' WITH (format='TEXTFILE')",
                    "/* a note */\rINSERT INTO pairs SELECT * FROM pairs", "-- x\r\nDROP TABLE t /*\nSELECT 1 */",
                    "-- x\rCREATE TABLE y AS SELECT 1 -- \nSELECT 2",
                    "-- x\rUNLOAD (SELECT 1) TO 's3://b/p' WITH (format='TEXTFILE') /*\nSELECT 1 */"):
            for code, body in (self.call("GET", "/api/query", {"sql": sql}),
                               self.call("POST", "/api/query", body={"sql": sql})):
                self.assertEqual((code, body), (400, {"error": TOO_MANY_STATEMENTS}), repr(sql))
        self.assertEqual(self.athena.started, [])
        for sql in ("-- why this query\r\nSELECT 1", "-- why\rSELECT 1", "/* note */\r\nWITH t AS (SELECT 1) SELECT * FROM t"):
            code, body = self.call("POST", "/api/query", body={"sql": sql})
            self.assertEqual((code, body), (200, {"id": QID}), repr(sql))
        self.assertEqual(self.athena.started[0]["QueryString"], "-- why this query\r\nSELECT 1")

    def test_explain_analyze_is_refused_because_it_runs_its_statement(self):
        """EXPLAIN ANALYZE executes the statement it explains, so an UNLOAD inside it would write files: refused, as any
        statement that is not allowed is; plain EXPLAIN stays."""
        for sql in ("EXPLAIN ANALYZE SELECT 1", "explain  analyze verbose SELECT 1",
                    "EXPLAIN /* c */ ANALYZE UNLOAD (SELECT 1) TO 's3://b/x/' WITH (format='TEXTFILE')",
                    "-- c\nEXPLAIN\nANALYZE SELECT 1"):
            for code, body in (self.call("GET", "/api/query", {"sql": sql}),
                               self.call("POST", "/api/query", body={"sql": sql})):
                self.assertEqual((code, body), (400, {"error": TOO_MANY_STATEMENTS}), sql)
        self.assertEqual(self.athena.started, [])
        for sql in ("EXPLAIN SELECT 1", "EXPLAIN (TYPE DISTRIBUTED) SELECT 1", "SELECT 'explain analyze' AS x"):
            code, body = self.call("POST", "/api/query", body={"sql": sql})
            self.assertEqual((code, body), (200, {"id": QID}), sql)
        self.assertEqual([s["QueryString"] for s in self.athena.started],
                         ["EXPLAIN SELECT 1", "EXPLAIN (TYPE DISTRIBUTED) SELECT 1", "SELECT 'explain analyze' AS x"])

    def test_a_text_of_many_comments_is_judged_quickly(self):
        import time
        started = time.monotonic()
        for sql in ("/* */ " * 4000 + "DROP TABLE x", "-- x\n" * 4000 + "DROP TABLE x", "/*" * 8000):
            self.assertIsNone(query_api.READ_ONLY.match(sql))
        self.assertTrue(query_api.READ_ONLY.match("/* */ " * 4000 + "SELECT 1"))
        self.assertLess(time.monotonic() - started, 2)  # linear: no backtracking into the comments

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
                                              "csv": f"/athena-results/{QID}.csv",
                                              "output": f"/athena-results/{QID}.csv"}))
        self.assertEqual(self.call("GET", "/api/results", {"id": QID}),
                         (200, {"columns": ["n"], "rows": [["7"]], "truncated": False}))
        self.assertEqual(self.call("GET", "/api/cancel", {"id": QID}), (200, {"cancelled": QID}))
        self.assertEqual(self.athena.stopped, [QID])

    def test_status_names_the_file_athena_wrote(self):
        """A SELECT's result is a CSV; SHOW and DESCRIBE are written as tab-separated text (.txt). Only the file name of
        Athena's OutputLocation is passed on: the location names the bucket."""
        def status(location):
            execution = {"WorkGroup": "wg", "Status": {"State": "SUCCEEDED"}, "Statistics": {}}
            if location is not None:
                execution["ResultConfiguration"] = {"OutputLocation": location}
            self.athena.get_query_execution = lambda QueryExecutionId: {"QueryExecution": execution}
            code, body = self.call("GET", "/api/status", {"id": QID})
            self.assertEqual(code, 200)
            self.assertNotIn("bucket-under-test", json.dumps(body))
            return body["csv"], body["output"]
        csv, txt = f"/athena-results/{QID}.csv", f"/athena-results/{QID}.txt"
        self.assertEqual(status(f"s3://bucket-under-test/athena-results/{QID}.csv"), (csv, csv))
        self.assertEqual(status(f"s3://bucket-under-test/athena-results/{QID}.txt"), (None, txt))
        self.assertEqual(status(None), (csv, csv))                          # not named yet: the CSV's path
        for odd in (f"s3://bucket-under-test/elsewhere/{QID}.csv", f"s3://bucket-under-test/athena-results/{QID}.json",
                    "s3://bucket-under-test/athena-results/22222222-2222-3333-4444-555555555555.csv",
                    f"s3://bucket-under-test/athena-results/x/{QID}.csv"):
            self.assertEqual(status(odd), (None, None), odd)                # not this query's file: no path at all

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
        self.assertEqual(reserved, 540000)
        self.assertEqual(self.table.items[f"ask#{id}"]["max_micros"], reserved)
        self.assertEqual(self.month()["committed_micros"], reserved)
        self.assertEqual(self.month()["inflight"], 1)
        self.assertEqual(self.month().get("spent_micros", 0), 0)
        minute = self.table.items["minute#2026-12-03T12:00"]
        self.assertEqual(minute["asks"], 1)
        self.assertGreater(minute["ttl"], int(T0.timestamp()))
        # the ask item outlives any month, so a sweep can still find an abandoned question
        self.assertEqual(query_api.ASK_ITEM_TTL, timedelta(days=40))
        self.assertEqual(self.table.items[f"ask#{id}"]["ttl"], int((T0 + timedelta(days=40)).timestamp()))
        self.assertEqual(self.table.items[f"ask#{id}"]["asked_ms"], int(T0.timestamp() * 1000))  # for the sweep
        # the month's reservation and the ask# item are one transaction: both are written or neither is
        self.assertEqual(self.table.transactions, [["Update", "Put"]])

    def test_a_reservation_cancelled_by_a_conflict_with_another_transaction_is_tried_again(self):
        self.table.conflicts = 2  # two asks at once: DynamoDB cancels one transaction on the month while the other runs
        with mock.patch.object(common.time, "sleep") as pauses:
            code, body = self.ask()
        self.assertEqual(code, 200)
        self.assertEqual(len(self.table.transactions), 3)
        self.assertEqual(len(pauses.call_args_list), 2)
        self.assertEqual((self.month()["committed_micros"], self.month()["inflight"]), (540000, 1))
        self.assertIn(f"ask#{body['id']}", self.table.items)

    def test_a_reservation_whose_transaction_fails_reserves_nothing(self):
        failure = client_error("InternalServerError", "TransactWriteItems")
        for _ in range(2):
            with mock.patch.object(self.table, "transact_write_items", side_effect=failure), \
                    self.assertLogs(level="ERROR"):
                self.assertEqual(self.ask()[0], 500)
        self.assertEqual(self.month(), {})  # the minute's count only: no reservation, no place taken, no ask# item
        self.assertFalse([k for k in self.table.items if k.startswith("ask#")])
        self.assertEqual((self.lam.calls, self.s3.objects), ([], {}))
        self.assertEqual(self.ask()[0], 200)  # not locked out at "2 in flight"
        self.assertEqual((self.month()["committed_micros"], self.month()["inflight"]), (540000, 1))

    def test_a_reservation_written_but_reported_failed_is_swept_like_any_other(self):
        # the transaction went through and the answer was lost: the place is taken, but its ask# item says so
        real = self.table.transact_write_items

        def lost(**kw):
            real(**kw)
            raise client_error("InternalServerError", "TransactWriteItems")
        with mock.patch.object(self.table, "transact_write_items", side_effect=lost), self.assertLogs(level="ERROR"):
            self.assertEqual(self.ask()[0], 500)
        [leaked] = [k for k in self.table.items if k.startswith("ask#")]
        self.assertEqual((self.month()["committed_micros"], self.month()["inflight"]), (540000, 1))
        self.assertEqual(self.ask()[0], 200)
        self.assertEqual(self.ask()[0], 429)  # two places taken
        self.now += timedelta(minutes=7)
        self.assertEqual(self.ask()[0], 200)  # the sweep found both by their ask# items and gave them back
        self.assertNotIn(leaked, self.table.items)
        self.assertEqual((self.month()["committed_micros"], self.month()["inflight"]), (540000, 1))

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
        self.assertEqual((self.month()["inflight"], self.month()["committed_micros"]), (2, 1_080_000))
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
        self.table.items[MONTH] = {"pk": MONTH, "committed_micros": 49_460_000, "spent_micros": 49_000_000}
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
        self.assertEqual((code, body["cap_usd"]), (402, 0.3))  # a $0.54 reservation does not fit in $0.30
        with mock.patch.dict(os.environ, {"CAP_USD": "0.54"}):
            self.assertEqual(self.ask()[0], 200)  # but one fits exactly in $0.54

    def test_each_month_has_its_own_total(self):
        self.table.items[MONTH] = {"pk": MONTH, "committed_micros": 49_900_000, "spent_micros": 49_900_000}
        self.now = datetime(2027, 1, 1, 0, 0, 5, tzinfo=timezone.utc)
        code, body = self.ask()
        self.assertEqual(code, 200)
        self.assertEqual(self.table.items["month#2027-01"]["committed_micros"], 540000)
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

    def test_a_worker_that_released_before_the_start_was_reported_failed_is_not_given_back_twice(self):
        # the invoke call failed on our side after the event was queued: the worker ran, wrote its record and
        # released with its cost before the failure reached the API. The API's cleanup must not reverse the month
        # again (that would take its place and reservation away a second time, letting 3 questions in flight).
        answer = {"sql": "SELECT 1", "explanation": "One.", "engine": "both"}

        def invoke(**kw):
            id = json.loads(kw["Payload"])["id"]
            done = {**self.record(id), "state": "done", "answer": answer, "cost_usd": 0.0412}
            self.s3.objects[common.record_key(id)] = json.dumps(done).encode()
            self.assertTrue(common.release(self.table, id, 41_200, self.now))     # the worker: record, then release
            raise RuntimeError("the invoke call timed out")
        self.lam.invoke = invoke
        with self.assertLogs(level="ERROR"):
            self.assertEqual(self.ask()[0], 500)
        self.assertEqual((self.month()["committed_micros"], self.month()["spent_micros"], self.month()["inflight"]),
                         (41_200, 41_200, 0))                                        # charged once, released once
        [raw] = self.s3.objects.values()
        self.assertEqual(json.loads(raw)["state"], "done")                          # the worker's record stands
        self.assertEqual([t for t in self.table.transactions if "Delete" in t], [["Delete", "Update"]])
        del self.lam.invoke                                                          # the next starts work
        self.assertEqual(self.ask()[0], 200)
        self.assertEqual(self.ask()[0], 200)
        self.assertEqual(self.ask()[0], 429)                                         # still two places, not three

    def test_the_could_not_be_started_error_is_written_only_over_the_pending_record(self):
        versions = []

        def invoke(**kw):
            [key] = self.s3.objects
            versions.append(self.s3.etag(key))  # the pending record as the ask wrote it
            raise RuntimeError("throttled")
        self.lam.invoke = invoke
        with self.assertLogs(level="ERROR"):
            self.assertEqual(self.ask()[0], 500)
        self.assertEqual(self.s3.if_match, [None, versions[0]])  # the ask's own write, then the conditional error
        [record] = self.s3.objects.values()
        self.assertEqual((json.loads(record)["state"], json.loads(record)["error"]),
                         ("error", "The assistant could not be started."))

    def test_a_worker_that_finishes_first_keeps_its_record_when_the_start_is_reported_failed(self):
        # the invoke call failed on our side but the worker did start: its write lands right after our read
        answer = {"sql": "SELECT 1", "explanation": "One.", "engine": "both"}
        self.lam.error = RuntimeError("the invoke call timed out")
        real_get, reads = self.s3.get_object, []

        def get_object(**kw):
            response = real_get(**kw)
            body = response["Body"].read()
            if not reads:
                reads.append(1)
                done = {**json.loads(body), "state": "done", "answer": answer, "cost_usd": 0.01}
                self.s3.put_object(Bucket="bucket-under-test", Key=kw["Key"], Body=json.dumps(done).encode(),
                                   ContentType="application/json")
            return {"Body": io.BytesIO(body), "ETag": response["ETag"]}  # the version read: still pending
        self.s3.get_object = get_object
        with self.assertLogs(level="ERROR"):
            self.assertEqual(self.ask()[0], 500)
        [raw] = self.s3.objects.values()
        self.assertEqual((json.loads(raw)["state"], json.loads(raw)["answer"]), ("done", answer))
        self.assertEqual(len(self.s3.puts), 2)  # the ask's and the worker's; our error write was refused


# ----------------------------------------------------------------------------------------------- sweep

class SweepTest(ApiCase):
    """A question nobody polls is never timed out by /api/answer, so a refused ask first gives back the
    reservations of questions asked more than 6 minutes ago and tries once more."""

    def ask_id(self):
        code, body = self.ask()
        self.assertEqual(code, 200)
        return body["id"]

    def test_two_stale_asks_no_longer_block_a_new_ask(self):
        first, second = self.ask_id(), self.ask_id()
        self.assertEqual(self.ask()[0], 429)  # while they are fresh
        self.table.page_size = 1  # the sweep reads every page of the scan
        self.now += timedelta(minutes=7)  # never polled
        code, body = self.ask()
        self.assertEqual(code, 200)
        for id in (first, second):
            self.assertEqual((self.record(id)["state"], self.record(id)["error"]),
                             ("error", "The assistant did not answer in time"))
            self.assertNotIn(f"ask#{id}", self.table.items)
        self.assertIn(f"ask#{body['id']}", self.table.items)
        self.assertEqual((self.month()["committed_micros"], self.month()["inflight"],
                          self.month()["spent_micros"]), (540000, 1, 0))
        self.assertEqual(len(self.lam.calls), 3)

    def test_a_fresh_in_flight_ask_is_not_swept(self):
        first = self.ask_id()
        self.now += timedelta(minutes=7)
        second = self.ask_id()  # one place was free: nothing to sweep yet
        self.assertEqual(self.record(first)["state"], "pending")
        third_code, third = self.ask()  # refused at 2 in flight: only the 7-minute-old one is swept
        self.assertEqual(third_code, 200)
        self.assertEqual(self.record(first)["state"], "error")
        self.assertEqual(self.record(second)["state"], "pending")
        self.assertIn(f"ask#{second}", self.table.items)
        self.assertNotIn(f"ask#{first}", self.table.items)
        self.assertEqual((self.month()["committed_micros"], self.month()["inflight"]), (1_080_000, 2))

    def test_nothing_is_swept_within_six_minutes(self):
        first, second = self.ask_id(), self.ask_id()
        self.now += timedelta(minutes=6)  # "more than 6 minutes" is the rule
        self.assertEqual(self.ask()[0], 429)
        self.assertEqual((self.record(first)["state"], self.record(second)["state"]), ("pending", "pending"))
        self.assertEqual((self.month()["committed_micros"], self.month()["inflight"]), (1_080_000, 2))

    def test_the_sweep_never_overwrites_a_finished_record(self):
        first, second = self.ask_id(), self.ask_id()
        answer = {"sql": "SELECT 1", "explanation": "One.", "engine": "both"}
        done = {**self.record(first), "state": "done", "answer": answer, "ms": 900, "cost_usd": 0.02}
        self.s3.objects[common.record_key(first)] = json.dumps(done).encode()  # written, not yet released
        self.now += timedelta(minutes=7)
        self.assertEqual(self.ask()[0], 200)
        self.assertEqual(self.record(first), done)
        self.assertEqual(self.record(second)["state"], "error")
        self.assertEqual((self.month()["committed_micros"], self.month()["inflight"]), (540000, 1))

    def test_the_sweep_also_frees_a_cap_held_by_stale_reservations(self):
        stale = self.ask_id()
        self.table.items[MONTH].update(committed_micros=49_860_000, spent_micros=49_320_000)  # 0.54 is `stale`'s
        self.assertEqual(self.ask()[0], 402)  # while it is fresh the cap really is reached
        self.now += timedelta(minutes=7)
        self.assertEqual(self.ask()[0], 200)
        self.assertEqual(self.record(stale)["state"], "error")
        self.assertEqual((self.month()["committed_micros"], self.month()["spent_micros"], self.month()["inflight"]),
                         (49_860_000, 49_320_000, 1))

    def test_a_failing_sweep_does_not_break_the_ask(self):
        self.ask_id(), self.ask_id()
        self.now += timedelta(minutes=7)
        with mock.patch.object(self.table, "scan", side_effect=RuntimeError("no scan permission")), \
                self.assertLogs(level="ERROR"):
            code, body = self.ask()
        self.assertEqual(code, 429)  # as before the sweep existed
        self.assertEqual(self.month()["inflight"], 2)

    def test_a_stale_ask_whose_record_is_missing_is_still_released(self):
        first = self.ask_id()
        self.ask_id()
        del self.s3.objects[common.record_key(first)]
        self.now += timedelta(minutes=7)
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

    def test_charge_adds_a_cost_to_the_month_of_the_id_and_leaves_inflight_alone(self):
        # the caller whose release was lost to an earlier release(0): the reservation is already given back
        table, id = self.table_with_ask()
        self.assertTrue(common.release(table, id, 0, T0))
        common.charge(table, id, 41_200)
        self.assertEqual(table.items["month#2026-12"],
                         {"pk": "month#2026-12", "committed_micros": 1_041_200, "spent_micros": 1_041_200,
                          "inflight": 0})
        self.assertEqual(sorted(table.items), ["month#2026-12"])

    def test_unknown_id_changes_nothing(self):
        table = FakeTable()
        self.assertFalse(common.release(table, "20261203-" + "b" * 32, 5, T0))
        self.assertEqual((table.items, table.transactions), ({}, []))

    def test_the_delete_and_the_months_update_are_one_transaction(self):
        table, id = self.table_with_ask()
        self.assertTrue(common.release(table, id, 41_200, T0))
        self.assertEqual(table.transactions, [["Delete", "Update"]])

    def test_a_release_that_fails_changes_nothing(self):
        table, id = self.table_with_ask()
        before = {pk: dict(item) for pk, item in table.items.items()}
        table.transact_write_items = mock.Mock(side_effect=client_error("ProvisionedThroughputExceededException",
                                                                        "TransactWriteItems"))
        with self.assertRaises(ClientError):
            common.release(table, id, 0, T0)
        self.assertEqual(table.items, before)  # neither the ask# item gone nor the month changed: it can be tried again

    def test_a_release_that_loses_between_its_read_and_its_delete_does_nothing(self):
        table, id = self.table_with_ask()
        real_get, raced = table.get_item, []

        def get_item(**kw):
            item = real_get(**kw)
            if not raced:  # another caller releases right after our read
                raced.append(1)
                self.assertTrue(common.release(table, id, 0, T0))
            return item
        table.get_item = get_item
        self.assertFalse(common.release(table, id, 41_200, T0))
        self.assertEqual(table.items["month#2026-12"],
                         {"pk": "month#2026-12", "committed_micros": 1_000_000, "spent_micros": 1_000_000,
                          "inflight": 0})  # released once, by the other caller, with nothing charged

    def test_a_conflict_with_another_transaction_is_tried_again_a_few_times(self):
        table, id = self.table_with_ask()
        table.conflicts = common.TRANSACTION_TRIES - 1
        with mock.patch.object(common.time, "sleep"):
            self.assertTrue(common.release(table, id, 0, T0))
        self.assertEqual(len(table.transactions), common.TRANSACTION_TRIES)
        table, id = self.table_with_ask()
        table.conflicts = common.TRANSACTION_TRIES
        with mock.patch.object(common.time, "sleep"), self.assertRaises(ClientError) as raised:
            common.release(table, id, 0, T0)
        self.assertEqual(raised.exception.response["Error"]["Code"], "TransactionCanceledException")
        self.assertIn(f"ask#{id}", table.items)  # nothing written

    def test_the_fake_transaction_is_all_or_nothing(self):
        """The DynamoDB fake, as the tests above rely on it: a failed condition cancels every item, with a reason each."""
        table, id = self.table_with_ask()
        before = {pk: dict(item) for pk, item in table.items.items()}
        with self.assertRaises(ClientError) as raised:
            table.meta.client.transact_write_items(TransactItems=[
                {"Update": {"TableName": "spend", "Key": {"pk": "month#2026-12"},
                            "UpdateExpression": "ADD inflight :one", "ExpressionAttributeValues": {":one": 1}}},
                {"Delete": {"TableName": "spend", "Key": {"pk": "ask#nothing"},
                            "ConditionExpression": "attribute_exists(pk)"}}])
        self.assertEqual(raised.exception.response["Error"]["Code"], "TransactionCanceledException")
        self.assertEqual([r["Code"] for r in raised.exception.response["CancellationReasons"]],
                         ["None", "ConditionalCheckFailed"])
        self.assertEqual(table.items, before)
        with self.assertRaises(ClientError):  # two actions on one item are refused, as DynamoDB refuses them
            table.meta.client.transact_write_items(TransactItems=[
                {"Delete": {"TableName": "spend", "Key": {"pk": f"ask#{id}"}}},
                {"Put": {"TableName": "spend", "Item": {"pk": f"ask#{id}"}}}])
        self.assertEqual(table.items, before)


# ----------------------------------------------------------------------------------------------- answer

class AnswerTest(ApiCase):
    def test_answer_pending(self):
        id = self.ask()[1]["id"]
        self.now += timedelta(seconds=359)  # just inside the 6 minutes (past the old 5)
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
        self.now += timedelta(minutes=6, seconds=1)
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

    def test_the_answer_timeout_is_longer_than_the_worker_can_run(self):
        """The API expires a pending answer (and the sweep a stale reservation) only after the worker function can no
        longer be running: a question the worker is still answering is never expired under it."""
        function_timeout = timedelta(seconds=worker_function_timeout())
        self.assertEqual(function_timeout, timedelta(seconds=300))
        self.assertGreater(query_api.ANSWER_TIMEOUT, function_timeout)
        self.assertEqual(query_api.ANSWER_TIMEOUT, timedelta(minutes=6))

    def test_a_timeout_that_loses_to_the_worker_returns_the_workers_record(self):
        id = self.ask()[1]["id"]
        answer = {"sql": "SELECT 1", "explanation": "One.", "engine": "both"}
        done = {**self.record(id), "state": "done", "answer": answer, "ms": 1, "cost_usd": 0.01}
        self.now += timedelta(minutes=7)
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

    def test_a_timeout_writes_its_error_only_over_the_record_it_read(self):
        id = self.ask()[1]["id"]
        pending_etag = self.s3.etag(common.record_key(id))
        self.now += timedelta(minutes=6, seconds=1)
        self.call("GET", "/api/answer", {"id": id})
        self.assertEqual(self.s3.if_match, [None, pending_etag])  # the ask's own write, then the conditional error

    def test_a_timeout_never_overwrites_a_record_the_worker_writes_between_its_read_and_its_write(self):
        id = self.ask()[1]["id"]
        key = common.record_key(id)
        answer = {"sql": "SELECT 1", "explanation": "One.", "engine": "both"}
        done = {**self.record(id), "state": "done", "answer": answer, "ms": 1, "cost_usd": 0.01}
        self.now += timedelta(minutes=7)
        real_get, reads = self.s3.get_object, []

        def get_object(**kw):
            response = real_get(**kw)
            if not reads:  # the worker's write lands right after the API's first read of the pending record
                reads.append(1)
                self.s3.put_object(Bucket="bucket-under-test", Key=key, Body=json.dumps(done).encode(),
                                   ContentType="application/json")
            return response
        self.s3.get_object = get_object
        code, body = self.call("GET", "/api/answer", {"id": id})
        self.assertEqual((code, body["state"], body["answer"], body["error"]), (200, "done", answer, None))
        self.assertEqual(self.record(id), done)  # the worker's record stands
        self.assertEqual(len(self.s3.puts), 2)  # the ask's and the worker's; the API's error write was refused
        self.assertEqual((self.month()["inflight"], self.month()["committed_micros"]), (0, 0))  # released with 0

    def test_a_timeout_still_marks_a_pending_record_when_someone_else_released_the_reservation(self):
        # e.g. the worker could not write its record and released with its cost: the record would stay pending forever
        id = self.ask()[1]["id"]
        common.release(self.table, id, 10_000, self.now)
        spent = self.month()["spent_micros"]
        self.now += timedelta(minutes=6, seconds=1)
        code, body = self.call("GET", "/api/answer", {"id": id})
        self.assertEqual((code, body["state"], body["error"]), (200, "error", "The assistant did not answer in time"))
        self.assertEqual((self.record(id)["state"], self.record(id)["error"]),
                         ("error", "The assistant did not answer in time"))
        self.assertEqual((self.month()["spent_micros"], self.month()["inflight"]), (spent, 0))  # nothing twice

    def test_an_expire_that_lost_the_release_writes_over_the_pending_version_only(self):
        id = self.ask()[1]["id"]
        common.release(self.table, id, 0, self.now)
        pending_etag = self.s3.etag(common.record_key(id))
        query_api.expire(self.clients, id, self.now + timedelta(minutes=7))
        self.assertEqual(self.s3.if_match, [None, pending_etag])
        self.assertEqual(self.record(id)["state"], "error")

    def test_an_expire_that_lost_the_release_leaves_a_finished_record_alone(self):
        id = self.ask()[1]["id"]
        answer = {"sql": "SELECT 1", "explanation": "One.", "engine": "both"}
        done = {**self.record(id), "state": "done", "answer": answer, "ms": 1, "cost_usd": 0.01}
        self.s3.objects[common.record_key(id)] = json.dumps(done).encode()
        common.release(self.table, id, 10_000, self.now)  # the worker: record first, then the release
        self.assertEqual(query_api.expire(self.clients, id, self.now + timedelta(minutes=7)), done)
        self.assertEqual(self.record(id), done)
        self.assertEqual(len(self.s3.puts), 1)  # only the ask's own write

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
