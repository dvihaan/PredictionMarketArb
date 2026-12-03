"""The query library on a laptop: run a library query over the published results, or lint the library.

    python -m research.query q01                                    # source from PMA_URL (and PMA_PASSWORD)
    python -m research.query q02 --set pair=KXTIME-26-ZOH --set from=2026-11-25 --set to=2026-11-25
    python -m research.query q01 --sql                              # the filled SQL only, to paste into Athena
    python -m research.query q03 --source data/raw-local --csv q03.csv
    python -m research.query --lint                                 # every file: problems and encoded length

The source and password are as for `python -m analysis.run`: --source (a web address, s3://bucket or a local store
directory) or PMA_URL, and PMA_PASSWORD for a web address. Remote files are cached (--cache DIR; see analysis/data.py)
and only those the query's views need are fetched. Filters not given with --set take their defaults
(research/library.py).

Prints the columns, up to 50 rows and the row count; --csv FILE writes every row. Exit code 2 for a filter value or
query id that cannot be used, no source or password, or a DuckDB error; 1 for lint problems. Error messages have the
source's address, its host or bucket and the password blanked out (a DuckDB file error can name the cache folder,
which is named after the host).
"""
import argparse
import csv
import os
import re
import sys

import duckdb

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from analysis.data import open_data  # noqa: E402
from research import library  # noqa: E402

SHOWN = 50
# open_data builds its own views over every file in the range it is given, downloading them. The library builds
# the views a query needs, so open with a range that holds no day (from after to): only the manifest is read.
NO_DAYS = ("9999-12-31", "0000-01-01")
ACCOUNT_ID = re.compile(r"(?<![0-9])[0-9]{12}(?![0-9])")
S3_ADDRESS = re.compile(r"s3://\S+")
SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://([^/]*)")      # a web or s3 address; its group is the host or bucket


def scrub(text, secrets):
    """`text` without any of the `secrets`, any s3:// address or any 12-digit account number."""
    for secret in sorted((s for s in secrets if s), key=len, reverse=True):
        text = text.replace(secret, "***")
    return ACCOUNT_ID.sub("***", S3_ADDRESS.sub("s3://***", text))


def source_secrets(source):
    """What a source address gives away: itself and, for a web or s3 address, its host or bucket (a local path has
    neither, and stays readable; no source gives nothing)."""
    m = SCHEME.match(source or "")
    return [source, m.group(1)] if m else []


def _cell(value):
    return "" if value is None else str(value)


def _print_table(columns, rows):
    cells = [[_cell(v) for v in row] for row in rows]
    widths = [max([len(name)] + [len(row[i]) for row in cells]) for i, name in enumerate(columns)]

    def line(values):
        return "  ".join(v.ljust(w) for v, w in zip(values, widths)).rstrip()

    print(line(columns))
    print(line(["-" * w for w in widths]))
    for row in cells:
        print(line(row))


def _lint(qid, folder):
    """Lint one file or all of them, printing each one's encoded length and problems; 1 if any has a problem."""
    stems = [qid] if qid else sorted(n[:-4] for n in os.listdir(folder) if n.endswith(".sql"))
    bad = 0
    for stem in stems:
        try:
            query = library.load(stem, folder)
        except (FileNotFoundError, ValueError) as e:          # a header that does not parse, or no such file
            print("%s:\n  - %s" % (stem, e))
            bad += 1
            continue
        problems = library.lint(query)
        print("%s: %d characters encoded" % (query.id, library.encoded_length(query.body)))
        for problem in problems:
            print("  - %s" % problem)
        bad += bool(problems)
    print("%d file%s, %d with problems" % (len(stems), "" if len(stems) == 1 else "s", bad))
    return 1 if bad else 0


def main(argv=None, folder=library.QUERIES_DIR):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("qid", nargs="?", help="query file stem or prefix: q01, q07a, q01_gap_overview")
    ap.add_argument("--set", action="append", default=[], metavar="NAME=VALUE", help="a filter value (repeatable)")
    ap.add_argument("--source", help="web address, s3://bucket or local store directory (default: PMA_URL)")
    ap.add_argument("--cache", help="download cache directory for a remote source")
    ap.add_argument("--sql", action="store_true", help="print the filled SQL only; run nothing")
    ap.add_argument("--csv", metavar="FILE", help="also write every row to this CSV file")
    ap.add_argument("--lint", action="store_true",
                    help="lint every library file (or just QID), printing each body's encoded length")
    args = ap.parse_args(argv)
    if not args.qid and not args.lint:
        ap.error("give a query id (q01) or --lint")
    values = {}
    for item in args.set:
        name, equals, value = item.partition("=")
        if not equals or not name:
            ap.error("--set needs name=value, not %r" % item)
        values[name] = value
    if args.lint:
        return _lint(args.qid, folder)
    secrets = source_secrets(args.source) + source_secrets(os.environ.get("PMA_URL")) + [os.environ.get("PMA_PASSWORD")]
    try:
        query = library.load(args.qid, folder)
        data = open_data(args.source, None, *NO_DAYS, args.cache)
        if args.sql:
            print(library.filled(query, values, data)[0])
            return 0
        columns, rows = library.run(query, values, data)
    except (FileNotFoundError, ValueError, duckdb.Error, SystemExit) as e:
        # a FillError is a ValueError; open_data stops with SystemExit(message) for no source or no password
        print("error: %s" % scrub(str(e), secrets), file=sys.stderr)
        return 2
    _print_table(columns, rows[:SHOWN])
    print("%d row%s%s" % (len(rows), "" if len(rows) == 1 else "s",
                          " (the first %d shown)" % SHOWN if len(rows) > SHOWN else ""))
    if args.csv:
        with open(args.csv, "w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(columns)
            writer.writerows(rows)
    return 0


if __name__ == "__main__":
    sys.exit(main())
