"""Print independent historical benchmarks and cross-market diagnostics."""
import json
from datetime import datetime, timezone
from pathlib import Path

from external_history import build_benchmark_summary, load_external_history, walk_forward_observation_backtest
from international_market import (
    build_iran_benchmark_usd_series,
    build_iran_usd_series,
    build_iran_toman_market_series,
    build_iran_toman_benchmark_series,
    decompose_iran_phone_price_changes,
    correlate_international_prices,
)

ROOT = Path(__file__).parent
HISTORY_FILE = ROOT / "data" / "history.json"
INTERNATIONAL_FILE = ROOT / "data" / "international_history.json"


def latest_market_prices(history):
    latest_rows = {}
    for row in history:
        stamp = str(row.get("observed_at_utc") or row.get("observed_at") or "")
        name = row.get("name")
        if name and (name not in latest_rows or stamp > latest_rows[name][0]):
            latest_rows[name] = (stamp, row)

    latest = {}
    for name, (_, row) in latest_rows.items():
        if row.get("status") != "ok":
            continue
        if (row.get("quality_audit") or {}).get("status") not in {"passed", "warning"}:
            continue
        comparison_data = row.get("source_comparison") or {}
        comparison = (
            comparison_data.get("status")
            if isinstance(comparison_data, dict) else None
        ) or row.get("source_comparison_status")
        if comparison in {"divergence", "model_mismatch_quarantined", "unavailable"}:
            continue

        price = row.get("forecast_price")
        if price is None:
            if comparison == "agree":
                price = row.get("consensus_median")
            elif comparison == "mobile_ir_only":
                price = row.get("market_median")
            elif comparison == "emalls_only":
                price = row.get("emalls_median")
            elif comparison is None:
                price = row.get("consensus_median")
        if isinstance(price, bool) or not isinstance(price, (int, float)) or price <= 0:
            continue
        latest[name] = price
    return latest


def build_international_relationships(history, external_data, international_data, as_of=None):
    """Report point coverage and holdout diagnostics without promoting single-store data."""
    international_data = international_data or {}
    as_of = as_of or datetime.now(timezone.utc).date()
    products = {
        item.get("watchlist_name"): item
        for item in international_data.get("products", [])
        if item.get("watchlist_name")
    }
    names = (
        {row.get("name") for row in history if row.get("name")}
        | {item.get("watchlist_name") for item in external_data.get("products", []) if item.get("watchlist_name")}
        | set(products)
    )
    fx_series = international_data.get("iran_usd_toman_series", [])
    results = []

    for name in sorted(names):
        model_rows = [row for row in history if row.get("name") == name]
        iran_market = build_iran_usd_series(model_rows)
        iran_benchmark = build_iran_benchmark_usd_series(external_data, fx_series, name)
        international_product = products.get(name, {})
        global_series = international_product.get("series", [])

        market_corr = correlate_international_prices(
            iran_market, global_series, min_samples=6, as_of=as_of
        )
        benchmark_corr = correlate_international_prices(
            iran_benchmark, global_series, min_samples=6, as_of=as_of
        )
        market_toman = build_iran_toman_market_series(model_rows)
        decomposition_scope = market_toman if len(market_toman) >= 5 else build_iran_toman_benchmark_series(external_data, name)
        driver_decomposition = decompose_iran_phone_price_changes(
            decomposition_scope, fx_series, global_series, as_of=as_of
        )

        def date_range(series):
            dates = [str(item.get("date")) for item in series if item.get("date")]
            return {"first": min(dates) if dates else None, "last": max(dates) if dates else None}

        market_range = date_range(iran_market)
        benchmark_range = date_range(iran_benchmark)
        global_range = date_range(global_series)
        global_last = global_range["last"]
        try:
            global_age = (as_of - datetime.fromisoformat(global_last).date()).days if global_last else None
        except ValueError:
            global_age = None

        results.append({
            "name": name,
            "iran_market_median_points": len(iran_market),
            "iran_market_median_range": market_range,
            "iran_market_relationship_status": market_corr.get("status"),
            "iran_market_paired_samples": market_corr.get("samples", 0),
            "iran_market_paired_samples_by_lag": market_corr.get("paired_samples_by_lag", {}),
            "iran_market_correlation": market_corr.get("correlation"),
            "iran_market_holdout_correlation": market_corr.get("holdout_correlation"),
            "iran_market_best_lag_days": market_corr.get("best_lag_days"),
            "iran_market_validated_for_decision": bool(market_corr.get("validated_for_decision")),
            "iran_benchmark_source": next(
                (item.get("source_id") for item in external_data.get("products", [])
                 if item.get("watchlist_name") == name), None
            ),
            "iran_single_marketplace_points": len(iran_benchmark),
            "iran_single_marketplace_range": benchmark_range,
            "international_source": international_product.get("source_id"),
            "international_points": len(global_series),
            "international_range": global_range,
            "international_age_days": global_age,
            "international_benchmark_relationship_status": benchmark_corr.get("status"),
            "international_benchmark_paired_samples": benchmark_corr.get("samples", 0),
            "international_benchmark_paired_samples_by_lag": benchmark_corr.get("paired_samples_by_lag", {}),
            "international_benchmark_correlation": benchmark_corr.get("correlation"),
            "international_benchmark_holdout_correlation": benchmark_corr.get("holdout_correlation"),
            "international_benchmark_best_lag_days": benchmark_corr.get("best_lag_days"),
            "price_driver_decomposition": driver_decomposition,
            "international_benchmark_validated_for_decision": False,
            "international_benchmark_decision_note": (
                "Single-marketplace historical prices are exploratory only and cannot trigger a buy recommendation."
            ),
            "international_fresh_enough_for_context": bool(global_age is not None and 0 <= global_age <= 14),
            "diagnostic_notes": {
                "market": market_corr.get("note"),
                "benchmark": benchmark_corr.get("note"),
            },
        })

    return results


def build_report(history, external_data, international_data=None):
    prices = latest_market_prices(history)
    benchmark = build_benchmark_summary(external_data, prices)
    supplemental = []
    for item in external_data.get("supplemental_evidence", []):
        supplemental.append({
            "name": item["watchlist_name"],
            "date": item.get("observed_date_jalali") or item.get("observed_date"),
            "price_toman": item["price_toman"],
            "confidence": item["confidence"],
            "forecast_training": False,
            "note": item["reason"],
        })
    international_data = international_data or {}
    fx_available = bool(international_data.get("iran_usd_toman_series"))
    return {
        **benchmark,
        "walk_forward_method_note": "Walk-forward comparison is limited to next observed Digikala listing point; it is not a calendar-day forecast and never trains the live phone-price model.",
        "supplemental_snapshots_not_a_time_series": supplemental,
        "exchange_rate_adjustment": (
            "same_day_historical_usd_toman_fx_used_for_single_marketplace_benchmark"
            if fx_available else "not_available_no_verified_historical_fx_series"
        ),
        "international_price_relationships": build_international_relationships(
            history, external_data, international_data
        ),
    }


def main():
    history = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    report = build_report(
        history,
        load_external_history(),
        json.loads(INTERNATIONAL_FILE.read_text(encoding="utf-8")) if INTERNATIONAL_FILE.exists() else {},
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
