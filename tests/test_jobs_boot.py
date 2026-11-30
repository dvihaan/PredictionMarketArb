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
        self.assertIn("timeout -s TERM 170m", p.stdout)                 # 10 minutes before the machine's own limit
        self.assertIn("mkdir -p /opt/pma/work/tmp", p.stdout)

    def test_temporary_files_on_disk(self):
        """Final review: /tmp on Amazon Linux 2023 is memory-backed (tmpfs); spills must go to the 30 GB disk."""
        with open(BOOT) as f:
            self.assertIn("export TMPDIR=/opt/pma/work/tmp", f.read())

    def test_dry_run_refresh(self):
        p = dry_run("job=refresh")
        self.assertIn("shutdown -h +45", p.stdout)
        self.assertIn("-m jobs.main refresh", p.stdout)

    def test_dry_run_rebuild(self):
        p = dry_run("job=rebuild from=2026-11-16 to=2026-11-28")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("shutdown -h +480", p.stdout)
        self.assertIn("-m jobs.main rebuild --from 2026-11-16 --to 2026-11-28", p.stdout)

    def test_unknown_job_exits_non_zero(self):
        p = dry_run("job=bogus")
        self.assertNotEqual(p.returncode, 0)
        self.assertNotIn("jobs.main", p.stdout)


class OpsScriptsTest(unittest.TestCase):
    """infra/update.sh, infra/server/pma-update and infra/ops.sh: syntax, and the new commands in ops.sh's help."""

    def test_scripts_parse(self):
        for script in ("infra/update.sh", "infra/server/pma-update", "infra/ops.sh"):
            self.assertEqual(subprocess.run(["bash", "-n", os.path.join(ROOT, script)]).returncode, 0, script)

    def test_ops_help_lists_job_commands(self):
        p = subprocess.run(["bash", os.path.join(ROOT, "infra", "ops.sh"), "help"], capture_output=True, text=True)
        self.assertNotEqual(p.returncode, 0)
        for command in ("logs nightly", "jobs", "run nightly", "rebuild FROM", "bootlog"):
            self.assertIn(command, p.stdout, command)

    def test_ops_help_has_no_recorder_processing_commands(self):
        """Switch-over (Task 9 Step 3): the recorder machine no longer processes, so ops.sh has no commands for its
        processing timers."""
        p = subprocess.run(["bash", os.path.join(ROOT, "infra", "ops.sh"), "help"], capture_output=True, text=True)
        for gone in ("recorder-nightly", "recorder-refresh", "ops.sh refresh", "until the switch-over"):
            self.assertNotIn(gone, p.stdout, gone)
        self.assertIn("infra/ops.sh alarms", p.stdout)                  # the whole header still prints
        self.assertIn("infra/ops.sh shell", p.stdout)
        with open(os.path.join(ROOT, "infra", "ops.sh")) as f:
            text = f.read()
        for gone in ("pma-compact", "pma-refresh", "list-timers"):
            self.assertNotIn(gone, text, gone)

    def test_update_records_the_deployed_commit(self):
        with open(os.path.join(ROOT, "infra", "update.sh")) as f:
            text = f.read()
        self.assertIn("/prediction-market-arb/deployed-commit", text)
        self.assertIn('"${1:-}" = jobs', text)
        with open(os.path.join(ROOT, "infra", "server", "pma-update")) as f:
            self.assertIn('reset --quiet --hard "${1:-origin/$PMA_BRANCH}"', f.read())


class RecorderSetupTest(unittest.TestCase):
    """infra/server/setup.sh after the switch-over: the recorder machine runs only the recorder (design §4.10)."""

    def setUp(self):
        with open(os.path.join(ROOT, "infra", "server", "setup.sh")) as f:
            self.text = f.read()

    def test_only_the_recorder_is_enabled(self):
        self.assertIn("systemctl enable pma-recorder.service\n", self.text)
        self.assertNotIn("systemctl start pma-", self.text)
        for unit in ("pma-compact.service", "pma-compact.timer", "pma-refresh.service", "pma-refresh.timer"):
            self.assertNotIn(f'"$APP"/infra/server/{unit}', self.text, unit)
            self.assertFalse(os.path.exists(os.path.join(ROOT, "infra", "server", unit)), unit)

    def test_processing_timers_are_removed_from_the_machine(self):
        """An existing machine still has the timers installed: setup.sh (re-run by pma-update) stops, disables and
        deletes them, without failing where they are already gone."""
        self.assertIn("for unit in pma-compact.timer pma-refresh.timer pma-compact.service pma-refresh.service", self.text)
        self.assertIn('systemctl disable --now "$unit" 2>/dev/null || true', self.text)
        self.assertIn('rm -f "/etc/systemd/system/$unit"', self.text)
        self.assertLess(self.text.index('rm -f "/etc/systemd/system/$unit"'), self.text.index("systemctl daemon-reload"))


if __name__ == "__main__":
    unittest.main()
