"""Tests for infra/site_bundle.py: the folder the page and the query library are published from.

    .venv/bin/python -m unittest tests.test_site_bundle -v
"""
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "infra", "site_bundle.py")
spec = importlib.util.spec_from_file_location("site_bundle", SCRIPT)
site_bundle = importlib.util.module_from_spec(spec)
spec.loader.exec_module(site_bundle)

QUERY = """\
-- Q%(n)d. %(title)s
-- asks: A question.
-- why: A reason.
-- row: one pair
-- data: pairs
-- caveats: none
-- engines: both
-- short: %(short)s
-- group: Quotes
-- tests: none
-- param from: date | From | default: last
-- param to: date | To | default: last

SELECT p.pair_id FROM pairs p WHERE p.date BETWEEN {{from}} AND {{to}} ORDER BY 1
"""


def walk(folder):
    """Every file under the folder, as a sorted list of paths relative to it, with "/" separators."""
    found = []
    for here, _, names in os.walk(folder):
        for name in names:
            found.append(os.path.relpath(os.path.join(here, name), folder).replace(os.sep, "/"))
    return sorted(found)


def write(root, relative, text="x"):
    path = os.path.join(root, *relative.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


# An account id is a run of exactly 12 digits: a longer run, such as a table of numbers in a vendor file, is not one.
ACCOUNT_ID = r"(?<![0-9])[0-9]{12}(?![0-9])"


class AccountIdPatternTest(unittest.TestCase):
    """The bundle's secret guard must still find an account id (a positive control), and must not mistake other digits for one."""

    def test_matches_a_12_digit_id_wherever_it_stands(self):
        pattern = re.compile(ACCOUNT_ID)
        for text in ("123456789012", "arn:aws:iam::123456789012:role/x", "id=123456789012;", "x 123456789012\n"):
            with self.subTest(text):
                self.assertIsNotNone(pattern.search(text))

    def test_does_not_match_longer_or_shorter_runs_of_digits(self):
        pattern = re.compile(ACCOUNT_ID)
        for text in ("1796353593078", "888888888888888888", "12345678901", "1234 5678 9012", ""):
            with self.subTest(text):
                self.assertIsNone(pattern.search(text))


class RealBundleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = os.path.join(cls.tmp.name, "bundle")
        cls.written = site_bundle.build(cls.out)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_bundle_layout(self):
        queries = sorted(n for n in os.listdir(os.path.join(ROOT, "research", "queries")) if n.endswith(".sql"))
        self.assertEqual(len(queries), 12)
        expected = ["index.html", "login.html", "library/index.json"] + ["library/" + n for n in queries]
        site_data = os.path.join(ROOT, "research", "site_data")
        if os.path.isdir(site_data):
            expected += ["library/" + n for n in os.listdir(site_data) if n.endswith(".json")]
        for folder in ("js", "vendor"):               # copied whole when they exist
            here = os.path.join(ROOT, "infra", "site", folder)
            if os.path.isdir(here):
                expected += [folder + "/" + n for n in walk(here)]
        self.assertEqual(walk(self.out), sorted(expected))
        self.assertEqual(self.written, sorted(expected))

    def test_files_are_copied_unchanged(self):
        for name in ("index.html", "login.html"):
            with self.subTest(name), open(os.path.join(ROOT, "infra", "site", name), "rb") as a, \
                    open(os.path.join(self.out, name), "rb") as b:
                self.assertEqual(a.read(), b.read())
        with open(os.path.join(ROOT, "research", "queries", "q01_gap_overview.sql"), "rb") as a, \
                open(os.path.join(self.out, "library", "q01_gap_overview.sql"), "rb") as b:
            self.assertEqual(a.read(), b.read())

    def index(self):
        with open(os.path.join(self.out, "library", "index.json"), encoding="utf-8") as f:
            return json.load(f)

    def test_index_entries(self):
        entries = self.index()["queries"]
        self.assertEqual(entries[0], {
            "id": "q01_gap_overview", "file": "q01_gap_overview.sql", "title": "Q1. Gap overview per pair",
            "short": "Gap overview", "group": "Taker gaps", "tests": "claim 1"})
        self.assertEqual([e["file"] for e in entries],
                         sorted(n for n in os.listdir(os.path.join(ROOT, "research", "queries"))
                                if n.endswith(".sql")))
        self.assertEqual([e["id"] + ".sql" for e in entries], [e["file"] for e in entries])

    def test_engine_notes_of_the_real_repository(self):
        # the two questions too heavy for the browser are noted "athena"; no other question is
        noted = {e["id"]: e["engine_note"] for e in self.index()["queries"] if "engine_note" in e}
        self.assertEqual(noted, {"q06_moves_first": "athena", "q08_market_activity": "athena"})

    def test_no_secret_in_bundle(self):
        patterns = [re.compile(p) for p in (ACCOUNT_ID, r"cloudfront\.net", r"s3://", r"amazonaws\.com")]
        for relative in walk(self.out):
            if not relative.endswith((".html", ".js", ".css", ".json", ".sql", ".svg", ".txt", ".md")):
                continue
            with open(os.path.join(self.out, *relative.split("/")), encoding="utf-8") as f:
                text = f.read()
            for pattern in patterns:
                with self.subTest(relative, pattern=pattern.pattern):
                    self.assertIsNone(pattern.search(text))


class FakeRootTest(unittest.TestCase):
    """A made-up repository: what the real one will hold once the page's scripts and site data exist."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "repo")
        self.out = os.path.join(self.tmp.name, "out")
        write(self.root, "infra/site/index.html")
        write(self.root, "infra/site/login.html")
        write(self.root, "research/queries/q01_first.sql",
              QUERY % {"n": 1, "title": "First é", "short": "First"})
        write(self.root, "research/queries/q02_second.sql",
              QUERY % {"n": 2, "title": "Second", "short": "Two words"})

    def build(self):
        return site_bundle.build(self.out, self.root)

    def test_minimal_repository(self):
        # no js/, vendor/ or research/site_data/ yet
        written = self.build()
        self.assertEqual(written, ["index.html", "library/index.json", "library/q01_first.sql",
                                   "library/q02_second.sql", "login.html"])
        self.assertEqual(walk(self.out), written)

    def test_an_empty_site_data_folder(self):
        os.makedirs(os.path.join(self.root, "research", "site_data"))
        self.assertEqual(len(self.build()), 5)

    def test_scripts_vendor_files_and_site_data_are_copied(self):
        write(self.root, "infra/site/js/app.js", "app")
        write(self.root, "infra/site/js/deep/more.js", "more")
        write(self.root, "infra/site/vendor/duckdb/duckdb.wasm", "wasm")
        write(self.root, "infra/site/js/.DS_Store", "junk")
        write(self.root, "research/site_data/claims.json", "{}")
        write(self.root, "research/site_data/other.json", "[]")
        write(self.root, "research/site_data/.DS_Store", "junk")
        written = self.build()
        self.assertEqual(written, [
            "index.html", "js/app.js", "js/deep/more.js", "library/claims.json", "library/index.json",
            "library/other.json", "library/q01_first.sql", "library/q02_second.sql", "login.html",
            "vendor/duckdb/duckdb.wasm"])
        self.assertEqual(walk(self.out), written)
        with open(os.path.join(self.out, "library", "claims.json"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "{}")

    def test_index_json_text_and_order(self):
        self.build()
        with open(os.path.join(self.out, "library", "index.json"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn('"title": "Q1. First é"', text)               # the letter itself, not an escape
        self.assertTrue(text.startswith('{\n "queries": [\n  {\n   "id": "q01_first",'), text)
        self.assertEqual([e["short"] for e in json.loads(text)["queries"]], ["First", "Two words"])

    def test_engine_notes_become_engine_note_on_the_named_queries(self):
        write(self.root, "research/site_data/engine_notes.json", '{"q02_second": "athena"}')
        self.build()
        with open(os.path.join(self.out, "library", "index.json"), encoding="utf-8") as f:
            first, second = json.load(f)["queries"]
        self.assertNotIn("engine_note", first)
        self.assertEqual(second["engine_note"], "athena")
        self.assertTrue(os.path.exists(os.path.join(self.out, "library", "engine_notes.json")))

    def test_engine_notes_naming_an_unknown_query_fail(self):
        write(self.root, "research/site_data/engine_notes.json", '{"q05_nothing": "athena"}')
        with self.assertRaises(ValueError) as ctx:
            self.build()
        self.assertIn("q05_nothing", str(ctx.exception))

    def test_an_engine_note_the_page_does_not_know_fails(self):
        # the page sends a query to Athena only for exactly "athena": a typo would silently put it back in the browser
        for note in ('"Athena"', '"athena "', '"browser"', '""', "null", "1"):
            with self.subTest(note):
                write(self.root, "research/site_data/engine_notes.json", '{"q02_second": %s}' % note)
                with self.assertRaises(ValueError) as ctx:
                    self.build()
                self.assertIn("q02_second", str(ctx.exception))
                self.assertIn("'athena'", str(ctx.exception))

    def test_a_query_without_the_page_keys_fails(self):
        write(self.root, "research/queries/q03_third.sql",
              (QUERY % {"n": 3, "title": "Third", "short": "Third"}).replace("-- group: Quotes\n", ""))
        with self.assertRaises(ValueError) as ctx:
            self.build()
        self.assertIn("q03_third", str(ctx.exception))
        self.assertIn("group", str(ctx.exception))


class CommandTest(unittest.TestCase):
    def test_command_builds_the_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "bundle")
            done = subprocess.run([sys.executable, SCRIPT, out], capture_output=True, text=True)
            self.assertEqual((done.returncode, done.stderr), (0, ""))
            self.assertEqual(done.stdout.split(), walk(out))

    def test_command_needs_one_argument(self):
        for argv in ([], ["a", "b"]):
            with self.subTest(argv):
                done = subprocess.run([sys.executable, SCRIPT] + argv, capture_output=True, text=True)
                self.assertEqual(done.returncode, 2)
                self.assertIn("usage", done.stderr)


if __name__ == "__main__":
    unittest.main()
