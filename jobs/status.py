"""Day status files: which result days are built, whether complete, and each job's peak memory
(curated/results/_status/date=D.json; not a research table; docs/RESEARCH_PAGE_DESIGN.md §4.3).

Each day starts from the one before, so a missing day matters to the days after it: every nightly run first builds
the result days missing in the last week, oldest first, then yesterday. A day counts as built when its status file
exists, complete or not (an incomplete day is published and flagged; `infra/ops.sh rebuild` reruns it).
"""
import json
import time
from datetime import date, timedelta

FIRST_LIVE = "2026-11-16"          # the first day recorded over WebSockets (earlier days are polling-era data)
LOOK_BACK = 7


def status_key(d):
    return f"curated/results/_status/date={d}.json"


def write_status(store, d, complete, reasons, jobs):
    """jobs: job name -> {"ok", "peak_mb", "seconds"}."""
    body = {"date": d, "complete": bool(complete), "reasons": list(reasons), "jobs": jobs,
            "written_ms": int(time.time() * 1000)}
    store.write(status_key(d), json.dumps(body, indent=1).encode())


def read_status(store, d):
    key = status_key(d)
    return json.loads(store.read(key)) if store.exists(key) else None


def _days(first, last):
    d, end = date.fromisoformat(first), date.fromisoformat(last)
    while d <= end:
        yield d.isoformat()
        d += timedelta(days=1)


def days_to_build(store, yesterday, back=LOOK_BACK, first_live=FIRST_LIVE):
    """Result days to build tonight, oldest first: those without a status file in the last `back` days (never before
    first_live), and always yesterday."""
    start = max(first_live, (date.fromisoformat(yesterday) - timedelta(days=back - 1)).isoformat())
    return [d for d in _days(start, yesterday) if d == yesterday or not store.exists(status_key(d))]


def expected_peaks(store, yesterday, back=LOOK_BACK):
    """Job name -> peak memory (MB) of the jobs that succeeded, from the most recent status file in the last `back`
    days ({} if none): the job runner's estimate of what each job will need tonight (a job that crashed early would
    understate it)."""
    for i in range(back):
        s = read_status(store, (date.fromisoformat(yesterday) - timedelta(days=i)).isoformat())
        if s:
            return {name: j["peak_mb"] for name, j in s.get("jobs", {}).items() if j.get("ok") and j.get("peak_mb")}
    return {}
