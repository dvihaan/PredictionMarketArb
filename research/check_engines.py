"""The engine check: run every library query in DuckDB and in Athena and compare the rows.

    python -m research.check_engines --from 2026-11-24 --to 2026-11-26
    python -m research.check_engines --from 2026-11-24 --to 2026-11-26 --only q01,q05 --set n_s=1.5
    python -m research.check_engines --from 2026-11-24 --to 2026-11-26 --source data/raw-local

The library must give the same answer in both engines (design 5.4). For each query this fills the defaults with `from`
and `to` replaced by the two days given, a required pair filter set to the busiest pair in that range (most
pair_quotes rows), then `--set name=value` on top (applied to each selected query that has a filter of that name,
ignored by the others; a name no selected query has is an error). The filled SQL runs in DuckDB over the published
results and the very same text runs in Athena. Rows are compared cell by cell as text (NULL is "", a decimal keeps its
scale, true/false are lower case) and in order, since every query fixes its order.

Prints one line per query, `q01_gap_overview  OK  57 rows  4.1 MB` or `q03_opportunities  DIFF 3 of 57 rows` followed
by the first three differences (row numbers count from 1), and last the megabytes Athena scanned and what that costs at
$5 per TB. A match with no rows at all reads `OK  0 rows (empty in both)`: it agrees but proves little. A query that
fails in either engine, or cannot be filled, is an ERROR line and the check goes on. An Athena query still unfinished
after 10 minutes, or one the run is interrupted (Ctrl-C) during, is stopped so that it stops scanning. Exit code 0 when
every query matches, 1 when any does not, 2 when the check cannot start (130 when interrupted).

The workgroup, database and (without --source) the data bucket come from the stack's outputs (AthenaWorkGroupName,
GlueDatabaseName, DataBucketName) with the usual AWS credentials; none of them is ever printed, and error messages
have them (and any account number or s3:// address) blanked out.
"""
import argparse
import datetime
import itertools
import os
import re
import sys
import time

import duckdb

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from analysis.data import open_data  # noqa: E402
from research import library  # noqa: E402
from research.query import NO_DAYS  # noqa: E402

DOLLARS_PER_TB = 5.0
SHOWN = 3                                   # differences listed per query
CELL_WIDTH = 60                             # longest cell written in a difference
PAGE = 1000                                 # rows per get_query_results call (Athena's limit)
ACCOUNT_ID = re.compile(r"(?<![0-9])[0-9]{12}(?![0-9])")
S3_ADDRESS = re.compile(r"s3://\S+")
SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://([^/]*)")      # a web or s3 address; its group is the host or bucket
MAX_WAIT_S = 600                            # an Athena query unfinished after this long is stopped


class AthenaError(RuntimeError):
    """An Athena query that did not succeed; the message holds its id, final state and Athena's reason."""


# ---- comparing -------------------------------------------------------------------------------------------------

def normalize(v):
    """A DuckDB value as the text Athena returns for the same value: NULL is "", booleans are true/false, floats are
    their shortest repr, anything else (Decimal keeps its scale, int, str) is str(v)."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return repr(v)
    return str(v)


def compare(duck, athena):
    """The differences between DuckDB's rows and Athena's (lists of texts), compared in order: a list of
    (row index from 0, DuckDB's normalized row, Athena's normalized row), the row being () where one engine has fewer
    rows."""
    diffs = []
    for i in range(max(len(duck), len(athena))):
        d = tuple(normalize(v) for v in duck[i]) if i < len(duck) else ()
        a = tuple(normalize(v) for v in athena[i]) if i < len(athena) else ()
        if d != a:
            diffs.append((i, d, a))
    return diffs


# ---- Athena ----------------------------------------------------------------------------------------------------

def _stop(client, qid):
    """Ask Athena to stop a query (it keeps scanning, and being billed, otherwise); a failure to do so is ignored so
    that it cannot hide the reason the query is being stopped."""
    try:
        client.stop_query_execution(QueryExecutionId=qid)
    except Exception:
        pass


def athena_rows(client, sql, database, workgroup, poll_s=1.0, sleep=time.sleep, max_wait_s=MAX_WAIT_S,
                clock=time.monotonic):
    """(columns, rows, bytes scanned) of `sql` run in Athena through boto3's `client`, rows and columns as text (a
    NULL is ""). Waits for the query (checking every `poll_s` seconds, `sleep` and `clock` being injectable), follows
    NextToken through the pages and drops the header row of the first one. AthenaError, with Athena's reason, when
    the query FAILED or was CANCELLED. A query still unfinished after `max_wait_s` seconds is stopped with
    stop_query_execution and raises AthenaError; an interruption (Ctrl-C) while waiting also stops the query and is
    then re-raised."""
    qid = client.start_query_execution(QueryString=sql, QueryExecutionContext={"Database": database},
                                       WorkGroup=workgroup)["QueryExecutionId"]
    deadline = clock() + max_wait_s
    try:
        while True:
            execution = client.get_query_execution(QueryExecutionId=qid)["QueryExecution"]
            status = execution["Status"]
            if status["State"] not in ("QUEUED", "RUNNING"):
                break
            if clock() >= deadline:
                raise AthenaError("Athena query %s did not finish within %g s and was stopped" % (qid, max_wait_s))
            sleep(poll_s)
    except (Exception, KeyboardInterrupt):
        _stop(client, qid)
        raise
    if status["State"] != "SUCCEEDED":
        reason = status.get("StateChangeReason")
        raise AthenaError("Athena query %s %s%s" % (qid, status["State"], ": " + reason if reason else ""))
    scanned = execution.get("Statistics", {}).get("DataScannedInBytes", 0)
    columns, rows, token = None, [], None
    while True:
        kwargs = {"QueryExecutionId": qid, "MaxResults": PAGE}
        if token:
            kwargs["NextToken"] = token
        page = client.get_query_results(**kwargs)
        found = [[cell.get("VarCharValue", "") for cell in row["Data"]] for row in page["ResultSet"]["Rows"]]
        if columns is None:
            columns, found = found[0], found[1:]
        rows.extend(found)
        token = page.get("NextToken")
        if not token:
            return columns, rows, scanned


def cost_usd(scanned_bytes):
    """What Athena charges for scanning this many bytes, at $5 per TB."""
    return scanned_bytes / 1e12 * DOLLARS_PER_TB


def stack_outputs(region, stack):
    """The CloudFormation stack's outputs as a dict (AWS credentials from the usual places)."""
    import boto3
    stacks = boto3.client("cloudformation", region_name=region).describe_stacks(StackName=stack)["Stacks"]
    return {o["OutputKey"]: o["OutputValue"] for o in stacks[0].get("Outputs", [])}


# ---- DuckDB side -----------------------------------------------------------------------------------------------

def busiest_pair(con, from_date, to_date):
    """The pair with the most pair_quotes rows from `from_date` to `to_date` (the lower id on a tie), read from the
    `pair_quotes` view on `con`. ValueError when there are none."""
    rows = con.execute("SELECT pair_id, count(*) AS n FROM pair_quotes WHERE date BETWEEN ? AND ? "
                       "GROUP BY pair_id ORDER BY n DESC, pair_id LIMIT 1", [from_date, to_date]).fetchall()
    if not rows:
        raise ValueError("no pair_quotes rows from %s to %s, so there is no busiest pair" % (from_date, to_date))
    return rows[0][0]


# ---- output ----------------------------------------------------------------------------------------------------

def scrub(text, secrets):
    """`text` without any of the `secrets`, any s3:// address or any 12-digit account number."""
    for secret in sorted((s for s in secrets if s), key=len, reverse=True):
        text = text.replace(secret, "***")
    return ACCOUNT_ID.sub("***", S3_ADDRESS.sub("s3://***", text))


def _error_text(e, secrets):
    lines = str(e).strip().splitlines() or [""]
    return scrub("%s: %s" % (type(e).__name__, lines[0]), secrets)[:300]      # scrub first: a cut can split a secret


def _rows_text(n):
    return "%d row%s" % (n, "" if n == 1 else "s")


def _short(text):
    return text if len(text) <= CELL_WIDTH else text[:CELL_WIDTH - 1] + "…"


def _row_text(row):
    return "(" + ", ".join(_short(v) for v in row) + ")"


def _describe(diff, columns):
    """One line about a difference: the cells that differ, or which engine has no such row."""
    i, d, a = diff
    if not d or not a:
        return "row %d  %s missing; %s %s" % (i + 1, "duckdb" if not d else "athena", "athena" if not d else "duckdb",
                                              _row_text(a or d))
    cells = []
    for j, (x, y) in enumerate(itertools.zip_longest(d, a, fillvalue="")):
        if x != y:
            cells.append("%s: duckdb %s, athena %s" % (columns[j] if j < len(columns) else "column %d" % (j + 1),
                                                       _short(x), _short(y)))
    return "row %d (%s)  %s" % (i + 1, _short(d[0]) if d else "", "; ".join(cells))


def _megabytes(n):
    return "%.1f MB" % (n / 1e6)


# ---- the command -----------------------------------------------------------------------------------------------

def _date(text):
    try:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
            raise ValueError
        datetime.date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError("%r is not a date (YYYY-MM-DD)" % text) from None
    return text


def _source_secrets(source):
    """What a source address gives away: itself and, for a web or s3 address, its host or bucket (a local path has
    neither, and stays readable)."""
    m = SCHEME.match(source)
    return [source, m.group(1)] if m else []


def _check_one(query, args, user_values, data, con, busiest, athena, database, workgroup, sleep):
    """(DuckDB columns, Athena columns, differences, rows in the longer result, bytes Athena scanned) of one query:
    its filled SQL run in DuckDB, then the same text in Athena."""
    names = {p.name for p in query.params}
    values = {"from": args.from_date, "to": args.to_date}
    for p in query.params:
        if p.kind == "pair" and p.default == "" and p.name not in user_values:
            values[p.name] = busiest()
    values.update(user_values)
    values = {k: v for k, v in values.items() if k in names}
    sql = library.filled(query, values, data, con)[0]
    columns, duck = library.run(query, values, data, con)
    their_columns, theirs, scanned = athena_rows(athena, sql, database, workgroup, sleep=sleep)
    return (columns, their_columns, compare(duck, theirs), max(len(duck), len(theirs)), scanned)


def _run(args, queries, user_values, athena, data, outputs, sleep, secrets):
    if outputs is None:
        outputs = stack_outputs(args.region, args.stack)
    secrets.extend(outputs.values())
    secrets.append(os.environ.get("PMA_PASSWORD"))
    if args.source:
        secrets.extend(_source_secrets(args.source))
    needed = ["AthenaWorkGroupName", "GlueDatabaseName"]
    if data is None and not args.source:
        needed.append("DataBucketName")
    for key in needed:
        if key not in outputs:
            raise ValueError("the stack has no output %s" % key)
    if data is None:
        data = open_data(args.source or "s3://" + outputs["DataBucketName"], None, *NO_DAYS, None, args.region)
    if athena is None:
        import boto3
        athena = boto3.client("athena", region_name=args.region)
    workgroup, database = outputs["AthenaWorkGroupName"], outputs["GlueDatabaseName"]

    con = duckdb.connect()
    pair = []

    def busiest():
        if not pair:
            library.views(con, data, args.from_date, args.to_date, tables=("pair_quotes",))
            pair.append(busiest_pair(con, args.from_date, args.to_date))
        return pair[0]

    matching, scanned_total = 0, 0
    try:
        for query in queries:
            try:
                columns, their_columns, diffs, total, scanned = _check_one(
                    query, args, user_values, data, con, busiest, athena, database, workgroup, sleep)
            except Exception as e:                      # one query failing must not stop the others
                print("%s  ERROR  %s" % (query.id, _error_text(e, secrets)))
                continue
            scanned_total += scanned
            if [c.lower() for c in columns] != [c.lower() for c in their_columns]:
                print("%s  DIFF columns differ" % query.id)
                print("  duckdb: %s" % ", ".join(columns))
                print("  athena: %s" % ", ".join(their_columns))
            elif diffs:
                print("%s  DIFF %d of %s" % (query.id, len(diffs), _rows_text(total)))
                for diff in diffs[:SHOWN]:
                    print("  " + _describe(diff, columns))
            else:
                matching += 1
                print("%s  OK  %s%s  %s" % (query.id, _rows_text(total), " (empty in both)" if total == 0 else "",
                                             _megabytes(scanned)))
    finally:
        con.close()
    print("%d of %d queries match" % (matching, len(queries)))
    print("Athena scanned %s, about $%.6f at $%g/TB, before Athena's 10 MB minimum per query"
          % (_megabytes(scanned_total), cost_usd(scanned_total), DOLLARS_PER_TB))
    return 0 if matching == len(queries) else 1


def main(argv=None, athena=None, data=None, folder=library.QUERIES_DIR, outputs=None, sleep=time.sleep):
    """Run the check. `athena` is a boto3 Athena client (one for --region when None), `data` an open_data object (opened
    from --source, else from the stack's bucket, when None), `folder` the query library, `outputs` the stack's outputs
    as a dict (read from CloudFormation when None); the arguments exist so tests can run without AWS."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from", dest="from_date", type=_date, required=True, metavar="DATE", help="first day")
    ap.add_argument("--to", dest="to_date", type=_date, required=True, metavar="DATE", help="last day")
    ap.add_argument("--only", metavar="Q01,Q05", help="query ids to check, comma-separated (default: every query)")
    ap.add_argument("--set", action="append", default=[], metavar="NAME=VALUE",
                    help="a filter value for every selected query that has that filter (repeatable)")
    ap.add_argument("--source", help="web address, s3://bucket or local store directory (default: the stack's bucket)")
    ap.add_argument("--region", default="us-east-2")
    ap.add_argument("--stack", default="prediction-market-arb", help="CloudFormation stack with the outputs")
    args = ap.parse_args(argv)
    user_values = {}
    for item in args.set:
        name, equals, value = item.partition("=")
        if not equals or not name:
            ap.error("--set needs name=value, not %r" % item)
        user_values[name] = value
    if args.from_date > args.to_date:
        print("error: --from %s is after --to %s" % (args.from_date, args.to_date), file=sys.stderr)
        return 2
    try:
        queries = ([library.load(qid.strip(), folder) for qid in args.only.split(",") if qid.strip()]
                   if args.only else library.load_all(folder))
    except (FileNotFoundError, ValueError) as e:
        print("error: %s" % e, file=sys.stderr)
        return 2
    if not queries:
        print("error: no queries to check", file=sys.stderr)
        return 2
    known = {p.name for q in queries for p in q.params}
    for name in user_values:
        if name not in known:
            print("error: --set %s: none of the selected queries has that filter" % name, file=sys.stderr)
            return 2
    secrets = []
    try:
        return _run(args, queries, user_values, athena, data, outputs, sleep, secrets)
    except KeyboardInterrupt:                   # the running Athena query has been stopped by athena_rows
        print("interrupted", file=sys.stderr)
        return 130
    except Exception as e:                      # nothing could be checked; say why without leaking the stack's names
        print("error: %s" % _error_text(e, secrets), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
