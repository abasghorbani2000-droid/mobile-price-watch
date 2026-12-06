import unittest

from market_sources import _capacity_is_exact, _parse_emalls_offers, _model_title_matches


class EmallsParsingTests(unittest.TestCase):
    def test_redmi_15_and_redmi_note_15_are_distinct_models(self):
        self.assertTrue(_model_title_matches("Xiaomi Redmi 15 4G 256GB RAM 8GB", ["redmi", "15", "4g"], ["note"]))
        self.assertFalse(_model_title_matches("Xiaomi Redmi Note 15 4G 256GB RAM 8GB", ["redmi", "15", "4g"], ["note"]))
        self.assertTrue(_model_title_matches("Xiaomi Redmi Note 15 4G 256GB RAM 8GB", ["redmi", "note", "15", "4g"], []))
        self.assertFalse(_model_title_matches("Xiaomi Redmi 15 4G 256GB RAM 8GB", ["redmi", "note", "15", "4g"], []))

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
