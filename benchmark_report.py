"""Print an independent historical benchmark against the latest valid market quotes."""
import json
from pathlib import Path

from external_history import build_benchmark_summary, load_external_history, walk_forward_observation_backtest

ROOT = Path(__file__).parent
HISTORY_FILE = ROOT / "data" / "history.json"


def latest_market_prices(history):
    latest = {}
    for row in history:
        if row.get("status") != "ok":
            continue
        if (row.get("quality_audit") or {}).get("status") not in {"passed", "warning"}:
            continue
        comparison = (row.get("source_comparison") or {}).get("status")
        price = row.get("forecast_price")
        if price is None and comparison in {None, "mobile_ir_only", "unavailable"}:
            price = row.get("market_median")
        if isinstance(price, bool) or not isinstance(price, (int, float)) or price <= 0:
            continue
        stamp = str(row.get("observed_at_utc") or row.get("observed_at") or "")
        name = row.get("name")
        if name and (name not in latest or stamp > latest[name][0]):
            latest[name] = (stamp, price)
    return {name: value for name, (_, value) in latest.items()}


def build_report(history, external_data):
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
    return {
        **benchmark,
        "walk_forward_method_note": "Walk-forward comparison is limited to next observed Digikala listing point; it is not a calendar-day forecast and never trains the live phone-price model.",
        "supplemental_snapshots_not_a_time_series": supplemental,
        "exchange_rate_adjustment": "not_available_no_verified_historical_fx_series",
    }


def main():
    history = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    report = build_report(history, load_external_history())
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
