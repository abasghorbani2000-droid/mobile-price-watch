import unittest
from datetime import datetime, timedelta, timezone

from public_telegram_sources import parse_public_channel


class PublicTelegramPriceLeadTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
        self.phone = {
            "name": "Xiaomi Redmi Note 14S 8/256",
            "emalls_model_terms": ["xiaomi", "redmi", "note", "14s"],
            "emalls_exclude_terms": ["pro", "5g"],
        }

    def html(self, text, posted=None):
        posted = posted or self.now.isoformat()
        return f"""
        <div class="tgme_widget_message" data-post="b2bring/123">
          <div class="tgme_widget_message_text">{text}</div>
          <a class="tgme_widget_message_date" href="https://t.me/b2bring/123">
            <time datetime="{posted}">date</time>
          </a>
        </div>
        """

    def test_exact_model_capacity_and_single_price_are_kept_as_unverified_lead(self):
        rows = parse_public_channel(
            self.html("Xiaomi Redmi Note 14S 4G رم 8 حافظه 256 قیمت ۸۶,۹۰۰,۰۰۰ تومان"),
            "B2Bring", "b2bring", self.phone, self.now,
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["price"], 86_900_000)
        self.assertEqual(rows[0]["capacity"], "8/256")
        self.assertFalse(rows[0]["eligible_for_market_median"])
        self.assertFalse(rows[0]["eligible_for_buy_alert"])

    def test_wrong_model_or_capacity_is_rejected(self):
        wrong_model = parse_public_channel(
            self.html("Xiaomi Redmi Note 14S Pro 8/256 قیمت ۸۶,۹۰۰,۰۰۰ تومان"),
            "B2Bring", "b2bring", self.phone, self.now,
        )
        wrong_capacity = parse_public_channel(
            self.html("Xiaomi Redmi Note 14S رم 12 حافظه 256 قیمت ۸۶,۹۰۰,۰۰۰ تومان"),
            "B2Bring", "b2bring", self.phone, self.now,
        )
        self.assertEqual(wrong_model, [])
        self.assertEqual(wrong_capacity, [])

    def test_ambiguous_multiple_prices_are_rejected(self):
        rows = parse_public_channel(
            self.html("Xiaomi Redmi Note 14S 8/256 قیمت ۸۶,۹۰۰,۰۰۰ تومان و ۸۷,۹۰۰,۰۰۰ تومان"),
            "B2Bring", "b2bring", self.phone, self.now,
        )
        self.assertEqual(rows, [])

    def test_posts_older_than_48_hours_are_rejected(self):
        old = (self.now - timedelta(hours=49)).isoformat()
        rows = parse_public_channel(
            self.html("Xiaomi Redmi Note 14S 8/256 قیمت ۸۶,۹۰۰,۰۰۰ تومان", old),
            "B2Bring", "b2bring", self.phone, self.now,
        )
        self.assertEqual(rows, [])


if __name__ == "__main__":
    unittest.main()
