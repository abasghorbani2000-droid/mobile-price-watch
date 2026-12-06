import json
import os
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo

import requests

ROOT = Path(__file__).parent
IRAN_TZ = ZoneInfo("Asia/Tehran")
HISTORY_FILE = ROOT / "data" / "history.json"
DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def fa_number(value):
    return str(value).translate(DIGITS)


def record_time(record):
    raw = record.get("observed_at_utc") or record.get("observed_at")
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None


def valid_price(record):
    if record.get("status") == "quality_rejected":
        return None
    if (record.get("quality_audit") or {}).get("status") == "rejected":
        return None
    value = record.get("consensus_median") or record.get("market_median")
    return value if isinstance(value, (int, float)) and value > 0 else None


def daily_baseline(records, current_time):
    by_day = defaultdict(list)
    for row in records:
        stamp = record_time(row)
        price = valid_price(row)
        if stamp is None or price is None or stamp >= current_time:
            continue
        if row.get("status") not in {"ok", "insufficient_sellers", None}:
            continue
        freshness = row.get("listing_freshness") or {}
        if freshness and freshness.get("fresh", 0) < 3:
            continue
        by_day[stamp.date()].append(price)
    points = [median(values) for _, values in sorted(by_day.items())][-12:]
    return median(points) if len(points) >= 6 else None, len(points)


def direction(current, baseline):
    if baseline is None:
        return "⚪ نامشخص", "سابقه روزانه معتبر کافی نیست"
    change = (current - baseline) / baseline * 100
    if change >= 2:
        return "🔴 بالاتر از سابقه", f"حدود {fa_number(f'{change:+.1f}')}٪"
    if change <= -2:
        return "🟢 پایین‌تر از سابقه", f"حدود {fa_number(f'{change:+.1f}')}٪"
    return "🟡 تقریباً ثابت", f"حدود {fa_number(f'{change:+.1f}')}٪"


def build_message(history):
    latest_by_name = {}
    for row in history:
        stamp = record_time(row)
        if stamp is None:
            continue
        name = row.get("name")
        if not name:
            continue
        if name not in latest_by_name or stamp > record_time(latest_by_name[name]):
            latest_by_name[name] = row

    if not latest_by_name:
        return "گزارش پایش قیمت گوشی\n\nهنوز داده معتبر برای نمایش وجود ندارد."

    latest_time = max(record_time(row) for row in latest_by_name.values())
    lines = [
        "📱 گزارش پایش قیمت گوشی",
        f"🕒 زمان نمونه‌گیری: {fa_number(latest_time.astimezone(IRAN_TZ).strftime('%Y-%m-%d %H:%M'))}",
        "",
        "━━━━━━━━━━━━━━━━━━",
    ]
    for name, row in latest_by_name.items():
        lines.append("")
        lines.append(name)  # Keep model names in their original English form.
        price = valid_price(row)
        if price is None:
            lines.append("💰 قیمت معتبر: در دسترس نیست")
            lines.append("📊 روند: ⚪ نامشخص")
            lines.append("🛒 تصمیم: فعلاً اطلاعات کافی نیست")
        else:
            lines.append(f"💰 قیمت فعلی: {fa_number(f'{price:,.0f}').replace(',', '٬')} تومان")
            previous = [item for item in history if item.get("name") == name]
            baseline, days = daily_baseline(previous, record_time(row))
            label, detail = direction(price, baseline)
            lines.append(f"📊 وضعیت قیمت: {label}")
            lines.append(f"📉 مقایسه با سابقه: {detail}")
            if baseline is None:
                lines.append(f"🛒 تصمیم: هنوز داده کافی برای پیشنهاد خرید نداریم ({fa_number(days)} روز معتبر)")
            elif price <= baseline * 0.98:
                lines.append("🛒 تصمیم: فرصت بررسی خرید")
            elif price >= baseline * 1.02:
                lines.append("🛒 تصمیم: فعلاً برای خرید عجله نکن")
            else:
                lines.append("🛒 تصمیم: فعلاً صبر و پایش")
        lines.append("")
        lines.append("━━━━━━━━━━━━━━━━━━")
    lines.extend([
        "",
        "ℹ️ جهت قیمت بر پایه مقایسه با سابقه معتبر همان مدل است؛ پیش‌بینی قطعی نیست.",
    ])
    return "\n".join(lines)


def main():
    history = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    message = build_message(history)
    print(message)
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("Telegram secrets are not configured; report was printed only.")
        return
    response = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={"chat_id": chat_id, "text": message},
        timeout=20,
    )
    response.raise_for_status()
    if not response.json().get("ok"):
        raise RuntimeError("Telegram did not confirm report delivery.")


if __name__ == "__main__":
    main()
