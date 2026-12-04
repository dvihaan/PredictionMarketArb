# Transient Jobs Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Progress:** done 2026-12-02: all 9 tasks. Tasks 1–8 reviewed, final review fixes in eaa1097; Task 9 Steps 1–4 on 2026-11-30 (deployed, proof run, switched 02:37 UTC, backfill Nov 16–29 complete 05:36 UTC); Step 5 (Nov 30 incomplete → cache race fixed in 5c58b70, day rebuilt complete 2026-12-02; Dec 1 complete). **Plan complete.**

**Goal:** Move all processing off the recorder machine: scheduled EC2 machines run the nightly processing and analyses (00:30 UTC) and the 3-hourly refresh, publish results to `curated/results/`, catch up and flag incomplete days, and delete themselves when done; then backfill Nov 16 onward and switch over.

**Architecture:** A new `jobs/` package holds the S3 lock, day status files, a memory-gated parallel job runner, the nightly/refresh/rebuild flows and CloudWatch helpers. EventBridge Scheduler launches instances from two launch templates (nightly, refresh) tagged with the job; a small user-data stub sets a shutdown backstop, fetches the deployed commit and runs `infra/jobs/boot.sh`, which runs `python -m jobs.main <job>`, uploads the log and shuts down (the instance terminates on shutdown). `update.sh` records the deployed commit in SSM; `ops.sh` reads job logs and starts rebuilds.

**Tech Stack:** Python 3.12, boto3 (S3 conditional writes, CloudWatch, CloudWatch Logs), Bash, CloudFormation (EC2 launch templates, `AWS::Scheduler::Schedule`, IAM, Glue), Amazon Linux 2023 arm64.

**Spec:** [docs/RESEARCH_PAGE_DESIGN.md](../../RESEARCH_PAGE_DESIGN.md) §4 (approved 2026-11-29), especially §4.3, §4.4, §4.6–§4.11.

**Depends on:** [2026-11-29-recorder-image-pin.md](2026-11-29-recorder-image-pin.md) (deploys must be guarded) and [2026-11-29-daily-analyses.md](2026-11-29-daily-analyses.md) (`--sort-books`, `--resort-books`, `--partitioned`, `research --incomplete`, results layout, manifest grouping).

## Global Constraints

- The recorder machine runs only the recorder after switch-over; nothing in this plan adds work to it. Its stack definition (`RecorderInstance`, `RecorderLaunchTemplate`) is untouched; `deploy.sh`'s guard must pass.
- Machines: nightly `m8g.2xlarge` (parameter `NightlyInstanceType`), refresh `c7g.large` (`RefreshInstanceType`); `InstanceInitiatedShutdownBehavior: terminate`; public IPv4 (the Kalshi API has no IPv6); root disk gp3 30 GB, deleted on termination.
- Schedules: nightly `cron(30 0 * * ? *)`, refresh `cron(15 3,6,9,12,15,18,21 * * ? *)`, UTC; parameter `SchedulesState` (`DISABLED` by default; `deploy.sh` passes it only when `SCHEDULES_STATE` is set, so a routine deploy never flips it).
- Time limits (shutdown backstop): stub 480 min at boot; then nightly 180, refresh 45, rebuild 480.
- Each job: `PMA_DUCKDB_MEMORY=1GB`; the runner starts a job only when available memory ≥ 1.25 × its expected peak (previous night's peak for that job name, else 1500 MB).
- S3 keys: lock `jobs/lock.json`; day status `curated/results/_status/date=D.json`; results `curated/results/<table>/date=D/<part>.parquet`.
- CloudWatch: log group `/prediction-market-arb/jobs` (30-day retention), stream `<job>/<date>/<instance-id>`; metrics in `MetricsNamespace`: `NightlyOK` (unchanged, from compaction), `ResultsOK`, `JobsPeakMemoryPct`.
- Deploys: Binoy runs `infra/deploy.sh` and `infra/update.sh`. The executor never deploys, never starts machines without Binoy's go, never pushes.
- Public repository: no account IDs, bucket names, hosts, emails or passwords in code, tests, logs or docs. Commit messages carry no Claude attribution.

## Review Focus

1. A lock left by a machine that died: a later job takes it over once it is older than its time limit (lock test pins this); a live lock is never taken over.
2. A failed git clone or package install on a new machine: the machine still shuts down (stub test pins the backstop and the exit trap).
3. One analysis job failing: the other tables are published, the day's status is incomplete with the failed job named, `ResultsOK` is not sent (nightly test pins this).
4. A missing night: the next nightly builds it before yesterday, in date order (status test pins `days_to_build`).
5. A routine `deploy.sh` without `SCHEDULES_STATE`: the schedules keep their current state (stack test pins that the parameter is only passed when set).

---

### Task 1: S3 lock

**Files:** Create `jobs/__init__.py`, `jobs/lock.py`; Test `tests/test_jobs.py`

**Interfaces:**
- Produces: `acquire(s3, bucket, owner: dict, ttl_s: int, wait_s: int = 0, poll_s: int = 30, key="jobs/lock.json", clock=time.time, sleep=time.sleep) -> bool`. Creates the object with `IfNoneMatch="*"`; if it exists and its `started` (epoch s) is older than its own `ttl_s`, replaces it with `IfMatch=<etag>` (takeover); otherwise polls until `wait_s` runs out. `owner` = `{"job", "instance", "started", "ttl_s"}`.
- Produces: `release(s3, bucket, owner: dict, key="jobs/lock.json") -> bool`: deletes only if the stored owner's `instance` and `started` match.

- [x] **Step 1: Failing tests** with a fake S3 client that honours `IfNoneMatch`/`IfMatch` (raises `botocore.exceptions.ClientError` with code `PreconditionFailed`): `test_acquire_free_lock`, `test_busy_lock_waits_then_fails`, `test_abandoned_lock_is_taken_over` (Review Focus 1), `test_release_only_own_lock`.
- [x] **Step 2: Run** `.venv/bin/python -m unittest tests.test_jobs -v` → fail (no module).
- [x] **Step 3: Implement.**
- [x] **Step 4: Run** → pass.
- [x] **Step 5: Commit** `git commit -m "jobs: S3 lock with conditional writes and takeover of abandoned locks"`.

### Task 2: Day status and catch-up

**Files:** Create `jobs/status.py`; Test `tests/test_jobs.py`

**Interfaces:**
- Produces: `status_key(d) -> str`; `write_status(store, d, complete: bool, reasons: list[str], jobs: dict[str, dict])` (JSON: `date`, `complete`, `reasons`, `jobs` = name → `{"ok", "peak_mb", "seconds"}`, `written_ms`); `read_status(store, d) -> dict | None`.
- Produces: `days_to_build(store, yesterday: str, back: int = 7, first_live: str = "2026-11-16") -> list[str]`: dates in `[max(first_live, yesterday-back+1), yesterday]` with no status file, oldest first, always including `yesterday`.
- Produces: `expected_peaks(store, yesterday) -> dict[str, float]`: job name → peak MB from the most recent status file found in the last 7 days.

- [x] **Step 1: Failing tests** (`recorder.store.LocalStore` in a temp dir): `test_status_roundtrip`, `test_days_to_build_fills_gaps_in_order` (statuses for D-3 and D-1 exist → `[D-2, D]`; Review Focus 4), `test_days_to_build_starts_at_first_live`, `test_expected_peaks_from_latest_status`.
- [x] **Step 2: Run** → fail. **Step 3: Implement.** **Step 4: Run** → pass.
- [x] **Step 5: Commit** `git commit -m "jobs: day status files and catch-up of missing days"`.

### Task 3: Memory-gated parallel runner

**Files:** Create `jobs/runner.py`; Test `tests/test_jobs.py`

**Interfaces:**
- Produces: `Job(name: str, argv: list[str], mem_mb: float, log_path: str)` (dataclass); `JobResult(ok: bool, returncode: int, peak_mb: float, seconds: float)`.
- Produces: `run_jobs(jobs: list[Job], available_mb=meminfo_available_mb, spawn=..., reap=..., sample=..., clock=time.monotonic, log=print) -> tuple[dict[str, JobResult], float]`: starts jobs in list order whenever `available_mb() >= 1.25 * job.mem_mb` (always at least one running); `reap()` returns `(handle, returncode, peak_mb)` from `os.wait4` (`ru_maxrss` KB on Linux); returns results and the run's peak memory use in % of total (sampled from `/proc/meminfo` by `sample()` every 5 s). The real `spawn` redirects each job's output to its `log_path`.

- [x] **Step 1: Failing tests** with fake `spawn`/`reap`/`available_mb`: `test_starts_only_when_memory_is_free` (available 3000 MB, jobs of 1500 → at most one running until one ends), `test_one_failure_does_not_stop_others`, `test_peaks_and_durations_recorded`.
- [x] **Step 2: Run** → fail. **Step 3: Implement** (Linux-only defaults read `/proc/meminfo`; tests never touch it). **Step 4: Run** → pass.
- [x] **Step 5: Commit** `git commit -m "jobs: memory-gated parallel runner with per-job peaks"`.

### Task 4: Nightly, refresh and rebuild flows

**Files:** Create `jobs/nightly.py`, `jobs/main.py`; Modify `recorder/compact.py` (`--status-out`); Test `tests/test_jobs.py`, `tests/test_compact.py`

**Interfaces:**
- Consumes: Tasks 1–3; plan 2's CLI flags.
- Produces: compaction `--status-out PATH`: JSON `{"processed": [dates], "refetch_failed": [dates]}` (a failed re-fetch already withholds `NightlyOK`; now it is also reported).
- Produces: `Context(store_url, bucket, region, namespace, pairs_url, out_dir, cache_dir, python, log)`.
- Produces: `day_jobs(ctx, d, reasons: list[str]) -> tuple[Job, list[Job]]`: the research job (`research --from d --to d --out ctx.out_dir --source s3://… --cache … [--incomplete r …]`) and the analysis jobs (`episodes --partitioned`, `maker-baseline --partitioned`, and `maker-live --latency L --no-baseline --partitioned` for each `L` in `maker_live.LATENCIES_MS`), all with `--from d --to d`.
- Produces: `publish(store, out_dir, table, d) -> list[str]`: uploads every file under `<out_dir>/results/<table>/date=d/` to the same path under `curated/`.
- Produces: `build_days(ctx, days, reasons_by_day, runner=run_jobs) -> bool`: research day by day in date order (publishing `pair_quotes`, `pairs`, `daily_quality` after each success), then all analysis jobs for all days through the runner, publishing each job's table/day on success; writes each day's status (`complete` = no reasons and every job ok; failed jobs named in `reasons`); rebuilds the manifest (`recorder.compact --manifest-only`); returns whether every day is complete.
- Produces: `run_nightly(ctx, d)`: compaction (`--pairs … --refetch-poly --sort-books --metrics-namespace … --status-out …`), then `build_days(ctx, days_to_build(store, d), reasons)`; sends `ResultsOK=1` only if complete, and `JobsPeakMemoryPct`. `run_refresh(ctx)`: compaction `--today --sort-books`. `run_rebuild(ctx, from_d, to_d)`: processing with the re-fetch over the range (final review: a rebuild redoes the nights), then `build_days` over the range.
- Produces: `python -m jobs.main nightly [--date D] | refresh | rebuild --from D --to D`: builds the context from `/etc/pma-jobs.env`, takes the lock (nightly waits up to 60 min, refresh 30, rebuild 0; TTL = the job's time limit), runs the flow, always releases the lock, exits non-zero on failure.

- [x] **Step 1: Failing tests** (fake runner and fake subprocess runner; `LocalStore`):
  - `test_research_runs_in_date_order_before_analyses`.
  - `test_failed_job_publishes_others_and_flags_day` (Review Focus 3): maker-live `l1000` fails → its file is not published, the others are, status `complete = False` with `maker-live l1000 failed` in reasons, `ResultsOK` not sent.
  - `test_refetch_failure_flags_day`: compaction status lists the day in `refetch_failed` → research gets `--incomplete "polymarket re-fetch failed"`, status incomplete.
  - `test_catch_up_builds_missing_day_first`.
  - compaction: `test_status_out_reports_refetch_failure`.
- [x] **Step 2: Run** → fail. **Step 3: Implement.** **Step 4: Run** the whole suite → pass.
- [x] **Step 5: Commit** `git commit -m "jobs: nightly, refresh and rebuild flows with publishing, status and catch-up"`.

### Task 5: CloudWatch helpers and job packages

**Files:** Create `jobs/cloud.py`, `requirements-jobs.txt`; Test `tests/test_jobs.py`

**Interfaces:**
- Produces: `put_metrics(cw, namespace, values: dict[str, float])`; `upload_log(logs, group, stream, path)` (creates the stream, sends events in batches under 1 MB and 10,000 events, one event per line, timestamps = upload time); CLI `python -m jobs.cloud upload-log --group G --stream S --path P`.
- Produces: `requirements-jobs.txt` = `-r requirements.txt` plus `duckdb==2.0.0`.

- [x] **Step 1: Failing tests** with fake clients: `test_upload_log_batches` (25,000 lines → 3 `put_log_events` calls), `test_put_metrics`.
- [x] **Step 2–4:** run → fail; implement; run → pass.
- [x] **Step 5: Commit** `git commit -m "jobs: CloudWatch metrics and log upload; job machine requirements"`.

### Task 6: Machine start-up

**Files:** Create `infra/jobs/boot.sh`; Test `tests/test_jobs_boot.py`

**Interfaces:**
- Consumes: `/etc/pma-jobs.env` written by the user-data stub (Task 7): `AWS_REGION`, `PMA_BUCKET`, `PMA_METRICS_NAMESPACE`, `PMA_LOG_GROUP`, `PMA_REPO`.
- Produces: `boot.sh`: reads the instance tags `pma-job`, `pma-from`, `pma-to` from the instance metadata service; re-arms the shutdown timer for the job (`shutdown -c; shutdown -h +N`); creates `/opt/pma/venv` and installs `requirements-jobs.txt`; runs `python -m jobs.main <job> …` with `PMA_DUCKDB_MEMORY=1GB`, output to `/var/log/pma-job.log`; uploads the log (stream `<job>/<date>/<instance-id>`); exits (the stub's exit trap shuts the machine down). `PMA_DRY_RUN=1` with `PMA_TAGS="job=… from=… to=…"` prints the commands instead of running them.

- [x] **Step 1: Failing tests** (`subprocess`, bash): `test_boot_script_parses` (`bash -n`), `test_dry_run_nightly` (prints a `shutdown -h +180` and a `python -m jobs.main nightly` line), `test_dry_run_rebuild` (`+480`, `--from`/`--to` passed through), `test_unknown_job_exits_non_zero`.
- [x] **Step 2–4:** run → fail; implement; run → pass.
- [x] **Step 5: Commit** `git commit -m "Job machine start-up script"`.

### Task 7: Stack resources

**Files:** Modify `infra/stack.yaml`, `infra/deploy.sh`; Test `tests/test_infra.py`

**Interfaces:**
- Produces parameters: `JobsAmiId` (SSM type, default latest AL2023 arm64), `NightlyInstanceType` (`m8g.2xlarge`), `RefreshInstanceType` (`c7g.large`), `SchedulesState` (`DISABLED`/`ENABLED`, default `DISABLED`).
- Produces resources: `JobsRole` (S3 get/put on `raw/*`, `curated/*`, `ref/*`; get/put/delete on `jobs/*`; list bucket; `ssm:GetParameter` on `/prediction-market-arb/deployed-commit`; `cloudwatch:PutMetricData` in the namespace; `logs:CreateLogStream`/`PutLogEvents` on the jobs log group; `AmazonSSMManagedInstanceCore`), `JobsInstanceProfile`, `JobsSecurityGroup` (no ingress), `NightlyLaunchTemplate` and `RefreshLaunchTemplate` (shutdown behaviour `terminate`, `InstanceMetadataTags: enabled`, IMDSv2 required, public IP, 30 GB gp3 encrypted, tags as the recorder's, user-data stub), `JobsLogGroup`, `SchedulerRole` (`ec2:RunInstances`, `ec2:CreateTags` on run, `iam:PassRole` for `JobsRole`), `NightlySchedule` and `RefreshSchedule` (target `arn:aws:scheduler:::aws-sdk:ec2:runInstances`, input with the launch template, `MinCount/MaxCount 1` and a `pma-job` tag), alarms `ResultsMissingAlarm` (no `ResultsOK` for 26 h, missing data = breaching, as `nightly-job-missing`) and `JobsPeakMemoryAlarm` (`JobsPeakMemoryPct` > 50), Glue tables `pair_quotes`, `pairs`, `daily_quality`, `episodes`, `maker_fills_baseline`, `maker_fills_live` (date projection from 2026-11-16, location `curated/results/<table>/`), and the new columns on `books` (`suspect_levels`) and `trades` (`recv_ms`, `tx_hash`).
- User-data stub (both templates): first `shutdown -h +480` and `trap 'shutdown -h now' EXIT`; write `/etc/pma-jobs.env`; install git and Python 3.12; read the deployed commit from SSM (fail if unset); clone the repository and check out that commit; run `infra/jobs/boot.sh`.
- `deploy.sh`: passes `SchedulesState` only when `SCHEDULES_STATE` is set (Review Focus 5), the instance types only when `NIGHTLY_INSTANCE_TYPE`/`REFRESH_INSTANCE_TYPE` are set.

- [x] **Step 1: Failing tests** (`CfnLoader`): `test_job_templates_terminate_on_shutdown`, `test_user_data_sets_backstop_before_anything` (the stub's first commands are the `shutdown -h +480` and the trap; Review Focus 2), `test_schedules`, `test_alarms`, `test_glue_results_columns_match_python_schemas` (Arrow → Glue types: string→string, int64→bigint, float64→double, bool→boolean, list<struct> → array<struct<…>>; compares with `research.SCHEMAS`, `episodes.EPISODES_SCHEMA`, `maker_live.SCHEMA`, `maker_baseline.SCHEMA`), `test_recorder_definition_unchanged` (from plan 1, still passing), `test_deploy_passes_schedules_state_only_when_set` (reads `deploy.sh` text).
- [x] **Step 2: Run** `.venv/bin/python -m unittest tests.test_infra -v` → fail.
- [x] **Step 3: Implement.**
- [x] **Step 4: Run** `.venv/bin/python -m unittest discover -s tests && .venv/bin/cfn-lint infra/stack.yaml` → pass, no lint output.
- [x] **Step 5: Commit** `git commit -m "Stack: job machines, schedules, alarms and Glue tables for results"`.

### Task 8: Deploy and operations commands

**Files:** Modify `infra/update.sh`, `infra/server/pma-update`, `infra/ops.sh`; Test `tests/test_jobs_boot.py` (syntax checks)

**Interfaces:**
- Produces: `infra/update.sh [jobs]`: resolves the branch's commit (`git ls-remote <repo> refs/heads/<branch>`), writes it to SSM `/prediction-market-arb/deployed-commit` (String, overwrite), prints it; without `jobs`, also runs `pma-update <sha>` on the recorder. `pma-update [sha]`: resets to that commit when given (else the branch tip, as today).
- Produces: `infra/ops.sh logs nightly|refresh|rebuild [lines]` (latest stream with that prefix in the jobs log group), `ops.sh jobs` (running job machines: id, job tag, launch time, type), `ops.sh run nightly|refresh`, `ops.sh rebuild FROM [TO]` (start a machine from the template with the tags; prints its id) and `ops.sh bootlog`, and a memory line (`free -m`) in `ops.sh status`.

- [x] **Step 1: Failing tests:** `bash -n` on the three scripts; `ops.sh` usage text lists the new commands (run with no arguments, exit code 1, stdout contains `rebuild`).
- [x] **Step 2–4:** run → fail; implement; run → pass.
- [x] **Step 5: Commit** `git commit -m "Deploy records the commit job machines run; ops commands for job logs, runs and rebuilds"`.

### Task 9: Switch-over and backfill (with Binoy)

**Files:** Modify `infra/server/setup.sh` (step 3 only), `TASKS.md`, `docs/RESEARCH_PAGE_DESIGN.md` §4 (results note), `README` operations section if it lists the timers.

Every step that changes AWS is Binoy's to run or approve; record each result in TASKS.md as it happens. Reordered after the final review (2026-11-30): the recorder's own timers use a local lock and the job machines the S3 lock, so the two must not process the same days at once; the switch therefore comes before the backfill, and a small proof run comes before both.

- [x] **Step 1: Deploy the job resources (Binoy).** Done 2026-11-30 02:08 UTC: the first plan-only run hit CloudFormation's 51,200-byte inline template limit, fixed by staging the template in the data bucket (afd4022); plan showed 17 Add, Modify BooksTable/TradesTable, no recorder change; deploy UPDATE_COMPLETE (both tables updated in place), schedules DISABLED, deployed commit afd4022, recorder untouched (running since 2026-11-17), no job machines running. Original text: `PLAN_ONLY=1 ALERT_EMAILS="first,second" infra/deploy.sh` (both alert addresses) → expected: `Add` lines for the new resources and `Modify` for the `books`/`trades` Glue tables; no recorder lines. Then the same without `PLAN_ONLY` (schedules stay `DISABLED`), then `infra/update.sh jobs`. Expect a `results-missing` alarm email soon after: there are no results until the first nightly run, so it stays in ALARM until then.
- [x] **Step 2: Proof run on one old day (Binoy's go).** Done 2026-11-30: machine 02:18–02:24 UTC, processing with re-fetch (1,773 Polymarket trades) then research, episodes, maker baseline and 3 maker-live latencies in parallel, all exit 0, peak 761 MB per job; status complete, six results tables written and in the manifest, lock released, machine deleted itself, boot log uploaded. `infra/ops.sh rebuild 2026-11-16 2026-11-16` (an old day, which the recorder's timers never touch). Changed from Nov 20 (2026-11-30): with no results for Nov 19 yet, a lone Nov 20 starts from empty books and is correctly flagged incomplete (exit 3), which would not prove the normal path; Nov 16 is the first live day (no books on Nov 15), so it starts from empty legitimately and should come out complete. Check: `ops.sh jobs` shows the machine with tags `pma-job=rebuild` and `Project`; `ops.sh logs rebuild` shows processing, research, episodes and maker jobs, and `df /tmp` is not needed because TMPDIR is on disk; the day's status file is complete; the results appear in the manifest; the machine is gone afterwards; `ops.sh bootlog` shows the start-up log.
- [x] **Step 3: Switch (Binoy), during the day, away from 00:30 and the :15 refreshes.** Done 2026-11-30: `update.sh` 02:35 UTC ran f53990b on the recorder (timers removed; recorder restarted 02:35:04, one minute missing from the metrics, both feeds back the next minute), then the deploy with the schedules enabled (only the two schedules modified, UPDATE_COMPLETE 02:37). Committed 4b58bdb (setup.sh removes the timers, unit files deleted, ops.sh recorder-timer commands removed). Order changed (2026-11-30): `infra/update.sh` first, then the deploy with the schedules enabled, so the recorder's timers and the job machines are never both active. Original text: commit `setup.sh` stopping, disabling and removing `pma-compact.{service,timer}` and `pma-refresh.{service,timer}` (`git commit -m "Recorder machine runs only the recorder: processing timers removed"`); Binoy runs `SCHEDULES_STATE=ENABLED ALERT_EMAILS="first,second" infra/deploy.sh` and `infra/update.sh`. From here on only job machines process, under the S3 lock.
- [x] **Step 4: Backfill (Binoy's go).** Done 2026-11-30: `ops.sh rebuild 2026-11-16 2026-11-29`, one m8g.2xlarge 04:18–05:36 UTC (78 min, ~$0.47): processing with the re-fetch 56 min (240–310 s a day, single core; re-fetch found 1,934–8,434 Polymarket trades a day), results 21 min (days overlap: a day's analyses need only the previous day's processing and pair_quotes). All 14 days complete, 84 jobs exit 0, peak 1,144 MB per job (Nov 28), slowest job maker-baseline 255 s; six tables × 14 days in S3 and the manifest; lock released; machine gone. Laptop rerun of Nov 24 against S3 (research, episodes) identical row for row to the published files (141 episodes, 335,175 pair_quotes rows). Athena reads every new table; episodes Nov 16–27 = 14,054 pieces − 147 `continues` = 13,907, exactly the 3.F continuous count. Found: the lock named the machine "local" (fixed in c2f1729, reaches the job machines with the next `update.sh`). Original text: `infra/ops.sh rebuild 2026-11-16 <yesterday>`: re-processes every day with the Polymarket re-fetch (book files in time order), then builds all results day by day. Follow with `ops.sh logs rebuild`. Expected: every day's status `complete = True` (unless a re-fetch failed: the day is flagged and can be rebuilt again), the six results tables in the manifest for every day, the machine gone afterwards. From the laptop over HTTPS: `episodes` and `pair_quotes` for Nov 24 match the laptop's plan-2 runs; Athena `SELECT date, count(*) FROM episodes GROUP BY date` returns a row per day.
- [x] **Step 5: Watch two nights.** `ops.sh status`, `ops.sh logs nightly` and `ops.sh alarms` each morning: `results-missing` back to OK, statuses complete, refreshes ran, no job machine left running; the recorder machine's available memory up and swap use down against 2026-11-28 (≈520 MB available, 445 MB swap). Record in TASKS.md, mark 3.G done, update design §4 with a results note, commit.
  - Night 1 (Dec 1 00:30 UTC, Nov 30 data): processing OK (208 s, 1,375 Polymarket trades re-fetched); research, episodes, maker-live l1000 and l5000 OK; **maker-baseline and maker-live l250 failed after 1 s**: the five analyses start together on an empty cache and fetched Nov 29's pairs file at once through the same `pairs.json.tmp`, so two found it already renamed (`FileNotFoundError`). The backfill never hit it (each day's previous-day file was already cached). Status incomplete, `ResultsOK` withheld, as designed. Fixed in 5c58b70 (each cache write has its own temporary file; the index had the same race), test `SharedCacheTest`. The day seed reads only the previous day's state file and `pair_quotes`, so Dec 1 is not affected.
  - Night 2 (Dec 2 00:30 UTC, Dec 1 data): complete, six jobs exit 0, peak 942 MB per job, ~6 min; `results-missing` ALARM → OK at 01:29 UTC (it had gone INSUFFICIENT_DATA → ALARM at 02:29 UTC Nov 30, right after the deploy: `FILL(m1, 0)` turns no data into zeros, not INSUFFICIENT_DATA as expected). T-bill fetch failed once (Treasury site); the analyses used the stored Nov 30 rate.
  - Refreshes: 14 of 14 exit 0 since the first one; no job machine left running; the lock was released each time.
  - Nov 30 rebuilt after `update.sh jobs` (5c58b70): complete, six jobs exit 0, peak 963 MB, 8 min; books and trades identical to the first run.
  - Recorder machine (2026-12-02 03:33 UTC): running since the switch with no restart; 476 MB available of 910 MB, **swap 28 MB** (445 MB on 2026-11-28); every alarm OK.
