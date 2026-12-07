"""Public Telegram price leads. These are unverified leads, never market-price inputs."""
import re
from datetime import datetime, timedelta, timezone

import requests
from bs4 import BeautifulSoup

CHANNELS = (
    ("B2Bring", "b2bring"),
    ("لیست قیمت موبایل", "mobileprice"),
    ("بانک علاءالدین و چارسو", "alaedin_charsoo"),
    ("Zeus Market", "zeusmarket_ir"),
    ("موبایل فراتل", "faratel545"),
    ("بف‌کالا", "befkala_mobileomde"),
    ("کسری پلاس", "kasrapars"),
    ("Vahid612", "ListVahid612"),
)
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; MobilePriceWatch/2.0)"}
DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
PRICE_RE = re.compile(r"([0-9۰-۹٠-٩][0-9۰-۹٠-٩,،٬.\s]{5,})\s*(?:تومان|تومن)", re.I)
CAPACITY_RE = re.compile(r"(?:\b8\s*/\s*256\b|\b256\s*/\s*8\b|(?:رم|رام|ram)\s*8\b.{0,45}256|256.{0,45}(?:رم|رام|ram)\s*8)", re.I)


def _digits(value):
    return str(value or "").translate(DIGITS).replace("٬", ",")


def _normalize(value):
    text = _digits(value).lower()
    for old, new in (("شیائومی", "xiaomi"), ("ردمی", "redmi"), ("نوت", "note"),
                     ("آنر", "honor"), ("گلوبال", "global"), ("گیگابایت", "gb"),
                     ("حافظه داخلی", "storage"), ("رم", "ram"), ("رام", "ram")):
        text = text.replace(old, new)
    text = re.sub(r"14\s*(?:s|اس)", "14s", text)
    return re.sub(r"\s+", " ", text)


def _matches_model(text, phone):
    normalized = _normalize(text)
    terms = set(phone.get("emalls_model_terms", []))
    if not CAPACITY_RE.search(normalized):
        return False
    if "honor" in terms:
        matched = "honor" in normalized and re.search(r"\bx7d\b", normalized)
    else:
        number = next((term for term in ("14s", "15", "17") if term in terms), None)
        matched = all(token in normalized for token in ("xiaomi", "redmi", "note")) and bool(
            re.search(rf"\b{re.escape(number)}\b", normalized)
        ) if number else False
        if matched and "4g" in terms:
            matched = bool(re.search(r"\b4\s*g\b|\b4g\b|4جی", normalized))
        if matched and "global" in terms:
            matched = "global" in normalized
    if not matched:
        return False
    excluded = set(phone.get("emalls_exclude_terms", []))
    if "pro" in excluded and re.search(r"\bpro\b", normalized):
        return False
    if "5g" in excluded and re.search(r"\b5g\b", normalized):
        return False
    if "china" in excluded and "china" in normalized:
        return False
    return True


def _post_price(text):
    values = set()
    for match in PRICE_RE.finditer(_digits(text)):
        raw = re.sub(r"\D", "", match.group(1))
        if not raw:
            continue
        value = int(raw)
        if 10_000_000 <= value <= 300_000_000:
            values.add(value)
    # A post with multiple plausible prices cannot be safely tied to one model.
    return next(iter(values)) if len(values) == 1 else None


def parse_public_channel(html, channel_name, channel_username, phone, now=None):
    now = now or datetime.now(timezone.utc)
    soup = BeautifulSoup(html, "html.parser")
    leads = []
    for post in soup.select("div.tgme_widget_message"):
        body = post.select_one(".tgme_widget_message_text")
        time_tag = post.select_one("time[datetime]")
        if body is None or time_tag is None:
            continue
        try:
            posted = datetime.fromisoformat(time_tag.get("datetime").replace("Z", "+00:00"))
            if posted.tzinfo is None:
                posted = posted.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            continue
        age = (now - posted.astimezone(timezone.utc)).total_seconds()
        if age < -300 or age > 48 * 3600:
            continue
        text = body.get_text(" ", strip=True)
        if not _matches_model(text, phone):
            continue
        price = _post_price(text)
        if price is None:
            continue
        post_link = post.select_one("a.tgme_widget_message_date")
        url = post_link.get("href") if post_link else f"https://t.me/{channel_username}"
        leads.append({
            "seller": channel_name,
            "channel": channel_username,
            "price": price,
            "capacity": "8/256",
            "source": "public_telegram",
            "source_url": url,
            "posted_at_utc": posted.astimezone(timezone.utc).isoformat(),
            "observed_at_utc": now.astimezone(timezone.utc).isoformat(),
            "age_hours": round(max(0, age) / 3600, 1),
            "verification": "unverified_public_post",
            "eligible_for_market_median": False,
            "eligible_for_buy_alert": False,
            "post_text_excerpt": text[:500],
        })
    return leads


def fetch_public_telegram_quotes(watchlist, now=None):
    now = now or datetime.now(timezone.utc)
    result = {phone["name"]: [] for phone in watchlist}
    diagnostics = []
    for channel_name, username in CHANNELS:
        url = f"https://t.me/s/{username}"
        try:
            response = requests.get(url, headers=HEADERS, timeout=12)
            response.raise_for_status()
            for phone in watchlist:
                result[phone["name"]].extend(
                    parse_public_channel(response.text, channel_name, username, phone, now)
                )
            diagnostics.append({"channel": username, "status": "ok"})
        except requests.RequestException as exc:
            diagnostics.append({"channel": username, "status": "unavailable", "error": str(exc)[:160]})
    for name in result:
        unique = {}
        for lead in result[name]:
            key = (lead["channel"], lead["source_url"], lead["price"])
            unique[key] = lead
        result[name] = sorted(unique.values(), key=lambda item: item["posted_at_utc"], reverse=True)[:10]
    return {
        "status": "ok" if any(item["status"] == "ok" for item in diagnostics) else "unavailable",
        "fetched_at_utc": now.astimezone(timezone.utc).isoformat(),
        "channels": diagnostics,
        "quotes_by_model": result,
        "methodology": "Public Telegram posts only; exact model and explicit 8/256 plus one unambiguous Toman price; last 48 hours. Unverified leads are excluded from market medians and buy alerts.",
    }


def recent_public_telegram_context(history, watchlist, now=None, max_age_minutes=20):
    now = now or datetime.now(timezone.utc)
    by_model = {}
    for phone in watchlist:
        for row in reversed(history):
            if row.get("name") != phone["name"]:
                continue
            context = row.get("public_telegram_context")
            if not isinstance(context, dict) or context.get("status") != "ok":
                continue
            try:
                fetched = datetime.fromisoformat(context["fetched_at_utc"].replace("Z", "+00:00"))
                if fetched.tzinfo is None:
                    fetched = fetched.replace(tzinfo=timezone.utc)
                age = (now - fetched.astimezone(timezone.utc)).total_seconds()
            except (KeyError, TypeError, ValueError):
                break
            if -300 <= age <= max_age_minutes * 60:
                by_model = context
            break
        if not by_model:
            return None
    return {**by_model, "cache_reused": True}
