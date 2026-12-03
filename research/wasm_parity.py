"""The browser parity check: run every library query in DuckDB-WASM and in the laptop's DuckDB and compare the rows.

    python -m research.wasm_parity --source store --from 2026-11-24 --to 2026-11-26
    python -m research.wasm_parity --source store --only q01,q05 --wasm wasm-latest

The research page runs the library in the browser with DuckDB-WASM, and its numbers must equal the laptop's (design
6.6). DuckDB-WASM runs here in Node (its blocking build, tools/wasm/run_queries.mjs, which fills each query with the
page's own js/library.js and builds the views the way the page does); the laptop side is `library.run`. Both fill the
defaults the way research/check_engines.py does: `from` and `to` are the two days given (the first and last day with
results when not given), a required pair filter is the pair with most pair_quotes rows in that range. Rows are compared
as text in the form of check_engines.normalize (NULL is "", a decimal keeps its scale), cell by cell and in order,
since every query fixes its order.

`--source` is a local store folder with curated/manifest.json (python -m recorder.compact --manifest-only writes it).
`--wasm` is the candidate to run, an alias of tools/wasm/package.json (wasm-stable, wasm-latest); without it the one
whose version is DUCKDB_WASM in infra/site/js/versions.js. It needs node and `npm install` in tools/wasm.

Prints the versions compared, one line per query, `q01_gap_overview  OK  57 rows` or `q03_opportunities  DIFF 3 of 57
rows` followed by the first three differences (row numbers count from 1), and last how many queries match. A match with
no rows at all reads `OK  0 rows (empty in both)`: it agrees but proves little. A query that fails in either engine, or
cannot be filled, is an ERROR line and the check goes on. Exit code 0 when every query matches, 1 when any does not, 2
when the check cannot start.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys

import duckdb

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from analysis.data import open_data  # noqa: E402
from research import library  # noqa: E402
from research.check_engines import (SHOWN, _date, _error_text, _row_text, _rows_text,  # noqa: E402
                                    _short, busiest_pair, compare)
from research.query import NO_DAYS  # noqa: E402

WASM_DIR = os.path.join(ROOT, "tools", "wasm")
TIMEOUT_S = 600


class WasmError(RuntimeError):
    """DuckDB-WASM could not be run at all (no node, no packages, a crash); the message says why."""


def _node(args):
    """The JSON that `node run_queries.mjs` prints for `args`."""
    node = shutil.which("node")
    if not node:
        raise WasmError("node is not installed")
    if not os.path.isdir(os.path.join(WASM_DIR, "node_modules")):
        raise WasmError("tools/wasm has no node_modules: run npm install there")
    done = subprocess.run([node, os.path.join(WASM_DIR, "run_queries.mjs"), *args], capture_output=True, text=True,
                          timeout=TIMEOUT_S)
    if done.returncode != 0:
        reason = done.stderr.strip().splitlines()
        raise WasmError(reason[0].removeprefix("error: ") if reason else "node exited with %d" % done.returncode)
    return json.loads(done.stdout)


def wasm_versions(alias=None):
    """{"wasm": "1.32.0", "duckdb": "v1.4.3"}: the package and the DuckDB it wraps (of `alias`, or of the version
    the page loads)."""
    return _node((["--wasm", alias] if alias else []) + ["--version"])


def run_wasm(source, from_date, to_date, ids, alias=None):
    """{query id: {"columns", "rows"} or {"error"}} of the queries `ids` (all when None) on the store `source` in
    DuckDB-WASM, rows as text."""
    return _node((["--wasm", alias] if alias else []) + [source, from_date, to_date] + ([",".join(ids)] if ids else []))


def _describe(diff, columns):
    """One line about a difference: the cells that differ, or which engine has no such row."""
    i, d, w = diff
    if not d or not w:
        return "row %d  %s missing; %s %s" % (i + 1, "duckdb" if not d else "wasm", "wasm" if not d else "duckdb",
                                              _row_text(w or d))
    cells = ["%s: duckdb %s, wasm %s" % (columns[j], _short(x), _short(y))
             for j, (x, y) in enumerate(zip(d, w)) if x != y]
    return "row %d (%s)  %s" % (i + 1, _short(d[0]), "; ".join(cells))


def _laptop(query, from_date, to_date, data, con):
    """(columns, rows) of the query on the laptop's DuckDB, filled as check_engines fills it."""
    names = {p.name for p in query.params}
    values = {"from": from_date, "to": to_date}
    for p in query.params:
        if p.kind == "pair" and p.default == "":
            library.views(con, data, from_date, to_date, tables=("pair_quotes",))
            values[p.name] = busiest_pair(con, from_date, to_date)
    return library.run(query, {k: v for k, v in values.items() if k in names}, data, con)


def _check_one(query, theirs, from_date, to_date, data, con):
    """The line(s) printed for one query and whether it matches."""
    if "error" in theirs:
        return ["%s  ERROR  wasm: %s" % (query.id, theirs["error"])], False
    try:
        columns, rows = _laptop(query, from_date, to_date, data, con)
    except Exception as e:                      # one query failing must not stop the others
        return ["%s  ERROR  duckdb: %s" % (query.id, _error_text(e, []))], False
    if [c.lower() for c in columns] != [c.lower() for c in theirs["columns"]]:
        return ["%s  DIFF columns differ" % query.id, "  duckdb: %s" % ", ".join(columns),
                "  wasm: %s" % ", ".join(theirs["columns"])], False
    diffs = compare(rows, theirs["rows"])
    total = max(len(rows), len(theirs["rows"]))
    if diffs:
        return (["%s  DIFF %d of %s" % (query.id, len(diffs), _rows_text(total))]
                + ["  " + _describe(diff, columns) for diff in diffs[:SHOWN]]), False
    return ["%s  OK  %s%s" % (query.id, _rows_text(total), " (empty in both)" if total == 0 else "")], True


def main(argv=None, run_wasm=run_wasm, versions=wasm_versions):
    """Run the check. `run_wasm(source, from, to, ids, alias)` and `versions(alias)` are DuckDB-WASM's side (the Node
    script by default); the arguments exist so tests can run without node."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", required=True, help="local store folder with curated/manifest.json")
    ap.add_argument("--from", dest="from_date", type=_date, metavar="DATE",
                    help="first day (default: the first with results)")
    ap.add_argument("--to", dest="to_date", type=_date, metavar="DATE",
                    help="last day (default: the last with results)")
    ap.add_argument("--only", metavar="Q01,Q05", help="query ids to check, comma-separated (default: every query)")
    ap.add_argument("--wasm", metavar="ALIAS",
                    help="candidate in tools/wasm/package.json (default: DUCKDB_WASM of versions.js)")
    args = ap.parse_args(argv)
    if not os.path.isdir(args.source):
        print("error: --source must be a local store folder", file=sys.stderr)
        return 2
    try:
        queries = ([library.load(qid.strip()) for qid in args.only.split(",") if qid.strip()]
                   if args.only else library.load_all())
        data = open_data(args.source, None, *NO_DAYS, None, None)
        first, last = library.data_dates(data)
        from_date, to_date = args.from_date or first, args.to_date or last
        if from_date > to_date:
            raise ValueError("--from %s is after --to %s" % (from_date, to_date))
        if not queries:
            raise ValueError("no queries to check")
        wasm = run_wasm(args.source, from_date, to_date, [q.id for q in queries] if args.only else None, args.wasm)
        engines = versions(args.wasm)
    except (FileNotFoundError, ValueError, WasmError, subprocess.TimeoutExpired) as e:
        print("error: %s" % e, file=sys.stderr)
        return 2
    print("DuckDB-WASM %s (DuckDB %s) against the laptop's DuckDB %s" % (engines["wasm"], engines["duckdb"],
                                                                         duckdb.__version__))
    con = duckdb.connect()
    matching = 0
    try:
        for query in queries:
            lines, ok = _check_one(query, wasm[query.id], from_date, to_date, data, con)
            print("\n".join(lines))
            matching += ok
    finally:
        con.close()
    print("%d of %d queries match" % (matching, len(queries)))
    return 0 if matching == len(queries) else 1


if __name__ == "__main__":
    sys.exit(main())
