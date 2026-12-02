"""A published-results fixture for the query library's tests: a store folder holding the Parquet files the research
page reads, in the layout the nightly job publishes, with the column types the writers use.

    fx = Fixture(folder)
    fx.add("pair_quotes", "2026-11-20", [quote(pair_id="A", dur_ms=60_000, gap_pyes_kno_c=1.5)])
    fx.add("daily_quality", "2026-11-20", [quality(venue="kalshi"), quality(venue="poly")])
    fx.add("books", "2026-11-20", rows, venue="kalshi")
    fx.finish()                         # writes curated/manifest.json
    data = fx.data()                    # analysis.data.open_data(folder)

Layout: curated/results/<table>/date=D/part-0.parquet for the result tables (pair_quotes, pairs, daily_quality,
episodes, maker_fills_baseline, maker_fills_live); curated/<table>/venue=V/date=D/part-0.parquet for books and
trades; curated/coverage/date=D/part-0.parquet for coverage (its venue is a column, not a folder). Adding to the same
table and date again keeps the earlier rows.

Row builders (quote, episode, fill_live, fill_baseline, pair, quality) return a dict with a default for every column;
keyword arguments replace defaults, and a name that is not a column of the table is a TypeError. Defaults are those of
a row that says as little as possible: bids, sizes, gaps and returns are NULL, `covered` is true, `suspect` and every
other flag false, `changed_venue` is NULL and both ages are 1000 ms (so a default row never counts as a price
change). ts_ms is 0: give it day_ms(date) + offset where the time of day matters.
"""
import datetime
import decimal
import os
import sys

import pyarrow as pa
import pyarrow.parquet as pq

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from analysis import episodes, maker_baseline, maker_live, research  # noqa: E402
from analysis.data import open_data  # noqa: E402
from recorder.compact import BOOKS_SCHEMA, COVERAGE_SCHEMA, TRADES_SCHEMA, write_manifest  # noqa: E402
from recorder.store import LocalStore  # noqa: E402

RESULT_SCHEMAS = {
    "pair_quotes": research.PAIR_QUOTES_SCHEMA,
    "pairs": research.PAIRS_SCHEMA,
    "daily_quality": research.DAILY_QUALITY_SCHEMA,
    "episodes": episodes.EPISODES_SCHEMA,
    "maker_fills_baseline": maker_baseline.SCHEMA,
    "maker_fills_live": maker_live.SCHEMA,
}
VENUE_SCHEMAS = {"books": BOOKS_SCHEMA, "trades": TRADES_SCHEMA}      # partitioned by venue and date
DATE_SCHEMAS = {"coverage": COVERAGE_SCHEMA}                          # partitioned by date only


def day_ms(date):
    """Epoch milliseconds of 00:00 UTC on a day given as 'YYYY-MM-DD'."""
    day = datetime.datetime.fromisoformat(date).replace(tzinfo=datetime.timezone.utc)
    return int(day.timestamp() * 1000)


def as_plain(rows):
    """Query rows as plain tuples with Decimal turned into float, so tests compare ordinary numbers."""
    return [tuple(float(v) if isinstance(v, decimal.Decimal) else v for v in row) for row in rows]


def _builder(schema, defaults):
    """A function building one row of the table: every column, from `defaults` (False for a flag, else NULL), with
    keyword arguments replacing them."""
    columns = set(schema.names)
    unknown = set(defaults) - columns
    assert not unknown, "defaults for columns that are not in the table: %s" % sorted(unknown)

    def build(**changes):
        wrong = set(changes) - columns
        if wrong:
            raise TypeError("not a column of this table: %s" % ", ".join(sorted(wrong)))
        row = {f.name: False if pa.types.is_boolean(f.type) else None for f in schema}
        row.update(defaults)
        row.update(changes)
        return row

    return build


quote = _builder(research.PAIR_QUOTES_SCHEMA, {
    "pair_id": "P", "ts_ms": 0, "dur_ms": 1000, "covered": True, "k_age_ms": 1000, "p_age_ms": 1000,
    "tradable_pyes_kno": False, "tradable_pno_kyes": False})

pair = _builder(research.PAIRS_SCHEMA, {
    "pair_id": "P", "family": "fam", "rule_status": "read-close", "est_resolution": "2027-11-18",
    "kalshi_ticker": "K", "kalshi_question": "Will X?", "kalshi_fee_rate": 0.01, "kalshi_maker_fee_rate": 0.0,
    "poly_market_id": "1", "poly_question": "Will X?", "poly_yes_token": "Y", "poly_condition_id": "c",
    "poly_fee_rate": 0.01, "poly_maker_fee_rate": 0.0, "poly_min_order": 0.0, "tbill_pct": 4.0})

quality = _builder(research.DAILY_QUALITY_SCHEMA, {
    "venue": "kalshi", "markets": 0, "book_rows": 0, "suspect_rows": 0, "suspect_top_rows": 0, "repairs": 0,
    "disconnects": 0, "hole_min": 0.0, "trades": 0, "trades_untimed": 0, "complete": True})

episode = _builder(episodes.EPISODES_SCHEMA, {
    "pair_id": "P", "family": "fam", "rule_status": "read-close", "basket": "P_YES+K_NO",
    "start_utc": "2026-11-20 00:00:00", "cycles": 1, "end_reason": "closed"})

fill_baseline = _builder(maker_baseline.SCHEMA, {
    "model": "queue", "pair_id": "P", "family": "fam", "maker_venue": "kalshi", "side": "yes",
    "fill_utc": "2026-11-20 00:00:00", "kind": "trade"})

fill_live = _builder(maker_live.SCHEMA, {
    "cancel_model": "pessimistic", "latency_ms": 250, "pair_id": "P", "family": "fam", "maker_venue": "kalshi",
    "side": "yes", "placed_utc": "2026-11-20 00:00:00", "fill_utc": "2026-11-20 00:00:00", "kind": "trade",
    "rule_status": "read-close"})


class Fixture:
    def __init__(self, root):
        self.root = root
        self._rows = {}               # (table, date, venue) -> rows written so far
        self.store = LocalStore(root)

    def _schema_and_key(self, table, date, venue):
        if table in RESULT_SCHEMAS and venue is None:
            return RESULT_SCHEMAS[table], "curated/results/%s/date=%s/part-0.parquet" % (table, date)
        if table in VENUE_SCHEMAS and venue is not None:
            return VENUE_SCHEMAS[table], "curated/%s/venue=%s/date=%s/part-0.parquet" % (table, venue, date)
        if table in DATE_SCHEMAS and venue is None:
            return DATE_SCHEMAS[table], "curated/%s/date=%s/part-0.parquet" % (table, date)
        raise ValueError("cannot add %r%s: result tables and coverage take no venue, books and trades need one"
                         % (table, "" if venue is None else " for venue %r" % venue))

    def add(self, table, date, rows, venue=None):
        """Write (or extend) the file of one table, day and, for books and trades, venue."""
        schema, key = self._schema_and_key(table, date, venue)
        held = self._rows.setdefault((table, date, venue), [])
        held.extend(rows)
        path = os.path.join(self.root, *key.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        pq.write_table(pa.Table.from_pylist(held, schema=schema), path, compression="zstd")

    def finish(self):
        """Write curated/manifest.json, the index the readers use to find the files."""
        write_manifest(self.store)

    def data(self):
        return open_data(self.root)
