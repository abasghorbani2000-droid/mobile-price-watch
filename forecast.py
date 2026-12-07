"""Leakage-safe daily forecasts with exact horizons and empirical backtesting."""
from datetime import datetime, timedelta
from math import sqrt
from statistics import median


def _day(record):
    value = record.get("observed_at_iran") or record.get("observed_at_utc") or record.get("observed_at")
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
    except (TypeError, ValueError):
        return None


def build_daily_series(records):
    """Build one daily median from eligible, source-consistent observations."""
    grouped = {}
    for item in records:
        if item.get("status", "ok") != "ok":
            continue
        audit_status = (item.get("quality_audit") or {}).get("status")
        if audit_status not in {"passed", "warning"}:
            continue
        # Legacy records predate listing-age validation and cannot be assumed current.
        freshness = item.get("listing_freshness")
        if not isinstance(freshness, dict) or freshness.get("fresh", 0) < 3:
            continue
        comparison = (item.get("source_comparison") or {}).get("status")
        if comparison == "divergence":
            continue

        price = item.get("forecast_price")
        if price is None:
            if comparison in (None, "mobile_ir_only", "unavailable"):
                price = item.get("market_median")
            elif comparison == "agree":
                price = item.get("consensus_median")
        if price is None:
            continue
        try:
            price = float(price)
        except (TypeError, ValueError):
            continue
        if price <= 0:
            continue

        day = _day(item)
        if day is None:
            continue
        def optional_number(key):
            try:
                value = float(item[key]) if item.get(key) else None
                return value if value and value > 0 else None
            except (TypeError, ValueError):
                return None

        grouped.setdefault(day, []).append((
            price, optional_number("usd_toman"), optional_number("gold18_toman"),
            optional_number("aed_toman"), optional_number("gold_ounce_usd")
        ))

    series = []
    for day, rows in sorted(grouped.items()):
        prices = [row[0] for row in rows]
        def daily_factor(index):
            values = [row[index] for row in rows if row[index] and row[index] > 0]
            return float(median(values)) if values else None

        series.append({
            "date": day.isoformat(),
            "day": day,
            "price": float(median(prices)),
            "usd_toman": daily_factor(1),
            "gold18_toman": daily_factor(2),
            "aed_toman": daily_factor(3),
            "gold_ounce_usd": daily_factor(4),
        })
    return series


def _fit(points):
    """Ordinary least squares on elapsed calendar days."""
    if len(points) < 2:
        return None
    x0 = points[0]["day"].toordinal()
    xs = [p["day"].toordinal() - x0 for p in points]
    ys = [p["price"] for p in points]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    denom = sum((x - mx) ** 2 for x in xs)
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / denom if denom else 0.0
    intercept = my - slope * mx
    residuals = [y - (intercept + slope * x) for x, y in zip(xs, ys)]
    rmse = sqrt(sum(r * r for r in residuals) / max(1, len(residuals) - 2))
    return {"x0": x0, "slope": slope, "intercept": intercept, "rmse": rmse}


def _predict(fit, target_day):
    x = target_day.toordinal() - fit["x0"]
    return max(1.0, fit["intercept"] + fit["slope"] * x)


def _mape(actual_predicted):
    valid = [(a, p) for a, p in actual_predicted if a and a > 0]
    if not valid:
        return None
    return sum(abs(p - a) / a for a, p in valid) / len(valid) * 100


def _mae(actual_predicted):
    if not actual_predicted:
        return None
    return sum(abs(p - a) for a, p in actual_predicted) / len(actual_predicted)


def _walk_forward(series, horizon):
    """Evaluate only the exact requested calendar-day horizon."""
    pairs = []
    min_train = 10
    for i in range(min_train - 1, len(series)):
        base = series[i]
        target_day = base["day"] + timedelta(days=horizon)
        target = next((p for p in series[i + 1:] if p["day"] == target_day), None)
        if target is None:
            continue
        training = series[max(0, i - 13): i + 1]
        fit = _fit(training)
        if fit is None:
            continue
        predicted = _predict(fit, target_day)
        pairs.append({
            "actual": target["price"],
            "model": predicted,
            "naive": base["price"],
        })
    return pairs


def _percentile(values, percentile):
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, int((len(ordered) - 1) * percentile + 0.999999)))
    return ordered[index]


def forecast_horizons(records):
    series = build_daily_series(records)
    result = {"daily_points": len(series), "forecasts": {}}
    if not series:
        return result

    latest = series[-1]
    for horizon in (1, 3, 7):
        pairs = _walk_forward(series, horizon)
        model_scores = [(p["actual"], p["model"]) for p in pairs]
        naive_scores = [(p["actual"], p["naive"]) for p in pairs]
        model_mape = _mape(model_scores)
        naive_mape = _mape(naive_scores)
        model_mae = _mae(model_scores)
        naive_mae = _mae(naive_scores)

        # Require a meaningful history and at least five genuine out-of-sample tests.
        if len(series) < 12 or len(pairs) < 5:
            result["forecasts"][str(horizon)] = {
                "status": "insufficient_history",
                "backtest_samples": len(pairs),
                "backtest_mape_pct": round(model_mape, 2) if model_mape is not None else None,
                "naive_mape_pct": round(naive_mape, 2) if naive_mape is not None else None,
            }
            continue

        use_regression = (
            model_mape is not None and
            (naive_mape is None or model_mape < naive_mape) and
            model_mae is not None and
            (naive_mae is None or model_mae < naive_mae)
        )
        method = "linear_trend" if use_regression else "naive_last_price"
        training = series[-14:]
        fit = _fit(training)
        target_day = latest["day"] + timedelta(days=horizon)
        predicted = _predict(fit, target_day) if use_regression else latest["price"]

        selected_errors = []
        for pair in pairs:
            forecast_value = pair["model"] if use_regression else pair["naive"]
            selected_errors.append(abs(pair["actual"] - forecast_value) / pair["actual"] * 100)
        # Empirical 90th percentile of historical absolute percentage errors.
        band_pct = max(0.5, _percentile(selected_errors, 0.90))
        band = predicted * band_pct / 100
        chosen_mape = model_mape if use_regression else naive_mape
        confidence = "low"
        if len(pairs) >= 15 and chosen_mape is not None and chosen_mape < 1.5:
            confidence = "high"
        elif len(pairs) >= 8 and chosen_mape is not None and chosen_mape < 4:
            confidence = "medium"

        result["forecasts"][str(horizon)] = {
            "status": "ok",
            "method": method,
            "predicted_price": round(predicted),
            "lower": round(max(1, predicted - band)),
            "upper": round(predicted + band),
            "backtest_samples": len(pairs),
            "backtest_mape_pct": round(model_mape, 2) if model_mape is not None else None,
            "naive_mape_pct": round(naive_mape, 2) if naive_mape is not None else None,
            "backtest_mae_toman": round(model_mae) if model_mae is not None else None,
            "naive_mae_toman": round(naive_mae) if naive_mae is not None else None,
            "historical_error_band_pct": round(band_pct, 2),
            "confidence": confidence,
        }
    result["latest_date"] = latest["date"]
    result["usd_toman"] = latest.get("usd_toman")
    return result


def fx_return_correlation(records):
    """Pearson correlation of daily phone-price and USD returns; requires 10 paired changes."""
    series = build_daily_series(records)
    pairs = []
    for previous, current in zip(series, series[1:]):
        if not previous.get("usd_toman") or not current.get("usd_toman"):
            continue
        if previous["price"] <= 0 or current["price"] <= 0:
            continue
        price_return = current["price"] / previous["price"] - 1
        fx_return = current["usd_toman"] / previous["usd_toman"] - 1
        pairs.append((price_return, fx_return))
    if len(pairs) < 10:
        return {"status": "insufficient_history", "samples": len(pairs), "correlation": None}
    xs, ys = [p[0] for p in pairs], [p[1] for p in pairs]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    vx = sum((x - mx) ** 2 for x in xs)
    vy = sum((y - my) ** 2 for y in ys)
    corr = sum((x - mx) * (y - my) for x, y in pairs) / sqrt(vx * vy) if vx and vy else 0.0
    return {"status": "ok", "samples": len(pairs), "correlation": round(corr, 3)}



def market_factor_correlations(records):
    """Correlate daily phone returns with gold and AED returns; require 10 paired changes."""
    series = build_daily_series(records)
    results = {}
    for key in ("gold18_toman", "aed_toman", "gold_ounce_usd"):
        pairs = []
        for previous, current in zip(series, series[1:]):
            old, new = previous.get(key), current.get(key)
            if old and new and previous["price"] > 0 and current["price"] > 0:
                pairs.append((current["price"] / previous["price"] - 1, new / old - 1))
        if len(pairs) < 10:
            results[key] = {"status": "insufficient_history", "samples": len(pairs), "correlation": None}
            continue
        xs, ys = [p[0] for p in pairs], [p[1] for p in pairs]
        mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
        vx, vy = sum((x - mx) ** 2 for x in xs), sum((y - my) ** 2 for y in ys)
        corr = sum((x - mx) * (y - my) for x, y in pairs) / sqrt(vx * vy) if vx and vy else 0.0
        results[key] = {"status": "ok", "samples": len(pairs), "correlation": round(corr, 3)}
    return results
