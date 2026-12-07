import unittest
from datetime import date, timedelta

from forecast import build_daily_series, forecast_horizons, fx_return_correlation, market_factor_correlations, _walk_forward


class ForecastTests(unittest.TestCase):
    def make_history(self, days=45):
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
                "gold18_toman": 2_500_000 + i * 2_500,
                "aed_toman": 80_000 + i * 80,
                "gold_ounce_usd": 4_000 + i * 4,
                "status": "ok",
                "quality_audit": {"status": "passed"},
                "unique_sellers": 4,
                "listing_freshness": {"fresh": 4, "stale": 0, "unknown": 0},
            })
        return rows

    def test_daily_series_uses_forecast_price(self):
        rows = self.make_history(3)
        rows[0]["forecast_price"] = 91_000_000
        series = build_daily_series(rows)
        self.assertEqual(series[0]["price"], 91_000_000)


    def test_quality_rejected_records_never_enter_forecast_training(self):
        rows = self.make_history(3)
        rows[1]["quality_audit"] = {"status": "rejected"}
        series = build_daily_series(rows)
        self.assertEqual(len(series), 2)
        self.assertNotEqual(series[1]["date"], rows[1]["observed_at_iran"][:10])


    def test_legacy_records_without_freshness_are_excluded(self):
        rows = self.make_history(3)
        for row in rows:
            row.pop("listing_freshness")
        self.assertEqual(build_daily_series(rows), [])

    def test_records_with_fewer_than_three_fresh_sellers_are_excluded(self):
        rows = self.make_history(3)
        rows[1]["listing_freshness"]["fresh"] = 2
        series = build_daily_series(rows)
        self.assertEqual(len(series), 2)

    def test_daily_series_excludes_source_divergence(self):
        rows = self.make_history(3)
        rows[1]["source_comparison"] = {"status": "divergence"}
        series = build_daily_series(rows)
        self.assertEqual(len(series), 2)
        self.assertNotEqual(series[1]["date"], rows[1]["observed_at_iran"][:10])

    def test_daily_series_aggregates_duplicate_observations(self):
        rows = self.make_history(3)
        rows.append(dict(rows[0], market_median=82_000_000, forecast_price=82_000_000))
        series = build_daily_series(rows)
        self.assertEqual(len(series), 3)
        self.assertEqual(series[0]["price"], 81_000_000)

    def test_walk_forward_uses_exact_horizon(self):
        rows = self.make_history(20)
        series = build_daily_series(rows)
        exact = _walk_forward(series, 1)
        self.assertEqual(len(exact), 10)
        gapped = [p for p in series if p["day"] != series[12]["day"]]
        self.assertNotIn(series[12]["day"], [p["day"] for p in gapped])
        # The origin immediately before a missing target date must not be scored as a 1-day forecast.
        origin_index = 11
        self.assertNotEqual(gapped[origin_index + 1]["day"], gapped[origin_index]["day"] + timedelta(days=1))

    def test_walk_forward_forecast_all_horizons(self):
        result = forecast_horizons(self.make_history())
        self.assertEqual(result["daily_points"], 45)
        for horizon in ("1", "3", "7"):
            self.assertEqual(result["forecasts"][horizon]["status"], "ok")
            self.assertGreaterEqual(result["forecasts"][horizon]["backtest_samples"], 5)
            self.assertGreater(result["forecasts"][horizon]["predicted_price"], 0)
            self.assertIn("historical_error_band_pct", result["forecasts"][horizon])

    def test_short_history_does_not_make_up_forecast(self):
        result = forecast_horizons(self.make_history(10))
        self.assertEqual(result["forecasts"]["1"]["status"], "insufficient_history")

    def test_market_factor_correlations_require_enough_daily_pairs(self):
        result = market_factor_correlations(self.make_history(20))
        self.assertEqual(result["gold18_toman"]["status"], "ok")
        self.assertGreater(result["gold18_toman"]["correlation"], 0.9)
        self.assertEqual(result["aed_toman"]["status"], "ok")
        self.assertEqual(result["gold_ounce_usd"]["status"], "ok")

    def test_fx_correlation_requires_enough_daily_pairs(self):
        result = fx_return_correlation(self.make_history(20))
        self.assertEqual(result["status"], "ok")
        self.assertGreater(result["correlation"], 0.9)


if __name__ == "__main__":
    unittest.main()
