"""Conservative purchase-timing advisor and actionable Telegram alerts."""
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo

import requests
from forecast import build_daily_series, _walk_forward, _fit, _predict, _mape, _mae, _percentile

ROOT = Path(__file__).parent
HISTORY_FILE = ROOT / "data" / "history.json"
IRAN_TZ = ZoneInfo("Asia/Tehran")
HORIZONS = (7, 14, 21)
MIN_BACKTEST_SAMPLES = 5
MIN_WINDOW_DAYS = 10
MIN_DISCOUNT_PCT = 1.5
ALERT_COOLDOWN = timedelta(hours=72)


def extended_forecasts(records):
    """Produce 7/14/21-day forecasts only when exact-horizon backtests support them."""
    series = build_daily_series(records)
    result = {"daily_points": len(series), "forecasts": {}}
    if not series:
        return result
    latest = series[-1]
    for horizon in HORIZONS:
        pairs = _walk_forward(series, horizon)
        model_scores = [(p["actual"], p["model"]) for p in pairs]
        naive_scores = [(p["actual"], p["naive"]) for p in pairs]
        model_mape, naive_mape = _mape(model_scores), _mape(naive_scores)
        model_mae, naive_mae = _mae(model_scores), _mae(naive_scores)
        if len(series) < 12 + horizon or len(pairs) < MIN_BACKTEST_SAMPLES:
            result["forecasts"][str(horizon)] = {
                "status": "insufficient_history",
                "backtest_samples": len(pairs),
                "backtest_mape_pct": round(model_mape, 2) if model_mape is not None else None,
            }
            continue
        use_regression = (
            model_mape is not None and (naive_mape is None or model_mape < naive_mape)
            and model_mae is not None and (naive_mae is None or model_mae < naive_mae)
        )
        method = "linear_trend" if use_regression else "naive_last_price"
        training = series[-14:]
        fit = _fit(training)
        target_day = latest["day"] + timedelta(days=horizon)
        predicted = _predict(fit, target_day) if use_regression else latest["price"]
        errors = [
            abs(p["actual"] - (p["model"] if use_regression else p["naive"])) / p["actual"] * 100
            for p in pairs if p["actual"] > 0
        ]
        band_pct = max(0.5, _percentile(errors, 0.90)) if errors else None
        if band_pct is None:
            result["forecasts"][str(horizon)] = {"status": "insufficient_history", "backtest_samples": len(pairs)}
            continue
        band = predicted * band_pct / 100
        chosen_mape = model_mape if use_regression else naive_mape
        confidence = "low"
        if len(pairs) >= 15 and chosen_mape is not None and chosen_mape < 1.5:
            confidence = "high"
        elif len(pairs) >= 8 and chosen_mape is not None and chosen_mape < 4:
            confidence = "medium"
        result["forecasts"][str(horizon)] = {
            "status": "ok", "method": method, "predicted_price": round(predicted),
            "lower": round(max(1, predicted - band)), "upper": round(predicted + band),
            "backtest_samples": len(pairs),
            "backtest_mape_pct": round(chosen_mape, 2) if chosen_mape is not None else None,
            "historical_error_band_pct": round(band_pct, 2), "confidence": confidence,
        }
    result["latest_date"] = latest["date"]
    return result


def evaluate_purchase(records):
    """Recommend buying only with a real discount and a validated, non-falling 7-day outlook."""
    series = build_daily_series(records)
    forecasts = extended_forecasts(records)
    if not series:
        return {"decision": "insufficient_data", "reason": "قیمت معتبر و هم‌ساز برای تحلیل وجود ندارد.", "forecasts": forecasts}
    latest = series[-1]
    recent = [p for p in series if 0 <= (latest["day"] - p["day"]).days <= 13]
    if len(recent) < MIN_WINDOW_DAYS:
        return {
            "decision": "insufficient_data",
            "reason": f"برای مقایسه قابل اتکا فقط {len(recent)} روز معتبر در بازه ۱۴روزه وجود دارد؛ حداقل {MIN_WINDOW_DAYS} روز لازم است.",
            "current_price": round(latest["price"]), "daily_points_14d": len(recent), "forecasts": forecasts,
        }
    baseline = median(p["price"] for p in recent)
    discount = (baseline - latest["price"]) / baseline * 100 if baseline else 0
    f7 = forecasts["forecasts"].get("7", {})
    common = {
        "current_price": round(latest["price"]), "reference_median_14d": round(baseline),
        "discount_vs_14d_median_pct": round(discount, 2),
        "daily_points_14d": len(recent), "forecasts": forecasts,
    }
    if discount < MIN_DISCOUNT_PCT:
        return {**common, "decision": "wait", "reason": f"قیمت فعلی فقط {discount:.1f}٪ پایین‌تر از میانه ۱۴روزه است؛ تخفیف حداقل {MIN_DISCOUNT_PCT:.1f}٪ هنوز دیده نمی‌شود."}
    if f7.get("status") != "ok":
        return {**common, "decision": "wait", "reason": "قیمت نسبت به سابقه اخیر مناسب‌تر شده، اما پیش‌بینی ۷روزه هنوز آزمون گذشته‌نگر کافی ندارد؛ فعلاً خرید فوری توصیه نمی‌شود."}
    if f7.get("confidence") == "low":
        return {**common, "decision": "wait", "reason": "قیمت پایین‌تر از میانه اخیر است، اما دقت پیش‌بینی ۷روزه هنوز اطمینان کافی ندارد."}
    if f7["predicted_price"] < latest["price"] * 0.99:
        return {**common, "decision": "wait", "reason": f"با وجود افت {discount:.1f}٪ نسبت به میانه ۱۴روزه، پیش‌بینی ۷روزه هنوز احتمال قیمت حداقل ۱٪ پایین‌تر را نشان می‌دهد."}
    return {**common, "decision": "buy_now", "reason": f"قیمت فعلی {discount:.1f}٪ پایین‌تر از میانه ۱۴روزه است و پیش‌بینی آزموده‌شده ۷روزه افت معنادار دیگری را نشان نمی‌دهد."}


def _record_time(row):
    value = row.get("observed_at_iran") or row.get("observed_at_utc") or row.get("observed_at")
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(IRAN_TZ)
    except (TypeError, ValueError):
        return None


def _comparison_price(row):
    """Return the same source-consistent market price used by the report."""
    if row.get("status") != "ok":
        return None
    if (row.get("quality_audit") or {}).get("status") not in {"passed", "warning"}:
        return None
    comparison = (row.get("source_comparison") or {}).get("status")
    price = row.get("forecast_price")
    if price is None and comparison in {None, "mobile_ir_only", "unavailable"}:
        price = row.get("market_median")
    if price is None or isinstance(price, bool):
        return None
    try:
        price = float(price)
    except (TypeError, ValueError):
        return None
    return price if price > 0 else None


def _price_change_text(rows, latest):
    """Compare the latest valid quote with the immediately preceding valid quote."""
    current_price = _comparison_price(latest)
    current_time = _record_time(latest)
    if current_price is None or current_time is None:
        return "تغییر نسبت به استعلام قبلی: ⚪ قابل محاسبه نیست (استعلام فعلی معتبر نیست)."

    previous = []
    for row in rows:
        stamp = _record_time(row)
        price = _comparison_price(row)
        if stamp is not None and stamp < current_time and price is not None:
            previous.append((stamp, price))
    if not previous:
        return "تغییر نسبت به استعلام قبلی: ⚪ اطلاعات استعلام قبلی معتبر موجود نیست."

    previous_time, previous_price = max(previous, key=lambda item: item[0])
    change = (current_price - previous_price) / previous_price * 100
    if change > 0.00005:
        return f"تغییر نسبت به استعلام قبلی: 🔺 افزایش {change:+.2f}٪"
    if change < -0.00005:
        return f"تغییر نسبت به استعلام قبلی: 🔻 کاهش {change:+.2f}٪"
    return "تغییر نسبت به استعلام قبلی: ➖ بدون تغییر (۰٫۰۰٪)"


def _recent_alert_exists(records, now):
    for row in reversed(records):
        if not row.get("buy_alert_sent"):
            continue
        stamp = _record_time(row)
        if stamp and timedelta(0) <= now - stamp <= ALERT_COOLDOWN:
            return True
    return False


def _format_alert(name, advice):
    return (
        f"زمان خرید مناسب تشخیص داده شد\n{ name }\n"
        f"قیمت فعلی: {advice['current_price']:,} تومان\n"
        f"میانه ۱۴ روز اخیر: {advice['reference_median_14d']:,} تومان\n"
        f"اختلاف: {advice['discount_vs_14d_median_pct']:.1f}٪ پایین‌تر\n"
        f"دلیل: {advice['reason']}\n"
        "این هشدار بر پایه داده‌های موجود است و تضمین‌کننده کمترین قیمت آینده نیست."
    )


def main():
    history = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    now = datetime.now(IRAN_TZ)
    names = sorted({row.get("name") for row in history if row.get("name")})
    report_lines = [
        f"📱 گزارش پایش قیمت گوشی | {now:%Y-%m-%d %H:%M} به وقت ایران",
        "این گزارش خودکار است؛ قیمت‌ها برای ظرفیت ۸/۲۵۶ بررسی می‌شوند.",
        "",
    ]
    buy_count = 0
    for name in names:
        rows = [row for row in history if row.get("name") == name]
        eligible = [
            row for row in rows
            if row.get("status") == "ok"
            and (row.get("quality_audit") or {}).get("status") in {"passed", "warning"}
        ]
        if not rows:
            continue
        latest = max(rows, key=lambda row: str(row.get("observed_at_utc") or row.get("observed_at") or ""))
        latest_comparison = (latest.get("source_comparison") or {}).get("status")
        latest_usable = (
            latest.get("status") == "ok"
            and (latest.get("quality_audit") or {}).get("status") in {"passed", "warning"}
            and (
                latest.get("forecast_price") is not None
                or (latest_comparison in {"mobile_ir_only", "unavailable"} and latest.get("market_median") is not None)
            )
        )
        if latest_usable:
            advice = evaluate_purchase(eligible)
        else:
            advice = {
                "decision": "insufficient_data",
                "reason": "آخرین نمونه قیمت معتبر نیست؛ برای جلوگیری از تحلیل قیمت قدیمی، فعلاً تصمیم خرید صادر نمی‌شود.",
                "forecasts": extended_forecasts(eligible),
            }
        latest["purchase_advice"] = advice
        stamp = _record_time(latest)
        age_minutes = int((now - stamp).total_seconds() / 60) if stamp else None
        freshness = f" | به‌روزرسانی {age_minutes} دقیقه قبل" if age_minutes is not None else ""
        if advice["decision"] == "buy_now":
            buy_count += 1
            status_text = "🟢 زمان خرید مناسب"
        elif advice["decision"] == "wait":
            status_text = "🟡 فعلاً صبر کن"
        else:
            status_text = "⚪ داده کافی/معتبر نیست"
        price = advice.get("current_price")
        price_text = f"{price:,.0f} تومان" if isinstance(price, (int, float)) else "قیمت معتبر موجود نیست"
        report_lines.extend([
            f"{status_text} — {name}",
            f"قیمت فعلی: {price_text}{freshness}",
            _price_change_text(rows, latest),
            f"تحلیل: {advice['reason']}",
        ])
        discount = advice.get("discount_vs_14d_median_pct")
        if discount is not None:
            report_lines.append(f"اختلاف با میانه ۱۴ روز اخیر: {discount:.1f}٪")
        f7 = (advice.get("forecasts") or {}).get("forecasts", {}).get("7", {})
        if f7.get("status") == "ok":
            report_lines.append(
                f"پیش‌بینی ۷روزه: {f7['predicted_price']:,.0f} تومان "
                f"(بازه تقریبی {f7['lower']:,.0f} تا {f7['upper']:,.0f}؛ اطمینان {f7['confidence']})"
            )
        else:
            report_lines.append("پیش‌بینی ۷روزه: هنوز داده/آزمون کافی ندارد.")
        report_lines.append("")

    report_lines.append(
        "یادآوری: «زمان خرید مناسب» به معنی تضمین پایین‌ترین قیمت آینده نیست؛ "
        "تصمیم بر پایه قیمت‌های ثبت‌شده و آزمون دقت پیش‌بینی است."
    )
    event_name = os.getenv("GITHUB_EVENT_NAME", "")
    if event_name in {"schedule", "workflow_dispatch"}:
        token = os.getenv("TELEGRAM_BOT_TOKEN")
        chat_id = os.getenv("TELEGRAM_CHAT_ID")
        if not token or not chat_id:
            raise RuntimeError("Scheduled Telegram report requested, but Telegram secrets are unavailable.")
        response = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": "\n".join(report_lines)},
            timeout=20,
        )
        response.raise_for_status()
        if not response.json().get("ok"):
            raise RuntimeError("Telegram did not confirm the periodic price report.")
        print(f"Sent periodic Telegram report for {len(names)} phone model(s); buy-now signals: {buy_count}.")
    else:
        print(f"Periodic Telegram report skipped for event: {event_name or 'unknown'}.")

    HISTORY_FILE.write_text(json.dumps(history, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
