import unittest

from watcher import extract_listings, summarize_prices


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
