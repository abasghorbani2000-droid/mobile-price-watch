import unittest

from external_history import load_external_history
from purchase_advisor import (
    WATCHED_MODEL_NAMES,
    _external_price_reference,
    _format_model_block,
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


if __name__ == "__main__":
    unittest.main()
