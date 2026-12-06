import copy
import unittest

from external_history import (
    build_benchmark_summary,
    walk_forward_observation_backtest,
    load_external_history,
    validate_external_history,
)


class ExternalHistoryTests(unittest.TestCase):
    def test_curated_external_history_is_valid_and_separate(self):
        result = validate_external_history(load_external_history())
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["products"], 3)
        self.assertEqual(result["points"], 121)
        self.assertEqual(result["supplemental_evidence"], 4)
        self.assertFalse(result["forecast_training"])
        self.assertFalse(result["market_median_merge"])

    def test_walk_forward_benchmark_compares_naive_and_trend_without_training(self):
        series = [[f"1405-05-{day:02d}", 50_000_000 + (index * 1_000_000)]
                  for index, day in enumerate(range(1, 13))]
        result = walk_forward_observation_backtest(series, min_train=4)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["samples"], 8)
        self.assertEqual(result["method"], "linear_trend")
        self.assertEqual(result["linear_trend"]["mape_pct"], 0.0)
        self.assertIn("not a fixed number of calendar days", result["note"])

    def test_walk_forward_benchmark_requires_holdout_points(self):
        result = walk_forward_observation_backtest(
            [["1405-05-01", 50_000_000], ["1405-05-02", 51_000_000]],
            min_train=2,
        )
        self.assertEqual(result["status"], "insufficient_history")

    def test_duplicate_dates_are_rejected(self):
        data = load_external_history()
        data["products"][0]["series"][1][0] = data["products"][0]["series"][0][0]
        with self.assertRaisesRegex(ValueError, "duplicate_date|dates_not_strictly_increasing"):
            validate_external_history(data)

    def test_wrong_capacity_is_rejected(self):
        data = load_external_history()
        data["products"][0]["capacity"] = "6/128"
        with self.assertRaisesRegex(ValueError, "capacity_mismatch"):
            validate_external_history(data)

    def test_external_data_cannot_be_enabled_for_forecasting(self):
        data = load_external_history()
        data["policy"]["forecast_training"] = True
        with self.assertRaisesRegex(ValueError, "external_series_must_not_train_forecasts"):
            validate_external_history(data)

    def test_supplemental_evidence_is_validated(self):
        data = load_external_history()
        data["supplemental_evidence"][0]["capacity"] = "6/128"
        with self.assertRaisesRegex(ValueError, "supplemental_capacity_mismatch"):
            validate_external_history(data)

    def test_supplemental_evidence_cannot_train_forecasts(self):
        data = load_external_history()
        data["supplemental_evidence"][0]["use_for_forecast"] = True
        with self.assertRaisesRegex(ValueError, "supplemental_evidence_must_not_train_forecasts"):
            validate_external_history(data)

    def test_benchmark_compares_current_quote_without_merging(self):
        data = load_external_history()
        summary = build_benchmark_summary(
            data, {"Xiaomi Redmi Note 14S 8/256": 87_700_000}
        )
        item = summary["products"][0]
        self.assertEqual(item["current_market_price_toman"], 87_700_000)
        self.assertIsNotNone(item["current_vs_source_latest_pct"])
        self.assertFalse(item["currency_adjusted_for_exchange_rate"])
        self.assertFalse(item["forecast_training"])


if __name__ == "__main__":
    unittest.main()
