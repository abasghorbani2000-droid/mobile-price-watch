import unittest
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from external_history import load_external_history
from purchase_advisor import (
    WATCHED_MODEL_NAMES,
    _external_price_reference,
    _format_model_block,
    collect_short_term_momentum,
)


class ExternalPriceFallbackTests(unittest.TestCase):
    def test_every_watched_model_has_a_verified_external_price_reference(self):
        data = load_external_history()
        for name in WATCHED_MODEL_NAMES:
            with self.subTest(model=name):
                reference = _external_price_reference(name, data)
                self.assertIsNotNone(reference)
                self.assertGreater(reference["price"], 0)
                self.assertTrue(reference["url"].startswith("https://"))
                self.assertTrue(reference["date"])

    def test_historical_fallback_is_labeled_as_not_live_and_uses_persian_digits(self):
        data = load_external_history()
        name = "Xiaomi Redmi Note 17 4G Global 8/256"
        reference = _external_price_reference(name, data)
        block = _format_model_block(
            name, None, reference,
            {"symbol": "⚪", "label": "جهت نامشخص", "confidence": "پایین"},
            {"decision": "wait"},
        )
        joined = "\\n".join(block)
        self.assertIn("آخرین قیمت ثبت‌شده", joined)
        self.assertIn("قیمت تاریخی است، نه نرخ لحظه‌ای", joined)
        self.assertIn("۸۸٬۱۰۰٬۰۰۰", joined)
        self.assertNotIn("88,100,000", joined)
        self.assertIn(reference["url"], joined)

    def test_live_price_block_includes_source_links(self):
        block = _format_model_block(
            "Xiaomi Redmi Note 14S 8/256", 90000000, None,
            {"symbol": "⚪", "label": "جهت نامشخص", "confidence": "پایین"},
            {"decision": "wait"},
            ["https://www.mobile.ir/phones/price.aspx"],
        )
        self.assertIn("لینک منبع قیمت", "\\n".join(block))
        self.assertIn("https://www.mobile.ir/phones/price.aspx", "\\n".join(block))

    
    def test_short_term_momentum_requires_multiple_recent_consistent_samples(self):
        now = datetime.now(ZoneInfo("Asia/Tehran"))
        name = "Xiaomi Redmi Note 14S 8/256"
        history = []
        for index, price in enumerate((80_000_000, 80_600_000, 81_200_000)):
            stamp = now - timedelta(minutes=10 - index * 5)
            history.append({
                "name": name,
                "status": "ok",
                "quality_audit": {"status": "passed"},
                "observed_at_iran": stamp.isoformat(),
                "forecast_price": price,
                "source_comparison": {"status": "mobile_ir_only"},
                "listing_freshness": {"fresh": 3},
                "source_fetch": {"cache_age_seconds": 0},
                "listings": [
                    {"seller": f"seller-{seller}", "freshness_status": "fresh", "age_hours": 0.1}
                    for seller in range(3)
                ],
            })
        alerts = collect_short_term_momentum(history, now)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["direction"], "افزایش سریع")
        self.assertGreaterEqual(alerts[0]["change_pct"], 1.0)
        history[-1]["momentum_alert_sent_at_iran"] = now.isoformat()
        self.assertEqual(collect_short_term_momentum(history, now), [])

    def test_short_term_momentum_ignores_old_seller_updates(self):
        now = datetime.now(ZoneInfo("Asia/Tehran"))
        name = "Xiaomi Redmi Note 14S 8/256"
        history = []
        for index, price in enumerate((80_000_000, 81_000_000, 82_000_000)):
            stamp = now - timedelta(minutes=10 - index * 5)
            history.append({
                "name": name,
                "status": "ok",
                "quality_audit": {"status": "passed"},
                "observed_at_iran": stamp.isoformat(),
                "forecast_price": price,
                "source_comparison": {"status": "mobile_ir_only"},
                "listing_freshness": {"fresh": 3},
                "source_fetch": {"cache_age_seconds": 0},
                "listings": [
                    {"seller": f"seller-{seller}", "freshness_status": "fresh", "age_hours": 1.0}
                    for seller in range(3)
                ],
            })
        self.assertEqual(collect_short_term_momentum(history, now), [])


if __name__ == "__main__":
    unittest.main()
