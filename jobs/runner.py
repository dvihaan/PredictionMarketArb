"""Run independent jobs side by side, starting each only when there is memory for it (docs/RESEARCH_PAGE_DESIGN.md
§4.4, "Growth").

Each job is a command (one analysis for one day). A job starts when the machine's available memory is at least 1.25x
what the job is expected to need (its peak the previous night, else a default), and one job always runs even if it
alone exceeds that, so growing memory needs make the night slower, never out of memory. Each job's peak memory is
recorded (from the operating system's accounting of the finished process), and the whole run's peak use of the
machine's memory, so the next night can plan with it and an alarm can warn early.
"""
import os
import subprocess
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
    """Start a job, its output going to its log file; returns its process id."""
    os.makedirs(os.path.dirname(job.log_path) or ".", exist_ok=True)
    with open(job.log_path, "w") as log:
        return subprocess.Popen(job.argv, stdout=log, stderr=subprocess.STDOUT).pid


def reap_child(timeout_s):
    """(pid, return code, peak MB) of a finished child process, or None if none finished within timeout_s."""
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            pid, status, usage = os.wait4(-1, os.WNOHANG)
        except ChildProcessError:
            return None
        if pid:
            return pid, os.waitstatus_to_exitcode(status), usage.ru_maxrss / 1024     # Linux: ru_maxrss in KB
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.2)


def run_jobs(jobs, available_mb=meminfo_available_mb, spawn=spawn_process, reap=reap_child, sample=memory_used_pct,
             clock=time.monotonic, log=print, poll_s=5.0):
    """Run jobs (in order, as memory allows). Returns ({job name: JobResult}, peak % of the machine's memory used)."""
    pending, running, results, peak_pct = list(jobs), {}, {}, 0.0
    while pending or running:
        while pending and (not running or available_mb() >= MARGIN * pending[0].mem_mb):
            job = pending.pop(0)
            running[spawn(job)] = (job, clock())
            log(f"started {job.name} (expects ~{job.mem_mb:.0f} MB)")
        peak_pct = max(peak_pct, sample())
        done = reap(poll_s)
        if done is None or done[0] not in running:
            continue
        handle, rc, peak_mb = done
        job, started = running.pop(handle)
        results[job.name] = JobResult(rc == 0, rc, peak_mb, clock() - started)
        log(f"{'finished' if rc == 0 else 'FAILED'} {job.name}: exit {rc}, peak {peak_mb:.0f} MB, "
            f"{results[job.name].seconds:.0f} s")
    return results, peak_pct
