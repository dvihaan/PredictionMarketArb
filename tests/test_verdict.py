"""research/verdict.py: the reviewed rule statuses over the published tables, and the fixed bankroll."""
import tempfile
import unittest

from research import verdict
from tests.research_fixtures import Fixture, episode, fill_live, pair, quality, quote

DAY = "2026-11-24"


def trade(start, pair_id="A", capital=1000.0, profit=10.0, resolves="2026-12-24"):
    return {"start": start, "pair_id": pair_id, "capital": capital, "profit": profit, "resolves": resolves}


class BankrollTest(unittest.TestCase):
    def test_capital_stays_tied_up_until_the_pair_resolves(self):
        got = verdict.bankroll([trade("2026-11-24 01:00:00"), trade("2026-11-25 01:00:00"),
                                trade("2026-12-24 23:00:00"), trade("2026-12-25 00:00:01", resolves="2026-12-30")])
        self.assertEqual([t["start"][:10] for t in got["taken"]], ["2026-11-24", "2026-12-25"])
        self.assertEqual(got["profit"], 20.0)

    def test_total_limit_and_partial_trades(self):
        got = verdict.bankroll([trade("2026-11-24 01:00:00", "A"), trade("2026-11-24 02:00:00", "B")], total=1500.0)
        self.assertEqual([t["share"] for t in got["taken"]], [1.0, 0.5])
        self.assertEqual((got["profit"], got["capital"]), (15.0, 1500.0))

    def test_return_per_year(self):
        got = verdict.bankroll([trade("2026-11-24 01:00:00", profit=10.0, resolves="2026-12-24")])
        self.assertEqual(got["per_year_pct"], round(100 * 0.01 * 365 / 30, 1))

    def test_nothing_to_trade(self):
        self.assertEqual(verdict.bankroll([])["per_year_pct"], None)


class StudyTest(unittest.TestCase):
    def study(self, statuses, **changes):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        fx = Fixture(tmp.name)
        good = dict(pair_id="A", rule_status="template-read", opportunity_id="o1", start_utc=DAY + " 01:00:00",
                    profit_1k=5.0, size_1k=500.0, start_excess_pct=2.0, profit_1000ms=3.0, start_profit=5.0,
                    start_size=500.0, duration_s=2.0, est_resolution="2026-12-24", actionable=False)
        fx.add("episodes", DAY, [episode(**{**good, **changes})])
        fx.add("pairs", DAY, [pair(pair_id="A", rule_status="template-read", est_resolution="2026-12-24")])
        fx.add("maker_fills_live", DAY, [fill_live(pair_id="A", rule_status="template-read", latency_ms=1000,
                                                   size=10.0, capital=9.0, profit=1.0, quoted_edge_c=10.0,
                                                   realized_edge_c=10.0, est_resolution="2026-12-24")])
        fx.add("daily_quality", DAY, [quality(venue="kalshi"), quality(venue="poly")])
        fx.add("pair_quotes", DAY, [quote(pair_id="A", dur_ms=60_000, gap_pyes_kno_c=1.5)])
        fx.finish()
        return verdict.Study(fx.data(), statuses, DAY, DAY)

    def test_the_review_makes_a_pair_actionable(self):
        study = self.study({"A": "read-close"})
        self.assertEqual(study.mismatches(), 0)
        got = verdict.taker(study)
        self.assertEqual((got["stored"]["actionable"], got["reviewed"]["actionable"]), (0, 1))
        self.assertEqual(got["reviewed"]["bankroll, at the start"]["profit"], 5.0)
        self.assertEqual(got["reviewed"]["bankroll, 1 s late"]["profit"], 3.0)
        self.assertEqual(verdict.maker(study)["kalshi"]["profit"], 1.0)

    def test_an_uncleared_pair_stays_out(self):
        study = self.study({"A": "template-read"})
        self.assertEqual(verdict.taker(study)["reviewed"]["actionable"], 0)
        self.assertEqual(verdict.maker(study)["kalshi"]["fills"], 0)

    def test_each_condition_still_counts(self):
        for change in ({"profit_1k": 0.99}, {"start_excess_pct": 0.0}, {"profit_1000ms": 0.0},
                       {"continues": True, "actionable": None}):
            with self.subTest(change):
                self.assertEqual(verdict.taker(self.study({"A": "read-close"}, **change))["reviewed"]["actionable"], 0)

    def test_a_stored_value_that_does_not_fit_is_found(self):
        self.assertEqual(self.study({}, actionable=True).mismatches(), 1)


if __name__ == "__main__":
    unittest.main()
