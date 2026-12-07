import unittest
from datetime import date, timedelta

from international_market import (\n    build_iran_usd_series, correlate_international_prices, parse_brandat_exact_offer,\n    parse_hoteudeals_exact_offer, parse_nedostavka_monthly,\n)


class InternationalMarketCorrelationTests(unittest.TestCase):
    def test_detects_three_day_lead_after_fx_normalization(self):
        start = date(2026, 1, 1)
        global_prices = []
        iran_prices = []
        for index in range(24):
            day = start + timedelta(days=index)
            global_price = 200 + index * 2 + (index % 4) * 0.5
            global_prices.append({"date": day.isoformat(), "price_usd": global_price})
            # Iranian local USD-equivalent price follows global price three days later.
            source_index = max(0, index - 3)
            local_usd = 100 + source_index * 1.0 + (source_index % 4) * 0.25
            iran_prices.append({
                "date": day.isoformat(),
                "price": local_usd * 700_000,
                "usd_toman": 700_000,
            })
        result = correlate_international_prices(
            iran_prices, global_prices, max_lag_days=5, min_samples=8
        )
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["best_lag_days"], 3)
        self.assertGreater(result["correlation"], 0.8)

    def test_insufficient_data_does_not_claim_relationship(self):
        result = correlate_international_prices(
            [{"date": "2026-01-01", "price": 100, "usd_toman": 1}],
            [{"date": "2026-01-01", "price_usd": 200}],
        )
        self.assertEqual(result["status"], "insufficient_history")
        self.assertIsNone(result["correlation"])


if __name__ == "__main__":
    unittest.main()
