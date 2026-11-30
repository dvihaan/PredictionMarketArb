"""CloudWatch for the job machines: metrics (NightlyOK comes from the processing; ResultsOK and JobsPeakMemoryPct from
the nightly job) and the run's log, uploaded before the machine deletes itself (docs/RESEARCH_PAGE_DESIGN.md §4.7).

    python -m jobs.cloud upload-log --group /prediction-market-arb/jobs --stream nightly/2026-11-25/i-0abc --path F
"""
import argparse
import sys
import time

MAX_EVENTS = 10_000                 # CloudWatch Logs limits per put_log_events call
MAX_BYTES = 1_048_576
EVENT_OVERHEAD = 26


def put_metrics(cw, namespace, values):
    cw.put_metric_data(Namespace=namespace,
                       MetricData=[{"MetricName": k, "Value": float(v), "Unit": "None"} for k, v in values.items()])


def upload_log(logs, group, stream, path):
    """Send a log file to CloudWatch Logs as one stream, one event per line, in batches within the service limits.
    All events carry the upload time (the lines keep their own timestamps in the text)."""
    try:
        logs.create_log_stream(logGroupName=group, logStreamName=stream)
    except Exception as e:      # noqa: BLE001 - a stream that already exists is fine
        if "ResourceAlreadyExists" not in type(e).__name__ + str(e):
            raise
    now = int(time.time() * 1000)
    with open(path, encoding="utf-8", errors="replace") as f:
        lines = [line.rstrip("\n") or " " for line in f]            # CloudWatch rejects empty messages
    batch, size = [], 0
    for line in lines:
        cost = len(line.encode()) + EVENT_OVERHEAD
        if batch and (len(batch) >= MAX_EVENTS or size + cost > MAX_BYTES):
            logs.put_log_events(logGroupName=group, logStreamName=stream, logEvents=batch)
            batch, size = [], 0
        batch.append({"timestamp": now, "message": line})
        size += cost
    if batch:
        logs.put_log_events(logGroupName=group, logStreamName=stream, logEvents=batch)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    up = sub.add_parser("upload-log")
    up.add_argument("--group", required=True)
    up.add_argument("--stream", required=True)
    up.add_argument("--path", required=True)
    up.add_argument("--region", default="us-east-2")
    args = ap.parse_args(argv)
    import boto3
    upload_log(boto3.client("logs", region_name=args.region), args.group, args.stream, args.path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
