"""Leakage-safe daily forecasts and walk-forward validation (standard library only)."""
from datetime import date, datetime
from math import sqrt
from statistics import median


def _day(record):
    value = record.get("observed_at_iran") or record.get("observed_at_utc") or record.get("observed_at")
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.date()
    except (TypeError, ValueError):
        return None


def build_daily_series(records):
    """Collapse frequent observations to one robust daily point per phone."""
    grouped = {}
    for item in records:
        if "forecast_price" in item:
            price = item.get("forecast_price")
        elif "consensus_median" in item:
            price = item.get("consensus_median")
        else:
            price = item.get("market_median")
        if not price or item.get("status") not in {"ok", "source_divergence"}:
            continue
        day = _day(item)
        if day is None:
            continue
        grouped.setdefault(day, []).append(item)

    series = []
    for day, rows in sorted(grouped.items()):
        prices = [float((r.get("consensus_median") or r.get("market_median"))) for r in rows]
        fx = [float(r["usd_toman"]) for r in rows if r.get("usd_toman")]
        series.append({
            "date": day.isoformat(),
            "day": day,
            "price": float(median(prices)),
            "usd_toman": float(median(fx)) if fx else None,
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
    if not actual_predicted:
        return None
    return sum(abs(pred - actual) / actual for actual, pred in actual_predicted if actual) / len(actual_predicted) * 100


def _walk_forward(series, horizon):
    pairs = []
    min_train = 7
    for i in range(min_train - 1, len(series)):
        base = series[i]
        target = None
        for candidate in series[i + 1:]:
            delta = (candidate["day"] - base["day"]).days
            if horizon - 0.5 <= delta <= horizon + 1.5:
                target = candidate
                break
            if delta > horizon + 1.5:
                break
        if target is None:
            continue
        training = series[max(0, i - 13): i + 1]
        fit = _fit(training)
        if not fit:
            continue
        pred = _predict(fit, target["day"])
        pairs.append((target["price"], pred, base["price"]))
    return pairs


def forecast_horizons(records):
    series = build_daily_series(records)
    result = {"daily_points": len(series), "forecasts": {}}
    if not series:
        return result

    latest = series[-1]
    for horizon in (1, 3, 7):
        pairs = _walk_forward(series, horizon)
        model_mape = _mape([(a, p) for a, p, _ in pairs])
        naive_mape = _mape([(a, n) for a, _, n in pairs])
        if len(series) < 8 or len(pairs) < 3:
            result["forecasts"][str(horizon)] = {
                "status": "insufficient_history",
                "backtest_samples": len(pairs),
                "backtest_mape_pct": round(model_mape, 2) if model_mape is not None else None,
                "naive_mape_pct": round(naive_mape, 2) if naive_mape is not None else None,
            }
            continue

        training = series[-14:]
        fit = _fit(training)
        target_day = latest["day"] + __import__("datetime").timedelta(days=horizon)
        regression_price = _predict(fit, target_day)
        use_regression = model_mape is not None and (naive_mape is None or model_mape < naive_mape)
        predicted = regression_price if use_regression else latest["price"]
        # Prediction band is an empirical residual band, not a guaranteed confidence interval.
        band = max(fit["rmse"] * 1.96, latest["price"] * 0.005)
        low, high = max(1, predicted - band), predicted + band
        chosen_mape = model_mape if use_regression else naive_mape
        confidence = "low"
        if chosen_mape is not None and chosen_mape < 1.5 and len(series) >= 20:
            confidence = "high"
        elif chosen_mape is not None and chosen_mape < 4 and len(series) >= 12:
            confidence = "medium"
        result["forecasts"][str(horizon)] = {
            "status": "ok",
            "method": "linear_trend" if use_regression else "naive_last_price",
            "predicted_price": round(predicted),
            "lower": round(low),
            "upper": round(high),
            "backtest_samples": len(pairs),
            "backtest_mape_pct": round(model_mape, 2) if model_mape is not None else None,
            "naive_mape_pct": round(naive_mape, 2) if naive_mape is not None else None,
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
