"""Do the gaps exist, and can they be traded? The published results re-read with the reviewed rule statuses.

    python -m research.verdict                                  # source from PMA_URL and PMA_PASSWORD
    python -m research.verdict --from 2026-11-21 --to 2026-12-20 --json verdict.json

The nightly tables keep the rule status each pair had that night, and `actionable` was judged with it. This puts the
statuses of watchlist.json (docs/RULE_REVIEW.md) over them, judges `actionable` again with the nightly job's own test
(analysis/episodes.py), and runs the query library unchanged on top. It first checks that the same test with the
stored statuses gives back every stored `actionable`.

The fixed bankroll (`bankroll`). The summed profits assume money that is not there: a hedge ties its capital up until
the market resolves, but Q3 judges every opportunity with a fresh $1,000 and the maker model's caps restart each day.
Here one bankroll is spent in time order, at most `per_pair` on a pair, and comes back at the end of the pair's
expected resolution date. A trade that does not fit is taken in part. It is a re-reading of the recorded trades, not a
new simulation: it takes the first trades that come, not the best ones. The taker's "1 s late" run counts at most the
profit that was left 1 s after the start (the full books then, never more than the $1,000 budget made at the start).
"""
import argparse
import collections
import datetime
import json
import os
import random
import sys

import duckdb

from analysis.data import ROOT, open_data
from research import library

FROM, TO = "2026-11-21", "2026-12-20"        # the current fee rates start on 2026-11-21
UNTIMED_FROM = "2026-12-15"                  # Polymarket trades have no receive time from here on
BANKROLL, PER_PAIR = 10_000.0, 1_000.0
TIE_BASKET = "P_NO+K_YES"                    # loses both legs if our nominee is the first name of an Oscars tie
ACTIONABLE = ("CASE WHEN continues THEN NULL ELSE coalesce({status} = 'read-close' AND coalesce(profit_1k, 0) >= 1 "
              "AND coalesce(start_excess_pct, 0) > 0 AND coalesce(profit_1000ms, 0) > 0, false) END")


def reviewed_statuses(path=os.path.join(ROOT, "watchlist.json")):
    with open(path, encoding="utf-8") as f:
        return {p["pair_id"]: p["rule_status"] for p in json.load(f)["pairs"]}


class Study:
    """The published tables on one connection, once with the stored rule statuses and once with the reviewed ones."""

    def __init__(self, data, statuses, from_date=FROM, to_date=TO):
        self.data, self.days = data, {"from": from_date, "to": to_date}
        self.con = duckdb.connect()
        first, last = library.data_dates(data)
        self.span = (first, last)
        library.views(self.con, data, from_date, to_date, tables=library.SMALL_TABLES + ("pair_quotes",))
        for t in ("episodes", "pairs", "maker_fills_live"):
            self.con.execute(f"CREATE TABLE stored_{t} AS SELECT * FROM {t}")
        self.con.execute("CREATE TABLE reviewed (pair_id VARCHAR, status VARCHAR)")
        if statuses:
            self.con.executemany("INSERT INTO reviewed VALUES (?, ?)", list(statuses.items()))
        self.use("stored")

    def use(self, which):
        """Point the library's table names at the stored or the reviewed statuses."""
        status = "coalesce(r.status, t.rule_status)" if which == "reviewed" else "t.rule_status"
        for t in ("episodes", "pairs", "maker_fills_live"):
            extra = ", " + ACTIONABLE.format(status=status) + " AS actionable" if t == "episodes" else ""
            self.con.execute(f"CREATE OR REPLACE VIEW {t} AS SELECT t.* REPLACE ({status} AS rule_status{extra}) "
                             f"FROM stored_{t} t LEFT JOIN reviewed r ON r.pair_id = t.pair_id")

    def mismatches(self):
        """Episodes whose stored `actionable` the test above does not give back with the stored statuses."""
        return self.con.execute(f"SELECT count(*) FROM stored_episodes WHERE actionable IS DISTINCT FROM "
                                f"({ACTIONABLE.format(status='rule_status')})").fetchone()[0]

    def ask(self, qid, **values):
        q = library.load(qid)
        sql = library.fill(q, {**self.days, **values}, self.span, library.pair_ids(self.con),
                           library.families(self.con))
        cur = self.con.execute(sql)
        names = [d[0] for d in cur.description]
        return [dict(zip(names, r)) for r in cur.fetchall()]

    def rows(self, sql, *args):
        cur = self.con.execute(sql, list(args))
        names = [d[0] for d in cur.description]
        return [dict(zip(names, r)) for r in cur.fetchall()]


def day_end(date):
    return (datetime.date.fromisoformat(date) + datetime.timedelta(days=1)).isoformat()


def bankroll(trades, total=BANKROLL, per_pair=PER_PAIR):
    """Spend one bankroll on `trades` (dicts with start 'YYYY-MM-DD hh:mm:ss', pair_id, capital, profit, resolves
    'YYYY-MM-DD') in time order. Returns the profit, the capital used, the return per year on the capital while it was
    tied up, and the taken trades (each with its `share`)."""
    held, taken = [], []                      # held: (free from, pair, capital)
    for t in sorted(trades, key=lambda t: (t["start"], t["pair_id"])):
        if t["capital"] <= 0:
            continue
        held = [h for h in held if h[0] > t["start"]]
        room = min(total - sum(h[2] for h in held), per_pair - sum(h[2] for h in held if h[1] == t["pair_id"]))
        share = min(1.0, room / t["capital"])
        if share <= 1e-9:
            continue
        held.append((day_end(t["resolves"]), t["pair_id"], share * t["capital"]))
        taken.append({**t, "share": share})
    profit = sum(t["share"] * t["profit"] for t in taken)
    capital = sum(t["share"] * t["capital"] for t in taken)
    years = sum(t["share"] * t["capital"] * max(1, (datetime.date.fromisoformat(t["resolves"])
                - datetime.date.fromisoformat(t["start"][:10])).days) / 365 for t in taken)
    return {"trades": len(taken), "profit": round(profit, 2), "capital": round(capital, 2),
            "per_year_pct": round(100 * profit / years, 1) if years else None, "taken": taken}


def interval(by_day, draws=5000, seed=1):
    """(low, high): 95% bootstrap interval of the total, resampling whole days."""
    days, rng = list(by_day), random.Random(seed)
    if not days:
        return None
    sums = sorted(sum(rng.choices(days, k=len(days))) for _ in range(draws))
    return round(sums[int(0.025 * draws)], 2), round(sums[int(0.975 * draws)], 2)


def total(rows, key="profit"):
    return round(float(sum(r[key] or 0 for r in rows)), 2)


def group(rows, key):
    out = collections.defaultdict(list)
    for r in rows:
        out[r[key]].append(r)
    return dict(sorted(((k, {"n": len(v), "profit": total(v)}) for k, v in out.items()),
                       key=lambda kv: -kv[1]["profit"]))


def spend(out, name, trades):
    """Put the bankroll's results for `trades` in out[name]; returns the trades it took."""
    b = bankroll(trades)
    taken = b.pop("taken")
    b["by_family"] = group([{**t, "profit": t["profit"] * t["share"]} for t in taken], "family")
    out[name] = b
    return taken


def taker(study):
    out = {}
    fam = {r["pair_id"]: (r["family"], r["est_resolution"]) for r in study.rows(
        "SELECT pair_id, max(family) AS family, max(est_resolution) AS est_resolution FROM stored_pairs GROUP BY 1")}
    for which in ("stored", "reviewed"):
        study.use(which)
        opps = study.ask("q03")
        act = [o for o in opps if o["actionable"]]
        for o in opps:
            o["family"], o["resolves"] = fam[o["pair_id"]]
        out[which] = {"opportunities": len(opps), "actionable": len(act), "actionable_profit": total(act),
                      "by_family": group(act, "family"), "by_direction": group(act, "direction"),
                      "by_pair": dict(list(group(act, "pair_id").items())[:8]), "pairs": len({o["pair_id"] for o in act}),
                      "days": len({o["date"] for o in act})}
        # by opportunity (Q3's grouping) and by episode: which trades come first decides what fills the bankroll, so a
        # large difference between the two means the result hangs on the order
        spend(out[which], "bankroll by opportunity", [
            dict(start=o["start_utc"], pair_id=o["pair_id"], family=o["family"], profit=float(o["profit"]),
                 capital=float(o["size"]) - float(o["profit"]), resolves=o["resolves"]) for o in act])
        eps = study.rows("SELECT * FROM episodes WHERE date BETWEEN ? AND ? AND actionable AND date NOT IN "
                         "(SELECT date FROM daily_quality WHERE NOT complete)", study.days["from"], study.days["to"])
        for late in (True, False):            # ends with the start prices, which the Oscars lines below use
            taken = spend(out[which], "bankroll, 1 s late" if late else "bankroll, at the start",
                          [dict(start=e["start_utc"], pair_id=e["pair_id"], family=e["family"], direction=e["basket"],
                                capital=e["size_1k"] - e["profit_1k"], resolves=e["est_resolution"],
                                profit=min(e["profit_1k"], e["profit_1000ms"]) if late else e["profit_1k"])
                           for e in eps])
        if which == "reviewed":
            osc = [t for t in taken if t["family"] == "oscars"]
            tie = [t for t in osc if t["direction"] == TIE_BASKET]
            out["oscars"] = {
                "actionable_by_direction": group([o for o in act if o["family"] == "oscars"], "direction"),
                "bankroll_capital": round(sum(t["share"] * t["capital"] for t in osc), 2),
                "bankroll_capital_tie_exposed": round(sum(t["share"] * t["capital"] for t in tie), 2)}
    # the share of openings that looked good at the start (all that a trader can know) and still paid 1 s later
    out["good_at_start"] = study.rows(
        "SELECT count(*) AS episodes, count(*) FILTER (WHERE profit_1000ms > 0) AS still_1s FROM episodes "
        "WHERE date BETWEEN ? AND ? AND rule_status = 'read-close' AND NOT continues AND profit_1k >= 1 "
        "AND start_excess_pct > 0", study.days["from"], study.days["to"])[0]
    surv = study.ask("q04")
    for ms in ("50ms", "250ms", "1s", "5s"):
        known = sum(r[f"known_{ms}"] or 0 for r in surv)
        out[f"still_{ms}_pct"] = round(sum(float(r[f"still_{ms}_pct"] or 0) * (r[f"known_{ms}"] or 0) for r in surv)
                                       / known, 1) if known else None
    return out


def maker_group(fills):
    by_day = collections.Counter()
    for f in fills:
        by_day[f["date"]] += f["profit"] or 0
    pairs = group(fills, "pair_id")
    top = next(iter(pairs), None)
    size = sum(f["size"] for f in fills if f["realized_edge_c"] is not None)
    return {"fills": len(fills), "profit": total(fills), "interval_95": interval(by_day.values()),
            "days_up": sum(v > 0 for v in by_day.values()), "days": len(by_day),
            "capital": total(fills, "capital"), "top_pair": top, "top_profit": pairs[top]["profit"] if top else None,
            "pairs_up": sum(p["profit"] > 0 for p in pairs.values()), "pairs": len(pairs),
            "quoted_c": round(sum(f["quoted_edge_c"] * f["size"] for f in fills
                                  if f["realized_edge_c"] is not None) / size, 2) if size else None,
            "realized_c": round(sum(f["realized_edge_c"] * f["size"] for f in fills
                                    if f["realized_edge_c"] is not None) / size, 2) if size else None}


def maker(study):
    study.use("reviewed")
    out = {"grid": {}}
    fills = study.rows("SELECT * FROM maker_fills_live WHERE date BETWEEN ? AND ? AND rule_status = 'read-close' "
                       "AND date NOT IN (SELECT date FROM daily_quality WHERE NOT complete) ORDER BY fill_utc",
                       study.days["from"], study.days["to"])
    for m in ("pessimistic", "pro-rata"):
        for ms in (250, 1000, 5000):
            for v in ("kalshi", "poly"):
                sel = [f for f in fills if (f["cancel_model"], f["latency_ms"], f["maker_venue"]) == (m, ms, v)]
                out["grid"][f"{m} {ms} {v}"] = {"fills": len(sel), "profit": total(sel)}
    main = [f for f in fills if f["cancel_model"] == "pessimistic" and f["latency_ms"] == 1000]
    out["all"] = maker_group(main)
    for v in ("kalshi", "poly"):
        k = [f for f in main if f["maker_venue"] == v]
        out[v] = maker_group(k)
        out[v + " before " + UNTIMED_FROM] = maker_group([f for f in k if f["date"] < UNTIMED_FROM])
        out[v + " from " + UNTIMED_FROM] = maker_group([f for f in k if f["date"] >= UNTIMED_FROM])
    k = [f for f in main if f["maker_venue"] == "kalshi"]
    out["kalshi by family"] = group(k, "family")
    out["kalshi top pairs"] = dict(list(group(k, "pair_id").items())[:6])
    out["kalshi without KXTIME-26-ZOH"] = maker_group([f for f in k if f["pair_id"] != "KXTIME-26-ZOH"])
    out["kalshi without time_poy"] = maker_group([f for f in k if f["family"] != "time_poy"])
    out["kalshi oscars tie-exposed (side yes)"] = {
        s: group([f for f in k if f["family"] == "oscars"], "side").get(s) for s in ("yes", "no")}
    for name, sel in (("kalshi bankroll", k),
                      ("kalshi bankroll without KXTIME-26-ZOH", [f for f in k if f["pair_id"] != "KXTIME-26-ZOH"]),
                      ("kalshi bankroll without time_poy", [f for f in k if f["family"] != "time_poy"])):
        spend(out, name, [dict(start=f["fill_utc"], pair_id=f["pair_id"], capital=f["capital"],
                               profit=f["profit"] or 0, resolves=f["est_resolution"], family=f["family"])
                          for f in sel if f["capital"]])
    return out


def gaps(study):
    study.use("reviewed")
    q1, q5 = study.ask("q01"), study.ask("q05")
    shares = sorted(float(r["positive_pct"]) for r in q1 if r["positive_pct"] is not None)
    hours = sum(float(r["gap_hours"] or 0) for r in q5)
    mids = study.rows("""
        WITH m AS (SELECT pair_id, dur_ms, abs((k_yes_bid + 1 - k_no_bid) / 2 - (p_yes_bid + 1 - p_no_bid) / 2) * 100 AS d,
                          (k_yes_bid + 1 - k_no_bid) / 2 AS k, (p_yes_bid + 1 - p_no_bid) / 2 AS p
                   FROM pair_quotes WHERE date BETWEEN ? AND ? AND covered AND NOT coalesce(suspect, false)
                     AND k_age_ms < 86400000 AND p_age_ms < 86400000)
        SELECT pair_id, sum(d * dur_ms) / sum(dur_ms) AS mean_c FROM m
        WHERE k BETWEEN 0.02 AND 0.98 AND p BETWEEN 0.02 AND 0.98 GROUP BY 1 ORDER BY 2""",
                      study.days["from"], study.days["to"])
    return {"pairs": len(q1), "pairs_counted": len(shares), "pairs_with_gap": sum(s > 0 for s in shares),
            "median_positive_pct": shares[len(shares) // 2] if shares else None,
            "above_half": [(r["pair_id"], r["rule_status"], float(r["positive_pct"]), float(r["max_gap_c"]))
                           for r in q1 if (r["positive_pct"] or 0) > 50],
            "gap_hours": round(hours, 1),
            "stale_60s_pct": round(sum(float(r["either_stale_pct"] or 0) * float(r["gap_hours"] or 0) for r in q5)
                                   / hours, 1) if hours else None,
            "mid_difference_c": {"pairs": len(mids), "median_pair": round(mids[len(mids) // 2]["mean_c"], 2)}
            if mids else None}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", help="web address, s3://bucket or local store directory (default: PMA_URL)")
    ap.add_argument("--from", dest="from_date", default=FROM)
    ap.add_argument("--to", dest="to_date", default=TO)
    ap.add_argument("--json", help="also write the results to this file")
    args = ap.parse_args(argv)
    study = Study(open_data(args.source, None, "9999-01-01", "9999-01-01"), reviewed_statuses(),
                  args.from_date, args.to_date)
    wrong = study.mismatches()
    if wrong:
        print(f"stop: {wrong} stored `actionable` values are not reproduced", file=sys.stderr)
        return 1
    out = {"days": study.days, "taker": taker(study), "maker": maker(study), "gaps": gaps(study)}
    text = json.dumps(out, indent=1, default=str)
    print(text)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            f.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
