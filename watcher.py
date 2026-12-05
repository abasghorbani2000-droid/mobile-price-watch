import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from statistics import median

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).parent
WATCHLIST = json.loads((ROOT / "watchlist.json").read_text(encoding="utf-8"))
HISTORY_FILE = ROOT / "data" / "history.json"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; MobilePriceWatch/1.1)"}
MIN_PRICE = 10_000_000
MAX_PRICE = 300_000_000
CAPACITY_RE = re.compile(
    r"(?:8\s*/\s*256|256\s*/\s*8|8\s*گیگ\s*(?:رم)?[^\n]{0,35}256\s*گیگ|"
    r"رم\s*8[^\n]{0,35}(?:حافظه\s*)?256|RAM\s*8[^\n]{0,35}256)",
    re.IGNORECASE,
)
WRONG_CAPACITY_RE = re.compile(
    r"(?:6\s*/\s*128|128\s*/\s*6|6\s*گیگ\s*(?:رم)?[^\n]{0,35}128\s*گیگ|"
    r"رم\s*6[^\n]{0,35}(?:حافظه\s*)?128|RAM\s*6[^\n]{0,35}128)",
    re.IGNORECASE,
)
PRICE_RE = re.compile(r"([0-9۰-۹٠-٩][0-9۰-۹٠-٩,،.\s]{5,})\s*تومان")


def normalize_digits(value):
    return value.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))


def price_value(raw):
    digits = re.sub(r"\D", "", normalize_digits(raw))
    if not digits:
        return None
    value = int(digits)
    return value if MIN_PRICE <= value <= MAX_PRICE else None


def extract_qualified_prices(html):
    """Return only prices whose nearby seller listing explicitly identifies 8/256."""
    soup = BeautifulSoup(html, "html.parser")
    found = set()
    seen = set()

    # Each price is checked against its closest compact ancestor and nearby siblings.
    for node in soup.find_all(string=PRICE_RE):
        raw = str(node)
        price = PRICE_RE.search(normalize_digits(raw))
        if not price:
            continue
        value = price_value(price.group(1))
        if value is None:
            continue

        contexts = []
        current = node.parent
        for _ in range(5):
            if current is None:
                break
            txt = normalize_digits(current.get_text(" ", strip=True))
            if 0 < len(txt) <= 1800:
                contexts.append(txt)
            current = current.parent

        # Include adjacent text in the same seller card, without scanning the whole page.
        parent = node.parent
        if parent:
            siblings = []
            for sib in list(parent.next_siblings)[:5]:
                if getattr(sib, "get_text", None):
                    siblings.append(normalize_digits(sib.get_text(" ", strip=True)))
                elif isinstance(sib, str):
                    siblings.append(normalize_digits(sib))
            if siblings:
                contexts.append(" ".join(siblings))

        qualified = False
        rejected = False
        for context in contexts:
            if WRONG_CAPACITY_RE.search(context) and not CAPACITY_RE.search(context):
                rejected = True
            if CAPACITY_RE.search(context) and not WRONG_CAPACITY_RE.search(context):
                qualified = True
                break

        if qualified and not rejected:
            found.add(value)
        seen.add(value)

    return sorted(found), sorted(seen)


def load_history():
    try:
        return json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []


def analyze(name, prices, previous):
    if not prices:
        return f"{name}: قیمت قابل تأیید برای نسخه 8/256 پیدا نشد؛ قیمت نسخه‌های دیگر وارد تحلیل نمی‌شود."
    current = min(prices)
    if len(previous) < 4:
        return f"{name}: کمترین قیمت تأییدشده 8/256 برابر {current:,} تومان؛ تاریخچه کافی نیست."
    baseline = median(previous[-12:])
    change = (current - baseline) / baseline * 100
    if change <= -3:
        signal = "از محدوده تاریخی پایین‌تر است؛ پیش از خرید مشخصات و شرایط فروشنده را تأیید کنید."
    elif change >= 3:
        signal = "از محدوده تاریخی بالاتر است؛ اگر عجله ندارید پایش را ادامه دهید."
    else:
        signal = "نزدیک به محدوده تاریخی است؛ فعلاً سیگنال قوی خرید یا صبر وجود ندارد."
    return f"{name}: کمترین قیمت تأییدشده {current:,} تومان؛ تغییر نسبت به میانه نمونه‌های قبلی {change:+.1f}٪. {signal}"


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
    now = datetime.now(timezone.utc).isoformat()
    report = [f"گزارش پایش قیمت گوشی | {now}", "فقط آگهی‌هایی تحلیل می‌شوند که متن صفحه ظرفیت 8/256 را صریحاً تأیید کند."]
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

        previous = [
            item["min_price"] for item in history
            if item.get("name") == phone["name"] and item.get("min_price")
            and item.get("qualified_prices")
            and item.get("status") == "ok"
        ]
        record = {
            "name": phone["name"], "url": phone["url"], "observed_at": now,
            "target_capacity": "8/256", "qualified_prices": qualified,
            "all_detected_prices": all_prices,
            "min_price": min(qualified) if qualified else None,
            "max_price": max(qualified) if qualified else None,
            "status": status, "error": error,
        }
        history.append(record)
        report.append(analyze(phone["name"], qualified, previous))
        if status != "ok":
            report.append(f"وضعیت بررسی: {status}. قیمت‌های تأییدنشده از تحلیل حذف شدند. {error or ''}")

    HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    HISTORY_FILE.write_text(json.dumps(history, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    message = "\n\n".join(report)
    print(message)
    send_telegram(message)


if __name__ == "__main__":
    main()
