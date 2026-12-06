"""Validation and read-only access for external price-history benchmarks.

External marketplace series are deliberately kept separate from multi-seller
market history and are not used as forecast training data.
"""
import json
from pathlib import Path

DATA_FILE = Path(__file__).parent / "data" / "external_history.json"
MIN_PRICE = 10_000_000
MAX_PRICE = 300_000_000


def load_external_history(path=DATA_FILE):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    validate_external_history(data)
    return data


def validate_external_history(data):
    if data.get("dataset_type") != "external_historical_benchmarks":
        raise ValueError("unexpected_dataset_type")
    if data.get("policy", {}).get("forecast_training") is not False:
        raise ValueError("external_series_must_not_train_forecasts")
    if data.get("policy", {}).get("market_median_merge") is not False:
        raise ValueError("external_series_must_not_merge_with_market_median")

    source_ids = {item.get("source_id") for item in data.get("sources", [])}
    if not source_ids:
        raise ValueError("missing_source_provenance")

    seen_products = set()
    for product in data.get("products", []):
        name = product.get("watchlist_name")
        if not name or name in seen_products:
            raise ValueError("missing_or_duplicate_product")
        seen_products.add(name)
        if product.get("capacity") != "8/256":
            raise ValueError("capacity_mismatch")
        if product.get("marketplace") != "Digikala":
            raise ValueError("unexpected_marketplace")
        if not product.get("source_url", "").startswith("https://"):
            raise ValueError("missing_source_url")

        points = product.get("series", [])
        if len(points) < 2:
            raise ValueError("insufficient_external_points")
        dates = []
        previous = None
        for point in points:
            if not isinstance(point, list) or len(point) != 2:
                raise ValueError("invalid_point_shape")
            date_text, price = point
            parts = date_text.split("-")
            if len(parts) != 3 or parts[0] != "1405":
                raise ValueError("invalid_jalali_date")
            try:
                month, day = int(parts[1]), int(parts[2])
            except ValueError as exc:
                raise ValueError("invalid_jalali_date") from exc
            max_day = 31 if month <= 6 else 30
            if not 1 <= month <= 12 or not 1 <= day <= max_day:
                raise ValueError("invalid_jalali_date")
            if date_text in dates:
                raise ValueError("duplicate_date")
            if previous is not None and date_text <= previous:
                raise ValueError("dates_not_strictly_increasing")
            if isinstance(price, bool) or not isinstance(price, int) or not MIN_PRICE <= price <= MAX_PRICE:
                raise ValueError("price_out_of_bounds")
            dates.append(date_text)
            previous = date_text

        if product.get("source_reported_latest_date_jalali") != dates[-1]:
            raise ValueError("latest_date_mismatch")
        if product.get("source_reported_latest_price_toman") != points[-1][1]:
            raise ValueError("latest_price_mismatch")
        prices = [point[1] for point in points]
        if product.get("source_reported_min_toman", 0) > min(prices):
            raise ValueError("reported_min_exceeds_observed_series_min")
        if product.get("source_reported_max_toman", 0) < max(prices):
            raise ValueError("reported_max_below_observed_series_max")

    return {
        "status": "passed",
        "products": len(data.get("products", [])),
        "points": sum(len(p.get("series", [])) for p in data.get("products", [])),
        "forecast_training": False,
        "market_median_merge": False,
    }
