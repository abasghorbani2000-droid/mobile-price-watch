import unittest

from benchmark_report import build_report, build_international_relationships, latest_market_prices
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


    def test_report_exposes_cross_market_coverage_without_promoting_single_store_data(self):
        external = {
            "dataset_type": "external_historical_benchmarks",
            "policy": {"forecast_training": False, "market_median_merge": False},
            "sources": [{"source_id": "tindex", "marketplace": "TIndex"}],
            "products": [{
                "watchlist_name": "A",
                "capacity": "8/256",
                "source_id": "tindex",
                "marketplace": "TIndex",
                "source_url": "https://example.test/a",
                "series": [["1405-09-08", 87_000_000], ["1405-09-09", 88_000_000]],
                "source_reported_latest_date_jalali": "1405-09-09",
                "source_reported_latest_price_toman": 88_000_000,
                "source_reported_min_toman": 87_000_000,
                "source_reported_max_toman": 88_000_000,
            }],
            "supplemental_evidence": [],
        }
        international = {
            "products": [{
                "watchlist_name": "A",
                "capacity": "8/256",
                "source_id": "global_source",
                "series": [{"date": "2026-11-29", "price_usd": 300}],
            }],
            "iran_usd_toman_series": [
                {"date": "2026-11-29", "price_toman": 290_000},
            ],
        }
        report = build_report([], external, international)
        self.assertEqual(
            report["exchange_rate_adjustment"],
            "same_day_historical_usd_toman_fx_used_for_single_marketplace_benchmark",
        )
        item = report["international_price_relationships"][0]
        self.assertEqual(item["iran_single_marketplace_points"], 1)
        self.assertEqual(item["international_points"], 1)
        self.assertEqual(item["international_benchmark_relationship_status"], "insufficient_history")
        self.assertFalse(item["international_benchmark_validated_for_decision"])
        self.assertEqual(item["international_benchmark_decision_note"].startswith("Single-marketplace"), True)


    def test_latest_divergence_does_not_fall_back_to_an_older_quote(self):
        history = [
            {"name": "A", "status": "ok", "quality_audit": {"status": "passed"},
             "market_median": 80_000_000, "source_comparison": {"status": "mobile_ir_only"},
             "observed_at_utc": "2026-12-01T10:00:00Z"},
            {"name": "A", "status": "ok", "quality_audit": {"status": "warning"},
             "market_median": 60_000_000, "forecast_price": 60_000_000,
             "source_comparison": {"status": "divergence"},
             "observed_at_utc": "2026-12-02T10:00:00Z"},
        ]
        self.assertEqual(latest_market_prices(history), {})

if __name__ == "__main__":
    unittest.main()
