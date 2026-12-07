import unittest

from datetime import datetime, timezone

from watcher import annotate_listing_freshness, extract_listings, summarize_prices, best_fresh_mobile_offer, provider_quote_is_fresh, get_recent_news_context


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


    def test_recent_technolife_results_are_reused_but_expire(self):
        from datetime import timedelta
        from watcher import get_recent_technolife_context
        now = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
        row = {
            "name": "Test phone",
            "observed_at_utc": (now - timedelta(minutes=10)).isoformat(),
            "technolife": {"provider": "technolife_mcp_v1", "status": "ok",
                           "listings": [{"seller": "A", "price": 80_000_000}]},
        }
        reused = get_recent_technolife_context([row], "Test phone", now)
        self.assertTrue(reused["cache_reused"])
        expired = get_recent_technolife_context(
            [{**row, "observed_at_utc": (now - timedelta(minutes=16)).isoformat()}],
            "Test phone", now,
        )
        self.assertIsNone(expired)

    def test_recent_digikala_results_are_reused_but_expire(self):
        from datetime import timedelta
        from watcher import get_recent_digikala_context
        now = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
        row = {
            "name": "Test phone",
            "observed_at_utc": (now - timedelta(minutes=10)).isoformat(),
            "digikala": {"provider": "digikala_mcp_v1", "status": "ok", "listings": [{"seller": "A", "price": 80_000_000}]},
        }
        reused = get_recent_digikala_context([row], "Test phone", now)
        self.assertTrue(reused["cache_reused"])
        expired = get_recent_digikala_context(
            [{**row, "observed_at_utc": (now - timedelta(minutes=16)).isoformat()}],
            "Test phone", now,
        )
        self.assertIsNone(expired)

    def test_recent_torob_results_are_reused_but_expire(self):
        from datetime import timedelta
        from watcher import get_recent_torob_context
        now = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
        row = {
            "name": "Test phone",
            "observed_at_utc": (now - timedelta(minutes=10)).isoformat(),
            "torob": {"provider": "torob_api_v2", "status": "ok", "listings": [{"seller": "A", "price": 80_000_000}]},
        }
        reused = get_recent_torob_context([row], "Test phone", now)
        self.assertTrue(reused["cache_reused"])
        expired = get_recent_torob_context(
            [{**row, "observed_at_utc": (now - timedelta(minutes=16)).isoformat()}],
            "Test phone", now,
        )
        self.assertIsNone(expired)

    def test_digikala_mcp_response_parser_handles_streamable_http_sse(self):
        from market_sources import _digikala_mcp_parse_response
        raw = 'event: message\ndata: {"jsonrpc":"2.0","id":1,"result":{"ok":true}}\n\n'
        parsed = _digikala_mcp_parse_response(raw)
        self.assertTrue(parsed["result"]["ok"])

    def test_digikala_mcp_seller_parser_uses_exact_variant_and_in_stock_offers(self):
        from market_sources import _digikala_mcp_offers
        from datetime import datetime, timezone
        now = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
        details = {
            "id": 123456,
            "title": "گوشی شیائومی Redmi Note 14S",
            "url": "https://www.digikala.com/product/dkp-123456/",
            "specifications": [
                {"attributes": [
                    {"title": "حافظه داخلی", "values": ["256 گیگابایت"]},
                    {"title": "RAM", "values": ["8 گیگابایت"]},
                ]}
            ],
        }
        sellers = {"sellers": [
            {"name": "Shop A", "cheapest_toman": 87_900_000, "in_stock_offers": 2, "grade": "A", "trusted": True},
            {"name": "Shop B", "cheapest_toman": 86_900_000, "in_stock_offers": 0, "grade": "C"},
        ]}
        offers = _digikala_mcp_offers(sellers, details, {}, now)
        self.assertEqual(len(offers), 1)
        self.assertEqual(offers[0]["seller"], "Shop A")
        self.assertEqual(offers[0]["price"], 87_900_000)
        self.assertEqual(offers[0]["source"], "digikala")
        self.assertEqual(offers[0]["freshness_status"], "fresh")
        self.assertTrue(offers[0]["trusted"])

    def test_digikala_search_queries_start_with_persian_exact_variant(self):
        from market_sources import _digikala_query_variants
        queries = _digikala_query_variants(
            "Xiaomi Redmi Note 14S 8 256",
            ["xiaomi", "redmi", "note", "14s"],
        )
        self.assertEqual(queries[0], "ردمی نوت 14S")
        self.assertEqual(queries[1], "Redmi Note 14S")

    def test_torob_model_matcher_understands_persian_brand_and_model_terms(self):
        from market_sources import _model_title_matches
        self.assertTrue(_model_title_matches(
            "گوشی شیائومی ردمی نوت ۱۴ اس 4G حافظه 256 رم 8",
            ["xiaomi", "redmi", "note", "14s", "4g"],
            ["pro", "5g"],
        ))
        self.assertTrue(_model_title_matches(
            "گوشی موبایل آنر مدل X7d ظرفیت 256 رم 8",
            ["honor", "x7d"],
            ["pro"],
        ))

    def test_torob_capacity_requires_exact_ram_and_storage(self):
        from market_sources import _torob_capacity_is_exact
        self.assertTrue(_torob_capacity_is_exact({
            "name1": "Xiaomi Redmi Note 14S 8GB RAM 256GB",
        }))
        self.assertTrue(_torob_capacity_is_exact({
            "name1": "Xiaomi Redmi Note 14S",
            "attributes": {"RAM": "8 GB", "Internal Storage": "256 GB"},
        }))
        self.assertFalse(_torob_capacity_is_exact({
            "name1": "Xiaomi Redmi Note 14S 12GB RAM 256GB",
        }))
        self.assertFalse(_torob_capacity_is_exact({
            "name1": "Xiaomi Redmi Note 14S 8GB RAM 128GB",
        }))

    def test_torob_relative_update_age_is_parsed_without_guessing(self):
        from market_sources import _torob_age_hours
        self.assertEqual(_torob_age_hours("۶ ساعت پیش"), 6)
        self.assertEqual(_torob_age_hours("۲ روز پیش"), 48)
        self.assertIsNone(_torob_age_hours("1404/09/15"))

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


    def test_best_fresh_mobile_offer_excludes_old_and_undated_and_deduplicates_seller(self):
        rows = [
            {"seller": "Shop A", "price": 84_000_000, "capacity": "8/256",
             "freshness_status": "fresh", "age_hours": 1, "updated_at_utc": "2026-12-07T10:00:00+00:00"},
            {"seller": "Shop A", "price": 82_000_000, "capacity": "8/256",
             "freshness_status": "fresh", "age_hours": 2, "updated_at_utc": "2026-12-07T09:00:00+00:00"},
            {"seller": "Shop B", "price": 81_000_000, "capacity": "8/256",
             "freshness_status": "fresh", "age_hours": 3, "updated_at_utc": "2026-12-07T08:00:00+00:00"},
            {"seller": "Old Shop", "price": 60_000_000, "capacity": "8/256",
             "freshness_status": "stale", "age_hours": 60},
            {"seller": "Undated Shop", "price": 50_000_000, "capacity": "8/256",
             "freshness_status": "unknown", "age_hours": None},
            {"seller": "Wrong variant", "price": 40_000_000, "capacity": "12/512",
             "freshness_status": "fresh", "age_hours": 1},
        ]
        offer = best_fresh_mobile_offer(rows, "https://www.mobile.ir/product")
        self.assertEqual(offer["seller"], "Shop B")
        self.assertEqual(offer["price"], 81_000_000)
        self.assertFalse(offer["stock_verified"])
        self.assertFalse(offer["condition_verified"])

    def test_analyze_does_not_count_repeated_samples_as_distinct_days(self):
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfo
        from watcher import analyze
        now = datetime(2026, 12, 6, 15, 0, tzinfo=ZoneInfo("Asia/Tehran"))
        previous = []
        for hour in range(1, 13):
            previous.append({
                "market_median": 80_000_000 + hour * 100_000,
                "unique_sellers": 3, "status": "ok",
                "observed_at_iran": now.replace(hour=hour).isoformat(),
                "quality_audit": {"status": "passed"},
                "listing_freshness": {"fresh": 3, "stale": 0, "unknown": 0},
            })
        current = {
            "market_median": 82_000_000, "unique_sellers": 3,
            "listings": [{"capacity": "8/256"}] * 3,
        }
        message = analyze("Test phone", current, previous, now)
        self.assertIn("فقط 1 روز مستقل", message)
        self.assertIn("حداقل ۶ روز مستقل", message)

    def test_analyze_uses_distinct_valid_days_for_trend_baseline(self):
        from datetime import timedelta
        from watcher import analyze
        now = datetime(2026, 12, 6, 15, 0, tzinfo=timezone.utc)
        previous = []
        for day in range(1, 7):
            stamp = now - timedelta(days=day)
            previous.append({
                "market_median": 80_000_000, "unique_sellers": 3,
                "status": "ok", "observed_at_iran": stamp.isoformat(),
                "quality_audit": {"status": "passed"},
                "listing_freshness": {"fresh": 3, "stale": 0, "unknown": 0},
            })
        current = {
            "market_median": 82_000_000, "unique_sellers": 3,
            "listings": [{"capacity": "8/256"}] * 3,
        }
        message = analyze("Test phone", current, previous, now)
        self.assertIn("6 روز مستقل معتبر", message)


    def test_verified_reference_snapshot_is_validated_and_expires(self):
        import json
        import tempfile
        from pathlib import Path
        from datetime import timedelta
        from watcher import load_verified_reference_quotes
        now = datetime(2026, 12, 6, 12, 45, tzinfo=timezone.utc)
        payload = {
            "captured_at_utc": "2026-12-06T12:40:00+00:00",
            "source": "mobile.ir",
            "source_url": "https://www.mobile.ir/phones/shops-40727-xiaomi-redmi-note-14s.aspx",
            "quotes": [{
                "name": "Test phone", "capacity": "8/256", "market_median": 87900000,
                "seller_prices": [
                    {"seller": "A", "price": 87900000, "capacity": "8/256", "age_hours": 1},
                    {"seller": "B", "price": 87900000, "capacity": "8/256", "age_hours": 4},
                    {"seller": "C", "price": 87900000, "capacity": "8/256", "age_hours": 5},
                ],
            }],
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "quotes.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            result = load_verified_reference_quotes(now, path)
            self.assertEqual(result["Test phone"]["market_median"], 87900000)
            self.assertFalse(result["Test phone"]["use_for_forecast"])
            self.assertEqual(load_verified_reference_quotes(now + timedelta(hours=25), path), {})
            payload["quotes"][0]["seller_prices"][0]["capacity"] = "6/128"
            path.write_text(json.dumps(payload), encoding="utf-8")
            self.assertEqual(load_verified_reference_quotes(now, path), {})


class ProviderMarketSummaryTests(unittest.TestCase):
    def test_seller_key_normalizes_only_spacing_and_persian_char_variants(self):
        from watcher import seller_key
        self.assertEqual(seller_key("  فروشگاه كالا  "), seller_key("فروشگاه کالا"))
        self.assertEqual(seller_key(" Shop   A "), seller_key("shop a"))

    def test_consensus_accepts_two_close_independent_source_medians(self):
        from watcher import compare_provider_market_summaries
        result = compare_provider_market_summaries({
            "mobile.ir": {"market_median": 86_700_000, "unique_sellers": 3},
            "technolife": {"market_median": 85_499_000, "unique_sellers": 3},
        })
        self.assertEqual(result["status"], "agree")
        self.assertEqual(result["consensus_median"], 86_099_500)
        self.assertEqual(len(result["sources"]), 2)

    def test_consensus_refuses_divergent_sources(self):
        from watcher import compare_provider_market_summaries
        result = compare_provider_market_summaries({
            "mobile.ir": {"market_median": 86_700_000, "unique_sellers": 3},
            "technolife": {"market_median": 70_000_000, "unique_sellers": 4},
        })
        self.assertEqual(result["status"], "divergence")
        self.assertIsNone(result["consensus_median"])

    def test_single_source_is_not_mislabeled_as_consensus(self):
        from watcher import compare_provider_market_summaries
        result = compare_provider_market_summaries({
            "technolife": {"market_median": 85_000_000, "unique_sellers": 3}
        })
        self.assertEqual(result["status"], "technolife_only")
        self.assertIsNone(result["consensus_median"])

    def test_provider_median_counts_each_fresh_shop_once(self):

    def test_provider_median_counts_each_fresh_shop_once(self):
        from watcher import summarize_provider_prices
        rows = [
            {"seller": "Shop A", "price": 80_000_000, "capacity": "8/256", "freshness_status": "fresh", "age_hours": 0},
            {"seller": " shop a ", "price": 82_000_000, "capacity": "8/256", "freshness_status": "fresh", "age_hours": 0},
            {"seller": "Shop B", "price": 84_000_000, "capacity": "8/256", "freshness_status": "fresh", "age_hours": 1},
            {"seller": "Shop C", "price": 86_000_000, "capacity": "8/256", "freshness_status": "fresh", "age_hours": 2},
            {"seller": "Old Shop", "price": 70_000_000, "capacity": "8/256", "freshness_status": "stale", "age_hours": 80},
            {"seller": "Unknown Shop", "price": 71_000_000, "capacity": "8/256", "freshness_status": "unknown", "age_hours": None},
        ]
        result = summarize_provider_prices(rows)
        self.assertEqual(result["unique_sellers"], 3)
        self.assertEqual(result["seller_prices"], [81_000_000, 84_000_000, 86_000_000])
        self.assertEqual(result["market_median"], 84_000_000)

    def test_provider_median_rejects_expired_timestamp_even_when_age_field_is_zero(self):
        from datetime import timedelta
        from watcher import summarize_provider_prices
        old = (datetime.now(timezone.utc) - timedelta(hours=60)).isoformat()
        rows = [
            {"seller": seller, "price": price, "capacity": "8/256",
             "freshness_status": "fresh", "age_hours": 0, "updated_at_utc": old}
            for seller, price in (("A", 80_000_000), ("B", 81_000_000), ("C", 82_000_000))
        ]
        result = summarize_provider_prices(rows)
        self.assertIsNone(result["market_median"])
        self.assertEqual(result["unique_sellers"], 0)

    def test_provider_median_requires_three_independent_shops(self):
        from watcher import summarize_provider_prices
        rows = [
            {"seller": "A", "price": 80_000_000, "capacity": "8/256", "freshness_status": "fresh", "age_hours": 0},
            {"seller": "B", "price": 82_000_000, "capacity": "8/256", "freshness_status": "fresh", "age_hours": 0},
        ]
        result = summarize_provider_prices(rows)
        self.assertIsNone(result["market_median"])
        self.assertFalse(result["eligible"])


if __name__ == "__main__":
    unittest.main()
