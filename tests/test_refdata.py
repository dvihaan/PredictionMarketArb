"""Tests for recorder/refdata.py: pairs.jsonl and the T-bill rate, without network access.

    .venv/bin/python -m unittest discover -s tests
"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from recorder import refdata  # noqa: E402
from recorder.store import LocalStore  # noqa: E402

# The first lines of the real file (fetched 2026-11-17), trimmed to the columns that matter.
CSV = """Date,"4 WEEKS COUPON EQUIVALENT","13 WEEKS BANK DISCOUNT","13 WEEKS COUPON EQUIVALENT"
11/13/2026,4.02,4.13,4.23
11/16/2026,4.02,4.16,4.26
11/12/2026,4.01,4.12,N/A
"""


class Resp:
    def __init__(self, text, status=200):
        self.text, self.status = text, status

    def raise_for_status(self):
        if self.status >= 400:
            raise RuntimeError(f"HTTP {self.status}")

    def json(self):
        return json.loads(self.text)


class TbillTest(unittest.TestCase):
    def test_parse_takes_latest_13_week_coupon_equivalent(self):
        self.assertEqual(refdata.parse_tbill_csv(CSV), ("2026-11-16", 4.26))

    def test_parse_empty(self):
        self.assertIsNone(refdata.parse_tbill_csv('Date,"13 WEEKS COUPON EQUIVALENT"\n'))

    def test_fetch_falls_back_to_previous_year(self):
        calls = []

        class Session:
            def get(self, url, timeout):
                calls.append(url)
                return Resp('Date,"13 WEEKS COUPON EQUIVALENT"\n') if "/2027/" in url else Resp(CSV)

        got = refdata.fetch_tbill(Session(), "2027-01-02")
        self.assertEqual((got["rate_date"], got["yield_pct"]), ("2026-11-16", 4.26))
        self.assertEqual(len(calls), 2)

    def test_fetch_unreachable_returns_none(self):
        class Session:
            def get(self, url, timeout):
                return Resp("", status=503)

        self.assertIsNone(refdata.fetch_tbill(Session(), "2026-11-17"))


class FetchMarketTest(unittest.TestCase):
    def test_retries_rate_limit_then_succeeds(self):
        replies = [Resp("", status=429), Resp("", status=429), Resp(json.dumps({"market": {"ticker": "K"}}))]
        for r in replies:
            r.status_code = r.status

        class Session:
            def get(self, url, timeout):
                return replies.pop(0)

        pauses = []
        got = refdata.fetch_market(Session(), "https://x/{}", "K", sleep=pauses.append)
        self.assertEqual(got, {"ticker": "K"})
        self.assertEqual(pauses, [1.0, 2.0])

    def test_gives_up_with_error_record(self):
        class Session:
            def get(self, url, timeout):
                r = Resp("", status=429)
                r.status_code = 429
                return r

        got = refdata.fetch_market(Session(), "https://x/{}", "K", attempts=3, sleep=lambda s: None)
        self.assertEqual(got["id"], "K")
        self.assertIn("429", got["error"])


class SnapshotTest(unittest.TestCase):
    def test_writes_pairs_jsonl_and_tbill(self):
        pairs = [{"pair_id": "A", "kalshi_ticker": "KA", "poly_yes_token": "1", "poly_market_id": "11"},
                 {"pair_id": "B", "kalshi_ticker": "KB", "poly_yes_token": "2", "poly_market_id": "22"}]

        class Session:
            headers = {}

            def get(self, url, timeout):
                if "treasury" in url:
                    return Resp(CSV)
                return Resp(json.dumps({"market": {"ticker": url.rsplit("/", 1)[1]}}))

        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "pairs.json")
            with open(src, "w", encoding="utf-8") as f:
                json.dump({"pairs": pairs}, f)
            store = LocalStore(os.path.join(d, "store"))
            with mock.patch.object(refdata.requests, "Session", Session):
                n_pairs, n_k, n_p, errors, tbill, fees = refdata.snapshot(store, "2026-11-17", src, pause_s=0)
            lines = store.read("ref/pairs/date=2026-11-17/pairs.jsonl").decode().splitlines()
            self.assertEqual([json.loads(x)["pair_id"] for x in lines], ["A", "B"])
            rate = json.loads(store.read("ref/rates/date=2026-11-17/tbill.json"))
            self.assertEqual((rate["rate_date"], rate["yield_pct"]), ("2026-11-16", 4.26))
            self.assertEqual((n_pairs, n_k, n_p, errors), (2, 2, 2, 0))
            self.assertTrue(fees.startswith("fees published for 0 of 2 Polymarket and 0 of 2 Kalshi pairs"), fees)


class PublishedFeeTest(unittest.TestCase):
    """The venues' own taker fee rates, read from the daily snapshot records: the analyses use these
    (Binoy, 2026-12-02, after Polymarket changed most rates on 2026-11-21)."""

    def test_polymarket_rate(self):
        rate = refdata.poly_taker_rate
        self.assertEqual(rate({"feesEnabled": True, "feeSchedule": {"rate": 0.01, "exponent": 1, "takerOnly": True}}),
                         0.01)
        self.assertEqual(rate({"feesEnabled": True, "feeSchedule": {"rate": 0.04}}), 0.04)     # no exponent: 1
        self.assertEqual(rate({"feesEnabled": False, "feeSchedule": {"rate": 0.05}}), 0.0)      # fees off
        self.assertIsNone(rate({"id": "11", "error": "HTTPError: 500"}))                        # not fetched
        self.assertIsNone(rate(None))
        self.assertIsNone(rate({"feesEnabled": True}))                                          # no schedule
        self.assertIsNone(rate({"feesEnabled": True, "feeSchedule": {"rate": 0.02, "exponent": 2}}))  # other formula

    def test_kalshi_rate(self):
        rate = refdata.kalshi_taker_rate
        self.assertEqual(rate({"fee_type": "quadratic", "fee_multiplier": 1}), 0.07)
        self.assertEqual(rate({"fee_type": "quadratic", "fee_multiplier": 0.5}), 0.035)
        self.assertIsNone(rate({"fee_type": "flat", "fee_multiplier": 1}))
        self.assertIsNone(rate({"fee_type": "quadratic"}))
        self.assertIsNone(rate(None))

    def test_rates_per_pair_and_summary(self):
        pairs = [{"pair_id": "A", "kalshi_ticker": "KXA-1", "poly_market_id": "11", "kalshi_fee_rate": 0.07,
                  "poly_fee_rate": 0.05},
                 {"pair_id": "B", "kalshi_ticker": "KXB-1", "poly_market_id": 22, "kalshi_fee_rate": 0.07,
                  "poly_fee_rate": 0.04}]
        kalshi = {"KXA-1": {"ticker": "KXA-1", "event_ticker": "KXA-26"},
                  "KXB-1": {"ticker": "KXB-1", "event_ticker": "KXB-26NOV"}}
        series = {"KXA": {"fee_type": "quadratic", "fee_multiplier": 1}}                 # KXB's series missing
        poly = {"11": {"feesEnabled": True, "feeSchedule": {"rate": 0.01, "exponent": 1}},
                "22": {"feesEnabled": True, "feeSchedule": {"rate": 0.04, "exponent": 1}}}
        self.assertEqual(refdata.published_rates(pairs[0], kalshi, poly, series), {"kalshi": 0.07, "poly": 0.01})
        self.assertEqual(refdata.published_rates(pairs[1], kalshi, poly, series), {"kalshi": None, "poly": 0.04})
        self.assertEqual(refdata.fee_summary(pairs, kalshi, poly, series),
                         "fees published for 2 of 2 Polymarket and 1 of 2 Kalshi pairs (the analyses use these, "
                         "else the pairs file's rate); 1 differ from the pairs file")


if __name__ == "__main__":
    unittest.main()
