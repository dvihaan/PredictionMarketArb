"""Tests for the headless-browser page check (research/page_check.py).

    .venv/bin/python -m unittest tests.test_page_check -v

Two kinds of test. The first kind needs no browser: the command's output, its exit codes, how the password is read and held
(it must never be printed), and what `--engine athena` selects, all on a fake browser context and a fake `check`. The second
kind runs the real page in headless Chromium (Playwright) against the built bundle and the fixture store of
tests/test_wasm_parity.py, served over HTTP by `serve_local`, and compares what the page shows with the laptop's library
(`research.library.run`); it also checks a few things of the page that only a browser can (the hand-over to SQL mode, the
SQL kept across the tabs, the details panel at phone width, a result marked out of date). It is skipped without Playwright
and Chromium (`pip install -r requirements-dev.txt`, `playwright install chromium`), and when DuckDB-WASM cannot be loaded
from cdn.jsdelivr.net, which the page does at start-up.
"""
import contextlib
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import types
import unittest
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from analysis.data import open_data  # noqa: E402
from research import library, page_check  # noqa: E402
from research.check_engines import normalize  # noqa: E402
from tests.test_wasm_parity import build_store, chosen_version  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except ImportError:                                           # the browser tests are skipped
    sync_playwright = None

# Placeholders only: nothing here is a real password, address or parameter name.
PASSWORD = "not-a-real-password"
PARAMETER = "/placeholder/page-password"
URL = "https://pages.example.test"
QUERY_IDS = [q.id for q in library.load_all()]
UNDATED = """\
-- Q99. A question without dates
-- asks: A question.
-- why: A reason.
-- row: one pair
-- data: pairs
-- caveats: none
-- engines: both
-- short: Undated
-- group: Quotes
-- tests: none
-- param pair: pair | Pair | default:

SELECT p.pair_id FROM pairs p WHERE p.pair_id = {{pair}} ORDER BY 1
"""


# ---- without a browser -----------------------------------------------------------------------------------------------

class FakeSsm:
    """A boto3 SSM client that holds one parameter."""

    def __init__(self, value=PASSWORD):
        self.value = value
        self.calls = []

    def get_parameter(self, **kwargs):
        self.calls.append(kwargs)
        return {"Parameter": {"Value": self.value}}


class FakeContext:
    """The part of a Playwright BrowserContext that `main` uses: cookies and a request client (the site answers `status`)."""

    def __init__(self, status=200):
        self.status = status
        self.cookies = []
        self.requested = []
        self.request = self

    def add_cookies(self, cookies):
        self.cookies.extend(cookies)

    def get(self, url, **kwargs):
        self.requested.append(url)
        return types.SimpleNamespace(status=self.status)


def outcome(qid, engine="browser", rows=3, digest="ab" * 32, seconds=1.234, heap=42_100_000, wasm=1_043_900_000,
            download=12_400_000, pair=None):
    return page_check.Outcome(id=qid, engine=engine, row_count=rows, hash=digest, seconds=seconds, main_heap_bytes=heap,
                              wasm_bytes=wasm, download_bytes=download, pair=pair)


class Command:
    """Runs `page_check.main` with a fake context (answering `status` to the sign-in probe) and a fake `check`."""

    def __init__(self, status=200, check=None, ssm=None, launch_error=None):
        self.launch_error = launch_error
        self.context = FakeContext(status)
        self.ssm = ssm or FakeSsm()
        self.calls = []
        self.check_fn = check or (lambda context, url, query, **kwargs: outcome(query.id))

    def run(self, *argv):
        @contextlib.contextmanager
        def launch(headless=True):
            if self.launch_error:
                raise self.launch_error
            yield self.context

        def check(context, url, query, **kwargs):
            self.calls.append((query.id, kwargs))
            return self.check_fn(context, url, query, **kwargs)

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = page_check.main(list(argv), ssm=self.ssm, launch=launch, check=check)
        return code, out.getvalue(), err.getvalue()


def response(method="GET", status=206, url="https://pages.example.test/curated/results/t/date=2026-01-01/part-0.parquet",
             length="100", body=b""):
    """The part of a Playwright Response that the download count reads."""
    headers = {} if length is None else {"content-length": length}
    return types.SimpleNamespace(url=url, status=status, headers=headers, request=types.SimpleNamespace(method=method),
                                 body=lambda: body)


class DownloadTest(unittest.TestCase):
    """What counts as downloaded: the bytes of Parquet files that GET answered. DuckDB-WASM first sends a HEAD for each file,
    and a HEAD's content-length is the size of the whole file, which was not sent."""

    def test_a_get_counts_by_its_content_length(self):
        for status in (200, 206):
            self.assertTrue(page_check._is_parquet(response(status=status)))
        self.assertEqual(page_check._size(response(length="4096")), 4096)

    def test_a_head_counts_for_nothing(self):
        head = response(method="HEAD", status=200, length="129062")
        self.assertFalse(page_check._is_parquet(head))
        self.assertEqual(page_check.downloaded([head, response(length="100"), response(length="50")]), 150)

    def test_only_parquet_and_only_what_was_sent(self):
        self.assertFalse(page_check._is_parquet(response(url="https://pages.example.test/js/app.js")))
        self.assertFalse(page_check._is_parquet(response(url="https://pages.example.test/x.parquet.json")))
        self.assertTrue(page_check._is_parquet(response(url="https://pages.example.test/x.parquet?v=2")))
        for status in (304, 404, 416, 500):
            self.assertFalse(page_check._is_parquet(response(status=status)))

    def test_without_a_content_length_the_body_is_measured(self):
        self.assertEqual(page_check._size(response(length=None, body=b"x" * 77)), 77)
        self.assertEqual(page_check._size(response(length="", body=b"x" * 5)), 5)


class FakeCdp:
    """A CDP session on which `Target.sendMessageToTarget` can be answered later, by `answer`."""

    def __init__(self):
        self.handlers, self.sent = {}, []

    def on(self, event, handler):
        self.handlers[event] = handler

    def send(self, method, params=None):
        self.sent.append((method, params))

    def emit(self, event, params):
        self.handlers[event](params)

    def questions(self):
        return [json.loads(p["message"]) for m, p in self.sent if m == "Target.sendMessageToTarget"]

    def answer(self, question, value):
        self.emit("Target.receivedMessageFromTarget", {"sessionId": "w1", "message": json.dumps(
            {"id": question["id"], "result": {"result": {"type": "number", "value": value}}})})


class WorkerMemoryTest(unittest.TestCase):
    """DuckDB-WASM's memory is WebAssembly linear memory in its worker, which only grows: the largest answer is the peak. The
    worker is busy while it runs a query and answers when it is free, so the questions are asked without waiting."""

    def attach(self, cdp, memory, session="w1", kind="worker"):
        cdp.emit("Target.attachedToTarget", {"sessionId": session, "targetInfo": {"type": kind}})

    def test_workers_are_attached_to_automatically_and_without_flattening(self):
        cdp = FakeCdp()
        page_check.WorkerMemory(cdp)
        self.assertEqual(cdp.sent, [("Target.setAutoAttach", {"autoAttach": True, "waitForDebuggerOnStart": False,
                                                              "flatten": False})])

    def test_the_peak_is_the_largest_answer_and_a_busy_worker_does_not_block(self):
        cdp = FakeCdp()
        memory = page_check.WorkerMemory(cdp)
        self.attach(cdp, memory)
        self.assertIsNone(memory.peak)
        memory.ask()                                      # returns at once: the worker has not answered
        memory.ask()
        first, second = cdp.questions()
        self.assertEqual(first["method"], "Runtime.evaluate")
        self.assertIn("DUCKDB_BINDINGS", first["params"]["expression"])
        self.assertTrue(first["params"]["returnByValue"])
        cdp.answer(second, 33_554_432)
        cdp.answer(first, 16_777_216)
        self.assertEqual(memory.peak, 33_554_432)

    def test_only_workers_are_asked_and_not_after_they_are_gone(self):
        cdp = FakeCdp()
        memory = page_check.WorkerMemory(cdp)
        self.attach(cdp, memory, "page", kind="page")
        memory.ask()
        self.assertEqual(cdp.questions(), [])
        self.attach(cdp, memory)
        cdp.emit("Target.detachedFromTarget", {"sessionId": "w1"})
        memory.ask()
        self.assertEqual(cdp.questions(), [])

    def test_an_answer_that_is_not_a_number_is_not_a_peak(self):
        cdp = FakeCdp()
        memory = page_check.WorkerMemory(cdp)
        self.attach(cdp, memory)
        memory.ask()
        cdp.answer(cdp.questions()[0], None)              # not DuckDB's worker, or another version of it
        self.assertIsNone(memory.peak)

    def test_finish_waits_for_the_answers_but_not_for_ever(self):
        cdp = FakeCdp()
        memory = page_check.WorkerMemory(cdp)
        self.attach(cdp, memory)
        waited = []

        def wait(ms):
            waited.append(ms)
            if len(waited) == 3:                          # the worker is free at last
                cdp.answer(cdp.questions()[-1], 20_000_000)
        self.assertEqual(memory.finish(types.SimpleNamespace(wait_for_timeout=wait)), 20_000_000)
        self.assertEqual(len(waited), 3)
        silent = page_check.WorkerMemory(FakeCdp())
        silent.cdp.emit("Target.attachedToTarget", {"sessionId": "w1", "targetInfo": {"type": "worker"}})
        self.assertIsNone(silent.finish(types.SimpleNamespace(wait_for_timeout=lambda ms: None), wait_s=0))


class HashTest(unittest.TestCase):
    def test_hash_is_of_the_normalized_rows_in_order(self):
        import decimal
        rows = [["a", decimal.Decimal("1.50"), None, True, 3], ["b", decimal.Decimal("2.00"), "x", False, 4]]
        as_text = [[normalize(v) for v in row] for row in rows]
        self.assertEqual(as_text[0], ["a", "1.50", "", "true", "3"])
        self.assertEqual(page_check.rows_hash(rows), page_check.rows_hash(as_text))     # text is already normal
        self.assertNotEqual(page_check.rows_hash(rows), page_check.rows_hash(rows[::-1]))     # order counts
        self.assertNotEqual(page_check.rows_hash(rows), page_check.rows_hash([rows[0]]))
        self.assertRegex(page_check.rows_hash(rows), r"^[0-9a-f]{64}$")

    def test_a_cell_boundary_is_not_lost(self):
        self.assertNotEqual(page_check.rows_hash([["ab", "c"]]), page_check.rows_hash([["a", "bc"]]))
        self.assertNotEqual(page_check.rows_hash([["a"], ["b"]]), page_check.rows_hash([["a", "b"]]))


class PasswordTest(unittest.TestCase):
    def test_read_from_ssm_with_decryption(self):
        ssm = FakeSsm()
        self.assertEqual(page_check.read_password(PARAMETER, ssm=ssm), PASSWORD)
        self.assertEqual(ssm.calls, [{"Name": PARAMETER, "WithDecryption": True}])

    def test_the_cookie_is_what_login_html_writes(self):
        self.assertEqual(page_check.auth_cookie(PASSWORD), hashlib.sha256(PASSWORD.encode()).hexdigest())
        with open(os.path.join(ROOT, "infra", "site", "login.html"), encoding="utf-8") as f:
            login = f.read()
        self.assertIn("pma_auth=${hash}", login)                # the name and value shape this check copies
        self.assertIn('crypto.subtle.digest("SHA-256"', login)


class OutputTest(unittest.TestCase):
    def test_a_line_per_query(self):
        self.assertEqual(page_check.format_line(outcome("q01_gap_overview")),
                         "q01_gap_overview  browser  3 rows  " + "ab" * 6
                         + "  1.23 s  main heap 42.10 MB  wasm memory 1043.90 MB  download 12.40 MB")
        self.assertIn("  1 row  ", page_check.format_line(outcome("q01_gap_overview", rows=1)))
        self.assertIn("  0 rows  ", page_check.format_line(outcome("q01_gap_overview", rows=0)))
        self.assertTrue(page_check.format_line(outcome("q03_opportunities", engine="athena")).startswith(
            "q03_opportunities  athena  "))

    def test_the_pair_a_question_ran_on_is_on_its_line(self):
        self.assertTrue(page_check.format_line(outcome("q02_gap_by_minute", pair="A")).endswith("  download 12.40 MB  pair A"))
        self.assertNotIn("pair", page_check.format_line(outcome("q03_opportunities")))

    def test_a_memory_that_could_not_be_read_says_so(self):
        line = page_check.format_line(outcome("q01_gap_overview", wasm=None))
        self.assertIn("  wasm memory n/a  ", line)
        self.assertEqual(page_check.format_summary([outcome("q01", wasm=None)], 1),
                         "1 of 1 queries ran  total 1.23 s  peak main heap 42.10 MB  peak wasm memory n/a  downloaded 12.40 MB")

    def test_the_summary(self):
        done = [outcome("q01", seconds=1.0, heap=10_000_000, wasm=500_000_000, download=1_000_000),
                outcome("q02", seconds=2.5, heap=30_000_000, wasm=None, download=3_000_000),
                outcome("q03", seconds=0.0, heap=20_000_000, wasm=700_000_000, download=0)]
        self.assertEqual(page_check.format_summary(done, 4),
                         "3 of 4 queries ran  total 3.50 s  peak main heap 30.00 MB  peak wasm memory 700.00 MB"
                         "  downloaded 4.00 MB")

    def test_main_prints_each_line_then_the_summary(self):
        cmd = Command()
        code, out, err = cmd.run("--url", URL, "--only", "q01,q10")
        self.assertEqual(code, 0, err)
        lines = out.splitlines()
        self.assertEqual(len(lines), 3, out)
        self.assertTrue(lines[0].startswith("q01_gap_overview  browser  3 rows  "), lines)
        self.assertTrue(lines[1].startswith("q10_pairs  browser  "), lines)
        self.assertEqual(lines[2], "2 of 2 queries ran  total 2.47 s  peak main heap 42.10 MB  peak wasm memory 1043.90 MB"
                                   "  downloaded 24.80 MB")
        self.assertEqual([c[0] for c in cmd.calls], ["q01_gap_overview", "q10_pairs"])
        self.assertEqual(cmd.context.requested, [URL + "/curated/manifest.json"])       # the sign-in probe

    def test_every_query_by_default(self):
        cmd = Command()
        code, out, err = cmd.run("--url", URL)
        self.assertEqual([c[0] for c in cmd.calls], QUERY_IDS)
        self.assertEqual(len(QUERY_IDS), 12)

    def test_a_query_that_fails_is_an_error_line_and_the_rest_run(self):
        def check(context, url, query, **kwargs):
            if query.id == "q01_gap_overview":
                raise page_check.PageCheckError("The query failed: boom")
            return outcome(query.id)
        code, out, err = Command(check=check).run("--url", URL, "--only", "q01,q10")
        lines = out.splitlines()
        self.assertEqual(lines[0], "q01_gap_overview  ERROR  The query failed: boom")
        self.assertTrue(lines[1].startswith("q10_pairs  browser  "))
        self.assertEqual(lines[2], "1 of 2 queries ran  total 1.23 s  peak main heap 42.10 MB  peak wasm memory 1043.90 MB"
                                   "  downloaded 12.40 MB")
        self.assertEqual(code, 1)

    def test_an_error_does_not_show_the_address(self):
        def check(context, url, query, **kwargs):
            raise RuntimeError("net::ERR_FAILED at %s/ (account 123456789012, s3://some-bucket/x)" % URL)
        code, out, err = Command(check=check).run("--url", URL, "--only", "q10")
        self.assertEqual(code, 1)
        self.assertNotIn("pages.example.test", out + err)
        self.assertNotIn("123456789012", out + err)
        self.assertNotIn("some-bucket", out + err)
        self.assertRegex(out, r"q10_pairs  ERROR  RuntimeError: net::ERR_FAILED")

    def test_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "out.json")
            code, out, err = Command().run("--url", URL, "--only", "q10", "--json", path)
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        self.assertEqual(code, 0)
        self.assertEqual(data["queries"], [{"id": "q10_pairs", "engine": "browser", "rows": 3, "hash": "ab" * 32,
                                            "seconds": 1.234, "peak_main_heap_bytes": 42_100_000,
                                            "peak_wasm_bytes": 1_043_900_000, "download_bytes": 12_400_000, "pair": None}])
        self.assertEqual((data["ran"], data["of"]), (1, 1))
        self.assertNotIn(URL, json.dumps(data))

    def test_a_json_path_that_cannot_be_written_stops_the_run_before_it_starts(self):
        with tempfile.TemporaryDirectory() as tmp:
            cmd = Command()
            nowhere = os.path.join(tmp, "no", "such", "dir", "out.json")
            code, out, err = cmd.run("--url", URL, "--only", "q10", "--json", nowhere)
        self.assertEqual(code, 2)
        self.assertIn("--json", err)
        self.assertEqual(cmd.calls, [])
        self.assertEqual(cmd.context.requested, [])               # not even the sign-in probe: nothing long has begun
        self.assertEqual(out, "")


class SelectionTest(unittest.TestCase):
    def test_engine_athena_alone_runs_q3_and_q6(self):
        cmd = Command()
        cmd.run("--url", URL, "--engine", "athena")
        self.assertEqual([(c[0], c[1]["engine"]) for c in cmd.calls],
                         [("q03_opportunities", "athena"), ("q06_moves_first", "athena")])

    def test_engine_athena_with_only_runs_what_is_named(self):
        cmd = Command()
        cmd.run("--url", URL, "--engine", "athena", "--only", "q01,q03")
        self.assertEqual([(c[0], c[1]["engine"]) for c in cmd.calls],
                         [("q01_gap_overview", "athena"), ("q03_opportunities", "athena")])

    def test_the_default_is_the_pages_own_choice(self):
        cmd = Command()
        cmd.run("--url", URL, "--only", "q01")
        self.assertEqual(cmd.calls[0][1]["engine"], "auto")
        cmd = Command()
        cmd.run("--url", URL, "--only", "q01", "--engine", "browser")
        self.assertEqual(cmd.calls[0][1]["engine"], "browser")

    def test_from_to_and_pair_go_to_the_queries_that_have_them(self):
        cmd = Command()
        cmd.run("--url", URL, "--only", "q02,q09", "--from", "2026-11-20", "--to", "2026-11-22", "--pair", "A")
        values = {qid: kwargs["values"] for qid, kwargs in cmd.calls}
        self.assertEqual(values["q02_gap_by_minute"], {"from": "2026-11-20", "to": "2026-11-22", "pair": "A"})
        self.assertEqual(values["q09_data_quality"], {"from": "2026-11-20", "to": "2026-11-22"})

    def test_a_query_without_those_filters_gets_none(self):
        query = library.parse(UNDATED)
        args = types.SimpleNamespace(from_date="2026-11-20", to_date="2026-11-22", pair="A")
        self.assertEqual(page_check.query_values(query, args), {"pair": "A"})        # a pair filter with no default
        args = types.SimpleNamespace(from_date=None, to_date=None, pair=None)
        self.assertEqual(page_check.query_values(query, args), {})

    def test_pair_is_only_for_a_required_pair(self):
        cmd = Command()
        cmd.run("--url", URL, "--only", "q02,q03", "--pair", "A")
        values = {qid: kwargs["values"] for qid, kwargs in cmd.calls}
        self.assertEqual(values["q02_gap_by_minute"], {"pair": "A"})
        self.assertEqual(values["q03_opportunities"], {})               # its pair filter has a default (all): left alone

    def test_unknown_query_and_bad_dates_are_errors_before_anything_runs(self):
        for argv in (["--only", "q99"], ["--from", "2026-13-01"], ["--from", "2026-11-25", "--to", "2026-11-20"],
                     ["--engine", "nowhere"]):
            cmd = Command()
            try:
                code, out, err = cmd.run("--url", URL, *argv)
            except SystemExit as e:                                      # argparse's own usage error
                code = e.code
            self.assertEqual(code, 2, argv)
            self.assertEqual(cmd.calls, [])
            self.assertEqual(cmd.context.requested, [])

    def test_url_is_required_and_has_no_default(self):
        with self.assertRaises(SystemExit) as raised, contextlib.redirect_stderr(io.StringIO()):
            page_check.main([], launch=None, check=None)
        self.assertEqual(raised.exception.code, 2)
        code, out, err = Command().run("--url", "no-scheme.example")
        self.assertEqual(code, 2)
        self.assertIn("http", err)


class SignInTest(unittest.TestCase):
    def test_password_from_ssm_becomes_the_cookie_and_is_never_printed(self):
        cmd = Command()
        code, out, err = cmd.run("--url", URL, "--only", "q10", "--password-from-ssm", PARAMETER)
        self.assertEqual(code, 0, err)
        self.assertEqual(cmd.ssm.calls, [{"Name": PARAMETER, "WithDecryption": True}])
        self.assertEqual(len(cmd.context.cookies), 1)
        cookie = cmd.context.cookies[0]
        digest = hashlib.sha256(PASSWORD.encode()).hexdigest()
        self.assertEqual((cookie["name"], cookie["value"], cookie["url"]), ("pma_auth", digest, URL))
        self.assertEqual((cookie["secure"], cookie["sameSite"]), (True, "Strict"))
        for text in (out, err):
            self.assertNotIn(PASSWORD, text)
            self.assertNotIn(digest, text)
        # the password, and what it hashes to, are not handed to the checks either
        for _, kwargs in cmd.calls:
            self.assertNotIn(PASSWORD, repr(kwargs))
            self.assertNotIn(digest, repr(kwargs))

    def test_no_password_no_cookie(self):
        cmd = Command()
        cmd.run("--url", URL, "--only", "q10")
        self.assertEqual(cmd.context.cookies, [])
        self.assertEqual(cmd.ssm.calls, [])

    def test_a_site_that_says_401_stops_the_run_before_any_query(self):
        for argv, advice in (([], "--password-from-ssm"), (["--password-from-ssm", PARAMETER], "password right")):
            cmd = Command(status=401)
            code, out, err = cmd.run("--url", URL, *argv)
            self.assertEqual(code, 2)
            self.assertEqual(cmd.calls, [])
            self.assertIn("sign in", err)
            self.assertIn(advice, err)                                    # what to do about it
            self.assertNotIn(PASSWORD, out + err)

    def test_a_parameter_that_cannot_be_read_is_an_error_that_leaks_nothing(self):
        class Broken:
            def get_parameter(self, **kwargs):
                raise RuntimeError("AccessDenied for arn:aws:ssm:us-east-2:123456789012:parameter/placeholder")
        cmd = Command(ssm=Broken())
        code, out, err = cmd.run("--url", URL, "--password-from-ssm", PARAMETER)
        self.assertEqual(code, 2)
        self.assertNotIn("123456789012", out + err)
        self.assertEqual(cmd.calls, [])

    def test_a_browser_that_cannot_start_is_an_error_that_leaks_nothing(self):
        digest = hashlib.sha256(PASSWORD.encode()).hexdigest()
        cmd = Command(launch_error=RuntimeError("cannot start for %s with %s and %s" % (URL, PASSWORD, digest)))
        code, out, err = cmd.run("--url", URL, "--password-from-ssm", PARAMETER)
        self.assertEqual(code, 2)
        self.assertIn("cannot start", err)
        for secret in (URL, "pages.example.test", PASSWORD, digest):
            self.assertNotIn(secret, out + err)

    def test_the_source_holds_no_address_or_account(self):
        with open(os.path.join(ROOT, "research", "page_check.py"), encoding="utf-8") as f:
            source = f.read()
        for word in ("cloudfront.net", "amazonaws.com", "s3://", "execute-api"):
            self.assertNotIn(word, source)
        self.assertIsNone(re.search(r"(?<![0-9])[0-9]{12}(?![0-9])", source))
        self.assertNotRegex(source, r"https?://(?!127\.0\.0\.1|cdn\.jsdelivr\.net)[a-z0-9.-]+\.[a-z]{2,}/")


class ServeLocalTest(unittest.TestCase):
    """`serve_local` serves a bundle and a store from one address, with Range requests (DuckDB reads Parquet with them)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.bundle, self.store = (os.path.join(self.tmp.name, n) for n in ("bundle", "store"))
        for root, name, data in ((self.bundle, "index.html", b"<html>page</html>"), (self.bundle, "js/app.js", b"export {}"),
                                 (self.store, "curated/manifest.json", b'{"tables": {}}'),
                                 (self.store, "curated/results/t/date=2026-01-01/part-0.parquet", bytes(range(100)))):
            path = os.path.join(root, *name.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(data)
        with open(os.path.join(self.tmp.name, "secret.txt"), "w") as f:
            f.write("outside")
        self.server = page_check.serve_local(self.store, self.bundle)
        self.addCleanup(self.server.close)

    def get(self, path, **headers):
        request = urllib.request.Request(self.server + path, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=10) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()

    def test_the_url_is_a_string_on_localhost_with_no_password(self):
        self.assertIsInstance(self.server, str)
        self.assertRegex(self.server, r"^http://127\.0\.0\.1:[0-9]+$")

    def test_bundle_and_store_files(self):
        self.assertEqual(self.get("/")[2], b"<html>page</html>")
        status, headers, body = self.get("/js/app.js")
        self.assertEqual((status, body), (200, b"export {}"))
        self.assertIn("javascript", headers["Content-Type"])                       # a module script must be JavaScript
        self.assertEqual(self.get("/curated/manifest.json")[2], b'{"tables": {}}')
        self.assertIn("json", self.get("/curated/manifest.json")[1]["Content-Type"])
        self.assertEqual(self.get("/nothing")[0], 404)

    def test_a_hash_or_query_in_the_address_is_not_part_of_the_file(self):
        self.assertEqual(self.get("/index.html?x=1")[2], b"<html>page</html>")

    def test_ranges(self):
        key = "/curated/results/t/date=2026-01-01/part-0.parquet"
        status, headers, body = self.get(key, Range="bytes=10-19")
        self.assertEqual((status, body), (206, bytes(range(10, 20))))
        self.assertEqual((headers["Content-Range"], headers["Content-Length"]), ("bytes 10-19/100", "10"))
        self.assertEqual(self.get(key, Range="bytes=90-")[2], bytes(range(90, 100)))
        self.assertEqual(self.get(key, Range="bytes=-5")[2], bytes(range(95, 100)))
        self.assertEqual(self.get(key, Range="bytes=50-500")[2], bytes(range(50, 100)))
        self.assertEqual(self.get(key, Range="bytes=500-600")[0], 416)
        status, headers, body = self.get(key)
        self.assertEqual((status, len(body), headers["Accept-Ranges"]), (200, 100, "bytes"))

    def test_with_a_cookie_it_answers_401_to_whoever_is_not_signed_in(self):
        gated = page_check.serve_local(self.store, self.bundle, cookie="abc123")
        self.addCleanup(gated.close)

        def status(path, cookie=None):
            request = urllib.request.Request(gated + path, headers={"Cookie": cookie} if cookie else {})
            try:
                with urllib.request.urlopen(request, timeout=10) as r:
                    return r.status
            except urllib.error.HTTPError as e:
                return e.code
        self.assertEqual(status("/curated/manifest.json"), 401)
        self.assertEqual(status("/curated/manifest.json", "pma_auth=wrong"), 401)
        self.assertEqual(status("/curated/manifest.json", "pma_auth=abc1234"), 401)
        self.assertEqual(status("/curated/manifest.json", "other=1; pma_auth=abc123"), 200)
        self.assertEqual(self.get("/curated/manifest.json")[0], 200)                     # the default has no password

    def test_requests_are_logged_with_what_each_answer_says_it_holds(self):
        key = "/curated/results/t/date=2026-01-01/part-0.parquet"
        self.get(key)
        self.get(key, Range="bytes=10-19")
        request = urllib.request.Request(self.server + key, method="HEAD")
        urllib.request.urlopen(request, timeout=10).close()
        self.get("/nothing")
        self.assertEqual([(r.method, r.path, r.status, r.length) for r in self.server.requests],
                         [("GET", key, 200, 100), ("GET", key, 206, 10), ("HEAD", key, 200, 100), ("GET", "/nothing", 404, 0)])

    def test_a_path_outside_the_folders_is_not_served(self):
        self.assertEqual(self.get("/../secret.txt")[0], 404)
        self.assertEqual(self.get("/%2e%2e/secret.txt")[0], 404)
        self.assertEqual(self.get("/curated/../../secret.txt")[0], 404)


# ---- the page in headless Chromium -----------------------------------------------------------------------------------

def cdn_problem():
    """Why DuckDB-WASM cannot be loaded from the CDN the page uses (None when it can)."""
    url = "https://cdn.jsdelivr.net/npm/@duckdb/duckdb-wasm@%s/+esm" % chosen_version()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=15):
            return None
    except Exception as e:
        return "cdn.jsdelivr.net cannot be reached (%s)" % type(e).__name__


EDITOR_TEXT = """async () => {
  const { EditorView } = await import("/vendor/codemirror.js");              // the page's own copy: one instance
  const dom = document.querySelector(".sqleditor .cm-editor");
  return dom ? EditorView.findFromDOM(dom).state.doc.toString() : document.querySelector(".sqleditor textarea").value;
}"""


def editor_text(page, expected=None, wait_s=10):
    """The text in SQL mode's editor; with `expected`, waits up to `wait_s` seconds for the editor to hold exactly that (a
    hand-over from Guided mode is put in just after the editor appears)."""
    text = page.evaluate(EDITOR_TEXT)
    for _ in range(int(wait_s * 10)):
        if expected is None or text == expected:
            break
        page.wait_for_timeout(100)
        text = page.evaluate(EDITOR_TEXT)
    return text


class LocalPageTest(unittest.TestCase):
    """The built page, served with the fixture store, in headless Chromium."""

    @classmethod
    def setUpClass(cls):
        if sync_playwright is None:
            raise unittest.SkipTest("needs Playwright (pip install -r requirements-dev.txt; playwright install chromium)")
        problem = cdn_problem()
        if problem:
            raise unittest.SkipTest(problem)
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        from infra import site_bundle
        cls.store = build_store(os.path.join(cls.tmp.name, "store"))
        cls.bundle = os.path.join(cls.tmp.name, "bundle")
        site_bundle.build(cls.bundle)
        cls.data = open_data(cls.store)
        cls.server = page_check.serve_local(cls.store, cls.bundle)
        cls.addClassCleanup(cls.server.close)
        cls.playwright = sync_playwright().start()
        cls.addClassCleanup(cls.playwright.stop)
        try:
            cls.browser = cls.playwright.chromium.launch()
        except Exception as e:
            raise unittest.SkipTest("Chromium cannot be started (playwright install chromium): %s" % str(e).splitlines()[0])
        cls.addClassCleanup(cls.browser.close)

    def context(self, **options):
        context = self.browser.new_context(**options)
        self.addCleanup(context.close)
        return context

    def page(self, hash_="#guided", **options):
        page = self.context(**options).new_page()
        page_check.open_address(page, self.server, hash_)
        return page

    # -- the page's numbers are the laptop's ---------------------------------------------------------------------------

    def laptop(self, query):
        """(columns, rows as text) of the query at its defaults, on the laptop's library."""
        columns, rows = library.run(query, {}, self.data)
        return columns, [[normalize(v) for v in row] for row in rows]

    def test_local_page_matches_laptop(self):
        context = self.context()
        for qid in ("q01", "q03", "q09", "q10"):
            with self.subTest(qid):
                query = library.load(qid)
                columns, rows = self.laptop(query)
                self.assertGreater(len(rows), 0, "the fixture should give %s some rows" % qid)
                got = page_check.check_query(context, self.server, query, keep_rows=True)
                self.assertEqual(got.engine, "browser")
                # the page shows the names the engine gives (DuckDB-WASM and the laptop's DuckDB may differ in case, as
                # DuckDB and Athena do), so they are compared as check_engines compares them: without regard to case
                self.assertEqual([c.lower() for c in got.columns], [c.lower() for c in columns])
                self.assertEqual(got.rows, rows)
                self.assertEqual(got.row_count, len(rows))
                self.assertEqual(got.hash, page_check.rows_hash(rows))
                self.assertGreater(got.seconds, 0)
                self.assertGreater(got.main_heap_bytes, 1_000_000)          # a page's JS heap is megabytes
                self.assertGreaterEqual(got.wasm_bytes, 16 * 2**20)         # DuckDB-WASM starts with 16 MiB of memory
                if qid != "q10":                              # Q10 reads only `pairs`, which the page read at start-up
                    self.assertGreater(got.download_bytes, 0, "the Parquet files fetched for the run should be counted")
                self.assertIsNone(got.pair)                                 # none of these needs a pair chosen

    def test_stale_link_shows_q1_with_the_dropped_note(self):
        page = self.page("#guided/q99_nope")
        self.assertTrue(page.inner_text("#main h2").startswith("Q1"), page.inner_text("#main h2"))
        self.assertEqual(page.get_attribute("#rail .q.on", "data-qid"), "q01_gap_overview")
        notice = page.inner_text('[data-check="notice"]')
        self.assertIn("q99_nope", notice)
        self.assertIn("could not be used", notice)
        self.assertEqual(page.evaluate("location.hash").split("?")[0], "#guided/q01_gap_overview")     # the address is cleaned

    def test_an_address_the_page_cannot_use_is_an_error_not_a_different_question(self):
        with self.assertRaises(page_check.PageCheckError) as raised:
            page_check.check_query(self.context(), self.server, library.load("q01"), values={"min_gap_c": "500"})
        self.assertIn("could not use the address", str(raised.exception))
        self.assertIn("min_gap_c", str(raised.exception))

    def test_the_engine_switch_is_pressed_for_a_forced_engine(self):
        """No Athena API is needed: the page only says where it would run."""
        page = self.page("#guided/q01_gap_overview")
        line = page.locator(".engine")
        self.assertEqual(page.get_attribute('[data-check="engine-switch"]', "data-to"), "athena")      # it runs in the browser
        self.assertIn("Your browser", line.inner_text())
        self.assertEqual(page_check._use_engine(page, "auto"), "browser")                              # Auto: left as it is
        self.assertEqual(page.get_attribute('[data-check="engine-switch"]', "data-to"), "athena")
        self.assertEqual(page_check._use_engine(page, "browser"), "browser")                    # already there: not pressed
        self.assertEqual(page.get_attribute('[data-check="engine-switch"]', "data-to"), "athena")
        self.assertEqual(page_check._use_engine(page, "athena"), "athena")
        self.assertEqual(page.get_attribute('[data-check="engine-switch"]', "data-to"), "browser")     # it now switches back
        self.assertIn("Athena", line.inner_text())
        self.assertIn("your choice", line.inner_text())
        self.assertEqual(page_check._use_engine(page, "auto"), "athena")                               # a choice stays
        self.assertEqual(page_check._use_engine(page, "browser"), "browser")
        self.assertIn("Your browser", line.inner_text())

    def test_filters_the_page_cannot_use_are_an_error_not_an_engine(self):
        page = self.page("#guided/q01_gap_overview")
        page.fill("#f-min_gap_c", "500")                             # Run is disabled and the page says why
        self.assertTrue(page.is_disabled('[data-check="run"]'))
        with self.assertRaises(page_check.PageCheckError) as raised:
            page_check._use_engine(page, "auto")
        self.assertIn("outside 0 to 100", str(raised.exception))
        page.fill("#f-min_gap_c", "5")                               # usable again
        self.assertEqual(page_check._use_engine(page, "auto"), "browser")
        page.evaluate("document.querySelector('[data-check=engine-switch]').removeAttribute('data-to')")
        with self.assertRaises(page_check.PageCheckError) as raised:      # a switch that names no engine (as at a first mount)
            page_check._use_engine(page, "auto")
        self.assertIn("does not say", str(raised.exception))

    def test_the_table_is_read_page_by_page_with_a_cap(self):
        page = self.page("#guided/q01_gap_overview")

        def read(max_pages):                                  # reading presses Show more: draw the table afresh each time
            page.evaluate("""async () => {
              const { renderResults } = await import("/js/results.js");
              const rows = Array.from({ length: 3500 }, (_, i) => [String(i)]);             // four pages of 1,000
              renderResults(document.querySelector('[data-check="results"]'),
                            { columns: ["n"], types: ["text"], rows, engine: "browser", ms: 1, scannedBytes: null });
            }""")
            return page.evaluate(page_check.READ_ROWS, max_pages)

        columns, rows = read(10)
        self.assertEqual((columns, len(rows), rows[0], rows[-1]), (["n"], 3500, ["0"], ["3499"]))
        self.assertEqual(read(4), [columns, rows])                   # four pages: exactly enough
        self.assertIsNone(read(3))                                   # one short: no partial table
        self.assertIsNone(read(1))

    def test_signing_in_with_the_password_from_ssm_reaches_every_request(self):
        """The live path against a site that answers 401 without the cookie: the page, its module scripts, DuckDB's worker and
        the Parquet files it reads all need it."""
        digest = page_check.auth_cookie(PASSWORD)
        gated = page_check.serve_local(self.store, self.bundle, cookie=digest)
        self.addCleanup(gated.close)

        def run(ssm_value):
            @contextlib.contextmanager
            def launch(headless=True):
                yield self.context()
            out, err = io.StringIO(), io.StringIO()
            argv = ["--url", gated, "--only", "q10"] + ([] if ssm_value is None else ["--password-from-ssm", PARAMETER])
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = page_check.main(argv, ssm=FakeSsm(ssm_value), launch=launch)
            return code, out.getvalue(), err.getvalue()

        code, out, err = run(None)
        self.assertEqual(code, 2, out + err)
        self.assertIn("--password-from-ssm", err)
        code, out, err = run("the wrong password")
        self.assertEqual(code, 2, out + err)
        self.assertIn("password right", err)
        code, out, err = run(PASSWORD)
        self.assertEqual(code, 0, out + err)
        self.assertRegex(out.splitlines()[0], r"^q10_pairs  browser  [1-9][0-9]* rows?  [0-9a-f]{12}  ")
        for text in (out, err):
            self.assertNotIn(PASSWORD, text)
            self.assertNotIn(digest, text)

    def test_a_required_pair_is_chosen_from_the_list(self):
        query = library.load("q02")
        values = {"from": "2026-11-20", "to": "2026-11-24"}               # no pair: Q2's has no default, the first is used
        columns, rows = library.run(query, {**values, "pair": "A"}, self.data)
        got = page_check.check_query(self.context(), self.server, query, values=values, keep_rows=True)
        self.assertEqual(got.rows, [[normalize(v) for v in row] for row in rows])
        self.assertGreater(got.row_count, 0)
        self.assertEqual(got.pair, "A")                                  # which pair it ran on is reported
        given = page_check.check_query(self.context(), self.server, query, values={**values, "pair": "B"})
        self.assertEqual(given.pair, "B")

    def test_the_download_is_the_bytes_the_server_sent_after_run_not_what_a_head_says(self):
        """DuckDB-WASM sends a HEAD for each Parquet file (its answer names the size of the whole file) and then GETs ranges.
        Q9 reads only daily_quality and coverage; the page's own start-up reads pairs, before Run."""
        query = library.load("q09")
        first = len(self.server.requests)
        got = page_check.check_query(self.context(), self.server, query)
        seen = [r for r in self.server.requests[first:] if r.path.endswith(".parquet") and "/results/pairs/" not in r.path]
        sent = sum(r.length for r in seen if r.method == "GET")
        named_by_heads = sum(r.length for r in seen if r.method == "HEAD")
        self.assertGreater(sent, 0)
        self.assertGreater(named_by_heads, 0, "DuckDB-WASM should have sent HEADs: otherwise this test proves nothing")
        self.assertEqual(got.download_bytes, sent)
        self.assertNotEqual(got.download_bytes, sent + named_by_heads)

    def test_the_command_prints_what_the_laptop_computes(self):
        # a process of its own: Playwright's sync API runs once per thread, and this class has it started
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "out.json")
            done = subprocess.run([sys.executable, "-m", "research.page_check", "--url", self.server, "--only", "q01,q10",
                                   "--json", path], cwd=ROOT, capture_output=True, text=True, timeout=300)
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        lines = done.stdout.splitlines()
        self.assertEqual(len(lines), 3, done.stdout)
        for line, qid in zip(lines, ("q01", "q10")):
            query = library.load(qid)
            expected = page_check.rows_hash(self.laptop(query)[1])
            self.assertRegex(line, r"^%s  browser  [1-9][0-9]* rows?  %s  [0-9.]+ s  main heap [0-9.]+ MB"
                                   r"  wasm memory [0-9.]+ MB  download [0-9.]+ MB$" % (query.id, expected[:12]))
        self.assertRegex(lines[2], r"^2 of 2 queries ran  total [0-9.]+ s  peak main heap [0-9.]+ MB"
                                   r"  peak wasm memory [0-9.]+ MB  downloaded [0-9.]+ MB$")
        for q in data["queries"]:
            self.assertGreaterEqual(q["peak_wasm_bytes"], 16 * 2**20)
        self.assertEqual([q["hash"] for q in data["queries"]],
                         [page_check.rows_hash(self.laptop(library.load(q))[1]) for q in ("q01", "q10")])

    # -- things of the page that only a browser shows ----------------------------------------------------------------------

    def test_a_q1_result_links_each_row_to_the_explorer_and_a_q10_result_has_no_link_column(self):
        """Guided's table of a question the explorer knows (Q1, Q2, Q3, Q7a) ends in a column of "Explore" links, one per row,
        made from the filters the run had; another question's table has no such column."""
        page = self.page("#guided/q01_gap_overview")
        page.fill("#f-from", "2026-11-20")
        page.click('[data-check="run"]')
        page.wait_for_selector('[data-check="results"] table')
        rows = page.locator('[data-check="results"] tbody tr').count()
        hrefs = page.eval_on_selector_all('[data-check="results"] a[data-check="row-link"]',
                                          "(links) => links.map((a) => a.getAttribute('href'))")
        self.assertGreater(rows, 0)
        self.assertEqual(len(hrefs), rows)
        for href in hrefs:
            self.assertRegex(href, r"^#explorer/[^?]+\?from=2026-11-20&to=")
        headers = page.locator('[data-check="results"] thead th')
        self.assertEqual(headers.count(), page.locator('[data-check="results"] thead th button').count() + 1)
        self.assertEqual(headers.last.get_attribute("aria-label"), "Links")

        page = self.page("#guided/q10_pairs")
        page.click('[data-check="run"]')
        page.wait_for_selector('[data-check="results"] table')
        self.assertEqual(page.locator('[data-check="results"] a[data-check="row-link"]').count(), 0)
        self.assertEqual(page.locator('[data-check="results"] thead th').count(),
                         page.locator('[data-check="results"] thead th button').count())

    def test_open_in_sql_mode_from_q1_lands_with_its_sql_and_days(self):
        page = self.page("#guided/q01_gap_overview")
        page.fill("#f-from", "2026-11-20")                       # not the SQL mode default (the last 7 days with data)
        page.fill("#f-to", "2026-11-22")
        filled = page.inner_text('[data-check="sql"]')
        self.assertIn("2026-11-20", filled)
        page.click('[data-check="open-sql"]')
        page.wait_for_selector(".sqleditor .cm-editor")
        self.assertEqual(page.evaluate("location.hash"), "#sql")
        self.assertEqual(page.get_attribute("#tabSql", "aria-current"), "page")
        self.assertEqual(editor_text(page, filled), filled)
        self.assertEqual((page.input_value("#sql-from"), page.input_value("#sql-to")), ("2026-11-20", "2026-11-22"))

    def test_the_sql_is_kept_across_guided_and_back(self):
        page = self.page("#sql")
        page.wait_for_selector(".sqleditor .cm-editor")
        page.click(".sqleditor .cm-content")
        page.keyboard.insert_text("SELECT 'kept' AS word")
        self.assertEqual(editor_text(page, "SELECT 'kept' AS word"), "SELECT 'kept' AS word")
        page.click("#tabGuided")
        page.wait_for_selector("#main h2")
        self.assertEqual(page.locator(".sqleditor").count(), 0)             # SQL mode is gone from the screen
        page.click("#tabSql")
        page.wait_for_selector(".sqleditor .cm-editor")
        self.assertEqual(editor_text(page, "SELECT 'kept' AS word"), "SELECT 'kept' AS word")

    def test_at_phone_width_the_info_button_puts_the_panel_in_view(self):
        page = self.page("#guided/q01_gap_overview", viewport={"width": 400, "height": 640}, has_touch=True)
        self.assertTrue(page.locator("#panel").is_hidden())
        page.locator('#rail .q[data-qid="q10_pairs"] button.i').tap()           # the last question of the list
        page.wait_for_selector("#panel:not([hidden])")
        top, height = page.evaluate("[document.getElementById('panel').getBoundingClientRect().top, window.innerHeight]")
        self.assertTrue(0 <= top < height, "the panel's top is at %s of %s" % (top, height))
        self.assertIn("Q10", page.inner_text("#panel"))

    # The data line as the live site writes it, with the time the index was updated: longer than the fixture's.
    LIVE_DATA_LINE = "Data from 2026-11-16 to 2026-12-05 · index updated 12/6/2026, 3:04:05 AM"

    def header_layout(self, page):
        """(the header's children's tops, their bottoms, the page's width, its scroll width, the data line's client and scroll
        widths) with the live data line in the header."""
        page.evaluate("(text) => { document.getElementById('manifestInfo').textContent = text; }", self.LIVE_DATA_LINE)
        return page.evaluate("""() => {
          const boxes = [...document.querySelectorAll('header > *')].filter((e) => e.offsetWidth > 0).map((e) => e.getBoundingClientRect());
          const info = document.getElementById('manifestInfo');
          return [boxes.map((b) => b.top), boxes.map((b) => b.bottom), window.innerWidth, document.documentElement.scrollWidth,
                  info.clientWidth, info.scrollWidth];
        }""")

    def test_the_header_is_one_line_on_a_desktop_and_the_data_line_gives_way_with_its_text_as_its_title(self):
        page = self.page("#guided", viewport={"width": 1280, "height": 800})
        info = page.locator("#manifestInfo")
        self.assertEqual(info.get_attribute("title"), info.inner_text())          # the whole line, however much of it shows
        tops, bottoms, width, scroll_width, _, _ = self.header_layout(page)
        self.assertLess(max(tops), min(bottoms), "the header's parts share one line at 1280 px")
        self.assertLessEqual(scroll_width, width)

    def test_at_phone_width_the_header_wraps_and_shows_the_whole_data_line(self):
        page = self.page("#guided", viewport={"width": 400, "height": 640}, has_touch=True)
        tops, bottoms, width, scroll_width, info_width, info_scroll = self.header_layout(page)
        self.assertGreater(max(tops), min(bottoms), "the header wraps on a phone")
        self.assertLessEqual(scroll_width, width, "nothing is wider than the phone")
        self.assertLessEqual(info_scroll, info_width, "the data line is not cut off")

    def test_editing_the_sql_marks_a_result_out_of_date_and_switching_the_engine_does_not(self):
        page = self.page("#sql")
        page.wait_for_selector(".sqleditor .cm-editor")
        page.click(".sqleditor .cm-content")
        page.keyboard.insert_text("SELECT count(*) AS n FROM pair_quotes")
        page.click('[data-check="run"]')
        page.wait_for_selector('[data-check="results"] table', timeout=120_000)
        results, status = page.locator('[data-check="results"]'), page.locator('[data-check="status"]')

        def fresh():
            return "stale" not in (results.get_attribute("class") or "") and status.inner_text() == ""

        self.assertTrue(fresh())
        engine = page.get_by_role("group", name="Engine")
        engine.get_by_role("button", name="Athena").click()                   # R24: not a change of the result's inputs
        self.assertEqual(engine.get_by_role("button", name="Athena").get_attribute("aria-pressed"), "true")
        self.assertTrue(fresh(), (results.get_attribute("class"), status.inner_text()))
        engine.get_by_role("button", name="Auto").click()
        self.assertTrue(fresh())
        page.click(".sqleditor .cm-content")
        page.keyboard.press("ControlOrMeta+End")
        page.keyboard.type(" WHERE true")
        page.wait_for_function("document.querySelector('[data-check=results]').classList.contains('stale')", timeout=5000)
        self.assertIn("stale", results.get_attribute("class"))
        self.assertIn("changed since this result", status.inner_text())

    # -- SQL mode's guidance and the assistant's screens -------------------------------------------------------------------

    def sql_mode(self, **options):
        """A page in SQL mode once its editor, tables panel and checks are there."""
        page = self.page("#sql", **options)
        page.wait_for_selector(".sqleditor .cm-editor")
        page.wait_for_selector('[data-check="guide-tables"] [data-check="guide-table"]')
        return page

    def mounted(self, page):
        """How many of each part of SQL mode's guidance and assistant the page holds."""
        return {name: page.locator(selector).count() for name, selector in (
            ("tables panel", '[data-check="guide"]'), ("table list", '[data-check="guide-tables"]'),
            ("building blocks", '[data-check="guide-block"]'), ("start from a question", '[data-check="guide-start"]'),
            ("checks", '[data-check="checks"]'), ("ask box", '[data-check="assistant"]'), ("ask input", '[data-check="ask-input"]'),
            ("editor", ".sqleditor .cm-editor"))}

    def test_sql_mode_mounts_the_tables_panel_blocks_and_ask_box_once_and_again_after_a_tab_switch(self):
        page = self.sql_mode()
        expected = {"tables panel": 1, "table list": 1, "building blocks": 5, "start from a question": 1, "checks": 1, "ask box": 1,
                    "ask input": 1, "editor": 1}
        self.assertEqual(self.mounted(page), expected)
        self.assertGreaterEqual(page.locator('[data-check="guide-table"]').count(), 9)            # the nine tables
        self.assertTrue(page.locator("#rail [data-check=guide]").is_visible())                     # in the left slot
        for _ in range(2):
            page.click("#tabGuided")
            page.wait_for_selector("#main h2")
            self.assertEqual(page.locator('[data-check="assistant"]').count(), 0)
            page.click("#tabSql")
            page.wait_for_selector('[data-check="guide-tables"] [data-check="guide-table"]')
            page.wait_for_selector(".sqleditor .cm-editor")
            self.assertEqual(self.mounted(page), expected)                                         # no duplicates

    def test_the_checks_warn_about_a_large_table_without_a_date_condition(self):
        page = self.sql_mode()
        page.click(".sqleditor .cm-content")
        page.keyboard.insert_text("SELECT * FROM books")
        warning = page.locator('[data-check="checks"] li[data-level="warn"]', has_text="books has no date condition")
        warning.wait_for(timeout=5000)
        self.assertIn("Add date BETWEEN", warning.inner_text())

    ANSWER_ID = "20261203-" + "a" * 32

    def fake_assistant(self, page, sql, engine="both"):
        """/api/ask and /api/answer answered by the test (Playwright routes): the question gets an id, its answer is `sql`. The
        posted questions are kept in the list returned."""
        asked = []

        def ask(route):
            asked.append(json.loads(route.request.post_data))
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"id": self.ANSWER_ID}))

        def answer(route):
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "state": "done", "answer": {"sql": sql, "explanation": "Counts the rows.", "engine": engine}, "error": None,
                "model": "opus-5-5", "ms": 4200, "cost_usd": 0.04, "month_spent_usd": 1.5, "cap_usd": 50}))
        page.route(re.compile(r".*/api/ask$"), ask)
        page.route(re.compile(r".*/api/answer\?id=.*"), answer)
        return asked

    def test_an_answer_is_checked_in_the_browser_and_put_in_the_editor_with_the_range_it_needs(self):
        page = self.sql_mode()
        page.fill("#sql-from", "2026-11-23")                       # a data range that leaves out the answer's days
        page.fill("#sql-to", "2026-11-24")
        sql = "SELECT count(*) AS n FROM pair_quotes WHERE date BETWEEN '2026-11-20' AND '2026-11-21'"
        asked = self.fake_assistant(page, sql)
        page.fill('[data-check="ask-input"]', "How many quote rows on Nov 20 and 21?")
        page.click('[data-check="ask"]')
        verdict = page.locator('[data-check="ask-check"]')
        verdict.wait_for(timeout=60_000)
        self.assertEqual(verdict.inner_text(), "✓ Checked: it compiles")                         # DuckDB planned it on the views
        self.assertEqual([(a["question"], a["engine"]) for a in asked], [("How many quote rows on Nov 20 and 21?", "both")])
        self.assertEqual(editor_text(page), "")                                                     # not in the editor by itself
        page.click('[data-check="ask-put"]')
        self.assertEqual(editor_text(page, sql), sql)
        self.assertEqual((page.input_value("#sql-from"), page.input_value("#sql-to")), ("2026-11-20", "2026-11-24"))
        note = page.inner_text('[data-check="ask-put-note"]')
        self.assertIn("Undo brings back what was there", note)
        self.assertIn("The data range is now 2026-11-20 to 2026-11-24", note)

    def test_a_required_pair_not_chosen_shows_a_blank_in_the_sql_and_nothing_can_run(self):
        page = self.page("#guided/q02_gap_by_minute")
        blank = page.locator('[data-check="sql"] mark.blank')
        self.assertEqual(blank.all_inner_texts(), ["‹choose a pair›"] * blank.count())
        self.assertGreaterEqual(blank.count(), 1)
        self.assertIn("SELECT", page.inner_text('[data-check="sql"]'))                             # the query itself is shown
        copy = page.locator(".gsql button", has_text="Copy")
        for control in (page.locator('[data-check="run"]'), copy, page.locator('[data-check="open-sql"]'),
                        page.locator('[data-check="ask-plain"]')):
            self.assertTrue(control.is_disabled())
        self.assertEqual(page.inner_text('form [role="alert"]'), "Pair: a value is required")
        style = page.evaluate("getComputedStyle(document.querySelector('[data-check=sql] mark.blank')).outlineStyle")
        self.assertEqual(style, "dashed")
        page.select_option("#f-pair", "A")
        self.assertEqual(blank.count(), 0)
        self.assertIn("'A'", page.inner_text('[data-check="sql"]'))
        self.assertFalse(page.locator('[data-check="run"]').is_disabled())
        self.assertFalse(copy.is_disabled())
        self.assertEqual(page.inner_text('form [role="alert"]'), "")

    def test_a_question_with_an_engine_note_opens_in_sql_mode_on_athena(self):
        page = self.page("#guided/q08_market_activity")
        self.assertIn("too heavy for the browser", page.inner_text(".engine"))
        page.click('[data-check="open-sql"]')
        page.wait_for_selector(".sqleditor .cm-editor")
        engine = page.get_by_role("group", name="Engine")
        self.assertEqual(engine.get_by_role("button", name="Athena").get_attribute("aria-pressed"), "true")
        self.assertIn("Athena · your choice", page.locator(".sqlrun").inner_text())

    def test_the_sql_and_the_data_range_survive_a_reload(self):
        page = self.sql_mode()
        page.click(".sqleditor .cm-content")
        page.keyboard.insert_text("SELECT 'after a reload' AS word")
        page.fill("#sql-from", "2026-11-21")
        self.assertEqual(editor_text(page, "SELECT 'after a reload' AS word"), "SELECT 'after a reload' AS word")
        page.reload(wait_until="domcontentloaded")
        page.wait_for_function(page_check.READY, timeout=page_check.START_TIMEOUT_S * 1000)
        page.wait_for_selector(".sqleditor .cm-editor")
        self.assertEqual(editor_text(page, "SELECT 'after a reload' AS word"), "SELECT 'after a reload' AS word")
        self.assertEqual(page.input_value("#sql-from"), "2026-11-21")


if __name__ == "__main__":
    unittest.main()
