import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).parent
WATCHLIST = json.loads((ROOT / "watchlist.json").read_text(encoding="utf-8"))
HISTORY_FILE = ROOT / "data" / "history.json"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; MobilePriceWatch/1.1)"}
MIN_PRICE = 10_000_000
MAX_PRICE = 300_000_000
IRAN_TZ = ZoneInfo("Asia/Tehran")
CAPACITY_RE = re.compile(
    r"(?:8\\s*/\\s*256|256\\s*/\\s*8|8\\s*گیگ\\s*(?:رم)?[^\\n]{0,35}256\\s*گیگ|"
    r"رم\\s*8[^\\n]{0,35}(?:حافظه\\s*)?256|RAM\\s*8[^\\n]{0,35}256)",
    re.IGNORECASE,
)
WRONG_CAPACITY_RE = re.compile(
    r"(?:6\\s*/\\s*128|128\\s*/\\s*6|6\\s*گیگ\\s*(?:رم)?[^\\n]{0,35}128\\s*گیگ|"
    r"رم\\s*6[^\\n]{0,35}(?:حافظه\\s*)?128|RAM\\s*6[^\\n]{0,35}128)",
    re.IGNORECASE,
)
PRICE_RE = re.compile(r"([0-9۰-۹٠-٩][0-9۰-۹٠-٩,،.\\s]{5,})\\s*تومان")


def normalize_digits(value):
    return value.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))


def price_value(raw):
    digits = re.sub(r"\\D", "", normalize_digits(raw))
    if not digits:
        return None
    value = int(digits)
    return value if MIN_PRICE <= value <= MAX_PRICE else None


def extract_qualified_prices(html):
    """Read prices and match each one only with the nearby seller-listing text."""
    soup = BeautifulSoup(html, "html.parser")
    lines = [normalize_digits(line.strip()) for line in soup.get_text("\\n", strip=True).splitlines()]
    price_rows = []

    for index, line in enumerate(lines):
        match = PRICE_RE.search(line)
        if not match:
            continue
        value = price_value(match.group(1))
        if value is not None:
            price_rows.append((index, value))

    found = set()
    seen = {value for _, value in price_rows}

    for position, (line_index, value) in enumerate(price_rows):
        next_price_index = (
            price_rows[position + 1][0]
            if position + 1 < len(price_rows)
            else min(len(lines), line_index + 12)
        )
        context_end = min(next_price_index, line_index + 12)
        context = " ".join(lines[line_index:context_end])
        has_target = bool(CAPACITY_RE.search(context))
        has_other = bool(WRONG_CAPACITY_RE.search(context))
        if has_target and not has_other:
            found.add(value)

    return sorted(found), sorted(seen)


def load_history():
    try:
        return json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []


def time_period(hour):
    if 0 <= hour < 6:
        return "بامداد (۰۰ تا ۰۶)"
    if 6 <= hour < 12:
        return "صبح (۰۶ تا ۱۲)"
    if 12 <= hour < 18:
        return "بعدازظهر (۱۲ تا ۱۸)"
    return "شب (۱۸ تا ۲۴)"


def record_local_datetime(record):
    value = record.get("observed_at_iran") or record.get("observed_at_utc") or record.get("observed_at")
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(IRAN_TZ)
    except (TypeError, ValueError):
        return None


def analyze(name, prices, previous_records, now_iran):
    if not prices:
        return f"{name}: قیمت قابل تأیید برای نسخه 8/256 پیدا نشد؛ قیمت نسخه‌های دیگر وارد تحلیل نمی‌شود."

    current = min(prices)
    valid_previous = [
        item for item in previous_records
        if item.get("min_price") and item.get("qualified_prices") and item.get("status") == "ok"
    ]
    if len(valid_previous) < 4:
        return (
            f"{name}: کمترین قیمت تأییدشده 8/256 برابر {current:,} تومان؛ "
            f"زمان ثبت: {now_iran:%Y-%m-%d %H:%M} به وقت ایران؛ تاریخچه هنوز برای تحلیل روند کافی نیست."
        )

    baseline_records = valid_previous[-12:]
    baseline = median(item["min_price"] for item in baseline_records)
    change = (current - baseline) / baseline * 100
    if change <= -3:
        signal = "از محدوده تاریخی پایین‌تر است؛ پیش از خرید مشخصات و شرایط فروشنده را تأیید کنید."
    elif change >= 3:
        signal = "از محدوده تاریخی بالاتر است؛ اگر عجله ندارید پایش را ادامه دهید."
    else:
        signal = "نزدیک به محدوده تاریخی است؛ فعلاً سیگنال قوی خرید یا صبر وجود ندارد."

    current_period = time_period(now_iran.hour)
    same_period = []
    for item in valid_previous:
        recorded = record_local_datetime(item)
        if recorded and time_period(recorded.hour) == current_period:
            same_period.append(item["min_price"])

    period_note = f" بازه فعلی: {current_period}."
    if len(same_period) >= 3:
        period_baseline = median(same_period[-12:])
        period_change = (current - period_baseline) / period_baseline * 100
        period_note += (
            f" نسبت به میانه {len(same_period)} بررسی قبلی در همین بازه: "
            f"{period_change:+.1f}٪."
        )
    else:
        period_note += (
            f" برای مقایسه همین بازه زمانی فقط {len(same_period)} نمونه قبلی داریم؛ "
            "فعلاً از آن نتیجه‌گیری نمی‌کنیم."
        )

    return (
        f"{name}: کمترین قیمت تأییدشده {current:,} تومان؛ "
        f"تغییر نسبت به میانه {len(baseline_records)} بررسی قبلی {change:+.1f}٪. "
        f"{signal}{period_note}"
    )


def send_telegram(message):
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("Telegram secrets are not configured; skipping Telegram.")
        return
    response = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={"chat_id": chat_id, "text": message},
        timeout=20,
    )
    response.raise_for_status()


def main():
    history = load_history()
    now_utc = datetime.now(timezone.utc)
    now_iran = now_utc.astimezone(IRAN_TZ)
    observed_at_utc = now_utc.isoformat()
    observed_at_iran = now_iran.isoformat()
    report = [
        f"گزارش پایش قیمت گوشی | {now_iran:%Y-%m-%d %H:%M:%S} به وقت ایران",
        f"زمان جهانی ثبت: {observed_at_utc}",
        "فقط آگهی‌هایی تحلیل می‌شوند که متن صفحه ظرفیت 8/256 را صریحاً تأیید کند.",
        "تحلیل زمانی بر اساس ساعت ایران انجام می‌شود؛ مقایسه هر بازه تا زمان کافی شدن نمونه‌ها محتاطانه است.",
    ]

    for phone in WATCHLIST:
        qualified, all_prices = [], []
        status, error = "ok", None
        try:
            response = requests.get(phone["url"], headers=HEADERS, timeout=25)
            response.raise_for_status()
            qualified, all_prices = extract_qualified_prices(response.text)
            if not all_prices:
                status = "no_prices_found"
            elif not qualified:
                status = "no_verified_8_256"
        except Exception as exc:
            status, error = "fetch_error", str(exc)[:250]

        previous_records = [
            item for item in history
            if item.get("name") == phone["name"] and item.get("min_price")
            and item.get("qualified_prices") and item.get("status") == "ok"
        ]
        record = {
            "name": phone["name"],
            "url": phone["url"],
            "observed_at": observed_at_utc,
            "observed_at_utc": observed_at_utc,
            "observed_at_iran": observed_at_iran,
            "iran_time_period": time_period(now_iran.hour),
            "target_capacity": "8/256",
            "qualified_prices": qualified,
            "all_detected_prices": all_prices,
            "min_price": min(qualified) if qualified else None,
            "max_price": max(qualified) if qualified else None,
            "status": status,
            "error": error,
        }
        history.append(record)
        report.append(analyze(phone["name"], qualified, previous_records, now_iran))
        if status != "ok":
            report.append(f"وضعیت بررسی: {status}. قیمت‌های تأییدنشده از تحلیل حذف شدند. {error or ''}")

    HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    HISTORY_FILE.write_text(json.dumps(history, ensure_ascii=False, indent=2) + "\\n", encoding="utf-8")
    message = "\\n\\n".join(report)
    print(message)
    send_telegram(message)


if __name__ == "__main__":
    main()
