import unittest

from datetime import datetime, timezone

from watcher import annotate_listing_freshness, extract_listings, summarize_prices, provider_quote_is_fresh, get_recent_news_context


class ListingExtractionTests(unittest.TestCase):
    def test_only_exact_capacity_per_price_is_accepted(self):
        html = """
        <html><body>
          <h3><a>فروشگاه الزهرا (تهران) صفحه اختصاصی فروشگاه</a></h3>
          <p>۹۱,۴۸۰,۰۰۰ تومان</p>
          <p>رام 8 حافظه 256 گیگ؛ گارانتی 18 ماهه</p>
          <p>۷۶,۹۸۰,۰۰۰ تومان</p>
          <p>رام 6 حافظه 128 گیگ</p>
          <h3><a>موبایل جوان (اصفهان) صفحه اختصاصی فروشگاه</a></h3>
          <p>۸۹,۰۰۰,۰۰۰ تومان</p>
          <p>256/8 GB با ضمانت</p>
          <h3>گوشی های موبایل فروشی توسط کاربران</h3>
          <p>۸۰,۰۰۰,۰۰۰ تومان</p>
          <p>نو، رم 8 حافظه 256</p>
        </body></html>
        """
        rows = extract_listings(html)
        self.assertEqual([(x["seller"], x["price"]) for x in rows], [
            ("فروشگاه الزهرا (تهران)", 91_480_000),
            ("موبایل جوان (اصفهان)", 89_000_000),
        ])

    def test_macro_quote_timestamp_must_be_recent(self):
        now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
        self.assertTrue(provider_quote_is_fresh("2026-12-06T10:00:00+00:00", now))
        self.assertFalse(provider_quote_is_fresh("2026-12-05T00:00:00+00:00", now))
        self.assertFalse(provider_quote_is_fresh(None, now))

    def test_bonbast_unavailable_error_is_visible_in_report_text(self):
        market = {"usd_toman": None, "error": "Bonbast homepage token not found"}
        error = str(market.get("error") or "").strip()
        diagnostic = f" | علت فنی: {error[:180]}" if error else ""
        message = (
            "منبع مستقل Bonbast در این نوبت نرخ تازه و معتبر نداد؛ "
            "نرخ TGJU بدون تأیید مستقل استفاده می‌شود." + diagnostic
        )
        self.assertIn("علت فنی: Bonbast homepage token not found", message)
    def test_recent_successful_news_context_is_reused(self):
        now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
        context = {"status": "ok", "triage_version": 4, "fetched_at_utc": "2026-12-06T11:50:00+00:00", "articles": []}
        result = get_recent_news_context([{"news_context": context}], now)
        self.assertTrue(result["cache_reused"])
        self.assertEqual(result["status"], "ok")

    def test_old_or_failed_news_context_is_not_reused(self):
        now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
        old = {"status": "ok", "triage_version": 3, "fetched_at_utc": "2026-12-06T11:00:00+00:00"}
        failed = {"status": "unavailable", "triage_version": 2, "fetched_at_utc": "2026-12-06T11:59:00+00:00"}
        self.assertIsNone(get_recent_news_context([{"news_context": old}], now))
        old_version = {"status": "ok", "triage_version": 2, "fetched_at_utc": "2026-12-06T11:59:00+00:00"}
        self.assertIsNone(get_recent_news_context([{"news_context": old_version}], now))
        self.assertIsNone(get_recent_news_context([{"news_context": failed}], now))

    def test_recent_gdelt_rate_limit_failure_is_cached_for_five_minutes(self):
        now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
        context = {
            "status": "unavailable", "triage_version": 4,
            "fetched_at_utc": "2026-12-06T11:59:00+00:00",
            "error": "429 Client Error: Too Many Requests",
        }
        result = get_recent_news_context([{"news_context": context}], now)
        self.assertTrue(result["cache_reused"])
        old = {**context, "fetched_at_utc": "2026-12-06T11:54:00+00:00"}
        self.assertIsNone(get_recent_news_context([{"news_context": old}], now))

    def test_recent_explicit_update_is_fresh(self):
        observed = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
        row = annotate_listing_freshness(
            {"evidence": "قیمت ۸۰,۰۰۰,۰۰۰ تومان به روز رسانی : 4 ساعت پیش"},
            observed,
        )
        self.assertEqual(row["freshness_status"], "fresh")
        self.assertEqual(row["age_hours"], 4)

    def test_old_update_is_stale(self):
        observed = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
        row = annotate_listing_freshness(
            {"evidence": "به روز رسانی : 3 روز پیش"},
            observed,
        )
        self.assertEqual(row["freshness_status"], "stale")
        self.assertEqual(row["age_hours"], 72)

    def test_missing_update_timestamp_is_unknown(self):
        observed = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
        row = annotate_listing_freshness({"evidence": "قیمت ۸۰,۰۰۰,۰۰۰ تومان"}, observed)
        self.assertEqual(row["freshness_status"], "unknown")

    def test_stale_and_undated_offers_do_not_enter_market_median(self):
        rows = [
            {"seller": "A", "price": 80_000_000, "freshness_status": "fresh"},
            {"seller": "B", "price": 82_000_000, "freshness_status": "fresh"},
            {"seller": "C", "price": 84_000_000, "freshness_status": "stale"},
            {"seller": "D", "price": 86_000_000, "freshness_status": "unknown"},
        ]
        market, seller_prices, count = summarize_prices(rows)
        self.assertIsNone(market)
        self.assertEqual(seller_prices, [80_000_000, 82_000_000])
        self.assertEqual(count, 2)

    def test_market_price_uses_independent_sellers(self):
        rows = [
            {"seller": "A", "price": 80_000_000},
            {"seller": "A", "price": 82_000_000},
            {"seller": "B", "price": 90_000_000},
            {"seller": "C", "price": 100_000_000},
        ]
        market, seller_prices, count = summarize_prices(rows)
        self.assertEqual(count, 3)
        self.assertEqual(seller_prices, [81_000_000, 90_000_000, 100_000_000])
        self.assertEqual(market, 90_000_000)


if __name__ == "__main__":
    unittest.main()
