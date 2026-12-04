"""The research page's API, reached only through CloudFront (which checks the password).

Athena (read-only):
  GET  /api/query?sql=...   start a query            -> {"id"}
  POST /api/query           same, body {"sql"}       -> {"id"}
  GET  /api/status?id=...   state, scanned bytes     -> {"state", "error", "scanned_bytes", "ms", "csv", "output"}
  GET  /api/results?id=...  first rows (max 1000)    -> {"columns", "rows", "truncated"}
  GET  /api/cancel?id=...   stop a running query
  The full result is the file Athena wrote, on the same address: "output" is its path. For a SELECT (and WITH) that is
  a CSV, /athena-results/<id>.csv, also given as "csv"; SHOW and DESCRIBE results are written as tab-separated text,
  /athena-results/<id>.txt, and "csv" is then null. Before Athena names its file (a query not finished yet) both are
  the CSV's path.
  The statement may start with whitespace and -- or /* */ comments; then it must be one of the five above.

Assistant (plain-English questions; the worker function writes the answer):
  POST /api/ask             body {"question", "engine", "editor_sql", "retry_of", "error"}
                            -> 200 {"id"}; 429 (5 a minute, 2 in flight); 402 (monthly cap); 400 (bad body)
  GET  /api/answer?id=...   -> {"state": "pending" | "done" | "error", "answer", "error", "model", "ms", "cost_usd",
                                "month_spent_usd", "cap_usd"}
  Record, spend table and the release rule: common.py.
  A question nobody polls is never timed out by /api/answer, so an ask the month update refuses first expires the
  questions asked more than 6 minutes ago (a scan of the spend table: needs dynamodb:Scan) and tries once more.

Environment: WORKGROUP, DATABASE, MAX_RUNNING (Athena); BUCKET, SPEND_TABLE, WORKER_FUNCTION, CAP_USD, MODEL.
"""
import base64
import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone

from botocore.exceptions import ClientError

import common

# The first keyword, after any whitespace and -- or /* */ comments. A -- comment ends at a line feed or a carriage return,
# as Athena's engine (Trino) ends it: "-- x\rDROP TABLE t" is a DROP to Athena, so it must not be read as a comment that
# runs on to a later SELECT. What follows a comment (\r\n, \r or \n) is whitespace. The repetition is possessive (*+,
# Python 3.11 and later; the functions run on 3.12): once the comments are passed it never backtracks into them, so a
# text of many comments costs linear time, not exponential. EXPLAIN is allowed only in its plain form: EXPLAIN ANALYZE
# executes the statement it explains (so EXPLAIN ANALYZE UNLOAD ... would write files), and EXPLAIN_ANALYZE refuses it.
READ_ONLY = re.compile(r"(?:\s+|--[^\r\n]*|/\*.*?\*/)*+(select|with|show|describe|explain)\b", re.I | re.S)
# EXPLAIN then ANALYZE, with whitespace or comments between them (and so also EXPLAIN ANALYZE VERBOSE). Same comment and
# repetition rules as READ_ONLY.
EXPLAIN_ANALYZE = re.compile(r"(?:\s+|--[^\r\n]*|/\*.*?\*/)*+explain\b(?:\s+|--[^\r\n]*|/\*.*?\*/)*+analyze\b",
                             re.I | re.S)
ATHENA_ID = re.compile(r"[0-9a-f-]{36}")
RESULT_FILE = re.compile(r"s3://[^/]+/athena-results/(?P<name>(?P<id>[0-9a-f-]{36})\.(?:csv|txt))")
QUESTION_ID = common.QUESTION_ID
ENGINES = ("both", "browser", "athena")
MAX_QUESTION, MAX_EDITOR_SQL, MAX_ERROR = 2000, 20000, 2000
ASKS_PER_MINUTE = 5
MAX_IN_FLIGHT = 2
# How long a question may stay pending before /api/answer expires it and the sweep gives its reservation back. It
# outlasts the worker function (infra/stack.yaml AssistantWorker Timeout, 300 s), so a question the worker is still
# answering is never expired under it; the page (js/assistant.js, 330 s) gives up before this does.
ANSWER_TIMEOUT = timedelta(minutes=6)
TIMEOUT_MESSAGE = "The assistant did not answer in time"
ASK_ITEM_TTL = timedelta(days=40)  # longer than any month: a sweep can always find an abandoned ask
MINUTE_ITEM_TTL = timedelta(hours=1)
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

_clients = None  # real clients, made once per container


class BadRequest(Exception):
    pass


def utcnow():
    return datetime.now(timezone.utc)


def make_clients():
    import boto3
    return {"athena": boto3.client("athena"), "s3": boto3.client("s3"),
            "dynamodb": boto3.resource("dynamodb").Table(os.environ["SPEND_TABLE"]),
            "lambda_": boto3.client("lambda")}


def reply(code, body):
    return {"statusCode": code, "body": json.dumps(body, default=str),
            "headers": {"content-type": "application/json", "cache-control": "no-store"}}


def read_json_object(event):
    raw = event.get("body")
    if raw is None:
        raise BadRequest("A JSON body is required.")
    try:
        if event.get("isBase64Encoded"):
            raw = base64.b64decode(raw)
        data = json.loads(raw)
    except ValueError:
        raise BadRequest("The body is not valid JSON.")
    if not isinstance(data, dict):
        raise BadRequest("The body must be a JSON object.")
    return data


# ----------------------------------------------------------------------------------------------- Athena

def running(athena, workgroup):
    ids = athena.list_query_executions(WorkGroup=workgroup, MaxResults=50)["QueryExecutionIds"]
    if not ids:
        return 0
    execs = athena.batch_get_query_execution(QueryExecutionIds=ids)["QueryExecutions"]
    return sum(e["Status"]["State"] in ("QUEUED", "RUNNING") for e in execs)


def start_query(athena, sql):
    workgroup, database, max_running = os.environ["WORKGROUP"], os.environ["DATABASE"], int(os.environ["MAX_RUNNING"])
    sql = (sql or "").strip().rstrip(";").strip()
    if not READ_ONLY.match(sql) or ";" in sql or EXPLAIN_ANALYZE.match(sql):
        return reply(400, {"error": "Only one SELECT, WITH, SHOW, DESCRIBE or EXPLAIN statement is allowed."})
    if running(athena, workgroup) >= max_running:
        return reply(429, {"error": f"{max_running} queries are already running; try again shortly."})
    qid = athena.start_query_execution(QueryString=sql, WorkGroup=workgroup,
                                       QueryExecutionContext={"Database": database})["QueryExecutionId"]
    return reply(200, {"id": qid})


def result_path(qid, execution):
    """The page's path of the file Athena wrote the result of `qid` to: /athena-results/<id>.csv for a SELECT,
    /athena-results/<id>.txt for SHOW and DESCRIBE (Athena writes those as tab-separated text). From the execution's
    OutputLocation, of which only the file name is kept (the location names the bucket); the CSV's path while Athena
    has not named one; None for a location that is not this query's file under athena-results/."""
    location = (execution.get("ResultConfiguration") or {}).get("OutputLocation")
    if not location:
        return f"/athena-results/{qid}.csv"
    m = RESULT_FILE.fullmatch(location)
    return f"/athena-results/{m['name']}" if m and m["id"] == qid else None


def athena_endpoint(athena, path, q):
    workgroup = os.environ["WORKGROUP"]
    qid = q.get("id", "")
    if not ATHENA_ID.fullmatch(qid):
        return reply(400, {"error": "missing or invalid id"})
    if path.endswith("/status"):
        e = athena.get_query_execution(QueryExecutionId=qid)["QueryExecution"]
        if e.get("WorkGroup") != workgroup:
            return reply(404, {"error": "unknown query"})
        st, stats = e["Status"], e.get("Statistics", {})
        output = result_path(qid, e)
        return reply(200, {"state": st["State"], "error": st.get("StateChangeReason"),
                           "scanned_bytes": stats.get("DataScannedInBytes"),
                           "ms": stats.get("TotalExecutionTimeInMillis"),
                           "csv": output if output and output.endswith(".csv") else None,
                           "output": output})
    if path.endswith("/results"):
        r = athena.get_query_results(QueryExecutionId=qid, MaxResults=1000)
        rows = [[c.get("VarCharValue") for c in row["Data"]] for row in r["ResultSet"]["Rows"]]
        cols = [c["Name"] for c in r["ResultSet"]["ResultSetMetadata"]["ColumnInfo"]]
        if rows and rows[0] == cols:
            rows = rows[1:]
        return reply(200, {"columns": cols, "rows": rows, "truncated": bool(r.get("NextToken"))})
    if path.endswith("/cancel"):
        athena.stop_query_execution(QueryExecutionId=qid)
        return reply(200, {"cancelled": qid})
    return reply(404, {"error": "unknown endpoint"})


# ----------------------------------------------------------------------------------------------- assistant

def cap_usd():
    return float(os.environ["CAP_USD"])


def month_spent_usd(table, now):
    item = table.get_item(Key={"pk": common.month_pk(f"{now:%Y-%m}")}, ConsistentRead=True).get("Item", {})
    return int(item.get("spent_micros", 0)) / 1_000_000


def optional_text(data, key, limit):
    value = data.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > limit:
        raise BadRequest(f"{key} must be text of at most {limit:,} characters.")
    return value


def parse_ask(data):
    question = data.get("question")
    if not isinstance(question, str) or not question.strip() or len(question.strip()) > MAX_QUESTION:
        raise BadRequest(f"question must be text of 1 to {MAX_QUESTION:,} characters.")
    if data.get("engine") not in ENGINES:
        raise BadRequest('engine must be "both", "browser" or "athena".')
    retry_of = data.get("retry_of")
    if retry_of is not None and not (isinstance(retry_of, str) and QUESTION_ID.fullmatch(retry_of)):
        raise BadRequest("retry_of must be the id of an earlier question.")
    return {"question": question.strip(), "engine": data["engine"],
            "editor_sql": optional_text(data, "editor_sql", MAX_EDITOR_SQL),
            "retry_of": retry_of, "retry_error": optional_text(data, "error", MAX_ERROR)}


def put_record(s3, record, if_match=None):
    """True if written; False if `if_match` (an ETag) was given and the record has changed since (common.put_record)."""
    return common.put_record(s3, os.environ["BUCKET"], record, if_match)


def read_record(s3, id):
    return common.read_record(s3, os.environ["BUCKET"], id)[0]


def over_budget(table, now, cap):
    return reply(402, {"error": f"The assistant's monthly budget (${cap:g}) is used up; it starts again next month.",
                       "cap_usd": cap, "month_spent_usd": month_spent_usd(table, now)})


def reserve(table, month, max_micros, limit, id, now):
    """Add one question's reservation to the month's committed total, take one of the in-flight places and write the
    question's ask#<id> item, in one transaction (common.transact): all three or nothing. False, with nothing
    written, if the month is at its cap (committed above `limit`) or MAX_IN_FLIGHT questions are in flight."""
    failed = common.transact(table, [
        {"Update": {"Key": {"pk": month}, "UpdateExpression": "ADD committed_micros :max, inflight :one",
                    "ConditionExpression": "(attribute_not_exists(committed_micros) OR committed_micros <= :limit)"
                                           " AND (attribute_not_exists(inflight) OR inflight < :in_flight)",
                    "ExpressionAttributeValues": {":max": max_micros, ":one": 1, ":limit": limit,
                                                  ":in_flight": MAX_IN_FLIGHT}}},
        {"Put": {"Item": {"pk": common.ask_pk(id), "max_micros": max_micros, "asked_ms": int(now.timestamp() * 1000),
                          "ttl": int((now + ASK_ITEM_TTL).timestamp())}}}])
    if failed is None:
        return True
    if failed[0] == "ConditionalCheckFailed":  # the month's condition: the cap or the in-flight places
        return False
    raise RuntimeError(f"the reservation of {id} was cancelled for an unexpected reason: {failed}")


def expire(clients, id, now):
    """Give up on a question that never finished: release its reservation with nothing charged and, if the record
    is still pending, mark it an error by a conditional put over the version it read (the worker may be writing its
    answer right now; it then wins, and charges its own cost). Whether the release was won does not matter for the
    record: a lost release only says another caller settled the money (a worker whose record write failed releases
    with its cost and leaves the record pending), and a record that is still pending needs its error either way.
    Returns the record as it stands (None if there is none); a record that is not pending is left alone."""
    common.release(clients["dynamodb"], id, 0, now)
    record, etag = common.read_record(clients["s3"], os.environ["BUCKET"], id)
    if record is not None and record["state"] == "pending":
        failed = {**record, "state": "error", "error": TIMEOUT_MESSAGE}
        if put_record(clients["s3"], failed, if_match=etag):
            return failed
        return read_record(clients["s3"], id)  # the worker wrote its record first: that one stands
    return record


def stale_ask_ids(table, now):
    cutoff = int((now - ANSWER_TIMEOUT).timestamp() * 1000)
    scan = {"FilterExpression": "begins_with(pk, :prefix) AND asked_ms < :cutoff", "ProjectionExpression": "pk",
            "ExpressionAttributeValues": {":prefix": common.ask_pk(""), ":cutoff": cutoff}}
    ids = []
    while True:
        page = table.scan(**scan)
        ids += [item["pk"][len(common.ask_pk("")):] for item in page.get("Items", [])]
        if "LastEvaluatedKey" not in page:
            return [id for id in ids if QUESTION_ID.fullmatch(id)]
        scan["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def sweep(clients, now):
    """Expire every question asked more than ANSWER_TIMEOUT ago that still holds a reservation. The spend table
    is tiny (ask# items exist only while in flight), so a scan is fine. Never raises: a failing sweep must not
    stop an ask from being refused the way it would have been."""
    try:
        for id in stale_ask_ids(clients["dynamodb"], now):
            try:
                expire(clients, id, now)
            except Exception:
                logging.exception("could not expire stale question %s", id)
    except Exception:
        logging.exception("could not look for stale questions")


def ask(clients, data):
    table, model, cap = clients["dynamodb"], os.environ["MODEL"], cap_usd()
    fields = parse_ask(data)
    now = utcnow()
    max_micros = common.micros(common.max_cost_usd(model))
    limit = common.micros(cap) - max_micros  # the month's committed total may be at most this before a new ask
    if limit < 0:  # a cap below one reservation: the conditional update would let a first ask through
        return over_budget(table, now, cap)

    try:  # rate: at most ASKS_PER_MINUTE asks in this minute
        table.update_item(
            Key={"pk": f"minute#{now:%Y-%m-%dT%H:%M}"}, UpdateExpression="ADD asks :one SET #ttl = :ttl",
            ConditionExpression="attribute_not_exists(asks) OR asks < :per_minute",
            ExpressionAttributeNames={"#ttl": "ttl"},
            ExpressionAttributeValues={":one": 1, ":ttl": int((now + MINUTE_ITEM_TTL).timestamp()),
                                       ":per_minute": ASKS_PER_MINUTE})
    except ClientError as e:
        if not common.conditional_check_failed(e):
            raise
        return reply(429, {"error": f"Too many questions in a minute ({ASKS_PER_MINUTE}); wait a little and try again."})

    month = common.month_pk(f"{now:%Y-%m}")
    id = common.new_id(now)
    if not reserve(table, month, max_micros, limit, id, now):
        # Questions nobody polled keep their place and reservation (answer's timeout needs a poll): give back
        # the ones older than 6 minutes, then try once more.
        sweep(clients, now)
        if not reserve(table, month, max_micros, limit, id, now):
            item = table.get_item(Key={"pk": month}, ConsistentRead=True).get("Item", {})
            if int(item.get("committed_micros", 0)) > limit:
                return over_budget(table, now, cap)
            return reply(429, {"error": f"{MAX_IN_FLIGHT} questions are already being answered; "
                                        "wait for one to finish."})

    # Reserved, with the ask# item: from here on the reservation is given back only by common.release, exactly once.
    record = {"id": id, "state": "pending", "created": now.strftime(TIME_FORMAT), **fields, "model": model,
              "answer": None, "error": None, "usage": None, "cost_usd": None, "ms": None}
    try:
        put_record(clients["s3"], record)
        clients["lambda_"].invoke(FunctionName=os.environ["WORKER_FUNCTION"], InvocationType="Event",
                                  Payload=json.dumps({"id": id}).encode())
    except Exception:
        logging.exception("could not start the assistant for %s", id)
        try:
            # False: the worker started after all (an invoke reported failed after the event was queued) and has
            # released already, with its cost: the money is settled, and nothing is given back a second time.
            common.release(table, id, 0, now)
            # the worker may have started after all (an invoke that timed out): only a record still pending is replaced
            current, etag = common.read_record(clients["s3"], os.environ["BUCKET"], id)
            if current is not None and current["state"] == "pending":
                put_record(clients["s3"], {**current, "state": "error", "error": "The assistant could not be started."},
                           if_match=etag)
        except Exception:
            logging.exception("could not clean up after %s", id)
        return reply(500, {"error": "The assistant could not be started; try again."})
    return reply(200, {"id": id})


def answer(clients, q):
    table, s3, now = clients["dynamodb"], clients["s3"], utcnow()
    id = q.get("id") or ""
    if not QUESTION_ID.fullmatch(id):
        return reply(400, {"error": "missing or invalid id"})
    record = read_record(s3, id)
    if record is None:
        return reply(404, {"error": "unknown question"})
    created = datetime.strptime(record["created"], TIME_FORMAT).replace(tzinfo=timezone.utc)
    if record["state"] == "pending" and now - created > ANSWER_TIMEOUT:
        record = expire(clients, id, now) or record  # nothing was charged: the worker never finished
    # month_spent_usd counts money spent only (spent_micros), not the reservations of questions in flight
    return reply(200, {"state": record["state"], "answer": record.get("answer"), "error": record.get("error"),
                       "model": record.get("model"), "ms": record.get("ms"), "cost_usd": record.get("cost_usd"),
                       "month_spent_usd": month_spent_usd(table, now), "cap_usd": cap_usd()})


# ----------------------------------------------------------------------------------------------- handler

def handler(event, context, clients=None):
    """Lambda function-URL event in, {"statusCode", "body", "headers"} out. `clients` (tests): athena, s3,
    dynamodb (the spend Table) and lambda_; None uses real boto3 clients, made once per container."""
    global _clients
    if clients is None:
        if _clients is None:
            _clients = make_clients()
        clients = _clients
    athena = clients["athena"]
    path = event.get("rawPath", "")
    method = (event.get("requestContext", {}).get("http", {}).get("method") or "GET").upper()
    q = event.get("queryStringParameters") or {}
    try:
        if path.endswith("/query"):
            if method == "POST":
                sql = read_json_object(event).get("sql")
                if sql is not None and not isinstance(sql, str):
                    raise BadRequest("sql must be text.")
            elif method == "GET":
                sql = q.get("sql")
            else:
                return reply(405, {"error": "method not allowed"})
            return start_query(athena, sql)
        if path.endswith("/ask"):
            if method != "POST":
                return reply(405, {"error": "method not allowed"})
            return ask(clients, read_json_object(event))
        if path.endswith("/answer"):
            return answer(clients, q)
        return athena_endpoint(athena, path, q)
    except BadRequest as e:
        return reply(400, {"error": str(e)})
    except athena.exceptions.InvalidRequestException as e:
        return reply(400, {"error": str(e)})
    except Exception:
        logging.exception("unhandled error on %s %s", method, path)
        return reply(500, {"error": "internal error"})
