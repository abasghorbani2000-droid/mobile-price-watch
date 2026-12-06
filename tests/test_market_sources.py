import unittest

from market_sources import _capacity_is_exact, _parse_emalls_offers, _model_title_matches, _tgju_value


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

    def test_tgju_rial_quotes_convert_to_toman(self):
        self.assertEqual(_tgju_value("25,000,000", 100_000, 100_000_000), 2_500_000)
        self.assertEqual(_tgju_value("۲۵۰۰۰۰۰۰", 100_000, 100_000_000), 2_500_000)

    def test_tgju_world_ounce_keeps_decimal_usd_unit(self):
        self.assertEqual(_tgju_value("4,321.25", 500, 20_000, rial_to_toman=False), 4321.25)
        self.assertIsNone(_tgju_value("4,321.25", 10_000, 10_000_000, rial_to_toman=False))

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


if __name__ == "__main__":
    unittest.main()
