"""Python cross-checks for the query library: four of its answers computed again with plain loops over rows, so a run on
real data can show the SQL's answer and an independent one side by side.

    python -m research.crosscheck --date 2026-11-25 --pair KXTIME-26-ZOH
    python -m research.crosscheck --date 2026-11-25 --pair KXTIME-26-ZOH --source data/raw-local --min-move-c 1

The functions take rows as dicts with the `pair_quotes` columns (what research/library.py's views hold) and follow the
definitions in the queries' headers, not the SQL's structure:

  gap_overview(rows)          Q1 for one pair: hours counted, share positive, share tradable, the largest gap
  stale_shares(rows, n_s)     Q5: Kalshi-stale, Polymarket-stale and either, as shares of the positive-gap time
  moves(rows, min_move_c)     Q6: per leading venue, the moves and how many were followed by the other venue
  count_opportunities(rows)   Q3's count: the distinct opportunities of the episodes' summary rule
  exits(rows, ...)            Q11 for one pair: entries, how many closed (within 1 h, 1 d, at all), and the medians
                              (for the tests; the command below does not run it yet)

The command runs Q1, Q5 and Q6 through the library for one pair on one day (direction both, no minimum gap, 60 s,
suspect rows and incomplete days left out; Q1 and Q5 have no pair filter, so the pair's row is picked from their
output), reads that pair-day's pair_quotes rows, and prints `name  sql  python` for every measure, with DIFFERS where
they do not agree: the SQL's rounding is allowed for, and Q5's shares may differ by 0.2 points (the Python steps
through each row at 100 ms). The data is opened as in research/query.py (--source, else PMA_URL and PMA_PASSWORD; only
the files the queries read are fetched), and neither the address nor the password is ever printed. Exit code 0 when
every measure agrees, 1 when any differs, 2 when the check cannot run.
"""
import argparse
import bisect
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from analysis.data import open_data  # noqa: E402
from analysis.episodes import _summary_groups  # noqa: E402
from research import library  # noqa: E402
from research.query import NO_DAYS, scrub  # noqa: E402

DIRECTIONS = ("pyes_kno", "pno_kyes")           # the suffixes of the gap_, size_ and tradable_ columns
VENUES = ("kalshi", "poly")
WINDOWS_S = (1, 10, 60)                         # Q6's follow windows
STEP_MS = 100                                   # Q5 is stepped through at this resolution
STALE_AFTER_S = 60                              # Q5's N for the command
STALE_TOLERANCE = 0.2                           # points Q5's shares may differ by (the stepping, not the SQL)
MOVE_EPSILON = 1e-9                             # absorbs rounding in prices (as the Q6 header says)


# ---- Q1 and Q5: time with a gap -------------------------------------------------------------------------------

def _counted(row):
    """Whether a row's time counts: covered and not marked suspect."""
    return bool(row["covered"]) and not row["suspect"]


def _gap(row):
    """The row's gap: the larger of the two directions', None when it has neither."""
    gaps = [row["gap_%s_c" % d] for d in DIRECTIONS if row["gap_%s_c" % d] is not None]
    return max(gaps) if gaps else None


def _share(part, whole):
    return None if not whole else 100.0 * part / whole


def gap_overview(rows, min_gap_c=0):
    """Q1 (direction both, suspect rows left out) over the rows of a pair: {hours_covered, positive_pct, tradable_pct,
    max_gap_c}. The time is the dur_ms of covered rows that are not suspect. A row is positive when its larger gap is
    above min_gap_c, tradable when it is positive and a direction whose own gap is above min_gap_c is flagged
    tradable. The shares are of the counted time (None when there is none); the largest gap is over the counted rows
    that have one (None when there is none, negative for a pair that never had a gap)."""
    counted_ms = positive_ms = tradable_ms = 0
    largest = None
    for r in rows:
        if not _counted(r):
            continue
        counted_ms += r["dur_ms"]
        gap = _gap(r)
        if gap is None:
            continue
        largest = gap if largest is None else max(largest, gap)
        if gap > min_gap_c:
            positive_ms += r["dur_ms"]
            if any(r["gap_%s_c" % d] is not None and r["gap_%s_c" % d] > min_gap_c and r["tradable_%s" % d]
                   for d in DIRECTIONS):
                tradable_ms += r["dur_ms"]
    return {"hours_covered": counted_ms / 3_600_000, "positive_pct": _share(positive_ms, counted_ms),
            "tradable_pct": _share(tradable_ms, counted_ms), "max_gap_c": largest}


def stale_shares(rows, n_s=60):
    """Q5 (direction both, no minimum gap, suspect rows left out) over the rows of a pair: {gap_hours,
    kalshi_stale_pct, poly_stale_pct, either_stale_pct}, the shares of the counted time with a positive gap (None
    when there is none). A venue's price is stale when its age, which grows through a row, is above N = n_s seconds;
    Kalshi-stale time is Kalshi's price older than N while Polymarket's is not, and the mirror; either is their sum.
    Each row is stepped through in pieces of 100 ms (the last one shorter), judged by the ages in the middle of the
    piece, so the answer is within a few tens of milliseconds per stale interval of the exact one."""
    limit_ms = 1000 * n_s
    positive_ms = kalshi_ms = poly_ms = 0
    for r in rows:
        gap = _gap(r)
        if not _counted(r) or gap is None or gap <= 0:
            continue
        dur = r["dur_ms"]
        positive_ms += dur
        if r["k_age_ms"] is None or r["p_age_ms"] is None:
            continue
        start = 0
        while start < dur:
            width = min(STEP_MS, dur - start)
            middle = start + width / 2
            kalshi_old = r["k_age_ms"] + middle > limit_ms
            poly_old = r["p_age_ms"] + middle > limit_ms
            if kalshi_old and not poly_old:
                kalshi_ms += width
            elif poly_old and not kalshi_old:
                poly_ms += width
            start += STEP_MS
    return {"gap_hours": positive_ms / 3_600_000, "kalshi_stale_pct": _share(kalshi_ms, positive_ms),
            "poly_stale_pct": _share(poly_ms, positive_ms),
            "either_stale_pct": _share(kalshi_ms + poly_ms, positive_ms)}


# ---- Q6: who moves first --------------------------------------------------------------------------------------

def _midpoint(row, venue):
    """A venue's YES midpoint on a row: its best YES bid plus its YES offer (1 minus its best NO bid), halved. None
    unless the row is covered, not suspect, and has both bids of that venue."""
    prefix = "k" if venue == "kalshi" else "p"
    yes, no = row["%s_yes_bid" % prefix], row["%s_no_bid" % prefix]
    if not _counted(row) or yes is None or no is None:
        return None
    return (yes + 1 - no) / 2


def moves(rows, min_move_c=1.0):
    """Q6 over the rows of one pair (ValueError for rows of several): {leader: counts} for each venue that moved, the
    counts being moves, known_1s, known_10s, known_60s, followed_1s, followed_10s, followed_60s (counts of moves, not
    shares: a share is followed over known).

    The pair's rows are taken in the order (ts_ms, dur_ms, changed_venue). A move is a row whose changed_venue is a
    venue and whose midpoint for it and the one on the previous row (whatever that row is: after a hole the first row
    has nothing to differ from) are both present and differ by at least min_move_c cents; the sign is its direction.
    A move at time t is followed within W seconds when the other venue's first move the same way strictly after t is
    at most t + W later. Otherwise the window is known (not followed) when it ends before the first hole strictly
    after t (a row not covered, or marked suspect: it has no midpoint, so the other venue's move there is invisible)
    and before the data ends (the last ts_ms + dur_ms), else unknown and counted in neither."""
    if len({r["pair_id"] for r in rows}) > 1:
        raise ValueError("moves() takes the rows of one pair")
    ordered = sorted(rows, key=lambda r: (r["ts_ms"], r["dur_ms"], r["changed_venue"] is None,
                                          r["changed_venue"] or ""))
    found = []                                                 # (ts_ms, venue, direction)
    for before, row in zip(ordered, ordered[1:]):
        venue = row["changed_venue"]
        if venue not in VENUES:
            continue
        was, now = _midpoint(before, venue), _midpoint(row, venue)
        if was is None or now is None:
            continue
        if abs(now - was) >= min_move_c / 100 - MOVE_EPSILON:
            found.append((row["ts_ms"], venue, 1 if now > was else -1))
    when = {(venue, sign): sorted(ts for ts, v, s in found if (v, s) == (venue, sign))
            for venue in VENUES for sign in (1, -1)}
    holes = sorted(r["ts_ms"] for r in ordered if not r["covered"] or r.get("suspect"))
    data_end = max((r["ts_ms"] + r["dur_ms"] for r in ordered), default=None)

    result = {}
    for ts, venue, sign in found:
        later = when[("poly" if venue == "kalshi" else "kalshi", sign)]
        i = bisect.bisect_right(later, ts)
        follow = later[i] if i < len(later) else None
        j = bisect.bisect_right(holes, ts)
        hole = holes[j] if j < len(holes) else None
        counts = result.setdefault(venue, {key: 0 for key in ["moves"] + ["known_%ds" % w for w in WINDOWS_S]
                                           + ["followed_%ds" % w for w in WINDOWS_S]})
        counts["moves"] += 1
        for w in WINDOWS_S:
            end = ts + 1000 * w
            if follow is not None and follow <= end:
                counts["followed_%ds" % w] += 1
                counts["known_%ds" % w] += 1
            elif end <= data_end and (hole is None or end <= hole):
                counts["known_%ds" % w] += 1
    return result


# ---- Q11: early exits -----------------------------------------------------------------------------------------

EXIT_DIRECTIONS = {"P_YES+K_NO": ("pyes_kno", "pno_kyes"), "P_NO+K_YES": ("pno_kyes", "pyes_kno")}
HOUR_MS, DAY_MS = 3_600_000, 86_400_000
GAP_EPSILON = 1e-9                              # absorbs rounding in the gaps (as the Q11 header says)


def _lower_median(values):
    values = sorted(v for v in values if v is not None)
    return values[(len(values) - 1) // 2] if values else None


def exits(rows, min_gap_c=0.5, target_c=0.0, direction="both"):
    """Q11 for one pair: {entries, known_1h, closed_1h, known_1d, closed_1d, closed} and the medians
    {entry_gap_c, hold_return_pct, hours_to_close, round_trip_c, best_c} (None when there is nothing to take one of).

    An entry is the first row of a run of rows that are counted, have a gap above min_gap_c in the direction and are
    tradable. It closes at the first counted row of a later millisecond whose opposite gap brings the round trip
    (entry gap + opposite gap) to target_c or more. A window is known when the entry closed within it or the pair's
    data runs past its end. Each entry is checked against every later row, a plain loop with none of the SQL's hours."""
    ordered = sorted(rows, key=lambda r: (r["ts_ms"], r["dur_ms"], r["changed_venue"] is None, r["changed_venue"] or ""))
    data_end = max((r["ts_ms"] + r["dur_ms"] for r in ordered), default=None)
    chosen = [d for d in EXIT_DIRECTIONS if direction in ("both", d)]
    found = []                                                 # (entry ts, gap, return per year, exit ts, exit gap, best)
    for d in chosen:
        side, other = EXIT_DIRECTIONS[d]
        was_open = False
        for i, row in enumerate(ordered):
            gap = row["gap_%s_c" % side]
            is_open = _counted(row) and gap is not None and gap > min_gap_c and bool(row["tradable_%s" % side])
            if is_open and not was_open:
                later = [r for r in ordered[i + 1:] if r["ts_ms"] > row["ts_ms"] and _counted(r)
                         and r["gap_%s_c" % other] is not None]
                best = max((r["gap_%s_c" % other] for r in later), default=None)
                hit = next((r for r in later if gap + r["gap_%s_c" % other] >= target_c - GAP_EPSILON), None)
                exit_out = None
                if hit is not None:
                    exit_out = max(r["gap_%s_c" % other] for r in later if r["ts_ms"] == hit["ts_ms"])
                found.append((row["ts_ms"], gap, row["ann_%s_pct" % side], hit and hit["ts_ms"], exit_out, best))
            was_open = is_open
    out = {"entries": len(found), "closed": sum(1 for f in found if f[3] is not None)}
    for name, window in (("1h", HOUR_MS), ("1d", DAY_MS)):
        within = [f[3] is not None and f[3] <= f[0] + window for f in found]
        out["closed_" + name] = sum(within)
        out["known_" + name] = sum(1 for f, w in zip(found, within) if w or f[0] + window <= data_end)
    out["entry_gap_c"] = _lower_median(f[1] for f in found)
    out["hold_return_pct"] = _lower_median(f[2] for f in found)
    out["hours_to_close"] = _lower_median((f[3] - f[0]) / HOUR_MS for f in found if f[3] is not None)
    out["round_trip_c"] = _lower_median(f[1] + f[4] for f in found if f[3] is not None)
    out["best_c"] = _lower_median(f[1] + f[5] for f in found if f[5] is not None)
    return out


# ---- Q3: opportunities ----------------------------------------------------------------------------------------

def count_opportunities(episode_rows):
    """The number of distinct opportunities among `episode_rows` (dicts with the episodes columns): the groups of the
    summary's rule, in which the pieces of an opportunity that runs across midnight count once."""
    group, _ = _summary_groups(episode_rows)
    return len(set(group.values()))


# ---- the command ----------------------------------------------------------------------------------------------

def _first_line(e):
    lines = str(e).strip().splitlines()
    return lines[0] if lines else ""


def _agree(sql, python, digits, extra=0.0):
    """Whether the SQL's value (rounded to `digits` places) is the Python's, which is not rounded: they agree when
    the SQL's value is within the rounding, plus `extra`, of it."""
    if sql is None or python is None:
        return sql is None and python is None
    return abs(float(sql) - python) <= 0.5 * 10 ** -digits + extra + 1e-9


def _shown(value, digits):
    return "-" if value is None else "%.*f" % (digits, float(value))


def _sql_answers(con, data, args):
    """The rows of Q1, Q5 and Q6 for the pair and day, as dicts (a leader's for Q6), None for a pair with no row."""
    day = {"from": args.date, "to": args.date, "include_incomplete": "no"}
    both = {**day, "direction": "both", "min_gap_c": "0", "include_suspect": "no"}
    answers = []
    for qid, values in (("q01", both), ("q05", {**both, "n_s": str(STALE_AFTER_S)}),
                        ("q06", {**day, "pair": args.pair, "min_move_c": str(args.min_move_c)})):
        columns, rows = library.run(library.load(qid), values, data, con)
        named = [dict(zip(columns, row)) for row in rows]
        answers.append([r for r in named if r["pair_id"] == args.pair])
    q1, q5, q6 = answers
    return (q1[0] if q1 else None), (q5[0] if q5 else None), {r["leader"]: r for r in q6}


def _pair_rows(con, date, pair_id):
    """The pair_quotes rows of one pair and day as dicts, from the view the last query built on `con`."""
    cursor = con.execute("SELECT * FROM pair_quotes WHERE date = ? AND pair_id = ?", [date, pair_id])
    names = [d[0] for d in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def _measures(args, q1, q5, q6, rows):
    """[(name, SQL value, Python value, decimals, allowed extra difference)] for Q1, Q5 and Q6."""
    q1, q5 = q1 or {}, q5 or {}
    gap, stale, led = gap_overview(rows), stale_shares(rows, STALE_AFTER_S), moves(rows, args.min_move_c)
    out = [("q1." + k, q1.get(k), gap[k], digits, 0.0) for k, digits in
           (("hours_covered", 2), ("positive_pct", 1), ("tradable_pct", 1), ("max_gap_c", 2))]
    out += [("q5." + k, q5.get(k), stale[k], digits, extra) for k, digits, extra in
            (("gap_hours", 2, 0.0), ("kalshi_stale_pct", 1, STALE_TOLERANCE), ("poly_stale_pct", 1, STALE_TOLERANCE),
             ("either_stale_pct", 1, STALE_TOLERANCE))]
    for venue in VENUES:
        sql, py = q6.get(venue), led.get(venue)
        for key in ("moves", "known_60s"):         # a leader that never moved has no SQL row: no moves
            out.append(("q6.%s.%s" % (venue, key), sql[key] if sql else 0, py[key] if py else 0, 0, 0.0))
        for w in WINDOWS_S:
            key = "followed_%ds_pct" % w
            out.append(("q6.%s.%s" % (venue, key), sql[key] if sql else None,
                        _share(py["followed_%ds" % w], py["known_%ds" % w]) if py else None, 1, 0.0))
    return out


def _check(args, data):
    """(lines to print, whether every measure agrees)."""
    import duckdb
    con = duckdb.connect()
    try:
        q1, q5, q6 = _sql_answers(con, data, args)
        rows = _pair_rows(con, args.date, args.pair)
        incomplete = con.execute("SELECT count(*) FROM daily_quality WHERE date = ? AND NOT complete",
                                 [args.date]).fetchone()[0] > 0
    finally:
        con.close()
    if not rows:
        raise ValueError("no pair_quotes rows for pair %s on %s" % (args.pair, args.date))
    cells = []
    for name, sql, py, digits, extra in _measures(args, q1, q5, q6, rows):
        cells.append((name, _shown(sql, digits), _shown(py, digits), _agree(sql, py, digits, extra)))
    widths = [max(len(c[i]) for c in cells + [("measure", "sql", "python", True)]) for i in range(3)]
    lines = ["pair %s  date %s" % (args.pair, args.date),
             "%s  %s  %s" % ("measure".ljust(widths[0]), "sql".rjust(widths[1]), "python".rjust(widths[2]))]
    for name, sql, py, agrees in cells:
        lines.append("%s  %s  %s%s" % (name.ljust(widths[0]), sql.rjust(widths[1]), py.rjust(widths[2]),
                                       "" if agrees else "  DIFFERS"))
    differing = sum(not c[3] for c in cells)
    if incomplete:
        lines.append("note: this day is flagged incomplete in daily_quality (Q9), so Q1, Q5 and Q6 leave it out")
    lines.append("all %d measures agree" % len(cells) if not differing
                 else "%d of %d measures differ" % (differing, len(cells)))
    return lines, not differing


def main(argv=None, data=None):
    """Run the command. `data` is an open_data object (opened from --source or PMA_URL when None); the argument
    exists so tests can run on a fixture."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--date", required=True, metavar="DATE", help="the day to check (YYYY-MM-DD)")
    ap.add_argument("--pair", required=True, help="the pair id")
    ap.add_argument("--source", help="web address, s3://bucket or local store directory (default: PMA_URL)")
    ap.add_argument("--cache", help="download cache directory for a remote source")
    ap.add_argument("--min-move-c", type=float, default=0.5, metavar="C",
                    help="Q6's minimum move in cents (default 0.5, the library's)")
    args = ap.parse_args(argv)
    secrets = [args.source, os.environ.get("PMA_URL"), os.environ.get("PMA_PASSWORD")]
    for address in secrets[:2]:
        host = re.match(r"[a-z0-9]+://([^/]+)", address or "")       # the host or bucket alone may show in a message
        if host:
            secrets.append(host.group(1))
    try:
        if data is None:
            data = open_data(args.source, None, *NO_DAYS, args.cache)
        lines, agrees = _check(args, data)
    except (Exception, SystemExit) as e:    # a message without the address or the password, whatever went wrong
        text = _first_line(e)
        # a FillError is a ValueError, and open_data stops with SystemExit(message) for no source or no password: for
        # these the text is enough
        if not isinstance(e, (FileNotFoundError, ValueError, SystemExit)):
            text = "%s: %s" % (type(e).__name__, text)
        print("error: %s" % scrub(text, secrets)[:300], file=sys.stderr)      # scrub first: a cut can split one
        return 2
    print("\n".join(lines))
    return 0 if agrees else 1


if __name__ == "__main__":
    sys.exit(main())
