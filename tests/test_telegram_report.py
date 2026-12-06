import unittest
from datetime import datetime, timedelta, timezone

from telegram_report import build_message


class TelegramReportTests(unittest.TestCase):
    def test_readable_persian_report_keeps_model_name_english(self):
        rows = []
        start = datetime(2026, 11, 1, tzinfo=timezone.utc)
        for day in range(6):
            rows.append({
                "name": "Xiaomi Redmi Note 14S",
                "observed_at_utc": (start + timedelta(days=day)).isoformat(),
                "market_median": 100_000_000,
                "status": "ok",
                "listing_freshness": {"fresh": 4},
            })
        rows.append({
            "name": "Xiaomi Redmi Note 14S",
            "observed_at_utc": (start + timedelta(days=6)).isoformat(),
            "market_median": 95_000_000,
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
            "status": "ok",
            "listing_freshness": {"fresh": 3},
        }]
        message = build_message(rows)
        self.assertIn("⚪ نامشخص", message)
        self.assertIn("داده کافی", message)


if __name__ == "__main__":
    unittest.main()
