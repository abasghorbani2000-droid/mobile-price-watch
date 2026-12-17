import json
import os
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo

from telegram_delivery import telegram_post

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


def source_comparison_status(record):
    comparison = record.get("source_comparison") or {}
    status = comparison.get("status") if isinstance(comparison, dict) else None
    return status or record.get("source_comparison_status")


def valid_price(record):
    if record.get("status") not in {"ok", None, "quality_rejected"}:
        return None
    if record.get("status") == "quality_rejected":
        return None
    if (record.get("quality_audit") or {}).get("status") == "rejected":
        return None

    comparison_status = source_comparison_status(record)
    if comparison_status in {"divergence", "model_mismatch_quarantined", "unavailable"}:
        return None
    if comparison_status == "agree":
        value = record.get("consensus_median")
    elif comparison_status == "mobile_ir_only":
        value = record.get("market_median")
    elif comparison_status == "emalls_only":
        value = record.get("emalls_median")
    elif comparison_status is None:
        # Legacy records are usable only when they explicitly contain a consensus.
        value = record.get("consensus_median")
    else:
        return None

    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    return value


def price_source_note(record):
    comparison_status = source_comparison_status(record)
    if comparison_status == "agree":
        return "🟢 اعتبار قیمت: توافق دو منبع"
    if comparison_status == "mobile_ir_only":
        return "⚠️ قیمت تک‌منبعی از mobile.ir؛ پیش از خرید موجودی و قیمت نهایی را بررسی کن"
    if comparison_status == "emalls_only":
        return "⚠️ قیمت تک‌منبعی از ایمالز؛ پیش از خرید موجودی و قیمت نهایی را بررسی کن"
    return "🟢 اعتبار قیمت: توافق ثبت‌شده در سابقه"


def price_unavailable_note(record):
    comparison_status = source_comparison_status(record)
    if comparison_status == "divergence":
        return "⚠️ اختلاف منابع بیش از ۸٪ است؛ قیمت مرجع عمداً اعلام نمی‌شود"
    if comparison_status == "model_mismatch_quarantined":
        return "⚠️ احتمال مغایرت مدل یا ظرفیت؛ این قیمت از تحلیل کنار گذاشته شد"
    if comparison_status == "unavailable":
        return "⚪ در این نوبت منبع معتبر قابل استفاده نبود"
    if (record.get("quality_audit") or {}).get("status") == "rejected":
        return "⚠️ نمونه در کنترل کیفیت رد شده است"
    return "⚪ قیمت معتبر و قابل اتکا در دسترس نیست"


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
    target_rows = {
        name: row for name, row in latest_by_name.items()
        if not row.get("alternative_candidate")
    }
    candidate_rows = {
        name: row for name, row in latest_by_name.items()
        if row.get("alternative_candidate")
    }
    target_prices = {
        name: valid_price(row) for name, row in target_rows.items()
        if valid_price(row) is not None
        and (row.get("listing_freshness") or {}).get("fresh", 0) >= 3
        and (row.get("max_price_toman") is None or valid_price(row) <= row.get("max_price_toman"))
    }

    for name, row in target_rows.items():
        lines.append("")
        lines.append(name)  # Keep model names in their original English form.
        price = valid_price(row)
        if price is None:
            lines.append("💰 قیمت مرجع: اعلام نشد")
            lines.append(price_unavailable_note(row))
            lines.append("📊 روند: ⚪ نامشخص")
            lines.append("🛒 تصمیم: تا روشن‌شدن اعتبار قیمت، تصمیم خرید صادر نمی‌شود")
        else:
            lines.append(f"💰 قیمت فعلی: {fa_number(f'{price:,.0f}').replace(',', '٬')} تومان")
            lines.append(price_source_note(row))
            budget = row.get("max_price_toman")
            over_budget = isinstance(budget, (int, float)) and price > budget
            if over_budget:
                lines.append(f"⚠️ بالاتر از سقف خرید: {fa_number(f'{budget:,.0f}').replace(',', '٬')} تومان")
            previous = [item for item in history if item.get("name") == name]
            baseline, days = daily_baseline(previous, record_time(row))
            label, detail = direction(price, baseline)
            lines.append(f"📊 وضعیت قیمت: {label}")
            lines.append(f"📉 مقایسه با سابقه: {detail}")
            if over_budget:
                lines.append("🛒 تصمیم: فعلاً خارج از محدوده خرید؛ فقط افت قیمت را پایش می‌کنیم")
            elif baseline is None:
                lines.append(f"🛒 تصمیم: هنوز داده کافی برای پیشنهاد خرید نداریم ({fa_number(days)} روز معتبر)")
            elif price <= baseline * 0.98:
                lines.append("🛒 تصمیم: فرصت بررسی خرید")
            elif price >= baseline * 1.02:
                lines.append("🛒 تصمیم: فعلاً برای خرید عجله نکن")
            else:
                lines.append("🛒 تصمیم: فعلاً صبر و پایش")
        lines.append("")
        lines.append("━━━━━━━━━━━━━━━━━━")
    # Surface only alternative models whose verified current price is near at least
    # one of the four core models. Candidate RAM/storage is explicit in the catalog.
    recommendations = []
    for name, row in candidate_rows.items():
        price = valid_price(row)
        freshness = row.get("listing_freshness") or {}
        if price is None or freshness.get("fresh", 0) < 3:
            continue
        budget = row.get("max_price_toman")
        if isinstance(budget, (int, float)) and price > budget:
            continue
        tolerance = row.get("alternative_price_tolerance_pct", 25)
        nearest = min(
            ((abs(price - target_price) / target_price * 100, target_name, target_price)
             for target_name, target_price in target_prices.items()),
            default=None,
        )
        if nearest and nearest[0] <= tolerance:
            recommendations.append((nearest[0], name, price, nearest[1], nearest[2], row))

    lines.extend(["", "🔎 مدل‌های جایگزین نزدیک به بودجه (فقط RAM حداقل 8 و حافظه حداقل 256):"])
    if recommendations:
        for difference, name, price, target_name, target_price, row in sorted(recommendations):
            lines.append(
                f"• {name} | {fa_number(f'{price:,.0f}').replace(',', '٬')} تومان "
                f"| اختلاف {fa_number(f'{difference:.1f}')}٪ با {target_name} "
                f"({fa_number(f'{target_price:,.0f}').replace(',', '٬')} تومان)"
            )
            lines.append(price_source_note(row))
    else:
        lines.append(
            "در این نوبت گزینه‌ای با قیمت معتبر، حداقل ۳ فروشنده تازه و فاصله حداکثر ۲۵٪ "
            "از یکی از چهار مدل اصلی پیدا نشد. مدل‌های فاقد قیمت معتبر یا ظرفیت تأییدشده پیشنهاد نمی‌شوند."
        )

    lines.extend([
        "",
        "ℹ️ پیشنهاد جایگزین فقط بر اساس نزدیکی قیمت و تأیید ظرفیت است؛ قبل از خرید مشخصات، گارانتی و موجودی نهایی را بررسی کن.",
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
    telegram_post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={"chat_id": chat_id, "text": message},
        timeout=20,
    )


if __name__ == "__main__":
    main()
