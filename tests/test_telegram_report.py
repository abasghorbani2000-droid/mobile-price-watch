import unittest
from datetime import datetime, timedelta, timezone

from telegram_report import build_message, daily_baseline, valid_price


class TelegramReportTests(unittest.TestCase):
    def test_readable_persian_report_keeps_model_name_english(self):
        rows = []
        start = datetime(2026, 11, 1, tzinfo=timezone.utc)
        for day in range(6):
            rows.append({
                "name": "Xiaomi Redmi Note 14S",
                "observed_at_utc": (start + timedelta(days=day)).isoformat(),
                "market_median": 100_000_000,
                "source_comparison": {"status": "mobile_ir_only"},
                "status": "ok",
                "listing_freshness": {"fresh": 4},
            })
        rows.append({
            "name": "Xiaomi Redmi Note 14S",
            "observed_at_utc": (start + timedelta(days=6)).isoformat(),
            "market_median": 95_000_000,
            "source_comparison": {"status": "mobile_ir_only"},
            "status": "ok",
            "listing_freshness": {"fresh": 4},
        })

        message = build_message(rows)

        self.assertIn("Xiaomi Redmi Note 14S", message)
        self.assertIn("۹۵٬۰۰۰٬۰۰۰ تومان", message)
        self.assertIn("🟢 پایین‌تر از سابقه", message)
        self.assertIn("\n\n", message)
        self.assertNotIn("Xiaomi Redmi Note ۱۴S", message)

    def test_missing_history_does_not_invent_direction(self):
        rows = [{
            "name": "Honor X7d 4G",
            "observed_at_utc": "2026-12-01T10:00:00+00:00",
            "market_median": 80_000_000,
            "source_comparison": {"status": "mobile_ir_only"},
            "status": "ok",
            "listing_freshness": {"fresh": 3},
        }]
        message = build_message(rows)
        self.assertIn("⚪ نامشخص", message)
        self.assertIn("داده کافی", message)


    def test_divergent_sources_are_not_used_as_current_or_baseline_price(self):
        start = datetime(2026, 11, 1, tzinfo=timezone.utc)
        rows = []
        for day in range(6):
            rows.append({
                "name": "Xiaomi Redmi Note 14S",
                "observed_at_utc": (start + timedelta(days=day)).isoformat(),
                "market_median": 100_000_000,
                "status": "ok",
                "source_comparison": {"status": "mobile_ir_only"},
                "listing_freshness": {"fresh": 4},
            })
        divergent = {
            "name": "Xiaomi Redmi Note 14S",
            "observed_at_utc": (start + timedelta(days=7)).isoformat(),
            "market_median": 80_000_000,
            "consensus_median": None,
            "status": "ok",
            "source_comparison": {"status": "divergence", "difference_pct": 12.5},
            "listing_freshness": {"fresh": 4},
        }
        rows.append(divergent)

        self.assertIsNone(valid_price(divergent))
        baseline, days = daily_baseline(rows, start + timedelta(days=8))
        self.assertEqual(baseline, 100_000_000)
        self.assertEqual(days, 6)
        message = build_message(rows)
        self.assertIn("اختلاف منابع بیش از ۸٪", message)

    def test_agreement_requires_consensus_median_without_fallback(self):
        agreed = {
            "status": "ok",
            "market_median": 100_000_000,
            "consensus_median": 95_000_000,
            "source_comparison": {"status": "agree"},
        }
        self.assertEqual(valid_price(agreed), 95_000_000)
        agreed["consensus_median"] = None
        self.assertIsNone(valid_price(agreed))

    def test_single_source_price_is_explicitly_labelled(self):
        row = {
            "name": "Honor X7d 4G",
            "observed_at_utc": "2026-12-01T10:00:00+00:00",
            "market_median": 80_000_000,
            "status": "ok",
            "source_comparison": {"status": "mobile_ir_only"},
            "listing_freshness": {"fresh": 3},
        }
        message = build_message([row])
        self.assertIn("۸۰٬۰۰۰٬۰۰۰ تومان", message)
        self.assertIn("قیمت تک‌منبعی", message)

    def test_unavailable_source_does_not_fall_back_to_market_median(self):
        row = {
            "status": "ok",
            "market_median": 80_000_000,
            "source_comparison": {"status": "unavailable"},
        }
        self.assertIsNone(valid_price(row))

    def test_near_price_alternative_requires_fresh_verified_8_256_candidate(self):
        start = datetime(2026, 11, 1, tzinfo=timezone.utc)
        rows = []
        for index, name in enumerate(("Core A", "Core B", "Core C", "Core D")):
            rows.append({
                "name": name,
                "observed_at_utc": (start + timedelta(days=index)).isoformat(),
                "market_median": 88_000_000,
                "source_comparison": {"status": "mobile_ir_only"},
                "status": "ok",
                "listing_freshness": {"fresh": 3},
            })
        rows.extend([
            {
                "name": "Alternative A",
                "observed_at_utc": (start + timedelta(days=5)).isoformat(),
                "market_median": 100_000_000,
                "source_comparison": {"status": "mobile_ir_only"},
                "status": "ok",
                "listing_freshness": {"fresh": 3},
                "alternative_candidate": True,
                "alternative_price_tolerance_pct": 25,
                "alternative_min_ram_gb": 8,
                "alternative_min_storage_gb": 256,
            },
            {
                "name": "Alternative B",
                "observed_at_utc": (start + timedelta(days=5)).isoformat(),
                "market_median": 90_000_000,
                "source_comparison": {"status": "mobile_ir_only"},
                "status": "ok",
                "listing_freshness": {"fresh": 1},
                "alternative_candidate": True,
                "alternative_price_tolerance_pct": 25,
            },
        ])
        message = build_message(rows)
        self.assertIn("Alternative A", message)
        self.assertNotIn("Alternative B", message)
        self.assertIn("حداقل 8 و حافظه حداقل 256", message)


if __name__ == "__main__":
    unittest.main()


    def test_price_above_watchlist_budget_is_not_recommended(self):
        row = {
            "name": "Honor X7d 4G 8/256",
            "observed_at_utc": "2026-12-01T10:00:00+00:00",
            "market_median": 95_000_000,
            "source_comparison": {"status": "mobile_ir_only"},
            "status": "ok",
            "listing_freshness": {"fresh": 3},
            "max_price_toman": 90_000_000,
        }
        message = build_message([row])
        self.assertIn("بالاتر از سقف خرید", message)
        self.assertIn("خارج از محدوده خرید", message)
