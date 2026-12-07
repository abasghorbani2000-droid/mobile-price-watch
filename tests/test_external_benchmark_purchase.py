import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from purchase_advisor import evaluate_external_benchmark_purchase


class ExternalBenchmarkPurchaseTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 7, 12, 0, tzinfo=ZoneInfo("Asia/Tehran"))
        self.data = {
            "products": [{
                "watchlist_name": "Test phone 8/256",
                "capacity": "8/256",
                "marketplace": "Test marketplace",
                "series": [
                    ["2026-11-08", 100_000_000],
                    ["2026-11-13", 102_000_000],
                    ["2026-11-18", 101_000_000],
                    ["2026-11-23", 104_000_000],
                    ["2026-11-28", 105_000_000],
                    ["2026-12-03", 106_000_000],
                ],
            }]
        }

    def test_buy_when_live_price_is_below_historical_lower_quartile(self):
        result = evaluate_external_benchmark_purchase(
            "Test phone 8/256", 90_000_000, self.data, self.now
        )
        self.assertEqual(result["decision"], "buy_now")
        self.assertTrue(result["benchmark_only"])
        self.assertFalse(result["forecast_training"])

    def test_stale_history_does_not_create_a_decision(self):
        stale = {"products": [{
            **self.data["products"][0],
            "series": [["2026-10-01", 100_000_000], ["2026-10-20", 105_000_000]],
        }]}
        result = evaluate_external_benchmark_purchase(
            "Test phone 8/256", 90_000_000, stale, self.now
        )
        self.assertEqual(result["decision"], "insufficient_data")
        self.assertEqual(result["benchmark_status"], "stale_or_sparse")


if __name__ == "__main__":
    unittest.main()
