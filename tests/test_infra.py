"""Tests for the code embedded in infra/stack.yaml: the CloudFront password function (run in Node,
skipped if Node isn't installed) and the Athena query Lambda (run with a fake Athena client).

    .venv/bin/python -m unittest discover -s tests
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest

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


def resources():
    with open(TEMPLATE, encoding="utf-8") as f:
        return yaml.load(f, Loader=CfnLoader)["Resources"]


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


class FakeAthena:
    class exceptions:
        class InvalidRequestException(Exception):
            pass

    def __init__(self, running_states=()):
        self.running_states = list(running_states)
        self.started = []

    def list_query_executions(self, **kw):
        return {"QueryExecutionIds": [f"id-{i}" for i in range(len(self.running_states))]}

    def batch_get_query_execution(self, QueryExecutionIds):
        return {"QueryExecutions": [{"Status": {"State": s}} for s in self.running_states]}

    def start_query_execution(self, **kw):
        self.started.append(kw)
        return {"QueryExecutionId": "11111111-2222-3333-4444-555555555555"}

    def get_query_execution(self, QueryExecutionId):
        return {"QueryExecution": {"WorkGroup": "wg", "Status": {"State": "SUCCEEDED"},
                                   "Statistics": {"DataScannedInBytes": 123, "TotalExecutionTimeInMillis": 456}}}

    def get_query_results(self, QueryExecutionId, MaxResults):
        return {"ResultSet": {"ResultSetMetadata": {"ColumnInfo": [{"Name": "n"}]},
                              "Rows": [{"Data": [{"VarCharValue": "n"}]}, {"Data": [{"VarCharValue": "7"}]}]}}


class QueryFunctionTest(unittest.TestCase):
    def load(self, athena):
        code = resources()["QueryFunction"]["Properties"]["Code"]["ZipFile"]
        fake_boto3 = types.SimpleNamespace(client=lambda name: athena)
        saved = sys.modules.get("boto3")
        sys.modules["boto3"] = fake_boto3
        os.environ.update(WORKGROUP="wg", DATABASE="db", MAX_RUNNING="2")
        try:
            mod = types.ModuleType("query_lambda")
            exec(compile(code, "query_lambda", "exec"), mod.__dict__)
        finally:
            if saved is None:
                sys.modules.pop("boto3", None)
            else:
                sys.modules["boto3"] = saved
        return mod

    def call(self, mod, path, **q):
        r = mod.handler({"rawPath": path, "queryStringParameters": q}, None)
        return r["statusCode"], json.loads(r["body"])

    def test_starts_read_only_query(self):
        athena = FakeAthena()
        code, body = self.call(self.load(athena), "/api/query", sql="SELECT count(*) FROM books;")
        self.assertEqual(code, 200)
        self.assertEqual(athena.started[0]["QueryString"], "SELECT count(*) FROM books")
        self.assertEqual(athena.started[0]["WorkGroup"], "wg")

    def test_rejects_writes_and_multiple_statements(self):
        mod = self.load(FakeAthena())
        for sql in ("DROP TABLE books", "CREATE TABLE x AS SELECT 1", "SELECT 1; DROP TABLE books", ""):
            self.assertEqual(self.call(mod, "/api/query", sql=sql)[0], 400, sql)

    def test_limits_concurrent_queries(self):
        code, _ = self.call(self.load(FakeAthena(["RUNNING", "QUEUED"])), "/api/query", sql="SELECT 1")
        self.assertEqual(code, 429)

    def test_status_and_results(self):
        mod = self.load(FakeAthena())
        qid = "11111111-2222-3333-4444-555555555555"
        code, body = self.call(mod, "/api/status", id=qid)
        self.assertEqual((code, body["state"], body["csv"]), (200, "SUCCEEDED", f"/athena-results/{qid}.csv"))
        code, body = self.call(mod, "/api/results", id=qid)
        self.assertEqual(body, {"columns": ["n"], "rows": [["7"]], "truncated": False})
        self.assertEqual(self.call(mod, "/api/status", id="../etc")[0], 400)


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


FAKE_AWS = r'''#!/usr/bin/env python3
"""A stand-in for the AWS CLI: answers from the scenario in $FAKE_AWS_SCENARIO and logs each call to $FAKE_AWS_LOG."""
import json, os, sys
args = sys.argv[1:]
sc = json.loads(os.environ["FAKE_AWS_SCENARIO"])
with open(os.environ["FAKE_AWS_LOG"], "a") as f:
    f.write(" ".join(args) + "\n")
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
        print("x")
elif (svc, op) == ("ec2", "describe-instances"):
    print("ami-0abc")
elif (svc, op) == ("cloudformation", "deploy"):
    if sc.get("changes") is None:
        print("\nNo changes to deploy. Stack s is up to date")
    else:
        print("\nWaiting for changeset to be created..\nChangeset created successfully. Run the following command to "
              "review changes:\naws cloudformation describe-change-set --change-set-name "
              "arn:aws:cloudformation:us-east-2:000000000000:changeSet/awscli-cloudformation-package-deploy-1/abc\n")
elif (svc, op) == ("cloudformation", "describe-change-set"):
    changes = [{"Type": "Resource", "ResourceChange": c} for c in sc["changes"]]
    print(len(changes) if "length" in arg("--query") else json.dumps({"Status": "CREATE_COMPLETE", "Changes": changes}))
'''


class DeployScriptTest(unittest.TestCase):
    """infra/deploy.sh against a fake AWS CLI: which calls it makes in each situation (no real AWS)."""

    def run_deploy(self, stack, changes=None, ami_param=True, **env):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        fake = os.path.join(tmp, "aws")
        with open(fake, "w") as f:
            f.write(FAKE_AWS.replace("/usr/bin/env python3", sys.executable, 1))
        os.chmod(fake, 0o755)
        log = os.path.join(tmp, "calls.log")
        open(log, "w").close()
        full_env = {**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}", "ALERT_EMAILS": "a@example.invalid",
                    "FAKE_AWS_LOG": log,
                    "FAKE_AWS_SCENARIO": json.dumps({"stack": stack, "changes": changes, "ami_param": ami_param}),
                    **env}
        p = subprocess.run(["bash", os.path.join(ROOT, "infra", "deploy.sh")], env=full_env, capture_output=True,
                           text=True, timeout=60)
        with open(log) as f:
            calls = f.read()
        return p, calls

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
        self.assertNotIn("s3 cp", calls)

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


class DeployScheduleStateTest(DeployScriptTest):
    def test_schedules_state_passed_only_when_set(self):
        safe = [self.SAFE]
        _, calls = self.run_deploy("UPDATE_COMPLETE", changes=safe, PLAN_ONLY="1")
        self.assertNotIn("SchedulesState=", calls)
        _, calls = self.run_deploy("UPDATE_COMPLETE", changes=safe, PLAN_ONLY="1", SCHEDULES_STATE="ENABLED")
        self.assertIn("SchedulesState=ENABLED", calls)


class RecorderDefinitionTest(unittest.TestCase):
    def test_recorder_definition_unchanged(self):
        """Changing the recorder's launch template replaces the machine; its image must keep coming from AmiId."""
        res = resources()
        self.assertEqual(res["RecorderLaunchTemplate"]["Properties"]["LaunchTemplateData"]["ImageId"], "AmiId")
        self.assertEqual(sorted(res["RecorderInstance"]["Properties"]), ["InstanceType", "LaunchTemplate"])


if __name__ == "__main__":
    unittest.main()
