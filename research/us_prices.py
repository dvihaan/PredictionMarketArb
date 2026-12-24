"""Would the maker strategy work with the hedge on Polymarket US? The recorded Kalshi books, hedged at US prices.

    python -m research.us_prices fetch                       # US prices into the cache (public, no key; ~2 minutes)
    python -m research.us_prices run                         # control, US with and without the API rebate (~6 minutes)
    python -m research.us_prices run --fee us:0.11 --from 2026-12-01 --to 2026-12-05

No recorder is needed: Polymarket US publishes every market's price history by the minute. Its longPrice is the best
offer for Yes and its shortPrice the best offer for No (one minus the best Yes bid), which is what a hedge pays. The
live maker model (analysis/maker_live.py, unchanged) runs on the recorded Kalshi books and trades with those prices
as the other venue's book, so it decides its own quotes at US prices and fees. Only bids resting on Kalshi are
reported: a price history has no trades that could fill a bid on Polymarket US.

`--fee SOURCE:RATE` is one run: SOURCE is us, or intl for the control (the recorded international best prices looked at
once a minute in the same way); RATE is the taker rate in rate x p x (1 - p), or `recorded` for the fees of the day.
On 2026-12-24 the US API charged 0.0695 with 70% rebated (0.02085), offered through 2026-12-31.

What to know before reading the numbers:
  A price can be up to a minute old when the model uses it, which flatters the hedge. `profit` here hedges each fill
      again at the first price seen after it (at least the model's latency later).
  The history has no sizes. DEPTH contracts are assumed at the best price.
  When one side of a US book is empty the history fills in a made-up price (the two add up to exactly 1): `clean`
      drops it.
  When a result comes out, Kalshi moves at once and the US history can show the old price for minutes. The model then
      "hedges" at prices nobody would honour. us_pairs.json says from which day each pair is left out, and why.
The pairs are matched by hand-checked name (us_pairs.json); the US rules have not been reviewed like
docs/RULE_REVIEW.md. In an Oscars tie Polymarket US pays each winner an equal share of the $1.
"""
import argparse
import bisect
import collections
import datetime
import json
import multiprocessing
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import pyarrow as pa
import pyarrow.parquet as pq

from analysis import maker_live, seed
from analysis.data import DEFAULT_CACHE, ROOT, open_data
from recorder.compact import BOOKS_SCHEMA, COVERAGE_SCHEMA
from research import verdict

HISTORY = "https://gateway.polymarket.us/v1/price-history"
CACHE = os.path.join(DEFAULT_CACHE, "polymarket-us")
PER_SECOND = 13                 # the public limit is 20 requests a second
DEPTH = 1000.0                  # contracts assumed at the best price
MINUTE, DAY = 60_000, 86_400_000
FEES = ("intl:recorded", "us:0.02085", "us:0.0695")


def us_pairs(path=os.path.join(ROOT, "research", "us_pairs.json")):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def day_ms(d):
    return int(datetime.datetime.fromisoformat(d).replace(tzinfo=datetime.timezone.utc).timestamp() * 1000)


def shift(d, days):
    return (datetime.date.fromisoformat(d) + datetime.timedelta(days=days)).isoformat()


def days_between(first, last):
    return [shift(first, i) for i in range((datetime.date.fromisoformat(last)
                                            - datetime.date.fromisoformat(first)).days + 1)]


# ---- US prices -----------------------------------------------------------------------------------

def _price_path(cache, pair_id, d):
    return os.path.join(cache, d, pair_id + ".json")


def fetch(cache, pairs, days, log=print):
    """Download the missing days of every pair's minute prices. Returns how many could not be fetched."""
    lock, state = threading.Lock(), {"next": 0.0}

    def turn():
        with lock:
            at = max(time.time(), state["next"])
            state["next"] = at + 1 / PER_SECOND
        time.sleep(max(0.0, at - time.time()))

    def one(job):
        pair_id, d = job
        path = _price_path(cache, pair_id, d)
        if os.path.exists(path):
            return 0
        start = day_ms(d) // 1000
        url = HISTORY + "?" + urllib.parse.urlencode({
            "symbol": pairs[pair_id]["slug"], "timestamp.startTimestamp": start,
            "timestamp.endTimestamp": start + 86400, "fidelity": 1})
        error = None
        for attempt in range(6):
            turn()
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (research)"})
                with urllib.request.urlopen(req, timeout=40) as r:
                    history = json.load(r)["history"]
                break
            except (urllib.error.URLError, TimeoutError, ValueError, KeyError) as e:
                error = e
                time.sleep(1.5 * (attempt + 1))
        else:
            log(f"{pair_id} {d}: {error}")
            return 1
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".part", "w", encoding="utf-8") as f:
            json.dump([[int(h["timestamp"]), h.get("longPrice"), h.get("shortPrice")] for h in history], f)
        os.replace(path + ".part", path)
        return 0

    with ThreadPoolExecutor(10) as pool:
        return sum(pool.map(one, [(p, d) for p in pairs for d in days]))


def clean(yes, no):
    """(offer for Yes, offer for No), None where there is no real one: a settled 0 or 1, both when they cross, and
    the made-up side when they add up to exactly 1 (the real one is the cheaper: the empty side of a long shot is its
    bids, that of a near certainty its offers)."""
    yes = yes if yes is not None and 0 < yes < 1 else None
    no = no if no is not None and 0 < no < 1 else None
    if yes is None or no is None:
        return yes, no
    if yes + no < 1 - 1e-9:
        return None, None
    if yes + no < 1 + 1e-9:
        return (yes, None) if yes <= 0.5 else (None, no)
    return yes, no


def us_minutes(cache, pair_id, d):
    """[(ms, offer for Yes, offer for No)] for each minute of day d."""
    path = _price_path(cache, pair_id, d)
    if not os.path.exists(path):
        raise FileNotFoundError(f"no US prices for {pair_id} on {d}: run `python -m research.us_prices fetch` first")
    with open(path, encoding="utf-8") as f:
        return [(t * 1000, *clean(yes, no)) for t, yes, no in json.load(f) if t * 1000 < day_ms(d) + DAY]


def intl_minutes(data, d):
    """{pair_id: [(ms, offer for Yes, offer for No)]}: the recorded international best prices, once a minute."""
    rows = collections.defaultdict(list)
    for _, path in data.files("results/pair_quotes", d):
        for r in data.con.execute("SELECT pair_id, ts_ms, covered, p_yes_bid, p_no_bid FROM read_parquet(?) "
                                  "ORDER BY ts_ms", [path]).fetchall():
            rows[r[0]].append(r[1:])
    out = {}
    for pair_id, quotes in rows.items():
        times, minutes = [q[0] for q in quotes], []
        for ms in range(day_ms(d), day_ms(d) + DAY, MINUTE):
            i = bisect.bisect_right(times, ms) - 1
            if i >= 0:
                _, covered, yes_bid, no_bid = quotes[i]
                minutes.append((ms, 1 - no_bid if covered and no_bid else None,
                                1 - yes_bid if covered and yes_bid else None))
        out[pair_id] = minutes
    return out


# ---- the model on those prices -------------------------------------------------------------------

def book_rows(market, minutes):
    """Rows in the shape of the books table, one per change: an offer for No is a bid for Yes, and the reverse."""
    rows, last = [], None
    for ms, yes, no in minutes:
        if (yes, no) == last:
            continue
        last = (yes, no)
        rows.append({"ts_ms": ms, "server_ms": ms, "market": market, "source": "minute", "suspect": False,
                     "suspect_levels": None,
                     "yes_bids": [{"price": round(1 - no, 6), "size": DEPTH}] if no else [],
                     "no_bids": [{"price": round(1 - yes, 6), "size": DEPTH}] if yes else []})
    return rows


class SwappedData:
    """One day of the recorded data with Polymarket's books replaced, its trades and coverage events left out, only
    the matched pairs, and the given taker rate (None: the day's own)."""

    def __init__(self, data, d, minutes, rate, statuses, folder):
        self.data, self.con, self.day, self.rate = data, data.con, d, rate
        self.minutes, self.statuses, self.folder = minutes, statuses, folder

    def pairs(self, d):
        pairs, used = self.data.pairs(d)
        return [{**p, "rule_status": self.statuses.get(p["pair_id"], p["rule_status"]),
                 **({} if self.rate is None else {"poly_fee_rate": self.rate})}
                for p in pairs if p["pair_id"] in self.minutes], used

    def read_key(self, key):
        return self.data.read_key(key)

    def files(self, table, d, **parts):
        found = self.data.files(table, d, **parts)
        if table == "trades":
            return [f for f in found if f[0].get("venue") == "kalshi"]
        if table == "coverage":
            out = []
            for i, (entry, path) in enumerate(found):
                kept = os.path.join(self.folder, f"coverage{i}.parquet")
                rows = [r for r in pq.read_table(path).to_pylist() if r["venue"] in ("kalshi", "recorder")]
                pq.write_table(pa.Table.from_pylist(rows, schema=COVERAGE_SCHEMA), kept)
                out.append((entry, kept))
            return out
        if table != "books":
            return found
        path = os.path.join(self.folder, "books.parquet")
        if not os.path.exists(path):
            tokens = {p["pair_id"]: p["poly_yes_token"] for p in self.pairs(d)[0]}
            rows = [r for pid, token in tokens.items() for r in book_rows(token, self.minutes[pid])]
            pq.write_table(pa.Table.from_pylist(sorted(rows, key=lambda r: r["ts_ms"]), schema=BOOKS_SCHEMA), path)
        kalshi = [f for f in found if f[0].get("venue") == "kalshi"]
        return kalshi + [({"venue": "poly", "date": d, "key": "curated/books/venue=poly/part-0.parquet"}, path)]


def hedge_again(fill, minutes, rate, after_ms):
    """Profit of the fill hedged at the first price at or after after_ms, or None if there is none that day."""
    i = bisect.bisect_left(minutes, (after_ms,))
    if i >= len(minutes):
        return None
    offer = minutes[i][2] if fill["side"] == "yes" else minutes[i][1]
    if not offer:
        return None
    return fill["size"] * (1 - fill["price"] - offer - rate * offer * (1 - offer))


def fill_ms(fill):
    """The end of the fill's second (fill times are kept to the second)."""
    at = datetime.datetime.fromisoformat(fill["fill_utc"]).replace(tzinfo=datetime.timezone.utc)
    return int(at.timestamp() * 1000) + 999


def run_day(job):
    """The model's Kalshi-resting fills on one day of one run, each with its `profit` hedged again."""
    source, rate, d, cache, origin, latency = job
    data, matched = open_data(origin, None, shift(d, -1), d), us_pairs()
    matched = {p: v for p, v in matched.items() if d < v.get("skip_from", "9999")}
    if source == "us":
        minutes = {p: us_minutes(cache, p, d) for p in matched}
    else:
        minutes = {p: m for p, m in intl_minutes(data, d).items() if p in matched}
    with tempfile.TemporaryDirectory() as folder:
        swapped = SwappedData(data, d, minutes, rate, verdict.reviewed_statuses(), folder)
        model = maker_live.LiveMaker(swapped, log=lambda *_: None, latencies=(latency,), cancel_models=("pessimistic",))
        model._set_pairs(d)
        start = seed.day_seed(data, d)
        if start is not None:                 # Kalshi's books at midnight; the other venue's first minute follows
            start.rows = {k: v for k, v in start.rows.items() if k[0] == "kalshi"}
            start.valid = {k for k in start.valid if k[0] == "kalshi"}
            model.seed(start)
        fills = model.run([d], end_ms=day_ms(d) + DAY)
        rates = {p["pair_id"]: p["poly_fee_rate"] for p in swapped.pairs(d)[0]}
    out = []
    for f in fills:
        if f["maker_venue"] == "kalshi" and f["rule_status"] == "read-close":
            f["date"], f["model_profit"] = d, f["profit"]
            f["profit"] = hedge_again(f, minutes[f["pair_id"]], rates[f["pair_id"]], fill_ms(f) + latency)
            out.append(f)
    return out


def summary(fills, days):
    known = [f for f in fills if f["profit"] is not None]
    by_day = {d: 0.0 for d in days}
    for f in known:
        by_day[f["date"]] += f["profit"]
    bank = verdict.bankroll([dict(start=f["fill_utc"], pair_id=f["pair_id"], capital=f["size"] - f["profit"],
                                  profit=f["profit"], resolves=f["est_resolution"]) for f in known])
    bank.pop("taken")
    return {"fills": len(known), "no_price_to_hedge": len(fills) - len(known), "profit": verdict.total(known),
            "interval_95": verdict.interval(by_day.values()), "bankroll": bank,
            "by_family": verdict.group(known, "family"),
            "top_pairs": dict(list(verdict.group(known, "pair_id").items())[:5])}


def parse_fee(text):
    source, _, rate = text.partition(":")
    if source not in ("us", "intl"):
        raise argparse.ArgumentTypeError("--fee needs us:RATE or intl:RATE (RATE a number or `recorded`)")
    if rate == "recorded":
        if source == "us":
            raise argparse.ArgumentTypeError("`recorded` fees are the international venue's: give the US rate")
        return source, None
    try:
        return source, float(rate)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a rate: {rate!r}") from None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("fetch", "run"))
    ap.add_argument("--from", dest="from_date", default=verdict.FROM)
    ap.add_argument("--to", dest="to_date", default=verdict.TO)
    ap.add_argument("--fee", type=parse_fee, action="append", help="one run, SOURCE:RATE (repeatable; default: "
                    + ", ".join(FEES) + ")")
    ap.add_argument("--latency", type=int, default=1000, help="round-trip latency, ms (default 1000)")
    ap.add_argument("--source", help="the recorded data: web address, s3://bucket or folder (default: PMA_URL)")
    ap.add_argument("--cache", default=CACHE, help="folder for the US prices")
    ap.add_argument("--jobs", type=int, default=os.cpu_count(), help="days run side by side")
    ap.add_argument("--json", help="also write the results to this file")
    args = ap.parse_args(argv)
    days = days_between(args.from_date, args.to_date)
    if args.command == "fetch":
        failed = fetch(args.cache, us_pairs(), days)
        print(f"US prices for {len(days)} days in {args.cache}; {failed} files failed")
        return 1 if failed else 0
    # one process fills the cache of recorded files first, so the workers do not download the same ones
    data = open_data(args.source, None, shift(days[0], -1), days[-1])
    for table in ("books", "trades", "coverage", "results/pair_quotes"):
        for d in [shift(days[0], -1)] + days:
            data.files(table, d, **({"venue": "kalshi"} if table in ("books", "trades") else {}))
    out = {"days": [days[0], days[-1]], "latency_ms": args.latency, "runs": {}}
    with multiprocessing.get_context("spawn").Pool(args.jobs) as pool:
        for source, rate in args.fee or [parse_fee(f) for f in FEES]:
            fills = [f for day in pool.imap(run_day, [(source, rate, d, args.cache, args.source, args.latency)
                                                      for d in days]) for f in day]
            name = f"{source}:{'recorded' if rate is None else rate}"
            out["runs"][name] = summary(fills, days)
            print(name, json.dumps(out["runs"][name], indent=1), flush=True)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(out, f, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
