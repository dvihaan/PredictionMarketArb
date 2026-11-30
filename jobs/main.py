"""Entry point on a job machine (infra/jobs/boot.sh runs it):

    python -m jobs.main nightly [--date D]                 # processing and analyses for yesterday (or D)
    python -m jobs.main refresh                            # today's curated tables so far
    python -m jobs.main rebuild --from D --to D            # redo the nights D..D: processing + re-fetch, results

Settings come from /etc/pma-jobs.env (written by the machine's start-up stub): PMA_BUCKET, AWS_REGION,
PMA_METRICS_NAMESPACE; boot.sh passes PMA_INSTANCE_ID in the environment (it names the machine in the lock). The job takes the S3 lock first (a refresh waits up to 30 minutes for the
nightly job, the nightly job up to an hour for a refresh; a rebuild doesn't wait) and always releases it, also when
boot.sh stops it with SIGTERM at its time limit. Exit codes: 0 every day complete, 1 incomplete or failed, 3 the lock
was busy, 143 stopped at the time limit.
"""
import argparse
import os
import signal
import sys
import time
from datetime import datetime, timedelta, timezone

from jobs import lock
from jobs.nightly import Context, run_nightly, run_rebuild, run_refresh

LIMIT_MIN = {"nightly": 180, "refresh": 45, "rebuild": 480}     # the machine's shutdown timer (boot.sh) uses the same
WAIT_S = {"nightly": 3600, "refresh": 1800, "rebuild": 0}
WORK = "/opt/pma/work"


def read_env(path="/etc/pma-jobs.env"):
    env = {}
    with open(path) as f:
        for line in f:
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.strip().split("=", 1)
                env[k] = v
    return env


def context(env, work=WORK):
    bucket = env["PMA_BUCKET"]
    return Context(store_url=f"s3://{bucket}", bucket=bucket, region=env.get("AWS_REGION", "us-east-2"),
                   namespace=env.get("PMA_METRICS_NAMESPACE"), pairs_url=f"s3://{bucket}/ref/pairs/current.json",
                   out_dir=f"{work}/out", cache_dir=f"{work}/cache",
                   log=lambda s: print(s, flush=True))


def _real_flows():
    def nightly(ctx, args):
        metrics = None
        if ctx.namespace:
            import boto3
            from jobs.cloud import put_metrics
            cw = boto3.client("cloudwatch", region_name=ctx.region)
            metrics = lambda values: put_metrics(cw, ctx.namespace, values)  # noqa: E731
        d = args.date or (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
        return run_nightly(ctx, d, metrics=metrics)
    return {"nightly": nightly, "refresh": lambda ctx, args: run_refresh(ctx),
            "rebuild": lambda ctx, args: run_rebuild(ctx, args.from_date, args.to_date)}


def main(argv=None, env=None, s3=None, flows=None, clock=time.time, sleep=time.sleep):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("job", choices=sorted(LIMIT_MIN))
    ap.add_argument("--date", help="nightly: the day to process (default yesterday, UTC)")
    ap.add_argument("--from", dest="from_date", help="rebuild: first day")
    ap.add_argument("--to", dest="to_date", help="rebuild: last day")
    args = ap.parse_args(argv)
    if args.job == "rebuild" and not (args.from_date and args.to_date):
        ap.error("rebuild needs --from and --to")
    env = env if env is not None else read_env()
    ctx = context(env)
    if s3 is None:
        import boto3
        s3 = boto3.client("s3", region_name=ctx.region)
    instance = os.environ.get("PMA_INSTANCE_ID") or env.get("PMA_INSTANCE_ID", "local")     # boot.sh sets it
    me = {"job": args.job, "instance": instance, "started": clock(),
          "ttl_s": LIMIT_MIN[args.job] * 60}
    if not lock.acquire(s3, ctx.bucket, me, me["ttl_s"], wait_s=WAIT_S[args.job], clock=clock, sleep=sleep):
        print(f"{args.job}: another job holds the lock; not running", flush=True)
        return 3
    def stop(signum, frame):
        raise SystemExit(143)                          # run the finally below: release the lock
    previous = signal.signal(signal.SIGTERM, stop)
    try:
        ok = (flows or _real_flows())[args.job](ctx, args)
    finally:
        lock.release(s3, ctx.bucket, me)
        signal.signal(signal.SIGTERM, previous)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
