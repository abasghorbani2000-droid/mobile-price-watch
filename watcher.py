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
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; MobilePriceWatch/2.0)"}
MIN_PRICE = 10_000_000
MAX_PRICE = 300_000_000
MIN_SELLERS_FOR_MARKET_PRICE = 3
IRAN_TZ = ZoneInfo("Asia/Tehran")

DIGIT_TABLE = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
PRICE_RE = re.compile(r"([0-9۰-۹٠-٩][0-9۰-۹٠-٩,،.\s]{4,})\s*تومان", re.IGNORECASE)
TARGET_CAPACITY_RE = re.compile(
    r"(?:\b8\s*/\s*256\b|\b256\s*/\s*8\b|"
    r"8\s*(?:گیگ(?:ابایت)?|GB)\s*(?:رم|رام|RAM)?[^\n]{0,50}256\s*(?:گیگ(?:ابایت)?|GB)|"
    r"(?:رم|رام|RAM)\s*8\b[^\n]{0,50}256\s*(?:گیگ(?:ابایت)?|GB)|"
    r"حافظه\s*256\s*(?:گیگ(?:ابایت)?|GB)[^\n]{0,30}(?:رم|رام|RAM)\s*8\b)",
    re.IGNORECASE,
)
OTHER_CAPACITY_RE = re.compile(
    r"(?:\b(?:2|3|4|6|12|16)\s*/\s*(?:32|64|128|256|512)\b|"
    r"\b(?:32|64|128|256|512)\s*/\s*(?:2|3|4|6|12|16)\b|"
    r"(?:رم|رام|RAM)\s*(?:2|3|4|6|12|16)\b[^\n]{0,50}(?:حافظه\s*)?(?:32|64|128|256|512)|"
    r"(?:حافظه\s*)?(?:32|64|128|256|512)\s*(?:گیگ(?:ابایت)?|GB)[^\n]{0,50}(?:رم|رام|RAM)\s*(?:2|3|4|6|12|16)\b)",
    re.IGNORECASE,
)


def normalize_digits(value):
    return str(value).translate(DIGIT_TABLE)


def price_value(raw):
    digits = re.sub(r"\D", "", normalize_digits(raw))
    if not digits:
        return None
    value = int(digits)
    return value if MIN_PRICE <= value <= MAX_PRICE else None


def _is_seller_heading(tag):
    if not getattr(tag, "name", None) or tag.name.lower() not in {"h2", "h3", "h4", "h5"}:
        return False
    return "صفحه اختصاصی فروشگاه" in tag.get_text(" ", strip=True)


def extract_listings(html):
    """
    Parse mobile.ir seller offers in document order.
    A price is accepted only when its own price-to-next-price text segment
    explicitly states 8/256 and does not state another capacity.
    """
    soup = BeautifulSoup(html, "html.parser")
    nodes = list(soup.find_all(string=True))
    seller = None
    listings = []
    in_seller_section = False

    for index, node in enumerate(nodes):
        parent = node.parent
        text = normalize_digits(str(node).strip())
        if not text:
            continue

        # Headings commonly wrap their title in an anchor/span; inspect ancestors.
        heading = parent.find_parent(["h1", "h2", "h3", "h4", "h5"]) if parent else None
        if heading is None and parent and parent.name in {"h1", "h2", "h3", "h4", "h5"}:
            heading = parent
        # Stop before user-to-user classified ads; they are not shop listings.
        if heading is not None:
            heading_text = normalize_digits(heading.get_text(" ", strip=True))
            if "فروشی توسط کاربران" in heading_text:
                break
            if _is_seller_heading(heading):
                seller = heading.get_text(" ", strip=True).replace("صفحه اختصاصی فروشگاه", "").strip()
                in_seller_section = True
                continue

        if not in_seller_section or not seller:
            continue

        match = PRICE_RE.search(text)
        if not match:
            continue
        price = price_value(match.group(1))
        if price is None:
            continue

        segment_parts = []
        for later in nodes[index + 1:]:
            later_parent = later.parent
            later_heading = later_parent.find_parent(["h1", "h2", "h3", "h4", "h5"]) if later_parent else None
            if later_heading is None and later_parent and later_parent.name in {"h1", "h2", "h3", "h4", "h5"}:
                later_heading = later_parent
            if later_heading is not None:
                heading_text = later_heading.get_text(" ", strip=True)
                if _is_seller_heading(later_heading) or "فروشی توسط کاربران" in heading_text:
                    break
            later_text = normalize_digits(str(later).strip())
            if PRICE_RE.search(later_text):
                break
            if later_text:
                segment_parts.append(later_text)

        evidence = " ".join(segment_parts)
        has_target = bool(TARGET_CAPACITY_RE.search(evidence))
        has_other = bool(OTHER_CAPACITY_RE.search(evidence))
        if has_target and not has_other:
            listings.append({
                "seller": seller,
                "price": price,
                "capacity": "8/256",
                "evidence": evidence[:500],
            })

    # Avoid counting duplicate renderings of the same seller offer twice.
    unique = {}
    for item in listings:
        key = (item["seller"], item["price"], item["capacity"])
        unique[key] = item
    return list(unique.values())


def load_history():
    try:
        data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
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


def summarize_prices(listings):
    """Use one price per seller and a median; flag extreme offers separately."""
    by_seller = {}
    for item in listings:
        by_seller.setdefault(item["seller"], []).append(item["price"])
    seller_prices = [int(median(values)) for values in by_seller.values()]
    if not seller_prices:
        return None, [], 0
    center = median(seller_prices)
    # A very distant offer is retained in raw history but not market reference.
    inliers = [p for p in seller_prices if abs(p - center) / center <= 0.20]
    market = median(inliers) if len(inliers) >= MIN_SELLERS_FOR_MARKET_PRICE else None
    return market, sorted(seller_prices), len(by_seller)


def analyze(name, record, previous_records, now_iran):
    listings = record["listings"]
    market = record["market_median"]
    sellers = record["unique_sellers"]

    if not listings:
        return f"{name}: هیچ آگهی فروشگاهی با ظرفیت صریح 8/256 تأیید نشد؛ قیمت وارد تحلیل نشد."
    if market is None:
        return (
            f"{name}: {len(listings)} آگهی 8/256 از {sellers} فروشنده پیدا شد؛ "
            "برای اعلام قیمت مرجع بازار حداقل ۳ فروشنده مستقلِ معتبر لازم است."
        )

    valid_previous = [
        item for item in previous_records
        if item.get("market_median") and item.get("unique_sellers", 0) >= MIN_SELLERS_FOR_MARKET_PRICE
        and item.get("status") == "ok"
    ]
    message = (
        f"{name}: قیمت مرجع بازار (میانه فروشندگان) {market:,.0f} تومان؛ "
        f"{sellers} فروشنده مستقل و {len(listings)} آگهی 8/256 بررسی شد."
    )
    if len(valid_previous) < 6:
        return message + " هنوز تاریخچه معتبر کافی برای تشخیص روند یا پیش‌بینی وجود ندارد."

    baseline_records = valid_previous[-12:]
    baseline = median(item["market_median"] for item in baseline_records)
    change = (market - baseline) / baseline * 100
    if change <= -2:
        signal = "قیمت نسبت به سابقه اخیر پایین‌تر است."
    elif change >= 2:
        signal = "قیمت نسبت به سابقه اخیر بالاتر است."
    else:
        signal = "قیمت نزدیک به محدوده معمول اخیر است."
    return (
        message + f" تغییر نسبت به میانه {len(baseline_records)} بررسی معتبر: {change:+.1f}٪. "
        + signal + " این فقط تحلیل روند است، نه پیش‌بینی قطعی."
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
        "قیمت مرجع فقط از آگهی فروشگاهی با ظرفیت صریح 8/256 محاسبه می‌شود.",
        "قیمت هر فروشنده یک‌بار شمرده می‌شود؛ قیمت مرجع، میانه فروشندگان است نه ارزان‌ترین آگهی.",
        "سوابق قدیمی حفظ شده‌اند، اما رکوردهای فاقد جزئیات فروشنده و ظرفیت در تحلیل معتبر شمرده نمی‌شوند.",
    ]

    for phone in WATCHLIST:
        listings, status, error = [], "ok", None
        try:
            response = requests.get(phone["url"], headers=HEADERS, timeout=25)
            response.raise_for_status()
            listings = extract_listings(response.text)
            if not listings:
                status = "no_verified_8_256"
        except Exception as exc:
            status, error = "fetch_error", str(exc)[:250]

        market_median, seller_prices, unique_sellers = summarize_prices(listings)
        if listings and market_median is None:
            status = "insufficient_sellers"

        previous_records = [
            item for item in history
            if item.get("name") == phone["name"]
        ]
        record = {
            "name": phone["name"],
            "url": phone["url"],
            "observed_at": observed_at_utc,
            "observed_at_utc": observed_at_utc,
            "observed_at_iran": observed_at_iran,
            "iran_time_period": time_period(now_iran.hour),
            "target_capacity": "8/256",
            "listings": listings,
            "seller_prices": seller_prices,
            "unique_sellers": unique_sellers,
            "market_median": market_median,
            "min_price": min((item["price"] for item in listings), default=None),
            "max_price": max((item["price"] for item in listings), default=None),
            "status": status,
            "data_quality": "seller_listing_capacity_verified" if listings else "no_verified_listing",
            "error": error,
        }
        history.append(record)
        report.append(analyze(phone["name"], record, previous_records, now_iran))
        if status != "ok":
            report.append(f"وضعیت داده: {status}. {error or ''}")

    HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    HISTORY_FILE.write_text(json.dumps(history, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    message = "\n\n".join(report)
    print(message)
    send_telegram(message)


if __name__ == "__main__":
    main()
