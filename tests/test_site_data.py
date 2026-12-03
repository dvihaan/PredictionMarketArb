"""Tests for research/site_data/: the table and column descriptions the research page's SQL panel, its autocomplete
and the plain-English assistant's prompt all read (docs/RESEARCH_PAGE_DESIGN.md 6.4).

    .venv/bin/python -m unittest tests.test_site_data -v
"""
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tests.test_infra import resources  # noqa: E402  (the stack's CloudFormation YAML loader)

TABLES_JSON = os.path.join(ROOT, "research", "site_data", "tables.json")
LARGE = {"pair_quotes", "trades", "coverage", "books"}


def family(glue_type):
    """The type family of a Glue or DuckDB type name, so 'bigint' and 'BIGINT' (or 'int64') agree."""
    t = glue_type.strip().lower()
    if t.startswith("array"):
        return "array"
    return {"bigint": "int", "int64": "int", "integer": "int", "int": "int",
            "double": "float", "float64": "float", "float": "float",
            "string": "string", "varchar": "string", "boolean": "bool", "bool": "bool"}.get(t, t)


def glue_tables():
    """{table name: {"columns": [(name, type)], "partitions": [(name, type)]}} from infra/stack.yaml."""
    out = {}
    for res in resources().values():
        if res["Type"] != "AWS::Glue::Table":
            continue
        t = res["Properties"]["TableInput"]
        out[t["Name"]] = {
            "columns": [(c["Name"], c["Type"]) for c in t["StorageDescriptor"]["Columns"]],
            "partitions": [(c["Name"], c["Type"]) for c in t.get("PartitionKeys", [])]}
    return out


def load_tables():
    with open(TABLES_JSON, encoding="utf-8") as f:
        return json.load(f)["tables"]


class TablesJsonTest(unittest.TestCase):
    def test_stack_has_the_nine_tables(self):
        self.assertEqual(set(glue_tables()),
                         {"books", "trades", "coverage", "pair_quotes", "pairs", "daily_quality", "episodes",
                          "maker_fills_baseline", "maker_fills_live"})

    def test_tables_json_covers_glue(self):
        tables = load_tables()
        glue, doc = glue_tables(), {t["name"]: t for t in tables}
        self.assertEqual(len(tables), len(glue), "tables.json must have exactly one entry per Glue table")
        self.assertEqual(len(tables), 9)
        self.assertEqual(set(doc), set(glue), "tables.json must name exactly the Glue tables")
        for name, g in glue.items():
            t = doc[name]
            with self.subTest(table=name):
                self.assertTrue(t["description"].strip(), "table description is empty")
                self.assertEqual(t["partitions"], [p for p, _ in g["partitions"]])
                self.assertEqual(t["size"], "large" if name in LARGE else "small")
                names = [c["name"] for c in t["columns"]]
                self.assertEqual(len(names), len(set(names)), "a column is listed twice")
                want = dict(g["columns"] + g["partitions"])      # partition keys are queryable columns too
                self.assertEqual(set(names), set(want), "tables.json columns differ from the Glue table")
                for c in t["columns"]:
                    with self.subTest(table=name, column=c["name"]):
                        self.assertEqual(family(c["type"]), family(want[c["name"]]))
                        self.assertTrue(c["description"].strip(), "column description is empty")

    def test_descriptions_are_plain_text(self):
        for t in load_tables():
            for label, text in [(t["name"], t["description"])] + [(f"{t['name']}.{c['name']}", c["description"])
                                                                   for c in t["columns"]]:
                with self.subTest(item=label):
                    self.assertEqual(text, text.strip())
                    self.assertNotIn("\n", text)
                    self.assertNotRegex(text.lower(), r"https?://|s3://|\.amazonaws\.com|password|bucket")


if __name__ == "__main__":
    unittest.main()
