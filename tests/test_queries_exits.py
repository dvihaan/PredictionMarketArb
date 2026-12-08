"""Tests for Q11 (early exits) of the query library, on small made-up results: a hand-worked day, the filters, and
random days checked against the plain-Python loop in research/crosscheck.py (which has none of the SQL's hour lookup):

    .venv/bin/python -m unittest tests.test_queries_exits -v
"""
import os
import random
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from research import crosscheck  # noqa: E402
from research.library import lint, load  # noqa: E402
from tests.research_fixtures import day_ms, pair  # noqa: E402
from tests.test_queries_quotes import D19, D20, H, MIN, SEC, QuoteCase, at  # noqa: E402

Q11_COLUMNS = ["pair_id", "kalshi_question", "rule_status", "est_resolution", "entries", "typical_entry_gap_c",
               "typical_hold_return_pct", "known_1h", "closed_1h_pct", "known_1d", "closed_1d_pct", "closed_pct",
               "typical_hours_to_close", "typical_round_trip_c", "typical_best_c"]


def leg(start_ms, dur_ms, g_in=None, g_out=None, tradable=False, ann=None, date=D20, **changes):
    """A pair_quotes row whose P_YES+K_NO gap is g_in (the entry side) and P_NO+K_YES gap is g_out (the exit side)."""
    return at(date, start_ms, dur_ms, gap_pyes_kno_c=g_in, gap_pno_kyes_c=g_out, tradable_pyes_kno=tradable,
              ann_pyes_kno_pct=ann, **changes)


def worked_day():
    """Three entries on D20 (data ends at 4 h). A (1.0¢ at 0 s) closes in its own hour at 20 s for 0.2¢. B (2.0¢ at
    30 min) finds nothing in its hour, holds through a hole and a suspect row that would have closed it, finds nothing
    in hour 1, and closes at 2 h for 0.5¢. C (0.6¢ at 3 h) never closes: the row of the same millisecond that would
    close it is not strictly after it. Rows that are not tradable or are below the minimum are no entries."""
    return [
        leg(0, 10 * SEC, g_in=1.0, g_out=-3.0, tradable=True, ann=5.0),
        leg(10 * SEC, 10 * SEC, g_in=1.2, g_out=-2.0, tradable=True),             # still open: no new entry
        leg(20 * SEC, 30 * MIN - 20 * SEC, g_in=-1.0, g_out=-0.8),               # A closes: 1.0 - 0.8 >= 0
        leg(30 * MIN, 10 * MIN, g_in=2.0, g_out=-4.0, tradable=True, ann=7.0),   # B
        leg(40 * MIN, 20 * MIN, g_in=-2.0, g_out=-3.0),
        leg(H, 30 * MIN, covered=False),                                          # a hole, held through
        leg(H + 30 * MIN, 10 * MIN, g_in=-1.0, g_out=-2.5),
        leg(H + 40 * MIN, 10 * MIN, g_in=-1.0, g_out=0.0, suspect=True),          # would close B, but suspect
        leg(H + 50 * MIN, 10 * MIN, g_in=3.0, g_out=-6.0),                        # not tradable: no entry
        leg(2 * H, 30 * MIN, g_in=-1.0, g_out=-1.5),                              # B closes: 2.0 - 1.5 >= 0
        leg(2 * H + 30 * MIN, 30 * MIN, g_in=0.4, g_out=-3.0, tradable=True),     # below the minimum: no entry
        leg(3 * H, 5 * SEC, g_in=0.6, g_out=-5.0, tradable=True, ann=3.0),        # C
        leg(3 * H, 10 * SEC, g_in=0.6, g_out=0.0, tradable=True),                 # same millisecond: no exit
        leg(3 * H + 10 * SEC, H - 10 * SEC, g_in=-1.0, g_out=-2.0)]


class Q11Test(QuoteCase):
    DAY = {"from": D20, "to": D20}

    def q11(self, **values):
        return self.rows("q11", Q11_COLUMNS, **{**self.DAY, **values})

    def add_worked_day(self):
        self.fx.add("pairs", D20, [pair()])
        self.fx.add("pair_quotes", D20, worked_day())

    def test_worked_day(self):
        self.add_worked_day()
        # entries 3; gap medians [0.6, 1.0, 2.0] -> 1.0; hold [3, 5, 7] -> 5.0; 1 h: A closed, B not (1.5 h), C known
        # not closed -> 1 of 3; 1 d: only A and B are known (C's day runs past the data) and both closed; 2 of 3
        # closed; hours [20 s, 1.5 h] -> the lower, 0.0056 h; round trips [0.2, 0.5] -> 0.2; best round trips
        # A 1.0 + 0.0, B 2.0 + 0.0, C 0.6 - 2.0 -> [-1.4, 1.0, 2.0] -> 1.0
        self.assertEqual(self.q11(), [("P", "Will X?", "read-close", "2027-11-18", 3, 1.0, 5.0, 3, 33.3, 2, 100.0,
                                       66.7, 0.01, 0.2, 1.0)])

    def test_a_lower_target_closes_sooner(self):
        self.add_worked_day()
        # target -1: A closes at 10 s (1.0 - 2.0), B in its own hour at 40 min (2.0 - 3.0), C never (0.6 - 2.0)
        row = self.q11(target_c=-1)[0]
        self.assertEqual(row[4], 3)
        self.assertEqual(row[7:15], (3, 66.7, 2, 100.0, 66.7, 0.0, -1.0, 1.0))

    def test_a_higher_minimum_drops_the_small_entry(self):
        self.add_worked_day()
        row = self.q11(min_gap_c=0.7)[0]
        self.assertEqual((row[4], row[5], row[11]), (2, 1.0, 100.0))

    def test_the_other_direction_has_its_own_entries(self):
        self.add_worked_day()
        self.assertEqual(self.q11(direction="P_NO+K_YES"), [])     # the P_NO+K_YES gap is never positive here
        self.assertEqual(self.q11(direction="P_YES+K_NO")[0][4], 3)

    def test_an_entry_in_the_opposite_direction_closes_with_the_first(self):
        self.fx.add("pairs", D20, [pair()])
        self.fx.add("pair_quotes", D20, [
            at(D20, 0, MIN, gap_pno_kyes_c=1.5, gap_pyes_kno_c=-4.0, tradable_pno_kyes=True),
            at(D20, MIN, MIN, gap_pno_kyes_c=-2.0, gap_pyes_kno_c=-1.0)])
        self.assertEqual(self.q11(), [("P", "Will X?", "read-close", "2027-11-18", 1, 1.5, None, 1, 100.0, 1, 100.0,
                                       100.0, 0.02, 0.5, 0.5)])

    def test_an_exit_on_the_next_day_and_the_rule_status_filter(self):
        self.fx.add("pairs", D19, [pair(rule_status="template-read")])
        self.fx.add("pairs", D20, [pair(rule_status="template-read")])
        self.fx.add("pair_quotes", D19, [leg(23 * H, H, g_in=1.0, g_out=-3.0, tradable=True, date=D19)])
        self.fx.add("pair_quotes", D20, [leg(0, H, g_in=1.0, g_out=-3.0, tradable=True),    # the same run
                                         leg(H, H, g_in=-1.0, g_out=-0.5)])
        rows = self.q11(**{"from": D19, "to": D20})
        self.assertEqual(rows[0][4:13], (1, 1.0, None, 1, 0.0, 1, 100.0, 100.0, 2.0))
        self.assertEqual(self.q11(**{"from": D19, "to": D20, "rule_status": "read-close"}), [])

    def test_lint(self):
        self.assertEqual(lint(load("q11")), [])


def random_rows(rng, pair_id, days):
    """Back-to-back rows of one pair over `days`, each within its day, with gaps on a 0.1¢ grid, some empty, some
    tradable, a few holes and suspect rows, and now and then two rows in one millisecond."""
    rows = []
    for date in days:
        t, end = day_ms(date), day_ms(date) + 24 * H
        while t < end:
            dur = min(rng.choice((SEC, 20 * SEC, 5 * MIN, 25 * MIN, 70 * MIN)), end - t)
            g_in = None if rng.random() < 0.05 else round(rng.uniform(-2.0, 2.0), 1)
            g_out = None if rng.random() < 0.05 else round(rng.uniform(-3.5, 1.0), 1)
            row = dict(pair_id=pair_id, ts_ms=t, dur_ms=dur, covered=rng.random() > 0.05,
                       suspect=rng.random() < 0.05, gap_pyes_kno_c=g_in, gap_pno_kyes_c=g_out,
                       tradable_pyes_kno=rng.random() < 0.7, tradable_pno_kyes=rng.random() < 0.7,
                       ann_pyes_kno_pct=round(rng.uniform(0, 30), 1), ann_pno_kyes_pct=round(rng.uniform(0, 30), 1),
                       changed_venue=rng.choice((None, "kalshi", "poly")))
            rows.append((date, row))
            if rng.random() < 0.03:
                twin = dict(row, dur_ms=dur + 1, gap_pno_kyes_c=round(rng.uniform(-3.5, 1.0), 1))
                rows.append((date, twin))
            t += dur
    return rows


class Q11AgainstPythonTest(QuoteCase):
    """Random days of two pairs: every Q11 column equals the plain loop's, for several filter values."""
    DIGITS = {"typical_entry_gap_c": 2, "typical_hold_return_pct": 1, "closed_1h_pct": 1, "closed_1d_pct": 1,
              "closed_pct": 1, "typical_hours_to_close": 2, "typical_round_trip_c": 2, "typical_best_c": 2}

    def expected(self, rows, values):
        py = crosscheck.exits(rows, float(values["min_gap_c"]), float(values["target_c"]), values["direction"])
        share = lambda a, b: None if not b else 100.0 * a / b              # noqa: E731
        return {"entries": py["entries"], "known_1h": py["known_1h"], "known_1d": py["known_1d"],
                "typical_entry_gap_c": py["entry_gap_c"], "typical_hold_return_pct": py["hold_return_pct"],
                "closed_1h_pct": share(py["closed_1h"], py["known_1h"]),
                "closed_1d_pct": share(py["closed_1d"], py["known_1d"]),
                "closed_pct": share(py["closed"], py["entries"]), "typical_hours_to_close": py["hours_to_close"],
                "typical_round_trip_c": py["round_trip_c"], "typical_best_c": py["best_c"]}

    def test_random_days(self):
        rng = random.Random(11)
        by_pair, by_date = {}, {}
        for pid in ("A", "B"):
            for date, row in random_rows(rng, pid, (D19, D20)):
                by_date.setdefault(date, []).append(at(date, row["ts_ms"] - day_ms(date), row["dur_ms"],
                                                       **{k: v for k, v in row.items() if k not in ("ts_ms", "dur_ms")}))
                by_pair.setdefault(pid, []).append(dict(row))
        for date, rows in by_date.items():
            self.fx.add("pair_quotes", date, rows)
        for date in (D19, D20):
            self.fx.add("pairs", date, [pair(pair_id="A"), pair(pair_id="B")])
        cases = [dict(min_gap_c="0.5", target_c="0", direction="both"),
                 dict(min_gap_c="0", target_c="0.3", direction="both"),
                 dict(min_gap_c="0.2", target_c="-1", direction="P_YES+K_NO"),
                 dict(min_gap_c="0.5", target_c="-0.5", direction="P_NO+K_YES")]
        for values in cases:
            with self.subTest(**values):
                got = self.rows("q11", Q11_COLUMNS, **{"from": D19, "to": D20, **values})
                self.assertEqual(sorted(r[0] for r in got), ["A", "B"])
                for r in got:
                    named = dict(zip(Q11_COLUMNS, r))
                    for column, want in self.expected(by_pair[r[0]], values).items():
                        digits = self.DIGITS.get(column)
                        have = named[column]
                        if digits is None or want is None or have is None:
                            self.assertEqual(have, want, (r[0], column))
                        else:
                            self.assertLessEqual(abs(have - want), 0.5 * 10 ** -digits + 1e-9, (r[0], column))
                        if column == "entries":
                            self.assertGreater(want, 2)                   # the scenario is not trivial


if __name__ == "__main__":
    unittest.main()
