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


if __name__ == "__main__":
    unittest.main()
