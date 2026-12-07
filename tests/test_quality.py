import unittest
from quality import audit_record, audit_latest_batch


class QualityAuditTests(unittest.TestCase):
    def base(self):
        return {
            "name": "Test",
            "status": "ok",
            "listings": [
                {"seller": seller, "price": 80_000_000 + i * 1_000_000, "capacity": "8/256"}
                for i, seller in enumerate(("A", "B", "C"))
            ],
            "unique_sellers": 3,
            "market_median": 81_000_000,
            "emalls": {"listings": [], "market_median": None},
            "source_comparison": {"status": "mobile_ir_only"},
            "forecast_price": 81_000_000,
        }

    def test_valid_record_passes(self):
        self.assertEqual(audit_record(self.base())["status"], "passed")

    def test_wrong_capacity_rejected(self):
        record = self.base()
        record["listings"][0]["capacity"] = "8/128"
        self.assertIn("listing_capacity_not_verified", audit_record(record)["errors"])

    def test_seller_count_mismatch(self):
        record = self.base()
        record["unique_sellers"] = 9
        self.assertIn("seller_count_mismatch", audit_record(record)["errors"])

    def test_stale_and_undated_offers_do_not_count_as_sellers(self):
        record = self.base()
        record["listings"][0]["freshness_status"] = "stale"
        record["listings"][1]["freshness_status"] = "unknown"
        record["unique_sellers"] = 1
        record["market_median"] = None
        record["forecast_price"] = None
        result = audit_record(record)
        self.assertNotIn("seller_count_mismatch", result["errors"])
        self.assertIn("stale_mobile_listings_excluded", result["warnings"])
        self.assertIn("undated_mobile_listings_excluded", result["warnings"])

    def test_divergence_cannot_feed_forecast(self):
        record = self.base()
        record["source_comparison"] = {"status": "divergence"}
        self.assertIn("divergent_sources_used_as_consensus", audit_record(record)["errors"])

    def test_large_move_is_warning(self):
        result = audit_record(self.base(), [{"status": "ok", "forecast_price": 60_000_000}])
        self.assertEqual(result["status"], "warning")

    def test_missing_model_fails_batch(self):
        record = self.base()
        record["quality_audit"] = {"status": "passed"}
        self.assertEqual(audit_latest_batch([record], ["Test", "Other"])["status"], "failed")

    def test_rejected_latest_record_fails_batch(self):
        record = self.base()
        record["quality_audit"] = {"status": "rejected"}
        result = audit_latest_batch([record], ["Test"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["failed_models"], {"Test": "rejected"})


    def test_consensus_requires_two_provider_medians(self):
        record = self.base()
        record["source_comparison"] = {"status": "agree", "sources": {"mobile.ir": 81_000_000}}
        record["provider_market_summaries"] = {
            "mobile.ir": {"market_median": 81_000_000, "unique_sellers": 3}
        }
        self.assertIn("consensus_without_two_independent_sources", audit_record(record)["errors"])

    def test_provider_median_requires_three_sellers(self):
        record = self.base()
        record["provider_market_summaries"] = {
            "technolife": {"market_median": 80_000_000, "unique_sellers": 2}
        }
        self.assertIn("provider_median_without_minimum_sellers:technolife", audit_record(record)["errors"])


    def test_warning_level_audit_is_accepted_but_visible(self):
        record = self.base()
        record["quality_audit"] = {"status": "warning"}
        result = audit_latest_batch([record], ["Test"])
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["warning_models"], ["Test"])


if __name__ == "__main__":
    unittest.main()
