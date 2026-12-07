"""International phone-price collection and FX-adjusted lead/lag analysis.

Only exact 8/256 listings are collected. Global prices are normalized to USD.
Exploratory correlations are kept out of purchase decisions unless a chronological
holdout confirms the relationship.
"""
import calendar
import json
import math
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import median

import requests
from bs4 import BeautifulSoup

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; MobilePriceWatch/1.0)", "Accept-Language": "en-US,en;q=0.9"}
FRANKFURTER = "https://api.frankfurter.dev/v1"
SOURCES = {
    "Xiaomi Redmi Note 14S 8/256": {
        "source_id": "magicprices_fr_exact_8_256",
        "url": "https://magicprices.fr/prix/3974213/xiaomi-redmi-note-14s-4g-8-go-256-go-bleu",
        "kind": "magicprices_weekly_eur",
        "currency": "EUR",
    },
    "Xiaomi Redmi Note 15 4G 8/256": {
        "source_id": "hoteudeals_eu",
        "url": "https://www.hoteudeals.com/m/xiaomi-redmi-note-15-4g-150",
        "kind": "hoteudeals_8_256",
        "currency": "EUR",
    },
    "Xiaomi Redmi Note 17 4G Global 8/256": {
        "source_id": "hoteudeals_eu",
        "url": "https://www.hoteudeals.com/m/xiaomi-redmi-note-17-4g-155",
        "kind": "hoteudeals_8_256",
        "currency": "EUR",
    },
    "Honor X7d 4G 8/256": {
        "source_id": "rakhys_sa",
        "url": "https://rakhys.com/en/products/honor-x7d-4g-256gb-8gb-ram-meteor-silver-01KF9KMZBQXBMD43SPTMM8DAGW",
        "kind": "rakhys_sar",
        "currency": "SAR",
    },
}
MONTHS = {name.lower(): number for number, name in enumerate(calendar.month_abbr) if name}
FRENCH_MONTHS = {
    "janvier": 1, "février": 2, "fevrier": 2, "mars": 3, "avril": 4,
    "mai": 5, "juin": 6, "juillet": 7, "août": 8, "aout": 8,
    "septembre": 9, "octobre": 10, "novembre": 11, "décembre": 12,
    "decembre": 12,
}


def _parse_day(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def _pearson(pairs):
    if len(pairs) < 2:
        return None
    xs, ys = [item[0] for item in pairs], [item[1] for item in pairs]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    vx, vy = sum((x - mx) ** 2 for x in xs), sum((y - my) ** 2 for y in ys)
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
    return min(candidates, key=lambda item: (item[0], item[1]))[2]


def build_iran_usd_series(records):
    """Build one daily quality-screened Iranian market observation in USD per model."""
    daily = {}
    for row in records or []:
        if row.get("status") not in {"ok", None}:
            continue
        if (row.get("quality_audit") or {}).get("status") == "rejected":
            continue
        comparison = row.get("source_comparison") or {}
        comparison_status = comparison.get("status") or row.get("source_comparison_status")
        if comparison_status in {"divergence", "model_mismatch_quarantined", "unavailable"}:
            continue

        if comparison_status == "agree":
            price = row.get("consensus_median")
        elif comparison_status == "emalls_only":
            price = row.get("emalls_median")
        elif comparison_status == "mobile_ir_only":
            price = row.get("market_median")
        else:
            # Older records without source-comparison metadata are retained only
            # when they are otherwise successful and contain a market median.
            price = row.get("market_median")

        stamp = row.get("observed_at_iran") or row.get("observed_at_utc") or row.get("observed_at")
        try:
            parsed = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            day = parsed.date()
        except (TypeError, ValueError):
            continue
        fx = row.get("usd_toman")
        if (isinstance(price, bool) or not isinstance(price, (int, float)) or price <= 0
                or isinstance(fx, bool) or not isinstance(fx, (int, float)) or fx <= 0):
            continue
        daily.setdefault(day, []).append(float(price) / float(fx))
    return [{"date": day.isoformat(), "price_usd": median(values)}
            for day, values in sorted(daily.items())]


def correlate_international_prices(iran_series, international_series, max_lag_days=14, min_samples=8, as_of=None):
    """Select a lag on training returns and validate it on a chronological holdout.

    Weekly series test 0/7/14-day lags; monthly series test 0/30/60-day lags.
    Missing observations are never interpolated or forward-filled. Insufficient
    results include point and pairing counts so a short history is diagnosable.
    """
    iran = {}
    for item in iran_series or []:
        day = _parse_day(item.get("date"))
        price = item.get("price_usd")
        if day and isinstance(price, (int, float)) and not isinstance(price, bool) and price > 0:
            iran[day] = float(price)
    global_by_day = {}
    for item in international_series or []:
        day = _parse_day(item.get("date"))
        price = item.get("price_usd")
        if day and isinstance(price, (int, float)) and not isinstance(price, bool) and price > 0:
            global_by_day[day] = float(price)
    global_points = sorted(global_by_day.items())

    required_train = max(6, min_samples)
    required_holdout = 4

    def insufficient(status, note, pair_counts=None):
        pair_counts = pair_counts or {}
        counts = {str(lag): count for lag, count in pair_counts.items()}
        return {
            "status": status,
            "samples": max(pair_counts.values(), default=0),
            "best_lag_days": None,
            "correlation": None,
            "validated_for_decision": False,
            "iran_points": len(iran),
            "international_points": len(global_points),
            "paired_samples_by_lag": counts,
            "required_train_samples": required_train,
            "required_holdout_samples": required_holdout,
            "note": note,
        }

    if as_of is not None and iran and len(global_points) >= 2:
        reference_day = as_of if isinstance(as_of, date) else _parse_day(as_of)
        if reference_day:
            intervals_for_freshness = [
                (b[0] - a[0]).days for a, b in zip(global_points, global_points[1:])
            ]
            median_interval = sorted(intervals_for_freshness)[len(intervals_for_freshness) // 2] if intervals_for_freshness else 0
            monthly_for_freshness = median_interval >= 20
            weekly_for_freshness = 5 <= median_interval < 20
            global_max_age = 60 if monthly_for_freshness else (14 if weekly_for_freshness else 10)
            if (reference_day - global_points[-1][0]).days > global_max_age:
                return insufficient("stale_international_history", "International history is older than its freshness limit.")
            iran_max_age = 14 if (monthly_for_freshness or weekly_for_freshness) else 3
            if (reference_day - max(iran)).days > iran_max_age:
                return insufficient("stale_iran_history", "Iranian history is older than its freshness limit.")

    if len(iran) < 2 or len(global_points) < min_samples + 1:
        return insufficient(
            "insufficient_history",
            "Not enough dated observations before lag pairing and holdout validation.",
        )

    intervals = [(b[0] - a[0]).days for a, b in zip(global_points, global_points[1:])]
    median_interval = sorted(intervals)[len(intervals) // 2] if intervals else 0
    monthly = median_interval >= 20
    weekly = 5 <= median_interval < 20
    tolerance = 15 if monthly else (4 if weekly else 1)
    lag_values = [0, 30, 60] if monthly else ([0, 7, 14] if weekly else list(range(max_lag_days + 1)))
    candidates = []
    pair_counts = {}
    for lag in lag_values:
        pairs = []
        for (old_day, old_global), (new_day, new_global) in zip(global_points, global_points[1:]):
            if new_day <= old_day or old_global <= 0:
                continue
            old_local = _nearest(iran, old_day + timedelta(days=lag), tolerance)
            new_local = _nearest(iran, new_day + timedelta(days=lag), tolerance)
            if old_local is None or new_local is None or old_local <= 0:
                continue
            pairs.append((new_day, new_global / old_global - 1, new_local / old_local - 1))
        pair_counts[lag] = len(pairs)
        train_count = int(len(pairs) * 0.7)
        train, test = pairs[:train_count], pairs[train_count:]
        if len(train) < required_train or len(test) < required_holdout:
            continue
        train_corr = _pearson([(x, y) for _, x, y in train])
        test_corr = _pearson([(x, y) for _, x, y in test])
        if train_corr is None:
            continue
        denominator = sum(x * x for _, x, _ in train)
        beta = sum(x * y for _, x, y in train) / denominator if denominator else None
        candidates.append({
            "lag_days": lag, "samples": len(pairs), "train_samples": len(train),
            "holdout_samples": len(test), "correlation": round(train_corr, 3),
            "holdout_correlation": round(test_corr, 3) if test_corr is not None else None,
            "pass_through_beta": round(beta, 3) if beta is not None else None,
        })
    if not candidates:
        return insufficient(
            "insufficient_history",
            "Not enough paired observations for the required chronological holdout.",
            pair_counts,
        )

    best = max(candidates, key=lambda item: (item["correlation"], item["samples"], -item["lag_days"]))
    holdout = best["holdout_correlation"]
    validated = bool(
        best["correlation"] >= 0.5 and holdout is not None and holdout >= 0.4
        and best["pass_through_beta"] is not None and best["pass_through_beta"] > 0
    )
    recent = global_points[-2:] if monthly else global_points[-min(4 if weekly else 7, len(global_points)):]
    trend = ((recent[-1][1] / recent[0][1] - 1) * 100) if len(recent) >= 2 else None
    return {
        "status": "ok", "best_lag_days": best["lag_days"],
        "samples": best["samples"], "correlation": best["correlation"],
        "holdout_correlation": holdout, "holdout_samples": best["holdout_samples"],
        "pass_through_beta": best["pass_through_beta"],
        "validated_for_decision": validated, "international_trend_pct": round(trend, 2) if trend is not None else None,
        "relationship": "validated_positive" if validated else "not_validated",
        "lags_tested": candidates, "monthly_source": monthly,
        "iran_points": len(iran), "international_points": len(global_points),
        "paired_samples_by_lag": {str(lag): count for lag, count in pair_counts.items()},
        "required_train_samples": required_train, "required_holdout_samples": required_holdout,
        "note": "Correlation is not causation. Decision use requires positive chronological holdout validation.",
    }



def compare_iran_global_price_levels(iran_series, international_series, as_of=None):
    """Compare the USD price level in Iran with the exact global product series.

    The ratio is a relative price index, not a tax/import-cost estimate. Matching
    is frequency-aware, missing observations are never interpolated, and stale
    data is excluded from current-context interpretation.
    """
    iran = {}
    for item in iran_series or []:
        day = _parse_day(item.get("date"))
        price = item.get("price_usd")
        if day and isinstance(price, (int, float)) and not isinstance(price, bool) and price > 0:
            iran[day] = float(price)
    global_prices = {}
    for item in international_series or []:
        day = _parse_day(item.get("date"))
        price = item.get("price_usd")
        if day and isinstance(price, (int, float)) and not isinstance(price, bool) and price > 0:
            global_prices[day] = float(price)

    global_points = sorted(global_prices.items())
    result = {
        "status": "insufficient_history",
        "paired_points": 0,
        "relative_price_ratio": None,
        "relative_ratio_change_pct": None,
        "iran_usd_change_pct": None,
        "global_usd_change_pct": None,
        "divergence_percentage_points": None,
        "decision_eligible": False,
        "note": "Relative price level is descriptive only; it is not an estimate of taxes or import costs.",
    }
    if len(global_points) < 2 or len(iran) < 2:
        return result

    intervals = [(b[0] - a[0]).days for a, b in zip(global_points, global_points[1:])]
    median_interval = sorted(intervals)[len(intervals) // 2] if intervals else 0
    monthly = median_interval >= 20
    weekly = 5 <= median_interval < 20
    tolerance = 15 if monthly else (4 if weekly else 1)
    matches = []
    for day, global_price in global_points:
        local_candidates = [
            (abs((local_day - day).days), local_day, local_price)
            for local_day, local_price in iran.items()
            if abs((local_day - day).days) <= tolerance
        ]
        if not local_candidates:
            continue
        _, local_day, local_price = min(local_candidates, key=lambda item: (item[0], item[1]))
        matches.append({
            "date": day.isoformat(),
            "iran_date": local_day.isoformat(),
            "iran_price_usd": local_price,
            "global_price_usd": global_price,
            "relative_price_ratio": local_price / global_price,
        })

    result["paired_points"] = len(matches)
    result["iran_points"] = len(iran)
    result["international_points"] = len(global_points)
    result["tolerance_days"] = tolerance
    result["frequency"] = "monthly" if monthly else "weekly" if weekly else "daily"
    if len(matches) < 4:
        result["note"] = "At least four date-matched observations are required; no interpolation was used."
        return result

    window_size = min(3, len(matches) // 2)
    first_window = matches[:window_size]
    last_window = matches[-window_size:]
    first_ratio = median(item["relative_price_ratio"] for item in first_window)
    last_ratio = median(item["relative_price_ratio"] for item in last_window)
    first_iran = median(item["iran_price_usd"] for item in first_window)
    last_iran = median(item["iran_price_usd"] for item in last_window)
    first_global = median(item["global_price_usd"] for item in first_window)
    last_global = median(item["global_price_usd"] for item in last_window)

    ratio_change = (last_ratio / first_ratio - 1) * 100 if first_ratio else None
    iran_change = (last_iran / first_iran - 1) * 100 if first_iran else None
    global_change = (last_global / first_global - 1) * 100 if first_global else None

    latest_day = global_points[-1][0]
    if as_of is not None:
        reference_day = as_of if isinstance(as_of, date) else _parse_day(as_of)
        if reference_day:
            max_global_age = 60 if monthly else 14 if weekly else 3
            max_iran_age = 14 if (monthly or weekly) else 3
            global_age = (reference_day - latest_day).days
            iran_age = (reference_day - max(iran)).days
            result["global_age_days"] = global_age
            result["iran_age_days"] = iran_age
            if global_age < 0 or iran_age < 0 or global_age > max_global_age or iran_age > max_iran_age:
                result.update({
                    "status": "stale_history",
                    "relative_ratio_change_pct": round(ratio_change, 2) if ratio_change is not None else None,
                    "iran_usd_change_pct": round(iran_change, 2) if iran_change is not None else None,
                    "global_usd_change_pct": round(global_change, 2) if global_change is not None else None,
                    "divergence_percentage_points": round(iran_change - global_change, 2) if iran_change is not None and global_change is not None else None,
                    "latest_relative_price_ratio": round(last_ratio, 4),
                    "matched_date_range": [matches[0]["date"], matches[-1]["date"]],
                    "note": "Historical comparison only: at least one series is stale for current-market interpretation.",
                })
                return result

    result.update({
        "status": "ok",
        "latest_relative_price_ratio": round(last_ratio, 4),
        "relative_price_ratio": round(last_ratio, 4),
        "relative_ratio_change_pct": round(ratio_change, 2) if ratio_change is not None else None,
        "iran_usd_change_pct": round(iran_change, 2) if iran_change is not None else None,
        "global_usd_change_pct": round(global_change, 2) if global_change is not None else None,
        "divergence_percentage_points": round(iran_change - global_change, 2) if iran_change is not None and global_change is not None else None,
        "matched_date_range": [matches[0]["date"], matches[-1]["date"]],
        "decision_eligible": False,
        "note": "The ratio compares Iranian market USD prices with the exact global listing; it is not a tax/import-cost estimate and does not affect buy alerts.",
    })
    return result


def build_iran_toman_market_series(records):
    """Build daily quality-screened multi-seller Iranian market prices in Toman."""
    daily = {}
    for row in records or []:
        if row.get("status") != "ok":
            continue
        if (row.get("quality_audit") or {}).get("status") == "rejected":
            continue
        comparison = row.get("source_comparison") or {}
        comparison_status = comparison.get("status") or row.get("source_comparison_status")
        if comparison_status in {"divergence", "model_mismatch_quarantined", "unavailable"}:
            continue
        if comparison_status == "agree":
            price = row.get("consensus_median")
        elif comparison_status == "emalls_only":
            price = row.get("emalls_median")
        elif comparison_status == "mobile_ir_only":
            price = row.get("market_median")
        else:
            price = row.get("market_median")
        stamp = row.get("observed_at_iran") or row.get("observed_at_utc") or row.get("observed_at")
        try:
            parsed = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
            day = parsed.date()
        except (TypeError, ValueError):
            continue
        if isinstance(price, bool) or not isinstance(price, (int, float)) or price <= 0:
            continue
        daily.setdefault(day, []).append(float(price))
    return [
        {"date": day.isoformat(), "price_toman": median(values),
         "source_scope": "multi_seller_market_median"}
        for day, values in sorted(daily.items())
    ]


def build_iran_toman_benchmark_series(external_history, name):
    """Return exact-capacity dated Toman snapshots, explicitly scoped to one marketplace."""
    product = next((item for item in (external_history or {}).get("products", [])
                    if item.get("watchlist_name") == name and item.get("capacity") == "8/256"), None)
    if not product:
        return []
    output = []
    for date_text, price_toman in product.get("series", []):
        day = jalali_to_gregorian(date_text)
        if day and isinstance(price_toman, (int, float)) and not isinstance(price_toman, bool) and price_toman > 0:
            output.append({
                "date": day.isoformat(), "price_toman": float(price_toman),
                "source_scope": "single_marketplace_benchmark",
                "source_id": product.get("source_id"),
                "source_url": product.get("source_url"),
            })
    return sorted(output, key=lambda item: item["date"])


def decompose_iran_phone_price_changes(local_toman_series, fx_series, international_usd_series, as_of=None):
    """Exactly decompose local Toman price changes into FX, global-device and local residual.

    Uses log returns so the three components add exactly:
    Δln(local Toman price) = Δln(USD/Toman FX) + Δln(global USD price) + residual.
    The residual is not a causal estimate; it includes domestic pricing, taxes,
    supply/demand, source differences and measurement noise.
    """
    local = {}
    for item in local_toman_series or []:
        day = _parse_day(item.get("date"))
        price = item.get("price_toman")
        if day and isinstance(price, (int, float)) and not isinstance(price, bool) and price > 0:
            local[day] = {**item, "price_toman": float(price)}
    fx = {}
    for item in fx_series or []:
        day = _parse_day(item.get("date"))
        rate = item.get("price_toman")
        if day and isinstance(rate, (int, float)) and not isinstance(rate, bool) and rate > 0:
            fx[day] = float(rate)
    global_prices = {}
    for item in international_usd_series or []:
        day = _parse_day(item.get("date"))
        price = item.get("price_usd")
        if day and isinstance(price, (int, float)) and not isinstance(price, bool) and price > 0:
            global_prices[day] = float(price)

    global_points = sorted(global_prices.items())
    intervals = [(b[0] - a[0]).days for a, b in zip(global_points, global_points[1:])]
    median_interval = sorted(intervals)[len(intervals) // 2] if intervals else 0
    monthly = median_interval >= 20
    weekly = 5 <= median_interval < 20
    tolerance = 15 if monthly else 4 if weekly else 1
    frequency = "monthly" if monthly else "weekly" if weekly else "daily"

    paired = []
    used_local_days = set()
    for global_day, global_price in global_points:
        candidates = sorted(
            ((abs((day - global_day).days), day, item)
             for day, item in local.items()
             if day not in used_local_days and abs((day - global_day).days) <= tolerance),
            key=lambda value: (value[0], value[1]),
        )
        if not candidates:
            continue
        _, local_day, local_item = candidates[0]
        fx_rate = _nearest(fx, local_day, tolerance_days=1)
        if fx_rate is None:
            continue
        used_local_days.add(local_day)
        paired.append({
            "date": global_day.isoformat(),
            "local_date": local_day.isoformat(),
            "local_price_toman": local_item["price_toman"],
            "fx_toman_per_usd": fx_rate,
            "global_price_usd": global_price,
        })

    result = {
        "status": "insufficient_history",
        "frequency": frequency,
        "pairing_tolerance_days": tolerance,
        "local_points": len(local),
        "fx_points": len(fx),
        "international_points": len(global_points),
        "paired_points": len(paired),
        "intervals": 0,
        "components_log_pct": None,
        "decision_eligible": False,
        "source_scope": next((item.get("source_scope") for item in local_toman_series or [] if item.get("source_scope")), "unspecified"),
        "note": "At least five unique date-matched observations are required; no interpolation or point reuse is allowed.",
    }
    if len(paired) < 5:
        return result

    components = []
    for previous, current in zip(paired, paired[1:]):
        def log_change(old, new):
            return 100 * math.log(new / old)
        local_change = log_change(previous["local_price_toman"], current["local_price_toman"])
        fx_change = log_change(previous["fx_toman_per_usd"], current["fx_toman_per_usd"])
        global_change = log_change(previous["global_price_usd"], current["global_price_usd"])
        components.append({
            "from": previous["date"],
            "to": current["date"],
            "local_price_log_pct": local_change,
            "fx_log_pct": fx_change,
            "global_phone_log_pct": global_change,
            "domestic_residual_log_pct": local_change - fx_change - global_change,
        })

    totals = {
        key: sum(item[key] for item in components)
        for key in ("local_price_log_pct", "fx_log_pct", "global_phone_log_pct", "domestic_residual_log_pct")
    }
    result.update({
        "status": "ok",
        "intervals": len(components),
        "matched_date_range": [paired[0]["date"], paired[-1]["date"]],
        "components_log_pct": {key: round(value, 3) for key, value in totals.items()},
        "observed_local_price_change_pct": round((math.exp(totals["local_price_log_pct"] / 100) - 1) * 100, 2),
        "fx_contribution_pct_points": round(totals["fx_log_pct"], 2),
        "global_phone_contribution_pct_points": round(totals["global_phone_log_pct"], 2),
        "domestic_residual_pct_points": round(totals["domestic_residual_log_pct"], 2),
        "last_interval": {key: round(value, 3) if isinstance(value, float) else value for key, value in components[-1].items()},
        "decision_eligible": False,
        "note": "Exact log-change accounting decomposition, not causal attribution. Domestic residual includes all unmodelled local effects and source noise.",
    })
    if as_of is not None:
        reference_day = as_of if isinstance(as_of, date) else _parse_day(as_of)
        if reference_day:
            global_age = (reference_day - global_points[-1][0]).days if global_points else None
            local_latest = max(item["date"] for item in local_toman_series if item.get("date"))
            local_age = (reference_day - _parse_day(local_latest)).days
            fx_latest = max(fx) if fx else None
            fx_age = (reference_day - fx_latest).days if fx_latest else None
            max_age = 60 if monthly else 14 if weekly else 3
            result["global_age_days"] = global_age
            result["local_age_days"] = local_age
            result["fx_age_days"] = fx_age
            if (global_age is None or local_age is None or fx_age is None
                    or global_age < 0 or local_age < 0 or fx_age < 0
                    or global_age > max_age or local_age > max_age or fx_age > 3):
                result["status"] = "stale_history"
                result["note"] = "Historical decomposition only: at least one price series is stale for current-market interpretation."
    return result

def parse_magicprices_monthly(text):
    """Parse dated EUR observations from the exact MagicPrices 4G 8/256 page."""
    value = str(text or "").lower()
    if not all(token in value for token in ("redmi note 14s", "8 go", "256 go", "4g")):
        return []
    pattern = re.compile(
        r"(\d{1,2})\s+(janvier|février|fevrier|mars|avril|mai|juin|juillet|août|aout|"
        r"septembre|octobre|novembre|décembre|decembre)\s+(20\d{2})\s+([\d.,]+)\s*€",
        re.I,
    )
    rows = []
    for day_text, month_text, year_text, price_text in pattern.findall(value):
        try:
            month = FRENCH_MONTHS[month_text.lower()]
            day = date(int(year_text), month, int(day_text))
            price = float(price_text.replace(",", "."))
        except (KeyError, ValueError):
            continue
        if 50 <= price <= 1500:
            rows.append({"date": day.isoformat(), "price_source": price, "currency": "EUR"})
    unique = {row["date"]: row for row in rows}
    return [unique[key] for key in sorted(unique)]


def parse_nedostavka_monthly(text):
    """Parse exact Redmi Note 14S 8/256 monthly median prices in CHF."""
    rows = []
    lines = [line.strip() for line in str(text).splitlines() if line.strip()]
    index = 0
    while index < len(lines):
        match = re.fullmatch(r"([A-Z][a-z]{2})\s+(20\d{2})", lines[index])
        if match:
            month, year = match.groups()
            month_number = MONTHS.get(month.lower())
            values = []
            for candidate in lines[index + 1:index + 4]:
                number = re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", candidate.replace(",", ""))
                if number:
                    values.append(float(candidate.replace(",", "")))
            if month_number and values:
                day = calendar.monthrange(int(year), month_number)[1]
                rows.append({"date": date(int(year), month_number, day).isoformat(),
                             "price_source": values[0], "currency": "CHF"})
        else:
            pipe_match = re.search(r"\b([A-Z][a-z]{2})\s+(20\d{2})\s*\|\s*([\d.]+)\s*\|", lines[index])
            if pipe_match:
                month, year, median_chf = pipe_match.groups()
                month_number = MONTHS.get(month.lower())
                if month_number:
                    day = calendar.monthrange(int(year), month_number)[1]
                    rows.append({"date": date(int(year), month_number, day).isoformat(),
                                 "price_source": float(median_chf), "currency": "CHF"})
        index += 1
    unique = {item["date"]: item for item in rows}
    return sorted(unique.values(), key=lambda item: item["date"])


def parse_hoteudeals_exact_offer(text):
    """Extract only a price adjacent to an explicitly named 8GB/256GB offer."""
    lines = [re.sub(r"\s+", " ", line).strip() for line in str(text).splitlines()]
    prices = []
    exact = re.compile(r"(?:8\s*GB\s*\+\s*256\s*GB|8\s*GB\s*/\s*256\s*GB|8GB\s*/\s*256GB|8\s*/\s*256)", re.I)
    for index, line in enumerate(lines):
        if not exact.search(line):
            continue
        context = " ".join(lines[index:index + 7])
        if not re.search(r"\bIn stock\b|\bLowest price in Europe\b", context, re.I):
            continue
        match = re.search(r"€\s*([\d.,]+)", context)
        if match:
            raw = match.group(1).replace(".", "").replace(",", ".") if "," in match.group(1) else match.group(1)
            try:
                price = float(raw)
            except ValueError:
                continue
            if 50 <= price <= 1500:
                prices.append(price)
    return min(prices) if prices else None


def parse_rakhys_history(text):
    """Parse dated low/current price snapshots for exact Honor X7d 4G 8/256 in SAR."""
    value = str(text)
    if not re.search(r"Honor X7d - 4G - 256GB - 8GB RAM", value, re.I):
        return []
    rows = []
    patterns = [
        (r"Lowest Price \(Last 6 months\)\s+([\d,.]+)\s+Extra\s*-\s*(20\d{2}/\d{2}/\d{2})", "six_month_low"),
        (r"Lowest Price Now\s+([\d,.]+)\s+Jarir\s*-\s*(20\d{2}/\d{2}/\d{2})", "latest_listed_low"),
    ]
    for pattern, metric in patterns:
        match = re.search(pattern, value, re.I | re.S)
        if not match:
            continue
        price, day_text = match.groups()
        try:
            day = date.fromisoformat(day_text.replace("/", "-"))
            amount = float(price.replace(",", ""))
        except (ValueError, TypeError):
            continue
        if 100 <= amount <= 3000:
            rows.append({"date": day.isoformat(), "price_source": amount,
                         "currency": "SAR", "metric": metric})
    return rows


def jalali_to_gregorian(value):
    """Convert YYYY-MM-DD Jalali dates used in local price archives to Gregorian."""
    try:
        jy, jm, jd = [int(part) for part in str(value).replace("/", "-").split("-")]
        if not (1 <= jm <= 12 and 1 <= jd <= 31):
            return None
        jy += 1595
        days = -355668 + 365 * jy + (jy // 33) * 8 + ((jy % 33 + 3) // 4) + jd
        days += (jm - 1) * 31 if jm <= 6 else (jm - 7) * 30 + 186
        gy = 400 * (days // 146097)
        days %= 146097
        if days > 36524:
            gy += 100 * ((days - 1) // 36524)
            days = (days - 1) % 36524
            if days >= 365:
                days += 1
        gy += 4 * (days // 1461)
        days %= 1461
        if days > 365:
            gy += (days - 1) // 365
            days = (days - 1) % 365
        gd = days + 1
        leap = (gy % 4 == 0 and gy % 100 != 0) or gy % 400 == 0
        month_days = [31, 29 if leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
        gm = 1
        while gm <= 12 and gd > month_days[gm - 1]:
            gd -= month_days[gm - 1]
            gm += 1
        return date(gy, gm, gd) if gm <= 12 else None
    except (TypeError, ValueError):
        return None


def build_iran_benchmark_usd_series(external_history, fx_series, name):
    """Convert verified historical Iran product snapshots to USD using same-day free-market FX.

    This is an explicitly single-marketplace benchmark, not a market-wide median.
    FX matching is limited to the same date or one adjacent calendar day.
    """
    product = next((item for item in (external_history or {}).get("products", [])
                    if item.get("watchlist_name") == name and item.get("capacity") == "8/256"), None)
    if not product:
        return []
    fx = {}
    for item in fx_series or []:
        day = _parse_day(item.get("date"))
        rate = item.get("price_toman")
        if day and isinstance(rate, (int, float)) and rate > 0:
            fx[day] = float(rate)
    output = []
    for date_text, price_toman in product.get("series", []):
        day = jalali_to_gregorian(date_text)
        if not day or not isinstance(price_toman, (int, float)) or price_toman <= 0:
            continue
        rate = _nearest(fx, day, tolerance_days=1)
        if rate:
            output.append({"date": day.isoformat(), "price_usd": round(float(price_toman) / rate, 4),
                           "iran_source_id": product.get("source_id") or product.get("marketplace"),
                           "iran_source_url": product.get("source_url"),
                           "iran_series_scope": "single_marketplace_benchmark"})
    return sorted(output, key=lambda item: item["date"])


def fetch_iran_usd_toman_series():
    """Fetch daily free-market USD/Toman closes from the public TGJU-derived JSON archive."""
    url = "https://raw.githubusercontent.com/iran-market/iran-market.github.io/main/data/history/USD_IRR_FREE.json"
    response = requests.get(url, headers=HEADERS, timeout=25)
    response.raise_for_status()
    payload = response.json()
    rows = []
    for item in payload.get("data", []):
        day = _parse_day(item.get("t_tehran") or item.get("t"))
        close = item.get("close")
        if day and isinstance(close, (int, float)) and close > 0:
            rows.append({"date": day.isoformat(), "price_toman": float(close),
                         "source_id": "iran_market_tgju_daily"})
    return rows[-240:]


def parse_brandat_exact_offer(text):
    """Read current AED quote only from the exact 4G 8GB/256GB product page."""
    value = str(text)
    if not re.search(r"HONOR X7d 4G Smartphone, 8GB RAM 256GB ROM", value, re.I):
        return None
    match = re.search(r"Amazon Price\s*AED\s*([\d,.]+)", value, re.I)
    if not match:
        match = re.search(r"Amazon Price.{0,80}?AED\s*([\d,.]+)", value, re.I | re.S)
    if not match:
        return None
    try:
        price = float(match.group(1).replace(",", ""))
    except ValueError:
        return None
    date_match = re.search(r"Price last updated:\s*(\d{1,2})\s+([A-Z][a-z]{2})\s+(20\d{2})", value)
    observed = None
    if date_match:
        day, month, year = date_match.groups()
        month_number = MONTHS.get(month.lower())
        if month_number:
            observed = date(int(year), month_number, int(day)).isoformat()
    return {"price_source": price, "currency": "AED", "date": observed}


def _get_text(url):
    response = requests.get(url, headers=HEADERS, timeout=20)
    response.raise_for_status()
    return BeautifulSoup(response.text, "html.parser").get_text("\n", strip=True)


def _fx_rates(base, start, end):
    url = f"{FRANKFURTER}/{start}..{end}"
    response = requests.get(url, params={"base": base, "symbols": "USD"}, headers=HEADERS, timeout=20)
    response.raise_for_status()
    return response.json().get("rates", {})


def collect_international_history(path, now=None):
    """Refresh international prices and the daily Iranian USD/Toman backfill."""
    now = now or datetime.now(timezone.utc)
    path = Path(path)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        payload = {"schema_version": 1, "products": []}
    by_name = {item.get("watchlist_name"): item for item in payload.get("products", [])}
    today = now.date()

    fx_last = payload.get("iran_fx_last_fetch_at_utc")
    try:
        fx_last_dt = datetime.fromisoformat(str(fx_last).replace("Z", "+00:00")) if fx_last else None
        if fx_last_dt and fx_last_dt.tzinfo is None:
            fx_last_dt = fx_last_dt.replace(tzinfo=timezone.utc)
        fx_age = (now - fx_last_dt.astimezone(timezone.utc)).total_seconds() / 3600 if fx_last_dt else None
    except (TypeError, ValueError):
        fx_age = None
    if fx_age is None or fx_age >= 20 or not payload.get("iran_usd_toman_series"):
        try:
            payload["iran_usd_toman_series"] = fetch_iran_usd_toman_series()
            payload["iran_fx_last_fetch_status"] = "ok"
        except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
            payload["iran_fx_last_fetch_status"] = "source_unavailable"
            payload["iran_fx_last_fetch_error"] = str(exc)[:240]
        payload["iran_fx_last_fetch_at_utc"] = now.isoformat()

    for name, config in SOURCES.items():
        existing = by_name.get(name, {
            "watchlist_name": name, "capacity": "8/256", "series": [],
        })
        source_changed = (
            existing.get("source_id") not in (None, config["source_id"])
            or existing.get("source_url") not in (None, config["url"])
        )
        if source_changed:
            # A changed endpoint must be tried immediately; never inherit the old
            # endpoint's retry cooldown or stale error status.
            existing.pop("last_fetch_at_utc", None)
            existing.pop("last_fetch_error", None)
            existing.pop("source_fetch_note", None)
            # Do not blend observations from the previous retailer/country with
            # the replacement source, even though both are USD-normalized.
            existing["series"] = []
            existing["last_fetch_status"] = "source_changed_retry_pending"
        existing.update({
            "source_id": config["source_id"], "source_url": config["url"],
            "currency": config["currency"], "capacity": "8/256",
        })
        series = existing.setdefault("series", [])
        # Purge the earlier unverified bootstrap points; only source-parsed,
        # dated observations are admissible.
        series[:] = [
            point for point in series
            if point.get("data_status") != "public_monthly_history_backfill"
        ]
        last_date = max((_parse_day(point.get("date")) for point in series if _parse_day(point.get("date"))), default=None)
        last_fetch = existing.get("last_fetch_at_utc")
        try:
            last_fetch_dt = datetime.fromisoformat(str(last_fetch).replace("Z", "+00:00")) if last_fetch else None
            if last_fetch_dt and last_fetch_dt.tzinfo is None:
                last_fetch_dt = last_fetch_dt.replace(tzinfo=timezone.utc)
            fetch_age_hours = (now - last_fetch_dt.astimezone(timezone.utc)).total_seconds() / 3600 if last_fetch_dt else None
        except (TypeError, ValueError):
            fetch_age_hours = None
        retry_hours = 0.5 if existing.get("last_fetch_status") == "source_unavailable" else 20
        if fetch_age_hours is not None and fetch_age_hours < retry_hours:
            by_name[name] = existing
            continue
        if not source_changed and last_date and (today - last_date).days < (30 if config["kind"] == "monthly_chf" else 1):
            by_name[name] = existing
            continue

        source_error = None
        try:
            text = _get_text(config["url"])
        except requests.RequestException as exc:
            text = None
            source_error = str(exc)[:240]

        new_points = []
        try:
            if config["kind"] == "monthly_chf":
                monthly = parse_nedostavka_monthly(text) if text else []
                if monthly:
                    rates = _fx_rates("CHF", min(p["date"] for p in monthly), max(p["date"] for p in monthly))
                    for point in monthly:
                        point_day = date.fromisoformat(point["date"])
                        rate = rates.get(point["date"], {}).get("USD")
                        if not rate:
                            candidates = [
                                (abs((date.fromisoformat(rate_day) - point_day).days), rate_day, values.get("USD"))
                                for rate_day, values in rates.items()
                                if values.get("USD") and date.fromisoformat(rate_day) <= point_day
                                and (point_day - date.fromisoformat(rate_day)).days <= 4
                            ]
                            if candidates:
                                rate = min(candidates)[2]
                        if rate:
                            new_points.append({
                                "date": point["date"], "price_usd": round(point["price_source"] * rate, 4),
                                "source_price": point["price_source"], "source_currency": "CHF",
                                "data_status": "source_table",
                            })
                existing["last_fetch_status"] = "ok" if new_points else "no_new_verified_observation"
            elif config["kind"] == "magicprices_weekly_eur":
                monthly = parse_magicprices_monthly(text) if text else []
                if monthly:
                    rates = _fx_rates("EUR", min(p["date"] for p in monthly), max(p["date"] for p in monthly))
                    for point in monthly:
                        rate = rates.get(point["date"], {}).get("USD")
                        if not rate:
                            candidates = [
                                (abs((date.fromisoformat(rate_day) - date.fromisoformat(point["date"])).days),
                                 rate_day, values.get("USD"))
                                for rate_day, values in rates.items()
                                if values.get("USD") and date.fromisoformat(rate_day) <= date.fromisoformat(point["date"])
                                and (date.fromisoformat(point["date"]) - date.fromisoformat(rate_day)).days <= 4
                            ]
                            if candidates:
                                rate = min(candidates)[2]
                        if rate:
                            new_points.append({
                                "date": point["date"], "price_usd": round(point["price_source"] * rate, 4),
                                "source_price": point["price_source"], "source_currency": "EUR",
                                "data_status": "source_table",
                            })
                existing["last_fetch_status"] = "ok" if new_points else "no_new_verified_observation"
            elif config["kind"] == "hoteudeals_8_256":
                price = parse_hoteudeals_exact_offer(text) if text else None
                if price:
                    rate = requests.get(
                        f"{FRANKFURTER}/latest", params={"base": "EUR", "symbols": "USD"},
                        headers=HEADERS, timeout=15,
                    ).json().get("rates", {}).get("USD")
                    if rate:
                        new_points.append({"date": today.isoformat(), "price_usd": round(price * rate, 4),
                            "source_price": price, "source_currency": "EUR"})
                existing["last_fetch_status"] = "ok" if new_points else "no_new_verified_observation"
            elif config["kind"] == "rakhys_sar":
                for point in parse_rakhys_history(text) if text else []:
                    new_points.append({
                        "date": point["date"], "price_usd": round(point["price_source"] / 3.75, 4),
                        "source_price": point["price_source"], "source_currency": "SAR",
                        "metric": point.get("metric"),
                    })
                existing["last_fetch_status"] = "ok" if new_points else "no_new_verified_observation"
            elif config["kind"] == "brandat_aed":
                point = parse_brandat_exact_offer(text) if text else None
                if point and point.get("date") and 0 <= (today - date.fromisoformat(point["date"])).days <= 7:
                    new_points.append({"date": point["date"], "price_usd": round(point["price_source"] / 3.6725, 4),
                        "source_price": point["price_source"], "source_currency": "AED"})
                existing["last_fetch_status"] = "ok" if new_points else "no_new_verified_observation"

            known = {item.get("date") for item in series}
            for point in new_points:
                if point["date"] not in known:
                    series.append({**point, "source_id": config["source_id"], "source_url": config["url"]})
            series.sort(key=lambda item: item.get("date", ""))
            if source_error:
                existing["last_fetch_status"] = "source_unavailable"
                existing["last_fetch_error"] = source_error
            else:
                existing.pop("last_fetch_error", None)
                existing.pop("source_fetch_note", None)
            existing["last_fetch_at_utc"] = now.isoformat()
        except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
            existing["last_fetch_status"] = "source_unavailable"
            existing["last_fetch_error"] = str(exc)[:240]
            existing["last_fetch_at_utc"] = now.isoformat()
        by_name[name] = existing

    payload["schema_version"] = 1
    payload["updated_at_utc"] = now.isoformat()
    payload["products"] = sorted(by_name.values(), key=lambda item: item.get("watchlist_name", ""))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return payload
