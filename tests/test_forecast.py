import unittest
from datetime import date, timedelta

from forecast import build_daily_series, forecast_horizons, fx_return_correlation


class ForecastTests(unittest.TestCase):
    def make_history(self, days=35):
        start = date(2026, 10, 1)
        rows = []
        for i in range(days):
            day = start + timedelta(days=i)
            rows.append({
                "name": "Test phone",
                "observed_at_iran": day.isoformat() + "T12:00:00+03:30",
                "market_median": 80_000_000 + i * 100_000,
                "forecast_price": 80_000_000 + i * 100_000,
                "usd_toman": 300_000 + i * 300,
                "status": "ok",
                "unique_sellers": 4,
            })
        return rows

    def test_daily_series_aggregates_duplicate_observations(self):
        rows = self.make_history(3)
        rows.append(dict(rows[0], market_median=82_000_000, forecast_price=82_000_000))
        series = build_daily_series(rows)
        self.assertEqual(len(series), 3)
        self.assertEqual(series[0]["price"], 81_000_000)

    def test_walk_forward_forecast_all_horizons(self):
        result = forecast_horizons(self.make_history())
        self.assertEqual(result["daily_points"], 35)
        for horizon in ("1", "3", "7"):
            self.assertEqual(result["forecasts"][horizon]["status"], "ok")
            self.assertGreater(result["forecasts"][horizon]["backtest_samples"], 2)
            self.assertGreater(result["forecasts"][horizon]["predicted_price"], 0)

    def test_short_history_does_not_make_up_forecast(self):
        result = forecast_horizons(self.make_history(5))
        self.assertEqual(result["forecasts"]["1"]["status"], "insufficient_history")

    def test_fx_correlation_requires_enough_daily_pairs(self):
        result = fx_return_correlation(self.make_history(20))
        self.assertEqual(result["status"], "ok")
        self.assertGreater(result["correlation"], 0.9)


if __name__ == "__main__":
    unittest.main()
