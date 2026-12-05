import json, os, re
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).parent
WATCHLIST = json.loads((ROOT / "watchlist.json").read_text(encoding="utf-8"))
HISTORY_FILE = ROOT / "data" / "history.json"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; MobilePriceWatch/1.0)"}

def extract_prices(html):
    soup = BeautifulSoup(html, "html.parser")
    text = soup.get_text(" ", strip=True).translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))
    matches = re.findall(r"([0-9][0-9,،.\s]{5,})\s*تومان", text)
    prices = set()
    for raw in matches:
        digits = re.sub(r"\D", "", raw)
        if digits:
            value = int(digits)
            if 10_000_000 <= value <= 300_000_000:
                prices.add(value)
    return sorted(prices)

def main():
    try:
        history = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        history = []
    now = datetime.now(timezone.utc).isoformat()
    report = [f"گزارش پایش قیمت گوشی | {now}"]
    for phone in WATCHLIST:
        prices, status, error = [], "ok", None
        try:
            response = requests.get(phone["url"], headers=HEADERS, timeout=25)
            response.raise_for_status()
            prices = extract_prices(response.text)
            if not prices:
                status = "no_prices_extracted"
        except Exception as exc:
            status, error = "fetch_error", str(exc)[:250]
        old = [x["min_price"] for x in history if x.get("name") == phone["name"] and x.get("min_price")][-12:]
        record = {"name": phone["name"], "url": phone["url"], "observed_at": now,
                  "prices": prices, "min_price": min(prices) if prices else None,
                  "max_price": max(prices) if prices else None, "status": status, "error": error}
        history.append(record)
        if not prices:
            report.append(f'{phone["name"]}: قیمت استخراج نشد ({status}). {error or ""}')
            continue
        current = min(prices)
        line = f'{phone["name"]}: کمترین قیمت درج‌شده {current:,} تومان.'
        if len(old) >= 4:
            base = median(old)
            pct = (current-base)/base*100
            line += f" تغییر نسبت به میانه نمونه‌های قبلی: {pct:+.1f}٪."
            line += " قیمت پایین‌تر از روند اخیر است؛ شرایط فروشنده را بررسی کنید." if pct <= -3 else (
                " قیمت بالاتر از روند اخیر است؛ در صورت نداشتن فوریت، پایش را ادامه دهید." if pct >= 3
                else " قیمت نزدیک به روند اخیر است؛ داده بیشتری جمع‌آوری شود.")
        else:
            line += " داده تاریخی کافی نیست؛ هنوز توصیه خرید یا پیش‌بینی نمی‌دهیم."
        report.append(line)
    HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    HISTORY_FILE.write_text(json.dumps(history, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    message = "\n\n".join(report)
    print(message)
    token, chat_id = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if token and chat_id:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          json={"chat_id": chat_id, "text": message}, timeout=20)
        r.raise_for_status()
    else:
        print("Telegram secrets are not set; skipping Telegram.")

if __name__ == "__main__":
    main()
