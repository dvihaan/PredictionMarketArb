"""The query library: research questions as readable SQL files, parsed and filled here.

Each file in research/queries/ is a header of `--` comment lines (what the question asks, which blanks it has) and then
the query, with `{{name}}` blanks standing for whole values. The page's JavaScript parses and fills the same way
(research/fill_cases.json is run by both test suites).

    q = load("q01")                                    # by file stem or prefix: "q01_gap_overview", "q01", "q07a"
    defaults = resolve_defaults(q, "2026-11-30")       # {"from": "2026-11-24", "to": "2026-11-30", ...}
    sql = fill(q, defaults, ("2026-11-24", "2026-11-30"), pairs={"KXTIME-26-ZOH"}, families={"oscars"})

Header grammar:
    -- Q<id>. <title>                                      line 1; the title keeps everything after "-- "
    -- <key>: <value>                                      key: asks, why, row, data, caveats, engines
    --   <more>                                            "--" and two or more spaces continue the previous value
    -- param <name>: <type> | <label> | default: <value>   type: date, number(lo, hi), choice(a, b, ...), pair,
                                                           family, text; an empty default makes the filter required,
                                                           except for text, whose empty default is the empty string
The header ends at the first line that does not start with "--"; the body is the rest without surrounding blank lines.
A header line that fits none of these forms is an error (a typo there would otherwise vanish silently).

Filling (every value is checked; a FillError names the filter by its label):
    date     YYYY-MM-DD, a real day within `dates` (first and last day with results); defaults "last", "last - N"
    number   a plain decimal in [lo, hi]; written as an integer when whole (1), else Python repr (0.5)
    choice   one of the listed values            pair / family   "all" or a member of the given set
    text     free text without ";"
    All but numbers are written as '...' with single quotes doubled. A "from" date after "to" fails. A value that is
    not given takes the param's default (a date default is never before the first day with results: it is clamped);
    unknown names and missing required values fail. A value that is given is never clamped.
"""
import dataclasses
import datetime
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
QUERIES_DIR = os.path.join(ROOT, "research", "queries")

META_KEYS = ("asks", "why", "row", "data", "caveats", "engines")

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
    default: str                   # "" = required
    choices: tuple[str, ...] = ()
    lo: float | None = None
    hi: float | None = None


@dataclasses.dataclass
class Query:
    id: str                        # the file stem
    title: str
    meta: dict[str, str]           # asks, why, row, data, caveats, engines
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
