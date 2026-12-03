"""Tests for the Python cross-checks of the query library (research/crosscheck.py): plain re-computations of Q1, Q5, Q6
and the opportunity count, on the fixture scenarios the SQL tests use, so the same numbers must come out; and the
command that prints SQL and Python values side by side.

    .venv/bin/python -m unittest tests.test_crosscheck -v
"""
import contextlib
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from research import crosscheck  # noqa: E402
from tests.research_fixtures import Fixture, pair, quality  # noqa: E402
from tests.test_queries_episodes import chain_a, ep  # noqa: E402
from tests.test_queries_quotes import D19, D20, H, MIN, SEC, at, mid_row  # noqa: E402


def gap_day():
    """The scenario of the Q1 tests: P over six hours: a positive tradable hour, an hour of negative gaps, a hole, two
    positive hours that are not tradable, and a suspect hour with a big gap."""
    return [
        at(D20, 0, H, gap_pyes_kno_c=1.5, size_pyes_kno=100.0, tradable_pyes_kno=True),
        at(D20, H, H, gap_pyes_kno_c=-1.0, gap_pno_kyes_c=-2.0),
        at(D20, 2 * H, H, covered=False),
        at(D20, 3 * H, 2 * H, gap_pyes_kno_c=0.5, size_pyes_kno=10.0),
        at(D20, 5 * H, H, suspect=True, gap_pyes_kno_c=5.0, size_pyes_kno=50.0)]


def stale_day():
    """The scenario of the Q5 tests: two positive rows (Kalshi old, then Polymarket old), then a row with no gap, a
    hole and a suspect row, which are left out."""
    return [
        at(D20, 0, 100 * SEC, gap_pyes_kno_c=1.0, k_age_ms=50 * SEC, p_age_ms=5 * SEC),
        at(D20, 100 * SEC, 20 * SEC, gap_pyes_kno_c=1.0, k_age_ms=0, p_age_ms=70 * SEC),
        at(D20, 120 * SEC, 60 * SEC, gap_pyes_kno_c=-1.0, k_age_ms=300 * SEC, p_age_ms=0),
        at(D20, 180 * SEC, 60 * SEC, covered=False, k_age_ms=None, p_age_ms=None),
        at(D20, 240 * SEC, 40 * SEC, suspect=True, gap_pyes_kno_c=1.0, k_age_ms=300 * SEC, p_age_ms=0)]


def six_moves(pair_id="P"):
    """The scenario of the Q6 tests: midpoints (Kalshi / Polymarket) that start at 0.50 / 0.50 and move at 10 s (K to
    0.52), 10.5 s (P to 0.51), 30 s (K to 0.525), 40 s (P to 0.49), 45 s (K to 0.50) and 200 s (K to 0.52, a row of
    20 s: the data ends at 220 s)."""
    return [mid_row(0, 10 * SEC, 0.50, 0.50, pair_id=pair_id),
            mid_row(10 * SEC, 500, 0.52, 0.50, "kalshi", pair_id=pair_id),
            mid_row(10_500, 19_500, 0.52, 0.51, "poly", pair_id=pair_id),
            mid_row(30 * SEC, 10 * SEC, 0.525, 0.51, "kalshi", pair_id=pair_id),
            mid_row(40 * SEC, 5 * SEC, 0.525, 0.49, "poly", pair_id=pair_id),
            mid_row(45 * SEC, 155 * SEC, 0.50, 0.49, "kalshi", pair_id=pair_id),
            mid_row(200 * SEC, 20 * SEC, 0.52, 0.49, "kalshi", pair_id=pair_id)]


def suspect_stretch(pair_id, start_ms):
    """Kalshi moves up at 1 s; a suspect stretch of 10 minutes starts start_ms later and hides Polymarket's follow."""
    return [mid_row(0, SEC, 0.50, 0.50, pair_id=pair_id),
            mid_row(SEC, start_ms, 0.52, 0.50, "kalshi", pair_id=pair_id),
            mid_row(SEC + start_ms, 10 * MIN, 0.52, 0.52, "poly", pair_id=pair_id, suspect=True)]


def follow_after_a_suspect_stretch(pair_id="P"):
    """Kalshi moves up at 1 s; a suspect stretch runs from 6 s to 15 s; Polymarket's first visible move up is at 20 s
    (the data ends at 80 s)."""
    return [mid_row(0, SEC, 0.50, 0.50, pair_id=pair_id),
            mid_row(SEC, 5 * SEC, 0.52, 0.50, "kalshi", pair_id=pair_id),
            mid_row(6 * SEC, 9 * SEC, 0.52, 0.52, "poly", pair_id=pair_id, suspect=True),
            mid_row(15 * SEC, 5 * SEC, 0.52, 0.52, pair_id=pair_id),
            mid_row(20 * SEC, 60 * SEC, 0.52, 0.54, "poly", pair_id=pair_id)]


def counts(result, leader):
    """A leader's counts of moves() in the order moves, known_60s, followed_1s, followed_10s, followed_60s."""
    r = result[leader]
    return (r["moves"], r["known_60s"], r["followed_1s"], r["followed_10s"], r["followed_60s"])


class GapOverviewTest(unittest.TestCase):
    def test_shares(self):
        # four counted hours (the hole and the suspect hour are out): 3 of 4 positive, 1 of 4 tradable
        self.assertEqual(crosscheck.gap_overview(gap_day()),
                         {"hours_covered": 4.0, "positive_pct": 75.0, "tradable_pct": 25.0, "max_gap_c": 1.5})
        # a minimum of 1 cent leaves only the first hour
        self.assertEqual(crosscheck.gap_overview(gap_day(), min_gap_c=1),
                         {"hours_covered": 4.0, "positive_pct": 25.0, "tradable_pct": 25.0, "max_gap_c": 1.5})

    def test_a_gap_equal_to_the_minimum_is_not_positive(self):
        rows = [at(D20, 0, H, gap_pyes_kno_c=1.0, tradable_pyes_kno=True), at(D20, H, H, gap_pyes_kno_c=1.5)]
        got = crosscheck.gap_overview(rows, min_gap_c=1.0)
        self.assertEqual((got["positive_pct"], got["tradable_pct"]), (50.0, 0.0))

    def test_the_larger_direction_gives_the_gap_and_a_positive_direction_gives_tradable(self):
        rows = [
            at(D20, 0, H, gap_pyes_kno_c=-3.0, gap_pno_kyes_c=2.0, tradable_pno_kyes=True),        # P_NO+K_YES
            # the tradable direction has no gap above the minimum: positive, not tradable
            at(D20, H, H, gap_pyes_kno_c=2.0, gap_pno_kyes_c=-1.0, tradable_pno_kyes=True),
            at(D20, 2 * H, H, gap_pyes_kno_c=-1.0, gap_pno_kyes_c=-2.0, tradable_pyes_kno=True),   # not positive
            at(D20, 3 * H, H)]                                                                      # no gap at all
        self.assertEqual(crosscheck.gap_overview(rows),
                         {"hours_covered": 4.0, "positive_pct": 50.0, "tradable_pct": 25.0, "max_gap_c": 2.0})

    def test_an_empty_side_is_ignored_not_negative(self):
        rows = [at(D20, 0, H, gap_pno_kyes_c=1.0, tradable_pno_kyes=True)]          # no P_YES+K_NO gap at all
        self.assertEqual(crosscheck.gap_overview(rows)["tradable_pct"], 100.0)

    def test_the_largest_gap_is_negative_for_a_pair_that_never_had_one(self):
        got = crosscheck.gap_overview([at(D20, 0, H, gap_pyes_kno_c=-1.0, gap_pno_kyes_c=-2.5)])
        self.assertEqual((got["positive_pct"], got["max_gap_c"]), (0.0, -1.0))

    def test_no_counted_time_gives_no_shares(self):
        nothing = {"hours_covered": 0.0, "positive_pct": None, "tradable_pct": None, "max_gap_c": None}
        self.assertEqual(crosscheck.gap_overview([]), nothing)
        self.assertEqual(crosscheck.gap_overview([at(D20, 0, H, suspect=True, gap_pyes_kno_c=5.0),
                                                  at(D20, H, H, covered=False)]), nothing)


class StaleSharesTest(unittest.TestCase):
    def assertShares(self, got, want):
        """got is stale_shares()'s dict; want is (gap_hours, kalshi, poly, either): percents within 0.2 points."""
        self.assertAlmostEqual(got["gap_hours"], want[0], places=2)
        for key, value in zip(("kalshi_stale_pct", "poly_stale_pct", "either_stale_pct"), want[1:]):
            self.assertAlmostEqual(got[key], value, delta=0.2, msg=key)

    def test_the_interval(self):
        # N = 60 s over 120 s of positive time: Kalshi alone is stale 45 s, Polymarket alone 20 s
        self.assertShares(crosscheck.stale_shares(stale_day()), (0.03, 37.5, 16.7, 54.2))
        self.assertShares(crosscheck.stale_shares(stale_day(), n_s=60), (0.03, 37.5, 16.7, 54.2))
        self.assertShares(crosscheck.stale_shares(stale_day(), n_s=10), (0.03, 4.2, 8.3, 12.5))
        self.assertShares(crosscheck.stale_shares(stale_day(), n_s=1), (0.03, 0.0, 0.8, 0.8))
        self.assertShares(crosscheck.stale_shares(stale_day(), n_s=3600), (0.03, 0.0, 0.0, 0.0))

    def test_the_ages_grow_through_a_row_in_steps_of_100_ms(self):
        # 250 ms with Kalshi's price 59.9 s old and Polymarket's new: Kalshi is older than 60 s from 100 ms on
        got = crosscheck.stale_shares([at(D20, 0, 250, gap_pyes_kno_c=1.0, k_age_ms=59_900, p_age_ms=0)])
        self.assertAlmostEqual(got["kalshi_stale_pct"], 60.0, delta=0.2)
        self.assertEqual((got["poly_stale_pct"], got["either_stale_pct"]), (0.0, got["kalshi_stale_pct"]))

    def test_both_old_counts_as_neither(self):
        got = crosscheck.stale_shares([at(D20, 0, 10 * SEC, gap_pno_kyes_c=1.0, k_age_ms=100 * SEC, p_age_ms=90 * SEC)])
        self.assertEqual((got["kalshi_stale_pct"], got["poly_stale_pct"], got["either_stale_pct"]), (0.0, 0.0, 0.0))

    def test_the_gap_is_the_larger_direction_above_zero(self):
        rows = [at(D20, 0, 10 * SEC, gap_pyes_kno_c=-1.0, gap_pno_kyes_c=0.5, k_age_ms=100 * SEC, p_age_ms=0),
                at(D20, 10 * SEC, 10 * SEC, gap_pyes_kno_c=0.0, k_age_ms=100 * SEC, p_age_ms=0),   # zero: not positive
                at(D20, 20 * SEC, 10 * SEC, k_age_ms=100 * SEC, p_age_ms=0)]                           # no gap at all
        got = crosscheck.stale_shares(rows)
        self.assertAlmostEqual(got["gap_hours"], 10 / 3600, places=6)
        self.assertEqual(got["kalshi_stale_pct"], 100.0)

    def test_no_positive_time_gives_no_shares(self):
        got = crosscheck.stale_shares([at(D20, 0, 10 * SEC, gap_pyes_kno_c=-1.0, k_age_ms=5, p_age_ms=5)])
        self.assertEqual(got, {"gap_hours": 0.0, "kalshi_stale_pct": None, "poly_stale_pct": None,
                               "either_stale_pct": None})
        self.assertEqual(crosscheck.stale_shares([])["either_stale_pct"], None)


class MovesTest(unittest.TestCase):
    def test_follows(self):
        # 1 cent: Kalshi up at 10 s (Polymarket follows after 0.5 s), down at 45 s (no follow), up at 200 s (no follow;
        # 60 s runs past the end of the data at 220 s). Polymarket up at 10.5 s (Kalshi's next up move is 189.5 s later)
        # and down at 40 s (Kalshi follows after 5 s)
        got = crosscheck.moves(six_moves(), min_move_c=1.0)
        self.assertEqual(sorted(got), ["kalshi", "poly"])
        self.assertEqual(counts(got, "kalshi"), (3, 2, 1, 1, 1))
        self.assertEqual(counts(got, "poly"), (2, 2, 0, 1, 1))
        # 0.5 cent: the 30 s change is a Kalshi move up that follows Polymarket's 10.5 s move after 19.5 s
        half = crosscheck.moves(six_moves(), min_move_c=0.5)
        self.assertEqual(counts(half, "kalshi"), (4, 3, 1, 1, 1))
        self.assertEqual(counts(half, "poly"), (2, 2, 0, 1, 2))

    def test_the_known_windows_of_every_length_are_counted(self):
        got = crosscheck.moves(six_moves(), min_move_c=1.0)
        self.assertEqual([got["kalshi"][k] for k in ("known_1s", "known_10s", "known_60s")], [3, 3, 2])
        self.assertEqual([got["poly"][k] for k in ("known_1s", "known_10s", "known_60s")], [2, 2, 2])

    def test_the_default_minimum_is_one_cent(self):
        self.assertEqual(crosscheck.moves(six_moves()), crosscheck.moves(six_moves(), min_move_c=1.0))

    def test_the_minimum_is_inclusive(self):
        # 2.5 cents: only Kalshi's 45 s move (down by exactly 2.5 cents)
        got = crosscheck.moves(six_moves(), min_move_c=2.5)
        self.assertEqual(sorted(got), ["kalshi"])
        self.assertEqual(counts(got, "kalshi"), (1, 1, 0, 0, 0))
        self.assertEqual(crosscheck.moves(six_moves(), min_move_c=10), {})

    def test_a_hole_makes_the_window_unknown(self):
        rows = []
        for pid, hole_at in (("A", 500), ("B", 5 * SEC), ("C", 10 * SEC), ("D", 12 * SEC)):
            # Kalshi moves up at 1 s; a hole starts hole_at ms after it and lasts to 10 minutes
            rows = [mid_row(0, SEC, 0.50, 0.50, pair_id=pid), mid_row(SEC, hole_at, 0.52, 0.50, "kalshi", pair_id=pid),
                    mid_row(SEC + hole_at, 10 * MIN, None, None, covered=False, pair_id=pid)]
            got = crosscheck.moves(rows)["kalshi"]
            known = (got["known_1s"], got["known_10s"], got["known_60s"])
            self.assertEqual(known, {"A": (0, 0, 0), "B": (1, 0, 0), "C": (1, 1, 0), "D": (1, 1, 0)}[pid], pid)
            self.assertEqual((got["moves"], got["followed_60s"]), (1, 0))

    def test_a_suspect_stretch_is_a_hole_too(self):
        for pid, start_ms in (("A", 500), ("B", 5 * SEC), ("C", 10 * SEC), ("D", 12 * SEC)):
            # as above, but the stretch is suspect rows (with a Polymarket move hidden in it), not rows not covered
            rows = suspect_stretch(pid, start_ms)
            got = crosscheck.moves(rows)["kalshi"]
            known = (got["known_1s"], got["known_10s"], got["known_60s"])
            self.assertEqual(known, {"A": (0, 0, 0), "B": (1, 0, 0), "C": (1, 1, 0), "D": (1, 1, 0)}[pid], pid)
            self.assertEqual((got["moves"], got["followed_60s"]), (1, 0))
        # a follow seen after the stretch counts as followed at the time it was seen
        got = crosscheck.moves(follow_after_a_suspect_stretch())
        self.assertEqual([got["kalshi"][k] for k in ("moves", "known_1s", "known_10s", "known_60s", "followed_1s",
                                                     "followed_10s", "followed_60s")], [1, 1, 0, 1, 0, 0, 1])

    def test_a_suspect_flag_of_none_is_not_suspect(self):
        rows = [dict(r, suspect=None) for r in six_moves()]
        self.assertEqual(crosscheck.moves(rows, min_move_c=1.0), crosscheck.moves(six_moves(), min_move_c=1.0))

    def test_the_window_edges(self):
        # Polymarket follows Kalshi after exactly 1 s: within 1 s. The data ends at 62 s, exactly 60 s after
        # Polymarket's move, so its 60 s window is known
        edge = [mid_row(0, SEC, 0.50, 0.50), mid_row(SEC, SEC, 0.52, 0.50, "kalshi"),
                mid_row(2 * SEC, 60 * SEC, 0.52, 0.52, "poly")]
        got = crosscheck.moves(edge)
        self.assertEqual(counts(got, "kalshi"), (1, 1, 1, 1, 1))
        self.assertEqual(counts(got, "poly"), (1, 1, 0, 0, 0))
        # the data ends at 11 s: 10 s fits exactly, 60 s runs past the end
        end = crosscheck.moves([mid_row(0, SEC, 0.50, 0.50), mid_row(SEC, 10 * SEC, 0.52, 0.50, "kalshi")])["kalshi"]
        self.assertEqual((end["known_1s"], end["known_10s"], end["known_60s"]), (1, 1, 0))

    def test_a_hole_before_the_move_does_not_matter_and_the_row_after_it_is_no_move(self):
        # the row where coverage resumes names no venue; the next row's previous midpoint is that row's
        rows = [mid_row(0, SEC, 0.50, 0.50), mid_row(SEC, 5 * SEC, None, None, covered=False),
                mid_row(6 * SEC, 5 * SEC, 0.52, 0.50), mid_row(11 * SEC, 70 * SEC, 0.54, 0.50, "kalshi")]
        self.assertEqual(counts(crosscheck.moves(rows), "kalshi"), (1, 1, 0, 0, 0))
        # a venue named on the row after a hole is still no move: its previous row has no midpoint
        after = [mid_row(0, SEC, 0.50, 0.50), mid_row(SEC, 5 * SEC, None, None, covered=False),
                 mid_row(6 * SEC, 70 * SEC, 0.60, 0.50, "kalshi")]
        self.assertEqual(crosscheck.moves(after), {})

    def test_an_empty_side_is_no_move(self):
        for venue, empty, after in (("kalshi", {"k_no_bid": None}, (0.50, 0.50)),
                                    ("kalshi", {"k_no_bid": None}, (0.52, 0.50)),
                                    ("kalshi", {"k_yes_bid": None}, (0.52, 0.50)),
                                    ("poly", {"p_yes_bid": None}, (0.50, 0.52))):
            rows = [mid_row(0, 10 * SEC, 0.50, 0.50), mid_row(10 * SEC, 10 * SEC, 0.50, 0.50, venue, **empty),
                    mid_row(20 * SEC, 10 * SEC, *after, venue)]
            self.assertEqual(crosscheck.moves(rows), {}, (venue, empty, after))

    def test_suspect_and_uncovered_rows_have_no_midpoint(self):
        for hidden in ({"suspect": True}, {"covered": False}):
            rows = [mid_row(0, 10 * SEC, 0.50, 0.50),
                    mid_row(10 * SEC, 10 * SEC, 0.52, 0.50, "kalshi", **hidden),
                    mid_row(20 * SEC, 10 * SEC, 0.54, 0.50, "kalshi"),
                    mid_row(30 * SEC, 100 * SEC, 0.56, 0.50, "kalshi")]
            got = crosscheck.moves(rows)
            self.assertEqual(counts(got, "kalshi"), (1, 1, 0, 0, 0), hidden)

    def test_who_follows(self):
        kalshi_leads = [mid_row(0, SEC, 0.50, 0.50), mid_row(SEC, SEC, 0.52, 0.50, "kalshi"),
                        mid_row(2 * SEC, SEC, 0.54, 0.50, "kalshi"),             # Kalshi again: not a follow
                        mid_row(3 * SEC, 67 * SEC, 0.54, 0.48, "poly")]          # Polymarket down: the wrong way
        got = crosscheck.moves(kalshi_leads)
        self.assertEqual(counts(got, "kalshi"), (2, 2, 0, 0, 0))
        self.assertEqual(counts(got, "poly"), (1, 1, 0, 0, 0))
        poly_leads = [mid_row(0, SEC, 0.50, 0.50), mid_row(SEC, SEC, 0.50, 0.48, "poly"),
                      mid_row(2 * SEC, 68 * SEC, 0.48, 0.48, "kalshi")]          # Kalshi down 1 s after: a follow
        got = crosscheck.moves(poly_leads)
        self.assertEqual(counts(got, "kalshi"), (1, 1, 0, 0, 0))
        self.assertEqual(counts(got, "poly"), (1, 1, 1, 1, 1))

    def test_the_same_millisecond_is_not_a_follow_whatever_the_order_of_the_rows(self):
        for zero_venue in ("kalshi", "poly"):
            if zero_venue == "kalshi":
                one = mid_row(10 * SEC, 0, 0.52, 0.50, "kalshi")
                two = mid_row(10 * SEC, 10 * SEC, 0.52, 0.52, "poly")
            else:
                one = mid_row(10 * SEC, 0, 0.50, 0.52, "poly")
                two = mid_row(10 * SEC, 10 * SEC, 0.52, 0.52, "kalshi")
            before = mid_row(0, 10 * SEC, 0.50, 0.50)
            for order in ((before, one, two), (before, two, one), (two, one, before)):
                got = crosscheck.moves(list(order))
                # the data ends at 20 s: 1 s and 10 s are known and not followed, 60 s is unknown
                self.assertEqual([(v, got[v]["moves"], got[v]["known_1s"], got[v]["known_10s"], got[v]["known_60s"],
                                   got[v]["followed_60s"]) for v in sorted(got)],
                                 [("kalshi", 1, 1, 1, 0, 0), ("poly", 1, 1, 1, 0, 0)], (zero_venue, order))

    def test_a_row_naming_no_venue_comes_last_among_rows_of_one_time_and_length(self):
        # two rows of the same time and length, one naming Kalshi and one naming no venue (NULLS LAST, as the SQL
        # orders them): the Kalshi row comes first, so its previous row is the one before both and it is a move
        rows = [mid_row(0, 10 * SEC, 0.50, 0.50), mid_row(10 * SEC, 5 * SEC, 0.54, 0.50),
                mid_row(10 * SEC, 5 * SEC, 0.54, 0.50, "kalshi")]
        self.assertEqual(counts(crosscheck.moves(rows), "kalshi"), (1, 0, 0, 0, 0))

    def test_no_rows_no_moves(self):
        self.assertEqual(crosscheck.moves([]), {})

    def test_rows_of_two_pairs_are_refused(self):
        with self.assertRaises(ValueError):
            crosscheck.moves(six_moves("A") + six_moves("B"))


class CountOpportunitiesTest(unittest.TestCase):
    def test_chains(self):
        # five opportunities of pair A, one of them across two midnights
        self.assertEqual(crosscheck.count_opportunities(chain_a()), 5)

    def test_the_split_shape_counts_once_per_pair(self):
        episodes = chain_a() + [
            ep("2026-11-20 23:00:00", 3600, pair_id="S", end_reason="midnight"),
            ep("2026-11-21 00:00:00", 300, pair_id="S", continues=True, end_reason="coverage_gap"),
            ep("2026-11-21 00:06:00", 86040, pair_id="S", opp="2026-11-21 00:00:00", end_reason="midnight"),
            ep("2026-11-22 00:00:00", 100, pair_id="S", continues=True)]
        self.assertEqual(crosscheck.count_opportunities(episodes), 6)

    def test_no_episodes(self):
        self.assertEqual(crosscheck.count_opportunities([]), 0)


class CommandTest(unittest.TestCase):
    """The command on a fixture: pair P on 2026-11-20 with something to say for Q1, Q5 and Q6 at once."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = os.path.join(self.tmp.name, "store")
        self.fx = Fixture(self.store)
        for day in (D19, D20):
            self.fx.add("daily_quality", day, [quality(venue="kalshi"), quality(venue="poly")])
        self.fx.add("pairs", D20, [pair(pair_id="P"), pair(pair_id="Q")])
        rows = six_moves()
        # P covered 220 s: positive for 165 s (the first row and the long one), tradable 10 s of it; Kalshi's price is
        # old for 5 s of the first row, Polymarket's for 60 s of the long row
        rows[0].update(gap_pyes_kno_c=1.0, tradable_pyes_kno=True, k_age_ms=55 * SEC, p_age_ms=5 * SEC)
        rows[5].update(gap_pno_kyes_c=2.0, k_age_ms=0, p_age_ms=65 * SEC)
        rows[6].update(gap_pyes_kno_c=-1.0, k_age_ms=1000, p_age_ms=1000)
        self.fx.add("pair_quotes", D20, rows + six_moves("Q"))
        self.fx.finish()

    def run_main(self, *argv, data=True):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = crosscheck.main(list(argv), data=self.fx.data() if data is True else data)
        return code, out.getvalue(), err.getvalue()

    @staticmethod
    def measures(text):
        """{name: (sql, python, flagged)} for the measure lines of the output (the lines starting with q1, q5, q6)."""
        found = {}
        for line in text.splitlines():
            words = line.split()
            if words and words[0][:3] in ("q1.", "q5.", "q6."):
                found[words[0]] = (words[1], words[2], words[3:] == ["DIFFERS"])
        return found

    def test_sql_and_python_agree(self):
        code, out, err = self.run_main("--date", D20, "--pair", "P")
        self.assertEqual((code, err), (0, ""))
        got = self.measures(out)
        self.assertEqual(sorted(name for name, (_, _, flagged) in got.items() if flagged), [])
        self.assertTrue(all(sql == py for sql, py, _ in got.values()), got)
        # the values themselves, worked out by hand: 220 s covered, 165 s positive, 10 s tradable, the largest gap 2
        self.assertEqual({k: got[k][1] for k in ("q1.hours_covered", "q1.positive_pct", "q1.tradable_pct",
                                                 "q1.max_gap_c")},
                         {"q1.hours_covered": "0.06", "q1.positive_pct": "75.0", "q1.tradable_pct": "4.5",
                          "q1.max_gap_c": "2.00"})
        self.assertEqual({k: got[k][1] for k in ("q5.gap_hours", "q5.kalshi_stale_pct", "q5.poly_stale_pct",
                                                 "q5.either_stale_pct")},
                         {"q5.gap_hours": "0.05", "q5.kalshi_stale_pct": "3.0", "q5.poly_stale_pct": "36.4",
                          "q5.either_stale_pct": "39.4"})
        # half a cent (the default): Kalshi 4 moves, 3 known within 60 s, 1 followed within 1 s and 10 s, 1 of 3 within
        # 60 s; Polymarket 2 moves, 0 of 2, 1 of 2 and 2 of 2 followed
        self.assertEqual({k: got[k][1] for k in got if k.startswith("q6.kalshi.")},
                         {"q6.kalshi.moves": "4", "q6.kalshi.known_60s": "3", "q6.kalshi.followed_1s_pct": "25.0",
                          "q6.kalshi.followed_10s_pct": "25.0", "q6.kalshi.followed_60s_pct": "33.3"})
        self.assertEqual({k: got[k][1] for k in got if k.startswith("q6.poly.")},
                         {"q6.poly.moves": "2", "q6.poly.known_60s": "2", "q6.poly.followed_1s_pct": "0.0",
                          "q6.poly.followed_10s_pct": "50.0", "q6.poly.followed_60s_pct": "100.0"})

    def test_a_suspect_stretch_is_a_hole_in_sql_and_python_alike(self):
        self.fx.add("pairs", D20, [pair(pair_id="S")])
        self.fx.add("pair_quotes", D20, follow_after_a_suspect_stretch("S"))
        self.fx.finish()
        code, out, err = self.run_main("--date", D20, "--pair", "S")
        got = self.measures(out)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual({k: got[k] for k in got if k.startswith("q6.kalshi.")},
                         {"q6.kalshi.moves": ("1", "1", False), "q6.kalshi.known_60s": ("1", "1", False),
                          "q6.kalshi.followed_1s_pct": ("0.0", "0.0", False),
                          "q6.kalshi.followed_10s_pct": ("-", "-", False),         # the 10 s window runs into the stretch
                          "q6.kalshi.followed_60s_pct": ("100.0", "100.0", False)})

    def test_the_minimum_move_goes_to_both_sides(self):
        code, out, _ = self.run_main("--date", D20, "--pair", "P", "--min-move-c", "1")
        got = self.measures(out)
        self.assertEqual(code, 0)
        self.assertEqual((got["q6.kalshi.moves"], got["q6.poly.moves"]), (("3", "3", False), ("2", "2", False)))
        self.assertEqual(got["q6.kalshi.followed_60s_pct"][:2], ("50.0", "50.0"))

    def test_the_other_pair_is_not_mixed_in(self):
        _, out, _ = self.run_main("--date", D20, "--pair", "Q")
        got = self.measures(out)
        self.assertEqual(got["q1.positive_pct"][:2], ("0.0", "0.0"))          # Q has no gaps at all
        self.assertEqual(got["q1.max_gap_c"][:2], ("-", "-"))
        self.assertEqual(got["q6.kalshi.moves"][:2], ("4", "4"))

    def test_a_difference_is_shown_and_fails_the_run(self):
        wrong = {"hours_covered": 1.0, "positive_pct": 75.0, "tradable_pct": 4.5, "max_gap_c": 2.0}
        with mock.patch.object(crosscheck, "gap_overview", return_value=wrong):
            code, out, _ = self.run_main("--date", D20, "--pair", "P")
        got = self.measures(out)
        self.assertEqual(code, 1)
        self.assertEqual(sorted(name for name, (_, _, flagged) in got.items() if flagged), ["q1.hours_covered"])

    def test_it_opens_the_source_it_is_given_and_never_prints_it(self):
        code, out, err = self.run_main("--date", D20, "--pair", "P", "--source", self.store, data=None)
        self.assertEqual(code, 0)
        self.assertNotIn(self.store, out + err)
        self.assertNotIn(self.tmp.name, out + err)

    def test_an_error_does_not_print_the_address_or_the_password(self):
        secret = "https://secret.example.com/data"
        with mock.patch.dict(os.environ, {"PMA_PASSWORD": "hunter2"}):
            with mock.patch.object(crosscheck, "open_data", side_effect=OSError(
                    "cannot read %s/curated/manifest.json with hunter2 as password" % secret)):
                code, out, err = self.run_main("--date", D20, "--pair", "P", "--source", secret, data=None)
        self.assertEqual(code, 2)
        self.assertTrue(err.startswith("error: "), err)
        for text in ("secret.example.com", "hunter2"):
            self.assertNotIn(text, out + err)

    def test_no_source_or_no_password_exits_2_with_the_message(self):
        # open_data stops with SystemExit(message) for these; the documented exit code is 2, not Python's 1
        for argv, word in ((("--date", D20, "--pair", "P"), "No data source"),
                           (("--date", D20, "--pair", "P", "--source", "https://secret.example.com/data"), "password")):
            with self.subTest(argv):
                with mock.patch.dict(os.environ):
                    os.environ.pop("PMA_URL", None)
                    os.environ.pop("PMA_PASSWORD", None)
                    code, out, err = self.run_main(*argv, data=None)
                self.assertEqual((code, out), (2, ""))
                self.assertTrue(err.startswith("error: "), err)
                self.assertIn(word, err)
                self.assertNotIn("secret.example.com", err)

    def test_what_cannot_be_used_is_an_error(self):
        for argv in (("--date", D20, "--pair", "nope"), ("--date", "2026-13-40", "--pair", "P"),
                     ("--date", D20, "--pair", "P", "--min-move-c", "50")):
            with self.subTest(argv):
                code, out, err = self.run_main(*argv)
                self.assertEqual((code, out), (2, ""))
                self.assertTrue(err.startswith("error: "), err)

    def test_a_pair_with_no_rows_that_day_is_an_error(self):
        self.fx.add("pairs", D19, [pair(pair_id="Z")])
        self.fx.finish()
        code, out, err = self.run_main("--date", D20, "--pair", "Z")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("no pair_quotes rows", err)

    def test_a_day_flagged_incomplete_is_said_to_be(self):
        self.fx.add("daily_quality", D20, [quality(venue="kalshi", complete=False)])
        self.fx.finish()
        code, out, _ = self.run_main("--date", D20, "--pair", "P")
        self.assertEqual(code, 1)
        self.assertIn("incomplete", out)
        self.assertEqual(self.measures(out)["q1.positive_pct"][:2], ("-", "75.0"))


if __name__ == "__main__":
    unittest.main()
