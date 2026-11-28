"""Research tables for the research page (docs/RESEARCH_PAGE_DESIGN.md §3), built from the curated tables:

    pair_quotes     one row per pair each time either venue's best price, its size or its suspect mark changes,
                    plus coverage-hole rows and midnight splits; dur_ms says how long each state lasted
    pairs           the day's pairs file, one row per pair, plus that day's T-bill yield
    daily_quality   one row per day and venue: book rows, suspect rows, repairs, coverage holes, trades

Built in two steps (Binoy's choice D3, 2026-11-28): DuckDB reduces each venue's book file to the rows where a
market's best level or suspect state changed (top_changes); Python then lines up both venues per pair with the
coverage events, using edge.walk on the top level for the gap after fees (the same code as the episodes).
Live days only (Nov 16 on): the Nov 9-12 polling days stay in the episodes.

    python -m analysis.run research --from 2026-11-16 --to 2026-11-27 [--source ...] [--out DIR] [--check]
"""
from analysis import replay

_LEVELS_TYPE = "STRUCT(side VARCHAR, price DOUBLE)[]"


def _levels_col(con, path):
    """suspect_levels if the file has it (live files), else a typed NULL (migrated legacy files)."""
    cols = {c[0] for c in con.execute(f"SELECT name FROM parquet_schema({replay._sql_str(path)})").fetchall()}
    return "suspect_levels" if "suspect_levels" in cols else f"NULL::{_LEVELS_TYPE}"


def _decode_levels(levels):
    return [(x["side"], x["price"]) for x in levels] if levels is not None else None


def top_changes(con, path):
    """One venue book file reduced to the rows that can change a pair's quote: each market's last row per
    millisecond (several Kalshi deltas can share one), kept when its best YES or NO bid, that bid's size, its
    suspect flag or its suspect levels differ from the market's previous row; plus every snapshot and REST-repair
    row, because those follow a reconnect or resync, after which a market counts as current again (as in the
    episodes). Returns dicts in time order (ties in file order): ts_ms, market, source, yb, ys, nb, ns, suspect,
    suspect_levels (list of (side, price) or None)."""
    q = f"""
        WITH r AS (
          SELECT ts_ms, market, source, coalesce(suspect, false) AS suspect,
                 {_levels_col(con, path)} AS suspect_levels, file_row_number AS rn,
                 yes_bids[1].price AS yb, yes_bids[1].size AS ys, no_bids[1].price AS nb, no_bids[1].size AS ns
          FROM read_parquet({replay._sql_str(path)}, file_row_number = true)),
        last_in_ms AS (
          SELECT * FROM r QUALIFY row_number() OVER (PARTITION BY market, ts_ms ORDER BY rn DESC) = 1),
        x AS (
          SELECT *, lag(yb) OVER w AS pyb, lag(ys) OVER w AS pys, lag(nb) OVER w AS pnb, lag(ns) OVER w AS pns,
                 lag(suspect) OVER w AS psus, lag(suspect_levels) OVER w AS plev, row_number() OVER w AS k
          FROM last_in_ms WINDOW w AS (PARTITION BY market ORDER BY ts_ms, rn))
        SELECT ts_ms, market, source, yb, ys, nb, ns, suspect, suspect_levels FROM x
        WHERE k = 1 OR source IN ('snapshot', 'rest_repair')
           OR yb IS DISTINCT FROM pyb OR ys IS DISTINCT FROM pys OR nb IS DISTINCT FROM pnb
           OR ns IS DISTINCT FROM pns OR suspect IS DISTINCT FROM psus OR suspect_levels IS DISTINCT FROM plev
        ORDER BY ts_ms, rn"""
    out = []
    for ts, market, source, yb, ys, nb, ns, suspect, levels in con.execute(q).fetchall():
        out.append({"ts_ms": ts, "market": market, "source": source, "yb": yb, "ys": ys, "nb": nb, "ns": ns,
                    "suspect": bool(suspect), "suspect_levels": _decode_levels(levels)})
    return out


def book_counts(con, path):
    """Counts for daily_quality from one venue book file: book_rows, suspect_rows, markets, rest_repairs, and
    suspect_tops (each suspect row's best bids and marked levels, to decide in Python whether the best level
    itself was marked; suspect rows are about 1% of Polymarket rows)."""
    p = replay._sql_str(path)
    rows, suspect, markets, repairs = con.execute(
        f"SELECT count(*), count(*) FILTER (WHERE suspect), count(DISTINCT market), "
        f"count(*) FILTER (WHERE source = 'rest_repair') FROM read_parquet({p})").fetchall()[0]
    tops = [{"yb": yb, "nb": nb, "suspect": True, "suspect_levels": _decode_levels(levels)}
            for yb, nb, levels in con.execute(
                f"SELECT yes_bids[1].price, no_bids[1].price, {_levels_col(con, path)} "
                f"FROM read_parquet({p}) WHERE suspect").fetchall()]
    return {"book_rows": rows, "suspect_rows": suspect, "markets": markets, "rest_repairs": repairs,
            "suspect_tops": tops}
