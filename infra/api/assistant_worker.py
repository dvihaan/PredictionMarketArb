"""The assistant worker: writes one SQL query for a plain-English question, with Claude on Bedrock.

Started by the API function (query_api.ask) with an asynchronous invocation {"id": ...}. The API has already reserved
the question's most expensive cost in the spend table, written a "pending" record to the data bucket
(common.record_key) and left an ask#<id> item; common.py documents the record, the spend items and release().

    handler(event, context, clients=None)   builds the prompt from the published library, calls Bedrock (Converse API,
                                            the tool `answer` offered), finishes the record, gives the reservation back
    build_request(...)                      the Converse request: the prompt as text constants and the library
    parse_answer(response)                  {"sql", "explanation", "engine"} out of the tool call (a reply cut off at
                                            the token limit is an error: CUT_OFF; the call is still charged)

The library the prompt is made from is the site's published copy in the same bucket: library/index.json,
library/<file>.sql, library/tables.json and library/lint_rules.json, kept by a container for LIBRARY_TTL_SECONDS (5
minutes) and then read again, so a warm container picks up `update.sh site` within 5 minutes. (Not keyed on
index.json's ETag: a change to a query's SQL alone leaves index.json as it was.)

Money, in the order that keeps the record and the spend agreeing (common.release's rules):
  - the record leaves "pending" only through a conditional put over the version just read;
  - then release(cost) gives the reservation back and charges the cost; if release finds the reservation already gone
    (the API's timeout released it with nothing charged between our read and our write), the cost is charged directly;
  - if the put finds the record no longer pending (the API gave up on the question while Bedrock was working), the
    record is left alone and the cost is charged directly, since the API released with nothing charged;
  - whatever happens, a `finally` gives the reservation back (with the cost if Bedrock answered, else 0).
The worker finishes or fails by its own deadline (DEADLINE_SECONDS of the function's 300 s) and does not raise once
it has a question id: a retried asynchronous invocation would call Bedrock, and bill, again (the stack sets the
function's retries to 0 as well). The lambda context, when there is one, is a backstop for that deadline: the call is
not started if the function's own clock leaves it less than the call needs (the function's timeout may be set lower).

The record is finished with an S3 conditional write (put_object IfMatch, boto3 1.35.6x or later): the first time a
container makes its clients it logs an ERROR naming the boto3 version if this runtime's boto3 cannot send IfMatch.

Environment: BUCKET, SPEND_TABLE, MODEL (the default model name, "opus-5-5"), OPUS_PROFILE_ARN and SONNET_PROFILE_ARN
(the application inference profiles the model names map to). The worker never starts an Athena query.
"""
import json
import logging
import os
import re
import time

from botocore.config import Config
from botocore.exceptions import ClientError, ConnectTimeoutError, ReadTimeoutError

import common

# The limits nest, inside out: the Bedrock call (connect + read, no retries: 5 + 270 = 275 s at the most) fits inside
# the deadline (290 s) with 15 s to spare for what runs before the call (the record and the library's S3 reads, and,
# by the lambda context, which counts from the invocation, the imports and clients of a cold start: the call is refused
# unless its whole connect + read still fits); the deadline is under the function's Timeout in infra/stack.yaml
# (300 s); the page then waits longer than the function can run (js/assistant.js, 330 s) and the API expires a pending
# answer and sweeps a stale reservation only after the function can no longer be running (query_api.ANSWER_TIMEOUT,
# 6 minutes).
DEADLINE_SECONDS = 290          # of the function's 300: the worker is done by then, records written, money settled
FUNCTION_MARGIN_SECONDS = 10    # what the function's own clock keeps back at the call (the function's 300 - 290)
BEDROCK_CONNECT_TIMEOUT = 5     # the Bedrock client's timeouts, with no retries (one more try would not fit)
BEDROCK_READ_TIMEOUT = 270      # Converse waits for the whole answer, so this is the longest the call can take
                                # (thinking counts toward MAX_OUTPUT_TOKENS, and on a slow day a full answer takes
                                # well over two minutes)
CHARS_PER_TOKEN = 3             # the most characters one input token is assumed to hold: sizes the reservation
LIBRARY_TTL_SECONDS = 300       # how long a container keeps the library it read before reading it again
TOOL_NAME = "answer"
ANSWER_ENGINES = ("both", "duckdb", "athena")
PROFILE_ENV = {"opus-5-5": "OPUS_PROFILE_ARN", "sonnet-5-5": "SONNET_PROFILE_ARN"}

NO_SQL = "The assistant gave no SQL"
BAD_ANSWER = "The assistant's answer was not in the expected form"
CUT_OFF = "The assistant's answer was cut off (it ran out of room); try a narrower question"
TIMEOUT = "The assistant did not answer in time"
TOO_LARGE = "The question needs more context than the assistant can read (the prompt is too large)"
UNEXPECTED = "The assistant failed unexpectedly; try again"
ARN = re.compile(r"arn:aws[\w-]*:[^\s,;\"']+")

_clients = None   # real clients, made once per container
_library = None   # (library, tables, rules, read_at): read_at is _clock() when the read began


# ----------------------------------------------------------------------------------------------- the prompt

ROLE = """\
You are the SQL assistant of a research page about prediction-market data: Kalshi and Polymarket markets matched into \
pairs, their order books and trades, and the results computed from them. The user asks a question in plain English. \
You answer by calling the tool `answer` with one SQL query and a short explanation.

The query is read-only: exactly one SELECT or WITH statement, with no ';' and nothing that writes, creates or drops."""

HOW_TO_WRITE = """\
How to write the query
- Use only the tables and columns listed under "Tables" below. Never invent a table, a column or a value. If the \
question needs data that is not there, say so in the explanation and write the closest query the data supports.
- Prefer the library's patterns. The library queries below are checked and answer the common questions: when one is \
close to what is asked, start from it and change what the question changes (filters, grouping, columns), keeping its \
way of joining pairs, of treating covered and suspect rows, of taking medians and of rounding.
- The library queries carry blanks such as {{from}} that the page fills in. Never write a blank: write literal values \
(dates as 'YYYY-MM-DD' text, since `date` is text).
- Always filter the large tables on `date` so that only the days needed are read. When the question names no dates, \
use the newest days of the data, for example \
`date IN (SELECT DISTINCT date FROM daily_quality ORDER BY date DESC LIMIT 7)` for the last 7 days, and say so in the \
explanation.
- End the query with an ORDER BY that fixes the order of the rows completely, and keep long results short with a LIMIT \
when the question does not ask for everything.
- The explanation is a few plain sentences a researcher can check: what the query computes, every assumption you made \
(dates, thresholds, which direction or pairs, how a term was read), and what the columns mean where that is not \
obvious. Do not repeat the SQL.
- When the user's editor SQL is given it is what they are working on: use it as context, and start from it when the \
question asks to change or explain it."""

TABLES_INTRO = """\
Tables and columns (the only ones that exist; the Glue names, the same in both engines; empty means NULL). A large \
table is big: always filter it on `date`."""

LIBRARY_INTRO = """\
Library queries: each starts with comment lines describing the question, then the query. {{name}} is a blank the page \
fills in; you write literal values instead."""

RULES_INTRO = """\
The library's portability rules. They keep a query running in both DuckDB and Athena, so they matter for the engine \
"both". A query breaks them when:"""

DIALECTS = {
    "both": """\
Engine: both. The query must run unchanged in DuckDB (in the browser) and in Amazon Athena (Trino), so stay inside \
the portable subset the library uses: window functions with ROWS or RANGE frames that start at UNBOUNDED PRECEDING, \
FILTER (WHERE ...), max_by and min_by, bool_or, greatest and least, lpad, ||, round and CAST(x AS type). Wrap anything \
that can be empty in coalesce inside greatest and least (Athena returns empty if any argument is empty, DuckDB \
ignores it). Never divide two integers (Athena truncates, DuckDB does not): divide by a decimal such as 60000.0 or by \
nullif(x, 0). Build times shown as text from the date and the minute of the day with lpad, not with time functions. \
"Typical" means the exact median, computed with window functions (no median() and no approximate percentiles). Sums \
of floating-point columns are taken as exact decimals, sum(CAST(x AS DECIMAL(38, 12))), and each shown number is \
rounded and then cast to DECIMAL so both engines print it the same way. Answer with engine "both".""",
    "browser": """\
Engine: browser. The query runs in DuckDB (the DuckDB-WASM version the page pins) only, over the Parquet files of the \
days the page loads. Standard SQL and DuckDB's own functions are allowed as long as that version runs them; the \
table, column and date rules above still apply. Answer with engine "duckdb".""",
    "athena": """\
Engine: athena. The query runs in Amazon Athena (engine version 3, Trino SQL) only, which is billed by the bytes it \
scans, so the date filter on the large tables matters most. Trino functions are allowed (for example \
approx_percentile, date_diff, from_unixtime, element_at, cardinality); DuckDB-only syntax is not (::, //, QUALIFY, \
list_* and struct_* functions, ILIKE, a named WINDOW clause). Dividing two integers truncates: divide by a decimal or \
by nullif(x, 0). Answer with engine "athena".""",
}

TOOL = {"toolSpec": {
    "name": TOOL_NAME,
    "description": "Give the final answer: one read-only SQL query for the question and a short explanation.",
    "inputSchema": {"json": {
        "type": "object",
        "properties": {
            "sql": {"type": "string", "description": "The query: exactly one SELECT or WITH statement, no ';' and no "
                                                     "{{blanks}}, using only the listed tables and columns."},
            "explanation": {"type": "string", "description": "A few plain-English sentences: what the query computes, "
                                                             "the assumptions made, what the columns mean."},
            "engine": {"type": "string", "enum": list(ANSWER_ENGINES),
                       "description": "Where the query runs: \"both\" (DuckDB and Athena), \"duckdb\" or \"athena\"."}},
        "required": ["sql", "explanation", "engine"]}}}}


def render_tables(tables):
    lines = []
    for table in tables.get("tables", []):
        size = table.get("size")
        partitions = ", ".join(table.get("partitions", []))
        notes = "; ".join(filter(None, [f"{size} table" if size else "", f"partitions: {partitions}" if partitions
                                        else ""]))
        lines.append(f"TABLE {table['name']}" + (f" ({notes})" if notes else ""))
        if table.get("description"):
            lines.append("  " + table["description"])
        for column in table.get("columns", []):
            lines.append(f"  - {column['name']} ({column.get('type', '')}): {column.get('description', '')}")
        lines.append("")
    return "\n".join(lines).rstrip()


def render_rules(rules):
    """One line per rule of lint_rules.json. A forbidden rule's message names what it rejects ("ASOF joins"); the
    other rules' messages continue the sentence "it ..." ("divides by something that ...")."""
    lines = []
    for rule in rules.values():
        if isinstance(rule, list):
            lines += [f"- it uses {item['message']}" for item in rule if isinstance(item, dict) and item.get("message")]
        elif isinstance(rule, dict) and rule.get("message"):
            lines.append("- it " + rule["message"].replace("{start}", "a row offset or CURRENT ROW"))
    return "\n".join(lines)


def render_library(library):
    return "\n\n".join(f"### {item['id']}\n{item['text'].rstrip()}" for item in library)


def static_text(engine, library, tables, rules):
    return "\n\n".join([ROLE, HOW_TO_WRITE, "## Tables\n" + TABLES_INTRO + "\n\n" + render_tables(tables),
                        "## Library queries\n" + LIBRARY_INTRO + "\n\n" + render_library(library),
                        "## Rules\n" + RULES_INTRO + "\n" + render_rules(rules),
                        "## Engine\n" + DIALECTS[engine]])


def question_text(question, engine, editor_sql, retry):
    parts = [f"Question: {question}", f"Engine: {engine}"]
    if editor_sql:
        parts.append("The SQL now in the user's editor (context; it may be unrelated or unfinished):\n"
                     f"```sql\n{editor_sql}\n```")
    if retry:
        failed = ["Your previous answer to this question did not work."]
        if retry.get("sql"):
            failed.append(f"Its SQL:\n```sql\n{retry['sql']}\n```")
        if retry.get("error"):
            failed.append(f"The error:\n{retry['error']}")
        failed.append("Answer again with a query that fixes it; keep what was right.")
        parts.append("\n".join(failed))
    return "\n\n".join(parts)


def build_request(question, engine, editor_sql, retry, library, tables, rules, model_id):
    """The Converse request. `engine` is the question's: "both", "browser" or "athena". `retry` is None or
    {"sql": the previous answer's SQL or None, "error": its error or None}. `library` is a list of
    {"id", "text"} (every query file, header and body); `tables` and `rules` are tables.json and lint_rules.json as
    loaded. The static part (role, tables, library, rules, the engine's dialect) comes first and ends with the cache
    point; only the question part, in `messages`, changes from question to question. The tool choice is auto: the 5.5
    models reject a forced one ("tool" or "any"), and with auto they call `answer` as the prompt tells them (a reply
    without the call is NO_SQL, see parse_answer). Thinking is always on and counts toward maxTokens."""
    return {"modelId": model_id,
            "system": [{"text": static_text(engine, library, tables, rules)}, {"cachePoint": {"type": "default"}}],
            "messages": [{"role": "user", "content": [{"text": question_text(question, engine, editor_sql, retry)}]}],
            "toolConfig": {"tools": [TOOL], "toolChoice": {"auto": {}}},
            "inferenceConfig": {"maxTokens": common.MAX_OUTPUT_TOKENS}}


def request_size(request):
    """The request's length in characters: what MAX_INPUT_TOKENS x CHARS_PER_TOKEN limits."""
    return len(json.dumps(request, ensure_ascii=False))


def parse_answer(response):
    """{"sql", "explanation", "engine"} from the `answer` tool call of a Converse response. The SQL has its
    surrounding whitespace and one trailing ';' (with the whitespace before it) taken off: the page and the API accept
    one statement, and a final ';' is how models end one. A ValueError carrying the message for the user when the
    reply ran out of tokens (CUT_OFF: its tool call is incomplete or unreliable), when there is no such call or no
    SQL in it, or the engine is not one of the three."""
    if response.get("stopReason") == "max_tokens":
        raise ValueError(CUT_OFF)
    content = ((response.get("output") or {}).get("message") or {}).get("content") or []
    for block in content:
        use = block.get("toolUse")
        if not use or use.get("name") != TOOL_NAME:
            continue
        args = use.get("input") or {}
        sql = args.get("sql")
        if not isinstance(sql, str):
            continue
        sql = sql.strip()
        if sql.endswith(";"):
            sql = sql[:-1].rstrip()
        if not sql:
            continue
        if args.get("engine") not in ANSWER_ENGINES:
            raise ValueError(BAD_ANSWER)
        explanation = args.get("explanation")
        return {"sql": sql, "explanation": explanation if isinstance(explanation, str) else "",
                "engine": args["engine"]}
    raise ValueError(NO_SQL)


def usage_of(response):
    usage = response.get("usage") or {}
    return {"input": usage.get("inputTokens", 0), "output": usage.get("outputTokens", 0),
            "cache_read": usage.get("cacheReadInputTokens", 0), "cache_write": usage.get("cacheWriteInputTokens", 0)}


# ----------------------------------------------------------------------------------------------- the library

def load_library(s3):
    """(library, tables, rules) from the site's published copy in the data bucket: library is [{"id", "file",
    "text"}, ...] in index order, tables and rules are tables.json and lint_rules.json. A container keeps what it read
    for LIBRARY_TTL_SECONDS (by its monotonic clock, from when the read began), then reads it again."""
    global _library
    if _library is None or _clock() - _library[3] >= LIBRARY_TTL_SECONDS:
        bucket = os.environ["BUCKET"]
        read_at = _clock()

        def read(name):
            return s3.get_object(Bucket=bucket, Key="library/" + name)["Body"].read().decode("utf-8")
        library = [{"id": entry["id"], "file": entry["file"], "text": read(entry["file"])}
                   for entry in json.loads(read("index.json"))["queries"]]
        _library = (library, json.loads(read("tables.json")), json.loads(read("lint_rules.json")), read_at)
    return _library[:3]


# ----------------------------------------------------------------------------------------------- clients

def _clock():
    return time.monotonic()


def bedrock_config():
    return Config(connect_timeout=BEDROCK_CONNECT_TIMEOUT, read_timeout=BEDROCK_READ_TIMEOUT,
                  retries={"total_max_attempts": 1})


def check_conditional_writes(s3):
    """Log an ERROR naming the boto3 version if `s3`'s put_object cannot send IfMatch (the botocore service model
    lacks it): every record write would then fail on the first call, leaving the question pending until the API
    gives up on it. Run when the real clients are made, so it shows once per container, before any question."""
    import boto3
    if "IfMatch" not in s3.meta.service_model.operation_model("PutObject").input_shape.members:
        logging.error("boto3 %s cannot send IfMatch with put_object (boto3 1.35.6x or later can): the assistant "
                      "cannot finish any record. Use a Lambda runtime with a newer boto3, or package one.",
                      boto3.__version__)


def make_clients():
    import boto3
    # S3 and DynamoDB answer in milliseconds: a hang is a failure, and a short one
    quick = Config(connect_timeout=5, read_timeout=10, retries={"max_attempts": 2})
    clients = {"s3": boto3.client("s3", config=quick),
               "dynamodb": boto3.resource("dynamodb", config=quick).Table(os.environ["SPEND_TABLE"]),
               "bedrock": boto3.client("bedrock-runtime", config=bedrock_config())}
    check_conditional_writes(clients["s3"])
    return clients


def error_text(error):
    """What the user is told when the call to Bedrock failed: its message, without ARNs."""
    if isinstance(error, (ReadTimeoutError, ConnectTimeoutError)):
        return TIMEOUT
    message = error.response.get("Error", {}).get("Message") if isinstance(error, ClientError) else str(error)
    return ("The assistant could not answer: " + ARN.sub("<arn>", message or type(error).__name__))[:500]


# ----------------------------------------------------------------------------------------------- the job

class Job:
    """One question: what has been learned (the record, the cost) and what has been settled (record, money)."""

    def __init__(self, clients, id, started, context=None):
        self.s3, self.table, self.bedrock = clients["s3"], clients["dynamodb"], clients["bedrock"]
        self.bucket, self.id, self.started, self.context = os.environ["BUCKET"], id, started, context
        self.record = self.etag = None      # the pending record and its version, as read
        self.usage = self.cost = None       # once Bedrock answered: its tokens and what they cost (USD)
        self.cost_micros = 0
        self.finished = False               # a write of the record has been tried (once only)
        self.settled = False                # the reservation is given back and the cost charged

    def remaining(self):
        """Seconds left before the worker must be done: by its own clock, and by the function's (the lambda
        context, when given) less the margin kept back for the record and the money."""
        left = self.started + DEADLINE_SECONDS - _clock()
        if self.context is not None:
            left = min(left, self.context.get_remaining_time_in_millis() / 1000 - FUNCTION_MARGIN_SECONDS)
        return left

    def run(self):
        s3, id = self.s3, self.id
        self.record, self.etag = common.read_record(s3, self.bucket, id)
        if self.record is None:
            logging.error("no record for question %s", id)
            return
        if self.record["state"] != "pending":
            logging.warning("question %s is already %s: nothing to do", id, self.record["state"])
            return
        record = self.record
        model = record.get("model") or os.environ["MODEL"]
        model_id = os.environ[PROFILE_ENV[model]]
        library, tables, rules = load_library(s3)
        request = build_request(record["question"], record["engine"], record.get("editor_sql"), self.retry(record),
                                library, tables, rules, model_id)
        if request_size(request) > common.MAX_INPUT_TOKENS * CHARS_PER_TOKEN:
            logging.error("the prompt for %s is %d characters: more than the reservation pays for",
                          id, request_size(request))
            return self.finish({"state": "error", "error": TOO_LARGE})
        if self.remaining() < BEDROCK_CONNECT_TIMEOUT + BEDROCK_READ_TIMEOUT:
            logging.warning("question %s: %.0f s left, not enough for the call", id, self.remaining())
            return self.finish({"state": "error", "error": TIMEOUT})
        try:
            response = self.bedrock.converse(**request)
        except Exception as error:
            logging.warning("Bedrock failed for %s: %s: %s", id, type(error).__name__, error)
            return self.finish({"state": "error", "error": error_text(error)})
        self.usage = usage_of(response)
        self.cost = common.cost_usd(model, self.usage)
        self.cost_micros = common.micros(self.cost)  # Bedrock answered: this is owed, whatever the answer is worth
        try:
            answer = parse_answer(response)
        except ValueError as error:
            return self.finish({"state": "error", "error": str(error)})
        self.finish({"state": "done", "answer": answer, "error": None})

    def retry(self, record):
        """The previous answer's SQL (from the record the retry names) and the error the user saw, or None."""
        if not record.get("retry_of") and not record.get("retry_error"):
            return None
        sql = None
        if record.get("retry_of"):
            previous = common.read_record(self.s3, self.bucket, record["retry_of"])[0]
            sql = ((previous or {}).get("answer") or {}).get("sql")
        return {"sql": sql, "error": record.get("retry_error")}

    def finish(self, fields):
        """Write the final record over the version read as pending, then give the reservation back. If another
        caller finished the record meanwhile (the API's timeout), write nothing and charge the cost directly."""
        self.finished = True
        record = {**self.record, **fields, "usage": self.usage, "cost_usd": self.cost,
                  "ms": int(round((_clock() - self.started) * 1000))}
        try:
            written = common.put_record(self.s3, self.bucket, record, if_match=self.etag)
        except Exception:
            logging.exception("could not write the record of %s", self.id)
            return  # the record stays pending; close() still gives the reservation back, with the cost
        if not written:
            self.charge_directly("the record is no longer pending (the API gave up on the question)")
            return
        self.settle()

    def settle(self):
        """Give the reservation back and charge the cost; if it was already given back, charge the cost directly."""
        if not common.release(self.table, self.id, self.cost_micros):
            self.charge_directly("its reservation was already released")
        self.settled = True

    def charge_directly(self, reason):
        if self.cost_micros:
            logging.warning("question %s: %s; charging its cost of %d micro-dollars to the month directly",
                            self.id, reason, self.cost_micros)
            common.charge(self.table, self.id, self.cost_micros)
        self.settled = True

    def close(self):
        if not self.settled:
            try:
                self.settle()
            except Exception:
                logging.exception("could not release the reservation of %s", self.id)


def handler(event, context, clients=None):
    """Lambda entry. `context` is the lambda context (its remaining time is a backstop for the deadline) or None.
    `clients` (tests): s3, dynamodb (the spend Table) and bedrock; None uses real boto3 clients, made once per
    container. Does not raise (a missing environment variable apart)."""
    global _clients
    id = (event or {}).get("id")
    if not isinstance(id, str) or not common.QUESTION_ID.fullmatch(id):
        logging.error("the worker was started without a question id: %r", event)
        return None
    if clients is None:
        if _clients is None:
            _clients = make_clients()
        clients = _clients
    job = Job(clients, id, _clock(), context)
    try:
        job.run()
    except Exception:
        logging.exception("the assistant failed on question %s", id)
        if job.record is not None and not job.finished:
            try:
                job.finish({"state": "error", "error": UNEXPECTED})
            except Exception:
                logging.exception("could not record the failure of %s", id)
    finally:
        job.close()
    return None
