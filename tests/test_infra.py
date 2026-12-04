"""Tests for infra/stack.yaml and the scripts that deploy it: the CloudFront password function (run in Node, skipped
if Node isn't installed), the assistant's stack resources and permissions, deploy.sh, update.sh and ops.sh (each run
against a fake AWS command), the zip builder deploy.sh uses for the functions' code, and the change-set guard. The API
functions' own code is tested in test_api.py and test_worker.py.

    .venv/bin/python -m unittest discover -s tests
"""
import base64
import hashlib
import importlib.util
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATE = os.path.join(ROOT, "infra", "stack.yaml")


class CfnLoader(yaml.SafeLoader):
    """Reads CloudFormation YAML, keeping each !Tag's argument as plain data."""


def _any_tag(loader, tag_suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    return loader.construct_mapping(node)


CfnLoader.add_multi_constructor("!", _any_tag)


def template():
    with open(TEMPLATE, encoding="utf-8") as f:
        return yaml.load(f, Loader=CfnLoader)


def resources():
    return template()["Resources"]


PASSWORD = "s3cret:pw"            # contains a colon on purpose
HASH = hashlib.sha256(PASSWORD.encode()).hexdigest()

NODE_TESTS = r"""
const handler = require('./auth.js');
const H = process.argv[2];
const b64 = s => Buffer.from(s).toString('base64');
const req = (uri, headers = {}, cookies = {}) => ({request: {uri, headers, cookies}});
const cases = [
  ['login page is public', req('/login.html'), r => r.uri === '/login.html'],
  ['root without auth redirects to login', req('/'), r => r.statusCode === 302 && r.headers.location.value === '/login.html'],
  ['html without auth redirects to login', req('/index.html'), r => r.statusCode === 302],
  ['data without auth is 401 with a Basic challenge', req('/curated/manifest.json'),
   r => r.statusCode === 401 && /Basic/.test(r.headers['www-authenticate'].value)],
  ['cookie with the hash passes; / serves index.html', req('/', {}, {pma_auth: {value: H}}), r => r.uri === '/index.html'],
  ['wrong cookie fails', req('/x.parquet', {}, {pma_auth: {value: 'nope'}}), r => r.statusCode === 401],
  ['Bearer password passes and the header is removed', req('/api/query', {authorization: {value: 'Bearer s3cret:pw'}}),
   r => r.uri === '/api/query' && !r.headers.authorization],
  ['Basic any-user:password passes (password with a colon)',
   req('/curated/a.parquet', {authorization: {value: 'Basic ' + b64('vihaan:s3cret:pw')}}), r => r.uri === '/curated/a.parquet'],
  ['Basic wrong password fails', req('/curated/a.parquet', {authorization: {value: 'Basic ' + b64('vihaan:wrong')}}),
   r => r.statusCode === 401],
  ['assistant records are 403 with the right password', req('/assistant/2026/12/03/x.json', {authorization: {value: 'Bearer s3cret:pw'}}),
   r => r.statusCode === 403],
  ['assistant records are 403 with the cookie', req('/assistant/2026/12/03/x.json', {}, {pma_auth: {value: H}}),
   r => r.statusCode === 403],
  ['assistant records are 403 without a password too', req('/assistant/2026/12/03/x.json'), r => r.statusCode === 403],
  ['an encoded path to assistant records is 403', req('/%61ssistant/2026/12/03/x.json', {authorization: {value: 'Bearer s3cret:pw'}}),
   r => r.statusCode === 403],
  ['curated data still passes with the right password', req('/curated/results/pairs/date=2026-12-03/a.parquet', {authorization: {value: 'Bearer s3cret:pw'}}),
   r => r.uri === '/curated/results/pairs/date=2026-12-03/a.parquet'],
  ['a page whose name starts like the folder is not blocked', req('/assistants.html', {}, {pma_auth: {value: H}}),
   r => r.uri === '/assistants.html'],
  ['a path that cannot be decoded is 403, even with the cookie', req('/%E0%A4%A', {}, {pma_auth: {value: H}}),
   r => r.statusCode === 403],
  ['an undecodable path to assistant records is 403', req('/assistant/%E0%A4%A/x.json', {authorization: {value: 'Bearer s3cret:pw'}}),
   r => r.statusCode === 403],
  ['an encoded path with a bad escape after it is 403', req('/%61ssistant/2026/%zz.json', {}, {pma_auth: {value: H}}),
   r => r.statusCode === 403],
  ['a lone % is 403 without a password too', req('/curated/100%.parquet'), r => r.statusCode === 403],
  ['a path through /../ to assistant records is 403', req('/x/../assistant/2026/12/03/x.json', {authorization: {value: 'Bearer s3cret:pw'}}),
   r => r.statusCode === 403],
  ['an encoded /../ to assistant records is 403', req('/x/%2e%2e/assistant/2026/12/03/x.json', {authorization: {value: 'Bearer s3cret:pw'}}),
   r => r.statusCode === 403],
  ['an encoded slash and dots to assistant records is 403', req('/x%2F..%2Fassistant/2026/12/03/x.json', {authorization: {value: 'Bearer s3cret:pw'}}),
   r => r.statusCode === 403],
  ['a /./ segment is 403', req('/curated/./a.parquet', {authorization: {value: 'Bearer s3cret:pw'}}), r => r.statusCode === 403],
  ['a path ending in /.. is 403', req('/curated/..', {authorization: {value: 'Bearer s3cret:pw'}}), r => r.statusCode === 403],
  ['a path ending in /. is 403', req('/curated/.', {authorization: {value: 'Bearer s3cret:pw'}}), r => r.statusCode === 403],
  ['dots inside a name are not a dot segment', req('/curated/a..b.parquet', {authorization: {value: 'Bearer s3cret:pw'}}),
   r => r.uri === '/curated/a..b.parquet'],
  ['a name that starts with dots is not a dot segment', req('/curated/..hidden', {authorization: {value: 'Bearer s3cret:pw'}}),
   r => r.uri === '/curated/..hidden'],
];
let failed = [];
for (const [name, ev, check] of cases) { if (!check(handler(ev))) failed.push(name); }
console.log(JSON.stringify(failed));
"""


class AuthFunctionTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js not installed")
    def test_password_rules(self):
        code = resources()["AuthFunction"]["Properties"]["FunctionCode"].replace("${WebPasswordHash}", HASH)
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "auth.js"), "w", encoding="utf-8") as f:
                f.write(code + "\nmodule.exports = handler;\n")
            with open(os.path.join(d, "run.js"), "w", encoding="utf-8") as f:
                f.write(NODE_TESTS)
            out = subprocess.run(["node", "run.js", HASH], cwd=d, capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(out.stdout), [], out.stderr)


FORMAT_TESTS = r"""
const fs = require('fs');
const html = fs.readFileSync(process.argv[2], 'utf8');
const src = html.slice(html.indexOf('// formatValue-begin'), html.indexOf('// formatValue-end'));
const formatValue = new Function(src + '; return formatValue;')();
// An Arrow DecimalBigNum (HUGEINT/DECIMAL), as apache-arrow 17 behaves: String() gives the digits,
// toJSON() gives them wrapped in quote characters (the cause of the quoted suspect_rows bug).
const dec = (s) => ({toString: () => s, toJSON: () => JSON.stringify(s)});
const cases = [
  ['date from epoch ms (Nov 9 bug report)', formatValue(1794268800000, 'Date32<DAY>'), '2026-11-10'],
  ['HUGEINT sum (the escaped-quotes bug report)', formatValue(dec('606'), 'Decimal[38e0]'), '606'],
  ['HUGEINT zero', formatValue(dec('0'), 'Decimal[38e0]'), '0'],
  ['decimal with scale 2', formatValue(dec('-12345'), 'Decimal[18e+2]'), '-123.45'],
  ['small decimal with scale 3', formatValue(dec('5'), 'Decimal[18e+3]'), '0.005'],
  ['BIGINT', formatValue(12345678901234567890n, 'Int64'), '12345678901234567890'],
  ['timestamp in microseconds', formatValue(1794858900000000, 'Timestamp<MICROSECOND>'), '2026-11-16 19:55:00.000'],
  ['timestamp in milliseconds', formatValue(1794858900000, 'Timestamp<MILLISECOND>'), '2026-11-16 19:55:00.000'],
  ['list of structs', formatValue({toJSON: () => [{price: 0.4, size: 10}]}, 'List<Struct<price, size>>'), '[{"price":0.4,"size":10}]'],
  ['null', formatValue(null, 'Int32'), ''],
  ['plain number and string', formatValue(0.72, 'Float64') + '|' + formatValue('kalshi', 'Utf8'), '0.72|kalshi'],
];
const failed = cases.filter(([, got, want]) => got !== want).map(([n, got, want]) => `${n}: got ${got} want ${want}`);
console.log(JSON.stringify(failed));
"""


class QueryPageTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js not installed")
    def test_value_formatting(self):
        page = os.path.join(ROOT, "infra", "site", "js", "results.js")
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "run.js"), "w", encoding="utf-8") as f:
                f.write(FORMAT_TESTS)
            out = subprocess.run(["node", "run.js", page], cwd=d, capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(out.stdout), [], out.stderr)


class AlarmDesignTest(unittest.TestCase):
    """Stopped-metric alarms must fill missing periods with 0 (see the 2026-11-16 alarm test in TASKS.md)."""

    def check(self, name, period, evaluations):
        props = resources()[name]["Properties"]
        self.assertNotIn("MetricName", props, "use metric math, not a plain metric")
        expr = [m for m in props["Metrics"] if m.get("ReturnData")]
        self.assertEqual(len(expr), 1)
        self.assertEqual(expr[0]["Expression"].replace(" ", ""), "FILL(m1,0)")
        stat = next(m for m in props["Metrics"] if m["Id"] == "m1")["MetricStat"]
        self.assertEqual(stat["Period"], period)
        self.assertEqual((props["EvaluationPeriods"], props["DatapointsToAlarm"]), (evaluations, evaluations))
        self.assertEqual(props["ComparisonOperator"], "LessThanThreshold")

    def test_recorder_down_fires_after_10_empty_minutes(self):
        self.check("RecorderDownAlarm", 60, 10)

    def test_nightly_missing_fires_after_26_empty_hours(self):
        self.check("NightlyJobAlarm", 3600, 26)


GUARD = os.path.join(ROOT, "infra", "changeset_guard.py")


def load_guard():
    """infra/changeset_guard.py is a script run by deploy.sh, loaded here by path."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("changeset_guard", GUARD)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def change(logical, action="Modify", replacement="False"):
    return {"Type": "Resource", "ResourceChange": {"LogicalResourceId": logical, "Action": action,
                                                   "Replacement": replacement, "ResourceType": "X"}}


class ChangeSetGuardTest(unittest.TestCase):
    """deploy.sh stops before executing a change set that would touch the recorder or the data bucket
    (docs/RESEARCH_PAGE_DESIGN.md §4.7)."""

    def setUp(self):
        self.guard = load_guard()

    def test_recorder_changes_block(self):
        for logical in ("RecorderInstance", "RecorderLaunchTemplate"):
            self.assertTrue(self.guard.blocked_changes({"Changes": [change(logical)]}), logical)

    def test_conditional_recorder_replacement_blocks(self):
        self.assertTrue(self.guard.blocked_changes({"Changes": [change("RecorderInstance",
                                                                       replacement="Conditional")]}))

    def test_bucket_removal_or_replacement_blocks_but_modify_does_not(self):
        self.assertTrue(self.guard.blocked_changes({"Changes": [change("DataBucket", action="Remove")]}))
        self.assertTrue(self.guard.blocked_changes({"Changes": [change("DataBucket", replacement="Conditional")]}))
        self.assertTrue(self.guard.blocked_changes({"Changes": [change("DataBucket", replacement="True")]}))
        self.assertEqual(self.guard.blocked_changes({"Changes": [change("DataBucket")]}), [])

    def test_a_change_to_the_data_buckets_policy_is_not_a_change_to_the_bucket(self):
        # the policy is its own resource (DataBucketPolicy): modifying it, as the assistant/ deny does, passes
        self.assertEqual(self.guard.blocked_changes({"Changes": [change("DataBucketPolicy")]}), [])
        self.assertEqual(self.guard.blocked_changes({"Changes": [change("DataBucketPolicy", replacement="True")]}), [])
        self.assertEqual(resources()["DataBucketPolicy"]["Type"], "AWS::S3::BucketPolicy")

    def test_other_resources_pass(self):
        self.assertEqual(self.guard.blocked_changes({"Changes": [change("NightlySchedule", action="Add"),
                                                                 change("AlertTopic")]}), [])
        self.assertEqual(self.guard.blocked_changes({"Changes": []}), [])

    def test_first_deploy_allows_only_additions(self):
        self.assertEqual(self.guard.blocked_changes({"Changes": [change("RecorderInstance", action="Add")]},
                                                    first_deploy=True), [])
        self.assertTrue(self.guard.blocked_changes({"Changes": [change("AlertTopic")]}, first_deploy=True))

    def test_cli_exit_codes(self):
        def run(changes):
            return subprocess.run([sys.executable, GUARD], input=json.dumps({"Changes": changes}),
                                  capture_output=True, text=True)
        blocked = run([change("RecorderInstance", replacement="True"), change("AlertTopic")])
        self.assertEqual(blocked.returncode, 1)
        self.assertIn("RecorderInstance", blocked.stdout)
        safe = run([change("NightlySchedule", action="Add")])
        self.assertEqual(safe.returncode, 0)
        self.assertIn("NightlySchedule", safe.stdout)


API_ZIP = os.path.join(ROOT, "infra", "api_zip.py")


class ApiZipTest(unittest.TestCase):
    """infra/api_zip.py makes the functions' zip for deploy.sh. The upload's name is the zip's hash, so the bytes may
    depend only on the files' names and contents."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)

    def api(self, name, files, mtime=1_650_000_000, mode=0o644):
        """A folder holding `files` ({name: text or None for a subfolder}), created in the order given."""
        folder = os.path.join(self.tmp, name)
        os.mkdir(folder)
        for fname, text in files.items():
            path = os.path.join(folder, fname)
            if text is None:
                os.mkdir(path)
            else:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
                os.chmod(path, mode)
                os.utime(path, (mtime, mtime))
        return folder

    def build(self, folder, out="out.zip"):
        out = os.path.join(self.tmp, out)
        p = subprocess.run([sys.executable, API_ZIP, folder, out], capture_output=True, text=True)
        return p, out

    def built(self, folder, out="out.zip"):
        p, out = self.build(folder, out)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        with open(out, "rb") as f:
            return f.read()

    FILES = {"query_api.py": "import common\n", "common.py": "X = 1\n", "assistant_worker.py": "import common\n"}

    def test_the_bytes_do_not_depend_on_file_order_times_or_modes(self):
        a = self.built(self.api("a", self.FILES, mtime=1_600_000_000, mode=0o600), "a.zip")
        b = self.built(self.api("b", dict(reversed(self.FILES.items())), mtime=1_700_000_000, mode=0o755), "b.zip")
        self.assertEqual(a, b)

    def test_the_bytes_change_with_a_file_name_or_content(self):
        base = self.built(self.api("a", self.FILES), "a.zip")
        self.assertNotEqual(base, self.built(self.api("b", {**self.FILES, "common.py": "X = 2\n"}), "b.zip"))
        self.assertNotEqual(base, self.built(self.api("c", {**self.FILES, "extra.py": "Y = 1\n"}), "c.zip"))

    def test_entries_are_the_python_files_at_the_root_with_a_fixed_time_and_mode(self):
        folder = self.api("a", {**self.FILES, "notes.txt": "x", ".hidden.py": "x", "__pycache__": None, "dir.py": None},
                          mtime=1_600_000_000, mode=0o600)
        with open(os.path.join(folder, "__pycache__", "common.cpython-312.pyc"), "wb") as f:
            f.write(b"\0")
        with zipfile.ZipFile(io.BytesIO(self.built(folder))) as z:
            infos = z.infolist()
            self.assertEqual([i.filename for i in infos], sorted(self.FILES))
            for i in infos:
                self.assertEqual(i.date_time, (2020, 1, 1, 0, 0, 0), i.filename)
                self.assertEqual((i.external_attr >> 16) & 0o777, 0o644, i.filename)
                self.assertEqual(i.compress_type, zipfile.ZIP_DEFLATED, i.filename)
                self.assertEqual(z.read(i), self.FILES[i.filename].encode(), i.filename)
            self.assertIsNone(z.testzip())

    def test_no_python_files_or_no_folder_fails_and_leaves_no_zip(self):
        for name, files in (("empty", {}), ("other", {"notes.txt": "x", "__pycache__": None})):
            p, out = self.build(self.api(name, files), name + ".zip")
            self.assertNotEqual(p.returncode, 0, name)
            self.assertFalse(os.path.exists(out), name)
        p, out = self.build(os.path.join(self.tmp, "missing"))
        self.assertNotEqual(p.returncode, 0)
        self.assertFalse(os.path.exists(out))


FAKE_AWS = r'''#!/usr/bin/env python3
"""A stand-in for the AWS CLI: answers from the scenario in $FAKE_AWS_SCENARIO and logs each call to $FAKE_AWS_LOG
(one shell-quoted line per call; a line starting "# " is a note about the call before it)."""
import base64, json, os, shlex, sys
args = sys.argv[1:]
sc = json.loads(os.environ["FAKE_AWS_SCENARIO"])
with open(os.environ["FAKE_AWS_LOG"], "a") as f:
    f.write(shlex.join(args) + "\n")
def note(**what):
    with open(os.environ["FAKE_AWS_LOG"], "a") as f:
        f.write("# " + json.dumps(what) + "\n")
def arg(name):
    return args[args.index(name) + 1] if name in args else ""
svc, op = args[0], args[1]
if (svc, op) == ("ssm", "describe-parameters"):
    print(arg("--parameter-filters").split("Values=")[1])
elif (svc, op) == ("ssm", "get-parameter"):
    if arg("--name").endswith("recorder-ami") and not sc.get("ami_param"):
        sys.exit(254)
    print("pw")
elif (svc, op) == ("ssm", "put-parameter"):
    pass
elif (svc, op) == ("cloudformation", "describe-stacks"):
    stack = sc["stack"]
    with open(os.environ["FAKE_AWS_LOG"]) as f:
        created = "execute-change-set" in f.read()
    if stack == "missing" and not created:
        sys.stderr.write("An error occurred (ValidationError): Stack with id s does not exist\n"); sys.exit(254)
    if stack == "error":
        sys.stderr.write("An error occurred (Throttling): Rate exceeded\n"); sys.exit(255)
    q = arg("--query")
    if "StackStatus" in q:
        print(stack)
    elif "RecorderInstanceId" in q:
        print("i-0abc")
    else:
        print(sc.get("bucket", "x") if "DataBucketName" in q else "x")
elif (svc, op) == ("ec2", "describe-instances"):
    print("ami-0abc")
elif (svc, op) == ("cloudformation", "deploy"):
    with open(arg("--template-file"), "rb") as f:
        note(deployed_template=base64.b64encode(f.read()).decode())     # the bytes CloudFormation would be sent
    if sc.get("changes") is None:
        print("\nNo changes to deploy. Stack s is up to date")
    else:
        print("\nWaiting for changeset to be created..\nChangeset created successfully. Run the following command to "
              "review changes:\naws cloudformation describe-change-set --change-set-name "
              "arn:aws:cloudformation:us-east-2:000000000000:changeSet/deploy-1/abc\n")
elif (svc, op) == ("cloudformation", "describe-change-set"):
    changes = [{"Type": "Resource", "ResourceChange": c} for c in sc["changes"]]
    print(len(changes) if "length" in arg("--query") else json.dumps({"Status": "CREATE_COMPLETE", "Changes": changes}))
elif (svc, op) == ("s3", "sync"):
    source = args[[a.startswith("s3://") for a in args].index(True) - 1]
    note(synced=sorted(os.listdir(source)) if os.path.isdir(source) else None)
elif (svc, op) == ("s3", "ls"):
    if sc.get("s3_ls_error"):
        sys.stderr.write("An error occurred (AccessDenied) when calling the ListObjectsV2 operation: Access Denied\n")
        sys.exit(255)
    if not sc.get("s3_ls"):
        sys.exit(1)                 # the real command: nothing under the prefix is exit status 1 and no output
    print("\n".join(sc["s3_ls"]))
elif (svc, op) == ("s3", "cp") and args[-1] == "-":
    key = [a for a in args if a.startswith("s3://")][0].split("/", 3)[3]
    sys.stdout.write(json.dumps(sc["records"][key]))
elif (svc, op) == ("s3", "cp") and args[-1].startswith("s3://") and "/code/lambda/" in args[-1]:
    if sc.get("upload_fails"):
        sys.stderr.write("An error occurred (AccessDenied) when calling the PutObject operation: Access Denied\n")
        sys.exit(1)
    with open(args[-2], "rb") as f:
        note(uploaded={"source": args[-2], "to": args[-1], "bytes": base64.b64encode(f.read()).decode()})
'''


class FakeAwsMixin:
    """Runs one of the infra/ scripts with a fake `aws` (and a `git` that is only logged, and fails) first in the PATH;
    calls_of(log) turns the log into one argument list per call."""

    def run_script(self, script, args=(), scenario=None, bundler_fails=False, **env):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        shims = {"aws": FAKE_AWS.replace("/usr/bin/env python3", sys.executable, 1),
                 "git": '#!/bin/sh\necho "git $*" >> "$FAKE_AWS_LOG"\nexit 1\n'}
        if bundler_fails:
            shims["python3"] = '#!/bin/sh\necho "the bundler failed" >&2\nexit 1\n'
        for name, body in shims.items():
            with open(os.path.join(tmp, name), "w") as f:
                f.write(body)
            os.chmod(os.path.join(tmp, name), 0o755)
        log = os.path.join(tmp, "calls.log")
        open(log, "w").close()
        full_env = {**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}", "FAKE_AWS_LOG": log,
                    "FAKE_AWS_SCENARIO": json.dumps({"stack": "UPDATE_COMPLETE", **(scenario or {})}), **env}
        p = subprocess.run(["bash", os.path.join(ROOT, "infra", script), *args], env=full_env, capture_output=True,
                           text=True, timeout=60)
        with open(log) as f:
            calls = f.read()
        return p, calls

    @staticmethod
    def calls_of(log):
        return [shlex.split(line) for line in log.splitlines() if line and not line.startswith("# ")]

    @staticmethod
    def notes_of(log):
        return [json.loads(line[2:]) for line in log.splitlines() if line.startswith("# ")]


class DeployScriptTest(FakeAwsMixin, unittest.TestCase):
    """infra/deploy.sh against a fake AWS CLI: which calls it makes in each situation (no real AWS)."""

    def run_deploy(self, stack, changes=None, ami_param=True, upload_fails=False, **env):
        return self.run_script("deploy.sh", scenario={"stack": stack, "changes": changes, "ami_param": ami_param,
                                                      "upload_fails": upload_fails},
                               ALERT_EMAILS="a@example.invalid", **env)

    REC = {"LogicalResourceId": "RecorderInstance", "Action": "Modify", "Replacement": "Conditional",
           "ResourceType": "AWS::EC2::Instance"}
    SAFE = {"LogicalResourceId": "NightlySchedule", "Action": "Add", "ResourceType": "AWS::Scheduler::Schedule"}

    def test_no_changes_exits_cleanly(self):
        p, calls = self.run_deploy("UPDATE_COMPLETE")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn("describe-change-set", calls)
        self.assertNotIn("execute-change-set", calls)
        self.assertIn("AmiId=/prediction-market-arb/recorder-ami", calls)

    def test_recorder_change_is_blocked(self):
        p, calls = self.run_deploy("UPDATE_COMPLETE", changes=[self.REC])
        self.assertEqual(p.returncode, 1)
        self.assertIn("Stopped", p.stdout)
        self.assertIn("delete-change-set", calls)
        self.assertNotIn("execute-change-set", calls)

    def test_override_executes(self):
        p, calls = self.run_deploy("UPDATE_COMPLETE", changes=[self.REC], ALLOW_RECORDER_CHANGE="1")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("execute-change-set", calls)

    def test_plan_only_executes_nothing(self):
        p, calls = self.run_deploy("UPDATE_COMPLETE", changes=[self.SAFE], PLAN_ONLY="1")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("delete-change-set", calls)
        self.assertNotIn("execute-change-set", calls)
        self.assertNotIn("s3 sync", calls)              # the pages are not uploaded...
        self.assertEqual([destination(c)[:len("s3://x/code/lambda/")] for c in self.calls_of(calls)
                          if c[:2] == ["s3", "cp"]], ["s3://x/code/lambda/"])   # ...only the functions' zip is

    def test_failed_stack_check_stops_before_anything(self):
        """A throttled or failed describe-stacks must not be read as a first deploy (no pin, no guard)."""
        p, calls = self.run_deploy("error", changes=[self.REC])
        self.assertNotEqual(p.returncode, 0)
        self.assertNotIn("cloudformation deploy", calls)
        self.assertNotIn("execute-change-set", calls)

    def test_template_goes_through_the_data_bucket(self):
        """The template is over CloudFormation's 51,200-byte limit for templates sent inline (2026-11-30)."""
        _, calls = self.run_deploy("UPDATE_COMPLETE", changes=[self.SAFE], PLAN_ONLY="1")
        self.assertIn("--s3-bucket x --s3-prefix deploy", calls)       # the fake returns "x" for DataBucketName

    def test_first_deploy_needs_a_deploy_bucket(self):
        p, calls = self.run_deploy("missing", changes=[self.SAFE])
        self.assertEqual(p.returncode, 1)
        self.assertIn("DEPLOY_BUCKET", p.stdout)
        self.assertNotIn("cloudformation deploy", calls)

    def test_first_deploy_allows_only_additions(self):
        p, calls = self.run_deploy("missing", changes=[dict(self.SAFE, LogicalResourceId="RecorderInstance")],
                                   DEPLOY_BUCKET="staging")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("execute-change-set", calls)
        self.assertNotIn("AmiId=", calls)
        p, calls = self.run_deploy("missing", changes=[self.REC], DEPLOY_BUCKET="staging")   # a Modify: wrong
        self.assertEqual(p.returncode, 1)
        self.assertNotIn("execute-change-set", calls)

    def test_stack_left_in_review_counts_as_first_deploy(self):
        p, calls = self.run_deploy("REVIEW_IN_PROGRESS", changes=[self.SAFE], DEPLOY_BUCKET="staging")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn("ec2 describe-instances", calls)
        self.assertIn("execute-change-set", calls)

    def test_schedules_state_passed_only_when_set(self):
        safe = [self.SAFE]
        _, calls = self.run_deploy("UPDATE_COMPLETE", changes=safe, PLAN_ONLY="1")
        self.assertNotIn("SchedulesState=", calls)
        _, calls = self.run_deploy("UPDATE_COMPLETE", changes=safe, PLAN_ONLY="1", SCHEDULES_STATE="ENABLED")
        self.assertIn("SchedulesState=ENABLED", calls)

    # ---- the functions' code is uploaded as a zip, the template is sent as written, the parameters follow the script

    def first_call(self, calls, service, operation):
        return next(c for c in self.calls_of(calls) if c[:2] == [service, operation])

    def zip_uploads(self, calls):
        """What the fake saw uploaded under code/lambda/: [{"source", "to", "bytes" (base64)}]."""
        return [n["uploaded"] for n in self.notes_of(calls) if "uploaded" in n]

    def overrides(self, calls):
        deploy = self.first_call(calls, "cloudformation", "deploy")
        return deploy[deploy.index("--parameter-overrides") + 1:]

    def test_there_is_no_cloudformation_package_call(self):
        """`aws cloudformation package` re-serializes the template (every !GetAtt X.Y becomes Fn::GetAtt: [X, Y]), which
        CloudFormation reads as a change to each resource holding one, the recorder's launch template among them: the
        recorder machine would be replaced (2026-12-04). deploy.sh must not run it."""
        for stack, extra in (("UPDATE_COMPLETE", {}), ("missing", {"DEPLOY_BUCKET": "staging"})):
            _, calls = self.run_deploy(stack, changes=[self.SAFE], PLAN_ONLY="1", **extra)
            self.assertNotIn("cloudformation package", calls)
            self.assertNotIn("packaged", calls)

    def test_cloudformation_receives_the_template_exactly_as_written(self):
        """The regression test for the recorder-replacement bug above: the template `cloudformation deploy` is given has
        the very bytes of infra/stack.yaml (the code's location arrives as parameters), so !GetAtt stays !GetAtt and the
        change set shows only the intended changes."""
        _, calls = self.run_deploy("UPDATE_COMPLETE", changes=[self.SAFE], PLAN_ONLY="1")
        (sent,) = [base64.b64decode(n["deployed_template"]) for n in self.notes_of(calls) if "deployed_template" in n]
        with open(TEMPLATE, "rb") as f:
            self.assertEqual(sent, f.read())
        self.assertIn(b"!GetAtt", sent)
        deploy = self.first_call(calls, "cloudformation", "deploy")
        self.assertEqual((option(deploy, "--s3-bucket"), option(deploy, "--s3-prefix")), ("x", "deploy"))   # staged

    def test_the_zip_is_uploaded_to_the_data_bucket_before_the_deploy_and_its_key_is_passed(self):
        _, calls = self.run_deploy("UPDATE_COMPLETE", changes=[self.SAFE], PLAN_ONLY="1")
        (upload,) = self.zip_uploads(calls)
        key = re.fullmatch(r"s3://x/(code/lambda/[0-9a-f]{64}\.zip)", upload["to"])   # the fake returns "x" for the bucket
        self.assertTrue(key, upload["to"])
        key = key.group(1)
        self.assertEqual(key, f"code/lambda/{hashlib.sha256(base64.b64decode(upload['bytes'])).hexdigest()}.zip")
        order = self.calls_of(calls)
        cp = self.first_call(calls, "s3", "cp")
        self.assertEqual(destination(cp), upload["to"])
        self.assertLess(order.index(cp), order.index(self.first_call(calls, "cloudformation", "deploy")))
        overrides = self.overrides(calls)
        self.assertIn("ApiCodeBucket=x", overrides)
        self.assertIn(f"ApiCodeKey={key}", overrides)
        self.assertEqual(len([o for o in overrides if o.startswith("ApiCode")]), 2)
        self.assertFalse(os.path.exists(upload["source"]))                       # the temporary zip is removed afterwards

    def test_a_first_deploy_uploads_the_zip_to_the_staging_bucket(self):
        _, calls = self.run_deploy("missing", changes=[self.SAFE], PLAN_ONLY="1", DEPLOY_BUCKET="staging")
        (upload,) = self.zip_uploads(calls)
        key = re.fullmatch(r"s3://staging/(code/lambda/[0-9a-f]{64}\.zip)", upload["to"]).group(1)
        overrides = self.overrides(calls)
        self.assertIn("ApiCodeBucket=staging", overrides)
        self.assertIn(f"ApiCodeKey={key}", overrides)

    def test_the_zip_holds_the_api_python_files_at_its_root(self):
        """Only the *.py files of infra/api/ (a __pycache__ or an editor's backup file would change the key for nothing)."""
        _, calls = self.run_deploy("UPDATE_COMPLETE", changes=[self.SAFE], PLAN_ONLY="1")
        (upload,) = self.zip_uploads(calls)
        api = os.path.join(ROOT, "infra", "api")
        wanted = sorted(n for n in os.listdir(api) if n.endswith(".py"))
        self.assertTrue({"query_api.py", "assistant_worker.py", "common.py"} <= set(wanted))
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(upload["bytes"]))) as z:
            self.assertEqual(z.namelist(), wanted)                               # at the root, sorted
            for name in wanted:
                with open(os.path.join(api, name), "rb") as f:
                    self.assertEqual(z.read(name), f.read(), name)

    def test_the_key_depends_only_on_the_code(self):
        """The functions' version changes with the key: an unchanged deploy must end at "No changes to deploy", whatever
        the source files' modification times (a git checkout changes them)."""
        api = os.path.join(ROOT, "infra", "api")
        sources = [os.path.join(api, n) for n in os.listdir(api) if n.endswith(".py")]
        saved = {p: os.stat(p) for p in sources}

        def restore():
            for p, st in saved.items():
                os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.addCleanup(restore)
        keys = []
        for mtime in (1_600_000_000, 1_700_000_000):
            for p in sources:
                os.utime(p, (mtime, mtime))
            _, calls = self.run_deploy("UPDATE_COMPLETE", changes=[self.SAFE], PLAN_ONLY="1")
            (upload,) = self.zip_uploads(calls)
            keys.append(upload["to"])
        self.assertEqual(keys[0], keys[1])

    def test_a_failed_zip_deploys_nothing(self):
        p, calls = self.run_deploy("UPDATE_COMPLETE", changes=[self.SAFE], bundler_fails=True)   # python3 fails
        self.assertNotEqual(p.returncode, 0)
        self.assertNotIn("s3 cp", calls)
        self.assertNotIn("cloudformation deploy", calls)
        self.assertNotIn("execute-change-set", calls)

    def test_a_failed_upload_deploys_nothing(self):
        p, calls = self.run_deploy("UPDATE_COMPLETE", changes=[self.SAFE], upload_fails=True)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("s3 cp", calls)                       # it was tried
        self.assertNotIn("cloudformation deploy", calls)
        self.assertNotIn("change-set", calls)
        self.assertNotIn("s3 sync", calls)

    def test_the_budget_follows_the_script_and_the_assistant_parameters_only_when_set(self):
        """`cloudformation deploy` keeps a stored parameter unless it is passed: the new budget needs passing."""
        default = template()["Parameters"]["BudgetAmount"]["Default"]
        deploy = self.first_call(self.run_deploy("UPDATE_COMPLETE", changes=[self.SAFE], PLAN_ONLY="1")[1],
                                 "cloudformation", "deploy")
        overrides = deploy[deploy.index("--parameter-overrides") + 1:]
        self.assertIn(f"BudgetAmount={default}", overrides)
        self.assertFalse([o for o in overrides if o.startswith("Assistant")])
        deploy = self.first_call(self.run_deploy("UPDATE_COMPLETE", changes=[self.SAFE], PLAN_ONLY="1",
                                                 BUDGET_AMOUNT="90", ASSISTANT_CAP_USD="30",
                                                 ASSISTANT_MODEL="sonnet-5-5")[1], "cloudformation", "deploy")
        overrides = deploy[deploy.index("--parameter-overrides") + 1:]
        self.assertTrue({"BudgetAmount=90", "AssistantCapUsd=30", "AssistantModel=sonnet-5-5"} <= set(overrides))

    def test_the_pages_and_the_site_folders_go_up_after_a_deploy_through_update_sh_site(self):
        p, calls = self.run_deploy("UPDATE_COMPLETE", changes=[self.SAFE])
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        uploads = [c for c in self.calls_of(calls) if c[0] == "s3" and "/code/lambda/" not in destination(c)]   # not the zip
        self.assertEqual(sorted(destination(c) for c in uploads if c[1] == "cp"), ["s3://x/index.html", "s3://x/login.html"])
        self.assertEqual({destination(c) for c in uploads if c[1] == "sync"}, {"s3://x/js/", "s3://x/library/", "s3://x/vendor/"})
        self.assertTrue(all(destination(c) != "s3://x/" for c in uploads))
        order = [c for c in self.calls_of(calls) if c[:2] == ["cloudformation", "execute-change-set"] or c in uploads]
        self.assertEqual(order[0][1], "execute-change-set")         # the stack first, then the pages


def _sub_text(value):
    """The template text of a !Sub (CfnLoader keeps it as a plain string; the list form's first item)."""
    return value[0] if isinstance(value, list) else value


def _glue_type(t):
    import pyarrow as pa
    if pa.types.is_string(t):
        return "string"
    if pa.types.is_int64(t):
        return "bigint"
    if pa.types.is_floating(t):
        return "double"
    if pa.types.is_boolean(t):
        return "boolean"
    if pa.types.is_list(t):
        fields = ",".join(f"{f.name}:{_glue_type(f.type)}" for f in t.value_type)
        return f"array<struct<{fields}>>"
    raise ValueError(t)


class JobStackTest(unittest.TestCase):
    """The job machines' stack resources (docs/RESEARCH_PAGE_DESIGN.md §4.4, §4.7, §4.8)."""

    def setUp(self):
        self.res = resources()

    def test_job_templates_terminate_on_shutdown(self):
        for name, size in (("NightlyLaunchTemplate", "NightlyInstanceType"), ("RefreshLaunchTemplate",
                                                                             "RefreshInstanceType")):
            data = self.res[name]["Properties"]["LaunchTemplateData"]
            self.assertEqual(data["InstanceInitiatedShutdownBehavior"], "terminate", name)
            self.assertEqual(data["InstanceType"], size, name)
            self.assertEqual(data["MetadataOptions"]["InstanceMetadataTags"], "enabled", name)
            self.assertEqual(data["MetadataOptions"]["HttpTokens"], "required", name)
            self.assertEqual(data["ImageId"], "JobsAmiId", name)

    def test_user_data_sets_backstop_before_anything(self):
        for name in ("NightlyLaunchTemplate", "RefreshLaunchTemplate"):
            script = _sub_text(self.res[name]["Properties"]["LaunchTemplateData"]["UserData"]["Fn::Base64"])
            commands = [line.strip() for line in script.splitlines() if line.strip() and not line.strip().startswith("#")]
            self.assertEqual(commands[0], "shutdown -h +480", name)
            self.assertTrue(commands[1].startswith("trap ") and commands[1].endswith("EXIT"), name)
            self.assertIn("shutdown -h now", commands[1])
            self.assertIn("cloud-init-output.log", commands[1])           # the start-up log reaches S3 even on failure
            self.assertIn("/prediction-market-arb/deployed-commit", script)
            self.assertIn("bash /opt/pma/app/infra/jobs/boot.sh", script)

    def test_schedules(self):
        for name, cron, job in (("NightlySchedule", "cron(30 0 * * ? *)", "nightly"),
                                ("RefreshSchedule", "cron(15 3,6,9,12,15,18,21 * * ? *)", "refresh")):
            p = self.res[name]["Properties"]
            self.assertEqual((p["ScheduleExpression"], p["ScheduleExpressionTimezone"], p["State"]),
                             (cron, "UTC", "SchedulesState"), name)
            self.assertEqual(p["Target"]["Arn"], "arn:aws:scheduler:::aws-sdk:ec2:runInstances")
            body = json.loads(_sub_text(p["Target"]["Input"]))
            self.assertEqual(body["TagSpecifications"][0]["Tags"], [{"Key": "pma-job", "Value": job}], name)
            self.assertEqual((body["MinCount"], body["MaxCount"]), (1, 1))

    def test_alarms(self):
        results = self.res["ResultsMissingAlarm"]["Properties"]
        self.assertEqual(results["Metrics"][0]["MetricStat"]["Metric"]["MetricName"], "ResultsOK")
        self.assertEqual((results["EvaluationPeriods"], results["TreatMissingData"]), (26, "breaching"))
        peak = self.res["JobsPeakMemoryAlarm"]["Properties"]
        self.assertEqual((peak["MetricName"], peak["Threshold"], peak["ComparisonOperator"]),
                         ("JobsPeakMemoryPct", 50, "GreaterThanThreshold"))

    def test_glue_columns_match_python_schemas(self):
        sys.path.insert(0, ROOT)
        from analysis import episodes, maker_baseline, maker_live, research
        from recorder.compact import BOOKS_SCHEMA, TRADES_SCHEMA
        tables = {"BooksTable": BOOKS_SCHEMA, "TradesTable": TRADES_SCHEMA,
                  "PairQuotesTable": research.SCHEMAS["pair_quotes"], "PairsTable": research.SCHEMAS["pairs"],
                  "DailyQualityTable": research.SCHEMAS["daily_quality"], "EpisodesTable": episodes.EPISODES_SCHEMA,
                  "MakerFillsBaselineTable": maker_baseline.SCHEMA, "MakerFillsLiveTable": maker_live.SCHEMA}
        for name, schema in tables.items():
            cols = self.res[name]["Properties"]["TableInput"]["StorageDescriptor"]["Columns"]
            self.assertEqual([(c["Name"], c["Type"]) for c in cols], [(f.name, _glue_type(f.type)) for f in schema],
                             name)
        for name, table in (("PairQuotesTable", "pair_quotes"), ("EpisodesTable", "episodes"),
                            ("MakerFillsLiveTable", "maker_fills_live")):
            params = self.res[name]["Properties"]["TableInput"]["Parameters"]
            self.assertIn(f"/curated/results/{table}/date=", params["storage.location.template"])
            self.assertEqual(params["projection.date.range"], "2026-11-16,NOW")


def _list(x):
    return x if isinstance(x, list) else [x]


def allowed(role):
    """{(action, resource)} allowed by a role's inline policies (the resource as the template writes it)."""
    pairs = set()
    for policy in resources()[role]["Properties"]["Policies"]:
        for st in policy["PolicyDocument"]["Statement"]:
            if st["Effect"] == "Allow":
                pairs |= {(a, r) for a in _list(st["Action"]) for r in _list(st["Resource"])}
    return pairs


def env_reads(path, *extra):
    """The environment variables a module of infra/api reads (os.environ["NAME"]), plus the `extra` patterns."""
    with open(os.path.join(ROOT, "infra", "api", path), encoding="utf-8") as f:
        source = f.read()
    return set(re.findall(r'os\.environ\["(\w+)"\]', source)) | {n for p in extra for n in re.findall(p, source)}


ASSISTANT_RESOURCES = {
    "AssistantSpendTable": "AWS::DynamoDB::Table",
    "AssistantOpusProfile": "AWS::Bedrock::ApplicationInferenceProfile",
    "AssistantSonnetProfile": "AWS::Bedrock::ApplicationInferenceProfile",
    "AssistantWorkerRole": "AWS::IAM::Role",
    "AssistantWorker": "AWS::Lambda::Function",
    "AssistantWorkerLogs": "AWS::Logs::LogGroup",
    "AssistantWorkerInvokeConfig": "AWS::Lambda::EventInvokeConfig",
}


class AssistantStackTest(unittest.TestCase):
    """The assistant's resources in infra/stack.yaml (docs/RESEARCH_PAGE_DESIGN.md §6)."""

    def setUp(self):
        self.template = template()
        self.res = self.template["Resources"]

    def test_parameters(self):
        params = self.template["Parameters"]
        self.assertEqual(params["BudgetAmount"]["Default"], 70)
        self.assertEqual((params["AssistantCapUsd"]["Type"], params["AssistantCapUsd"]["Default"]), ("Number", 50))
        self.assertEqual((params["AssistantModel"]["Default"], params["AssistantModel"]["AllowedValues"]),
                         ("opus-5-5", ["opus-5-5", "sonnet-5-5"]))

    def test_the_api_path_accepts_posts_and_caches_only_reads(self):
        config = self.res["Distribution"]["Properties"]["DistributionConfig"]
        (api,) = [b for b in config["CacheBehaviors"] if b["PathPattern"] == "/api/*"]
        self.assertEqual(api["AllowedMethods"], ["GET", "HEAD", "OPTIONS", "PUT", "POST", "PATCH", "DELETE"])
        self.assertEqual(api["CachedMethods"], ["GET", "HEAD"])
        self.assertEqual(config["DefaultCacheBehavior"]["AllowedMethods"], ["GET", "HEAD", "OPTIONS"])  # the data
        self.assertTrue(api["FunctionAssociations"])                               # the password is still checked

    def test_the_code_location_parameters_have_no_defaults(self):
        """deploy.sh uploads the zip and passes where it is; a default would let a deploy start without it."""
        params = self.template["Parameters"]
        for name in ("ApiCodeBucket", "ApiCodeKey"):
            self.assertEqual(params[name]["Type"], "String", name)
            self.assertNotIn("Default", params[name], name)
            self.assertTrue(params[name]["Description"].strip(), name)

    def test_both_functions_ship_from_the_zip_deploy_sh_uploads(self):
        for name, handler, size, timeout in (("QueryFunction", "query_api.handler", 256, 15),
                                             ("AssistantWorker", "assistant_worker.handler", 512, 300)):
            p = self.res[name]["Properties"]
            self.assertEqual(p["Code"], {"S3Bucket": "ApiCodeBucket", "S3Key": "ApiCodeKey"}, name)
            self.assertEqual((p["Runtime"], p["Architectures"], p["Handler"]), ("python3.12", ["arm64"], handler), name)
            self.assertEqual((p["MemorySize"], p["Timeout"]), (size, timeout), name)
            self.assertTrue(os.path.isfile(os.path.join(ROOT, "infra", "api", handler.split(".")[0] + ".py")), name)
        with open(TEMPLATE, encoding="utf-8") as f:
            text = f.read()
        self.assertEqual(text.count("S3Bucket: !Ref ApiCodeBucket"), 2)         # each a !Ref, not a copy of the name
        self.assertEqual(text.count("S3Key: !Ref ApiCodeKey"), 2)

    def test_the_environments_hold_every_variable_the_code_reads(self):
        query = self.res["QueryFunction"]["Properties"]["Environment"]["Variables"]
        worker = self.res["AssistantWorker"]["Properties"]["Environment"]["Variables"]
        self.assertEqual(query, {"WORKGROUP": "AthenaWorkGroup", "DATABASE": "prediction_market_arb", "MAX_RUNNING": "2",
                                 "BUCKET": "DataBucket", "SPEND_TABLE": "AssistantSpendTable",
                                 "WORKER_FUNCTION": "AssistantWorker", "CAP_USD": "AssistantCapUsd",
                                 "MODEL": "AssistantModel"})
        self.assertEqual(worker, {"BUCKET": "DataBucket", "SPEND_TABLE": "AssistantSpendTable",
                                  "MODEL": "AssistantModel", "CAP_USD": "AssistantCapUsd",
                                  "OPUS_PROFILE_ARN": "AssistantOpusProfile.InferenceProfileArn",
                                  "SONNET_PROFILE_ARN": "AssistantSonnetProfile.InferenceProfileArn"})
        self.assertLessEqual(env_reads("query_api.py"), set(query))
        self.assertLessEqual(env_reads("assistant_worker.py", r'"(\w+_PROFILE_ARN)"'), set(worker))

    def test_the_spend_table(self):
        p = self.res["AssistantSpendTable"]["Properties"]
        self.assertEqual(p["BillingMode"], "PAY_PER_REQUEST")
        self.assertEqual(p["KeySchema"], [{"AttributeName": "pk", "KeyType": "HASH"}])
        self.assertEqual(p["AttributeDefinitions"], [{"AttributeName": "pk", "AttributeType": "S"}])
        self.assertEqual(p["TimeToLiveSpecification"], {"AttributeName": "ttl", "Enabled": True})

    def test_the_application_inference_profiles_copy_the_global_profiles(self):
        for name, model in (("AssistantOpusProfile", "opus-5-5"), ("AssistantSonnetProfile", "sonnet-5-5")):
            copy = self.res[name]["Properties"]["ModelSource"]["CopyFrom"]
            self.assertEqual(copy, "arn:${AWS::Partition}:bedrock:${AWS::Region}:${AWS::AccountId}:"
                                   f"inference-profile/global.anthropic.claude-{model}", name)

    def test_the_worker_may_invoke_only_the_two_profiles_and_the_models_behind_them(self):
        allow = allowed("AssistantWorkerRole")
        bedrock = {(a, r) for a, r in allow if a.startswith("bedrock:")}
        self.assertEqual({a for a, _ in bedrock}, {"bedrock:InvokeModel"})
        self.assertEqual({r for _, r in bedrock}, {
            "AssistantOpusProfile.InferenceProfileArn", "AssistantSonnetProfile.InferenceProfileArn",
            "arn:${AWS::Partition}:bedrock:${AWS::Region}:${AWS::AccountId}:inference-profile/"
            "global.anthropic.claude-opus-5-5",
            "arn:${AWS::Partition}:bedrock:${AWS::Region}:${AWS::AccountId}:inference-profile/"
            "global.anthropic.claude-sonnet-5-5",
            "arn:${AWS::Partition}:bedrock:*::foundation-model/anthropic.claude-opus-5-5",
            "arn:${AWS::Partition}:bedrock:*::foundation-model/anthropic.claude-sonnet-5-5"})
        self.assertNotIn("*", {r for _, r in allow})

    def test_the_worker_reads_the_library_and_writes_the_records_and_the_spend(self):
        allow = allowed("AssistantWorkerRole")
        # ListBucket (key names only): a retry_of record that does not exist is "no such key", which Job.retry
        # tolerates, and not "access denied", which would fail the question
        self.assertEqual({(a, r) for a, r in allow if a.startswith("s3:")}, {
            ("s3:GetObject", "${DataBucket.Arn}/library/*"), ("s3:ListBucket", "DataBucket.Arn"),
            ("s3:GetObject", "${DataBucket.Arn}/assistant/*"), ("s3:PutObject", "${DataBucket.Arn}/assistant/*")})
        self.assertEqual({(a, r) for a, r in allow if a.startswith("dynamodb:")},
                         {(f"dynamodb:{a}", "AssistantSpendTable.Arn")
                          for a in ("GetItem", "PutItem", "UpdateItem", "DeleteItem")})
        self.assertEqual({a.split(":")[0] for a, _ in allow}, {"bedrock", "s3", "dynamodb"})  # no Athena, no Lambda

    def test_the_api_function_gets_the_records_the_spend_and_the_worker_but_not_bedrock(self):
        allow = allowed("QueryFunctionRole")
        self.assertLessEqual({("s3:GetObject", "${DataBucket.Arn}/assistant/*"),
                              ("s3:PutObject", "${DataBucket.Arn}/assistant/*"),
                              ("lambda:InvokeFunction", "AssistantWorker.Arn")}, allow)
        self.assertEqual({(a, r) for a, r in allow if a.startswith("dynamodb:")},
                         {(f"dynamodb:{a}", "AssistantSpendTable.Arn")
                          for a in ("GetItem", "PutItem", "UpdateItem", "DeleteItem", "Scan")})   # Scan: the stale-ask sweep
        self.assertIn(("s3:ListBucket", "DataBucket.Arn"), allow)   # a missing record is a 404, not access denied
        self.assertNotIn("s3:DeleteObject", {a for a, _ in allow})
        self.assertEqual({a for a, _ in allow if a.startswith("bedrock:")}, set())
        self.assertEqual({r for a, r in allow if a == "lambda:InvokeFunction"}, {"AssistantWorker.Arn"})

    def test_cloudfront_may_read_the_data_bucket_but_never_the_assistant_records(self):
        statements = {st["Sid"]: st for st in self.res["DataBucketPolicy"]["Properties"]["PolicyDocument"]["Statement"]}
        allow, deny = statements["CloudFrontReadOnly"], statements["CloudFrontNeverReadsAssistantRecords"]
        self.assertEqual((allow["Effect"], allow["Action"], allow["Resource"]), ("Allow", "s3:GetObject",
                                                                                "${DataBucket.Arn}/*"))
        self.assertEqual((deny["Effect"], deny["Principal"], deny["Action"], deny["Resource"]),
                         ("Deny", {"Service": "cloudfront.amazonaws.com"}, "s3:GetObject",
                          "${DataBucket.Arn}/assistant/*"))
        self.assertNotIn("Condition", deny)                   # every distribution, not only this stack's

    def test_the_worker_is_never_retried(self):
        """A retried asynchronous invocation would call Bedrock, and bill, again (assistant_worker's docstring)."""
        p = self.res["AssistantWorkerInvokeConfig"]["Properties"]
        self.assertEqual((p["FunctionName"], p["Qualifier"], p["MaximumRetryAttempts"]), ("AssistantWorker", "$LATEST", 0))

    def test_the_worker_log_group_keeps_14_days(self):
        p = self.res["AssistantWorkerLogs"]["Properties"]
        self.assertEqual((p["LogGroupName"], p["RetentionInDays"]), ("/aws/lambda/${AssistantWorker}", 14))

    def test_the_assistant_resources_are_these_and_every_taggable_one_carries_the_project_tags(self):
        names = {n for n in self.res if n.startswith("Assistant")}
        self.assertEqual(names, set(ASSISTANT_RESOURCES))
        for name, kind in ASSISTANT_RESOURCES.items():
            self.assertEqual(self.res[name]["Type"], kind, name)
            if kind != "AWS::Lambda::EventInvokeConfig":      # the one resource here that cannot be tagged
                tags = {t["Key"]: t["Value"] for t in self.res[name]["Properties"]["Tags"]}
                self.assertEqual({k: tags.get(k) for k in ("Project", "environment", "owner")},
                                 {"Project": "ProjectTag", "environment": "EnvironmentTag", "owner": "OwnerTag"}, name)

    @unittest.skipUnless(importlib.util.find_spec("cfnlint"), "cfn-lint not installed")
    def test_cfn_lint_passes(self):
        out = subprocess.run([sys.executable, "-c", "import sys; from cfnlint.runner import main; sys.exit(main())",
                              TEMPLATE], capture_output=True, text=True)
        self.assertEqual((out.returncode, out.stdout), (0, ""), out.stdout + out.stderr)


class ScriptSyntaxTest(unittest.TestCase):
    def test_the_scripts_parse(self):
        for script in ("deploy.sh", "update.sh", "ops.sh"):
            out = subprocess.run(["bash", "-n", os.path.join(ROOT, "infra", script)], capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, script + out.stderr)


def option(call, flag):
    return call[call.index(flag) + 1]


def options(call, flag):
    return [call[i + 1] for i, a in enumerate(call) if a == flag]


def destination(call):
    return next(a for a in call if a.startswith("s3://"))


TYPED = {"text/html; charset=utf-8": ["*.html"], "text/javascript": ["*.js", "*.mjs"],
         "application/json": ["*.json"], "text/plain; charset=utf-8": ["*.sql"]}
BUCKET = "private-bucket-name"


class UpdateSiteTest(FakeAwsMixin, unittest.TestCase):
    """infra/update.sh site against a fake AWS CLI: what reaches the bucket, and what must not."""

    def run_site(self, **kw):
        return self.run_script("update.sh", ["site"], scenario={"bucket": BUCKET}, **kw)

    def syncs(self, calls):
        return [c for c in self.calls_of(calls) if c[:2] == ["s3", "sync"]]

    def test_the_pages_go_up_with_cp_and_the_folders_with_sync(self):
        p, calls = self.run_site()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        cps = [c for c in self.calls_of(calls) if c[:2] == ["s3", "cp"]]
        self.assertEqual(sorted(destination(c) for c in cps), [f"s3://{BUCKET}/index.html", f"s3://{BUCKET}/login.html"])
        for c in cps:
            self.assertEqual((option(c, "--content-type"), option(c, "--cache-control")),
                             ("text/html; charset=utf-8", "no-cache"))
        self.assertEqual({destination(c) for c in self.syncs(calls)},
                         {f"s3://{BUCKET}/{folder}/" for folder in ("js", "library", "vendor")})

    def test_files_are_deleted_only_under_js_library_and_vendor_never_at_the_root(self):
        p, calls = self.run_site()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        for c in self.calls_of(calls):
            if c[0] == "s3":
                self.assertNotIn(c[1], ("rm", "mv", "rb"), c)
                if "--delete" in c:
                    self.assertEqual(c[1], "sync", c)
                    self.assertRegex(destination(c), rf"^s3://{BUCKET}/(js|library|vendor)/$", c)
        self.assertTrue(self.syncs(calls))

    def test_the_script_text_never_deletes_at_the_bucket_root(self):
        with open(os.path.join(ROOT, "infra", "update.sh"), encoding="utf-8") as f:
            lines = [line for line in f if "--delete" in line and not line.lstrip().startswith("#")]
        self.assertTrue(lines)
        for line in lines:
            self.assertIn('"s3://$BUCKET/$prefix/"', line)       # the destination is a folder, never "s3://$BUCKET"
            self.assertNotRegex(line, r's3://\$BUCKET/?["\s]')

    def test_each_kind_of_file_gets_its_content_type_and_nothing_is_left_unsynced(self):
        _, calls = self.run_site()
        for folder in ("js", "library", "vendor"):
            passes = [c for c in self.syncs(calls) if destination(c) == f"s3://{BUCKET}/{folder}/"]
            typed = {option(c, "--content-type"): c for c in passes if "--content-type" in c}
            self.assertEqual(sorted(typed), sorted(TYPED), folder)
            for content_type, c in typed.items():
                # one pass per type: everything excluded, then the type's files included; deletion is limited to them
                self.assertEqual((options(c, "--exclude"), options(c, "--include")), (["*"], TYPED[content_type]), c)
            (rest,) = [c for c in passes if "--content-type" not in c]       # any other file: type guessed by the CLI
            self.assertEqual((sorted(options(rest, "--exclude")), options(rest, "--include")),
                             (sorted(sum(TYPED.values(), [])), []), folder)
            for c in passes:
                self.assertEqual(option(c, "--cache-control"), "no-cache")
                self.assertIn("--delete", c)

    def test_the_library_index_goes_up_after_the_queries_it_names(self):
        """The .json pass holds library/index.json: it runs after the .sql pass (and every other), so the index never
        names a file that is not there yet."""
        _, calls = self.run_site()
        passes = [c for c in self.syncs(calls) if destination(c) == f"s3://{BUCKET}/library/"]
        kinds = [option(c, "--content-type") if "--content-type" in c else "rest" for c in passes]
        self.assertEqual(kinds[-1], "application/json")
        self.assertLess(kinds.index("text/plain; charset=utf-8"), kinds.index("application/json"))
        self.assertLess(kinds.index("rest"), kinds.index("application/json"))

    def test_the_bundle_is_built_in_a_fresh_folder_and_removed(self):
        _, calls = self.run_site()
        sources = [c[[a.startswith("s3://") for a in c].index(True) - 1] for c in self.syncs(calls)]
        self.assertEqual(len(set(sources)), 3)
        for source in sources:
            self.assertFalse(source.startswith(ROOT), source)
            self.assertFalse(os.path.exists(source), source)           # removed when the script ended
        library = next(n for n in self.notes_of(calls) if n["synced"] and "index.json" in n["synced"])
        self.assertIn("q01_gap_overview.sql", library["synced"])      # the bundle, as site_bundle.py builds it

    def test_it_does_not_touch_the_recorder_or_need_the_recorders_deploy_to_work(self):
        p, calls = self.run_site()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        services = {c[0] for c in self.calls_of(calls)}
        self.assertEqual(services, {"cloudformation", "s3"})
        self.assertEqual([line for line in calls.splitlines() if line.startswith("git ")], [])
        self.assertNotIn("deployed-commit", calls)
        self.assertEqual({c[1] for c in self.calls_of(calls) if c[0] == "cloudformation"}, {"describe-stacks"})

    def test_the_bucket_name_is_not_printed(self):
        p, _ = self.run_site()
        self.assertNotIn(BUCKET, p.stdout + p.stderr)

    def test_a_bundle_that_cannot_be_built_uploads_nothing(self):
        p, calls = self.run_site(bundler_fails=True)
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual([c for c in self.calls_of(calls) if c[0] == "s3"], [])


class OpsAssistantTest(FakeAwsMixin, unittest.TestCase):
    """infra/ops.sh assistant [N]: the latest questions, from the records in the data bucket."""

    KEY = "assistant/2026/12/03/20261203-%032x.json"

    def record(self, n, **over):
        return {"id": f"20261203-{n:032x}", "state": "done", "created": f"2026-12-03T1{n}:00:00Z",
                "question": f"question number {n}", "model": "opus-5-5", "cost_usd": 0.0294, **over}

    def run_ops(self, *args, listing=None, records=None, command="assistant", **scenario):
        return self.run_script("ops.sh", [command, *args], scenario={
            "bucket": BUCKET, "s3_ls": listing or [], "records": records or {}, **scenario})

    def test_the_last_n_by_time_with_model_cost_state_and_the_question(self):
        # keys are in day folders, in random order inside a day: the newest is the one last modified
        listing = [f"2026-12-03 1{n}:30:00       900 {self.KEY % n}" for n in (3, 1, 2)]
        records = {self.KEY % n: self.record(n) for n in (1, 2, 3)}
        records[self.KEY % 3] = self.record(3, state="error", cost_usd=None,
                                            question="a long question " + "x" * 100 + "\nsecond line")
        p, calls = self.run_ops("2", listing=listing, records=records)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        rows = [line for line in p.stdout.splitlines() if "question number" in line or "long question" in line]
        self.assertEqual(len(rows), 2, p.stdout)
        self.assertIn("question number 2", rows[0])
        self.assertRegex(rows[0], r"2026-12-03 12:00\S*\s+opus-5-5\s+\$0\.0294\s+done\s+question number 2$")
        self.assertRegex(rows[1], r"error\s+a long question x+$")
        self.assertEqual(len(rows[1].split("  ")[-1]), 80)                  # the question, cut at 80 characters
        self.assertNotIn("question number 1", p.stdout)
        self.assertNotIn("second line", p.stdout)
        ls = next(c for c in self.calls_of(calls) if c[:2] == ["s3", "ls"])
        self.assertEqual(destination(ls), f"s3://{BUCKET}/assistant/")      # only the records, never the whole bucket

    def test_a_pending_question_has_no_cost_yet(self):
        listing = [f"2026-12-03 11:30:00       900 {self.KEY % 1}"]
        p, _ = self.run_ops(listing=listing, records={self.KEY % 1: self.record(1, state="pending", cost_usd=None)})
        self.assertRegex(p.stdout, r"opus-5-5\s+-\s+pending\s+question number 1")

    def test_the_default_is_ten(self):
        listing = [f"2026-12-03 {h:02d}:30:00       900 assistant/2026/12/03/20261203-{h:032x}.json" for h in range(12)]
        records = {f"assistant/2026/12/03/20261203-{h:032x}.json": self.record(1, question=f"q{h:02d}") for h in range(12)}
        p, _ = self.run_ops(listing=listing, records=records)
        self.assertEqual(re.findall(r"^.*\s(q\d\d)$", p.stdout, re.M), [f"q{h:02d}" for h in range(2, 12)])

    def test_nothing_yet(self):
        """The fake exits 1 with no output for an empty prefix, as `aws s3 ls` does."""
        p, _ = self.run_ops()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("no assistant records yet", p.stdout)

    def test_a_listing_that_fails_for_another_reason_is_not_read_as_nothing_yet(self):
        p, calls = self.run_ops(s3_ls_error=True)
        self.assertEqual(p.returncode, 255)
        self.assertNotIn("no assistant records yet", p.stdout)
        self.assertIn("AccessDenied", p.stderr)
        self.assertEqual([c for c in self.calls_of(calls) if c[:2] == ["s3", "cp"]], [])

    def test_bootlog_with_no_start_up_logs_says_so(self):
        p, _ = self.run_ops(command="bootlog")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("no start-up logs yet", p.stdout)

    def test_bootlog_shows_the_latest_log(self):
        key = "jobs/boot-logs/2026-12-03/i-0abc.log"
        p, calls = self.run_ops(command="bootlog", listing=[f"2026-12-03 03:20:00       500 {key}"],
                                records={key: {"boot": "ok"}})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn(key, p.stdout)
        self.assertEqual(destination(next(c for c in self.calls_of(calls) if c[:2] == ["s3", "ls"])),
                         f"s3://{BUCKET}/jobs/boot-logs/")

    def test_the_bucket_name_is_not_printed(self):
        listing = [f"2026-12-03 11:30:00       900 {self.KEY % 1}"]
        p, _ = self.run_ops(listing=listing, records={self.KEY % 1: self.record(1)})
        self.assertNotIn(BUCKET, p.stdout + p.stderr)

    def test_a_count_that_is_not_a_number_is_a_usage_error(self):
        p, calls = self.run_ops("ten")
        self.assertEqual(p.returncode, 2)
        self.assertIn("usage", p.stderr)
        self.assertEqual([c for c in self.calls_of(calls) if c[0] == "s3"], [])


class RecorderDefinitionTest(unittest.TestCase):
    def test_recorder_definition_unchanged(self):
        """Changing the recorder's launch template replaces the machine; its image must keep coming from AmiId."""
        res = resources()
        self.assertEqual(res["RecorderLaunchTemplate"]["Properties"]["LaunchTemplateData"]["ImageId"], "AmiId")
        self.assertEqual(sorted(res["RecorderInstance"]["Properties"]), ["InstanceType", "LaunchTemplate"])


if __name__ == "__main__":
    unittest.main()
