"""A day's starting state for the episodes and maker replays (docs/RESEARCH_PAGE_DESIGN.md §4.5).

Each day stands alone, but must not start blind: every market's book is taken from the previous day's end-of-day
state, which the nightly processing saves (curated/_state/books/date=D.json), cut to the 25 levels the curated book
rows keep. Which of those books count as current at 00:00 comes from the previous day's pair_quotes: both markets of
a pair that was covered on its last row. The state file alone can't tell (it keeps closed markets and a venue that
disconnected before midnight); pair_quotes' covered flag carries that history from day to day. Accepted limit, shared
with the research tables (§3.6): a pair in a coverage hole at midnight waits for both venues.
"""
from dataclasses import dataclass
from datetime import date, timedelta

from analysis import research
from recorder import compact


@dataclass
class Seed:
    rows: dict              # (venue, market) -> replay-shaped row (ts_ms = day start, source "seed")
    valid: set              # (venue, market) whose book is current at the day start
    day_start_ms: int


def day_seed(data, d, results_dir=None):
    """Day d's starting state from day d-1's end-of-day books and pair_quotes (results_dir first, then the store),
    or None if either is missing: the caller then starts from empty books and says so."""
    prev = (date.fromisoformat(d) - timedelta(days=1)).isoformat()
    raw = data.read_key(compact.state_key(prev))
    last = research.load_seed(results_dir, d, data)
    if raw is None or last is None:
        return None
    state = compact.parse_state(raw)
    start = research._day_start_ms(d)
    rows = {}
    for venue in ("kalshi", "poly"):
        for market, book in state[venue].items():
            rows[(venue, market)] = {"ts_ms": start, "venue": venue, "market": market, "source": "seed",
                                     "suspect": False, "suspect_levels": None,
                                     "yes_bids": book.yes_bids(), "no_bids": book.no_bids()}
    pairs = {p["pair_id"]: p for p in data.pairs(prev)[0]}
    valid = set()
    for r in last:
        p = pairs.get(r["pair_id"])
        if p is not None and r["covered"]:
            valid |= {("kalshi", p["kalshi_ticker"]), ("poly", p["poly_yes_token"])}
    return Seed(rows, valid & set(rows), start)
