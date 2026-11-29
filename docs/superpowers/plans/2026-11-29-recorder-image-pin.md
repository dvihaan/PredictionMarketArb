# Recorder Image Pin Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Progress:** done 2026-11-29 (commits b4f144a, 9994d43; reviewed; Binoy's plan-only run: no recorder change).

**Goal:** Make `infra/deploy.sh` safe again: the recorder machine keeps the image it runs today, and every deploy stops before executing a change set that would touch the recorder or the data bucket.

**Architecture:** The stack's `AmiId` parameter is an SSM-parameter type that CloudFormation re-resolves on every update; it points at "latest Amazon Linux 2023", which moved on Nov 27. `deploy.sh` will point it at a project SSM parameter holding the recorder's current image ID, so the resolved value (and the template) stay the same. `deploy.sh` also creates the change set without executing it, checks it with a small Python guard, and only then executes.

**Tech Stack:** Bash, AWS CLI, CloudFormation change sets, Python 3.12 (`unittest`), PyYAML (tests).

**Spec:** [docs/RESEARCH_PAGE_DESIGN.md](../../RESEARCH_PAGE_DESIGN.md) §4.7 ("The recorder's machine image is pinned"); TASKS.md Open questions 4.

## Global Constraints

- The recorder's definition (`RecorderInstance`, `RecorderLaunchTemplate`) must not change in the template; changing the launch template replaces the machine.
- Deploys are run by Binoy. The executor never runs `infra/deploy.sh` or executes a change set; at most it asks Binoy to run the plan-only mode.
- The repository is public: never print or commit the AWS account ID, bucket name, CloudFront host, alert emails or passwords. AMI IDs are public Amazon image IDs but are not written into the repository either (they live in SSM).
- Commit messages carry no Claude attribution.

## Review Focus

1. A change set that CloudFormation evaluates as "Conditional" replacement of the recorder (dynamic evaluation) must be blocked, not allowed.
2. A deploy with no changes ("No changes to deploy") must exit 0 without trying to describe or execute a change set.
3. A first deploy (no stack yet) has no running recorder to read the image from: it must fall back to the latest image, not fail.
4. A change set that removes or replaces the data bucket must be blocked even though the bucket is not the recorder.
5. `ALLOW_RECORDER_CHANGE=1` is the only way past the guard, and the script says so when it blocks.

---

### Task 1: Pin the recorder's image and guard every deploy

**Files:**
- Create: `infra/changeset_guard.py`
- Modify: `infra/deploy.sh`
- Test: `tests/test_infra.py`

**Interfaces:**
- Produces: `changeset_guard.blocked_changes(changeset: dict) -> list[str]`: one human-readable line per blocking change in an `aws cloudformation describe-change-set` result; empty list when safe. CLI: `python3 infra/changeset_guard.py < changeset.json` prints a summary of all changes, then the blocking lines, and exits 1 if any (0 otherwise).
- Protected: `RecorderInstance`, `RecorderLaunchTemplate` (any action blocks); `DataBucket` (blocks on `Remove`, or `Replacement` of `True` or `Conditional`).
- Produces: SSM parameter `/prediction-market-arb/recorder-ami` (String, the running recorder's image ID), written by `deploy.sh` when the stack exists.

- [x] **Step 1: Write the failing tests** in `tests/test_infra.py`, class `ChangeSetGuardTest`, loading `infra/changeset_guard.py` by path (it is a script, like the stack's embedded code):

```python
def change(logical, action="Modify", replacement="False"):
    return {"Type": "Resource", "ResourceChange": {"LogicalResourceId": logical, "Action": action,
                                                   "Replacement": replacement, "ResourceType": "X"}}

def test_recorder_changes_block(self):
    for logical in ("RecorderInstance", "RecorderLaunchTemplate"):
        self.assertTrue(guard.blocked_changes({"Changes": [change(logical)]}))

def test_conditional_recorder_replacement_blocks(self):
    self.assertTrue(guard.blocked_changes({"Changes": [change("RecorderInstance", replacement="Conditional")]}))

def test_bucket_removal_or_replacement_blocks_but_modify_does_not(self):
    self.assertTrue(guard.blocked_changes({"Changes": [change("DataBucket", action="Remove")]}))
    self.assertTrue(guard.blocked_changes({"Changes": [change("DataBucket", replacement="Conditional")]}))
    self.assertEqual(guard.blocked_changes({"Changes": [change("DataBucket")]}), [])

def test_other_resources_pass(self):
    self.assertEqual(guard.blocked_changes({"Changes": [change("NightlySchedule", action="Add"),
                                                        change("AlertTopic")]}), [])

def test_cli_exit_codes(self):
    # subprocess: python3 infra/changeset_guard.py with JSON on stdin → returncode 1 for a recorder change, 0 for safe
```

Also add `test_recorder_definition_unchanged`: the parsed template's `RecorderLaunchTemplate.Properties.LaunchTemplateData.ImageId` is still `{"Ref": "AmiId"}`-equivalent (with `CfnLoader`, the scalar `"AmiId"`), and `RecorderInstance.Properties` still has exactly `InstanceType` and `LaunchTemplate`.

- [x] **Step 2: Run the tests and see them fail**

Run: `.venv/bin/python -m unittest tests.test_infra.ChangeSetGuardTest -v`
Expected: FAIL/ERROR: `infra/changeset_guard.py` does not exist (the definition test passes already; it pins today's state).

- [x] **Step 3: Implement `blocked_changes` and the CLI in `infra/changeset_guard.py`**

Standard library only (it runs on Binoy's laptop with `python3`). The summary prints `Action LogicalResourceId (Replacement: X)` per change.

- [x] **Step 4: Run the tests and see them pass**

Run: `.venv/bin/python -m unittest tests.test_infra -v`
Expected: PASS (all infra tests).

- [x] **Step 5: Change `infra/deploy.sh`**

1. After the Kalshi key check, if the stack exists (`aws cloudformation describe-stacks` succeeds), read the recorder's image ID (`RecorderInstanceId` output → `aws ec2 describe-instances ... ImageId`) and `put-parameter --overwrite --type String --name /prediction-market-arb/recorder-ami`; set `AMI_PARAM=/prediction-market-arb/recorder-ami`. Otherwise (first deploy) leave `AMI_PARAM` empty and echo that the latest image is used.
2. Replace the single `aws cloudformation deploy` with `aws cloudformation deploy ... --no-execute-changeset`, adding `"AmiId=$AMI_PARAM"` to `--parameter-overrides` when `AMI_PARAM` is set. If the output says there are no changes, echo that and skip to the web-page upload. Otherwise take the change set ARN from the output, run `aws cloudformation describe-change-set --change-set-name "$ARN" --output json | python3 "$HERE/changeset_guard.py"`; if it exits 1 and `ALLOW_RECORDER_CHANGE` is not `1`, delete the change set, print `Stopped: this change set would change the recorder or the data bucket (see above). Nothing was deployed. To proceed anyway: ALLOW_RECORDER_CHANGE=1 infra/deploy.sh` and exit 1.
3. `PLAN_ONLY=1`: after printing the guard's summary, delete the change set and exit 0 without uploading pages.
4. Otherwise `aws cloudformation execute-change-set` and `aws cloudformation wait stack-update-complete` (or `stack-create-complete` for a first deploy), then continue as today.
5. Update the header comment: the two new environment variables and why the image is pinned.

- [x] **Step 6: Check the script**

Run: `bash -n infra/deploy.sh && .venv/bin/cfn-lint infra/stack.yaml`
Expected: no output from either (the template is unchanged).

- [x] **Step 7: Commit**

```bash
git add infra/changeset_guard.py infra/deploy.sh tests/test_infra.py
git commit -m "Pin the recorder's image and stop any deploy that would change the recorder or the data bucket"
```

- [x] **Step 8: Verify with Binoy (no deploy)**

Ask Binoy to run `PLAN_ONLY=1 ALERT_EMAILS=... infra/deploy.sh` (or approve the executor running it). Expected: "No changes to deploy", or a summary with no `RecorderInstance`/`RecorderLaunchTemplate` lines and exit 0. If the guard blocks, stop and report the summary: do not look for a way around it. Then update TASKS.md Open questions 4 to "resolved" with the date and the plan-only result, and commit.
