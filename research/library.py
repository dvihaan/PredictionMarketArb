"""The query library: research questions as readable SQL files, parsed and filled here.

Each file in research/queries/ is a header of `--` comment lines (what the question asks, which blanks it has) and then
the query, with `{{name}}` blanks standing for whole values. The page's JavaScript parses and fills the same way
(research/fill_cases.json is run by both test suites).

    q = load("q01")                                    # by file stem or prefix: "q01_gap_overview", "q01", "q07a"
    defaults = resolve_defaults(q, "2026-11-30")       # {"from": "2026-11-24", "to": "2026-11-30", ...}
    sql = fill(q, defaults, ("2026-11-24", "2026-11-30"), pairs={"KXTIME-26-ZOH"}, families={"oscars"})

Header grammar:
    -- Q<id>. <title>                                      line 1; the title keeps everything after "-- "
    -- <key>: <value>                                      key: asks, why, row, data, caveats, engines, and the
                                                           page's short, group, tests (see GROUPS and CLAIMS)
    --   <more>                                            "--" and two or more spaces continue the previous value
    -- param <name>: <type> | <label> | default: <value>   type: date, number(lo, hi), choice(a, b, ...), pair,
                                                           family, text; an empty default makes the filter required,
                                                           except for text, whose empty default is the empty string
The header ends at the first line that does not start with "--"; the body is the rest without surrounding blank lines.
A header line that fits none of these forms is an error (a typo there would otherwise vanish silently).

Filling (every value is checked; a FillError names the filter by its label):
    date     YYYY-MM-DD, a real day within `dates` (first and last day with results); defaults "last", "last - N"
    number   a plain decimal in [lo, hi]; written as an integer when whole (1), else Python repr (0.5)
    choice   one of the listed values            pair / family   "all" or a member of the given set, but a pair or
                                                                 family with an empty default needs one: "all" fails
    text     free text without ";"
    All but numbers are written as '...' with single quotes doubled. A "from" date after "to" fails. A value that is
    not given takes the param's default (a date default is never before the first day with results: it is clamped);
    unknown names and missing required values fail. A value that is given is never clamped.

Running (DuckDB, over the published results; the page does the same in the browser):
    views(con, data, from_date, to_date)    one view per Glue table name over the manifest's Parquet files: the small
                                            tables over all days, the large ones over [from, to] only (date and venue
                                            are text, as in Athena)
    run(q, {"from": "2026-11-25"}, data)    -> (columns, rows); `data` is analysis.data.open_data(...)
    lint(q)                                 -> problems, [] when the file follows the portability rules (design 5.4)
    python -m research.query q01 --set from=2026-11-25     the same from a laptop (research/query.py)
"""
import contextlib
import dataclasses
import datetime
import json
import os
import re
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
QUERIES_DIR = os.path.join(ROOT, "research", "queries")

META_KEYS = ("asks", "why", "row", "data", "caveats", "engines", "short", "group", "tests")

# What the page's question list needs besides the title (lint requires all three): a name of one to three words, the
# topic the question is listed under, and which research claim it tests.
GROUPS = ("Taker gaps", "Quotes", "Maker", "Activity and data")
CLAIMS = ("claim 1", "claim 2", "both", "none")

TITLE = re.compile(r"-- (Q[0-9A-Za-z]+\. .+)")
META_LINE = re.compile(r"-- ([a-z]+):\s*(.*)")
CONTINUATION = re.compile(r"--  +(.*)")
PARAM_LINE = re.compile(r"-- param ([A-Za-z_][A-Za-z0-9_]*):\s*(.*)")
DEFAULT = re.compile(r"default:\s*(.*)")
NUMBER_TYPE = re.compile(r"number\(\s*([^,()]+?)\s*,\s*([^,()]+?)\s*\)")
CHOICE_TYPE = re.compile(r"choice\((.*)\)")
LAST_DEFAULT = re.compile(r"last(?:\s*-\s*([0-9]+))?")
DATE_VALUE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
NUMBER_VALUE = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)")
BLANK = re.compile(r"\{\{([A-Za-z_][A-Za-z0-9_]*)\}\}")


class FillError(ValueError):
    """A filter value that cannot be used; the message names the filter by its label."""


@dataclasses.dataclass
class Param:
    name: str
    kind: str                      # date | number | choice | pair | family | text
    label: str
    default: str                   # a text param's "" fills as ''; for every other type "" means a value is required
    choices: tuple[str, ...] = ()
    lo: float | None = None
    hi: float | None = None


@dataclasses.dataclass
class Query:
    id: str                        # the file stem
    title: str
    meta: dict[str, str]           # asks, why, row, data, caveats, engines, short, group, tests
    params: list[Param]
    body: str
    path: str


# ---- parsing ---------------------------------------------------------------------------------------------------

def _parse_param(name, spec, line):
    parts = [p.strip() for p in spec.split("|")]
    if len(parts) != 3:
        raise ValueError("param %s needs '<type> | <label> | default: <value>': %r" % (name, line))
    kind_text, label, default_text = parts
    m = DEFAULT.fullmatch(default_text)
    if not m:
        raise ValueError("param %s: the third part must be 'default: <value>': %r" % (name, line))
    default = m.group(1)
    if kind_text in ("date", "pair", "family", "text"):
        return Param(name, kind_text, label, default)
    m = NUMBER_TYPE.fullmatch(kind_text)
    if m:
        try:
            lo, hi = float(m.group(1)), float(m.group(2))
        except ValueError:
            raise ValueError("param %s: number(lo, hi) needs two numbers: %r" % (name, line)) from None
        return Param(name, "number", label, default, lo=lo, hi=hi)
    m = CHOICE_TYPE.fullmatch(kind_text)
    if m:
        choices = tuple(c.strip() for c in m.group(1).split(","))
        if not all(choices):
            raise ValueError("param %s: choice(...) needs a non-empty, comma-separated list: %r" % (name, line))
        return Param(name, "choice", label, default, choices=choices)
    raise ValueError("param %s: unknown type %r" % (name, kind_text))


def parse(text, path=""):
    """The Query in a file's text (its id is the file stem of `path`, "" without one)."""
    lines = text.replace("\r\n", "\n").split("\n")
    m = TITLE.fullmatch(lines[0].rstrip())
    if not m:
        raise ValueError("line 1 must be '-- Q<id>. <title>': %r" % lines[0])
    title, meta, params, last_key = m.group(1), {}, [], None
    end = 1
    while end < len(lines) and lines[end].startswith("--"):
        line = lines[end].rstrip()
        end += 1
        m = PARAM_LINE.fullmatch(line)
        if m:
            if any(p.name == m.group(1) for p in params):
                raise ValueError("param %s is declared twice: %r" % (m.group(1), line))
            params.append(_parse_param(m.group(1), m.group(2), line))
            last_key = None
            continue
        m = CONTINUATION.fullmatch(line)
        if m:
            if last_key is None:
                raise ValueError("a continuation line must follow a '-- <key>: <value>' line: %r" % line)
            meta[last_key] = " ".join(p for p in (meta[last_key], m.group(1).strip()) if p)
            continue
        m = META_LINE.fullmatch(line)
        if m and m.group(1) in META_KEYS:
            last_key = m.group(1)
            meta[last_key] = m.group(2).strip()
            continue
        raise ValueError("unrecognised header line (keys: %s; param; continuation needs two spaces): %r"
                         % (", ".join(META_KEYS), line))
    body = lines[end:]
    while body and not body[0].strip():
        body.pop(0)
    while body and not body[-1].strip():
        body.pop()
    qid = os.path.splitext(os.path.basename(path))[0] if path else ""
    return Query(id=qid, title=title, meta=meta, params=params, body="\n".join(body), path=path)


def _read(path):
    with open(path, encoding="utf-8") as f:
        return parse(f.read(), path)


def load(qid, folder=QUERIES_DIR):
    """The query whose file stem is `qid` or starts with `qid` + "_" ("q01", "q07a"); FileNotFoundError for none,
    ValueError for more than one."""
    stems = sorted(n[:-4] for n in os.listdir(folder) if n.endswith(".sql"))
    found = [s for s in stems if s == qid] or [s for s in stems if s.startswith(qid + "_")]
    if not found:
        raise FileNotFoundError("no query %r in %s" % (qid, folder))
    if len(found) > 1:
        raise ValueError("%r matches %d queries: %s" % (qid, len(found), ", ".join(found)))
    return _read(os.path.join(folder, found[0] + ".sql"))


def load_all(folder=QUERIES_DIR):
    """Every query in the folder, sorted by id."""
    queries = [_read(os.path.join(folder, n)) for n in os.listdir(folder) if n.endswith(".sql")]
    return sorted(queries, key=lambda q: q.id)


# ---- filling ---------------------------------------------------------------------------------------------------

def resolve_defaults(query, last_date, first_date=None):
    """Each param's default as a plain value: "last" and "last - N" become dates, none earlier than `first_date`
    (the first day with results; "last - 6" on 3 days of data is those 3 days); "" stays "" (no default)."""
    out = {}
    for p in query.params:
        out[p.name] = p.default
        m = LAST_DEFAULT.fullmatch(p.default) if p.kind == "date" else None
        if m:
            days = datetime.timedelta(days=int(m.group(1) or 0))
            day = (datetime.date.fromisoformat(last_date) - days).isoformat()
            out[p.name] = day if first_date is None or day >= first_date else first_date
    return out


def _quote(value):
    return "'" + value.replace("'", "''") + "'"


def _is_day(value):
    if not DATE_VALUE.fullmatch(value):
        return False
    try:
        datetime.date(int(value[:4]), int(value[5:7]), int(value[8:]))
    except ValueError:
        return False
    return True


def _render(p, value, dates, pairs, families):
    """The SQL text for one value, or a FillError."""
    if p.kind == "date":
        if not _is_day(value):
            raise FillError("%s: %s is not a valid date (YYYY-MM-DD)" % (p.label, value))
        if not dates[0] <= value <= dates[1]:
            raise FillError("%s: %s is outside the dates with results (%s to %s)" % (p.label, value, *dates))
        return _quote(value)
    if p.kind == "number":
        x = float(value) if NUMBER_VALUE.fullmatch(value) else None
        if x is None:
            raise FillError("%s: %r is not a number" % (p.label, value))
        if not p.lo <= x <= p.hi:
            raise FillError("%s: %s is outside %g to %g" % (p.label, value, p.lo, p.hi))
        return str(int(x)) if x.is_integer() else repr(x)
    if p.kind == "choice":
        if value not in p.choices:
            raise FillError("%s: %r is not one of %s" % (p.label, value, ", ".join(p.choices)))
        return _quote(value)
    if p.kind in ("pair", "family"):
        known = pairs if p.kind == "pair" else families
        if value == "all" and p.default == "":
            raise FillError("%s: choose one %s; 'all' is not allowed here" % (p.label, p.kind))
        if value != "all" and value not in known:
            raise FillError("%s: %r is not 'all' or a known %s" % (p.label, value, p.kind))
        return _quote(value)
    if ";" in value:
        raise FillError("%s: text cannot contain ';'" % p.label)
    return _quote(value)


def fill(query, values, dates, pairs=frozenset(), families=frozenset()):
    """The query's body with every blank filled. `values` maps param names to values; a param left out takes its
    default ("last" = dates[1], never before dates[0]; a text param with an empty default is ''). `dates` is
    (first, last) day with results; `pairs` / `families` are the ids the pair and family filters accept besides
    "all"."""
    known = {p.name for p in query.params}
    for name in sorted(values):
        if name not in known:
            raise FillError("%s is not a filter of this query" % name)
    defaults = resolve_defaults(query, dates[1], dates[0])
    rendered, days = {}, {}
    for p in query.params:
        if p.name in values:
            value = str(values[p.name])
        elif defaults[p.name] != "" or p.kind == "text":
            value = defaults[p.name]
        else:
            raise FillError("%s: a value is required" % p.label)
        rendered[p.name] = _render(p, value, dates, pairs, families)
        if p.kind == "date":
            days[p.name] = (p, value)
    if "from" in days and "to" in days and days["from"][1] > days["to"][1]:
        raise FillError("%s: %s is after %s (%s)" % (days["from"][0].label, days["from"][1],
                                                     days["to"][0].label, days["to"][1]))

    def blank(m):
        if m.group(1) not in rendered:
            raise FillError("{{%s}} in the query has no param in the header" % m.group(1))
        return rendered[m.group(1)]

    return BLANK.sub(blank, query.body)


# ---- DuckDB: views over the published results, run ---------------------------------------------------------------

SMALL_TABLES = ("pairs", "daily_quality", "episodes", "maker_fills_baseline", "maker_fills_live")   # all days
LARGE_TABLES = ("pair_quotes", "trades", "coverage", "books")                                       # [from, to] only
RESULT_TABLES = ("pair_quotes",) + SMALL_TABLES      # published under curated/results/<table>; the rest curated/<table>

BY_VENUE = ("trades", "books")           # folders curated/<table>/venue=V/date=D; DuckDB rejects a hive type for a
                                         # name that is not in the path, so the others name the date only
READ_PARQUET = "read_parquet([%s], hive_partitioning = true, hive_types = {%s}, union_by_name = true)"


def _entries(data, table):
    """The manifest's files of a table (every day), in manifest order."""
    return data.manifest["tables"].get(("results/" if table in RESULT_TABLES else "") + table, [])


def views(con, data, from_date, to_date, tables=SMALL_TABLES + LARGE_TABLES):
    """One view per table, named like the Glue table, over the Parquet files of `data` (an open_data object): the
    small tables over every day, the large ones over the days from `from_date` to `to_date`. The date (and venue,
    where the folders have one) are text columns read from the paths. A large table with no file in range gets an
    empty view with its columns (read from its first file); a table with no files at all gets no view. Replaces
    views built earlier on `con`. `tables` limits which are built. Remote files are downloaded here, only those
    viewed."""
    for table in tables:
        entries = _entries(data, table)
        if not entries:
            continue
        inside = [e for e in entries if from_date <= e["date"] <= to_date] if table in LARGE_TABLES else entries
        files = ", ".join(_quote(data.source.path(e)) for e in (inside or entries[:1]))
        types = "'date': VARCHAR, 'venue': VARCHAR" if table in BY_VENUE else "'date': VARCHAR"
        con.execute("CREATE OR REPLACE VIEW %s AS SELECT * FROM %s%s"
                    % (table, READ_PARQUET % (files, types), "" if inside else " WHERE false"))


def data_dates(data):
    """(first, last) day with published results, i.e. in daily_quality (never today's partial day)."""
    days = sorted(e["date"] for e in _entries(data, "daily_quality") if "date" in e)
    if not days:
        raise ValueError("the data has no daily_quality results yet")
    return days[0], days[-1]


def _distinct(con, table, column):
    import duckdb
    try:
        rows = con.execute("SELECT DISTINCT %s FROM %s WHERE %s IS NOT NULL" % (column, table, column)).fetchall()
    except duckdb.CatalogException:         # no pairs files at all
        return set()
    return {r[0] for r in rows}


def pair_ids(con):
    """Every pair id in the `pairs` view (empty without one)."""
    return _distinct(con, "pairs", "pair_id")


def families(con):
    """Every family in the `pairs` view (empty without one)."""
    return _distinct(con, "pairs", "family")


@contextlib.contextmanager
def _connection(con):
    if con is not None:
        yield con
        return
    import duckdb
    con = duckdb.connect()
    try:
        yield con
    finally:
        con.close()


def filled(query, values, data, con=None):
    """(sql, from_date, to_date): the query's body filled for the data's days, pairs and families (so defaults fall
    on days that have results), and the days its views must cover. Builds only the `pairs` view."""
    first, last = data_dates(data)
    with _connection(con) as con:
        views(con, data, first, last, tables=("pairs",))
        sql = fill(query, values, (first, last), pair_ids(con), families(con))
    days = resolve_defaults(query, last, first)
    days.update({name: str(value) for name, value in values.items()})
    return sql, days.get("from", first), days.get("to", last)


def run(query, values, data, con=None):
    """(columns, rows) of the query on `data`: defaults resolved against the data's first and last day, the body
    filled, views built for the filled from/to, the body executed. All small tables are viewed, but a large one
    only if the SQL names it (so a laptop run does not download books it never reads). A connection of `con`'s own
    is closed afterwards; one that is passed stays open, with the views on it."""
    with _connection(con) as con:
        sql, from_date, to_date = filled(query, values, data, con)
        named = _code(sql, True)
        large = tuple(t for t in LARGE_TABLES if re.search(r"\b%s\b" % t, named))
        views(con, data, from_date, to_date, tables=SMALL_TABLES + large)
        cursor = con.execute(sql)
        return [d[0] for d in cursor.description], cursor.fetchall()


# ---- lint --------------------------------------------------------------------------------------------------------

def encoded_length(sql):
    """Length of the SQL as JavaScript's encodeURIComponent writes it: what the page puts in the URL today (8 KB)."""
    return len(urllib.parse.quote(sql, safe="-_.!~*'()"))


def _code(sql, blank_strings):
    """The SQL without `--` comments (a `--` inside a string literal is not one), with `/* ... */` comments blanked
    (spaces; the newlines stay, so line numbers do; a comment with no end runs to the end) and, when `blank_strings`,
    with the text of every string literal replaced by spaces. A quote or `--` inside a block comment means nothing."""
    out, i, n = [], 0, len(sql)
    while i < n:
        if sql[i] == "'":
            j = i + 1
            while j < n and not (sql[j] == "'" and sql[j + 1:j + 2] != "'"):
                j += 2 if sql[j] == "'" else 1           # '' is a quote inside the literal
            literal = sql[i:j + 1]
            out.append("'" + " " * (len(literal) - 2) + "'" if blank_strings and len(literal) >= 2 else literal)
            i = j + 1
        elif sql.startswith("--", i):
            j = sql.find("\n", i)
            i = n if j < 0 else j                          # keep the newline
        elif sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append(re.sub(r"[^\n]", " ", sql[i:j]))
            i = j
        else:
            out.append(sql[i])
            i += 1
    return "".join(out)


def _top_level(code):
    """The code with everything inside parentheses (and the parentheses) replaced by spaces."""
    depth, out = 0, []
    for ch in code:
        if ch == "(":
            depth += 1
        out.append(ch if depth == 0 and ch not in "()" else " ")
        if ch == ")":
            depth = max(depth - 1, 0)
    return "".join(out)


LINT_RULES = os.path.join(ROOT, "research", "site_data", "lint_rules.json")
with open(LINT_RULES, encoding="utf-8") as _file:
    _RULES = json.load(_file)


def _compiled(spec):
    """A rule's pattern. The file is shared with the research page's checks.js, so a pattern must mean the same to
    Python's `re` and to JavaScript's `RegExp`: no inline flags, named groups or lookbehind, `[0-9]` for `\\d`, and the
    one flag, "i". They agree on every ASCII text; `\\b`, `\\w` and `\\s` take non-ASCII letters and a few exotic spaces
    differently (SQL here has none)."""
    if spec["flags"] != "i":
        raise ValueError("lint rule %r: flags must be 'i'" % spec["pattern"])
    return re.compile(spec["pattern"], re.I)


# DuckDB-only syntax (design 5.4 rule 1)
FORBIDDEN = [(_compiled(spec), spec["message"]) for spec in _RULES["forbidden"]]
# a window frame whose start is not UNBOUNDED PRECEDING, written `ROWS|RANGE|GROUPS BETWEEN <start> AND <end>` (group 1 is
# the start) or without BETWEEN as `ROWS|RANGE|GROUPS <n> PRECEDING` / `... CURRENT ROW` (group 2 is the start); the
# message has a {start} blank
MOVING_FRAME, FRAME_MESSAGE = _compiled(_RULES["moving_frame"]), _RULES["moving_frame"]["message"]
# a division whose denominator is neither a number literal (or a {{blank}}) nor wrapped in nullif(
NO_NULLIF, NULLIF_MESSAGE = _compiled(_RULES["no_nullif"]), _RULES["no_nullif"]["message"]
DATE_FILTER = re.compile(r"\bdate\s+BETWEEN\s+\{\{from\}\}\s+AND\s+\{\{to\}\}", re.I)
STARTS_RIGHT = re.compile(r"(?:WITH|SELECT)\b", re.I)
SELECT_WORD = re.compile(r"\bSELECT\b", re.I)
ORDER_BY = re.compile(r"\bORDER\s+BY\b", re.I)


def lint(query):
    """What is wrong with the query file, as a list of problems (empty when clean): syntax that does not run in
    both DuckDB and Athena (design 5.4 rule 1, searched without the comments and string literals), no
    `date BETWEEN {{from}} AND {{to}}`, no final ORDER BY, a body that does not start with WITH or SELECT, any ';',
    a window frame that does not start at UNBOUNDED PRECEDING (`ROWS|RANGE|GROUPS BETWEEN <start> AND ...`, or the
    short form `ROWS|RANGE|GROUPS <n> PRECEDING` / `CURRENT ROW`; `ROWS UNBOUNDED PRECEDING` is fine), a division
    whose denominator is neither a number nor wrapped in `nullif(`, a blank with no param line, a param that is never
    used, a missing or invalid `short` (one to three words), `group` or `tests` header line (the page's question
    list). The syntax, frame and division rules are data (research/site_data/lint_rules.json), shared with the page."""
    body = query.body
    plain = _code(body, False)
    code = _code(body, True)
    problems = []
    if not STARTS_RIGHT.match(plain.lstrip()):
        problems.append("the body must start with WITH or SELECT")
    for pattern, message in FORBIDDEN:
        if pattern.search(code):
            problems.append("uses %s, which does not run in both engines" % message)
    frame = MOVING_FRAME.search(code)
    if frame:
        problems.append(FRAME_MESSAGE.replace("{start}", " ".join((frame.group(1) or frame.group(2)).split())))
    if NO_NULLIF.search(code):
        problems.append(NULLIF_MESSAGE)
    if not DATE_FILTER.search(plain):
        problems.append("has no `date BETWEEN {{from}} AND {{to}}` filter")
    top = _top_level(code)
    last_select = max((m.start() for m in SELECT_WORD.finditer(top)), default=-1)
    if not any(m.start() > last_select for m in ORDER_BY.finditer(top)):
        problems.append("has no final ORDER BY (the order of the rows must be fixed completely)")
    if ";" in body:
        problems.append("contains ';' (the Athena endpoint allows one statement and rejects any ';')")
    declared = {p.name for p in query.params}
    for name in sorted(set(BLANK.findall(body)) - declared):
        problems.append("{{%s}} has no '-- param %s' line in the header" % (name, name))
    used = set(BLANK.findall(plain))
    for p in query.params:
        if p.name not in used:
            problems.append("param %s is never used in the SQL" % p.name)
    for key, valid, rule in (("short", lambda v: 1 <= len(v.split()) <= 3, "one to three words"),
                             ("group", lambda v: v in GROUPS, "one of " + ", ".join(GROUPS)),
                             ("tests", lambda v: v in CLAIMS, "one of " + ", ".join(CLAIMS))):
        if key not in query.meta:
            problems.append("has no '-- %s:' header line (%s)" % (key, rule))
        elif not valid(query.meta[key]):
            problems.append("has '-- %s: %s' in the header, which is not %s" % (key, query.meta[key], rule))
    return problems
