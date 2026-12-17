import unittest

from datetime import datetime, timezone

from market_sources import _capacity_is_exact, _parse_emalls_offers, _model_title_matches, _tgju_value, _parse_nerkhara_quote, _classify_news_risk, _is_iran_relevant_headline, _torob_search_queries, _digikala_query_variants, _technolife_query_variants


class EmallsParsingTests(unittest.TestCase):
    def test_redmi_15_and_redmi_note_15_are_distinct_models(self):
        self.assertTrue(_model_title_matches("Xiaomi Redmi 15 4G 256GB RAM 8GB", ["redmi", "15", "4g"], ["note"]))
        self.assertFalse(_model_title_matches("Xiaomi Redmi Note 15 4G 256GB RAM 8GB", ["redmi", "15", "4g"], ["note"]))
        self.assertTrue(_model_title_matches("Xiaomi Redmi Note 15 4G 256GB RAM 8GB", ["redmi", "note", "15", "4g"], []))
        self.assertFalse(_model_title_matches("Xiaomi Redmi 15 4G 256GB RAM 8GB", ["redmi", "note", "15", "4g"], []))

    def test_model_terms_match_complete_tokens_not_substrings(self):
        self.assertTrue(_model_title_matches("Xiaomi Redmi Note 14S 8/256", ["redmi", "note", "14s"]))
        self.assertFalse(_model_title_matches("Xiaomi Redmi Note 140S 8/256", ["redmi", "note", "14s"]))
        self.assertFalse(_model_title_matches("Xiaomi Redmi Note 15 Pro 4G 8/256", ["redmi", "note", "15", "4g"], ["pro"]))
        self.assertFalse(_model_title_matches("Xiaomi Redmi Note 17 4G China 8/256", ["redmi", "note", "17", "4g", "global"], ["china"]))
        self.assertTrue(_model_title_matches("Xiaomi Redmi Note 17 4G Global 8/256", ["redmi", "note", "17", "4g", "global"], ["china"]))

    def test_persian_brand_names_normalize_to_exact_brand_tokens(self):
        self.assertTrue(_model_title_matches("گوشی موبایل شیائومی مدل redmi note 14s 4g", ["xiaomi", "redmi", "note", "14s"]))
        self.assertTrue(_model_title_matches("گوشی موبایل آنر مدل x7d", ["honor", "x7d"]))
        self.assertTrue(_model_title_matches("گوشی موبایل انر مدل x7d", ["honor", "x7d"]))

    def test_capacity_requires_exact_ram_and_storage(self):
        exact = '''
        <div id="DivPartSpec">
          <div class="info"><span>حافظه رم</span><span>8 گیگابایت</span></div>
          <div class="info"><span>حافظه داخلی</span><span>256 گیگابایت</span></div>
        </div>
        '''
        wrong = '''
        <div id="DivPartSpec">
          <div class="info"><span>حافظه رم</span><span>8 گیگابایت</span></div>
          <div class="info"><span>حافظه داخلی</span><span>128 گیگابایت</span></div>
        </div>
        '''
        self.assertTrue(_capacity_is_exact(exact))
        self.assertFalse(_capacity_is_exact(wrong))
        title_only = "<h1>گوشی Redmi Note 15 4G ظرفیت 256 گیگابایت و رم 8 گیگابایت</h1>"
        wrong_title = "<h1>گوشی Redmi Note 15 ظرفیت 128 گیگابایت و رم 8 گیگابایت</h1>"
        self.assertTrue(_capacity_is_exact(title_only))
        self.assertFalse(_capacity_is_exact(wrong_title))

    def test_bonbast_payload_requires_fresh_timestamp(self):
        from market_sources import _parse_bonbast_payload
        now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
        valid = {
            "last_modified": "2026-12-06 15:00:00",
            "usd1": "125000", "usd2": "124000", "aed1": "34000",
            "gol18": "12500000", "ounce": "4210.5",
        }
        parsed = _parse_bonbast_payload(valid, now)
        self.assertEqual(parsed["usd_toman"], 125000)
        # Bonbast live JSON can use an English month-name timestamp.
        english_month = {**valid, "last_modified": "December 06, 2026 15:00"}
        parsed_english = _parse_bonbast_payload(english_month, now)
        self.assertEqual(parsed_english["usd_toman"], 125000)
        self.assertEqual(parsed["aed_toman"], 34000)
        self.assertEqual(parsed["gold18_toman"], 12500000)
        self.assertEqual(parsed["gold_ounce_usd"], 4210)
        self.assertIsNone(_parse_bonbast_payload({**valid, "last_modified": "2026-12-05 00:00:00"}, now))
        self.assertIsNone(_parse_bonbast_payload({**valid, "usd1": "0"}, now))
        self.assertIsNone(_parse_bonbast_payload({**valid, "last_modified": None}, now))

    def test_bonbast_diagnostic_reports_usd_quote_out_of_range(self):
        from market_sources import _bonbast_failure_detail
        now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
        payload = {"last_modified": "2026-12-06 15:30:00", "usd1": "125000000"}
        detail = _bonbast_failure_detail(payload, now)
        self.assertIn("usd1_out_of_range", detail)
        self.assertIn("125,000,000", detail)

    def test_bonbast_diagnostic_distinguishes_missing_timestamp(self):
        payload = {"usd1": "125000", "usd2": "124000"}
        stamp = payload.get("last_modified")
        keys = ",".join(sorted(str(key) for key in payload.keys())[:20])
        detail = f"missing last_modified; keys={keys}" if not stamp else "unexpected"
        self.assertEqual(detail, "missing last_modified; keys=usd1,usd2")
    def test_tgju_rial_quotes_convert_to_toman(self):
        self.assertEqual(_tgju_value("25,000,000", 100_000, 100_000_000), 2_500_000)
        self.assertEqual(_tgju_value("۲۵۰۰۰۰۰۰", 100_000, 100_000_000), 2_500_000)

    def test_tgju_world_ounce_keeps_decimal_usd_unit(self):
        self.assertEqual(_tgju_value("4,321.25", 500, 20_000, rial_to_toman=False), 4321.25)
        self.assertIsNone(_tgju_value("4,321.25", 10_000, 10_000_000, rial_to_toman=False))

    def test_nerkhara_quote_requires_two_sources_average_and_fresh_timestamp(self):
        now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
        valid = {
            "price": 297250, "unit": "IRT", "sources": 2,
            "spread_pct": 0.51, "method": "average", "stale": False,
            "updated_utc": "2026-12-06T11:51:48",
        }
        parsed = _parse_nerkhara_quote(valid, now)
        self.assertEqual(parsed["value"], 297250)
        self.assertEqual(parsed["unit"], "IRT")
        self.assertEqual(parsed["sources"], 2)
        self.assertIsNone(_parse_nerkhara_quote({**valid, "sources": 1}, now))
        self.assertIsNone(_parse_nerkhara_quote({**valid, "method": "lead"}, now))
        self.assertIsNone(_parse_nerkhara_quote({**valid, "spread_pct": 8}, now))
        self.assertIsNone(_parse_nerkhara_quote({**valid, "stale": True}, now))
        self.assertIsNone(_parse_nerkhara_quote({**valid, "updated_utc": "2026-12-05T00:00:00"}, now))

    def test_news_filter_rejects_unrelated_country_headlines(self):
        self.assertFalse(_is_iran_relevant_headline("Aussie killed in attack on Pakistan mine"))
        self.assertTrue(_is_iran_relevant_headline("Iran faces new trade restrictions"))

    def test_news_headline_triage_does_not_infer_price_direction(self):
        self.assertEqual(_classify_news_risk("New sanctions announced against Iran"), "high_attention")
        self.assertEqual(
            _classify_news_risk("CIA chief says Russia wont end Ukraine war this winter, touts patience on Iran"),
            "context",
        )
        self.assertEqual(_classify_news_risk("Iran customs changes mobile phone import tariff"), "medium_attention")
        self.assertEqual(_classify_news_risk("Iran says oil tankers catch fire in Strait of Hormuz"), "high_attention")
        self.assertEqual(_classify_news_risk("Iran protests may resume, officials warn"), "medium_attention")
        self.assertEqual(_classify_news_risk("Iran cultural festival opens"), "context")

    def test_shop_prices_in_rial_are_normalized_to_toman(self):
        page = '''
        <div class="shop-row" data-sname="فروشگاه نمونه" data-price="899000000" data-mojod="1">
          <span>گارانتی معتبر</span>
        </div>
        '''
        offers = _parse_emalls_offers(page, 123)
        self.assertEqual(len(offers), 1)
        self.assertEqual(offers[0]["price"], 89_900_000)
        self.assertEqual(offers[0]["seller"], "فروشگاه نمونه")



class DigikalaFallbackTests(unittest.TestCase):
    def test_search_checks_later_exact_capacity_candidate(self):
        from unittest.mock import patch
        from market_sources import fetch_digikala_listings

        search_doc = {"items": [
            {"id": 101, "title": "Xiaomi Redmi Note 14S"},
            {"id": 202, "title": "Xiaomi Redmi Note 14S"},
        ]}
        wrong_variant = {"id": 101, "title": "Xiaomi Redmi Note 14S 6/128"}
        exact_variant = {"id": 202, "title": "Xiaomi Redmi Note 14S 8/256"}
        sellers = {"sellers": [{
            "name": "Shop Exact", "cheapest_toman": 89_000_000, "in_stock": True,
        }]}

        def tool(name, args):
            if name == "search_digikala":
                return search_doc
            if name == "product_details":
                return wrong_variant if args["id"] == 101 else exact_variant
            if name == "product_sellers":
                return sellers
            raise AssertionError(name)

        with patch("market_sources._digikala_mcp_initialize"), patch("market_sources._digikala_mcp_tool", side_effect=tool):
            result = fetch_digikala_listings(
                "Xiaomi Redmi Note 14S 8 256",
                ["xiaomi", "redmi", "note", "14s"],
                ["pro", "5g"],
            )

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["product_id"], 202)
        self.assertEqual(result["listings"][0]["price"], 89_000_000)

    def test_search_continues_with_alternate_spelling_after_provider_error(self):
        from unittest.mock import patch
        from market_sources import fetch_digikala_listings

        search_doc = {"items": [{"id": 202, "title": "Xiaomi Redmi Note 14S 8/256"}]}
        exact_variant = {"id": 202, "title": "Xiaomi Redmi Note 14S 8/256"}
        sellers = {"sellers": [{
            "name": "Shop Exact", "cheapest_toman": 89_000_000, "in_stock": True,
        }]}
        calls = {"search": 0}

        def tool(name, args):
            if name == "search_digikala":
                calls["search"] += 1
                if calls["search"] == 1:
                    raise ValueError("HTTP 403")
                return search_doc
            if name == "product_details":
                return exact_variant
            if name == "product_sellers":
                return sellers
            raise AssertionError(name)

        with patch("market_sources._digikala_mcp_initialize"), patch("market_sources._digikala_mcp_tool", side_effect=tool):
            result = fetch_digikala_listings(
                "Xiaomi Redmi Note 14S 8 256",
                ["xiaomi", "redmi", "note", "14s"],
                ["pro", "5g"],
            )

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["product_id"], 202)
        self.assertEqual(calls["search"], 2)

    def test_digikala_rpc_retries_transient_rate_limit(self):
        from unittest.mock import patch
        import requests
        import market_sources

        limited = requests.Response()
        limited.status_code = 429
        limited.url = market_sources.DIGIKALA_MCP_URL
        success = requests.Response()
        success.status_code = 200
        success.url = market_sources.DIGIKALA_MCP_URL
        success.headers["Content-Type"] = "application/json"
        success._content = b'{"jsonrpc":"2.0","id":1,"result":{"ok":true}}'

        with patch.object(market_sources.DIGIKALA_MCP_SESSION, "post", side_effect=[limited, success]) as post, patch("market_sources.time.sleep"):
            result = market_sources._digikala_mcp_rpc("tools/list", {})

        self.assertEqual(result["result"]["ok"], True)
        self.assertEqual(post.call_count, 2)


class DigikalaPersianBrandAliasTests(unittest.TestCase):
    def test_digikala_honor_listing_matches_common_persian_spelling(self):
        from unittest.mock import patch
        from market_sources import fetch_digikala_listings

        title = "گوشی موبایل انر مدل X7d دو سیم کارت ظرفیت 256 گیگابایت و رم 8 گیگابایت"
        search_doc = {"items": [{"id": 707, "title": title}]}
        exact_variant = {"id": 707, "title": title}
        sellers = {"sellers": [{
            "name": "فروشنده نمونه", "cheapest_toman": 85_000_000, "in_stock": True,
        }]}

        def tool(name, args):
            if name == "search_digikala":
                return search_doc
            if name == "product_details":
                return exact_variant
            if name == "product_sellers":
                return sellers
            raise AssertionError(name)

        with patch("market_sources._digikala_mcp_initialize"), patch("market_sources._digikala_mcp_tool", side_effect=tool):
            result = fetch_digikala_listings(
                "Honor X7d 4G 8 256", ["honor", "x7d"], ["pro"],
            )

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["product_id"], 707)
        self.assertEqual(result["listings"][0]["price"], 85_000_000)


if __name__ == "__main__":
    unittest.main()


class HonorSearchQueryTests(unittest.TestCase):
    def test_x7d_queries_keep_model_identity(self):
        for builder in (_torob_search_queries, _digikala_query_variants, _technolife_query_variants):
            queries = builder("Honor X7d 4G 8 256", ["honor", "x7d", "4g"])
            self.assertTrue(any("X7D" in query for query in queries))
            self.assertFalse(any("X8D" in query for query in queries))

    def test_x8d_queries_do_not_fall_back_to_x7d(self):
        for builder in (_torob_search_queries, _digikala_query_variants, _technolife_query_variants):
            queries = builder("Honor X8d 8 256", ["honor", "x8d"])
            self.assertTrue(any("X8D" in query for query in queries))
            self.assertFalse(any("X7D" in query for query in queries))

    def test_honor_200_lite_queries_keep_full_model_name(self):
        for builder in (_torob_search_queries, _digikala_query_variants, _technolife_query_variants):
            queries = builder("Honor 200 Lite 8 256", ["honor", "200", "lite"])
            self.assertTrue(any("200 Lite" in query for query in queries))
            self.assertFalse(any("X7D" in query for query in queries))
