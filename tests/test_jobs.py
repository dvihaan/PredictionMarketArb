"""Tests for the jobs package (the transient machines' nightly, refresh and rebuild jobs; docs/RESEARCH_PAGE_DESIGN.md §4).

    .venv/bin/python -m unittest tests.test_jobs -v
"""
import io
import json
import os
import sys
import unittest

from botocore.exceptions import ClientError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from jobs import lock  # noqa: E402


def _error(code, op):
    return ClientError({"Error": {"Code": code, "Message": code}}, op)


class FakeS3:
    """Just enough of S3 for the lock: conditional writes (IfNoneMatch="*", IfMatch=<etag>), reads and deletes."""

    def __init__(self):
        self.objects, self.n = {}, 0

    def put_object(self, Bucket, Key, Body, IfNoneMatch=None, IfMatch=None, **kw):
        cur = self.objects.get(Key)
        if (IfNoneMatch == "*" and cur is not None) or (IfMatch is not None and (cur is None or cur[1] != IfMatch)):
            raise _error("PreconditionFailed", "PutObject")
        self.n += 1
        etag = f'"{self.n}"'
        self.objects[Key] = (Body if isinstance(Body, bytes) else Body.encode(), etag)
        return {"ETag": etag}

    def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise _error("NoSuchKey", "GetObject")
        body, etag = self.objects[Key]
        return {"Body": io.BytesIO(body), "ETag": etag}

    def delete_object(self, Bucket, Key):
        self.objects.pop(Key, None)
        return {}

    def held(self, key="jobs/lock.json"):
        return json.loads(self.objects[key][0])


class Clock:
    def __init__(self, now):
        self.now, self.slept = now, []

    def __call__(self):
        return self.now

    def sleep(self, s):
        self.slept.append(s)
        self.now += s


def owner(job, instance, started, ttl_s=3600):
    return {"job": job, "instance": instance, "started": started, "ttl_s": ttl_s}


class LockTest(unittest.TestCase):
    def test_acquire_free_lock(self):
        s3, clock = FakeS3(), Clock(1000)
        me = owner("nightly", "i-1", 1000)
        self.assertTrue(lock.acquire(s3, "b", me, ttl_s=3600, clock=clock, sleep=clock.sleep))
        self.assertEqual(s3.held(), me)

    def test_busy_lock_waits_then_fails(self):
        s3, clock = FakeS3(), Clock(1000)
        lock.acquire(s3, "b", owner("nightly", "i-1", 1000), ttl_s=10_800, clock=clock, sleep=clock.sleep)
        refresh = owner("refresh", "i-2", 1000, ttl_s=2700)
        self.assertFalse(lock.acquire(s3, "b", refresh, ttl_s=2700, wait_s=60, poll_s=30, clock=clock,
                                      sleep=clock.sleep))
        self.assertEqual(clock.slept, [30, 30])
        self.assertEqual(s3.held()["instance"], "i-1")

    def test_abandoned_lock_is_taken_over(self):
        s3, clock = FakeS3(), Clock(1000)
        lock.acquire(s3, "b", owner("refresh", "i-1", 1000, ttl_s=2700), ttl_s=2700, clock=clock, sleep=clock.sleep)
        clock.now = 1000 + 2701                                   # older than its own time limit: abandoned
        me = owner("nightly", "i-2", clock.now, ttl_s=10_800)
        self.assertTrue(lock.acquire(s3, "b", me, ttl_s=10_800, clock=clock, sleep=clock.sleep))
        self.assertEqual(s3.held(), me)

    def test_release_only_own_lock(self):
        s3, clock = FakeS3(), Clock(1000)
        me = owner("nightly", "i-1", 1000)
        lock.acquire(s3, "b", me, ttl_s=3600, clock=clock, sleep=clock.sleep)
        self.assertFalse(lock.release(s3, "b", owner("nightly", "i-9", 1000)))
        self.assertIn("jobs/lock.json", s3.objects)
        self.assertTrue(lock.release(s3, "b", me))
        self.assertNotIn("jobs/lock.json", s3.objects)
        self.assertFalse(lock.release(s3, "b", me))              # already gone


class StatusTest(unittest.TestCase):
    """A day counts as built when its status file exists; each nightly builds missing days first (design §4.3)."""

    def setUp(self):
        import tempfile
        from recorder.store import LocalStore
        from jobs import status
        self.status = status
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = LocalStore(self.tmp.name)

    def test_status_roundtrip(self):
        jobs = {"research": {"ok": True, "peak_mb": 480.0, "seconds": 21.0}}
        self.status.write_status(self.store, "2026-11-25", False, ["polymarket re-fetch failed"], jobs)
        self.assertTrue(self.store.exists("curated/results/_status/date=2026-11-25.json"))
        got = self.status.read_status(self.store, "2026-11-25")
        self.assertEqual({k: got[k] for k in ("date", "complete", "reasons", "jobs")},
                         {"date": "2026-11-25", "complete": False, "reasons": ["polymarket re-fetch failed"],
                          "jobs": jobs})
        self.assertIsNone(self.status.read_status(self.store, "2026-11-24"))

    def test_days_to_build_fills_gaps_in_order(self):
        for d in ("2026-11-22", "2026-11-24"):
            self.status.write_status(self.store, d, True, [], {})
        self.assertEqual(self.status.days_to_build(self.store, "2026-11-25", first_live="2026-11-22"),
                         ["2026-11-23", "2026-11-25"])

    def test_days_to_build_looks_back_seven_days_and_always_includes_yesterday(self):
        self.status.write_status(self.store, "2026-11-25", True, [], {})
        self.assertEqual(self.status.days_to_build(self.store, "2026-11-25", first_live="2026-11-01"),
                         ["2026-11-19", "2026-11-20", "2026-11-21", "2026-11-22", "2026-11-23", "2026-11-24",
                          "2026-11-25"])

    def test_days_to_build_starts_at_first_live(self):
        self.assertEqual(self.status.days_to_build(self.store, "2026-11-18"),
                         ["2026-11-16", "2026-11-17", "2026-11-18"])

    def test_expected_peaks_from_latest_status(self):
        self.status.write_status(self.store, "2026-11-23", True, [], {"episodes": {"ok": True, "peak_mb": 900.0}})
        self.status.write_status(self.store, "2026-11-24", True, [], {"episodes": {"ok": True, "peak_mb": 810.0},
                                                                        "research": {"ok": True, "peak_mb": 470.0}})
        self.assertEqual(self.status.expected_peaks(self.store, "2026-11-25"), {"episodes": 810.0, "research": 470.0})
        self.assertEqual(self.status.expected_peaks(self.store, "2026-11-10"), {})

    def test_expected_peaks_ignore_failed_jobs(self):
        self.status.write_status(self.store, "2026-11-24", False, ["episodes failed"],
                                 {"episodes": {"ok": False, "peak_mb": 40.0}, "research": {"ok": True, "peak_mb": 470.0}})
        self.assertEqual(self.status.expected_peaks(self.store, "2026-11-25"), {"research": 470.0})


class FakeMachine:
    """A machine for the runner. Like /proc/meminfo right after a start, available memory does not fall when a job
    starts (it has allocated nothing yet), so only the runner's own reservations can gate. reap() finishes the oldest
    running job, advancing the clock by its duration."""

    def __init__(self, free_mb, outcomes=None, used_pct=(40.0,)):
        self.free, self.outcomes, self.used = free_mb, outcomes or {}, list(used_pct)
        self.running, self.n, self.now, self.max_running, self.started = {}, 0, 0.0, 0, []

    def available(self):
        return self.free

    def spawn(self, job):
        self.n += 1
        self.running[self.n] = job
        self.started.append(job.name)
        self.max_running = max(self.max_running, len(self.running))
        return self.n

    def rss(self, handle):
        return 0.0

    def reap(self, handles, timeout_s):
        handle = min(self.running)
        job = self.running.pop(handle)
        rc, peak, seconds = self.outcomes.get(job.name, (0, 100.0, 1.0))
        self.now += seconds
        return handle, rc, peak

    def clock(self):
        return self.now

    def sample(self):
        return self.used.pop(0) if len(self.used) > 1 else self.used[0]


class RunnerTest(unittest.TestCase):
    def jobs(self, *names, mem=1500):
        from jobs.runner import Job
        return [Job(n, ["true"], mem, f"/tmp/{n}.log") for n in names]

    def run_on(self, machine, jobs, max_parallel=8):
        from jobs.runner import run_jobs
        return run_jobs(jobs, available_mb=machine.available, spawn=machine.spawn, reap=machine.reap,
                        rss_mb=machine.rss, sample=machine.sample, clock=machine.clock, log=lambda *_: None,
                        max_parallel=max_parallel)

    def test_reservations_gate_when_available_memory_has_not_fallen_yet(self):
        """Final review: /proc/meminfo doesn't fall the moment a job starts, so the gate must reserve each running
        job's expected memory (less what it already uses) or every job starts at once."""
        m = FakeMachine(4000)                     # room for two 1.5 GB jobs with the 25% margin (2 x 1875)
        self.run_on(m, self.jobs("a", "b", "c", "d"))
        self.assertEqual(m.max_running, 2)

    def test_parallel_jobs_capped_at_cores(self):
        m = FakeMachine(100_000)
        self.run_on(m, self.jobs("a", "b", "c", "d"), max_parallel=2)
        self.assertEqual(m.max_running, 2)

    def test_real_processes_are_all_reaped(self):
        """Final review: with the real spawn/reap, two jobs ending together while another waits must not lose a
        child (the runner used to spin until the shutdown timer)."""
        import signal
        import sys as _sys
        import tempfile
        from jobs.runner import Job, run_jobs
        tmp = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, tmp)
        py = _sys.executable
        jobs = [Job("a", [py, "-c", "import time; time.sleep(0.3)"], 10, f"{tmp}/a.log"),
                Job("b", [py, "-c", "import time; time.sleep(0.3)"], 10, f"{tmp}/b.log"),
                Job("c", [py, "-c", "import sys; print('boom'); sys.exit(1)"], 10, f"{tmp}/c.log"),
                Job("d", [py, "-c", "pass"], 10, f"{tmp}/d.log")]
        signal.signal(signal.SIGALRM, lambda *_: (_ for _ in ()).throw(TimeoutError("runner hung")))
        signal.alarm(30)
        try:
            results, _ = run_jobs(jobs, available_mb=lambda: 100_000.0, sample=lambda: 10.0, log=lambda *_: None,
                                  poll_s=0.5, max_parallel=2)
        finally:
            signal.alarm(0)
        self.assertEqual({n: r.returncode for n, r in results.items()}, {"a": 0, "b": 0, "c": 1, "d": 0})
        with open(f"{tmp}/c.log") as f:
            self.assertIn("boom", f.read())

    def test_starts_only_when_memory_is_free(self):
        m = FakeMachine(3000)                       # room for one 1.5 GB job with the 25% margin, not two
        results, _ = self.run_on(m, self.jobs("a", "b", "c"))
        self.assertEqual(m.max_running, 1)
        self.assertEqual(m.started, ["a", "b", "c"])
        self.assertTrue(all(r.ok for r in results.values()))
        m = FakeMachine(8000)
        self.run_on(m, self.jobs("a", "b", "c"))
        self.assertEqual(m.max_running, 3)

    def test_a_job_too_big_for_free_memory_still_runs_alone(self):
        m = FakeMachine(1000)
        results, _ = self.run_on(m, self.jobs("a", "b"))
        self.assertEqual((m.max_running, sorted(results)), (1, ["a", "b"]))

    def test_one_failure_does_not_stop_others(self):
        m = FakeMachine(8000, outcomes={"b": (1, 50.0, 1.0)})
        results, _ = self.run_on(m, self.jobs("a", "b", "c"))
        self.assertEqual({n: (r.ok, r.returncode) for n, r in results.items()},
                         {"a": (True, 0), "b": (False, 1), "c": (True, 0)})

    def test_peaks_and_durations_recorded(self):
        m = FakeMachine(3000, outcomes={"a": (0, 812.0, 240.0), "b": (0, 470.0, 20.0)}, used_pct=(40.0, 55.0, 30.0))
        results, peak_pct = self.run_on(m, self.jobs("a", "b"))
        self.assertEqual((results["a"].peak_mb, results["a"].seconds), (812.0, 240.0))
        self.assertEqual((results["b"].peak_mb, results["b"].seconds), (470.0, 20.0))
        self.assertEqual(peak_pct, 55.0)


class NightlyTest(unittest.TestCase):
    """The nightly flow (design §4.3) with a fake job runner that writes each command's files like the real one."""

    def setUp(self):
        import tempfile
        from jobs import nightly
        from recorder.store import LocalStore
        self.nightly = nightly
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store_dir = os.path.join(self.tmp.name, "store")
        self.store = LocalStore(self.store_dir)
        self.logged = []
        self.ctx = nightly.Context(store_url=self.store_dir, bucket=None, region="us-east-2", namespace="NS",
                                   pairs_url="pairs.json", out_dir=os.path.join(self.tmp.name, "out"),
                                   cache_dir=os.path.join(self.tmp.name, "cache"), python="python",
                                   log=self.logged.append)
        self.calls, self.fail, self.refetch_failed, self.metrics, self.compact_rc = [], set(), [], [], None
        self.empty_start = set()

    def runner(self, jobs):
        from jobs.runner import JobResult
        self.calls.append([j.name for j in jobs])
        results = {}
        for j in jobs:
            cmd, d = j.argv[3], j.argv[j.argv.index("--from") + 1]
            out = j.argv[j.argv.index("--out") + 1]
            if j.name not in self.fail:
                if cmd == "maker-live":
                    files = [("maker_fills_live", f"part-l{j.argv[j.argv.index('--latency') + 1]}")]
                else:
                    files = {"research": [(t, "part-0") for t in ("pair_quotes", "pairs", "daily_quality")],
                             "episodes": [("episodes", "part-0")],
                             "maker-baseline": [("maker_fills_baseline", "part-0")]}[cmd]
                for table, part in files:
                    path = os.path.join(out, "results", table, f"date={d}", f"{part}.parquet")
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    with open(path, "wb") as f:
                        f.write(b"PAR1")
            rc = 1 if j.name in self.fail else 3 if j.name in self.empty_start else 0
            if rc == 1:
                os.makedirs(os.path.dirname(j.log_path), exist_ok=True)
                with open(j.log_path, "w") as f:
                    f.write("Traceback (most recent call last):\nRuntimeError: boom in " + j.name + "\n")
            results[j.name] = JobResult(rc == 0, rc, 500.0, 10.0)
        return results, 30.0

    def run_cmd(self, argv):
        import subprocess
        self.compact_argv = argv
        if self.compact_rc is not None:
            return subprocess.CompletedProcess(argv, self.compact_rc)
        path = argv[argv.index("--status-out") + 1]
        with open(path, "w") as f:
            json.dump({"processed": [argv[argv.index("--date") + 1]], "refetch_failed": self.refetch_failed}, f)
        return subprocess.CompletedProcess(argv, 1 if self.refetch_failed else 0)

    def night(self, d):
        return self.nightly.run_nightly(self.ctx, d, run_cmd=self.run_cmd, runner=self.runner,
                                        metrics=self.metrics.append, store=self.store)

    def test_research_runs_in_date_order_before_analyses(self):
        self.assertTrue(self.night("2026-11-17"))                 # nothing built yet: Nov 16 and Nov 17
        self.assertEqual(self.calls[:2], [["2026-11-16 research"], ["2026-11-17 research"]])
        self.assertEqual(sorted(self.calls[2]), sorted(
            f"{d} {n}" for d in ("2026-11-16", "2026-11-17")
            for n in ("episodes", "maker-baseline", "maker-live l250", "maker-live l1000", "maker-live l5000")))
        self.assertIn({"ResultsOK": 1, "JobsPeakMemoryPct": 30.0}, self.metrics)

    def test_failed_job_publishes_others_and_flags_day(self):
        self.fail = {"2026-11-16 maker-live l1000"}
        self.assertFalse(self.night("2026-11-16"))
        folder = "curated/results/maker_fills_live/date=2026-11-16"
        self.assertTrue(self.store.exists(f"{folder}/part-l250.parquet"))
        self.assertFalse(self.store.exists(f"{folder}/part-l1000.parquet"))
        self.assertTrue(self.store.exists("curated/results/episodes/date=2026-11-16/part-0.parquet"))
        status = json.loads(self.store.read("curated/results/_status/date=2026-11-16.json"))
        self.assertEqual((status["complete"], status["reasons"]), (False, ["maker-live l1000 failed"]))
        self.assertEqual(status["jobs"]["episodes"]["peak_mb"], 500.0)
        self.assertFalse(any("ResultsOK" in m for m in self.metrics))
        manifest = json.loads(self.store.read("curated/manifest.json"))["tables"]
        self.assertIn("results/episodes", manifest)

    def test_empty_start_publishes_and_flags_day(self):
        """A command that exits 3 (its day started from empty books) is published but flags the day."""
        self.empty_start = {"2026-11-16 episodes"}
        self.assertFalse(self.night("2026-11-16"))
        self.assertTrue(self.store.exists("curated/results/episodes/date=2026-11-16/part-0.parquet"))
        status = json.loads(self.store.read("curated/results/_status/date=2026-11-16.json"))
        self.assertEqual((status["complete"], status["reasons"]),
                         (False, ["episodes: previous day's results missing, started from empty books"]))
        self.assertFalse(any("ResultsOK" in m for m in self.metrics))

    def test_refetch_failure_flags_day(self):
        self.refetch_failed = ["2026-11-16"]
        self.assertFalse(self.night("2026-11-16"))
        research = [c for c in self.calls if c == ["2026-11-16 research"]]
        self.assertTrue(research)
        status = json.loads(self.store.read("curated/results/_status/date=2026-11-16.json"))
        self.assertEqual((status["complete"], status["reasons"]), (False, ["polymarket re-fetch failed"]))
        self.assertEqual(self.research_argv[-2:], ["--incomplete", "polymarket re-fetch failed"])

    def test_catch_up_builds_missing_day_first(self):
        from jobs.status import write_status
        write_status(self.store, "2026-11-16", True, [], {})
        self.night("2026-11-18")
        self.assertEqual(self.calls[:2], [["2026-11-17 research"], ["2026-11-18 research"]])

    def test_failed_job_log_tail_reaches_the_main_log(self):
        """Final review: a failed job's own output stayed on the machine; its tail now goes to the uploaded log."""
        self.fail = {"2026-11-16 episodes"}
        self.night("2026-11-16")
        self.assertTrue(any("RuntimeError: boom in 2026-11-16 episodes" in line for line in self.logged))

    def test_catch_up_days_are_reprocessed_with_refetch(self):
        """Final review: a missed day was processed without the Polymarket re-fetch and marked complete."""
        from jobs.status import write_status
        write_status(self.store, "2026-11-16", True, [], {})
        self.night("2026-11-18")
        argv = self.compact_argv
        self.assertEqual((argv[argv.index("--date") + 1], argv[argv.index("--days") + 1]), ("2026-11-18", "2"))
        self.assertIn("--refetch-poly", argv)

    def test_rebuild_reprocesses_with_refetch(self):
        """Final review: a rebuild cleared a "re-fetch failed" flag without re-fetching; it now redoes the nights."""
        self.refetch_failed = ["2026-11-16"]
        self.assertFalse(self.nightly.run_rebuild(self.ctx, "2026-11-16", "2026-11-17", run_cmd=self.run_cmd,
                                                  runner=self.runner, store=self.store))
        argv = self.compact_argv
        for flag in ("--refetch-poly", "--sort-books"):
            self.assertIn(flag, argv)
        self.assertEqual((argv[argv.index("--date") + 1], argv[argv.index("--days") + 1]), ("2026-11-17", "2"))
        self.assertNotIn("--metrics-namespace", argv)                 # a rebuild doesn't report NightlyOK
        s16 = json.loads(self.store.read("curated/results/_status/date=2026-11-16.json"))
        s17 = json.loads(self.store.read("curated/results/_status/date=2026-11-17.json"))
        self.assertEqual((s16["complete"], s16["reasons"], s17["complete"]),
                         (False, ["polymarket re-fetch failed"], True))

    def test_failed_processing_stops_the_night(self):
        self.compact_rc = 2
        self.assertFalse(self.night("2026-11-16"))
        self.assertEqual(self.calls, [])
        self.assertFalse(any("ResultsOK" in m for m in self.metrics))

    @property
    def research_argv(self):
        job, _ = self.nightly.day_jobs(self.ctx, "2026-11-16", ["polymarket re-fetch failed"], {})
        return job.argv


class MainTest(unittest.TestCase):
    ENV = {"PMA_BUCKET": "b", "AWS_REGION": "us-east-2", "PMA_INSTANCE_ID": "i-2"}

    def test_busy_lock_means_no_run(self):
        from jobs import main
        s3, clock = FakeS3(), Clock(1000)
        lock.acquire(s3, "b", owner("nightly", "i-1", 1000, ttl_s=10_800), ttl_s=10_800, clock=clock, sleep=clock.sleep)
        ran = []
        rc = main.main(["refresh"], env=self.ENV, s3=s3, flows={"refresh": lambda ctx, args: ran.append(1) or True},
                       clock=clock, sleep=clock.sleep)
        self.assertEqual((rc, ran), (3, []))                     # waited 30 min for the nightly job, then gave up
        self.assertEqual(sum(clock.slept), 1800)

    def test_lock_released_even_when_the_job_fails(self):
        from jobs import main
        s3, clock = FakeS3(), Clock(1000)

        def boom(ctx, args):
            raise RuntimeError("job crashed")
        with self.assertRaises(RuntimeError):
            main.main(["nightly", "--date", "2026-11-25"], env=self.ENV, s3=s3, flows={"nightly": boom},
                      clock=clock, sleep=clock.sleep)
        self.assertNotIn("jobs/lock.json", s3.objects)
        self.assertEqual(main.main(["nightly"], env=self.ENV, s3=s3, flows={"nightly": lambda c, a: False},
                                   clock=clock, sleep=clock.sleep), 1)

    def test_lock_names_the_machine_from_the_process_environment(self):
        """Found in the backfill (2026-11-30): boot.sh passes PMA_INSTANCE_ID in the process environment, not in
        /etc/pma-jobs.env, and the lock said "local"."""
        from unittest import mock
        from jobs import main
        s3, clock = FakeS3(), Clock(1000)
        held = []
        env = {"PMA_BUCKET": "b", "AWS_REGION": "us-east-2"}             # what /etc/pma-jobs.env holds
        with mock.patch.dict(os.environ, {"PMA_INSTANCE_ID": "i-9"}):
            main.main(["refresh"], env=env, s3=s3, flows={"refresh": lambda c, a: held.append(s3.held()) or True},
                      clock=clock, sleep=clock.sleep)
        self.assertEqual(held[0]["instance"], "i-9")


class MainSignalTest(unittest.TestCase):
    def test_sigterm_releases_the_lock(self):
        """boot.sh stops a job that runs into its time limit with SIGTERM, so the lock is released and the log
        uploaded before the machine's own shutdown timer fires."""
        import signal
        from jobs import main
        s3, clock = FakeS3(), Clock(1000)

        def stopped(ctx, args):
            os.kill(os.getpid(), signal.SIGTERM)
            return True
        before = signal.getsignal(signal.SIGTERM)
        with self.assertRaises(SystemExit) as stop:
            main.main(["refresh"], env=MainTest.ENV, s3=s3, flows={"refresh": stopped}, clock=clock, sleep=clock.sleep)
        self.assertEqual(stop.exception.code, 143)
        self.assertNotIn("jobs/lock.json", s3.objects)
        self.assertIs(signal.getsignal(signal.SIGTERM), before)


class CloudTest(unittest.TestCase):
    def test_upload_log_batches(self):
        import tempfile
        from jobs.cloud import upload_log

        class FakeLogs:
            def __init__(self):
                self.streams, self.batches = [], []

            def create_log_stream(self, logGroupName, logStreamName):
                self.streams.append((logGroupName, logStreamName))

            def put_log_events(self, logGroupName, logStreamName, logEvents):
                self.batches.append(logEvents)
        logs = FakeLogs()
        with tempfile.NamedTemporaryFile("w", suffix=".log", delete=False) as f:
            f.write("\n".join(f"line {i}" for i in range(25_000)) + "\n\n")
        self.addCleanup(os.remove, f.name)
        upload_log(logs, "/g", "nightly/2026-11-25/i-1", f.name)
        self.assertEqual(logs.streams, [("/g", "nightly/2026-11-25/i-1")])
        self.assertEqual([len(b) for b in logs.batches], [10_000, 10_000, 5_001])     # the blank line is kept
        self.assertTrue(all(e["message"] for b in logs.batches for e in b))           # CloudWatch rejects empty ones

    def test_put_metrics(self):
        from jobs.cloud import put_metrics

        class FakeCW:
            def put_metric_data(self, Namespace, MetricData):
                self.call = (Namespace, MetricData)
        cw = FakeCW()
        put_metrics(cw, "NS", {"ResultsOK": 1, "JobsPeakMemoryPct": 31.5})
        self.assertEqual(cw.call[0], "NS")
        self.assertEqual(sorted((m["MetricName"], m["Value"]) for m in cw.call[1]),
                         [("JobsPeakMemoryPct", 31.5), ("ResultsOK", 1)])


if __name__ == "__main__":
    unittest.main()
