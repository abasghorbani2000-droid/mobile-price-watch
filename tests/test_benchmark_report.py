import unittest

from benchmark_report import build_report, latest_market_prices
from external_history import load_external_history


class BenchmarkReportTests(unittest.TestCase):
    def test_latest_market_price_uses_quality_checked_comparable_quote(self):
        history = [
            {"name": "A", "status": "ok", "quality_audit": {"status": "passed"},
             "forecast_price": 80_000_000, "observed_at_utc": "2026-12-01T10:00:00Z"},
            {"name": "A", "status": "ok", "quality_audit": {"status": "failed"},
             "forecast_price": 70_000_000, "observed_at_utc": "2026-12-02T10:00:00Z"},
            {"name": "A", "status": "ok", "quality_audit": {"status": "passed"},
             "forecast_price": 82_000_000, "observed_at_utc": "2026-12-03T10:00:00Z"},
        ]
        self.assertEqual(latest_market_prices(history), {"A": 82_000_000})

    def test_report_keeps_supplemental_snapshots_separate(self):
        report = build_report([], load_external_history())
        self.assertEqual(len(report["supplemental_snapshots_not_a_time_series"]), 4)
        self.assertEqual(
            report["exchange_rate_adjustment"],
            "not_available_no_verified_historical_fx_series",
        )
        self.assertEqual(report["status"], "benchmark_only")


if __name__ == "__main__":
    unittest.main()
