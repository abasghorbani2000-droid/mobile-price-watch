import unittest
from io import BytesIO
from unittest.mock import Mock, patch
from datetime import date, timedelta

from purchase_advisor import evaluate_purchase, extended_forecasts, _format_deal_candidates, directional_outlook_for_model


class PurchaseAdvisorTests(unittest.TestCase):
    def make_history(self, days=65, start_price=100_000_000, end_price=100_000_000):
        start = date(2026, 8, 1)
        rows = []
        for i in range(days):
            price = round(start_price + (end_price - start_price) * i / max(1, days - 1))
            day = start + timedelta(days=i)
            rows.append({
                "name": "Test phone",
                "observed_at_iran": day.isoformat() + "T12:00:00+03:30",
                "market_median": price,
                "forecast_price": price,
                "status": "ok",
                "unique_sellers": 4,
                "listing_freshness": {"fresh": 4, "stale": 0, "unknown": 0},
                "source_comparison": {"status": "mobile_ir_only"},
                "quality_audit": {"status": "passed"},
            })
        return rows

    def test_report_formats_lowest_fresh_seller_offer_separately_from_market_median(self):
        from purchase_advisor import _format_model_block
        lines = _format_model_block(
            "Test phone", 90_000_000, None,
            {"symbol": "🟢⬇️", "label": "احتمال کاهش", "confidence": "متوسط"},
            {"decision": "wait"},
            ["https://www.mobile.ir/product"],
            {"seller": "Shop B", "price": 81_000_000, "age_hours": 3,
             "seller_url": "https://www.mobile.ir/shops/shop-b",
             "source_url": "https://www.mobile.ir/product"},
        )
        joined = "\n".join(lines)
        self.assertIn("میانه فروشندگان", joined)
        self.assertIn("کمترین پیشنهاد تازه", joined)
        self.assertIn("۸۱٬۰۰۰٬۰۰۰", joined)
        self.assertIn("Shop B", joined)
        self.assertIn("موجودی و نو بودن کالا", joined)

    def test_report_explains_multi_source_consensus_and_seller_counts(self):
        from purchase_advisor import _format_model_block
        lines = _format_model_block(
            "Test phone", 86_000_000, None,
            {"symbol": "⚪", "label": "نامشخص", "confidence": "پایین"},
            {"decision": "wait"}, ["https://mobile.ir/product"],
            None,
            {"status": "agree", "sources": {"mobile.ir": 86_700_000, "technolife": 85_300_000}},
            {"mobile.ir": {"unique_sellers": 3}, "technolife": {"unique_sellers": 4}},
        )
        joined = "\n".join(lines)
        self.assertIn("قیمت مرجع توافقی منابع مستقل", joined)
        self.assertIn("Mobile.ir: 3 فروشنده", joined)
        self.assertIn("تکنولایف: 4 فروشنده", joined)

    def test_report_flags_divergent_market_sources(self):
        from purchase_advisor import _format_model_block
        lines = _format_model_block(
            "Test phone", None, {"price": 80_000_000, "source": "History", "date": "2026-12-01", "url": "https://example.com"},
            {"symbol": "⚪", "label": "نامشخص", "confidence": "پایین"},
            {"decision": "wait"}, ["https://mobile.ir/product"], None,
            {"status": "divergence", "difference_pct": 12.5, "sources": {"mobile.ir": 90_000_000, "technolife": 80_000_000}},
            {},
        )
        joined = "\n".join(lines)
        self.assertIn("منابع مستقل با هم اختلاف دارند", joined)
        self.assertIn("۱۲٫۵٪", joined)



    def test_report_keeps_historical_marketplace_link_when_live_price_exists(self):
        from purchase_advisor import _format_model_block
        uciran_url = "https://uciran.ir/en/devices/%DA%AF%D9%88%D8%B4%DB%8C-%D9%85%D9%88%D8%A8%D8%A7%DB%8C%D9%84-redmi-note-17-4g-%D8%AF%D9%88-%D8%B3%DB%8C%D9%85-%DA%A9%D8%A7%D8%B1%D8%AA-%D8%B8%D8%B1%D9%81%DB%8C%D8%AA-256-%DA%AF%DB%8C%DA%AF%D8%A7%D8%A8%D8%A7%DB%8C%D8%AA-%D9%88-%D8%B1%D9%85-8-%DA%AF%DB%8C%DA%AF%D8%A7%D8%A8%D8%A7%DB%8C%D8%AA/"
        lines = _format_model_block(
            "Xiaomi Redmi Note 17 4G Global 8/256", 90_000_000,
            {"price": 88_100_000, "source": "Digikala", "date": "2026-12-02",
             "url": uciran_url, "kind": "single_snapshot"},
            {"symbol": "⚪", "label": "جهت نامشخص", "confidence": "پایین"},
            {"decision": "wait"}, ["https://www.mobile.ir/product"],
        )
        joined = "\n".join(lines)
        self.assertIn("سابقه مستقل Digikala", joined)
        self.assertIn("۸۸٬۱۰۰٬۰۰۰", joined)
        self.assertIn(uciran_url, joined)
        self.assertIn("مشاهده سابقه منبع", joined)

    def test_report_shows_more_than_one_fresh_seller_offer(self):
        from purchase_advisor import _format_model_block
        lines = _format_model_block(
            "Test phone 8/256", 90_000_000, None,
            {"symbol": "⚪", "label": "نامشخص", "confidence": "پایین"},
            {"decision": "wait"}, ["https://example.com/product"],
            {"seller": "Shop A", "price": 80_000_000, "age_hours": 1,
             "seller_url": "https://example.com/a",
             "other_offers": [
                 {"seller": "Shop B", "price": 81_000_000, "seller_url": "https://example.com/b"},
                 {"seller": "Shop C", "price": 82_000_000, "seller_url": "https://example.com/c"},
             ]},
        )
        joined = "\n".join(lines)
        self.assertIn("کمترین پیشنهاد تازه", joined)
        self.assertIn("سایر پیشنهادهای تازه", joined)
        self.assertIn("Shop B", joined)
        self.assertIn("Shop C", joined)

    def test_report_filters_expired_runner_up_offers(self):
        from purchase_advisor import _format_model_block
        lines = _format_model_block(
            "Test phone", 90_000_000, None,
            {"symbol": "⚪", "label": "نامشخص", "confidence": "پایین"},
            {"decision": "wait"}, ["https://example.com/product"],
            {"seller": "Shop A", "price": 80_000_000, "age_hours": 1,
             "seller_url": "https://example.com/a",
             "other_offers": [
                 {"seller": "Shop B", "price": 81_000_000, "age_hours": 47,
                  "updated_at_utc": "2026-12-07T10:00:00+00:00",
                  "seller_url": "https://example.com/b"},
             ]},
        )
        self.assertIn("Shop B", "\n".join(lines))

    def test_directional_outlook_uses_recent_historical_and_news_context(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from purchase_advisor import directional_outlook_for_model
        historical = {
            "status": "benchmark_only", "observations": 40,
            "to_date": "1405-09-11", "change_pct": 9.8,
        }
        news = {"status": "heuristic_context", "direction": "upward_pressure"}
        result = directional_outlook_for_model(
            [], historical, news,
            datetime(2026, 12, 6, 16, 0, tzinfo=ZoneInfo("Asia/Tehran")),
        )
        self.assertEqual(result["direction"], "up")
        self.assertIn("افزایش", result["label"])

    def test_conflicting_recent_historical_and_news_signals_are_not_forced(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from purchase_advisor import directional_outlook_for_model
        historical = {
            "status": "benchmark_only", "observations": 40,
            "to_date": "1405-09-11", "change_pct": -12.7,
        }
        news = {"status": "heuristic_context", "direction": "upward_pressure"}
        result = directional_outlook_for_model(
            [], historical, news,
            datetime(2026, 12, 6, 16, 0, tzinfo=ZoneInfo("Asia/Tehran")),
        )
        self.assertEqual(result["direction"], "mixed")

    def test_stale_historical_series_and_news_alone_do_not_make_a_forecast(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from purchase_advisor import directional_outlook_for_model
        historical = {
            "status": "benchmark_only", "observations": 41,
            "to_date": "1405-08-20", "change_pct": 9.0,
        }
        news = {"status": "heuristic_context", "direction": "upward_pressure"}
        result = directional_outlook_for_model(
            [], historical, news,
            datetime(2026, 12, 6, 16, 0, tzinfo=ZoneInfo("Asia/Tehran")),
        )
        self.assertEqual(result["direction"], "unknown")

    def test_price_chart_uses_verified_daily_medians_and_skips_rejected_rows(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from purchase_advisor import build_price_trend_chart
        tz = ZoneInfo("Asia/Tehran")
        rows = [
            {"name": "Test phone", "status": "ok",
             "observed_at_iran": datetime(2026, 12, 1, 10, tzinfo=tz).isoformat(),
             "market_median": 90_000_000, "quality_audit": {"status": "passed"}, "listing_freshness": {"fresh": 4}},
            {"name": "Test phone", "status": "ok",
             "observed_at_iran": datetime(2026, 12, 1, 15, tzinfo=tz).isoformat(),
             "market_median": 92_000_000, "quality_audit": {"status": "passed"}, "listing_freshness": {"fresh": 4}},
            {"name": "Test phone", "status": "ok",
             "observed_at_iran": datetime(2026, 12, 2, 10, tzinfo=tz).isoformat(),
             "market_median": 88_000_000, "quality_audit": {"status": "passed"}, "listing_freshness": {"fresh": 4}},
            {"name": "Test phone", "status": "ok",
             "observed_at_iran": datetime(2026, 12, 3, 10, tzinfo=tz).isoformat(),
             "market_median": 50_000_000, "quality_audit": {"status": "rejected"}},
        ]
        chart = build_price_trend_chart(rows, "Test phone")
        self.assertIsNotNone(chart)
        self.assertEqual(chart.read(8), bytes([137, 80, 78, 71, 13, 10, 26, 10]))

    def test_price_chart_is_absent_without_verified_price_history(self):
        from purchase_advisor import build_price_trend_chart
        self.assertIsNone(build_price_trend_chart([], "Test phone"))

    def test_empty_hot_prices_section_is_omitted(self):
        self.assertEqual(_format_deal_candidates([]), [])

    def test_deal_message_uses_compact_clickable_purchase_link(self):
        lines = _format_deal_candidates([{
            "name": "Honor X7d 4G", "price": 80_000_000,
            "discount_pct": 8.5, "seller": "Shop & Store",
            "source_url": "https://shop.example/buy?a=1&b=2",
        }])
        message = "\\n".join(lines)
        self.assertIn('<a href="https://shop.example/buy?a=1&amp;b=2">لینک خرید</a>', message)
        self.assertNotIn("https://shop.example/buy?a=1&b=2", message)
        self.assertNotIn("Shop & Store", message)

    def test_extended_forecasts_require_exact_horizon_backtests(self):
        result = extended_forecasts(self.make_history(65))
        self.assertEqual(result["forecasts"]["7"]["status"], "ok")
        self.assertEqual(result["forecasts"]["14"]["status"], "ok")
        self.assertEqual(result["forecasts"]["21"]["status"], "ok")
        self.assertGreaterEqual(result["forecasts"]["21"]["backtest_samples"], 5)

    def test_short_history_does_not_create_purchase_signal(self):
        result = evaluate_purchase(self.make_history(9))
        self.assertEqual(result["decision"], "insufficient_data")

    def test_flat_price_does_not_trigger_buy_alert(self):
        result = evaluate_purchase(self.make_history(45))
        self.assertEqual(result["decision"], "wait")

    def test_falling_prices_do_not_trigger_buy_alert(self):
        rows = self.make_history(65, 110_000_000, 90_000_000)
        result = evaluate_purchase(rows)
        self.assertNotEqual(result["decision"], "buy_now")
        self.assertIn(result["decision"], {"wait", "insufficient_data"})

    def test_purchase_advice_contains_comparison(self):
        result = evaluate_purchase(self.make_history(45))
        self.assertIn("current_price", result)
        self.assertIn("reference_median_14d", result)

    def test_valid_discount_with_stable_outlook_can_trigger_buy(self):
        rows = self.make_history(65)
        rows[-1]["market_median"] = 97_000_000
        rows[-1]["forecast_price"] = 97_000_000
        result = evaluate_purchase(rows)
        self.assertEqual(result["decision"], "buy_now")
        self.assertGreaterEqual(result["discount_vs_14d_median_pct"], 1.5)


    def test_detects_offer_five_percent_below_three_other_sellers(self):
        from purchase_advisor import find_deal_candidates
        record = {
            "name": "Honor X7d 4G 8/256", "status": "ok",
            "quality_audit": {"status": "passed"},
            "url": "https://mobile.ir/product",
            "listings": [
                {"seller": "Cheap Shop", "price": 80_000_000, "capacity": "8/256", "freshness_status": "fresh", "availability_status": "in_stock", "condition_status": "new", "offer_url": "https://shop.example/cheap-phone", "evidence": "8/256 sealed"},
                {"seller": "A", "price": 90_000_000, "capacity": "8/256", "freshness_status": "fresh", "availability_status": "in_stock", "condition_status": "new", "offer_url": "https://shop.example/offer", "evidence": "8/256"},
                {"seller": "B", "price": 91_000_000, "capacity": "8/256", "freshness_status": "fresh", "availability_status": "in_stock", "condition_status": "new", "offer_url": "https://shop.example/offer", "evidence": "8/256"},
                {"seller": "C", "price": 92_000_000, "capacity": "8/256", "freshness_status": "fresh", "availability_status": "in_stock", "condition_status": "new", "offer_url": "https://shop.example/offer", "evidence": "8/256"},
            ],
            "emalls": {"listings": [], "url": None},
        }
        deals = find_deal_candidates(record)
        self.assertEqual(len(deals), 1)
        self.assertEqual(deals[0]["seller"], "Cheap Shop")
        self.assertGreaterEqual(deals[0]["discount_pct"], 5)
        self.assertEqual(deals[0]["capacity"], "8/256")
        self.assertEqual(deals[0]["source_url"], "https://shop.example/cheap-phone")

    def test_undated_emalls_offers_cannot_trigger_hot_price_alerts(self):
        from purchase_advisor import find_deal_candidates
        record = {
            "name": "Test phone", "status": "ok",
            "quality_audit": {"status": "passed"},
            "url": "https://mobile.ir/product",
            "listings": [],
            "emalls": {
                "url": "https://emalls.ir/product",
                "listings": [
                    {"seller": seller, "price": price, "capacity": "8/256",
                     "freshness_status": "unknown", "evidence": "8/256"}
                    for seller, price in (("Cheap", 80_000_000), ("A", 90_000_000),
                                          ("B", 91_000_000), ("C", 92_000_000))
                ],
            },
        }
        self.assertEqual(find_deal_candidates(record), [])

    def test_rejects_other_capacity_and_used_item(self):
        from purchase_advisor import find_deal_candidates
        record = {
            "name": "Test phone", "status": "ok",
            "quality_audit": {"status": "passed"}, "url": "https://mobile.ir",
            "listings": [
                {"seller": "Cheap", "price": 70_000_000, "capacity": "6/128", "evidence": "used"},
                {"seller": "A", "price": 90_000_000, "capacity": "8/256", "freshness_status": "fresh", "availability_status": "in_stock", "condition_status": "new", "offer_url": "https://shop.example/offer", "evidence": "new"},
                {"seller": "B", "price": 91_000_000, "capacity": "8/256", "freshness_status": "fresh", "availability_status": "in_stock", "condition_status": "new", "offer_url": "https://shop.example/offer", "evidence": "new"},
                {"seller": "C", "price": 92_000_000, "capacity": "8/256", "freshness_status": "fresh", "availability_status": "in_stock", "condition_status": "new", "offer_url": "https://shop.example/offer", "evidence": "new"},
            ],
            "emalls": {"listings": [], "url": None},
        }
        self.assertEqual(find_deal_candidates(record), [])

    def test_deal_alert_is_cooled_down_for_24_hours(self):
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfo
        from purchase_advisor import collect_actionable_deals
        now = datetime(2026, 12, 6, 15, 0, tzinfo=ZoneInfo("Asia/Tehran"))
        base = {
            "name": "Honor X7d 4G 8/256", "status": "ok",
            "quality_audit": {"status": "passed"}, "url": "https://mobile.ir",
            "listings": [
                {"seller": "Cheap", "price": 80_000_000, "capacity": "8/256", "freshness_status": "fresh", "availability_status": "in_stock", "condition_status": "new", "offer_url": "https://shop.example/offer", "evidence": "new"},
                {"seller": "A", "price": 90_000_000, "capacity": "8/256", "freshness_status": "fresh", "availability_status": "in_stock", "condition_status": "new", "offer_url": "https://shop.example/offer", "evidence": "new"},
                {"seller": "B", "price": 91_000_000, "capacity": "8/256", "freshness_status": "fresh", "availability_status": "in_stock", "condition_status": "new", "offer_url": "https://shop.example/offer", "evidence": "new"},
                {"seller": "C", "price": 92_000_000, "capacity": "8/256", "freshness_status": "fresh", "availability_status": "in_stock", "condition_status": "new", "offer_url": "https://shop.example/offer", "evidence": "new"},
            ],
            "emalls": {"listings": [], "url": None},
        }
        previous = dict(base)
        previous["observed_at_iran"] = (now - timedelta(minutes=10)).isoformat()
        previous["deal_alerts_sent"] = [{
            "seller": "Cheap", "source": "موبایل‌آی‌آر", "price": 80_000_000,
            "sent_at_iran": previous["observed_at_iran"],
        }]
        current = dict(base)
        current["observed_at_iran"] = now.isoformat()
        self.assertEqual(collect_actionable_deals([previous, current], now), [])

    def test_removed_model_cannot_generate_a_hot_price_alert(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from purchase_advisor import collect_actionable_deals
        now = datetime(2026, 12, 6, 15, 0, tzinfo=ZoneInfo("Asia/Tehran"))
        row = {
            "name": "Xiaomi Redmi 15 4G 8/256", "status": "ok",
            "observed_at_iran": now.isoformat(),
            "quality_audit": {"status": "passed"}, "url": "https://mobile.ir",
            "listing_freshness": {"fresh": 4, "stale": 0, "unknown": 0},
            "listings": [
                {"seller": seller, "price": price, "capacity": "8/256",
                 "freshness_status": "fresh", "availability_status": "in_stock", "condition_status": "new", "offer_url": "https://shop.example/offer", "evidence": "new"}
                for seller, price in (("Cheap", 80_000_000), ("A", 90_000_000),
                                      ("B", 91_000_000), ("C", 92_000_000))
            ],
            "emalls": {"listings": [], "url": None},
        }
        self.assertEqual(collect_actionable_deals([row], now), [])

    def test_old_sampling_run_cannot_generate_a_new_hot_price_alert(self):
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfo
        from purchase_advisor import collect_actionable_deals
        now = datetime(2026, 12, 6, 15, 0, tzinfo=ZoneInfo("Asia/Tehran"))
        row = {
            "name": "Honor X7d 4G 8/256", "status": "ok",
            "observed_at_iran": (now - timedelta(minutes=45)).isoformat(),
            "quality_audit": {"status": "passed"}, "url": "https://mobile.ir",
            "listing_freshness": {"fresh": 4, "stale": 0, "unknown": 0},
            "listings": [
                {"seller": seller, "price": price, "capacity": "8/256",
                 "freshness_status": "fresh", "availability_status": "in_stock", "condition_status": "new", "offer_url": "https://shop.example/offer", "evidence": "new"}
                for seller, price in (("Cheap", 80_000_000), ("A", 90_000_000),
                                      ("B", 91_000_000), ("C", 92_000_000))
            ],
            "emalls": {"listings": [], "url": None},
        }
        self.assertEqual(collect_actionable_deals([row], now), [])

    def test_uses_cheapest_active_offer_for_duplicate_seller(self):
        from purchase_advisor import find_deal_candidates
        record = {
            "name": "Test phone", "status": "ok",
            "quality_audit": {"status": "passed"}, "url": "https://mobile.ir",
            "listings": [
                {"seller": "Cheap", "price": 80_000_000, "capacity": "8/256", "freshness_status": "fresh", "availability_status": "in_stock", "condition_status": "new", "offer_url": "https://shop.example/offer", "evidence": "new"},
                {"seller": "Cheap", "price": 78_000_000, "capacity": "8/256", "freshness_status": "fresh", "availability_status": "in_stock", "condition_status": "new", "offer_url": "https://shop.example/offer", "evidence": "new"},
                {"seller": "A", "price": 90_000_000, "capacity": "8/256", "freshness_status": "fresh", "availability_status": "in_stock", "condition_status": "new", "offer_url": "https://shop.example/offer", "evidence": "new"},
                {"seller": "B", "price": 91_000_000, "capacity": "8/256", "freshness_status": "fresh", "availability_status": "in_stock", "condition_status": "new", "offer_url": "https://shop.example/offer", "evidence": "new"},
                {"seller": "C", "price": 92_000_000, "capacity": "8/256", "freshness_status": "fresh", "availability_status": "in_stock", "condition_status": "new", "offer_url": "https://shop.example/offer", "evidence": "new"},
            ],
            "emalls": {"listings": [], "url": None},
        }
        deals = find_deal_candidates(record)
        cheap = next(item for item in deals if item["seller"] == "Cheap")
        self.assertEqual(cheap["price"], 78_000_000)
        self.assertEqual(cheap["source_url"], "https://shop.example/offer")


    def test_hot_deals_require_verified_stock_new_condition_and_direct_offer_url(self):
        from purchase_advisor import find_deal_candidates
        record = {
            "name": "Test phone", "status": "ok",
            "quality_audit": {"status": "passed"},
            "url": "https://mobile.ir/product",
            "listings": [
                {"seller": "Cheap", "price": 80_000_000, "capacity": "8/256",
                 "freshness_status": "fresh", "availability_status": "unknown",
                 "condition_status": "new", "offer_url": "https://shop.example/offer",
                 "evidence": "8/256 sealed"},
                {"seller": "A", "price": 90_000_000, "capacity": "8/256",
                 "freshness_status": "fresh", "availability_status": "in_stock",
                 "condition_status": "new", "offer_url": "https://shop.example/a",
                 "evidence": "8/256"},
                {"seller": "B", "price": 91_000_000, "capacity": "8/256",
                 "freshness_status": "fresh", "availability_status": "in_stock",
                 "condition_status": "new", "offer_url": "https://shop.example/b",
                 "evidence": "8/256"},
                {"seller": "C", "price": 92_000_000, "capacity": "8/256",
                 "freshness_status": "fresh", "availability_status": "in_stock",
                 "condition_status": "new", "offer_url": "https://shop.example/c",
                 "evidence": "8/256"},
            ],
            "emalls": {"listings": [], "url": None},
        }
        self.assertEqual(find_deal_candidates(record), [])


    def test_news_titles_are_reduced_to_internal_upward_pressure(self):
        from purchase_advisor import classify_news_market_pressure, _news_pressure_text
        rows = [{
            "news_context": {
                "status": "ok", "fetched_at_utc": "2026-12-06T12:00:00+00:00",
                "articles": [
                    {"title": "New sanctions and import restrictions on Iran", "risk": "high_attention"},
                    {"title": "Iran customs restrictions raise import costs", "risk": "medium_attention"},
                ],
            }
        }]
        from datetime import datetime, timezone
        signal = classify_news_market_pressure(rows, datetime(2026, 12, 6, 13, 15, tzinfo=timezone.utc))
        self.assertEqual(signal["direction"], "upward_pressure")
        self.assertNotIn("sanctions", _news_pressure_text(signal).lower())
        self.assertNotIn("Iran", _news_pressure_text(signal))

    def test_relief_headlines_create_downward_context_only(self):
        from purchase_advisor import classify_news_market_pressure
        rows = [{
            "news_context": {
                "status": "ok", "fetched_at_utc": "2026-12-06T13:00:00+00:00",
                "articles": [
                    {"title": "Iran sanctions relief and de-escalation agreement", "risk": "high_attention"},
                ],
            }
        }]
        from datetime import datetime, timezone
        signal = classify_news_market_pressure(rows, datetime(2026, 12, 6, 13, 15, tzinfo=timezone.utc))
        self.assertEqual(signal["direction"], "downward_pressure")

    def test_historical_benchmark_is_separate_from_live_market_price(self):
        from purchase_advisor import historical_context_for_model
        data = {
            "products": [{
                "watchlist_name": "Test phone", "marketplace": "Tindex",
                "series": [["1405-08-01", 80_000_000], ["1405-08-04", 82_000_000],
                           ["1405-08-07", 84_000_000], ["1405-08-10", 86_000_000]],
            }],
            "supplemental_evidence": [],
        }
        result = historical_context_for_model("Test phone", data)
        self.assertEqual(result["status"], "benchmark_only")
        self.assertEqual(result["direction"], "up")
        self.assertFalse(result["forecast_training"])
        self.assertFalse(result["market_median_merge"])
        self.assertEqual(result["observations"], 4)

    def test_sparse_external_snapshots_do_not_claim_a_trend(self):
        from purchase_advisor import historical_context_for_model
        data = {
            "products": [],
            "supplemental_evidence": [{
                "watchlist_name": "Test phone", "capacity": "8/256",
                "observed_date": "2026-12-02", "price_toman": 88_100_000,
                "source": "UC Iran", "marketplace": "Digikala",
                "confidence": "medium_for_single_snapshot",
            }],
        }
        result = historical_context_for_model("Test phone", data)
        self.assertEqual(result["status"], "sparse_snapshots")
        self.assertEqual(result["observations"], 1)


    def test_long_model_report_is_sent_as_text_and_chart_caption_stays_within_telegram_limit(self):
        from purchase_advisor import _send_telegram_chart
        photo_response = Mock()
        photo_response.json.return_value = {"ok": True}
        photo_response.raise_for_status.return_value = None
        text_response = Mock()
        text_response.json.return_value = {"ok": True}
        text_response.raise_for_status.return_value = None
        long_lines = ["📱 <b>Test phone</b>"] + [f"جزئیات گزارش {i}: " + ("اطلاعات " * 25) for i in range(12)]
        with patch("purchase_advisor.requests.post", side_effect=[photo_response, text_response]) as post:
            _send_telegram_chart("token", "chat", "Test phone", BytesIO(b"png"), long_lines)
        self.assertEqual(post.call_count, 2)
        photo_call = post.call_args_list[0]
        self.assertTrue(photo_call.args[0].endswith("/sendPhoto"))
        self.assertLessEqual(len(photo_call.kwargs["data"]["caption"]), 1024)
        self.assertIn("Test phone", photo_call.kwargs["data"]["caption"])
        text_call = post.call_args_list[1]
        self.assertTrue(text_call.args[0].endswith("/sendMessage"))

    def test_periodic_report_is_due_on_delayed_schedule_run(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from purchase_advisor import periodic_report_is_due
        now = datetime(2026, 12, 6, 22, 28, tzinfo=ZoneInfo("Asia/Tehran"))
        self.assertTrue(periodic_report_is_due([], "schedule", now))
        self.assertTrue(periodic_report_is_due([], "push", now))
        self.assertTrue(periodic_report_is_due([], "workflow_dispatch", now))

    def test_periodic_report_cooldown_is_one_hour(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from purchase_advisor import periodic_report_is_due
        tz = ZoneInfo("Asia/Tehran")
        now = datetime(2026, 12, 6, 22, 28, tzinfo=tz)
        history = [{"periodic_report_sent_at_iran": "2026-12-06T21:40:00+03:30"}]
        self.assertFalse(periodic_report_is_due(history, "schedule", now))
        self.assertTrue(periodic_report_is_due(history, "workflow_dispatch", now))
        history[0]["periodic_report_sent_at_iran"] = "2026-12-06T21:30:00+03:30"
        self.assertTrue(periodic_report_is_due(history, "schedule", now))


    def test_only_holdout_validated_international_trend_changes_outlook(self):
        rows = [{
            "international_price_correlation": {
                "validated_for_decision": True,
                "international_trend_pct": 4.5,
                "pass_through_beta": 0.7,
                "best_lag_days": 7,
            }
        }]
        outlook = directional_outlook_for_model(rows, {}, {"status": "unavailable"})
        self.assertEqual(outlook["direction"], "up")
        self.assertIn("آزمون خارج از نمونه تأیید شده", outlook["international_note"])

    def test_unvalidated_international_trend_does_not_change_outlook(self):
        rows = [{
            "international_price_correlation": {
                "validated_for_decision": False,
                "international_trend_pct": 9.0,
                "pass_through_beta": 0.8,
                "best_lag_days": 7,
            }
        }]
        outlook = directional_outlook_for_model(rows, {}, {"status": "unavailable"})
        self.assertEqual(outlook["direction"], "unknown")
        self.assertIsNone(outlook["international_note"])


    def test_external_benchmark_uses_recent_ten_observations_across_sparse_90_day_archive(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from purchase_advisor import evaluate_external_benchmark_purchase
        dates = ["2026-10-28", "2026-11-02", "2026-11-07", "2026-11-12",
                 "2026-11-17", "2026-11-22", "2026-11-27", "2026-12-02"]
        prices = [100_000_000, 102_000_000, 104_000_000, 106_000_000,
                  108_000_000, 110_000_000, 112_000_000, 114_000_000]
        data = {"products": [{
            "watchlist_name": "Test phone", "capacity": "8/256",
            "marketplace": "Digikala",
            "series": [[day, price] for day, price in zip(dates, prices)],
        }]}
        now = datetime(2026, 12, 7, 12, 0, tzinfo=ZoneInfo("Asia/Tehran"))
        result = evaluate_external_benchmark_purchase("Test phone", 90_000_000, data, now)
        self.assertEqual(result["benchmark_status"], "usable")
        self.assertEqual(result["benchmark_observations"], 8)
        self.assertEqual(result["decision"], "buy_now")
        self.assertFalse(result["forecast_training"])
        self.assertEqual(result["benchmark_from_date"], "2026-10-28")

    def test_external_benchmark_does_not_recommend_buying_into_a_falling_archive(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from purchase_advisor import evaluate_external_benchmark_purchase
        dates = ["2026-10-28", "2026-11-02", "2026-11-07", "2026-11-12",
                 "2026-11-17", "2026-11-22", "2026-11-27", "2026-12-02"]
        prices = [120_000_000, 115_000_000, 110_000_000, 105_000_000,
                  100_000_000, 95_000_000, 90_000_000, 85_000_000]
        data = {"products": [{
            "watchlist_name": "Test phone", "capacity": "8/256",
            "marketplace": "Digikala",
            "series": [[day, price] for day, price in zip(dates, prices)],
        }]}
        now = datetime(2026, 12, 7, 12, 0, tzinfo=ZoneInfo("Asia/Tehran"))
        result = evaluate_external_benchmark_purchase("Test phone", 80_000_000, data, now)
        self.assertEqual(result["benchmark_status"], "usable")
        self.assertEqual(result["decision"], "wait")
        self.assertIn("کاهشی", result["reason"])

    def test_external_benchmark_rejects_stale_latest_observation(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from purchase_advisor import evaluate_external_benchmark_purchase
        dates = ["2026-10-15", "2026-10-20", "2026-10-25", "2026-10-30",
                 "2026-11-04", "2026-11-09", "2026-11-14", "2026-11-19"]
        data = {"products": [{
            "watchlist_name": "Test phone", "capacity": "8/256",
            "marketplace": "Digikala",
            "series": [[day, 100_000_000 - index * 1_000_000]
                       for index, day in enumerate(dates)],
        }]}
        now = datetime(2026, 12, 7, 12, 0, tzinfo=ZoneInfo("Asia/Tehran"))
        result = evaluate_external_benchmark_purchase("Test phone", 80_000_000, data, now)
        self.assertEqual(result["decision"], "insufficient_data")
        self.assertEqual(result["benchmark_status"], "stale_or_sparse")


if __name__ == "__main__":
    unittest.main()
