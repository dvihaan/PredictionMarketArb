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
import collections

import pyarrow as pa

from analysis import economics, replay  # also puts Vihaan's modules on the import path
from edge import asks_from_opposite_bids, taker_fee, walk  # noqa: E402  (unchanged fee and depth-walk math)

_LEVELS_TYPE = "STRUCT(side VARCHAR, price DOUBLE)[]"
FETCH_ROWS = 20_000         # rows fetched from DuckDB at a time
FLUSH_ROWS = 20_000         # finished pair_quotes rows held before they are handed to the sink


def _sql_str(s):
    return "'" + s.replace("'", "''") + "'"
DIRECTIONS = ("pyes_kno", "pno_kyes")      # P_YES+K_NO and P_NO+K_YES, as in the episodes

PAIR_QUOTES_SCHEMA = pa.schema(
    [("pair_id", pa.string()), ("ts_ms", pa.int64()), ("dur_ms", pa.int64()), ("covered", pa.bool_()),
     ("changed_venue", pa.string())]
    + [(f"{v}_{s}", pa.float64()) for v in ("k", "p") for s in ("yes_bid", "yes_size", "no_bid", "no_size")]
    + [(f"gap_{d}_c", pa.float64()) for d in DIRECTIONS] + [(f"size_{d}", pa.float64()) for d in DIRECTIONS]
    + [(f"tradable_{d}", pa.bool_()) for d in DIRECTIONS] + [(f"ann_{d}_pct", pa.float64()) for d in DIRECTIONS]
    + [("k_age_ms", pa.int64()), ("p_age_ms", pa.int64()), ("suspect", pa.bool_())])
COLUMNS = PAIR_QUOTES_SCHEMA.names
VALUE_COLUMNS = COLUMNS[5:]                # empty on a coverage-hole row


def _levels_col(con, path):
    """suspect_levels if the file has it (live files), else a typed NULL (migrated legacy files)."""
    cols = {c[0] for c in con.execute(f"SELECT name FROM parquet_schema({_sql_str(path)})").fetchall()}
    return "suspect_levels" if "suspect_levels" in cols else f"NULL::{_LEVELS_TYPE}"


def _decode_levels(levels):
    return [(x["side"], x["price"]) for x in levels] if levels is not None else None


def iter_top_changes(con, path):
    """One venue book file reduced to the rows that can change a pair's quote: each market's last row per
    millisecond (several Kalshi deltas can share one), kept when its best YES or NO bid, that bid's size, its
    suspect flag or its suspect levels differ from the market's previous row; plus every millisecond that holds a
    snapshot or REST-repair row (even if a delta follows it in that ms), because those follow a reconnect or resync,
    after which a market counts as current again (as in the episodes). Yields dicts in time order (ties in file
    order), streamed: ts_ms, market, source, yb, ys, nb, ns, suspect, suspect_levels (list of (side, price) or None).

    DuckDB only reads the best-level fields and sorts them by time (a sort spills to disk under a memory limit;
    a window over a whole day did not fit in 200 MB); the comparison with each market's previous row is done here."""
    levels = _levels_col(con, path)
    q = (f"SELECT ts_ms, market, source, coalesce(suspect, false), CASE WHEN suspect THEN {levels} END, "
         f"yes_bids[1].price, yes_bids[1].size, no_bids[1].price, no_bids[1].size "
         f"FROM read_parquet({_sql_str(path)}, file_row_number = true) ORDER BY ts_ms, file_row_number")
    cur = con.cursor()          # its own cursor, so two files can stream at once
    cur.execute(q)
    last = {}                   # market -> (yb, ys, nb, ns, suspect, levels) of its previous row
    group, group_ms = {}, None  # market -> (row, fresh) for the current millisecond

    def flush():
        for market, (r, fresh) in group.items():
            key = (r["yb"], r["ys"], r["nb"], r["ns"], r["suspect"], r["suspect_levels"])
            if fresh or last.get(market) != key:
                yield r
            last[market] = key

    while True:
        batch = cur.fetchmany(FETCH_ROWS)
        if not batch:
            break
        for ts, market, source, suspect, lev, yb, ys, nb, ns in batch:
            if ts != group_ms:
                yield from sorted(flush(), key=lambda r: r["_rn"])
                group, group_ms = {}, ts
            prev = group.get(market)
            r = {"ts_ms": ts, "market": market, "source": source, "yb": yb, "ys": ys, "nb": nb, "ns": ns,
                 "suspect": bool(suspect), "suspect_levels": _decode_levels(lev),
                 "_rn": prev[0]["_rn"] if prev else len(group)}
            group[market] = (r, (prev[1] if prev else False) or source in ("snapshot", "rest_repair"))
    yield from sorted(flush(), key=lambda r: r["_rn"])


def top_changes(con, path):
    """iter_top_changes as a list (small files and tests)."""
    return [{k: v for k, v in r.items() if k != "_rn"} for r in iter_top_changes(con, path)]


def book_counts(con, path):
    """Counts for daily_quality from one venue book file: book_rows, suspect_rows, markets, rest_repairs, and
    suspect_tops (each suspect row's best bids and marked levels, to decide in Python whether the best level
    itself was marked; suspect rows are about 1% of Polymarket rows)."""
    p = _sql_str(path)
    rows, suspect, markets, repairs = con.execute(
        f"SELECT count(*), count(*) FILTER (WHERE suspect), count(DISTINCT market), "
        f"count(*) FILTER (WHERE source = 'rest_repair') FROM read_parquet({p})").fetchall()[0]
    tops = [{"yb": yb, "nb": nb, "suspect": True, "suspect_levels": _decode_levels(levels)}
            for yb, nb, levels in con.execute(
                f"SELECT yes_bids[1].price, no_bids[1].price, {_levels_col(con, path)} "
                f"FROM read_parquet({p}) WHERE suspect").fetchall()]
    return {"book_rows": rows, "suspect_rows": suspect, "markets": markets, "rest_repairs": repairs,
            "suspect_tops": tops}


# ---- one pair's quote ------------------------------------------------------------------------------

def quote_values(pair, kalshi_top, poly_top, ts_ms):
    """Gap, size, tradable flag and return per year in both directions, from each venue's best bids.

    gap_<d>_c       edge.walk's top edge at the best prices: $1 minus both best offers minus both taker fees,
                    in cents per contract
    size_<d>        contracts at those prices (the smaller of the two best sizes)
    tradable_<d>    buying that size profits after Kalshi's fee round-up per order and meets Polymarket's minimum
    ann_<d>_pct     gap / (both offers + fees), annualized to est_resolution; empty unless the gap is positive
    A missing bid on either leg leaves that direction empty (tradable False)."""
    legs = {"pyes_kno": (poly_top.get("nb"), poly_top.get("ns"), kalshi_top.get("yb"), kalshi_top.get("ys")),
            "pno_kyes": (poly_top.get("yb"), poly_top.get("ys"), kalshi_top.get("nb"), kalshi_top.get("ns"))}
    pr, kr = pair["poly_fee_rate"], pair["kalshi_fee_rate"]
    out = {}
    for d, (p_bid, p_size, k_bid, k_size) in legs.items():
        if None in (p_bid, p_size, k_bid, k_size):
            out.update({f"gap_{d}_c": None, f"size_{d}": None, f"tradable_{d}": False, f"ann_{d}_pct": None})
            continue
        poly_asks = asks_from_opposite_bids([(p_bid, p_size)])
        kalshi_asks = asks_from_opposite_bids([(k_bid, k_size)])
        fill = walk(poly_asks, kalshi_asks, pr, kr, poly_min_size=pair.get("poly_min_order") or 0.0)
        ann = None
        if fill.top_edge > 0 and pair.get("est_resolution"):
            pp, kp = poly_asks[0][0], kalshi_asks[0][0]
            cost = pp + kp + taker_fee(pr, pp) + taker_fee(kr, kp)
            a = economics.annualize(fill.top_edge / cost, ts_ms, pair["est_resolution"])
            ann = None if a is None else round(a * 100, 2)
        out.update({f"gap_{d}_c": round(fill.top_edge * 100, 4), f"size_{d}": min(p_size, k_size),
                    f"tradable_{d}": bool(fill.size > 0 and fill.profit > 0), f"ann_{d}_pct": ann})
    return out


def top_suspect(venue, top):
    """True if a market's best level may be wrong: any suspect Kalshi row (levels unknown); a suspect Polymarket
    row with unknown levels, or with a marked level at or above the best bid on its side (the true best may differ).
    The episodes apply the same rule to every level a walk used (episodes.walk_uncertain)."""
    if not top.get("suspect"):
        return False
    if venue == "kalshi" or top.get("suspect_levels") is None:
        return True
    for side, price in top["suspect_levels"]:
        best = top.get("yb") if side == "yes" else top.get("nb")
        if best is None or price >= best - 1e-9:
            return True
    return False


# ---- the pair_quotes builder -----------------------------------------------------------------------

class QuoteBuilder:
    """Turns time-ordered market updates and coverage changes into pair_quotes rows.

    A pair is covered while both of its markets are current: a market becomes current with its next update and
    stops being current at a coverage hole (the episodes' rules). Each pair always has exactly one open row; a
    new row opens when the pair's state (covered, both venues' best bids and sizes, suspect) changes, and the
    previous row's dur_ms runs to that moment. Rows of zero length are dropped. changed_venue names the venue
    whose update changed the state (Kalshi if both did in the same ms); it is empty on a hole, on the row where
    coverage resumes, and on a midnight split. Ages restart when a market becomes current again (its price
    during a hole is unknown)."""

    def __init__(self, pairs, day_start_ms, seed=None):
        self.tops, self.price_ms, self.valid = {}, {}, set()
        self.open, self.state, self.done = {}, {}, []
        self._set_pairs(pairs)
        if seed:
            self._seed(seed)
        self.midnight(day_start_ms, pairs)

    @staticmethod
    def _keys(pair):
        return ("kalshi", pair["kalshi_ticker"]), ("poly", pair["poly_yes_token"])

    def _set_pairs(self, pairs):
        self.pairs = {p["pair_id"]: p for p in pairs}
        self.by_market = collections.defaultdict(list)
        for p in pairs:
            for key in self._keys(p):
                self.by_market[key].append(p)

    def _seed(self, rows):
        """Restore the end of the previous day from its pair_quotes rows (each pair's last row)."""
        for r in rows:
            pair = self.pairs.get(r["pair_id"])
            if pair is None or not r.get("covered"):
                continue
            for (venue, market), prefix, age in zip(self._keys(pair), ("k", "p"), ("k_age_ms", "p_age_ms")):
                key = (venue, market)
                was_suspect = self.tops.get(key, {}).get("suspect", False)
                self.tops[key] = {"yb": r[f"{prefix}_yes_bid"], "ys": r[f"{prefix}_yes_size"],
                                  "nb": r[f"{prefix}_no_bid"], "ns": r[f"{prefix}_no_size"],
                                  "suspect": bool(r.get("suspect")) or was_suspect, "suspect_levels": None}
                self.price_ms[key] = r["ts_ms"] - r[age]
                self.valid.add(key)

    def _make(self, pair, ms, changed):
        kk, pk = self._keys(pair)
        covered = kk in self.valid and pk in self.valid
        row = {"pair_id": pair["pair_id"], "ts_ms": ms, "dur_ms": None, "covered": covered,
               "changed_venue": changed if covered else None}
        if not covered:
            row.update({c: None for c in VALUE_COLUMNS})
            return row, (False,)
        kt, pt = self.tops[kk], self.tops[pk]
        suspect = top_suspect("kalshi", kt) or top_suspect("poly", pt)
        for prefix, t in (("k", kt), ("p", pt)):
            row.update({f"{prefix}_yes_bid": t["yb"], f"{prefix}_yes_size": t["ys"],
                        f"{prefix}_no_bid": t["nb"], f"{prefix}_no_size": t["ns"]})
        row.update(quote_values(pair, kt, pt, ms))
        row.update(k_age_ms=ms - self.price_ms[kk], p_age_ms=ms - self.price_ms[pk], suspect=suspect)
        return row, (True, kt["yb"], kt["ys"], kt["nb"], kt["ns"], pt["yb"], pt["ys"], pt["nb"], pt["ns"], suspect)

    def _close(self, pid, ms):
        row = self.open.pop(pid, None)
        if row is not None:
            row["dur_ms"] = ms - row["ts_ms"]
            if row["dur_ms"] > 0:
                self.done.append(row)

    def _refresh(self, ms, pids, changed=None):
        for pid in pids:
            pair = self.pairs.get(pid)
            if pair is None:
                continue
            row, state = self._make(pair, ms, (changed or {}).get(pid))
            if state == self.state.get(pid):
                continue
            prev = self.open.get(pid)
            if prev is not None and not prev["covered"]:
                row["changed_venue"] = None            # coverage resumes: not a price move
            self._close(pid, ms)
            self.open[pid], self.state[pid] = row, state

    def apply(self, ms, updates):
        """Updates received in one millisecond: [(venue, market, top)], top as from top_changes."""
        changed = {}
        for venue, market, t in updates:
            key = (venue, market)
            old = self.tops.get(key)
            if old is None or key not in self.valid or (old["yb"], old["nb"]) != (t["yb"], t["nb"]):
                self.price_ms[key] = ms
            self.tops[key] = t
            self.valid.add(key)
            for p in self.by_market.get(key, []):
                pid = p["pair_id"]
                changed[pid] = "kalshi" if "kalshi" in (venue, changed.get(pid)) else venue
        self._refresh(ms, list(changed), changed)

    def invalidate_venue(self, ms, venue):
        """A venue's feed disconnected: none of its books are current until each market updates again."""
        self.valid = {k for k in self.valid if k[0] != venue}
        self._refresh(ms, {p["pair_id"] for k, ps in self.by_market.items() if k[0] == venue for p in ps})

    def invalidate_market(self, ms, venue, market):
        """One market closed (or otherwise stopped being current)."""
        self.valid.discard((venue, market))
        self._refresh(ms, {p["pair_id"] for p in self.by_market.get((venue, market), [])})

    def hole_all(self, ms):
        """The recorder stopped (or died): nothing is current."""
        self.valid.clear()
        self._refresh(ms, list(self.pairs))

    def midnight(self, day_start_ms, pairs):
        """Start a day: close any open rows, take the day's pairs, and open each pair's row at the day start
        from the current state (changed_venue empty)."""
        for pid in list(self.open):
            self._close(pid, day_start_ms)
        self.state.clear()
        self._set_pairs(pairs)
        for pid, pair in self.pairs.items():
            self.open[pid], self.state[pid] = self._make(pair, day_start_ms, None)

    def drain(self):
        """The rows finished so far (in the order they finished), removed from the builder."""
        out, self.done = self.done, []
        return [{c: r[c] for c in COLUMNS} for r in out]

    def finish(self, end_ms):
        """Close every open row at end_ms and return the remaining finished rows (sorted by pair, then time)."""
        for pid in list(self.open):
            self._close(pid, end_ms)
        self.state.clear()
        return sorted(self.drain(), key=lambda r: (r["pair_id"], r["ts_ms"]))


# ---- the run over days -----------------------------------------------------------------------------

DAY_MS = 86_400_000
PAIR_FIELDS = ["pair_id", "family", "rule_status", "rule_note", "est_resolution", "kalshi_ticker", "kalshi_question",
               "kalshi_fee_rate", "kalshi_maker_fee_rate", "poly_market_id", "poly_question", "poly_yes_token",
               "poly_condition_id", "poly_fee_rate", "poly_maker_fee_rate", "poly_min_order", "tbill_pct"]
_FLOAT_FIELDS = {"kalshi_fee_rate", "kalshi_maker_fee_rate", "poly_fee_rate", "poly_maker_fee_rate",
                 "poly_min_order", "tbill_pct"}
PAIRS_SCHEMA = pa.schema([(f, pa.float64() if f in _FLOAT_FIELDS else pa.string()) for f in PAIR_FIELDS])
DAILY_QUALITY_SCHEMA = pa.schema(
    [("venue", pa.string())] + [(c, pa.int64()) for c in ("markets", "book_rows", "suspect_rows",
                                                          "suspect_top_rows", "repairs", "disconnects")]
    + [("hole_min", pa.float64()), ("trades", pa.int64()), ("trades_untimed", pa.int64()),
       ("complete", pa.bool_()), ("incomplete_reason", pa.string())])
MISSING_PREVIOUS = "previous day's results missing: started from empty books"
VENUES = ("kalshi", "poly")
_COVERAGE_RULES = ("started", "stopped", "disconnected", "market_closed")


def _day_before(d):
    from datetime import date, timedelta
    return (date.fromisoformat(d) - timedelta(days=1)).isoformat()


def _live_day(data, d):
    """Day d has book files and they are not polling-era data."""
    return bool(data.files("books", d)) and replay.era(data, d) == "live"


def previous_day_recorded(data, d):
    """The day before d was recorded live: if d starts without its results, d starts from empty books for want of
    them (rather than because nothing came before) and is flagged incomplete (design §4.3)."""
    return _live_day(data, _day_before(d))


def _day_start_ms(d):
    from datetime import datetime, timezone
    return int(datetime.fromisoformat(d).replace(tzinfo=timezone.utc).timestamp() * 1000)


def _pair_row(pair, tbill):
    row = {}
    for f in PAIR_FIELDS[:-1]:
        v = pair.get(f)
        row[f] = None if v is None else (float(v) if f in _FLOAT_FIELDS else str(v))
    row["tbill_pct"] = None if tbill is None else float(tbill)
    return row


def _holes(events, venue, day_end):
    """(disconnects, minutes) for one venue: from each venue disconnect or recorder stop to the next reconnect or
    start, capped at the end of the day. A recorder that died without a clean stop isn't counted here (its
    pair_quotes rows still show the hole, from its last book row)."""
    n, minutes, down_since = 0, 0.0, None
    for e in events:
        mine = e["venue"] == venue or e["venue"] == "recorder"
        if not mine:
            continue
        if e["event"] in ("disconnected", "stopped") and down_since is None:
            n, down_since = n + 1, e["recv_ms"]
        elif e["event"] in ("connected", "started") and down_since is not None:
            minutes += (e["recv_ms"] - down_since) / 60_000
            down_since = None
    if down_since is not None:
        minutes += max(day_end - down_since, 0) / 60_000
    return n, round(minutes, 2)


def _quality(data, d, events, day_end):
    out = []
    for venue in VENUES:
        q = {"venue": venue, "markets": 0, "book_rows": 0, "suspect_rows": 0, "suspect_top_rows": 0, "repairs": 0}
        rest_repairs = 0
        for _, path in data.files("books", d, venue=venue):
            c = book_counts(data.con, path)
            for k in ("markets", "book_rows", "suspect_rows"):
                q[k] += c[k]
            q["suspect_top_rows"] += sum(top_suspect(venue, t) for t in c["suspect_tops"])
            rest_repairs += c["rest_repairs"]
        q["repairs"] = (sum(1 for e in events if e["venue"] == "kalshi" and e["event"] == "resync")
                        if venue == "kalshi" else rest_repairs)
        q["disconnects"], q["hole_min"] = _holes(events, venue, day_end)
        q["trades"] = q["trades_untimed"] = 0
        for _, path in data.files("trades", d, venue=venue):
            n, untimed = data.con.execute(f"SELECT count(*), count(*) FILTER (WHERE recv_ms IS NULL) "
                                          f"FROM read_parquet({_sql_str(path)})").fetchall()[0]
            q["trades"] += n
            q["trades_untimed"] += untimed
        out.append(q)
    return out


def _ticks(data, d):
    """Both venues' top-of-book changes for day d, streamed and grouped by millisecond:
    yields (ms, [(venue, market, top)])."""
    import heapq
    def stream(order, venue, path):
        for i, r in enumerate(iter_top_changes(data.con, path)):
            yield r["ts_ms"], order, i, venue, r
    streams = [stream(order, venue, path) for order, venue in enumerate(VENUES)
               for _, path in data.files("books", d, venue=venue)]
    cur, group = None, []
    for ms, _, _, venue, r in heapq.merge(*streams, key=lambda x: x[:3]):
        if ms != cur and group:
            yield cur, group
            group = []
        cur = ms
        group.append((venue, r["market"], r))
    if group:
        yield cur, group


class MemorySink:
    """Collects the tables in memory: {date: {"pair_quotes", "pairs", "daily_quality"}} (tests, small runs)."""

    def __init__(self):
        self.result = {}

    def pair_quotes(self, d, rows):
        self.result.setdefault(d, {"pair_quotes": []})["pair_quotes"].extend(rows)

    def day(self, d, pairs, quality):
        t = self.result.setdefault(d, {"pair_quotes": []})
        t["pair_quotes"].sort(key=lambda r: (r["pair_id"], r["ts_ms"]))
        t["pairs"], t["daily_quality"] = pairs, quality


class FileSink:
    """Writes each day as <out>/results/<table>/date=D/part-0.parquet with bounded memory: pair_quotes rows are
    appended to a temporary file in batches, then DuckDB (which spills to disk) sorts it by pair and time."""

    def __init__(self, out_dir, con=None):
        import duckdb
        self.out_dir, self.con = out_dir, con or duckdb.connect()
        self.writers = {}

    def _tmp(self, d):
        return _table_path(self.out_dir, "pair_quotes", d) + ".unsorted"

    def pair_quotes(self, d, rows):
        import os
        import pyarrow.parquet as pq
        if not rows:
            return
        if d not in self.writers:
            os.makedirs(os.path.dirname(self._tmp(d)), exist_ok=True)
            self.writers[d] = pq.ParquetWriter(self._tmp(d), PAIR_QUOTES_SCHEMA, compression="zstd")
        self.writers[d].write_table(pa.Table.from_pylist(rows, schema=PAIR_QUOTES_SCHEMA))

    def day(self, d, pairs, quality):
        import os
        import pyarrow.parquet as pq
        final = _table_path(self.out_dir, "pair_quotes", d)
        os.makedirs(os.path.dirname(final), exist_ok=True)
        writer = self.writers.pop(d, None)
        if writer is None:
            pq.write_table(pa.Table.from_pylist([], schema=PAIR_QUOTES_SCHEMA), final, compression="zstd")
        else:
            writer.close()
            self.con.execute(f"COPY (SELECT * FROM read_parquet({_sql_str(self._tmp(d))}, hive_partitioning = false) "
                             f"ORDER BY pair_id, ts_ms) "
                             f"TO {_sql_str(final)} (FORMAT parquet, COMPRESSION zstd)")
            os.remove(self._tmp(d))
        for table, rows in (("pairs", pairs), ("daily_quality", quality)):
            path = _table_path(self.out_dir, table, d)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            pq.write_table(pa.Table.from_pylist(rows, schema=SCHEMAS[table]), path, compression="zstd")


def run_research(data, from_date=None, to_date=None, seed=None, today=None, log=print, sink=None,
                 flush_rows=FLUSH_ROWS, incomplete=()):
    """The research tables for each live day in the range: {date: {"pair_quotes", "pairs", "daily_quality"}}.

    Consecutive days carry their state across midnight; the first day starts from seed (the previous day's last
    pair_quotes row per pair) if given, else empty. A day after a missing day starts empty. A complete day's rows
    run to midnight; today's (d >= today, UTC) run to its last event.

    With a sink (e.g. FileSink), rows are handed over in batches of flush_rows and the processed dates are
    returned; without one, the tables are returned in memory."""
    import heapq
    from datetime import datetime, timezone
    today = today or datetime.now(timezone.utc).date().isoformat()
    dates = [d for d in data.dates("books") if (not from_date or d >= from_date) and (not to_date or d <= to_date)]
    memory = sink is None
    sink = sink or MemorySink()
    processed, builder, prev, last_ms, unseeded = [], None, None, None, False
    for d in dates:
        if replay.era(data, d) == "legacy":
            log(f"{d}: polling-era data, skipped (research tables cover live days only)")
            continue
        pairs, used = data.pairs(d)
        start = _day_start_ms(d)
        end = start + DAY_MS
        if builder is not None and prev is not None and _day_start_ms(prev) + DAY_MS == start:
            builder.midnight(start, pairs)
        else:
            first = builder is None
            builder = QuoteBuilder(pairs, start, seed=seed if first else None)
            last_ms = start if first and seed else None     # seeded: the previous day was live until midnight
            unseeded = not (first and seed)
        all_events = replay.coverage(data, d)
        events = [(e["recv_ms"], 0, i, e) for i, e in enumerate(all_events) if e["event"] in _COVERAGE_RULES]
        ticks = ((ms, 1, 0, group) for ms, group in _ticks(data, d))
        down, last_event = False, start
        for ms, kind, _, item in heapq.merge(events, ticks, key=lambda x: (x[0], x[1], x[2])):
            last_event = max(last_event, ms)
            if kind == 1:
                builder.apply(ms, item)
                last_ms = ms
                if len(builder.done) >= flush_rows:
                    sink.pair_quotes(d, builder.drain())
                continue
            e = item
            if e["venue"] == "recorder" and e["event"] == "stopped":
                builder.hole_all(ms)
                down = True
            elif e["venue"] == "recorder" and e["event"] == "started":
                if not down and last_ms is not None:          # started without a stop: died after its last row
                    builder.hole_all(max(last_ms, start))
                builder.hole_all(ms)
                down = False
            elif e["event"] == "disconnected" and e["venue"] in VENUES:
                builder.invalidate_venue(ms, e["venue"])
            elif e["event"] == "market_closed" and e["venue"] in VENUES:
                builder.invalidate_market(ms, e["venue"], e.get("market") or e.get("token"))
        sink.pair_quotes(d, builder.finish(end if d < today else last_event))
        tbill = data.tbill(d)[0]
        reasons = list(incomplete)
        if unseeded and previous_day_recorded(data, d):
            reasons.append(MISSING_PREVIOUS)            # the previous live day's results were not there to start from
        unseeded = False                                # the next consecutive day starts from this one
        quality = [dict(q, complete=not reasons, incomplete_reason="; ".join(reasons) or None)
                   for q in _quality(data, d, all_events, end)]
        sink.day(d, [_pair_row(p, tbill) for p in pairs], quality)
        log(f"{d}: done, {len(pairs)} pairs ({used})")
        processed.append(d)
        prev = d
    return sink.result if memory else processed


# ---- output, seeding, checks -----------------------------------------------------------------------

SCHEMAS = {"pair_quotes": PAIR_QUOTES_SCHEMA, "pairs": PAIRS_SCHEMA, "daily_quality": DAILY_QUALITY_SCHEMA}
BASKET_DIRECTION = {"P_YES+K_NO": "pyes_kno", "P_NO+K_YES": "pno_kyes"}


def _table_path(out_dir, table, d):
    import os
    return os.path.join(out_dir, "results", table, f"date={d}", "part-0.parquet")


def write_tables(out_dir, result):
    """Write in-memory tables ({date: tables}) with FileSink's layout. Returns the dates written."""
    sink = FileSink(out_dir)
    for d, tables in sorted(result.items()):
        sink.pair_quotes(d, tables["pair_quotes"])
        sink.day(d, tables["pairs"], tables["daily_quality"])
    return sorted(result)


def load_seed(out_dir, d, data=None):
    """Each pair's last pair_quotes row from the day before d: from out_dir if that day was written there, else from
    data's store (curated/results/pair_quotes, e.g. published the night before), else None.

    Reads the file in batches and turns only each batch's latest row per pair into a dict: a day can hold 300k+ rows."""
    import os
    from datetime import date, timedelta
    import pyarrow.parquet as pq
    prev = (date.fromisoformat(d) - timedelta(days=1)).isoformat()
    path = _table_path(out_dir, "pair_quotes", prev) if out_dir else None
    if not path or not os.path.exists(path):
        found = data.files("results/pair_quotes", prev) if data is not None else []
        if not found:
            return None
        path = found[0][1]
    last = {}
    # ParquetFile reads the file alone (read_table would add date from the path).
    for batch in pq.ParquetFile(path).iter_batches(batch_size=FETCH_ROWS):
        latest = {}
        for i, (pid, ts) in enumerate(zip(batch.column("pair_id").to_pylist(), batch.column("ts_ms").to_pylist())):
            if pid not in latest or ts > latest[pid][1]:
                latest[pid] = (i, ts)
        for r in batch.take([i for i, _ in latest.values()]).to_pylist():
            if r["pair_id"] not in last or r["ts_ms"] > last[r["pair_id"]]["ts_ms"]:
                last[r["pair_id"]] = r
    return [last[k] for k in sorted(last)]


def check_against_episodes(quote_rows, episodes):
    """Consistency with the episodes over the same days (design §3.5). episodes: episodes.Run.tracker.done.

    outside_episode     tradable-at-top rows (covered, tradable in a direction) whose start isn't inside an
                        episode of the same pair and direction; expected 0
    start_without_gap   live episodes whose start isn't covered by a row with a positive gap in that direction;
                        expected 0
    (An episode can exist without a tradable top row: deeper levels can add size the top alone lacks.)"""
    import bisect
    eps = collections.defaultdict(list)
    for ep in episodes:
        if ep.get("live", True):
            eps[(ep["pair"]["pair_id"], BASKET_DIRECTION[ep["basket"]])].append((ep["start"], ep["end"]))
    for v in eps.values():
        v.sort()
    rows = collections.defaultdict(list)
    for r in quote_rows:
        rows[r["pair_id"]].append(r)
    for v in rows.values():
        v.sort(key=lambda r: r["ts_ms"])
    out = {"episodes": sum(len(v) for v in eps.values()), "tradable_rows": 0, "outside_episode": 0,
           "start_without_gap": 0, "examples": []}
    for pid, prs in rows.items():
        for r in prs:
            for d in DIRECTIONS:
                if not (r["covered"] and r[f"tradable_{d}"]):
                    continue
                out["tradable_rows"] += 1
                spans = eps.get((pid, d), [])
                i = bisect.bisect_right(spans, (r["ts_ms"], float("inf"))) - 1
                if i < 0 or not (spans[i][0] <= r["ts_ms"] <= spans[i][1]):
                    out["outside_episode"] += 1
                    out["examples"].append(("outside_episode", pid, d, r["ts_ms"]))
    for (pid, d), spans in eps.items():
        prs = rows.get(pid, [])
        starts = [r["ts_ms"] for r in prs]
        for start, _ in spans:
            i = bisect.bisect_right(starts, start) - 1
            r = prs[i] if i >= 0 else None
            ok = (r is not None and start < r["ts_ms"] + r["dur_ms"] and r["covered"]
                  and (r[f"gap_{d}_c"] or 0) > 0)
            if not ok:
                out["start_without_gap"] += 1
                out["examples"].append(("start_without_gap", pid, d, start))
    out["examples"] = out["examples"][:20]
    return out


def summary_from_files(out_dir, dates):
    """Per day, from the written files: rows, MB, covered pair-hours, and the shares of covered time with a positive
    gap after fees, a tradable gap, and a tradable gap whose return per year beats that day's T-bill (arbitrage
    only, without the interest the venues pay)."""
    import os
    import duckdb
    con = duckdb.connect()
    lines = ["date        rows     MB  covered pair-h  gap>0 %  tradable %  beats T-bill %"]
    for d in dates:
        path = _table_path(out_dir, "pair_quotes", d)
        pairs = _table_path(out_dir, "pairs", d)
        rows, cov, pos, trd, beat = con.execute(f"""
            SELECT count(*), sum(dur_ms) FILTER (WHERE covered),
                   sum(dur_ms) FILTER (WHERE covered AND greatest(coalesce(gap_pyes_kno_c, -1), coalesce(gap_pno_kyes_c, -1)) > 0),
                   sum(dur_ms) FILTER (WHERE covered AND (tradable_pyes_kno OR tradable_pno_kyes)),
                   sum(dur_ms) FILTER (WHERE covered AND ((tradable_pyes_kno AND ann_pyes_kno_pct > p.tbill_pct)
                                                       OR (tradable_pno_kyes AND ann_pno_kyes_pct > p.tbill_pct)))
            FROM read_parquet({_sql_str(path)}) q LEFT JOIN read_parquet({_sql_str(pairs)}) p USING (pair_id)
        """).fetchall()[0]
        pct = (lambda x: f"{100 * (x or 0) / cov:8.2f}") if cov else (lambda x: "       -")
        lines.append(f"{d} {rows:8d} {os.path.getsize(path) / 1e6:6.2f} {(cov or 0) / 3.6e6:15.1f} {pct(pos)} "
                     f"{pct(trd)}   {pct(beat)}")
    return lines
