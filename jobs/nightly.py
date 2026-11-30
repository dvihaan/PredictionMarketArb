"""The jobs a transient machine runs (docs/RESEARCH_PAGE_DESIGN.md §4.3): the nightly processing and analyses, the
3-hourly refresh, and rebuilds.

Nightly, for yesterday D:
  1. processing (recorder.compact: Polymarket trade re-fetch, raw files -> curated tables in time order, end-of-day
     books, reference snapshot, NightlyOK), reporting which days' re-fetch failed;
  2. the result days to build: any missing in the last week (oldest first), then D;
  3. the research tables day by day in date order (each starts from the day before), each published as it finishes;
  4. the episodes and maker runs of all those days side by side, as memory allows; each table is published as soon
     as its own job succeeds (an S3 upload replaces a file whole), and a failed job holds back nothing else;
  5. each day's status file (complete, or why not), the manifest, and the metrics: ResultsOK only if every day is
     complete, and the run's peak memory use.
"""
import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import date, timedelta

from analysis.maker_live import LATENCIES_MS
from jobs.runner import DEFAULT_MB, Job, run_jobs
from jobs.status import days_to_build, expected_peaks, write_status
from recorder.compact import write_manifest
from recorder.store import open_store

REFETCH_FAILED = "polymarket re-fetch failed"
EMPTY_START = 3                    # analysis.run's exit code: the day started from empty books (results still written)
RESEARCH_TABLES = ("pair_quotes", "pairs", "daily_quality")


@dataclass
class Context:
    store_url: str                 # s3://bucket on the job machines (a local store directory in tests)
    bucket: str | None
    region: str
    namespace: str | None
    pairs_url: str
    out_dir: str                   # local working folder for this run's result files
    cache_dir: str
    python: str = sys.executable
    log: object = field(default=print)


def _cmd(ctx, command, d, *extra):
    return [ctx.python, "-m", "analysis.run", command, "--source", ctx.store_url, "--from", d, "--to", d,
            "--out", ctx.out_dir, "--cache", ctx.cache_dir, *extra]


def _job(ctx, d, name, argv, peaks):
    return Job(f"{d} {name}", argv, peaks.get(name, DEFAULT_MB), os.path.join(ctx.out_dir, "logs", f"{d} {name}.log"))


def day_jobs(ctx, d, reasons, peaks):
    """(research job, [analysis jobs]) for day d. Job names are "<date> <job>"; each job's expected memory is its
    peak from the latest status file (peaks: job -> MB), else the default."""
    research = _job(ctx, d, "research", _cmd(ctx, "research", d, *[a for r in reasons for a in ("--incomplete", r)]),
                    peaks)
    analyses = [_job(ctx, d, "episodes", _cmd(ctx, "episodes", d, "--partitioned"), peaks),
                _job(ctx, d, "maker-baseline", _cmd(ctx, "maker-baseline", d, "--partitioned"), peaks)]
    analyses += [_job(ctx, d, f"maker-live l{lat}", _cmd(ctx, "maker-live", d, "--latency", str(lat), "--no-baseline",
                                                          "--partitioned"), peaks) for lat in LATENCIES_MS]
    return research, analyses


def _outputs(name):
    """(tables, file names or None for all) that a job writes."""
    if name == "research":
        return RESEARCH_TABLES, None
    if name.startswith("maker-live l"):
        return ("maker_fills_live",), [f"part-{name.split()[-1]}.parquet"]
    return ({"episodes": "episodes", "maker-baseline": "maker_fills_baseline"}[name],), None


def publish(store, out_dir, table, d, only=None):
    """Upload the files under <out_dir>/results/<table>/date=d/ (only the named ones, if given) to the same path under
    curated/. Returns the keys written."""
    folder = os.path.join(out_dir, "results", table, f"date={d}")
    keys = []
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        if only is not None and name not in only:
            continue
        with open(os.path.join(folder, name), "rb") as f:
            key = f"curated/results/{table}/date={d}/{name}"
            store.write(key, f.read())
            keys.append(key)
    return keys


def _record(store, ctx, d, name, result, status):
    empty_start = result.returncode == EMPTY_START
    status[d]["jobs"][name] = {"ok": result.ok or empty_start, "peak_mb": result.peak_mb,
                               "seconds": round(result.seconds, 1)}
    if empty_start:
        status[d]["failed"].append(f"{name}: previous day's results missing, started from empty books")
    elif not result.ok:
        status[d]["failed"].append(f"{name} failed")
        return
    tables, only = _outputs(name)
    for table in tables:
        publish(store, ctx.out_dir, table, d, only)


def build_days(ctx, days, reasons_by_day, runner=run_jobs, store=None):
    """Build and publish the result days in date order (see the module docstring). Returns (every day complete,
    peak % of the machine's memory used)."""
    store = store or open_store(ctx.store_url, ctx.region)
    peaks = expected_peaks(store, days[-1])
    status = {d: {"jobs": {}, "failed": []} for d in days}
    jobs = {d: day_jobs(ctx, d, reasons_by_day.get(d, []), peaks) for d in days}
    peak_pct = 0.0
    for d in days:                                     # research first, in date order: each day seeds the next
        results, pct = runner([jobs[d][0]])
        peak_pct = max(peak_pct, pct)
        _record(store, ctx, d, "research", results[jobs[d][0].name], status)
    analyses = [j for d in days for j in jobs[d][1]]
    results, pct = runner(analyses)
    peak_pct = max(peak_pct, pct)
    for j in analyses:
        d, name = j.name.split(" ", 1)
        _record(store, ctx, d, name, results[j.name], status)
    complete = True
    for d in days:
        reasons = list(reasons_by_day.get(d, [])) + status[d]["failed"]
        write_status(store, d, not reasons, reasons, status[d]["jobs"])
        complete = complete and not reasons
        ctx.log(f"{d}: {'complete' if not reasons else 'INCOMPLETE: ' + '; '.join(reasons)}")
    write_manifest(store)
    return complete, peak_pct


def _compact(ctx, run_cmd, *args):
    return run_cmd([ctx.python, "-m", "recorder.compact", "--store", ctx.store_url, "--region", ctx.region, *args])


def run_nightly(ctx, d, run_cmd=subprocess.run, runner=run_jobs, metrics=None, store=None):
    """The nightly job for yesterday d. Returns True if every result day built tonight is complete."""
    status_path = os.path.join(ctx.out_dir, "compact-status.json")
    os.makedirs(ctx.out_dir, exist_ok=True)
    if os.path.exists(status_path):
        os.remove(status_path)
    args = ["--date", d, "--pairs", ctx.pairs_url, "--refetch-poly", "--sort-books", "--status-out", status_path]
    if ctx.namespace:
        args += ["--metrics-namespace", ctx.namespace]
    proc = _compact(ctx, run_cmd, *args)
    if proc.returncode not in (0, 1) or not os.path.exists(status_path):      # 1 = processed, re-fetch failed
        ctx.log(f"processing failed (exit {proc.returncode}): no analyses tonight")
        return False
    with open(status_path) as f:
        refetch_failed = json.load(f)["refetch_failed"]
    store = store or open_store(ctx.store_url, ctx.region)
    complete, peak_pct = build_days(ctx, days_to_build(store, d), {x: [REFETCH_FAILED] for x in refetch_failed},
                                    runner, store)
    if metrics:
        metrics({"ResultsOK": 1, "JobsPeakMemoryPct": peak_pct} if complete else {"JobsPeakMemoryPct": peak_pct})
    return complete


def run_refresh(ctx, run_cmd=subprocess.run):
    """Today's curated tables so far (no analyses: complete days only). Returns True on success."""
    return _compact(ctx, run_cmd, "--today", "--sort-books").returncode == 0


def run_rebuild(ctx, from_d, to_d, resort=False, run_cmd=subprocess.run, runner=run_jobs, store=None):
    """Rerun the result days from_d..to_d in date order (and first put their book files in time order if resort).
    Returns True if every day is complete."""
    days = [(date.fromisoformat(from_d) + timedelta(days=i)).isoformat()
            for i in range((date.fromisoformat(to_d) - date.fromisoformat(from_d)).days + 1)]
    if resort and _compact(ctx, run_cmd, "--resort-books", "--date", to_d, "--days", str(len(days))).returncode != 0:
        ctx.log("re-sorting the book files failed: no rebuild")
        return False
    complete, _ = build_days(ctx, days, {}, runner, store)
    return complete
