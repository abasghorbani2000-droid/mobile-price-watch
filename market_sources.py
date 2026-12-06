"""Best-effort independent market data providers.

Emalls endpoints are unofficial public site endpoints. All values are normalized to Toman.
Provider failures are recorded as missing data; they never invalidate mobile.ir collection.
"""
import html
import re
from urllib.parse import quote

import requests

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; MobilePriceWatch/2.1)",
    "Accept-Language": "fa-IR,fa;q=0.9,en;q=0.8",
}
SITE = "https://emalls.ir"
MIN_PRICE = 10_000_000
MAX_PRICE = 300_000_000
DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def _digits(value):
    return str(value or "").translate(DIGITS)


def _text(value):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", value or ""))).strip()


def _number(value):
    digits = re.sub(r"\D", "", _digits(value))
    return int(digits) if digits else None


def _tgju_value(raw, minimum, maximum, rial_to_toman=True):
    if rial_to_toman:
        parsed = _number(raw)
        value = int(parsed / 10) if parsed else None
    else:
        try:
            value = float(_digits(raw).replace(",", "").replace(" ", ""))
        except (TypeError, ValueError):
            value = None
    return value if value is not None and minimum <= value <= maximum else None


def _attr(tag, name):
    match = re.search(rf'\b{name}="([^"]*)"', tag[: tag.find(">")], re.I)
    return html.unescape(match.group(1)) if match else None


def _capacity_is_exact(page):
    """Require explicit RAM=8 and internal storage=256 in product specifications."""
    block_start = page.find('id="DivPartSpec"')
    block = page[block_start : block_start + 25000] if block_start >= 0 else ""
    pairs = re.findall(
        r'<div class="info">\s*<span>(.*?)</span>\s*<span>(.*?)</span>\s*</div>',
        block,
        re.S | re.I,
    )
    ram_ok = storage_ok = False
    for raw_key, raw_value in pairs:
        key, value = _text(raw_key).lower(), _digits(_text(raw_value)).lower()
        if any(word in key for word in ("ram", "رم", "حافظه موقت")):
            ram_ok = bool(re.search(r"(?<!\d)8(?!\d)", value))
        if any(word in key for word in ("حافظه داخلی", "internal storage", "storage", "حافظه")) and not any(
            word in key for word in ("رم", "ram")
        ):
            storage_ok = bool(re.search(r"(?<!\d)256(?!\d)", value))
    # A title may itself encode the exact variant, but do not infer from a loose product description.
    title_match = re.search(r"<h1[^>]*>(.*?)</h1>", page, re.S | re.I)
    title = _digits(_text(title_match.group(1)) if title_match else "").lower()
    title_ok = bool(
        re.search(r"(?:8\s*/\s*256|256\s*/\s*8)", title)
        or re.search(r"256.{0,35}(?:رم|ram).{0,12}8", title)
        or re.search(r"(?:رم|ram).{0,12}8.{0,35}256", title)
    )
    return (ram_ok and storage_ok) or title_ok


def _parse_emalls_offers(page, product_id):
    offers = []
    # The first page of offers is server-rendered; price attributes are in Rial.
    chunks = ['class="shop-row' + part for part in page.split('class="shop-row')[1:]]
    for chunk in chunks:
        shop = _attr(chunk, "data-sname")
        raw_price = _number(_attr(chunk, "data-price"))
        price = int(raw_price / 10) if raw_price else None
        if not shop or not price or not (MIN_PRICE <= price <= MAX_PRICE):
            continue
        if _attr(chunk, "data-mojod") == "0" or _attr(chunk, "endlist") == "1":
            continue
        offers.append({
            "seller": shop,
            "price": price,
            "source": "emalls",
            "product_id": product_id,
            "capacity": "8/256",
            "evidence": "Emalls product specification confirms RAM 8 / storage 256",
        })

    # The site exposes remaining shop offers through this read-only endpoint.
    try:
        canonical_path = "/" + quote("مشخصات", safe="~-_.%") + "~id~" + str(product_id)
        response = requests.post(
                SITE + "/swservice/webshopproduct/WebShopProduct",
                data={"id": product_id, "startfrom": len(chunks)},
                headers={**HEADERS, "X-Requested-With": "XMLHttpRequest", "Referer": SITE + canonical_path},
                timeout=15,
            )
        response.raise_for_status()
        payload = response.json()
        for row in payload if isinstance(payload, list) else []:
            shop = row.get("Shoptitle")
            price = _number(row.get("Price"))  # JSON endpoint reports Toman
            if not shop or not price or not (MIN_PRICE <= price <= MAX_PRICE):
                continue
            if not row.get("ismojood") or row.get("Islock") or row.get("endlist"):
                continue
            offers.append({
                "seller": shop,
                "price": price,
                "source": "emalls",
                "product_id": product_id,
                "capacity": "8/256",
                "evidence": "Emalls product specification confirms RAM 8 / storage 256",
            })
    except (requests.RequestException, ValueError):
        pass

    unique = {}
    for item in offers:
        unique[(item["seller"], item["price"])] = item
    return list(unique.values())


def _model_title_matches(title, model_terms, excluded_model_terms=None):
    """Match complete model tokens; substring matches can confuse adjacent models."""
    normalized = _digits(title).lower().replace("_", " ").replace("-", " ")
    normalized = normalized.replace("شیائومی", " xiaomi ").replace("آنر", " honor ")
    tokens = set(re.findall(r"[a-z0-9]+", normalized))
    required = {str(term).lower() for term in model_terms if str(term).strip()}
    excluded = {str(term).lower() for term in (excluded_model_terms or []) if str(term).strip()}
    return bool(required) and required.issubset(tokens) and not excluded.intersection(tokens)


def fetch_emalls_listings(query, model_terms, excluded_model_terms=None):
    """Find one exact-model Emalls product and return its verified 8/256 shop offers."""
    path = "/" + quote("لیست-قیمت", safe="~-_.%") + "~skey~" + quote(query, safe="~-_.%")
    try:
        search = requests.post(
            SITE + "/swservice/site_search",
            data={
                "entekhab": "listitemv2",
                "currenturl": SITE + path,
                "attfilters": "",
                "minprice": 0,
                "maxprice": 0,
                "brandid": 0,
                "findstr": "",
                "pagenum": 1,
                "exist": "1",
                "shop": 0,
                "sort": "vd",
            },
            headers={**HEADERS, "X-Requested-With": "XMLHttpRequest", "Referer": SITE + path},
            timeout=18,
        )
        search.raise_for_status()
        data = search.json()
        rows = data.get("lstsearchresualt", []) if isinstance(data, dict) else []
        search_titles = [_text(row.get("title", "")) for row in rows[:8]]
        candidates = []
        for row in rows:
            product_id = row.get("id")
            title = _digits(row.get("title", "")).lower()
            if not product_id:
                continue
            if not _model_title_matches(title, model_terms, excluded_model_terms):
                continue
            candidates.append((int(product_id), title))
        for product_id, title in candidates[:3]:
            product_path = "/مشخصات~id~" + str(product_id)
            page_response = requests.get(SITE + product_path, headers=HEADERS, timeout=18)
            page_response.raise_for_status()
            page = page_response.text
            if not _capacity_is_exact(page):
                continue
            h1 = re.search(r"<h1[^>]*>(.*?)</h1>", page, re.S | re.I)
            page_title = _digits(_text(h1.group(1)) if h1 else "").lower()
            if not _model_title_matches(page_title, model_terms, excluded_model_terms):
                continue
            offers = _parse_emalls_offers(page, product_id)
            if offers:
                return {
                    "status": "ok",
                    "product_id": product_id,
                    "product_title": title,
                    "listings": offers,
                    "url": SITE + product_path,
                    "search_titles": search_titles,
                    "error": None,
                }
        return {"status": "no_exact_product_or_offers", "product_id": None, "product_title": None,
                "listings": [], "url": None, "search_titles": search_titles, "error": None}
    except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
        return {"status": "source_unavailable", "product_id": None, "product_title": None,
                "listings": [], "url": None, "search_titles": [], "error": str(exc)[:250]}


def fetch_usd_toman():
    """Fetch USD, 18K gold, AED and world-ounce context from TGJU."""
    errors = []
    for host in ("https://call1.tgju.org/ajax.json", "https://call3.tgju.org/ajax.json"):
        try:
            response = requests.get(host, headers=HEADERS, timeout=15)
            response.raise_for_status()
            current = response.json()["current"]

            def quote(symbol, minimum, maximum, rial_to_toman=True):
                item = current.get(symbol) or {}
                value = _tgju_value(item.get("p"), minimum, maximum, rial_to_toman)
                if value is None:
                    return {"value": None, "timestamp": item.get("ts")}
                return {"value": value, "timestamp": item.get("ts")}

            usd = quote("price_dollar_rl", 10_000, 10_000_000)
            if usd["value"] is None:
                raise ValueError("TGJU returned an implausible USD quote")
            gold = quote("geram18", 100_000, 100_000_000)
            aed = quote("price_aed", 1_000, 2_000_000)
            ounce = quote("ons", 500, 20_000, rial_to_toman=False)

            return {
                "provider": "TGJU",
                "usd_toman": usd["value"],
                "provider_timestamp": usd["timestamp"],
                "provider_time_is_intraday": bool(usd["timestamp"] and not str(usd["timestamp"]).endswith("00:00:00")),
                "gold18_toman": gold["value"],
                "gold18_timestamp": gold["timestamp"],
                "aed_toman": aed["value"],
                "aed_timestamp": aed["timestamp"],
                "gold_ounce_usd": ounce["value"],
                "gold_ounce_timestamp": ounce["timestamp"],
                "status": "ok",
                "error": None,
            }
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            errors.append(str(exc)[:120])
    return {
        "provider": "TGJU", "usd_toman": None, "provider_timestamp": None,
        "provider_time_is_intraday": False, "gold18_toman": None,
        "gold18_timestamp": None, "aed_toman": None, "aed_timestamp": None,
        "gold_ounce_usd": None, "gold_ounce_timestamp": None,
        "status": "unavailable", "error": "; ".join(errors),
    }
