import unittest

from external_history import load_external_history, validate_external_history


class ExternalHistoryTests(unittest.TestCase):
    def test_curated_external_history_is_valid_and_separate(self):
        result = validate_external_history(load_external_history())
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["products"], 2)
        self.assertEqual(result["points"], 80)
        self.assertFalse(result["forecast_training"])
        self.assertFalse(result["market_median_merge"])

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


if __name__ == "__main__":
    unittest.main()
