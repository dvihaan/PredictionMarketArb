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


def outcome(qid, engine="browser", rows=3, digest="ab" * 32, seconds=1.234, heap=42_100_000, download=12_400_000):
    return page_check.Outcome(id=qid, engine=engine, row_count=rows, hash=digest, seconds=seconds, heap_bytes=heap,
                              download_bytes=download)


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
                         "q01_gap_overview  browser  3 rows  " + "ab" * 6 + "  1.23 s  heap 42.10 MB  download 12.40 MB")
        self.assertIn("  1 row  ", page_check.format_line(outcome("q01_gap_overview", rows=1)))
        self.assertIn("  0 rows  ", page_check.format_line(outcome("q01_gap_overview", rows=0)))
        self.assertTrue(page_check.format_line(outcome("q03_opportunities", engine="athena")).startswith(
            "q03_opportunities  athena  "))

    def test_the_summary(self):
        done = [outcome("q01", seconds=1.0, heap=10_000_000, download=1_000_000),
                outcome("q02", seconds=2.5, heap=30_000_000, download=3_000_000)]
        self.assertEqual(page_check.format_summary(done, 3),
                         "2 of 3 queries ran  total 3.50 s  peak heap 30.00 MB  downloaded 4.00 MB")

    def test_main_prints_each_line_then_the_summary(self):
        cmd = Command()
        code, out, err = cmd.run("--url", URL, "--only", "q01,q10")
        self.assertEqual(code, 0, err)
        lines = out.splitlines()
        self.assertEqual(len(lines), 3, out)
        self.assertTrue(lines[0].startswith("q01_gap_overview  browser  3 rows  "), lines)
        self.assertTrue(lines[1].startswith("q10_pairs  browser  "), lines)
        self.assertEqual(lines[2], "2 of 2 queries ran  total 2.47 s  peak heap 42.10 MB  downloaded 24.80 MB")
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
        self.assertEqual(lines[2], "1 of 2 queries ran  total 1.23 s  peak heap 42.10 MB  downloaded 12.40 MB")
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
                                            "seconds": 1.234, "peak_heap_bytes": 42_100_000, "download_bytes": 12_400_000}])
        self.assertEqual((data["ran"], data["of"]), (1, 1))
        self.assertNotIn(URL, json.dumps(data))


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
                self.assertEqual([c.lower() for c in got.columns], [c.lower() for c in columns])
                self.assertEqual(got.rows, rows)
                self.assertEqual(got.row_count, len(rows))
                self.assertEqual(got.hash, page_check.rows_hash(rows))
                self.assertGreater(got.seconds, 0)
                self.assertGreater(got.heap_bytes, 1_000_000)               # a page's JS heap is megabytes
                self.assertGreater(got.download_bytes, 0, "the Parquet files fetched for the run should be counted")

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
            self.assertRegex(line, r"^%s  browser  [1-9][0-9]* rows?  %s  [0-9.]+ s  heap [0-9.]+ MB  download [0-9.]+ MB$"
                             % (query.id, expected[:12]))
        self.assertRegex(lines[2], r"^2 of 2 queries ran  total [0-9.]+ s  peak heap [0-9.]+ MB  downloaded [0-9.]+ MB$")
        self.assertEqual([q["hash"] for q in data["queries"]],
                         [page_check.rows_hash(self.laptop(library.load(q))[1]) for q in ("q01", "q10")])

    # -- things of the page that only a browser shows ----------------------------------------------------------------------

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
        self.assertIn("stale", results.get_attribute("class"))
        self.assertIn("changed since this result", status.inner_text())


if __name__ == "__main__":
    unittest.main()
