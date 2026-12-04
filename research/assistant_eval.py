"""Which model writes SQL that compiles and answers the question, Opus 5.5 or Sonnet 5.5? Run from a laptop.

    python -m research.assistant_eval --source data/raw-local --models opus-5-5,sonnet-5-5 --out eval.csv
    python -m research.assistant_eval --source data/raw-local --only 3 --out one.csv      # just question 3

Every question of research/assistant_eval_questions.json (20 plain-English questions; --only N picks one) is asked of
every model with the assistant worker's own prompt (assistant_worker.build_request, so the comparison measures what the
page would send): the library (every research/queries/*.sql file, sorted), research/site_data/tables.json and
lint_rules.json, no editor SQL, the engine given by --engine (default both: the page's Auto, and the strictest). The
first answer is checked as the page's self-check does, with DuckDB's EXPLAIN on this laptop over the published results
of --source (a local store directory) for the newest 7 data days; when it does not compile, the model is asked once
more with its SQL and DuckDB's error. A first answer that is not usable at all (no SQL, or cut off at the token limit)
is not retried: it counts as not compiling, and the reason is on stderr.

The Bedrock client is boto3's "bedrock-runtime" in us-east-2 from the default AWS profile; the models are called through
their global cross-region profiles (MODEL_IDS, the ones infra/stack.yaml's application profiles copy). This script
calls Bedrock for real (about $2-5 for all 40 rows) and nothing else on AWS.

The CSV (--out) has one row per question and model, written as the run goes, with the columns
    question, model                the question's text and the model's name
    compiled_first                 true if the first answer's SQL passed EXPLAIN
    compiled_after_retry           true if the first answer did, or the retry's did (no retry: same as compiled_first)
    seconds                        wall time of the FIRST Converse call (the retry's time is not included)
    input_tokens, output_tokens    over both calls; the input includes the cache-read and cache-write tokens
    cost_usd                       over both calls, from the prices in infra/api/common.py
    sql                            the SQL to read: the retry's if there was one and it gave SQL, else the first's
    answered                       left blank: the reader fills in by hand whether the SQL answers the question
`--engine athena` or `browser` only changes what the model is told: the check is always DuckDB's, so Athena-only
syntax counts as not compiling there.
"""
import argparse
import csv
import datetime
import json
import os
import sys
import time

import duckdb

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, "infra", "api")):    # the Lambda package is flat: assistant_worker imports common
    if path not in sys.path:
        sys.path.insert(0, path)

import assistant_worker  # noqa: E402
import common  # noqa: E402
from analysis.data import open_data  # noqa: E402
from research import library  # noqa: E402
from research.query import NO_DAYS  # noqa: E402  (open the data without viewing any file: the views are made here)

REGION = "us-east-2"
# the global profiles infra/stack.yaml's application profiles copy (CopyFrom); tests/test_assistant_eval.py checks it
MODEL_IDS = {"opus-5-5": "global.anthropic.claude-opus-5-5", "sonnet-5-5": "global.anthropic.claude-sonnet-5-5"}
ENGINES = ("both", "browser", "athena")
COLUMNS = ("question", "model", "compiled_first", "compiled_after_retry", "seconds", "input_tokens", "output_tokens",
           "cost_usd", "sql", "answered")
DATA_DAYS = 7
QUESTIONS = os.path.join(ROOT, "research", "assistant_eval_questions.json")
SITE_DATA = os.path.join(ROOT, "research", "site_data")      # tables.json and lint_rules.json, built with the page


def _clock():
    return time.monotonic()


def make_client():
    """boto3's Bedrock runtime client, default profile. A large model's answer can take minutes, and a throttled
    call is retried by botocore before it gives up."""
    import boto3
    from botocore.config import Config
    config = Config(connect_timeout=10, read_timeout=300, retries={"mode": "standard", "max_attempts": 6})
    return boto3.client("bedrock-runtime", region_name=REGION, config=config)


def load_json(folder, name):
    path = os.path.join(folder, name)
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        raise SystemExit("error: %s is missing (the prompt needs it: it is built with the research page's site data)"
                         % path) from None


def read_library(folder):
    """[{"id": file stem, "text": file text}] for every .sql file of the folder, sorted by name."""
    items = []
    for name in sorted(n for n in os.listdir(folder) if n.endswith(".sql")):
        with open(os.path.join(folder, name), encoding="utf-8") as f:
            items.append({"id": name[:-4], "text": f.read()})
    return items


def open_views(source):
    """(DuckDB connection, from, to): views over the published results of `source` (a local store directory), the
    large tables over the newest DATA_DAYS days (calendar days back from the last day with results, no earlier than the
    first) and the small ones over every day, as library.views builds them. Compiling needs the views' columns only."""
    data = open_data(source, None, *NO_DAYS, None)
    first, last = library.data_dates(data)
    start = max(first, (datetime.date.fromisoformat(last) - datetime.timedelta(days=DATA_DAYS - 1)).isoformat())
    con = duckdb.connect()
    library.views(con, data, start, last)
    return con, start, last


def compile_error(con, sql):
    """None if DuckDB plans the SQL (EXPLAIN reads no data rows), else its error message."""
    try:
        con.execute("EXPLAIN " + sql)
    except duckdb.Error as error:
        return str(error)
    return None


class Evaluation:
    """Asks the questions with one prompt (library, tables, rules, engine) and checks the answers on one connection."""

    def __init__(self, client, con, library_items, tables, rules, engine):
        self.client, self.con, self.engine = client, con, engine
        self.library, self.tables, self.rules = library_items, tables, rules

    def converse(self, model, question, retry=None):
        """(response, seconds) of one Converse call: the worker's request for this question, no editor SQL."""
        request = assistant_worker.build_request(question, self.engine, None, retry, self.library, self.tables,
                                                 self.rules, MODEL_IDS[model])
        started = _clock()
        response = self.client.converse(**request)
        return response, _clock() - started

    @staticmethod
    def sql_of(response):
        """The answer's SQL, or None (with the reason on stderr) when the worker's parse_answer rejects the reply."""
        try:
            return assistant_worker.parse_answer(response)["sql"]
        except ValueError as error:
            print("  no usable answer: %s" % error, file=sys.stderr)
            return None

    def row(self, question, model):
        response, seconds = self.converse(model, question)
        responses = [response]
        sql, first, after = self.sql_of(response), False, False
        if sql is not None:
            error = compile_error(self.con, sql)
            first = after = error is None
            if error is not None:   # the page's self-check: one retry with the SQL and DuckDB's message
                retry, _ = self.converse(model, question, {"sql": sql, "error": error})
                responses.append(retry)
                fixed = self.sql_of(retry)
                if fixed is not None:
                    sql = fixed
                    after = compile_error(self.con, sql) is None
        usages = [assistant_worker.usage_of(r) for r in responses]
        return {"question": question, "model": model, "compiled_first": _flag(first),
                "compiled_after_retry": _flag(after), "seconds": round(seconds, 2),
                "input_tokens": sum(u["input"] + u["cache_read"] + u["cache_write"] for u in usages),
                "output_tokens": sum(u["output"] for u in usages),
                "cost_usd": round(sum(common.cost_usd(model, u) for u in usages), 6),
                "sql": sql or "", "answered": ""}


def _flag(value):
    return "true" if value else "false"


def main(argv=None, client=None, folder=library.QUERIES_DIR, site_data=SITE_DATA):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", required=True, help="local store directory holding curated/manifest.json")
    ap.add_argument("--models", default=",".join(MODEL_IDS), help="comma-separated: %s (default: both)"
                                                                  % ", ".join(MODEL_IDS))
    ap.add_argument("--only", type=int, metavar="N", help="ask only question N of the questions file")
    ap.add_argument("--engine", choices=ENGINES, default="both", help="the engine the questions name (default: both)")
    ap.add_argument("--out", required=True, metavar="CSV", help="the CSV to write")
    args = ap.parse_args(argv)
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    for model in models:
        if model not in MODEL_IDS:
            ap.error("unknown model %r: use %s" % (model, " or ".join(MODEL_IDS)))
    if not models:
        ap.error("--models is empty")
    with open(QUESTIONS, encoding="utf-8") as f:
        questions = json.load(f)
    if args.only is not None:
        questions = [q for q in questions if q["n"] == args.only]
        if not questions:
            ap.error("no question %d: they are numbered 1 to 20" % args.only)
    tables, rules = load_json(site_data, "tables.json"), load_json(site_data, "lint_rules.json")
    library_items = read_library(folder)
    con, start, end = open_views(args.source)
    print("compiling against the data of %s to %s; %d queries in the prompt" % (start, end, len(library_items)),
          file=sys.stderr)
    evaluation = Evaluation(client or make_client(), con, library_items, tables, rules, args.engine)
    total, done, count = 0.0, 0, len(questions) * len(models)
    try:
        with open(args.out, "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=COLUMNS)
            writer.writeheader()
            for q in questions:
                for model in models:
                    row = evaluation.row(q["question"], model)
                    writer.writerow(row)
                    total, done = total + row["cost_usd"], done + 1
                    print("%d/%d  question %d (%s), %s: compiled first %s, after retry %s, %.1f s, $%.4f"
                          % (done, count, q["n"], q["source"], model, row["compiled_first"],
                             row["compiled_after_retry"], row["seconds"], row["cost_usd"]), file=sys.stderr)
    finally:
        con.close()
    print("%d rows in %s, $%.4f in all; fill in the `answered` column by reading each sql"
          % (done, args.out, total), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
