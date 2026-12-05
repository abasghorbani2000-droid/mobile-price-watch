import unittest
from quality import audit_record, audit_latest_batch

class QualityAuditTests(unittest.TestCase):
    def base(self):
        return {"name":"Test","status":"ok",
          "listings":[{"seller":s,"price":80_000_000+i*1_000_000,"capacity":"8/256"} for i,s in enumerate(("A","B","C"))],
          "unique_sellers":3,"market_median":81_000_000,
          "emalls":{"listings":[],"market_median":None},
          "source_comparison":{"status":"mobile_ir_only"},"forecast_price":81_000_000}
    def test_valid_record_passes(self): self.assertEqual(audit_record(self.base())["status"],"passed")
    def test_wrong_capacity_rejected(self):
        r=self.base(); r["listings"][0]["capacity"]="8/128"
        self.assertIn("listing_capacity_not_verified",audit_record(r)["errors"])
    def test_seller_count_mismatch(self):
        r=self.base(); r["unique_sellers"]=9
        self.assertIn("seller_count_mismatch",audit_record(r)["errors"])
    def test_divergence_cannot_feed_forecast(self):
        r=self.base(); r["source_comparison"]={"status":"divergence"}
        self.assertIn("divergent_sources_used_as_consensus",audit_record(r)["errors"])
    def test_large_move_is_warning(self):
        r=audit_record(self.base(),[{"status":"ok","forecast_price":60_000_000}])
        self.assertEqual(r["status"],"warning")
    def test_missing_model_fails_batch(self):
        r=self.base(); r["quality_audit"]={"status":"passed"}
        self.assertEqual(audit_latest_batch([r],["Test","Other"])["status"],"failed")

if __name__=="__main__": unittest.main()
