"""Validation and read-only analysis for external price-history benchmarks.

External marketplace series remain separate from multi-seller market history
and are never used as forecast training data.
"""
import json
from pathlib import Path

DATA_FILE = Path(__file__).parent / "data" / "external_history.json"
MIN_PRICE = 10_000_000
MAX_PRICE = 300_000_000


def _valid_date(value):
    if not isinstance(value, str):
        return False
    parts = value.split("-")
    if len(parts) != 3:
        return False
    try:
        year, month, day = map(int, parts)
    except ValueError:
        return False
    if year >= 1400:
        max_day = 31 if month <= 6 else 30
        return 1 <= month <= 12 and 1 <= day <= max_day
    if year >= 2000:
        import calendar
        return 1 <= month <= 12 and 1 <= day <= calendar.monthrange(year, month)[1]
    return False


def _valid_price(value):
    return (
        not isinstance(value, bool) and isinstance(value, int)
        and MIN_PRICE <= value <= MAX_PRICE
    )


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

    sources = {item.get("source_id"): item for item in data.get("sources", []) if item.get("source_id")}
    if not sources:
        raise ValueError("missing_source_provenance")

    seen_products = set()
    for product in data.get("products", []):
        name = product.get("watchlist_name")
        if not name or name in seen_products:
            raise ValueError("missing_or_duplicate_product")
        seen_products.add(name)
        if product.get("capacity") != "8/256":
            raise ValueError("capacity_mismatch")
        source = sources.get(product.get("source_id"))
        if not source or product.get("marketplace") != source.get("marketplace"):
            raise ValueError("unexpected_or_unregistered_marketplace")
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
            if not _valid_date(date_text):
                raise ValueError("invalid_date")
            if date_text in dates:
                raise ValueError("duplicate_date")
            if previous is not None and date_text <= previous:
                raise ValueError("dates_not_strictly_increasing")
            if not _valid_price(price):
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

    for item in data.get("supplemental_evidence", []):
        if item.get("capacity") != "8/256":
            raise ValueError("supplemental_capacity_mismatch")
        if not item.get("watchlist_name") or not item.get("source"):
            raise ValueError("supplemental_missing_identity")
        date_value = item.get("observed_date_jalali") or item.get("observed_date")
        if not _valid_date(date_value):
            raise ValueError("supplemental_invalid_date")
        if not _valid_price(item.get("price_toman")):
            raise ValueError("supplemental_price_out_of_bounds")
        if not item.get("source_url", "").startswith("https://"):
            raise ValueError("supplemental_missing_source_url")
        if item.get("use_for_forecast") is not False:
            raise ValueError("supplemental_evidence_must_not_train_forecasts")
        if not item.get("confidence") or not item.get("reason"):
            raise ValueError("supplemental_missing_quality_metadata")

    return {
        "status": "passed",
        "products": len(data.get("products", [])),
        "points": sum(len(p.get("series", [])) for p in data.get("products", [])),
        "supplemental_evidence": len(data.get("supplemental_evidence", [])),
        "forecast_training": False,
        "market_median_merge": False,
    }


def build_benchmark_summary(data, current_prices=None):
    """Compare current market quotes with independent single-marketplace history."""
    validate_external_history(data)
    current_prices = current_prices or {}
    summaries = []
    for product in data.get("products", []):
        points = product["series"]
        prices = [point[1] for point in points]
        latest = points[-1][1]
        current = current_prices.get(product["watchlist_name"])
        item = {
            "name": product["watchlist_name"],
            "capacity": product["capacity"],
            "marketplace": product["marketplace"],
            "observations": len(points),
            "first_date": points[0][0],
            "last_date": points[-1][0],
            "latest_source_price_toman": latest,
            "observed_series_low_toman": min(prices),
            "observed_series_high_toman": max(prices),
            "source_reported_low_toman": product["source_reported_min_toman"],
            "source_reported_high_toman": product["source_reported_max_toman"],
            "change_1m_pct": product.get("source_reported_change_1m_pct"),
            "change_3m_pct": product.get("source_reported_change_3m_pct"),
            "current_market_price_toman": current,
            "current_vs_source_latest_pct": (
                round((current - latest) / latest * 100, 2)
                if isinstance(current, (int, float)) and latest else None
            ),
            "current_vs_source_reported_low_pct": (
                round((current - product["source_reported_min_toman"])
                      / product["source_reported_min_toman"] * 100, 2)
                if isinstance(current, (int, float)) and product["source_reported_min_toman"] else None
            ),
            "confidence": "medium",
            "confidence_note": "Exact 8/256 listing history on one marketplace; not a market-wide median.",
            "currency_adjusted_for_exchange_rate": False,
            "forecast_training": False,
            "walk_forward_next_observation": walk_forward_observation_backtest(points),
        }
        summaries.append(item)
    return {
        "status": "benchmark_only",
        "policy_note": "Nominal Toman comparison only; exchange-rate adjustment is not applied. External listing history is not merged into market medians or forecasts.",
        "products": summaries,
    }


def walk_forward_observation_backtest(series, min_train=8):
    """Compare last-observation and linear-trend forecasts for the next observed listing point."""
    if not isinstance(series, list) or len(series) <= min_train:
        return {
            "status": "insufficient_history", "samples": 0,
            "method": None, "last_observation": None, "linear_trend": None,
            "note": "At least one holdout point after the minimum training window is required.",
        }

    errors = {"last_observation": [], "linear_trend": []}
    absolute_errors = {"last_observation": [], "linear_trend": []}
    for target_index in range(min_train, len(series)):
        training = [point[1] for point in series[:target_index]]
        actual = series[target_index][1]
        naive = float(training[-1])
        count = len(training)
        xs = list(range(count))
        mean_x = sum(xs) / count
        mean_y = sum(training) / count
        variance_x = sum((x - mean_x) ** 2 for x in xs)
        slope = (
            sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, training)) / variance_x
            if variance_x else 0.0
        )
        trend = max(1.0, mean_y + slope * (count - mean_x))
        for key, predicted in (("last_observation", naive), ("linear_trend", trend)):
            errors[key].append(abs(predicted - actual) / actual * 100)
            absolute_errors[key].append(abs(predicted - actual))

    metrics = {}
    for key in errors:
        metrics[key] = {
            "mape_pct": round(sum(errors[key]) / len(errors[key]), 3),
            "mae_toman": round(sum(absolute_errors[key]) / len(absolute_errors[key])),
            "samples": len(errors[key]),
        }
    trend_wins = (
        metrics["linear_trend"]["mape_pct"] < metrics["last_observation"]["mape_pct"]
        and metrics["linear_trend"]["mae_toman"] < metrics["last_observation"]["mae_toman"]
    )
    return {
        "status": "ok",
        "samples": len(errors["last_observation"]),
        "method": "linear_trend" if trend_wins else "last_observation",
        "last_observation": metrics["last_observation"],
        "linear_trend": metrics["linear_trend"],
        "note": "Next observed listing point, not a fixed number of calendar days; one marketplace only; benchmark-only, not forecast training.",
    }
