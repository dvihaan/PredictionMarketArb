"""Tests for infra/jobs/boot.sh (the job machine's start-up script) in its dry-run mode, which prints the commands it
would run instead of running them.

    .venv/bin/python -m unittest tests.test_jobs_boot -v
"""
import os
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BOOT = os.path.join(ROOT, "infra", "jobs", "boot.sh")


def dry_run(tags):
    env = {**os.environ, "PMA_DRY_RUN": "1", "PMA_TAGS": tags, "PMA_BUCKET": "b", "AWS_REGION": "us-east-2",
           "PMA_LOG_GROUP": "/g"}
    return subprocess.run(["bash", BOOT], env=env, capture_output=True, text=True, timeout=30)


class BootScriptTest(unittest.TestCase):
    def test_boot_script_parses(self):
        self.assertEqual(subprocess.run(["bash", "-n", BOOT]).returncode, 0)

    def test_dry_run_nightly(self):
        p = dry_run("job=nightly")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("shutdown -h +180", p.stdout)
        self.assertIn("-m jobs.main nightly", p.stdout)
        self.assertIn("-m jobs.cloud upload-log --group /g --stream nightly/", p.stdout)

    def test_dry_run_refresh(self):
        p = dry_run("job=refresh")
        self.assertIn("shutdown -h +45", p.stdout)
        self.assertIn("-m jobs.main refresh", p.stdout)

    def test_dry_run_rebuild(self):
        p = dry_run("job=rebuild from=2026-11-16 to=2026-11-28 resort=yes")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("shutdown -h +480", p.stdout)
        self.assertIn("-m jobs.main rebuild --from 2026-11-16 --to 2026-11-28 --resort", p.stdout)

    def test_unknown_job_exits_non_zero(self):
        p = dry_run("job=bogus")
        self.assertNotEqual(p.returncode, 0)
        self.assertNotIn("jobs.main", p.stdout)


if __name__ == "__main__":
    unittest.main()
