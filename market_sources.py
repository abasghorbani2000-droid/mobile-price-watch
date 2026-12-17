"""Best-effort independent market data providers.

Emalls endpoints are unofficial public site endpoints. All values are normalized to Toman.
Provider failures are recorded as missing data; they never invalidate mobile.ir collection.
"""
import html
import json
import re
import time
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
DIGIKALA_MCP_URL = "https://digikala-mcp.mmdju.workers.dev/mcp"
DIGIKALA_MCP_SESSION = requests.Session()
DIGIKALA_MCP_SESSION.headers.update({
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
    "User-Agent": "mobile-price-watch/1.0",
})
DIGIKALA_MCP_INITIALIZED = False
DIGIKALA_MCP_NEXT_ID = 0
DIGIKALA_MCP_LAST_CALL = 0.0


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
    for source, target in (
        ("شیائومی", "xiaomi"), ("ردمی", "redmi"), ("نوت", "note"),
        ("آنر", "honor"), ("انر", "honor"), ("پوکو", "poco"), ("گلوبال", "global"),
    ):
        normalized = normalized.replace(source, f" {target} ")
    normalized = re.sub(r"\b(14|15|17)\s+(?:اس|s)\b", r"\1s", normalized)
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




TOROB_API = "https://api.torob.com"
TOROB_LAST_CALL = 0.0
TOROB_HEADERS = {
    **HEADERS,
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://torob.com/",
    "Origin": "https://torob.com",
    "source": "next_desktop",
}


def _torob_capacity_is_exact(product):
    """Require explicit RAM=8 and storage=256 evidence from Torob product details."""
    if not isinstance(product, dict):
        return False
    title = _digits(" ".join(str(product.get(k) or "") for k in ("name1", "name2", "name", "title", "title_fa", "title_en"))).lower()
    title = title.replace("گیگابایت", "gb").replace("gigabyte", "gb")
    title_ok = bool(
        re.search(r"(?<!\d)8\s*/\s*256(?!\d)", title)
        or re.search(r"256\s*(?:gb)?\s*.{0,35}(?:ram|رم)\s*8", title)
        or re.search(r"(?:ram|رم)\s*8\s*.{0,35}256\s*(?:gb)?", title)
        or re.search(r"256\s*gb.{0,30}8\s*gb", title)
        or re.search(r"8\s*gb.{0,30}ram.{0,30}256\s*gb", title)
        or re.search(r"8\s*gb.{0,30}(?:ram|رم).{0,30}256\s*gb", title)
    )
    if title_ok:
        return True

    def walk(value, path=""):
        if isinstance(value, dict):
            for key, child in value.items():
                yield from walk(child, f"{path} {key}")
        elif isinstance(value, (list, tuple)):
            for child in value:
                yield from walk(child, path)
        else:
            yield path.lower(), _digits(value).lower()

    ram_ok = storage_ok = False
    for key, value in walk({
        "attributes": product.get("attributes"),
        "structural_specs": product.get("structural_specs"),
        "specifications": product.get("specifications"),
    }):
        if any(term in key for term in ("ram", "رم", "حافظه موقت")):
            ram_ok = ram_ok or bool(re.search(r"(?<!\d)8(?!\d)", value))
        if any(term in key for term in ("storage", "حافظه داخلی", "internal")) and not any(
            term in key for term in ("ram", "رم")
        ):
            storage_ok = storage_ok or bool(re.search(r"(?<!\d)256(?!\d)", value))
    def inspect_digikala_specs(value):
        nonlocal ram_ok, storage_ok
        if isinstance(value, dict):
            label = " ".join(str(value.get(key) or "") for key in ("title", "name", "key", "label")).lower()
            raw_values = value.get("values", value.get("value", value.get("text", "")))
            value_text = _digits(" ".join(map(str, raw_values)) if isinstance(raw_values, (list, tuple)) else raw_values).lower()
            if any(term in label for term in ("ram", "رم", "حافظه موقت")):
                ram_ok = ram_ok or bool(re.search(r"(?<!\d)8(?!\d)", value_text))
            if any(term in label for term in ("storage", "حافظه داخلی", "internal")) and not any(
                term in label for term in ("ram", "رم")
            ):
                storage_ok = storage_ok or bool(re.search(r"(?<!\d)256(?!\d)", value_text))
            for child in value.values():
                inspect_digikala_specs(child)
        elif isinstance(value, (list, tuple)):
            for child in value:
                inspect_digikala_specs(child)

    inspect_digikala_specs(product.get("specifications"))
    return ram_ok and storage_ok


def _torob_age_hours(value):
    """Parse only explicit relative update ages; unknown timestamps remain unknown."""
    raw = _digits(value).lower()
    if not raw:
        return None
    match = re.search(r"(\d+(?:\.\d+)?)\s*(ساعت|دقیقه|روز|هفته|ماه|hour|hours|minute|minutes|day|days)", raw)
    if not match:
        if any(term in raw for term in ("لحظاتی پیش", "همین الان", "just now", "now")):
            return 0.0
        return None
    amount = float(match.group(1))
    unit = match.group(2)
    if unit in ("دقیقه", "minute", "minutes"):
        return amount / 60
    if unit in ("روز", "day", "days"):
        return amount * 24
    if unit == "هفته":
        return amount * 168
    if unit == "ماه":
        return amount * 720
    return amount



def _torob_search_queries(query, model_terms):
    terms = {str(term).lower() for term in model_terms}
    if "honor" in terms:
        # Keep each configured HONOR model distinct (X7d, X8d, 200 Lite, ...).
        model_terms = [term for term in model_terms
                       if str(term).lower() not in {"honor", "4g", "5g", "global", "china", "pro"}]
        model = " ".join(
            str(term).upper() if str(term).lower().startswith("x") else str(term)
            for term in model_terms
        ).strip() or str(query)
        network = " 4G" if "4g" in terms else " 5G" if "5g" in terms else ""
        localized = f"آنر {model}{network}"
        english = f"Honor {model}{network}"
    elif "xiaomi" in terms:
        number = next((term.upper() for term in ("14s", "15", "17") if term in terms), "")
        network = " 4G" if "4g" in terms else ""
        region = " گلوبال" if "global" in terms else ""
        localized = f"ردمی نوت {number}{network}{region}"
        english = f"Redmi Note {number}{network}{' Global' if 'global' in terms else ''}"
    else:
        localized = str(query)
        english = str(query)
    return list(dict.fromkeys([localized, english]))


def fetch_torob_listings(query, model_terms, excluded_model_terms=None, max_age_hours=48):
    """Search Torob independently, verify the exact 8/256 variant, then fetch all shop offers."""
    from datetime import datetime, timedelta, timezone

    empty = {"provider": "digikala_mcp_v1", "status": "unavailable", "product_id": None, "product_title": None,
             "product_url": None, "listings": [], "search_titles": [], "error": None}
    try:
        session = requests.Session()
        session.headers.update(TOROB_HEADERS)

        def get_json(path, params):
            global TOROB_LAST_CALL
            gap = time.monotonic() - TOROB_LAST_CALL
            if gap < 0.45:
                time.sleep(0.45 - gap)
            TOROB_LAST_CALL = time.monotonic()
            response = session.get(TOROB_API + path, params=params, timeout=12)
            response.raise_for_status()
            if "json" not in response.headers.get("Content-Type", "").lower():
                raise ValueError("Torob response was not JSON")
            payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError("Torob returned an unexpected response shape")
            return payload

        search_titles, seen_titles, seen_prks = [], set(), set()
        selected = None
        for search_query in _torob_search_queries(query, model_terms):
            candidate_rows = []
            for query_key in ("q", "query"):
                search = get_json("/v4/base-product/search/", {
                    "sort": "price", "page": 0, "size": 24, query_key: search_query,
                })
                rows = search.get("results") or []
                for row in rows[:24]:
                    if not isinstance(row, dict):
                        continue
                    title_text = _text(row.get("name1") or row.get("name2") or row.get("name") or "")
                    if title_text and title_text not in seen_titles:
                        search_titles.append(title_text)
                        seen_titles.add(title_text)
                    prk = row.get("random_key") or row.get("prk")
                    if (prk and prk not in seen_prks
                            and _model_title_matches(title_text, model_terms, excluded_model_terms)):
                        candidate_rows.append(row)
                        seen_prks.add(prk)
            for row in candidate_rows[:8]:
                title = row.get("name1") or row.get("name2") or row.get("name") or ""
                prk = row.get("random_key") or row.get("prk")
                candidate_details = get_json("/v4/base-product/details/", {"prk": prk})
                detail_title = candidate_details.get("name1") or candidate_details.get("name2") or title
                if not _model_title_matches(detail_title, model_terms, excluded_model_terms):
                    continue
                if not _torob_capacity_is_exact(candidate_details):
                    continue
                selected = (prk, detail_title)
                break
            if selected:
                break

        if not selected:
            return {**empty, "status": "no_exact_8_256_product", "search_titles": search_titles}

        prk, title = selected
        sellers = get_json("/v4/base-product/sellers/", {
            "prk": prk, "list_type": "products_info",
        })
        now = datetime.now(timezone.utc)
        offers = []
        for row in sellers.get("results") or []:
            if not isinstance(row, dict):
                continue
            price = _number(row.get("price"))
            seller = _text(row.get("shop_name") or row.get("shop_name2") or "")
            if not seller or not price or not MIN_PRICE <= price <= MAX_PRICE:
                continue
            if row.get("is_price_unreliable") is True or row.get("price_unreliable") is True:
                continue
            availability = row.get("availability")
            if availability is False or str(availability).strip().lower() in {"0", "false", "ناموجود", "اتمام موجودی", "out of stock"}:
                continue
            update_label = row.get("last_price_change_date") or row.get("updated") or row.get("timeago")
            age_hours = _torob_age_hours(update_label)
            freshness = "unknown"
            updated_at = None
            if age_hours is not None and 0 <= age_hours <= max_age_hours:
                freshness = "fresh"
                updated_at = (now - timedelta(hours=age_hours)).isoformat()
            elif age_hours is not None and age_hours > max_age_hours:
                freshness = "stale"
                updated_at = (now - timedelta(hours=age_hours)).isoformat()
            offer_url = row.get("buy_url") or row.get("page_url") or row.get("url")
            if not isinstance(offer_url, str) or not offer_url.startswith("https://"):
                offer_url = f"https://torob.com/p/{prk}/"
            offers.append({
                "seller": seller, "price": price, "source": "torob",
                "product_id": prk, "product_url": f"https://torob.com/p/{prk}/",
                "seller_url": offer_url, "capacity": "8/256",
                "freshness_status": freshness, "age_hours": age_hours,
                "updated_at_utc": updated_at, "availability": availability,
                "shop_score": row.get("shop_score"),
                "warranty": row.get("name2") or (row.get("guarantee_info") or {}).get("status"),
                "evidence": "Torob product details explicitly confirm RAM 8 / storage 256",
            })
        unique = {}
        for offer in offers:
            key = (offer["seller"].casefold(), offer["price"])
            unique[key] = offer
        offers = list(unique.values())
        return {
            "provider": "torob_api_v2", "status": "ok" if offers else "no_seller_offers",
            "product_id": prk, "product_title": title,
            "product_url": f"https://torob.com/p/{prk}/",
            "listings": offers, "search_titles": search_titles, "error": None,
        }
    except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
        return {**empty, "error": str(exc)[:250]}





def _digikala_mcp_parse_response(raw_text):
    """Parse either a JSON response or the final data event in Streamable HTTP SSE."""
    text = str(raw_text or "").strip()
    if not text:
        return {}
    for line in reversed(text.splitlines()):
        if line.startswith("data:"):
            candidate = line[5:].strip()
            if candidate and candidate != "[DONE]":
                return json.loads(candidate)
    return json.loads(text)


def _digikala_mcp_rpc(method, params=None):
    """Small read-only Streamable HTTP client for the public Digikala MCP service."""
    global DIGIKALA_MCP_NEXT_ID, DIGIKALA_MCP_LAST_CALL
    gap = time.monotonic() - DIGIKALA_MCP_LAST_CALL
    if gap < 0.5:
        time.sleep(0.5 - gap)
    DIGIKALA_MCP_LAST_CALL = time.monotonic()
    DIGIKALA_MCP_NEXT_ID += 1
    body = {
        "jsonrpc": "2.0",
        "id": DIGIKALA_MCP_NEXT_ID,
        "method": method,
        "params": params or {},
    }
    last_error = None
    for attempt in range(3):
        try:
            response = DIGIKALA_MCP_SESSION.post(DIGIKALA_MCP_URL, json=body, timeout=30)
            # Retry only transient throttling/server failures. A 403 is an access
            # denial, not a transient condition, and must not be hammered.
            if response.status_code == 429 or response.status_code >= 500:
                response.raise_for_status()
            response.raise_for_status()
            payload = _digikala_mcp_parse_response(response.text)
            if payload.get("error"):
                raise ValueError(str(payload["error"].get("message") or payload["error"])[:220])
            return payload
        except requests.RequestException as exc:
            last_error = exc
            status = getattr(getattr(exc, "response", None), "status_code", None)
            transient = status == 429 or (isinstance(status, int) and status >= 500) or status is None
            if not transient or attempt == 2:
                raise
            time.sleep(1 + attempt * 2)
    raise last_error or RuntimeError("Digikala MCP request failed")


def _digikala_mcp_initialize():
    global DIGIKALA_MCP_INITIALIZED
    if DIGIKALA_MCP_INITIALIZED:
        return
    response = _digikala_mcp_rpc("initialize", {
        "protocolVersion": "2024-11-05",
        "capabilities": {},
        "clientInfo": {"name": "mobile-price-watch", "version": "1.0.0"},
    })
    if not response.get("result"):
        raise ValueError("Digikala MCP initialization returned no result")
    try:
        _digikala_mcp_rpc("notifications/initialized", {})
    except (ValueError, json.JSONDecodeError):
        pass
    DIGIKALA_MCP_INITIALIZED = True


def _digikala_mcp_tool(name, arguments):
    response = _digikala_mcp_rpc("tools/call", {
        "name": name,
        "arguments": arguments,
    })
    result = response.get("result") or {}
    if result.get("isError"):
        content = result.get("content") or []
        message = content[0].get("text", "") if content else "Digikala MCP tool failed"
        raise ValueError(str(message)[:220])
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return structured
    content = result.get("content") or []
    raw = content[0].get("text", "") if content else ""
    if not raw:
        raise ValueError(f"Digikala MCP {name} returned no document")
    document = json.loads(raw)
    if not isinstance(document, dict):
        raise ValueError(f"Digikala MCP {name} returned an unexpected document")
    return document


def _digikala_query_variants(query, model_terms):
    terms = {str(term).lower() for term in model_terms}
    if "honor" in terms:
        # Keep each configured HONOR model distinct (X7d, X8d, 200 Lite, ...).
        model_terms = [term for term in model_terms
                       if str(term).lower() not in {"honor", "4g", "5g", "global", "china", "pro"}]
        model = " ".join(
            str(term).upper() if str(term).lower().startswith("x") else str(term)
            for term in model_terms
        ).strip() or str(query)
        network = " 4G" if "4g" in terms else " 5G" if "5g" in terms else ""
        localized = f"آنر {model}{network}"
        english = f"Honor {model}{network}"
    elif "xiaomi" in terms:
        number = next((term.upper() for term in ("14s", "15", "17") if term in terms), "")
        network = " 4G" if "4g" in terms else ""
        region = " گلوبال" if "global" in terms else ""
        localized = f"ردمی نوت {number}{network}{region}"
        english = f"Redmi Note {number}{network}{' Global' if 'global' in terms else ''}"
    else:
        localized = str(query)
        english = str(query)
    return list(dict.fromkeys([localized, english]))


def _digikala_mcp_offers(seller_doc, details_doc, card=None, now_utc=None):
    """Convert per-store Digikala seller summaries into exact-variant Toman offers."""
    from datetime import datetime, timezone

    now = now_utc or datetime.now(timezone.utc)
    card = card or {}
    product_id = details_doc.get("id") or card.get("id")
    product_url = details_doc.get("url") or card.get("url")
    if not isinstance(product_url, str) or not product_url.startswith("https://"):
        product_url = f"https://www.digikala.com/product/dkp-{product_id}/"
    rows = seller_doc.get("sellers") or seller_doc.get("items") or []
    if not isinstance(rows, list):
        rows = []
    offers = []

    def add_offer(seller_name, raw_price, in_stock=None, warranty=None, grade=None,
                  trusted=None, official=None):
        price = _number(raw_price)
        if isinstance(seller_name, dict):
            seller_name = seller_name.get("name") or seller_name.get("title") or seller_name.get("title_fa")
        seller = _text(seller_name or "فروشنده ثبت‌شده در دیجی‌کالا")
        if not price or not MIN_PRICE <= price <= MAX_PRICE:
            return
        if in_stock is False or in_stock == 0 or str(in_stock).strip().lower() in {"false", "0", "ناموجود", "out of stock"}:
            return
        offers.append({
            "seller": seller, "price": price, "source": "digikala",
            "product_id": product_id, "product_url": product_url,
            "seller_url": product_url, "capacity": "8/256",
            "freshness_status": "fresh", "age_hours": 0.0,
            "updated_at_utc": now.astimezone(timezone.utc).isoformat(),
            "availability": in_stock if in_stock is not None else "unknown",
            "warranty": warranty, "shop_score": grade,
            "trusted": trusted, "official": official,
            "evidence": "Digikala product details explicitly confirm exact model and RAM 8 / storage 256",
        })

    for seller_row in rows:
        if not isinstance(seller_row, dict):
            continue
        seller_info = seller_row.get("seller") or {}
        if isinstance(seller_info, dict):
            seller_name = seller_row.get("name") or seller_row.get("seller_name") or seller_info.get("name") or seller_info.get("title")
        else:
            seller_name = seller_row.get("name") or seller_row.get("seller_name") or seller_info
        in_stock_count = seller_row.get("in_stock_offers")
        if in_stock_count == 0 or (in_stock_count is not None and _number(in_stock_count) == 0):
            continue
        seller_offers = seller_row.get("offers")
        if isinstance(seller_offers, list) and seller_offers:
            for offer in seller_offers:
                if not isinstance(offer, dict):
                    continue
                add_offer(
                    seller_name,
                    offer.get("price_toman") or offer.get("price") or offer.get("cheapest_toman"),
                    offer.get("in_stock", seller_row.get("in_stock")),
                    offer.get("warranty") or seller_row.get("warranty"),
                    seller_row.get("grade"),
                    seller_row.get("trusted"),
                    seller_row.get("official"),
                )
        else:
            add_offer(
                seller_name,
                seller_row.get("cheapest_toman") or seller_row.get("price_toman"),
                seller_row.get("in_stock", True if in_stock_count else None),
                seller_row.get("warranty"),
                seller_row.get("grade"),
                seller_row.get("trusted"),
                seller_row.get("official"),
            )

    cheapest_seller = seller_doc.get("cheapest_seller")
    if not offers and cheapest_seller and seller_doc.get("cheapest_toman"):
        cheapest_name = (
            cheapest_seller.get("name") or cheapest_seller.get("title")
            if isinstance(cheapest_seller, dict) else cheapest_seller
        )
        add_offer(cheapest_name, seller_doc.get("cheapest_toman"))

    cheaper = details_doc.get("cheaper_offer")
    if isinstance(cheaper, dict):
        add_offer(cheaper.get("seller"), cheaper.get("price_toman"), None, cheaper.get("warranty"))

    if not offers and not rows:
        seller_info = details_doc.get("seller") or {}
        if isinstance(seller_info, dict):
            seller_name = seller_info.get("name") or seller_info.get("title")
        else:
            seller_name = seller_info
        add_offer(
            seller_name or card.get("seller"),
            details_doc.get("price_toman") or details_doc.get("current_price_toman") or card.get("price_toman"),
            details_doc.get("in_stock", card.get("in_stock")),
            details_doc.get("warranty"),
            seller_info.get("grade") if isinstance(seller_info, dict) else None,
            seller_info.get("trusted") if isinstance(seller_info, dict) else None,
            seller_info.get("official") if isinstance(seller_info, dict) else None,
        )

    unique = {}
    for offer in offers:
        unique[(offer["seller"].casefold(), offer["price"])] = offer
    return list(unique.values())


def fetch_digikala_listings(query, model_terms, excluded_model_terms=None):
    """Search Digikala through its read-only MCP service, then enumerate sellers for exact 8/256."""
    from datetime import datetime, timezone

    empty = {"provider": "torob_api_v2", "status": "unavailable", "product_id": None, "product_title": None,
             "product_url": None, "listings": [], "search_titles": [], "error": None}
    try:
        _digikala_mcp_initialize()
        search_titles, seen_titles, search_errors = [], set(), []
        for search_query in _digikala_query_variants(query, model_terms):
            try:
                search_doc = _digikala_mcp_tool("search_digikala", {
                    "query": search_query, "sort": "cheapest", "limit": 30,
                    "only_marketable": True,
                })
            except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
                # One blocked/localized query must not prevent trying the alternate
                # spelling of the same model.
                search_errors.append(f"{search_query}: {str(exc)[:120]}")
                continue
            items = search_doc.get("items") or []
            candidates = []
            for card in items:
                if not isinstance(card, dict):
                    continue
                title = card.get("title") or card.get("title_fa") or card.get("title_en") or ""
                if title and title not in seen_titles:
                    search_titles.append(_text(title))
                    seen_titles.add(title)
                if _model_title_matches(title, model_terms, excluded_model_terms):
                    candidates.append(card)
            if not candidates:
                continue
            candidates.sort(
                key=lambda card: 0 if _torob_capacity_is_exact({"title": card.get("title") or ""}) else 1
            )
            # Search results are not always sorted by variant accuracy. Inspect
            # several exact-model candidates so a wrong-capacity first card does
            # not hide a valid 8/256 product later in the result set.
            for card in candidates[:8]:
                product_id = card.get("id")
                if not product_id:
                    continue
                try:
                    details_doc = _digikala_mcp_tool("product_details", {
                        "id": int(product_id), "include_specs": True,
                    })
                except (requests.RequestException, ValueError, TypeError, KeyError):
                    continue
                detail_title = details_doc.get("title") or card.get("title") or ""
                if not _model_title_matches(detail_title, model_terms, excluded_model_terms):
                    continue
                if not _torob_capacity_is_exact(details_doc):
                    continue
                try:
                    seller_doc = _digikala_mcp_tool("product_sellers", {"id": int(product_id)})
                except (requests.RequestException, ValueError, TypeError, KeyError):
                    seller_doc = {}
                offers = _digikala_mcp_offers(
                    seller_doc, details_doc, card, datetime.now(timezone.utc)
                )
                if offers:
                    return {
                        "provider": "digikala_mcp_v1", "status": "ok", "product_id": product_id,
                        "product_title": _text(detail_title),
                        "product_url": offers[0]["product_url"],
                        "listings": offers, "search_titles": search_titles,
                        "error": None,
                    }
        return {
            **empty,
            "status": "no_exact_8_256_product" if search_titles else "source_unavailable" if search_errors else "no_exact_8_256_product",
            "search_titles": search_titles,
            "error": "; ".join(search_errors)[:250] or None,
        }
    except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
        return {**empty, "error": str(exc)[:250]}



def _technolife_query_variants(query, model_terms):
    terms = {str(term).lower() for term in model_terms}
    if "honor" in terms:
        # Keep each configured HONOR model distinct (X7d, X8d, 200 Lite, ...).
        model_terms = [term for term in model_terms
                       if str(term).lower() not in {"honor", "4g", "5g", "global", "china", "pro"}]
        model = " ".join(
            str(term).upper() if str(term).lower().startswith("x") else str(term)
            for term in model_terms
        ).strip() or str(query)
        network = " 4G" if "4g" in terms else " 5G" if "5g" in terms else ""
        localized = f"گوشی آنر {model}{network}"
        english = f"Honor {model}{network}"
    elif "xiaomi" in terms:
        number = next((term.upper() for term in ("14s", "15", "17") if term in terms), "")
        network = " 4G" if "4g" in terms else ""
        region = " گلوبال" if "global" in terms else ""
        localized = f"گوشی شیائومی ردمی نوت {number}{network}{region}"
        english = f"Xiaomi Redmi Note {number}{network}{' Global' if 'global' in terms else ''}"
    else:
        localized = str(query)
        english = str(query)
    return list(dict.fromkeys([localized, english]))


def fetch_technolife_listings(query, model_terms, excluded_model_terms=None):
    """Search Technolife and enumerate every in-stock seller offer for an exact 8/256 product."""
    from datetime import datetime, timezone
    import asyncio

    empty = {"provider": "technolife_mcp_v1", "status": "unavailable",
             "product_id": None, "product_title": None, "product_url": None,
             "listings": [], "search_titles": [], "error": None}

    async def collect():
        from technolife_mcp.search import tl_search
        from technolife_mcp.product import tl_product
        from technolife_mcp import http as tl_http

        search_titles, seen_titles = [], set()
        try:
            for search_query in _technolife_query_variants(query, model_terms):
                result = await tl_search(
                    query=search_query, sort="cheapest", in_stock=True,
                    category_code=1, page=0, limit=30,
                )
                candidates = []
                for card in result.get("products") or []:
                    title = card.get("title") or ""
                    if title and title not in seen_titles:
                        search_titles.append(_text(title))
                        seen_titles.add(title)
                    if _model_title_matches(title, model_terms, excluded_model_terms):
                        candidates.append(card)
                if not candidates:
                    continue
                candidates.sort(
                    key=lambda card: 0 if _torob_capacity_is_exact({"title": card.get("title") or ""}) else 1
                )
                # Inspect multiple exact-model candidates: the cheapest search card
                # may be a different RAM/storage variant than the requested 8/256.
                for card in candidates[:8]:
                    code = card.get("code")
                    if not code:
                        continue
                    try:
                        details = await tl_product(product_code=code, include_specs=True)
                    except Exception:
                        continue
                    title = details.get("title") or card.get("title") or ""
                    if not _model_title_matches(title, model_terms, excluded_model_terms):
                        continue
                    if not _torob_capacity_is_exact({
                        "title": title, "specifications": details.get("specs") or {},
                    }):
                        continue
                    product_url = details.get("url") or card.get("url")
                    if not isinstance(product_url, str) or not product_url.startswith("https://"):
                        product_url = f"https://www.technolife.com/product-{str(code).removeprefix('TLP-')}"
                    now = datetime.now(timezone.utc)
                    offers = []
                    for offer in details.get("offers") or []:
                        if not offer.get("in_stock"):
                            continue
                        price = _number(offer.get("final_price") or offer.get("price"))
                        if not price or not MIN_PRICE <= price <= MAX_PRICE:
                            continue
                        offers.append({
                            "seller": _text(offer.get("seller") or "فروشنده تکنولایف"),
                            "price": price, "source": "technolife",
                            "product_id": code, "product_url": product_url,
                            "seller_url": product_url, "capacity": "8/256",
                            "freshness_status": "fresh", "age_hours": 0.0,
                            "updated_at_utc": now.isoformat(),
                            "availability": True, "warranty": offer.get("guarantee"),
                            "shop_score": offer.get("seller_rating"),
                            "seller_on_time_pct": offer.get("seller_on_time_pct"),
                            "seller_faultless_pct": offer.get("seller_faultless_pct"),
                            "sold_by_technolife": offer.get("sold_by_technolife"),
                            "fast_delivery": offer.get("fast_delivery"),
                            "seller_code": offer.get("seller_code"),
                            "evidence": "Technolife product specs confirm exact model and RAM 8 / storage 256",
                        })
                    if offers:
                        return {
                            "provider": "technolife_mcp_v1", "status": "ok",
                            "product_id": code, "product_title": _text(title),
                            "product_url": product_url, "listings": offers,
                            "search_titles": search_titles, "error": None,
                        }
            return {**empty, "status": "no_exact_8_256_product", "search_titles": search_titles}
        finally:
            # One asyncio.run per model: close the package's shared client before its loop exits.
            client = getattr(tl_http, "_client", None)
            if client is not None:
                await client.aclose()
                tl_http._client = None
                tl_http._limit = None

    try:
        return asyncio.run(collect())
    except Exception as exc:
        return {**empty, "error": str(exc)[:250]}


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


def _parse_nerkhara_quote(item, now_utc=None, max_age_hours=6):
    """Validate NerkhAra's multi-publisher average; preserve provenance and timestamps."""
    from datetime import datetime, timedelta, timezone

    if not isinstance(item, dict):
        return None
    try:
        value = float(item.get("price"))
        sources = int(item.get("sources") or 0)
        spread = float(item.get("spread_pct"))
    except (TypeError, ValueError):
        return None
    unit = str(item.get("unit") or "").upper()
    if unit not in {"IRT", "USD"} or value <= 0 or sources < 2:
        return None
    if item.get("method") != "average" or item.get("stale") is not False:
        return None
    if not 0 <= spread <= 5:
        return None
    timestamp = item.get("updated_utc")
    if not timestamp:
        return None
    try:
        parsed = datetime.fromisoformat(str(timestamp).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        now = now_utc or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        age = (now - parsed.astimezone(timezone.utc)).total_seconds()
        if age < -300 or age > max_age_hours * 3600:
            return None
    except (TypeError, ValueError):
        return None
    if unit == "IRT":
        value /= 1  # IRT is already Toman in NerkhAra's API.
    return {
        "value": round(value, 4) if unit == "USD" else int(round(value)),
        "unit": unit,
        "timestamp": parsed.astimezone(timezone.utc).isoformat(),
        "sources": sources,
        "spread_pct": spread,
        "method": "average",
        "stale": False,
    }


def fetch_nerkhara_market():
    """Fetch multi-publisher corroboration; this overlaps TGJU and is not fully independent."""
    from datetime import datetime, timezone
    url = "https://nerkhara.com/api/v1/latest.json"
    try:
        response = requests.get(url, headers=HEADERS, timeout=15)
        response.raise_for_status()
        payload = response.json()
        items = payload.get("items", []) if isinstance(payload, dict) else []
        if not items and isinstance(payload, dict) and isinstance(payload.get("item"), dict):
            items = [payload["item"]]
        indexed = {item.get("id"): item for item in items if isinstance(item, dict)}
        mapping = {"usd": "usd", "gold18": "gold-18k", "aed": "aed", "ounce": "xau"}
        quotes = {}
        now = datetime.now(timezone.utc)
        expected = {
            "usd": ("IRT", 10_000, 10_000_000),
            "gold18": ("IRT", 100_000, 100_000_000),
            "aed": ("IRT", 1_000, 2_000_000),
            "ounce": ("USD", 500, 20_000),
        }
        for key, symbol in mapping.items():
            parsed = _parse_nerkhara_quote(indexed.get(symbol), now)
            if parsed:
                unit, minimum, maximum = expected[key]
                if parsed["unit"] == unit and minimum <= parsed["value"] <= maximum:
                    quotes[key] = parsed
        return {
            "provider": "NerkhAra",
            "status": "ok" if quotes else "no_valid_quotes",
            "generated_utc": payload.get("generated_utc"),
            "quotes": quotes,
            "note": "Multi-publisher average includes TGJU and Bonbast; corroboration only, not an independent consensus.",
            "error": None,
        }
    except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
        return {
            "provider": "NerkhAra", "status": "unavailable", "generated_utc": None,
            "quotes": {}, "note": "Multi-publisher corroboration unavailable.",
            "error": str(exc)[:250],
        }


def _is_iran_relevant_headline(title):
    value = str(title or "").lower()
    return any(term in value for term in ("iran", "iranian", "tehran", "ایران", "تهران"))


def _classify_news_risk(title):
    text_value = str(title or "").lower()
    high_terms = (
        "sanction", "nuclear", "blockade", "internet shutdown", "ban on imports",
        "attack on iran", "strike on iran", "war with iran", "iran conflict",
        "iran attacked", "iranian military", "strait of hormuz", "oil tanker",
        "oil revenue", "oil exports", "تحریم", "حمله به ایران",
        "جنگ با ایران", "درگیری ایران", "قطع اینترنت", "ممنوعیت واردات",
    )
    medium_terms = (
        "import", "customs", "tariff", "registration", "mobile phone",
        "central bank", "rial", "exchange rate", "trade", "regulation",
        "protest", "protester", "unrest", "crackdown", "political crisis",
        "واردات", "گمرک", "تعرفه", "رجیستری", "موبایل", "بانک مرکزی", "نرخ ارز",
        "اعتراض", "ناآرامی", "سرکوب",
    )
    if any(term in text_value for term in high_terms):
        return "high_attention"
    if any(term in text_value for term in medium_terms):
        return "medium_attention"
    return "context"


def fetch_gdelt_news():
    """Fetch recent Iran-related policy/geopolitical coverage; context only, never a price signal."""
    from datetime import datetime, timezone
    import time

    params = {
        "query": 'Iran (sanctions OR conflict OR war OR attack OR tariff OR customs OR import OR currency OR rial OR "exchange rate" OR "internet shutdown" OR "mobile phone")',
        "mode": "ArtList",
        "format": "json",
        "maxrecords": 50,
        "timespan": "24h",
        "sort": "DateDesc",
    }
    try:
        response = None
        for attempt in range(3):
            response = requests.get(
                "https://api.gdeltproject.org/api/v2/doc/doc",
                params=params,
                headers=HEADERS,
                timeout=20,
            )
            if response.status_code != 429 or attempt == 2:
                break
            try:
                wait_seconds = float(response.headers.get("Retry-After", "6"))
            except (TypeError, ValueError):
                wait_seconds = 6
            time.sleep(min(15, max(5, wait_seconds)))
        response.raise_for_status()
        if "json" not in response.headers.get("Content-Type", "").lower():
            raise ValueError("GDELT did not return JSON")
        payload = response.json()
        rows = payload.get("articles", []) if isinstance(payload, dict) else []
        articles, seen = [], set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            title = str(row.get("title") or "").strip()
            url = str(row.get("url") or "").strip()
            domain = str(row.get("domain") or "").strip().lower()
            seen_at = str(row.get("seendate") or "").strip()
            if not title or not url or not domain or not seen_at:
                continue
            if not _is_iran_relevant_headline(title):
                continue
            try:
                stamp = datetime.strptime(seen_at, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            age = (datetime.now(timezone.utc) - stamp).total_seconds()
            if age < -300 or age > 24 * 3600:
                continue
            key = (domain, url)
            if key in seen:
                continue
            seen.add(key)
            risk = _classify_news_risk(title)
            articles.append({
                "title": title[:240], "url": url, "domain": domain,
                "seen_at_utc": stamp.isoformat(), "risk": risk,
                "language": row.get("language"),
            })
        articles.sort(key=lambda item: item["seen_at_utc"], reverse=True)
        return {
            "provider": "GDELT", "status": "ok", "triage_version": 4,
            "fetched_at_utc": datetime.now(timezone.utc).isoformat(),
            "window_hours": 24, "article_count": len(articles),
            "high_attention_count": sum(x["risk"] == "high_attention" for x in articles),
            "medium_attention_count": sum(x["risk"] == "medium_attention" for x in articles),
            "articles": articles[:8],
            "note": "Headline keyword triage only; not verified facts, sentiment, or a price forecast.",
            "error": None,
        }
    except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
        return {
            "provider": "GDELT", "status": "unavailable", "triage_version": 4,
            "fetched_at_utc": datetime.now(timezone.utc).isoformat(),
            "window_hours": 24, "article_count": 0,
            "high_attention_count": 0, "medium_attention_count": 0,
            "articles": [], "note": "News context unavailable; no price impact inferred.",
            "error": str(exc)[:250],
        }


def _parse_bonbast_timestamp(raw):
    """Parse Bonbast's last_modified timestamp; reject missing/ambiguous values."""
    from datetime import datetime, timezone
    if not raw:
        return None
    value = str(raw).strip()
    for candidate in (value, value.replace("Z", "+00:00")):
        try:
            parsed = datetime.fromisoformat(candidate)
            if parsed.tzinfo is None:
                # Bonbast site timestamps are Tehran local time.
                from datetime import timedelta
                parsed = parsed.replace(tzinfo=timezone(timedelta(hours=3, minutes=30)))
            return parsed.astimezone(timezone.utc).isoformat()
        except ValueError:
            pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S", "%m/%d/%Y %H:%M:%S", "%B %d, %Y %H:%M", "%b %d, %Y %H:%M"):
        try:
            from datetime import timedelta
            parsed = datetime.strptime(value, fmt).replace(tzinfo=timezone(timedelta(hours=3, minutes=30)))
            return parsed.astimezone(timezone.utc).isoformat()
        except ValueError:
            continue
    return None


def _parse_bonbast_payload(payload, now_utc=None, max_age_hours=6):
    """Parse public Bonbast quotes, all domestic prices are Toman."""
    from datetime import datetime, timezone
    if not isinstance(payload, dict):
        return None
    stamp = _parse_bonbast_timestamp(payload.get("last_modified"))
    if not stamp:
        return None
    try:
        updated = datetime.fromisoformat(stamp)
        now = now_utc or datetime.now(timezone.utc)
        age = (now.astimezone(timezone.utc) - updated).total_seconds()
    except (TypeError, ValueError):
        return None
    if age < -300 or age > max_age_hours * 3600:
        return None

    def valid(key, low, high):
        try:
            value = float(str(payload.get(key, "")).replace(",", ""))
        except (TypeError, ValueError):
            return None
        return round(value) if low <= value <= high else None

    usd_sell = valid("usd1", 10_000, 10_000_000)
    aed_sell = valid("aed1", 1_000, 2_000_000)
    gold18 = valid("gol18", 100_000, 100_000_000)
    ounce = valid("ounce", 500, 20_000)
    if usd_sell is None:
        return None
    return {
        "provider": "Bonbast", "status": "ok", "timestamp_utc": stamp,
        "usd_toman": usd_sell, "usd_buy_toman": valid("usd2", 10_000, 10_000_000),
        "aed_toman": aed_sell, "gold18_toman": gold18,
        "gold_ounce_usd": ounce, "unit": "Toman except ounce (USD)",
        "url": "https://www.bonbast.com/", "error": None,
    }


def _bonbast_failure_detail(payload, now_utc=None):
    """Explain which Bonbast timestamp or USD quote validation failed."""
    from datetime import datetime, timezone
    if not isinstance(payload, dict):
        return f"unexpected JSON type: {type(payload).__name__}"
    keys = ",".join(sorted(str(key) for key in payload.keys())[:20])
    raw_stamp = payload.get("last_modified")
    raw_usd = payload.get("usd1")
    if not raw_stamp:
        return f"missing last_modified; keys={keys}"
    stamp = _parse_bonbast_timestamp(raw_stamp)
    if not stamp:
        return f"unparseable last_modified={str(raw_stamp)[:60]}; keys={keys}"
    updated = datetime.fromisoformat(stamp)
    now = now_utc or datetime.now(timezone.utc)
    age_hours = (now.astimezone(timezone.utc) - updated).total_seconds() / 3600
    if age_hours < -5 / 60 or age_hours > 6:
        return f"timestamp_age_out_of_range; age_hours={age_hours:.2f}; last_modified={str(raw_stamp)[:40]}"
    try:
        usd_value = float(str(raw_usd).replace(",", "").strip())
    except (TypeError, ValueError):
        return f"invalid_usd1_format; usd1={str(raw_usd)[:40]!r}; last_modified={str(raw_stamp)[:40]}"
    if not 10_000 <= usd_value <= 10_000_000:
        return f"usd1_out_of_range; usd1={usd_value:,.0f}; accepted=10000..10000000; last_modified={str(raw_stamp)[:40]}"
    return f"quote_rejected_for_other_reason; usd1={usd_value:g}; age_hours={age_hours:.2f}; keys={keys}"


def fetch_bonbast_market():
    """Fetch current free-market rates from Bonbast's public read-only website endpoint."""
    import time
    errors = []
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
        "Accept-Language": "en-US,en;q=0.9",
    })
    session.cookies.update({"cookieconsent_status": "true", "st_bb": "0"})
    try:
        for attempt in range(2):
            try:
                home = session.get("https://www.bonbast.com/", timeout=15)
                home.raise_for_status()
                token_match = re.search(r"""\bparam\s*[:=]\s*["']([^"']+)["']""", home.text)
                if not token_match:
                    raise ValueError("Bonbast homepage token not found")
                response = session.post(
                    "https://www.bonbast.com/json",
                    data={"param": token_match.group(1)},
                    headers={
                        "Accept": "application/json, text/javascript, */*; q=0.01",
                        "Origin": "https://www.bonbast.com",
                        "Referer": "https://www.bonbast.com/",
                        "X-Requested-With": "XMLHttpRequest",
                    },
                    timeout=15,
                )
                response.raise_for_status()
                payload = response.json()
                if "reset" in payload and attempt == 0:
                    continue
                parsed = _parse_bonbast_payload(payload)
                if parsed:
                    return parsed
                detail = _bonbast_failure_detail(payload)
                raise ValueError("Bonbast validation failed: " + detail)
            except (requests.RequestException, ValueError, TypeError) as exc:
                errors.append(str(exc)[:160])
                if attempt == 0:
                    time.sleep(1)
        return {
            "provider": "Bonbast", "status": "unavailable", "timestamp_utc": None,
            "usd_toman": None, "usd_buy_toman": None, "aed_toman": None,
            "gold18_toman": None, "gold_ounce_usd": None,
            "url": "https://www.bonbast.com/", "error": "; ".join(errors),
        }
    finally:
        session.close()
