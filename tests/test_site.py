"""Tests for the research page's JavaScript (infra/site/js/): runs the node suite in infra/site/test/.

    .venv/bin/python -m unittest tests.test_site -v

The suite needs only node (no packages). It compares the JavaScript parser with this repository's Python parser on
every file of research/queries/: the parsed files are written to a temporary JSON file whose path goes to node in the
environment variable PY_PARSE_JSON (without it that comparison is skipped, so `node --test infra/site/test/` also
runs alone).
"""
import dataclasses
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from research import library  # noqa: E402

NODE = shutil.which("node")


def parsed_library():
    """{file name: the parsed query without its path} for every file of research/queries/, as plain JSON values."""
    out = {}
    for q in library.load_all():
        fields = dataclasses.asdict(q)
        del fields["path"]
        out[os.path.basename(q.path)] = fields
    return out


@unittest.skipUnless(NODE, "node is not installed")
class SiteJsTest(unittest.TestCase):
    def test_node_suite(self):
        with tempfile.TemporaryDirectory() as tmp:
            parsed = os.path.join(tmp, "parsed.json")
            with open(parsed, "w", encoding="utf-8") as f:
                json.dump(parsed_library(), f, ensure_ascii=False)
            result = subprocess.run([NODE, "--test", os.path.join("infra", "site", "test") + os.sep], cwd=ROOT,
                                    env=dict(os.environ, PY_PARSE_JSON=parsed), capture_output=True, text=True,
                                    timeout=300)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
