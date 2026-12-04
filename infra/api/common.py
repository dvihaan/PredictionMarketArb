"""Shared by the API function (query_api.py) and the assistant worker (assistant_worker.py), which ship in one package.

Ids and record keys
    new_id(now)      "YYYYMMDD-<32 hex>", e.g. 20261203-9f2c...   (now: an aware datetime, UTC)
    record_key(id)   "assistant/YYYY/MM/DD/<id>.json" in the data bucket; private, never deleted

The record (JSON) is written by the API with state "pending" and finished by the worker:
    {"id", "state": "pending" | "done" | "error", "created": "YYYY-MM-DDTHH:MM:SSZ",
     "question", "engine": "both" | "browser" | "athena", "editor_sql": str | null,
     "retry_of": id | null, "retry_error": str | null,    # the request's retry_of and error: the previous answer's
                                                           # SQL is in the record named by retry_of
     "model": "opus-5-5", "answer": {"sql", "explanation", "engine": "both" | "duckdb" | "athena"} | null,
     "error": str | null, "usage": {"input", "output", "cache_read", "cache_write"} | null, "cost_usd": float | null,
     "ms": int | null}
A record leaves "pending" only through a conditional put (read_record's ETag as IfMatch, put_record), so whoever
writes second finds out and leaves the record alone.

The spend table (DynamoDB, key "pk", amounts in millionths of a dollar):
    month#YYYY-MM            committed_micros (spent plus reserved), spent_micros, inflight
    minute#YYYY-MM-DDTHH:MM  asks, ttl
    ask#<id>                 max_micros (the reservation), asked_ms (epoch ms; the API's sweep of questions nobody
                             polled), ttl; exists until released
"""
import json
import re
import uuid

from botocore.exceptions import ClientError

MAX_INPUT_TOKENS = 60000
MAX_OUTPUT_TOKENS = 12000  # the model's thinking counts toward it: an answer took 2,000 to 3,700 tokens in all
LOST_WRITE = ("PreconditionFailed", "ConditionalRequestConflict")
QUESTION_ID = re.compile(r"[0-9]{8}-[0-9a-f]{32}")  # what new_id makes

# USD per million tokens (AWS Pricing API, 2026-12-03, global inference profiles)
PRICES = {
    "opus-5-5": {"input": 4.00, "output": 20.00, "cache_write": 5.00, "cache_read": 0.20},
    "sonnet-5-5": {"input": 2.00, "output": 10.00, "cache_write": 2.50, "cache_read": 0.10},
}


def new_id(now):
    return f"{now:%Y%m%d}-{uuid.uuid4().hex}"


def record_key(id):
    return f"assistant/{id[:4]}/{id[4:6]}/{id[6:8]}/{id}.json"


def month_pk(year_month):
    return f"month#{year_month}"


def ask_pk(id):
    return f"ask#{id}"


def micros(usd):
    return int(round(usd * 1_000_000))


def cost_usd(model, usage):
    """usage holds token counts under input, output, cache_read, cache_write (missing ones are 0)."""
    prices = PRICES[model]
    return round(sum(usage.get(kind, 0) * price for kind, price in prices.items()) / 1_000_000, 6)


def max_cost_usd(model):
    """The most one call may cost: both token maxima, every input token at the higher of the input and the
    cache-write price (a first call writes the cache, which costs more than plain input)."""
    prices = PRICES[model]
    input_price = max(prices["input"], prices["cache_write"])
    return round((MAX_INPUT_TOKENS * input_price + MAX_OUTPUT_TOKENS * prices["output"]) / 1_000_000, 6)


def conditional_check_failed(error):
    return error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"


def read_record(s3, bucket, id):
    """(record, etag) of a question's record in the data bucket; (None, None) if there is none."""
    try:
        response = s3.get_object(Bucket=bucket, Key=record_key(id))
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") in ("NoSuchKey", "404", "NotFound"):
            return None, None
        raise
    return json.loads(response["Body"].read()), response["ETag"]


def put_record(s3, bucket, record, if_match=None):
    """Write a record. With `if_match` (the ETag it was read with) the write happens only if the record is still
    that version: True if written, False if someone else wrote it meanwhile (S3's PreconditionFailed, or its
    ConditionalRequestConflict while another write to the key is in progress), and then nothing is changed."""
    arguments = {"Bucket": bucket, "Key": record_key(record["id"]), "Body": json.dumps(record).encode(),
                 "ContentType": "application/json"}
    if if_match is not None:
        arguments["IfMatch"] = if_match
    try:
        s3.put_object(**arguments)
    except ClientError as e:
        if if_match is not None and e.response.get("Error", {}).get("Code") in LOST_WRITE:
            return False
        raise
    return True


def release(table, id, actual_micros, now=None):
    """Give back a question's reservation and charge what it actually cost (0 if it never ran).

    Only the first caller for an id does anything (the delete of ask#<id> carries a condition, so a second caller
    from the API's timeout, the worker or a retry finds nothing to delete); it returns True, the others False.
    The winner moves the month's total from the reserved maximum to the actual cost, adds the actual cost to
    spent_micros and takes the question out of inflight. The month is the one in the id, whenever this runs;
    `now` is accepted so callers pass their clock, and does not decide anything.
    `table` is a boto3 DynamoDB Table (or a fake with the same methods).

    Order, so that two callers never leave a record and the spend disagreeing:
      - a caller that has the result (the worker, done or error) writes the record FIRST (a conditional put, over
        the version it read as pending), then calls release with the cost; that way the record is final by the
        time the reservation is given back. If the put finds the record no longer pending, or release comes back
        False (the API gave up in between), the cost is still owed: charge() it.
      - a caller that only gives up (the API's answer timeout and its sweep of stale asks) calls release(0) FIRST
        and writes its "did not answer in time" error if the record is still pending, by a conditional put over the
        version it read, whether or not it won the release (a worker whose record write failed releases with its
        cost and leaves the record pending; nothing else would ever finish it).
      - False means another caller already released: the money is settled, so release is not repeated and nothing
        is charged again; a record that is no longer pending is never overwritten (re-read it).
    False also comes back for an id that never had an ask# item; the API reverses the month itself in that case
    (query_api.ask, when writing the ask# item failed).
    """
    try:
        old = table.delete_item(Key={"pk": ask_pk(id)}, ConditionExpression="attribute_exists(pk)",
                                ReturnValues="ALL_OLD")["Attributes"]
    except ClientError as e:
        if conditional_check_failed(e):
            return False
        raise
    actual = int(actual_micros or 0)
    table.update_item(
        Key={"pk": month_pk(f"{id[:4]}-{id[4:6]}")},
        UpdateExpression="ADD committed_micros :delta, spent_micros :actual, inflight :minus_one",
        ExpressionAttributeValues={":delta": actual - int(old["max_micros"]), ":actual": actual, ":minus_one": -1})
    return True


def charge(table, id, actual_micros):
    """Charge a cost to the month of the id for a question whose reservation was already given back (release(0) by
    the API's timeout, before the worker finished): spent and committed go up by the cost, inflight is untouched."""
    actual = int(actual_micros)
    table.update_item(Key={"pk": month_pk(f"{id[:4]}-{id[4:6]}")},
                      UpdateExpression="ADD committed_micros :actual, spent_micros :actual",
                      ExpressionAttributeValues={":actual": actual})
