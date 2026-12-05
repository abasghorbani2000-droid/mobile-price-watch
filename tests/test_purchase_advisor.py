import unittest
from datetime import date, timedelta

from purchase_advisor import evaluate_purchase, extended_forecasts


class PurchaseAdvisorTests(unittest.TestCase):
    def make_history(self, days=65, start_price=100_000_000, end_price=100_000_000):
        start = date(2026, 8, 1)
        rows = []
        for i in range(days):
            price = round(start_price + (end_price - start_price) * i / max(1, days - 1))
            day = start + timedelta(days=i)
            rows.append({
                "name": "Test phone",
                "observed_at_iran": day.isoformat() + "T12:00:00+03:30",
                "market_median": price,
                "forecast_price": price,
                "status": "ok",
                "unique_sellers": 4,
                "source_comparison": {"status": "mobile_ir_only"},
                "quality_audit": {"status": "passed"},
            })
        return rows

    def test_extended_forecasts_require_exact_horizon_backtests(self):
        result = extended_forecasts(self.make_history(65))
        self.assertEqual(result["forecasts"]["7"]["status"], "ok")
        self.assertEqual(result["forecasts"]["14"]["status"], "ok")
        self.assertEqual(result["forecasts"]["21"]["status"], "ok")
        self.assertGreaterEqual(result["forecasts"]["21"]["backtest_samples"], 5)

    def test_short_history_does_not_create_purchase_signal(self):
        result = evaluate_purchase(self.make_history(9))
        self.assertEqual(result["decision"], "insufficient_data")

    def test_flat_price_does_not_trigger_buy_alert(self):
        result = evaluate_purchase(self.make_history(45))
        self.assertEqual(result["decision"], "wait")

    def test_falling_prices_do_not_trigger_buy_alert(self):
        rows = self.make_history(65, 110_000_000, 90_000_000)
        result = evaluate_purchase(rows)
        self.assertNotEqual(result["decision"], "buy_now")
        self.assertIn(result["decision"], {"wait", "insufficient_data"})

    def test_purchase_advice_contains_comparison(self):
        result = evaluate_purchase(self.make_history(45))
        self.assertIn("current_price", result)
        self.assertIn("reference_median_14d", result)

    def test_valid_discount_with_stable_outlook_can_trigger_buy(self):
        rows = self.make_history(65)
        rows[-1]["market_median"] = 97_000_000
        rows[-1]["forecast_price"] = 97_000_000
        result = evaluate_purchase(rows)
        self.assertEqual(result["decision"], "buy_now")
        self.assertGreaterEqual(result["discount_vs_14d_median_pct"], 1.5)


if __name__ == "__main__":
    unittest.main()
