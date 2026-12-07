"""Cross-market phone price pass-through analysis.

International prices must be exact-model, exact-capacity, new-device observations
already converted to USD. Iranian prices are converted to USD with the observed
same-day USD/Toman quote, separating FX translation from local-market repricing.
"""
from datetime import date, timedelta


def _parse_day(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def _pearson(pairs):
    if len(pairs) < 2:
        return None
    xs = [item[0] for item in pairs]
    ys = [item[1] for item in pairs]
    mx = sum(xs) / len(xs)
    my = sum(ys) / len(ys)
    vx = sum((x - mx) ** 2 for x in xs)
    vy = sum((y - my) ** 2 for y in ys)
    if not vx or not vy:
        return None
    return sum((x - mx) * (y - my) for x, y in pairs) / (vx * vy) ** 0.5


def _nearest(values, target, tolerance_days=1):
    candidates = [
        (abs((day - target).days), day, value)
        for day, value in values.items()
        if abs((day - target).days) <= tolerance_days
    ]
    if not candidates:
        return None
    _, _, value = min(candidates, key=lambda item: (item[0], item[1]))
    return value


def correlate_international_prices(iran_series, international_series, max_lag_days=14, min_samples=8):
    """Measure whether global USD price moves lead Iranian local-price-in-USD moves.

    Each pair compares a global price change between two dated observations with
    the Iranian USD-equivalent price change over the same interval shifted by
    0..max_lag_days. No forward-fill/interpolation is used; local endpoints must
    have observations within one calendar day.
    """
    iran = {}
    for item in iran_series or []:
        day = _parse_day(item.get("date"))
        price = item.get("price")
        usd_toman = item.get("usd_toman")
        if day and isinstance(price, (int, float)) and price > 0 and isinstance(usd_toman, (int, float)) and usd_toman > 0:
            iran[day] = float(price) / float(usd_toman)

    global_points = []
    for item in international_series or []:
        day = _parse_day(item.get("date"))
        price_usd = item.get("price_usd")
        if day and isinstance(price_usd, (int, float)) and price_usd > 0:
            global_points.append((day, float(price_usd)))
    global_points.sort()
    if len(iran) < 2 or len(global_points) < min_samples + 1:
        return {"status": "insufficient_history", "samples": 0, "best_lag_days": None, "correlation": None}

    lag_results = []
    for lag in range(max_lag_days + 1):
        pairs = []
        for (old_day, old_global), (new_day, new_global) in zip(global_points, global_points[1:]):
            if new_day <= old_day or old_global <= 0:
                continue
            old_local = _nearest(iran, old_day + timedelta(days=lag))
            new_local = _nearest(iran, new_day + timedelta(days=lag))
            if old_local is None or new_local is None or old_local <= 0:
                continue
            global_return = new_global / old_global - 1
            local_return = new_local / old_local - 1
            pairs.append((global_return, local_return))
        corr = _pearson(pairs) if len(pairs) >= min_samples else None
        if corr is not None:
            denom = sum(global_return ** 2 for global_return, _ in pairs)
            beta = (sum(global_return * local_return for global_return, local_return in pairs) / denom) if denom else None
            lag_results.append({
                "lag_days": lag, "samples": len(pairs),
                "correlation": round(corr, 3),
                "pass_through_beta": round(beta, 3) if beta is not None else None,
            })

    if not lag_results:
        return {
            "status": "insufficient_history", "samples": 0,
            "best_lag_days": None, "correlation": None,
            "note": "At least the configured number of dated, aligned return pairs is required.",
        }
    best = max(lag_results, key=lambda item: (item["correlation"], item["samples"], -item["lag_days"]))
    strength = "strong" if best["correlation"] >= 0.7 else "moderate" if best["correlation"] >= 0.4 else "weak_or_no_clear_link"
    return {
        "status": "ok", "best_lag_days": best["lag_days"],
        "samples": best["samples"], "correlation": best["correlation"],
        "pass_through_beta": best["pass_through_beta"],
        "relationship": strength, "lags_tested": lag_results,
        "local_series_currency": "USD_equivalent_from_Toman",
        "international_series_currency": "USD",
        "note": "Exploratory lead-lag correlation, not causation. It must not affect buy decisions until out-of-sample predictive value is validated.",
    }
