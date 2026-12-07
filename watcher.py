import json
import os
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from forecast import forecast_horizons, fx_return_correlation, market_factor_correlations
from market_sources import fetch_emalls_listings, fetch_torob_listings, fetch_digikala_listings, fetch_technolife_listings, fetch_usd_toman, fetch_nerkhara_market, fetch_gdelt_news, fetch_bonbast_market
from quality import audit_record
from public_telegram_sources import fetch_public_telegram_quotes, recent_public_telegram_context
from international_market import (build_iran_usd_series, build_iran_benchmark_usd_series,
    collect_international_history, correlate_international_prices)

ROOT = Path(__file__).parent
WATCHLIST = json.loads((ROOT / "watchlist.json").read_text(encoding="utf-8"))
HISTORY_FILE = ROOT / "data" / "history.json"
VERIFIED_QUOTES_FILE = ROOT / "data" / "verified_quotes.json"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; MobilePriceWatch/2.0)", "Cache-Control": "no-cache, no-store, max-age=0", "Pragma": "no-cache"}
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
    Parse individual price elements from mobile.ir seller cards.
    Each price is matched to the smallest surrounding block that contains
    exactly one price and explicit 8/256 capacity evidence.
    """
    soup = BeautifulSoup(html, "html.parser")
    all_tags = soup.find_all(True)
    order = {id(tag): i for i, tag in enumerate(all_tags)}

    price_elements = []
    for tag in all_tags:
        tag_text = normalize_digits(tag.get_text(" ", strip=True))
        if not PRICE_RE.search(tag_text):
            continue
        if any(PRICE_RE.search(normalize_digits(child.get_text(" ", strip=True)))
               for child in tag.find_all(True)):
            continue
        price_elements.append(tag)

    seller_headings = [tag for tag in all_tags if _is_seller_heading(tag)]
    stop_headings = [
        tag for tag in all_tags
        if tag.name in {"h1", "h2", "h3", "h4", "h5"}
        and "فروشی توسط کاربران" in tag.get_text(" ", strip=True)
    ]

    listings = []
    for price_tag in price_elements:
        position = order[id(price_tag)]
        previous_sellers = [h for h in seller_headings if order[id(h)] < position]
        if not previous_sellers:
            continue
        seller_heading = previous_sellers[-1]
        if any(order[id(h)] < position and order[id(h)] > order[id(seller_heading)]
               for h in stop_headings):
            continue

        price_match = PRICE_RE.search(normalize_digits(price_tag.get_text(" ", strip=True)))
        price = price_value(price_match.group(1)) if price_match else None
        if price is None:
            continue

        evidence = ""
        ancestor = price_tag
        for _ in range(8):
            block_text = normalize_digits(ancestor.get_text(" ", strip=True))
            if len(PRICE_RE.findall(block_text)) > 1:
                break
            if TARGET_CAPACITY_RE.search(block_text) or OTHER_CAPACITY_RE.search(block_text):
                evidence = block_text
                break
            if ancestor.parent is None or ancestor.parent.name in {"body", "html"}:
                break
            ancestor = ancestor.parent

        if not evidence:
            parts = []
            for sibling in price_tag.next_elements:
                if sibling is price_tag:
                    continue
                if isinstance(sibling, str) and any(parent is price_tag for parent in sibling.parents):
                    continue
                if getattr(sibling, "name", None) in {"h2", "h3", "h4", "h5"}:
                    if _is_seller_heading(sibling) or "فروشی توسط کاربران" in sibling.get_text(" ", strip=True):
                        break
                if isinstance(sibling, str):
                    value = normalize_digits(str(sibling).strip())
                    if value and PRICE_RE.search(value):
                        break
                    if value:
                        parts.append(value)
                if len(" ".join(parts)) > 1200:
                    break
            evidence = " ".join(parts)

        has_target = bool(TARGET_CAPACITY_RE.search(evidence))
        has_other = bool(OTHER_CAPACITY_RE.search(evidence))
        if has_target and not has_other:
            seller = seller_heading.get_text(" ", strip=True).replace("صفحه اختصاصی فروشگاه", "").strip()
            seller_anchor = seller_heading.find("a", href=True)
            seller_url = urljoin("https://www.mobile.ir", seller_anchor["href"]) if seller_anchor else None
            listings.append({
                "seller": seller,
                "seller_url": seller_url,
                "price": price,
                "capacity": "8/256",
                "evidence": evidence[:500],
            })

    unique = {}
    for item in listings:
        key = (item["seller"], item["price"], item["capacity"])
        unique[key] = item
    return list(unique.values())



def load_verified_reference_quotes(now_utc, path=VERIFIED_QUOTES_FILE, max_age_hours=24):
    """Load a separately sourced, short-lived price snapshot without training forecasts."""
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        stamp = datetime.fromisoformat(str(payload.get("captured_at_utc", "")).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        age = (now_utc - stamp.astimezone(timezone.utc)).total_seconds()
        if age < -300 or age > max_age_hours * 3600:
            return {}
        result = {}
        for item in payload.get("quotes", []):
            name = item.get("name")
            if not name or item.get("capacity") != "8/256":
                continue
            source_url = str(item.get("source_url") or payload.get("source_url") or "")
            if not source_url.startswith("https://"):
                continue
            rows = item.get("seller_prices", [])
            valid_rows = [
                row for row in rows
                if row.get("capacity") == "8/256"
                and row.get("seller")
                and isinstance(row.get("price"), int)
                and MIN_PRICE <= row["price"] <= MAX_PRICE
                and isinstance(row.get("age_hours"), (int, float))
                and 0 <= row["age_hours"] <= MAX_LISTING_AGE_HOURS
            ]
            if len({row["seller"] for row in valid_rows}) < MIN_SELLERS_FOR_MARKET_PRICE:
                continue
            prices = [row["price"] for row in valid_rows]
            center = int(median(prices))
            if item.get("market_median") != center:
                continue
            result[name] = {
                "capacity": "8/256",
                "market_median": center,
                "min_price": min(prices),
                "max_price": max(prices),
                "unique_sellers": len({row["seller"] for row in valid_rows}),
                "seller_prices": valid_rows,
                "captured_at_utc": stamp.astimezone(timezone.utc).isoformat(),
                "source": payload.get("source") or "mobile.ir",
                "source_url": source_url,
                "use_for_forecast": False,
            }
        return result
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return {}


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


MAX_LISTING_AGE_HOURS = 48


def annotate_listing_freshness(listing, observed_at):
    """Accept only listings with an explicit, recent seller-update age."""
    evidence = normalize_digits(listing.get("evidence", ""))
    match = re.search(
        r"(?:به\s*روز\s*رسانی|بروزرسانی)\s*[:：]?\s*(\d+)\s*(دقیقه|ساعت|روز)\s*پیش",
        evidence,
        re.IGNORECASE,
    )
    if not match:
        listing["freshness_status"] = "unknown"
        listing["age_hours"] = None
        listing["updated_at_utc"] = None
        return listing

    amount = int(match.group(1))
    unit = match.group(2)
    minutes = amount if "دقیقه" in unit else amount * 60 if "ساعت" in unit else amount * 1440
    age_hours = minutes / 60
    listing["age_hours"] = round(age_hours, 2)
    listing["updated_at_utc"] = (observed_at - timedelta(minutes=minutes)).astimezone(timezone.utc).isoformat()
    listing["freshness_status"] = "fresh" if age_hours <= MAX_LISTING_AGE_HOURS else "stale"
    return listing


def seller_key(value):
    """Canonicalize only harmless spelling/spacing variants; do not fuzzy-merge shops."""
    text = str(value or "").strip().casefold().replace("ي", "ی").replace("ك", "ک")
    return re.sub(r"\s+", " ", text)


def summarize_prices(listings):
    """Use one price per normalized seller, excluding stale or undated offers."""
    by_seller = {}
    for item in listings or []:
        seller = seller_key(item.get("seller"))
        if not seller or item.get("freshness_status", "fresh") != "fresh":
            continue
        price = item.get("price")
        if isinstance(price, bool) or not isinstance(price, (int, float)) or not MIN_PRICE <= price <= MAX_PRICE:
            continue
        by_seller.setdefault(seller, []).append(int(price))
    seller_prices = [int(median(values)) for values in by_seller.values()]
    if not seller_prices:
        return None, [], 0
    center = median(seller_prices)
    inliers = [price for price in seller_prices if abs(price - center) / center <= 0.20]
    market = median(inliers) if len(inliers) >= MIN_SELLERS_FOR_MARKET_PRICE else None
    return market, sorted(seller_prices), len(by_seller)


def summarize_provider_prices(listings, min_sellers=MIN_SELLERS_FOR_MARKET_PRICE):
    """Build a source-level median from fresh exact-variant offers, counting each shop once."""
    by_seller = {}
    for item in listings or []:
        seller = seller_key(item.get("seller"))
        price = item.get("price")
        if (not seller or item.get("capacity") != "8/256"
                or item.get("freshness_status") != "fresh"
                or isinstance(price, bool) or not isinstance(price, (int, float))
                or not MIN_PRICE <= price <= MAX_PRICE):
            continue
        age = item.get("age_hours")
        updated_at = item.get("updated_at_utc")
        if updated_at:
            try:
                updated = datetime.fromisoformat(str(updated_at).replace("Z", "+00:00"))
                if updated.tzinfo is None:
                    updated = updated.replace(tzinfo=timezone.utc)
                age = (datetime.now(timezone.utc) - updated.astimezone(timezone.utc)).total_seconds() / 3600
            except (TypeError, ValueError):
                continue
        if not isinstance(age, (int, float)) or not 0 <= age <= MAX_LISTING_AGE_HOURS:
            continue
        if item.get("availability") is False:
            continue
        by_seller.setdefault(seller, []).append(int(price))
    seller_prices = [int(median(values)) for values in by_seller.values()]
    center = median(seller_prices) if seller_prices else None
    inliers = [price for price in seller_prices if center and abs(price - center) / center <= 0.20]
    market = int(median(inliers)) if len(inliers) >= min_sellers else None
    return {
        "market_median": market,
        "unique_sellers": len(by_seller),
        "seller_prices": sorted(seller_prices),
        "eligible": market is not None,
    }


def compare_provider_market_summaries(summaries, tolerance_pct=8.0):
    """Compare independent source medians; never average a divergent set."""
    eligible = {
        source: int(summary["market_median"])
        for source, summary in (summaries or {}).items()
        if isinstance(summary, dict) and isinstance(summary.get("market_median"), (int, float))
        and not isinstance(summary.get("market_median"), bool)
        and MIN_PRICE <= summary["market_median"] <= MAX_PRICE
        and isinstance(summary.get("unique_sellers"), int)
        and summary.get("unique_sellers", 0) >= MIN_SELLERS_FOR_MARKET_PRICE
    }
    values = list(eligible.values())
    if len(values) >= 2:
        center = median(values)
        spread = (max(values) - min(values)) / center * 100 if center else None
        if spread is not None and spread <= tolerance_pct:
            return {
                "status": "agree", "consensus_median": int(median(values)),
                "difference_pct": round(spread, 2), "sources": eligible,
            }
        return {
            "status": "divergence", "consensus_median": None,
            "difference_pct": round(spread, 2) if spread is not None else None,
            "sources": eligible,
        }
    if len(values) == 1:
        source = next(iter(eligible))
        return {
            "status": "mobile_ir_only" if source == "mobile.ir" else f"{source}_only",
            "consensus_median": None, "difference_pct": None, "sources": eligible,
        }
    return {"status": "unavailable", "consensus_median": None, "difference_pct": None, "sources": {}}

def get_recent_torob_context(history, model_name, now_utc, success_minutes=15, failure_minutes=5):
    """Reuse recent Torob results during the bounded sampling chain to avoid excess upstream traffic."""
    for row in reversed(history or []):
        if row.get("name") != model_name:
            continue
        context = row.get("torob")
        if not isinstance(context, dict) or context.get("provider") != "torob_api_v2":
            continue
        stamp = row.get("observed_at_utc") or row.get("observed_at")
        try:
            parsed = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            age_minutes = (now_utc - parsed.astimezone(timezone.utc)).total_seconds() / 60
        except (TypeError, ValueError):
            continue
        is_success = context.get("status") in {"ok", "no_exact_8_256_product", "no_seller_offers", "no_search_results"}
        limit = success_minutes if is_success else failure_minutes
        if 0 <= age_minutes <= limit:
            return {**context, "cache_reused": True, "cache_age_minutes": round(age_minutes, 1)}
    return None


def get_recent_digikala_context(history, model_name, now_utc, success_minutes=15, failure_minutes=5):
    """Reuse recent direct Digikala results during the bounded sampling chain."""
    for row in reversed(history or []):
        if row.get("name") != model_name:
            continue
        context = row.get("digikala")
        if not isinstance(context, dict) or context.get("provider") != "digikala_mcp_v1":
            continue
        stamp = row.get("observed_at_utc") or row.get("observed_at")
        try:
            parsed = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            age_minutes = (now_utc - parsed.astimezone(timezone.utc)).total_seconds() / 60
        except (TypeError, ValueError):
            continue
        is_success = context.get("status") == "ok" and bool(context.get("listings"))
        limit = success_minutes if is_success else failure_minutes
        if 0 <= age_minutes <= limit:
            return {**context, "cache_reused": True, "cache_age_minutes": round(age_minutes, 1)}
    return None


def get_recent_technolife_context(history, model_name, now_utc, success_minutes=15, failure_minutes=5):
    """Reuse recent Technolife seller data without repeatedly querying its marketplace."""
    for row in reversed(history or []):
        if row.get("name") != model_name:
            continue
        context = row.get("technolife")
        if not isinstance(context, dict) or context.get("provider") != "technolife_mcp_v1":
            continue
        stamp = row.get("observed_at_utc") or row.get("observed_at")
        try:
            parsed = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            age_minutes = (now_utc - parsed.astimezone(timezone.utc)).total_seconds() / 60
        except (TypeError, ValueError):
            continue
        is_success = context.get("status") in {"ok", "no_exact_8_256_product", "no_seller_offers"}
        limit = success_minutes if is_success else failure_minutes
        if 0 <= age_minutes <= limit:
            return {**context, "cache_reused": True, "cache_age_minutes": round(age_minutes, 1)}
    return None


def best_fresh_mobile_offer(listings, source_url=None):
    """Return the lowest recent exact-capacity offer plus two runner-up seller prices."""
    by_seller = {}
    for item in listings or []:
        seller = str(item.get("seller") or "").strip()
        price = item.get("price")
        age = item.get("age_hours")
        if (not seller or item.get("capacity") != "8/256"
                or item.get("freshness_status") != "fresh"
                or not isinstance(age, (int, float)) or not 0 <= age <= MAX_LISTING_AGE_HOURS
                or isinstance(price, bool) or not isinstance(price, (int, float))
                or not MIN_PRICE <= price <= MAX_PRICE):
            continue
        key = seller_key(seller)
        current = by_seller.get(key)
        if current is None or price < current["price"]:
            by_seller[key] = {
                "seller": seller,
                "price": int(price),
                "age_hours": age,
                "updated_at_utc": item.get("updated_at_utc"),
                "seller_url": item.get("seller_url"),
                "source_url": item.get("product_url") or source_url,
                "source": item.get("source") or "mobile.ir",
                "shop_score": item.get("shop_score"),
                "trusted": item.get("trusted"),
                "official": item.get("official"),
                "seller_on_time_pct": item.get("seller_on_time_pct"),
                "seller_faultless_pct": item.get("seller_faultless_pct"),
                "sold_by_technolife": item.get("sold_by_technolife"),
                "fast_delivery": item.get("fast_delivery"),
                "warranty": item.get("warranty"),
                "capacity": "8/256",
                "freshness_status": "fresh",
                "stock_verified": False,
                "condition_verified": False,
            }
    ranked = sorted(by_seller.values(), key=lambda item: item["price"])
    if not ranked:
        return None
    return {**ranked[0], "other_offers": ranked[1:3]}


def analyze(name, record, previous_records, now_iran):
    listings = record["listings"]
    comparison = (record.get("source_comparison") or {}).get("status")
    market = record.get("forecast_price")
    if market is None and comparison != "divergence":
        market = record.get("market_median")
    sellers = record.get("unique_sellers", 0)

    if comparison == "divergence":
        spread = (record.get("source_comparison") or {}).get("difference_pct")
        detail = f" اختلاف منابع حدود {spread:.1f}٪ است." if isinstance(spread, (int, float)) else ""
        return f"{name}: منابع مستقل قیمت یکسانی نمی‌دهند؛ قیمت مرجع توافقی صادر نمی‌شود.{detail} پیشنهاد ارزان‌تر جداگانه قابل مشاهده است."

    if not listings:
        return f"{name}: هیچ آگهی فروشگاهی با ظرفیت صریح 8/256 تأیید نشد؛ قیمت وارد تحلیل نشد."
    if market is None:
        return (
            f"{name}: {len(listings)} آگهی 8/256 از {sellers} فروشنده پیدا شد؛ "
            "برای اعلام قیمت مرجع بازار حداقل ۳ فروشنده مستقلِ معتبر لازم است."
        )

    valid_previous = [
        item for item in previous_records
        if (item.get("forecast_price") or item.get("market_median"))
        and item.get("unique_sellers", 0) >= MIN_SELLERS_FOR_MARKET_PRICE
        and item.get("status") == "ok"
        and (item.get("quality_audit") or {}).get("status") in {"passed", "warning"}
        and isinstance(item.get("listing_freshness"), dict)
        and item["listing_freshness"].get("fresh", 0) >= MIN_SELLERS_FOR_MARKET_PRICE
    ]
    message = (
        f"{name}: قیمت مرجع {market:,.0f} تومان؛ "
        f"{sellers} فروشنده mobile.ir و {len(listings)} آگهی 8/256 بررسی شد."
        + ("؛ توافق چند منبع مستقل" if comparison == "agree" else "؛ فقط منبع mobile.ir" if comparison == "mobile_ir_only" else "")
    )
    daily_prices = {}
    for item in valid_previous:
        observed = record_local_datetime(item)
        if observed is not None:
            daily_prices.setdefault(observed.date(), []).append(item.get("forecast_price") or item["market_median"])
    daily_points = [
        (day, median(values)) for day, values in sorted(daily_prices.items())
    ]
    if len(daily_points) < 6:
        return (
            message + f" فقط {len(daily_points)} روز مستقل با داده معتبر در تاریخچه وجود دارد؛ "
            "برای تحلیل روند حداقل ۶ روز مستقل لازم است."
        )

    baseline_records = daily_points[-12:]
    baseline = median(price for _, price in baseline_records)
    change = (market - baseline) / baseline * 100
    if change <= -2:
        signal = "قیمت نسبت به سابقه اخیر پایین‌تر است."
    elif change >= 2:
        signal = "قیمت نسبت به سابقه اخیر بالاتر است."
    else:
        signal = "قیمت نزدیک به محدوده معمول اخیر است."
    return (
        message + f" تغییر نسبت به میانه {len(baseline_records)} روز مستقل معتبر: {change:+.1f}٪. "
        + signal + " این فقط تحلیل روند است، نه پیش‌بینی قطعی."
    )


def send_telegram(message):
    # Detailed routine reports are sent by telegram_report.py once per hour.
    # This function stays disabled to avoid sending a full report every 5-minute sample.
    if os.getenv("TELEGRAM_SEND_REPORTS", "").lower() != "true":
        print("Inline watcher Telegram reports are disabled; hourly report runs separately.")
        return
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("Telegram secrets are not configured; skipping Telegram.")
        return
    from telegram_delivery import telegram_post
    telegram_post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={"chat_id": chat_id, "text": message},
        timeout=20,
    )


def provider_quote_is_fresh(timestamp, now_iran, max_age_hours=6):
    if not timestamp:
        return False
    parsed = None
    for candidate in (timestamp, str(timestamp).replace("/", "-")):
        try:
            parsed = datetime.fromisoformat(candidate)
            break
        except ValueError:
            continue
    if parsed is None:
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=IRAN_TZ)
    age_seconds = (now_iran - parsed.astimezone(IRAN_TZ)).total_seconds()
    return -300 <= age_seconds <= max_age_hours * 3600



def get_recent_news_context(history, now_utc, max_age_minutes=15):
    """Reuse a successful GDELT snapshot to avoid duplicate calls and rate limiting."""
    for row in reversed(history):
        context = row.get("news_context")
        if not isinstance(context, dict) or context.get("triage_version") != 4:
            continue
        status = context.get("status")
        if status == "unavailable":
            if "429" not in str(context.get("error") or ""):
                continue
            cache_limit = min(max_age_minutes, 5)
        elif status == "ok":
            cache_limit = max_age_minutes
        else:
            continue
        stamp = context.get("fetched_at_utc")
        if not stamp:
            continue
        try:
            parsed = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            age = (now_utc - parsed.astimezone(timezone.utc)).total_seconds()
        except (TypeError, ValueError):
            continue
        if -300 <= age <= cache_limit * 60:
            return {**context, "cache_reused": True}
    return None


def main():
    history = load_history()
    international_history = collect_international_history(ROOT / "data" / "international_history.json")
    try:
        external_product_history = json.loads((ROOT / "data" / "external_history.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        external_product_history = {"products": []}
    iran_fx_history = international_history.get("iran_usd_toman_series", [])
    now_utc = datetime.now(timezone.utc)
    now_iran = now_utc.astimezone(IRAN_TZ)
    observed_at_utc = now_utc.isoformat()
    observed_at_iran = now_iran.isoformat()
    fx_quote = fetch_usd_toman()
    secondary_market = fetch_nerkhara_market()
    independent_market = fetch_bonbast_market()
    news_context = get_recent_news_context(history, now_utc) or fetch_gdelt_news()
    verified_quotes = load_verified_reference_quotes(now_utc)
    public_telegram_context = recent_public_telegram_context(history, WATCHLIST, now_utc) or fetch_public_telegram_quotes(WATCHLIST, now_utc)
    fx_ts = fx_quote.get("provider_timestamp")
    fx_fresh = False
    if fx_quote.get("usd_toman") and fx_ts and fx_quote.get("provider_time_is_intraday"):
        try:
            fx_datetime = datetime.fromisoformat(fx_ts)
            if fx_datetime.tzinfo is None:
                fx_datetime = fx_datetime.replace(tzinfo=IRAN_TZ)
            age_seconds = (now_iran - fx_datetime.astimezone(IRAN_TZ)).total_seconds()
            fx_fresh = -300 <= age_seconds <= 6 * 60 * 60
        except ValueError:
            fx_fresh = False
    if not fx_fresh:
        fx_quote["status"] = "stale" if fx_quote.get("usd_toman") else fx_quote.get("status", "unavailable")
        fx_quote["usd_toman"] = None
    gold18_fresh = bool(fx_quote.get("gold18_toman") and provider_quote_is_fresh(fx_quote.get("gold18_timestamp"), now_iran))
    aed_fresh = bool(fx_quote.get("aed_toman") and provider_quote_is_fresh(fx_quote.get("aed_timestamp"), now_iran))
    ounce_fresh = bool(fx_quote.get("gold_ounce_usd") and provider_quote_is_fresh(fx_quote.get("gold_ounce_timestamp"), now_iran))
    if not gold18_fresh: fx_quote["gold18_toman"] = None
    if not aed_fresh: fx_quote["aed_toman"] = None
    if not ounce_fresh: fx_quote["gold_ounce_usd"] = None
    report = [
        f"گزارش پایش قیمت گوشی | {now_iran:%Y-%m-%d %H:%M:%S} به وقت ایران",
        "قیمت مرجع فقط از آگهی فروشگاهی محاسبه می‌شود که متن فروشنده ظرفیت 8/256 را صریحاً اعلام کرده باشد.",
        "قیمت هر فروشنده یک‌بار شمرده می‌شود؛ قیمت مرجع، میانه فروشندگان است نه ارزان‌ترین آگهی.",
        "سوابق قدیمی حفظ شده‌اند، اما رکوردهای فاقد جزئیات فروشنده و ظرفیت در تحلیل معتبر شمرده نمی‌شوند.",
    ]
    if fx_quote.get("usd_toman"):
        report.append(
            f"دلار آزاد: {fx_quote['usd_toman']:,.0f} تومان | منبع: TGJU | زمان منبع: {fx_ts or 'نامشخص'}"
        )
    else:
        report.append("نرخ دلار آزاد فعلاً در دسترس یا به‌روز نیست؛ در تحلیل این نوبت استفاده نمی‌شود.")
    bonbast_usd = independent_market.get("usd_toman")
    if bonbast_usd:
        usd_diff = abs(fx_quote.get("usd_toman") - bonbast_usd) / ((fx_quote.get("usd_toman") + bonbast_usd) / 2) * 100 if fx_quote.get("usd_toman") else None
        report.append(
            f"تطبیق مستقل Bonbast: دلار {bonbast_usd:,.0f} تومان"
            + (f" | اختلاف با TGJU: {usd_diff:.2f}٪" if usd_diff is not None else " | TGJU در این نوبت مقدار معتبر ندارد")
            + f" | زمان منبع: {independent_market.get('timestamp_utc')}."
        )
        if usd_diff is not None and usd_diff > 5:
            report.append("⚠️ اختلاف دلار TGJU و Bonbast بیش از ۵٪ است؛ نرخ ارز این نوبت برای تحلیل حساسیت‌دار علامت‌گذاری شد.")
    else:
        bonbast_error = str(independent_market.get("error") or "").strip()
        diagnostic = f" | علت فنی: {bonbast_error[:180]}" if bonbast_error else ""
        report.append(
            "منبع مستقل Bonbast در این نوبت نرخ تازه و معتبر نداد؛ "
            "نرخ TGJU بدون تأیید مستقل استفاده می‌شود." + diagnostic
        )
    secondary_quotes = secondary_market.get("quotes", {})
    secondary_labels = {"usd": "دلار", "gold18": "طلای ۱۸ عیار", "aed": "درهم", "ounce": "اونس جهانی"}
    primary_values = {
        "usd": fx_quote.get("usd_toman"),
        "gold18": fx_quote.get("gold18_toman"),
        "aed": fx_quote.get("aed_toman"),
        "ounce": fx_quote.get("gold_ounce_usd"),
    }
    secondary_comparison = {}
    for key, label in secondary_labels.items():
        quote = secondary_quotes.get(key)
        primary = primary_values.get(key)
        if quote and primary:
            difference = abs(float(primary) - float(quote["value"])) / ((float(primary) + float(quote["value"])) / 2) * 100
            secondary_comparison[key] = round(difference, 2)
            state = "نزدیک" if difference <= 5 else "اختلاف قابل بررسی"
            report.append(
                f"تأیید کمکی NerkhAra برای {label}: {quote['value']:,.2f} "
                f"(اختلاف با TGJU: {difference:.2f}٪؛ {quote['sources']} منبع؛ "
                f"پراکندگی منابع {quote['spread_pct']:.2f}٪؛ زمان {quote['timestamp']}؛ {state})."
            )
        elif quote:
            report.append(
                f"تأیید کمکی NerkhAra برای {label}: {quote['value']:,.2f} "
                f"(TGJU در این نوبت مقدار قابل مقایسه ندارد؛ {quote['sources']} منبع)."
            )
    if not secondary_quotes:
        report.append("تأیید کمکی NerkhAra در این نوبت داده تازه و قابل‌اعتبارسنجی نداشت.")
    # News is stored for internal analysis only; never include headlines or links in reports.\n\n    if gold18_fresh:
        report.append(f"طلای ۱۸ عیار: {fx_quote['gold18_toman']:,.0f} تومان/گرم | زمان منبع: {fx_quote['gold18_timestamp']}")
    else:
        report.append("قیمت طلای ۱۸ عیار به‌روز و قابل تأیید نیست؛ در تحلیل این نوبت استفاده نمی‌شود.")
    if aed_fresh:
        report.append(f"درهم آزاد: {fx_quote['aed_toman']:,.0f} تومان | زمان منبع: {fx_quote['aed_timestamp']}")
    if ounce_fresh:
        report.append(f"اونس جهانی طلا: {fx_quote['gold_ounce_usd']:,.2f} دلار | زمان منبع: {fx_quote['gold_ounce_timestamp']}")

    for phone in WATCHLIST:
        listings, status, error = [], "ok", None
        source_fetch = {"cache_age_seconds": None, "server_date": None, "last_modified": None,
                        "etag": None, "cache_control": None, "started_at_utc": None,
                        "completed_at_utc": None}
        try:
            fetch_started = datetime.now(timezone.utc)
            response = requests.get(phone["url"], headers=HEADERS, timeout=25)
            fetch_completed = datetime.now(timezone.utc)
            response.raise_for_status()
            try:
                cache_age = float(response.headers.get("Age")) if response.headers.get("Age") else None
            except (TypeError, ValueError):
                cache_age = None
            source_fetch = {
                "cache_age_seconds": cache_age,
                "server_date": response.headers.get("Date"),
                "last_modified": response.headers.get("Last-Modified"),
                "etag": response.headers.get("ETag"),
                "cache_control": response.headers.get("Cache-Control"),
                "started_at_utc": fetch_started.isoformat(),
                "completed_at_utc": fetch_completed.isoformat(),
                "cache_bypass_requested": True,
            }
            listings = extract_listings(response.text)
            observed_dt = datetime.fromisoformat(observed_at_iran)
            listings = [annotate_listing_freshness(item, observed_dt) for item in listings]
            if not listings:
                status = "no_verified_8_256"
        except Exception as exc:
            status, error = "fetch_error", str(exc)[:250]

        market_median, seller_prices, unique_sellers = summarize_prices(listings)
        provider_market_summaries = {
            "mobile.ir": {
                "market_median": int(market_median) if market_median is not None else None,
                "unique_sellers": unique_sellers,
                "seller_prices": seller_prices,
                "eligible": market_median is not None,
            },
        }
        verified_reference = verified_quotes.get(phone["name"])

        emalls = fetch_emalls_listings(phone.get("emalls_query", phone["name"]), phone.get("emalls_model_terms", []), phone.get("emalls_exclude_terms", []))
        emalls_listings = emalls.get("listings", [])
        torob = get_recent_torob_context(history, phone["name"], now_utc) or fetch_torob_listings(
            phone.get("torob_query", phone.get("emalls_query", phone["name"])),
            phone.get("emalls_model_terms", []),
            phone.get("emalls_exclude_terms", []),
        )
        torob_listings = torob.get("listings", [])
        digikala = get_recent_digikala_context(history, phone["name"], now_utc) or fetch_digikala_listings(
            phone.get("digikala_query", phone.get("emalls_query", phone["name"])),
            phone.get("emalls_model_terms", []),
            phone.get("emalls_exclude_terms", []),
        )
        digikala_listings = digikala.get("listings", [])
        technolife = get_recent_technolife_context(history, phone["name"], now_utc) or fetch_technolife_listings(
            phone.get("technolife_query", phone.get("emalls_query", phone["name"])),
            phone.get("emalls_model_terms", []),
            phone.get("emalls_exclude_terms", []),
        )
        technolife_listings = technolife.get("listings", [])
        # Emalls currently exposes no reliable per-offer update timestamp in the parsed offer data.
        # Keep these offers visible, but do not use undated offers in the market median.
        emalls_listings = [
            {**item, "freshness_status": "unknown", "age_hours": None, "updated_at_utc": None}
            for item in emalls_listings
        ]
        emalls_median, emalls_seller_prices, emalls_unique_sellers = summarize_prices(emalls_listings)
        for source_name, source_listings in (
            ("technolife", technolife_listings),
            ("torob", torob_listings),
            ("digikala", digikala_listings),
        ):
            provider_market_summaries[source_name] = summarize_provider_prices(source_listings)

        comparison_result = compare_provider_market_summaries(provider_market_summaries)
        source_difference_pct = comparison_result["difference_pct"]
        consensus_median = comparison_result["consensus_median"]
        source_comparison_status = comparison_result["status"]
        eligible_sources = comparison_result["sources"]

        if listings and market_median is None:
            status = "insufficient_sellers" if unique_sellers < MIN_SELLERS_FOR_MARKET_PRICE else "market_unreliable_after_outlier_filter"

        previous_records = [
            item for item in history
            if item.get("name") == phone["name"]
            and isinstance(item.get("listing_freshness"), dict)
            and item["listing_freshness"].get("fresh", 0) >= MIN_SELLERS_FOR_MARKET_PRICE
        ]
        record = {
            "name": phone["name"],
            "url": phone["url"],
            "observed_at": observed_at_utc,
            "observed_at_utc": observed_at_utc,
            "observed_at_iran": observed_at_iran,
            "source_fetch": source_fetch,
            "iran_time_period": time_period(now_iran.hour),
            "target_capacity": "8/256",
            "listings": listings,
            "listing_freshness": {
                "fresh": sum(x.get("freshness_status") == "fresh" for x in listings),
                "stale": sum(x.get("freshness_status") == "stale" for x in listings),
                "unknown": sum(x.get("freshness_status") == "unknown" for x in listings),
                "max_age_hours": MAX_LISTING_AGE_HOURS,
            },
            "seller_prices": seller_prices,
            "unique_sellers": unique_sellers,
            "raw_unique_sellers": len({x.get("seller") for x in listings if x.get("seller")}),
            "market_median": market_median,
            "best_fresh_offer": best_fresh_mobile_offer(listings + torob_listings + digikala_listings + technolife_listings, phone["url"]),
            "fresh_min_price": min((item["price"] for item in listings
                                    if item.get("freshness_status") == "fresh"
                                    and item.get("capacity") == "8/256"
                                    and isinstance(item.get("age_hours"), (int, float))
                                    and 0 <= item["age_hours"] <= MAX_LISTING_AGE_HOURS), default=None),
            "verified_reference_quote": verified_reference,
            "public_telegram_quotes": public_telegram_context.get("quotes_by_model", {}).get(phone["name"], []),
            "public_telegram_context": public_telegram_context,
            "technolife": {
                "provider": technolife.get("provider"),
                "status": technolife.get("status"),
                "product_id": technolife.get("product_id"),
                "product_title": technolife.get("product_title"),
                "product_url": technolife.get("product_url"),
                "search_titles": technolife.get("search_titles", []),
                "listings": technolife_listings,
                "fresh_count": sum(x.get("freshness_status") == "fresh" for x in technolife_listings),
                "error": technolife.get("error"),
            },
            "digikala": {
                "provider": digikala.get("provider"),
                "status": digikala.get("status"),
                "product_id": digikala.get("product_id"),
                "product_title": digikala.get("product_title"),
                "product_url": digikala.get("product_url"),
                "search_titles": digikala.get("search_titles", []),
                "listings": digikala_listings,
                "fresh_count": sum(x.get("freshness_status") == "fresh" for x in digikala_listings),
                "error": digikala.get("error"),
            },
            "torob": {
                "provider": torob.get("provider"),
                "status": torob.get("status"),
                "product_id": torob.get("product_id"),
                "product_title": torob.get("product_title"),
                "product_url": torob.get("product_url"),
                "search_titles": torob.get("search_titles", []),
                "listings": torob_listings,
                "fresh_count": sum(x.get("freshness_status") == "fresh" for x in torob_listings),
                "stale_count": sum(x.get("freshness_status") == "stale" for x in torob_listings),
                "unknown_count": sum(x.get("freshness_status") == "unknown" for x in torob_listings),
                "error": torob.get("error"),
            },
            "emalls": {
                "status": emalls.get("status"),
                "product_id": emalls.get("product_id"),
                "product_title": emalls.get("product_title"),
                "url": emalls.get("url"),
                "search_titles": emalls.get("search_titles", []),
                "listings": emalls_listings,
                "listing_freshness": {
                    "fresh": sum(x.get("freshness_status") == "fresh" for x in emalls_listings),
                    "stale": sum(x.get("freshness_status") == "stale" for x in emalls_listings),
                    "unknown": sum(x.get("freshness_status") == "unknown" for x in emalls_listings),
                    "note": "Emalls offer update timestamps are not currently exposed by the parser.",
                },
                "seller_prices": emalls_seller_prices,
                "unique_sellers": emalls_unique_sellers,
                "market_median": emalls_median,
                "error": emalls.get("error"),
            },
            "provider_market_summaries": provider_market_summaries,
            "source_comparison": {
                "status": source_comparison_status,
                "difference_pct": round(source_difference_pct, 2) if source_difference_pct is not None else None,
                "source_count": len(eligible_sources),
                "sources": eligible_sources,
                "minimum_independent_sellers_per_source": MIN_SELLERS_FOR_MARKET_PRICE,
            },
            "consensus_median": consensus_median,
            "forecast_price": (
                consensus_median if consensus_median is not None
                else market_median if source_comparison_status in {"mobile_ir_only", "unavailable"}
                else None
            ),
            "fx_provider": fx_quote.get("provider"),
            "secondary_market_provider": secondary_market.get("provider"),
            "secondary_market_status": secondary_market.get("status"),
            "secondary_market_quotes": secondary_quotes,
            "secondary_market_comparison_pct": secondary_comparison,
            "news_context": news_context if phone["name"] == WATCHLIST[0]["name"] else None,
            "bonbast_market": independent_market if phone["name"] == WATCHLIST[0]["name"] else None,
            "usd_toman": fx_quote.get("usd_toman"),
            "fx_provider_timestamp": fx_quote.get("provider_timestamp"),
            "fx_status": fx_quote.get("status"),
            "gold18_toman": fx_quote.get("gold18_toman"),
            "gold18_timestamp": fx_quote.get("gold18_timestamp"),
            "gold18_status": "ok" if gold18_fresh else "stale_or_unavailable",
            "aed_toman": fx_quote.get("aed_toman"),
            "aed_timestamp": fx_quote.get("aed_timestamp"),
            "aed_status": "ok" if aed_fresh else "stale_or_unavailable",
            "gold_ounce_usd": fx_quote.get("gold_ounce_usd"),
            "gold_ounce_timestamp": fx_quote.get("gold_ounce_timestamp"),
            "gold_ounce_status": "ok" if ounce_fresh else "stale_or_unavailable",
            "min_price": min((item["price"] for item in listings), default=None),
            "max_price": max((item["price"] for item in listings), default=None),
            "status": status,
            "data_quality": "seller_claim_matches_target_capacity" if listings else "no_verified_listing",
            "error": error,
        }
        if verified_reference:
            report.append(
                f"مرجع قیمت مستقلِ ثبت‌شده (صرفاً snapshot، نه ورودی پیش‌بینی): "
                f"{verified_reference['market_median']:,.0f} تومان؛ "
                f"بازه {verified_reference['min_price']:,.0f} تا {verified_reference['max_price']:,.0f}؛ "
                f"{verified_reference['unique_sellers']} فروشنده؛ منبع {verified_reference['source']}؛ "
                f"ثبت {verified_reference['captured_at_utc']} UTC؛ "
                f"{verified_reference['source_url']}"
            )
        partner_quotes = public_telegram_context.get("quotes_by_model", {}).get(phone["name"], [])
        if partner_quotes:
            report.append(
                f"سرنخ‌های کانال‌های عمومی تلگرام: {len(partner_quotes)} قیمت دقیق 8/256 در ۴۸ ساعت اخیر؛ "
                "این قیمت‌ها تأیید موجودی/شرایط معامله نشده‌اند و وارد میانه بازار یا هشدار خرید نمی‌شوند."
            )
            for lead in partner_quotes[:3]:
                report.append(
                    f"  • {lead['price']:,.0f} تومان | {lead['seller']} | "
                    f"انتشار: {lead['posted_at_utc']} | {lead['source_url']}"
                )
        else:
            report.append(
                "کانال‌های عمومی تلگرام: در این نوبت قیمت قابل‌استخراجِ دقیق 8/256 برای این مدل پیدا نشد؛ "
                "قیمت مبهم یا فاقد تاریخ کنار گذاشته شد."
            )

        record["quality_audit"] = audit_record(record, previous_records)
        qa = record["quality_audit"]
        if listings:
            freshness = record["listing_freshness"]
            report.append(
                f"تازگی آگهی‌های mobile.ir: {freshness['fresh']} تازه (حداکثر ۴۸ ساعت)، "
                f"{freshness['stale']} قدیمی و {freshness['unknown']} بدون زمان به‌روزرسانی؛ "
                "موارد قدیمی و نامشخص در قیمت مرجع محاسبه نمی‌شوند."
            )
        if qa["status"] == "rejected":
            record["status"] = "quality_rejected"
            record["forecast_price"] = None
            report.append(f"کنترل کیفیت {phone['name']}: رد شد؛ پیش‌بینی این نمونه متوقف شد. موارد: {', '.join(qa['errors'])}")
        elif qa["status"] == "warning":
            report.append(f"کنترل کیفیت {phone['name']}: هشدار برای بازبینی؛ {', '.join(qa['warnings'])}")
        else:
            report.append(f"کنترل کیفیت {phone['name']}: تمام آزمون‌های داده‌ای این نمونه موفق بود.")

        history.append(record)
        if qa["status"] != "rejected":
            report.append(analyze(phone["name"], record, previous_records, now_iran))
            if consensus_median is not None:
                report.append(f"قیمت توافقی منابع مستقل: {consensus_median:,.0f} تومان (میانه میانه‌های فروشندگان).")
        if technolife_listings:
            technolife_lowest = min(technolife_listings, key=lambda x: x["price"])
            report.append(
                f"تکنولایف: {len(technolife_listings)} پیشنهاد دقیق 8/256؛ "
                f"کمترین قیمت {technolife_lowest['price']:,.0f} تومان از {technolife_lowest['seller']}؛ "
                f"محصول: {technolife.get('product_url') or 'لینک در دسترس نیست'}"
            )
        else:
            report.append(f"تکنولایف: پیشنهاد دقیق دریافت نشد ({technolife.get('status')})." +
                          (f" علت: {technolife.get('error')}" if technolife.get("error") else ""))
        if digikala_listings:
            digikala_lowest = min(digikala_listings, key=lambda x: x["price"])
            report.append(
                f"دیجی‌کالا مستقیم: {len(digikala_listings)} پیشنهاد دقیق 8/256؛ "
                f"قیمت {digikala_lowest['price']:,.0f} تومان از {digikala_lowest['seller']}؛ "
                f"محصول: {digikala.get('product_url') or 'لینک در دسترس نیست'}"
            )
        else:
            report.append(f"دیجی‌کالا مستقیم: پیشنهاد دقیق دریافت نشد ({digikala.get('status')})." +
                          (f" علت: {digikala.get('error')}" if digikala.get("error") else ""))
        if torob_listings:
            torob_fresh = sum(x.get("freshness_status") == "fresh" for x in torob_listings)
            torob_unknown = sum(x.get("freshness_status") == "unknown" for x in torob_listings)
            torob_lowest = min(torob_listings, key=lambda x: x["price"])
            report.append(
                f"ترب: {len(torob_listings)} پیشنهاد از {len({x['seller'] for x in torob_listings})} فروشنده؛ "
                f"کمترین {torob_lowest['price']:,.0f} تومان؛ تازه: {torob_fresh}، زمان نامشخص: {torob_unknown}. "
                f"محصول: {torob.get('product_url') or 'لینک در دسترس نیست'}"
            )
        else:
            report.append(f"ترب: پیشنهاد تأییدشده‌ای دریافت نشد ({torob.get('status')})." +
                          (f" علت: {torob.get('error')}" if torob.get("error") else ""))
        if emalls_median:
            report.append(f"ایمالز: میانه {emalls_median:,.0f} تومان از {emalls_unique_sellers} فروشنده؛ وضعیت مقایسه: {source_comparison_status}.")
        elif emalls_listings:
            report.append(
                f"ایمالز: {len(emalls_listings)} پیشنهاد فروشنده دریافت شد، اما زمان به‌روزرسانی مستقل و قابل اتکا در دسترس نیست؛ "
                "برای جلوگیری از استفاده از قیمت قدیمی، این پیشنهادها فقط نمایشی هستند و وارد قیمت مرجع نمی‌شوند."
            )
        else:
            candidates = "؛ ".join(emalls.get("search_titles", [])[:4])
            report.append(f"ایمالز: داده معتبر دریافت نشد ({emalls.get('status')})." + (f" نتایج جستجو: {candidates}" if candidates else ""))

        model_history = previous_records + [record]
        forecast = forecast_horizons(model_history)
        for horizon in ("1", "3", "7"):
            item = forecast["forecasts"].get(horizon, {})
            if item.get("status") == "ok":
                report.append(
                    f"پیش‌بینی {horizon} روزه: {item['predicted_price']:,.0f} تومان "
                    f"(بازه تقریبی {item['lower']:,.0f} تا {item['upper']:,.0f})؛ "
                    f"روش {item['method']}؛ خطای آزمون گذشته‌نگر {item['backtest_mape_pct']}٪؛ "
                    f"اطمینان {item['confidence']}."
                )
            else:
                report.append(
                    f"پیش‌بینی {horizon} روزه هنوز فعال نیست؛ داده روزانه/آزمون کافی نیست "
                    f"({forecast.get('daily_points', 0)} روز و {item.get('backtest_samples', 0)} نمونه آزمون)."
                )
        record["forecast"] = forecast
        fx_corr = fx_return_correlation(model_history)
        record["fx_correlation"] = fx_corr
        factor_corr = market_factor_correlations(model_history)
        record["market_factor_correlations"] = factor_corr
        international_product = next(
            (item for item in international_history.get("products", [])
             if item.get("watchlist_name") == phone["name"] and item.get("capacity") == "8/256"),
            None,
        )
        international_series = international_product.get("series", []) if international_product else []
        iran_usd_series = build_iran_usd_series(model_history + [record])
        international_corr = correlate_international_prices(
            iran_usd_series, international_series, max_lag_days=14, min_samples=6,
            as_of=now_utc.date(),
        )
        international_corr["source_id"] = international_product.get("source_id") if international_product else None
        international_corr["source_url"] = international_product.get("source_url") if international_product else None
        record["international_price_correlation"] = international_corr
        iran_benchmark_series = build_iran_benchmark_usd_series(
            external_product_history, iran_fx_history, phone["name"]
        )
        # This comparison is explicitly retrospective and exploratory: it may use
        # stale public history to study past co-movement, but can never affect buying.
        benchmark_corr = correlate_international_prices(
            iran_benchmark_series, international_series, max_lag_days=14, min_samples=6,
        )
        global_days = sorted(
            point.get("date") for point in international_series
            if point.get("date")
        )
        global_latest = date.fromisoformat(global_days[-1]) if global_days else None
        global_age_days = (now_utc.date() - global_latest).days if global_latest else None
        benchmark_corr["iran_series_scope"] = "single_marketplace_benchmark"
        benchmark_corr["iran_series_observations"] = len(iran_benchmark_series)
        benchmark_corr["global_latest_date"] = global_latest.isoformat() if global_latest else None
        benchmark_corr["global_age_days"] = global_age_days
        benchmark_corr["current_usable"] = bool(global_age_days is not None and global_age_days <= 14)
        benchmark_corr["validated_for_decision"] = False
        benchmark_corr["decision_eligible"] = False
        record["international_benchmark_correlation"] = benchmark_corr
        if benchmark_corr.get("status") == "ok":
            report.append(
                f"آرشیو تاریخی ایران (تک‌فروشگاهی) در برابر قیمت جهانی: "
                f"همبستگی {benchmark_corr['correlation']}، تأخیر {benchmark_corr['best_lag_days']} روز، "
                f"آزمون خارج از نمونه {benchmark_corr.get('holdout_correlation')}؛ "
                f"تازگی داده جهانی: {global_age_days} روز؛ "
                + ("برای بررسی وضعیت فعلی به‌اندازه کافی تازه است، اما همچنان فقط شاخص تک‌فروشگاهی است."
                   if benchmark_corr["current_usable"] else
                   "داده جهانی قدیمی است و فقط برای مطالعه تاریخی قابل استفاده است؛ "
                   "این نتیجه هرگز توصیه خرید را تغییر نمی‌دهد.")
            )
        elif iran_benchmark_series:
            report.append(
                f"آرشیو تاریخی تک‌فروشگاهی ایران موجود است ({len(iran_benchmark_series)} نقطه)، "
                f"اما مقایسه جهانی هنوز کافی/تازه نیست ({benchmark_corr.get('status')})."
            )
        if international_corr.get("status") == "ok":
            report.append(
                f"رابطه قیمت جهانی و ایران: همبستگی {international_corr['correlation']}، "
                f"تأخیر محتمل {international_corr['best_lag_days']} روز، "
                f"آزمون خارج از نمونه {international_corr.get('holdout_correlation')}؛ "
                f"وضعیت اثرگذاری بر تصمیم: {'تأییدشده' if international_corr.get('validated_for_decision') else 'هنوز تأییدنشده'}."
            )
        else:
            report.append(
                f"رابطه قیمت جهانی و ایران هنوز قابل محاسبه نیست؛ "
                f"تعداد نقاط خارجی {len(international_series)} و نقاط روزانه ایران {len(iran_usd_series)}."
            )
        if fx_corr["status"] == "ok":
            report.append(
                f"همبستگی تغییر روزانه قیمت گوشی با دلار: {fx_corr['correlation']} "
                f"بر اساس {fx_corr['samples']} تغییر روزانه؛ همبستگی به‌تنهایی رابطه علت‌ومعلولی نیست."
            )
        for factor, label in (("gold18_toman", "طلای ۱۸ عیار"), ("aed_toman", "درهم"), ("gold_ounce_usd", "اونس جهانی")):
            item = factor_corr.get(factor, {})
            if item.get("status") == "ok":
                report.append(
                    f"همبستگی تغییر روزانه قیمت گوشی با {label}: {item['correlation']} "
                    f"بر اساس {item['samples']} تغییر روزانه؛ این شاخص علت‌ومعلول را اثبات نمی‌کند."
                )
        if status != "ok":
            report.append(f"وضعیت داده: {status}. {error or ''}")

    HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    HISTORY_FILE.write_text(json.dumps(history, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    message = "\n\n".join(report)
    print(message)
    send_telegram(message)


if __name__ == "__main__":
    main()
