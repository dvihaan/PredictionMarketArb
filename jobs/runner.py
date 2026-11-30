"""Run independent jobs side by side, starting each only when there is memory for it (docs/RESEARCH_PAGE_DESIGN.md
§4.4, "Growth").

Each job is a command (one analysis for one day). A job starts when the machine's free memory, after reserving what
the running jobs are still expected to grow into, is at least 1.25x what the new job is expected to need (its peak
the previous night, else a default); at most one job per processor runs, and one job always runs even if it alone
exceeds the free memory, so growing needs make the night slower, never out of memory. (Free memory alone can't gate:
a job started a moment ago has allocated nothing yet.) Each job's peak memory is recorded from the operating system's
accounting of the finished process, and so is the whole run's peak use of the machine's memory.
"""
import os
import subprocess
import sys
import time
from dataclasses import dataclass

MARGIN = 1.25
DEFAULT_MB = 1500.0


@dataclass
class Job:
    name: str
    argv: list
    mem_mb: float
    log_path: str


@dataclass
class JobResult:
    ok: bool
    returncode: int
    peak_mb: float
    seconds: float


def _meminfo():
    with open("/proc/meminfo") as f:
        return {line.split(":")[0]: int(line.split()[1]) for line in f}


def meminfo_available_mb():
    return _meminfo()["MemAvailable"] / 1024


def memory_used_pct():
    m = _meminfo()
    return (m["MemTotal"] - m["MemAvailable"]) / m["MemTotal"] * 100


def spawn_process(job):
    """Start a job, its output going to its log file; returns the process (kept, so nothing else reaps it)."""
    os.makedirs(os.path.dirname(job.log_path) or ".", exist_ok=True)
    with open(job.log_path, "w") as log:
        return subprocess.Popen(job.argv, stdout=log, stderr=subprocess.STDOUT)


def process_rss_mb(proc):
    """Resident memory of a running job (Linux /proc), 0 if unknown."""
    try:
        with open(f"/proc/{proc.pid}/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024
    except OSError:
        pass
    return 0.0


def reap_child(procs, timeout_s):
    """(process, return code, peak MB) of one of procs that has finished, or None if none finished within timeout_s.
    Waits on each job's own process id, so other children (or Python's own clean-up) can't take its exit status; a
    process that is already gone counts as failed (return code -1) rather than being waited on forever."""
    deadline = time.monotonic() + timeout_s
    while True:
        for proc in procs:
            try:
                pid, status, usage = os.wait4(proc.pid, os.WNOHANG)
            except ChildProcessError:
                return proc, -1, 0.0
            if pid:
                proc.returncode = os.waitstatus_to_exitcode(status)
                return proc, proc.returncode, usage.ru_maxrss / (1e6 if sys.platform == "darwin" else 1024)
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.2)


def run_jobs(jobs, available_mb=meminfo_available_mb, spawn=spawn_process, reap=reap_child, rss_mb=process_rss_mb,
             sample=memory_used_pct, clock=time.monotonic, log=print, poll_s=5.0, max_parallel=None):
    """Run jobs (in order, as memory and processors allow). Returns ({job name: JobResult}, peak % of the machine's
    memory used)."""
    max_parallel = max_parallel or os.cpu_count() or 1
    pending, running, results, peak_pct = list(jobs), {}, {}, 0.0

    def free_mb():
        reserved = sum(max(0.0, MARGIN * job.mem_mb - rss_mb(h)) for h, (job, _) in running.items())
        return available_mb() - reserved

    while pending or running:
        while pending and len(running) < max_parallel and (not running or free_mb() >= MARGIN * pending[0].mem_mb):
            job = pending.pop(0)
            running[spawn(job)] = (job, clock())
            log(f"started {job.name} (expects ~{job.mem_mb:.0f} MB)")
        peak_pct = max(peak_pct, sample())
        done = reap(list(running), poll_s)
        if done is None or done[0] not in running:
            continue
        handle, rc, peak_mb = done
        job, started = running.pop(handle)
        results[job.name] = JobResult(rc == 0, rc, peak_mb, clock() - started)
        log(f"{'finished' if rc == 0 else 'FAILED'} {job.name}: exit {rc}, peak {peak_mb:.0f} MB, "
            f"{results[job.name].seconds:.0f} s")
    return results, peak_pct
