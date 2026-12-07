import unittest
from datetime import date, timedelta

from international_market import (
    build_iran_usd_series,
    build_iran_benchmark_usd_series,
    build_iran_toman_market_series,
    build_iran_toman_benchmark_series,
    decompose_iran_phone_price_changes,
    correlate_international_prices,
    compare_iran_global_price_levels,
    jalali_to_gregorian,
    parse_brandat_exact_offer,
    parse_rakhys_history,
    parse_hoteudeals_exact_offer,
    parse_nedostavka_monthly,
    parse_magicprices_monthly,
    SOURCES,
)


class InternationalMarketCorrelationTests(unittest.TestCase):
    def test_detects_three_day_lead_after_fx_normalization(self):
        start = date(2026, 1, 1)
        global_prices = []
        iran_prices = []
        for index in range(24):
            day = start + timedelta(days=index)
            global_price = 200 + index * 2 + (index % 4) * 0.5
            global_prices.append({"date": day.isoformat(), "price_usd": global_price})
            source_index = max(0, index - 3)
            local_usd = 100 + source_index * 1.0 + (source_index % 4) * 0.25
            iran_prices.append({
                "date": day.isoformat(),
                "price_usd": local_usd,
            })
        result = correlate_international_prices(
            iran_prices, global_prices, max_lag_days=5, min_samples=8
        )
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["best_lag_days"], 3)
        self.assertGreater(result["correlation"], 0.8)

    def test_insufficient_data_does_not_claim_relationship(self):
        result = correlate_international_prices(
            [{"date": "2026-01-01", "price_usd": 100}],
            [{"date": "2026-01-01", "price_usd": 200}],
        )
        self.assertEqual(result["status"], "insufficient_history")
        self.assertIsNone(result["correlation"])
        self.assertFalse(result["validated_for_decision"])

    def test_relative_price_level_tracks_local_vs_global_divergence(self):
        start = date(2026, 1, 1)
        iran = []
        global_prices = []
        for index in range(6):
            day = start + timedelta(days=index * 7)
            global_price = 200 + index * 10
            local_price = 400 + index * 10
            if index >= 3:
                local_price += 60
            iran.append({"date": day.isoformat(), "price_usd": local_price})
            global_prices.append({"date": day.isoformat(), "price_usd": global_price})
        result = compare_iran_global_price_levels(
            iran, global_prices, as_of=start + timedelta(days=35)
        )
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["paired_points"], 6)
        self.assertGreater(result["relative_ratio_change_pct"], 0)
        self.assertFalse(result["decision_eligible"])

    def test_relative_price_level_requires_matched_points_and_rejects_stale(self):
        iran = [{"date": "2026-01-01", "price_usd": 100}]
        global_prices = [{"date": "2026-01-01", "price_usd": 200}]
        result = compare_iran_global_price_levels(iran, global_prices)
        self.assertEqual(result["status"], "insufficient_history")
        self.assertEqual(result["paired_points"], 0)
        self.assertFalse(result["decision_eligible"])

    def test_price_driver_decomposition_separates_fx_global_and_local_residual(self):
        start = date(2026, 1, 1)
        local, fx, global_prices = [], [], []
        for index in range(7):
            day = start + timedelta(days=index * 7)
            fx_rate = 100000 + index * 1000
            global_price = 200 + index * 5
            local_price = fx_rate * global_price * (1 + index * 0.01)
            local.append({"date": day.isoformat(), "price_toman": local_price,
                          "source_scope": "single_marketplace_benchmark"})
            fx.append({"date": day.isoformat(), "price_toman": fx_rate})
            global_prices.append({"date": day.isoformat(), "price_usd": global_price})
        result = decompose_iran_phone_price_changes(
            local, fx, global_prices, as_of=start + timedelta(days=42)
        )
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["paired_points"], 7)
        self.assertGreater(result["fx_contribution_pct_points"], 0)
        self.assertGreater(result["global_phone_contribution_pct_points"], 0)
        self.assertGreater(result["domestic_residual_pct_points"], 0)
        self.assertFalse(result["decision_eligible"])
        components = result["components_log_pct"]
        self.assertAlmostEqual(
            components["local_price_log_pct"],
            components["fx_log_pct"] + components["global_phone_log_pct"]
            + components["domestic_residual_log_pct"], places=2
        )

    def test_price_driver_decomposition_marks_stale_fx_as_historical_only(self):
        start = date(2026, 1, 1)
        local, fx, global_prices = [], [], []
        for index in range(6):
            day = start + timedelta(days=index * 7)
            local.append({"date": day.isoformat(), "price_toman": 20_000_000 + index * 100_000})
            global_prices.append({"date": day.isoformat(), "price_usd": 200 + index})
        for index in range(6):
            day = start + timedelta(days=index * 7)
            fx.append({"date": day.isoformat(), "price_toman": 100_000 + index * 100})
        result = decompose_iran_phone_price_changes(
            local, fx, global_prices, as_of=start + timedelta(days=70)
        )
        self.assertEqual(result["status"], "stale_history")
        self.assertFalse(result["decision_eligible"])

    def test_price_driver_decomposition_rejects_reused_local_points_and_stale_data(self):
        start = date(2026, 1, 1)
        local = [{"date": start.isoformat(), "price_toman": 20_000_000}]
        fx = [{"date": start.isoformat(), "price_toman": 100_000}]
        global_prices = [
            {"date": (start + timedelta(days=index * 7)).isoformat(), "price_usd": 200 + index}
            for index in range(6)
        ]
        result = decompose_iran_phone_price_changes(local, fx, global_prices)
        self.assertEqual(result["status"], "insufficient_history")
        self.assertEqual(result["paired_points"], 1)
        self.assertFalse(result["decision_eligible"])

    def test_toman_series_builders_keep_market_and_single_source_scope_separate(self):
        rows = build_iran_toman_market_series([
            {"name": "X", "observed_at_utc": "2026-01-01T10:00:00+00:00",
             "market_median": 100, "status": "ok", "source_comparison": {"status": "mobile_ir_only"}},
            {"name": "X", "observed_at_utc": "2026-01-01T11:00:00+00:00",
             "market_median": 120, "status": "ok", "source_comparison": {"status": "mobile_ir_only"}},
            {"name": "X", "observed_at_utc": "2026-01-01T12:00:00+00:00",
             "market_median": 1000, "status": "ok", "source_comparison": {"status": "divergence"}},
        ])
        self.assertEqual(rows[0]["price_toman"], 110)
        self.assertEqual(rows[0]["source_scope"], "multi_seller_market_median")
        external = {"products": [{
            "watchlist_name": "X", "capacity": "8/256", "source_id": "tindex",
            "source_url": "https://example.test/x", "series": [["1405-09-08", 87_000_000]]
        }]}
        benchmark = build_iran_toman_benchmark_series(external, "X")
        self.assertEqual(benchmark[0]["source_scope"], "single_marketplace_benchmark")
        self.assertEqual(benchmark[0]["price_toman"], 87_000_000)

    def test_relative_price_level_marks_old_series_historical_only(self):
        start = date(2026, 1, 1)
        iran = []
        global_prices = []
        for index in range(5):
            day = start + timedelta(days=index * 7)
            iran.append({"date": day.isoformat(), "price_usd": 100 + index})
            global_prices.append({"date": day.isoformat(), "price_usd": 200 + index})
        result = compare_iran_global_price_levels(
            iran, global_prices, as_of=date(2026, 3, 1)
        )
        self.assertEqual(result["status"], "stale_history")
        self.assertFalse(result["decision_eligible"])

    def test_hoteudeals_requires_explicit_8_256_offer(self):
        text = """
        REDMI Note 15 Fialová 8 GB + 256 GB
        In stock · shop data: 9 hours ago
        Lowest price in Europe
        ≈ €233.58
        Redmi Note 15 6 GB + 128 GB
        In stock
        €179.00
        """
        self.assertEqual(parse_hoteudeals_exact_offer(text), 233.58)
        self.assertIsNone(parse_hoteudeals_exact_offer("Redmi Note 15 6 GB + 128 GB In stock €179.00"))

    def test_blocked_international_source_has_no_fabricated_bootstrap_history(self):
        self.assertNotIn("bootstrap_series", SOURCES["Xiaomi Redmi Note 14S 8/256"])
        self.assertEqual(
            parse_nedostavka_monthly("Access denied 403"),
            [],
        )

    def test_magicprices_exact_8_256_weekly_history_is_parsed(self):
        text = """
        Xiaomi Redmi Note 14S Smartphone 256 Go 8 Go RAM Bleu 4G
        Historique des prix
        3 août 2026 200 €
        10 août 2026 204 €
        3 septembre 2026 200 €
        13 octobre 2026 261 €
        """
        rows = parse_magicprices_monthly(text)
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[0]["date"], "2026-08-03")
        self.assertEqual(rows[-1]["price_source"], 261.0)
        self.assertEqual(
            parse_magicprices_monthly("Redmi Note 14S 6 Go 128 Go 4G 3 août 2026 100 €"),
            [],
        )

    def test_nedostavka_monthly_rows_are_parsed(self):
        text = """Oct 2026
248.19
241.25
248.19
Sep 2026
248.19
248.19
248.19"""
        rows = parse_nedostavka_monthly(text)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["date"], "2026-09-30")
        self.assertEqual(rows[1]["price_source"], 248.19)

    def test_brandat_requires_exact_4g_8_256_and_updated_date(self):
        text = ("HONOR X7d 4G Smartphone, 8GB RAM 256GB ROM, Dual SIM\n"
                "Amazon Price AED 829\nPrice last updated: 4 Dec 2026")
        result = parse_brandat_exact_offer(text)
        self.assertEqual(result["price_source"], 829)
        self.assertEqual(result["date"], "2026-12-04")
        self.assertIsNone(parse_brandat_exact_offer(
            "HONOR X7d 5G Smartphone, 8GB RAM 256GB ROM Amazon Price AED 999"
        ))

    def test_iran_series_uses_quality_screened_consensus_and_daily_median(self):
        rows = [
            {"observed_at_iran": "2026-12-01T10:00:00+03:30", "market_median": 90_000_000,
             "emalls_median": 110_000_000, "consensus_median": 100_000_000, "usd_toman": 1_000_000,
             "status": "ok", "source_comparison": {"status": "agree"}},
            {"observed_at_iran": "2026-12-01T12:00:00+03:30", "market_median": 92_000_000,
             "usd_toman": 920_000, "status": "ok", "source_comparison": {"status": "mobile_ir_only"}},
            {"observed_at_iran": "2026-12-01T13:00:00+03:30", "market_median": 10_000_000,
             "usd_toman": 100_000, "status": "ok", "source_comparison": {"status": "divergence"}},
            {"observed_at_iran": "2026-12-01T14:00:00+03:30", "market_median": 10_000_000,
             "usd_toman": 100_000, "status": "quality_rejected"},
            {"observed_at_iran": "2026-12-01T15:00:00+03:30", "market_median": 10_000_000,
             "usd_toman": 100_000, "status": "insufficient_sellers"},
        ]
        series = build_iran_usd_series(rows)
        self.assertEqual(len(series), 1)
        self.assertEqual(series[0]["price_usd"], 100)

    def test_insufficient_pairing_reports_observation_and_lag_counts(self):
        start = date(2026, 1, 1)
        iran = [
            {"date": (start + timedelta(days=index)).isoformat(), "price_usd": 100 + index}
            for index in range(8)
        ]
        global_prices = [
            {"date": (start + timedelta(days=index * 7)).isoformat(), "price_usd": 200 + index * 2}
            for index in range(8)
        ]
        result = correlate_international_prices(
            iran, global_prices, min_samples=6
        )
        self.assertEqual(result["status"], "insufficient_history")
        self.assertEqual(result["iran_points"], 8)
        self.assertEqual(result["international_points"], 8)
        self.assertEqual(result["required_train_samples"], 6)
        self.assertEqual(result["required_holdout_samples"], 4)
        self.assertTrue(result["paired_samples_by_lag"])
        self.assertGreater(result["samples"], 0)


    def test_stale_international_history_cannot_influence_decision(self):
        iran = [{"date": "2026-12-07", "price_usd": 100}]
        international = [
            {"date": "2026-11-01", "price_usd": 200},
            {"date": "2026-11-02", "price_usd": 201},
        ]
        result = correlate_international_prices(
            iran, international, as_of=date(2026, 12, 7)
        )
        self.assertEqual(result["status"], "stale_international_history")
        self.assertFalse(result["validated_for_decision"])


    def test_jalali_history_date_conversion(self):
        self.assertEqual(jalali_to_gregorian("1405-09-08"), date(2026, 11, 29))

    def test_rakhys_extracts_only_dated_honor_4g_8_256_points(self):
        text = """
        Honor X7d - 4G - 256GB - 8GB RAM - Meteor Silver
        Lowest Price (Last 6 months)
        549.00
        Extra - 2026/11/02
        Lowest Price Now
        769.00
        Jarir - 2026/11/15
        """
        rows = parse_rakhys_history(text)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["price_source"], 549.0)
        self.assertEqual(rows[1]["date"], "2026-11-15")
        self.assertEqual(parse_rakhys_history("Honor X7d - 5G - 128GB - 6GB RAM"), [])

    def test_local_historical_benchmark_is_converted_with_same_day_fx(self):
        external = {"products": [{
            "watchlist_name": "Xiaomi Redmi Note 14S 8/256",
            "capacity": "8/256",
            "source_id": "tindex_digikala",
            "source_url": "https://example.test/tindex",
            "series": [["1405-09-08", 87_000_000]],
        }]}
        fx = [{"date": "2026-11-29", "price_toman": 290_000}]
        rows = build_iran_benchmark_usd_series(
            external, fx, "Xiaomi Redmi Note 14S 8/256"
        )
        self.assertEqual(len(rows), 1)
        self.assertAlmostEqual(rows[0]["price_usd"], 300)
        self.assertEqual(rows[0]["iran_series_scope"], "single_marketplace_benchmark")


if __name__ == "__main__":
    unittest.main()
