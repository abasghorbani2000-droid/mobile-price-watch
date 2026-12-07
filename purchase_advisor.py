"""Conservative purchase-timing advisor and actionable Telegram alerts."""
import json
import os
from io import BytesIO
from html import escape
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo
from urllib.parse import urlparse

import requests
from telegram_delivery import telegram_post
import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
from forecast import build_daily_series, _walk_forward, _fit, _predict, _mape, _mae, _percentile
from external_history import load_external_history

ROOT = Path(__file__).parent
HISTORY_FILE = ROOT / "data" / "history.json"
WATCHLIST = json.loads((ROOT / "watchlist.json").read_text(encoding="utf-8"))
WATCHED_MODEL_NAMES = {item["name"] for item in WATCHLIST}
IRAN_TZ = ZoneInfo("Asia/Tehran")
HORIZONS = (7, 14, 21)
MIN_BACKTEST_SAMPLES = 5
MIN_WINDOW_DAYS = 10
MIN_DISCOUNT_PCT = 1.5
ALERT_COOLDOWN = timedelta(hours=72)


def load_historical_context():
    """Load external dated price series as a separate benchmark, never as market median."""
    try:
        return load_external_history()
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return {"products": [], "supplemental_evidence": []}


def historical_context_for_model(name, data):
    products = [item for item in data.get("products", []) if item.get("watchlist_name") == name]
    if products:
        product = products[0]
        series = product.get("series", [])
        if len(series) >= 3:
            window = series[-min(10, len(series)):]
            first_date, first_price = window[0]
            last_date, last_price = window[-1]
            change = (last_price - first_price) / first_price * 100 if first_price else 0
            direction = "up" if change >= 2 else "down" if change <= -2 else "flat"
            return {
                "status": "benchmark_only", "source": product.get("marketplace"),
                "observations": len(series), "window_observations": len(window),
                "from_date": first_date, "to_date": last_date,
                "first_price": first_price, "latest_price": last_price,
                "change_pct": round(change, 2), "direction": direction,
                "forecast_training": False, "market_median_merge": False,
            }

    evidence = [
        item for item in data.get("supplemental_evidence", [])
        if item.get("watchlist_name") == name and item.get("capacity") == "8/256"
    ]
    if evidence:
        return {
            "status": "sparse_snapshots", "observations": len(evidence),
            "snapshots": [
                {"date": item.get("observed_date_jalali") or item.get("observed_date"),
                 "price_toman": item.get("price_toman"), "source": item.get("source"),
                 "marketplace": item.get("marketplace"), "confidence": item.get("confidence")}
                for item in evidence
            ],
            "forecast_training": False, "market_median_merge": False,
        }
    return {"status": "unavailable", "forecast_training": False, "market_median_merge": False}


def classify_news_market_pressure(history, now=None):
    """Turn recent headline themes into a cautious internal risk bias; never expose articles."""
    now = now or datetime.now(timezone.utc)
    latest = None
    for row in reversed(history):
        context = row.get("news_context")
        if isinstance(context, dict) and context.get("status") == "ok":
            latest = context
            break
    if not latest:
        return {"status": "unavailable", "direction": "unknown", "score": 0, "articles_used": 0}
    fetched_at = latest.get("fetched_at_utc")
    try:
        fetched = datetime.fromisoformat(str(fetched_at).replace("Z", "+00:00"))
        if fetched.tzinfo is None:
            fetched = fetched.replace(tzinfo=timezone.utc)
        age_seconds = (now.astimezone(timezone.utc) - fetched.astimezone(timezone.utc)).total_seconds()
        if age_seconds < -300 or age_seconds > 24 * 3600:
            return {"status": "stale", "direction": "unknown", "score": 0, "articles_used": 0}
    except (TypeError, ValueError):
        return {"status": "unavailable", "direction": "unknown", "score": 0, "articles_used": 0}

    upward_terms = (
        "sanction", "war", "conflict", "attack on iran", "strike on iran",
        "blockade", "import ban", "ban on imports", "customs closure",
        "tariff increase", "rial falls", "rial weakens", "currency crisis",
        "تحریم", "جنگ", "درگیری", "حمله", "محدودیت واردات", "ممنوعیت واردات",
        "بسته شدن گمرک", "افزایش تعرفه", "سقوط ریال", "افت ارزش ریال",
        "افزایش نرخ ارز", "افزایش دلار",
    )
    downward_terms = (
        "sanctions relief", "sanctions lifted", "ceasefire", "de-escalation",
        "peace deal", "import restrictions lifted", "tariff cut", "rial strengthens",
        "lifting import ban", "کاهش تحریم", "رفع تحریم", "آتش بس", "آتش‌بس",
        "کاهش تنش", "توافق صلح", "رفع ممنوعیت واردات", "کاهش تعرفه",
        "تقویت ریال", "ثبات نرخ ارز", "کاهش نرخ ارز", "کاهش دلار",
    )
    score = 0
    used = 0
    for article in latest.get("articles", []):
        title = str(article.get("title") or "").lower()
        if not title:
            continue
        down = any(term in title for term in downward_terms)
        up = any(term in title for term in upward_terms) and not down
        if up == down:
            continue
        weight = 2 if article.get("risk") == "high_attention" else 1
        score += weight if up else -weight
        used += 1

    direction = "upward_pressure" if score >= 2 else "downward_pressure" if score <= -2 else "neutral"
    return {
        "status": "heuristic_context", "direction": direction, "score": score,
        "articles_used": used, "fetched_at_utc": latest.get("fetched_at_utc"),
        "confidence": "low",
        "note": "Headline keyword signal only; contextual risk, not a verified fact or price forecast.",
    }


def _historical_context_text(context):
    if context.get("status") == "benchmark_only":
        arrow = "🔺" if context["direction"] == "up" else "🔻" if context["direction"] == "down" else "➖"
        return (
            f"📚 سابقه مستقل {context['source']}: {arrow} {context['change_pct']:+.1f}٪ "
            f"در {context['window_observations']} مشاهده اخیر "
            f"({context['from_date']} تا {context['to_date']})؛ معیار کمکی، نه میانگین کل بازار."
        )
    if context.get("status") == "sparse_snapshots":
        samples = context.get("snapshots", [])
        details = "؛ ".join(
            f"{item.get('date')}: {int(item.get('price_toman')):,} تومان ({item.get('marketplace') or item.get('source')})"
            for item in samples if isinstance(item.get("price_toman"), (int, float))
        )
        return (
            f"📚 سابقه بیرونی: {context['observations']} مشاهده پراکنده"
            + (f"؛ {details}" if details else "")
            + "؛ به‌دلیل کمبود/تفاوت منابع، جهت روند قابل اتکا نیست."
        )
    return "📚 سابقه قیمت بیرونی معتبر برای این مدل در دسترس نیست."


def _jalali_date_to_gregorian(value):
    """Convert YYYY-MM-DD Jalali date to Gregorian date for freshness checks."""
    try:
        jy, jm, jd = (int(part) for part in str(value).split("-"))
        jy += 1595
        days = -355668 + 365 * jy + (jy // 33) * 8 + ((jy % 33 + 3) // 4) + jd
        days += (jm - 1) * 31 if jm < 7 else (jm - 7) * 30 + 186
        gy = 400 * (days // 146097)
        days %= 146097
        if days > 36524:
            gy += 100 * ((days - 1) // 36524)
            days = (days - 1) % 36524
        if days >= 365:
            gy += 4 * (days // 1461)
            days %= 1461
        if days > 365:
            gy += (days - 1) // 365
            days = (days - 1) % 365
        gd = days + 1
        leap = gy % 4 == 0 and (gy % 100 != 0 or gy % 400 == 0)
        month_days = [31, 29 if leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
        gm = 1
        while gm <= 12 and gd > month_days[gm - 1]:
            gd -= month_days[gm - 1]
            gm += 1
        from datetime import date
        return date(gy, gm, gd)
    except (TypeError, ValueError, IndexError):
        return None


def directional_outlook_for_model(rows, historical, news_signal, now=None, advice=None):
    """Produce a simple directional outlook; never turn weak context into a forecast."""
    now = now or datetime.now(IRAN_TZ)
    score = 0
    evidence = []
    forecast = ((advice or {}).get("forecasts") or {}).get("forecasts", {}).get("7", {})
    current = (advice or {}).get("current_price")
    international = next(
        (row.get("international_price_correlation") for row in reversed(rows)
         if isinstance(row.get("international_price_correlation"), dict)),
        {},
    )
    international_note = None
    if (international.get("validated_for_decision")
            and isinstance(international.get("international_trend_pct"), (int, float))
            and isinstance(international.get("pass_through_beta"), (int, float))
            and international.get("pass_through_beta") > 0):
        global_change = international["international_trend_pct"]
        if global_change >= 2:
            score += 1
            evidence.append("international")
            international_note = (
                f"روند قیمت جهانی {global_change:+.1f}٪ است؛ رابطه با بازار ایران "
                f"با تأخیر {international.get('best_lag_days')} روز و آزمون خارج از نمونه تأیید شده."
            )
        elif global_change <= -2:
            score -= 1
            evidence.append("international")
            international_note = (
                f"روند قیمت جهانی {global_change:+.1f}٪ کاهشی است؛ رابطه با بازار ایران "
                f"با تأخیر {international.get('best_lag_days')} روز و آزمون خارج از نمونه تأیید شده."
            )
    if (forecast.get("status") == "ok" and forecast.get("confidence") in {"medium", "high"}
            and isinstance(current, (int, float)) and current > 0):
        predicted = forecast.get("predicted_price")
        if isinstance(predicted, (int, float)):
            forecast_change = (predicted - current) / current * 100
            if forecast_change >= 1:
                score += 3
                evidence.append("forecast")
            elif forecast_change <= -1:
                score -= 3
                evidence.append("forecast")
    if "forecast" in evidence:
        if score > 0:
            return {"direction": "up", "label": "احتمال افزایش", "symbol": "🔴⬆️", "confidence": "متوسط",
                    "international_note": international_note}
        return {"direction": "down", "label": "احتمال کاهش", "symbol": "🟢⬇️", "confidence": "متوسط",
                "international_note": international_note}
    live_points = {}
    for row in rows:
        stamp = _record_time(row)
        price = _comparison_price(row)
        if stamp is not None and price is not None:
            live_points[stamp.date()] = price
    ordered = sorted(live_points.items())
    live_direction = None
    if len(ordered) >= 3 and (ordered[-1][0] - ordered[0][0]).days >= 2:
        first = median(price for _, price in ordered[:min(3, len(ordered))])
        last = median(price for _, price in ordered[-min(3, len(ordered)):])
        change = (last - first) / first * 100 if first else 0
        if change >= 1.5:
            score += 2
            live_direction = "up"
            evidence.append("live")
        elif change <= -1.5:
            score -= 2
            live_direction = "down"
            evidence.append("live")

    historical_direction = None
    if historical.get("status") == "benchmark_only" and historical.get("observations", 0) >= 8:
        end_date = _jalali_date_to_gregorian(historical.get("to_date"))
        change = historical.get("change_pct", 0)
        if end_date and 0 <= (now.date() - end_date).days <= 14:
            if change >= 2:
                score += 1
                historical_direction = "up"
                evidence.append("historical")
            elif change <= -2:
                score -= 1
                historical_direction = "down"
                evidence.append("historical")

    if news_signal.get("status") == "heuristic_context":
        if news_signal.get("direction") == "upward_pressure":
            score += 1
        elif news_signal.get("direction") == "downward_pressure":
            score -= 1
        if news_signal.get("direction") in {"upward_pressure", "downward_pressure"}:
            evidence.append("news")

    if "forecast" in evidence:
        pass
    elif live_direction:
        pass
    elif score == 0 and "historical" in evidence and "news" in evidence:
        return {
            "direction": "mixed", "label": "روند متناقض",
            "symbol": "🟡↔️", "confidence": "پایین",
            "international_note": international_note,
        }
    elif abs(score) >= 2 and ("historical" in evidence or "international" in evidence):
        pass
    elif abs(score) == 1 and ("historical" in evidence or "live" in evidence or "international" in evidence):
        pass
    else:
        return {
            "direction": "unknown", "label": "جهت نامشخص",
            "symbol": "⚪", "confidence": "پایین",
            "international_note": international_note,
        }

    if score >= 2:
        direction, label, symbol = "up", "احتمال افزایش", "🔴⬆️"
    elif score <= -2:
        direction, label, symbol = "down", "احتمال کاهش", "🟢⬇️"
    elif score > 0:
        direction, label, symbol = "up", "تمایل به افزایش", "🟠↗️"
    elif score < 0:
        direction, label, symbol = "down", "تمایل به کاهش", "🔵↘️"
    else:
        direction, label, symbol = "mixed", "روند متناقض", "🟡↔️"

    confidence = "متوسط" if "forecast" in evidence or ("live" in evidence and ("historical" in evidence or "news" in evidence)) else "پایین"
    return {"direction": direction, "label": label, "symbol": symbol, "confidence": confidence,
            "international_note": international_note}


def _fa_digits(value):
    return str(value).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))


def _external_price_reference(name, data):
    """Return the newest exact-capacity external historical observation with provenance."""
    candidates = []
    for product in data.get("products", []):
        if product.get("watchlist_name") != name or product.get("capacity") != "8/256":
            continue
        points = product.get("series") or []
        if points:
            date_text, price = points[-1]
            candidates.append({
                "date": date_text, "price": price,
                "source": product.get("marketplace") or product.get("source_id") or "منبع بیرونی",
                "url": product.get("source_url"),
                "kind": "historical_series",
            })
    for item in data.get("supplemental_evidence", []):
        if item.get("watchlist_name") != name or item.get("capacity") != "8/256":
            continue
        date_text = item.get("observed_date_jalali") or item.get("observed_date")
        price = item.get("price_toman")
        if not date_text or not isinstance(price, (int, float)) or price <= 0:
            continue
        candidates.append({
            "date": date_text, "price": price,
            "source": item.get("marketplace") or item.get("source") or "منبع بیرونی",
            "url": item.get("source_url"),
            "kind": "single_snapshot",
        })

    def date_key(item):
        raw = str(item["date"])
        if raw[:4].isdigit() and int(raw[:4]) >= 1400:
            converted = _jalali_date_to_gregorian(raw)
            return converted.toordinal() if converted else 0
        try:
            from datetime import date
            return date.fromisoformat(raw).toordinal()
        except ValueError:
            return 0

    return max(candidates, key=date_key) if candidates else None


def _telegram_link(url, label="لینک خرید"):
    """Render a compact clickable Telegram HTML link."""
    if not isinstance(url, str) or not url.startswith(("https://", "http://")):
        return "لینک مستقیم موجود نیست"
    return f'<a href="{escape(url, quote=True)}">{escape(label)}</a>'


def _format_model_block(name, price, price_reference, outlook, advice, live_source_urls=None, best_offer=None,
                        source_comparison=None, provider_summaries=None):
    buy_text = "🛒 خرید مناسب" if advice.get("decision") == "buy_now" else "⏳ فعلاً صبر"
    source_comparison = source_comparison or {}
    provider_summaries = provider_summaries or {}
    if isinstance(price, (int, float)) and price > 0:
        formatted_price = f"{price:,.0f}".replace(",", "٬")
        price_label = "قیمت مرجع توافقی منابع مستقل" if source_comparison.get("status") == "agree" else "قیمت مرجع بازار (میانه فروشندگان)"
        price_line = f"💰 {price_label}: {_fa_digits(formatted_price)} تومان"
        urls = [url for url in (live_source_urls or []) if isinstance(url, str) and url.startswith(("https://", "http://"))]
        links = "  |  ".join(_telegram_link(url, "لینک منبع قیمت") for url in urls)
        source_line = "🔗 " + (links if links else "لینک مستقیم در داده این نمونه موجود نیست")
    elif price_reference:
        formatted_price = f"{price_reference['price']:,.0f}".replace(",", "٬")
        price_line = f"💰 آخرین قیمت ثبت‌شده: {_fa_digits(formatted_price)} تومان"
        source_line = (
            f"📚 منبع: {escape(str(price_reference['source']))}  |  "
            f"{_telegram_link(price_reference.get('url'), 'لینک منبع قیمت')}  |  "
            f"تاریخ ثبت: {_fa_digits(price_reference['date'])}؛ این قیمت تاریخی است، نه نرخ لحظه‌ای"
        )
    else:
        raise RuntimeError(f"No verified live or historical price for {name}; report withheld.")
    source_evidence_line = None
    comparison_status = source_comparison.get("status")
    if comparison_status == "agree":
        sources = source_comparison.get("sources") or {}
        labels = {"mobile.ir": "Mobile.ir", "technolife": "تکنولایف", "torob": "ترب", "digikala": "دیجی‌کالا"}
        parts = []
        for source, source_price in sources.items():
            count = (provider_summaries.get(source) or {}).get("unique_sellers")
            count_text = f"{count} فروشنده" if isinstance(count, int) else "تعداد نامشخص"
            parts.append(f"{labels.get(source, source)}: {count_text}")
        source_evidence_line = "🧮 مبنای قیمت: توافق " + "؛ ".join(parts)
    elif comparison_status == "divergence":
        spread = source_comparison.get("difference_pct")
        detail = f"؛ اختلاف حدود {_fa_digits(f'{spread:.1f}'.replace('.', '٫'))}٪" if isinstance(spread, (int, float)) else ""
        source_evidence_line = "⚠️ منابع مستقل با هم اختلاف دارند؛ قیمت توافقی و توصیه خرید بر پایه این نمونه صادر نمی‌شود" + detail
    elif comparison_status and comparison_status.endswith("_only"):
        source_evidence_line = "ℹ️ قیمت مرجع فقط از یک منبع مستقل قابل‌استفاده به دست آمده است"

    historical_line = None
    if isinstance(price, (int, float)) and price > 0 and price_reference:
        historical_price = _fa_digits(f"{price_reference['price']:,.0f}".replace(",", "٬"))
        historical_source = escape(str(price_reference.get("source") or "منبع تاریخی"))
        historical_line = (
            f"📚 سابقه مستقل {historical_source}: {historical_price} تومان "
            f"({escape(str(price_reference['date']))})؛ "
            f"{_telegram_link(price_reference.get('url'), 'مشاهده سابقه منبع')}"
        )
    offer_lines = []
    if isinstance(best_offer, dict) and isinstance(best_offer.get("price"), (int, float)):
        offer_price = _fa_digits(f"{best_offer['price']:,.0f}".replace(",", "٬"))
        seller = escape(str(best_offer.get("seller") or "فروشنده"))
        age = best_offer.get("age_hours")
        if best_offer.get("source") == "digikala":
            age_text = "؛ آخرین مشاهده ثبت‌شده از دیجی‌کالا"
        elif best_offer.get("source") == "technolife":
            age_text = "؛ آخرین مشاهده ثبت‌شده از تکنولایف"
        else:
            age_text = f"؛ به‌روزرسانی آگهی حدود {_fa_digits(f'{age:g}')} ساعت پیش" if isinstance(age, (int, float)) else ""
        offer_url = best_offer.get("seller_url") or best_offer.get("source_url")
        source_label = {"torob": "ترب", "digikala": "دیجی‌کالا", "technolife": "تکنولایف", "mobile.ir": "Mobile.ir"}.get(best_offer.get("source"), "بازار")
        trust_text = "؛ فروشنده رسمی" if best_offer.get("official") else "؛ فروشنده مورداعتماد" if best_offer.get("trusted") else ""
        if best_offer.get("sold_by_technolife"):
            trust_text += "؛ فروشنده خود تکنولایف"
        if best_offer.get("shop_score"):
            trust_text += f"؛ امتیاز {escape(str(best_offer['shop_score']))}/5"
        if best_offer.get("seller_on_time_pct"):
            trust_text += f"؛ ارسال به‌موقع {escape(str(best_offer['seller_on_time_pct']))}%"
        if best_offer.get("warranty"):
            trust_text += f"؛ {escape(str(best_offer['warranty']))}"
        offer_lines.append(
            f"🏷️ <b>کمترین پیشنهاد تازه: {offer_price} تومان</b> — {seller} ({source_label}){age_text}{trust_text} "
            f"| {_telegram_link(offer_url, 'مشاهده پیشنهاد')}"
        )
        other_offers = best_offer.get("other_offers") or []
        if other_offers:
            other_text = []
            for item in other_offers[:2]:
                other_price = _fa_digits(f"{item['price']:,.0f}".replace(",", "٬"))
                other_seller = escape(str(item.get("seller") or "فروشگاه"))
                other_url = item.get("seller_url") or item.get("source_url")
                other_source = {"torob": "ترب", "digikala": "دیجی‌کالا", "technolife": "تکنولایف", "mobile.ir": "Mobile.ir"}.get(item.get("source"), "بازار")
                other_text.append(
                    f"{other_seller} ({other_source}): {other_price} تومان ({_telegram_link(other_url, 'لینک')})"
                )
            offer_lines.append("🔎 سایر پیشنهادهای تازه: " + " | ".join(other_text))
        offer_lines.append("⚠️ این قیمت‌ها پیشنهاد ثبت‌شده فروشندگان‌اند؛ موجودی و نو بودن کالا هنگام خرید باید تأیید شود.")
    return [
        f"📱 <b>{escape(str(name))}</b>  |  <b>نسخه 8/256</b>",
        f"<b>{price_line}</b>",
        *([source_evidence_line] if source_evidence_line else []),
        *offer_lines,
        *([historical_line] if historical_line else []),
        source_line,
        f"{outlook['symbol']} <b>جهت احتمالی: {escape(str(outlook['label']))}</b>  |  اطمینان: <b>{escape(str(outlook['confidence']))}</b>",
        f"<b>{buy_text}</b>",
        *([f"🌐 {escape(str(outlook['international_note']))}"] if outlook.get("international_note") else []),
        *([f"🧾 {escape(str(advice['reason']))}"] if advice.get("benchmark_only") and advice.get("reason") else []),
    ]

def _news_pressure_text(signal):
    labels = {
        "upward_pressure": "افزایشی",
        "downward_pressure": "کاهشی",
        "neutral": "خنثی/نامشخص",
        "unknown": "نامشخص",
    }
    return f"🧭 فشار عوامل بیرونی: {labels.get(signal.get('direction'), 'نامشخص')} (اطمینان پایین؛ فقط عامل زمینه‌ای)"


def extended_forecasts(records):
    """Produce 7/14/21-day forecasts only when exact-horizon backtests support them."""
    series = build_daily_series(records)
    result = {"daily_points": len(series), "forecasts": {}}
    if not series:
        return result
    latest = series[-1]
    for horizon in HORIZONS:
        pairs = _walk_forward(series, horizon)
        model_scores = [(p["actual"], p["model"]) for p in pairs]
        naive_scores = [(p["actual"], p["naive"]) for p in pairs]
        model_mape, naive_mape = _mape(model_scores), _mape(naive_scores)
        model_mae, naive_mae = _mae(model_scores), _mae(naive_scores)
        if len(series) < 12 + horizon or len(pairs) < MIN_BACKTEST_SAMPLES:
            result["forecasts"][str(horizon)] = {
                "status": "insufficient_history",
                "backtest_samples": len(pairs),
                "backtest_mape_pct": round(model_mape, 2) if model_mape is not None else None,
            }
            continue
        use_regression = (
            model_mape is not None and (naive_mape is None or model_mape < naive_mape)
            and model_mae is not None and (naive_mae is None or model_mae < naive_mae)
        )
        method = "linear_trend" if use_regression else "naive_last_price"
        training = series[-14:]
        fit = _fit(training)
        target_day = latest["day"] + timedelta(days=horizon)
        predicted = _predict(fit, target_day) if use_regression else latest["price"]
        errors = [
            abs(p["actual"] - (p["model"] if use_regression else p["naive"])) / p["actual"] * 100
            for p in pairs if p["actual"] > 0
        ]
        band_pct = max(0.5, _percentile(errors, 0.90)) if errors else None
        if band_pct is None:
            result["forecasts"][str(horizon)] = {"status": "insufficient_history", "backtest_samples": len(pairs)}
            continue
        band = predicted * band_pct / 100
        chosen_mape = model_mape if use_regression else naive_mape
        confidence = "low"
        if len(pairs) >= 15 and chosen_mape is not None and chosen_mape < 1.5:
            confidence = "high"
        elif len(pairs) >= 8 and chosen_mape is not None and chosen_mape < 4:
            confidence = "medium"
        result["forecasts"][str(horizon)] = {
            "status": "ok", "method": method, "predicted_price": round(predicted),
            "lower": round(max(1, predicted - band)), "upper": round(predicted + band),
            "backtest_samples": len(pairs),
            "backtest_mape_pct": round(chosen_mape, 2) if chosen_mape is not None else None,
            "historical_error_band_pct": round(band_pct, 2), "confidence": confidence,
        }
    result["latest_date"] = latest["date"]
    return result


def evaluate_purchase(records):
    """Recommend buying only with a real discount and a validated, non-falling 7-day outlook."""
    series = build_daily_series(records)
    forecasts = extended_forecasts(records)
    if not series:
        return {"decision": "insufficient_data", "reason": "قیمت معتبر و هم‌ساز برای تحلیل وجود ندارد.", "forecasts": forecasts}
    latest = series[-1]
    recent = [p for p in series if 0 <= (latest["day"] - p["day"]).days <= 13]
    if len(recent) < MIN_WINDOW_DAYS:
        return {
            "decision": "insufficient_data",
            "reason": f"برای مقایسه قابل اتکا فقط {len(recent)} روز معتبر در بازه ۱۴روزه وجود دارد؛ حداقل {MIN_WINDOW_DAYS} روز لازم است.",
            "current_price": round(latest["price"]), "daily_points_14d": len(recent), "forecasts": forecasts,
        }
    baseline = median(p["price"] for p in recent)
    discount = (baseline - latest["price"]) / baseline * 100 if baseline else 0
    f7 = forecasts["forecasts"].get("7", {})
    common = {
        "current_price": round(latest["price"]), "reference_median_14d": round(baseline),
        "discount_vs_14d_median_pct": round(discount, 2),
        "daily_points_14d": len(recent), "forecasts": forecasts,
    }
    if discount < MIN_DISCOUNT_PCT:
        return {**common, "decision": "wait", "reason": f"قیمت فعلی فقط {discount:.1f}٪ پایین‌تر از میانه ۱۴روزه است؛ تخفیف حداقل {MIN_DISCOUNT_PCT:.1f}٪ هنوز دیده نمی‌شود."}
    if f7.get("status") != "ok":
        return {**common, "decision": "wait", "reason": "قیمت نسبت به سابقه اخیر مناسب‌تر شده، اما پیش‌بینی ۷روزه هنوز آزمون گذشته‌نگر کافی ندارد؛ فعلاً خرید فوری توصیه نمی‌شود."}
    if f7.get("confidence") == "low":
        return {**common, "decision": "wait", "reason": "قیمت پایین‌تر از میانه اخیر است، اما دقت پیش‌بینی ۷روزه هنوز اطمینان کافی ندارد."}
    if f7["predicted_price"] < latest["price"] * 0.99:
        return {**common, "decision": "wait", "reason": f"با وجود افت {discount:.1f}٪ نسبت به میانه ۱۴روزه، پیش‌بینی ۷روزه هنوز احتمال قیمت حداقل ۱٪ پایین‌تر را نشان می‌دهد."}
    return {**common, "decision": "buy_now", "reason": f"قیمت فعلی {discount:.1f}٪ پایین‌تر از میانه ۱۴روزه است و پیش‌بینی آزموده‌شده ۷روزه افت معنادار دیگری را نشان نمی‌دهد."}




def evaluate_external_benchmark_purchase(name, current_price, external_data, now=None):
    """Use a fresh exact-capacity external series as a separate historical benchmark.

    Keep the latest ten observations (up to 90 days of source history) rather than
    requiring five observations inside an arbitrary 35-day window. This allows
    genuine, sparse historical archives to inform the decision without pretending
    that missing dates are daily observations or training the live forecast.
    """
    now = now or datetime.now(IRAN_TZ)
    if not isinstance(current_price, (int, float)) or current_price <= 0:
        return {"decision": "insufficient_data", "benchmark_status": "no_live_price"}
    product = next((item for item in external_data.get("products", [])
        if item.get("watchlist_name") == name and item.get("capacity") == "8/256"), None)
    if not product:
        return {"decision": "insufficient_data", "benchmark_status": "no_exact_series"}
    dated = []
    for date_text, price in product.get("series", []):
        day = _chart_date(date_text)
        if day and isinstance(price, (int, float)) and price > 0:
            age = (now.date() - day).days
            if 0 <= age <= 90:
                dated.append((day, float(price)))
    dated.sort()
    if (len(dated) < 5 or (dated[-1][0] - dated[0][0]).days < 14
            or (now.date() - dated[-1][0]).days > 10):
        return {"decision": "insufficient_data", "benchmark_status": "stale_or_sparse",
            "benchmark_observations": len(dated),
            "benchmark_latest_date": dated[-1][0].isoformat() if dated else None}

    # Use the most recent ten source observations, preserving the archive's actual
    # sampling cadence. No interpolation or synthetic daily values are introduced.
    window = dated[-10:]
    prices = sorted(price for _, price in window)
    historical_median = median(prices)
    lower_quartile = prices[int((len(prices) - 1) * 0.25)]
    discount = (historical_median - current_price) / historical_median * 100
    split = max(2, len(window) // 2)
    first_half = median(price for _, price in window[:split])
    second_half = median(price for _, price in window[split:])
    trend_pct = (second_half - first_half) / first_half * 100 if first_half else 0

    below_quartile = current_price <= lower_quartile * 0.99
    stable_or_rising = trend_pct >= -1.5
    discounted_and_rising = discount >= 3.0 and trend_pct >= 2.0
    decision = "buy_now" if ((below_quartile and stable_or_rising) or discounted_and_rising) else "wait"
    if below_quartile and stable_or_rising:
        reason = (f"قیمت زنده {discount:.1f}٪ پایین‌تر از میانه ۱۰ مشاهده اخیر و حداقل ۱٪ "
                  "پایین‌تر از چارک اول آرشیو است؛ روند آرشیو نزولی معنادار نیست.")
    elif discounted_and_rising:
        reason = (f"قیمت زنده {discount:.1f}٪ پایین‌تر از میانه سابقه است و "
                  f"روند نیمه اخیر آرشیو {trend_pct:+.1f}٪ افزایشی است؛ تعویق خرید ریسک دارد.")
    elif trend_pct < -1.5:
        reason = (f"با وجود فاصله {discount:+.1f}٪ قیمت زنده از میانه آرشیو، "
                  f"روند نیمه اخیر آرشیو {trend_pct:+.1f}٪ کاهشی است؛ احتمال ادامه افت مانع توصیه خرید فوری می‌شود.")
    else:
        reason = (f"قیمت زنده {discount:+.1f}٪ نسبت به میانه ۱۰ مشاهده اخیر فاصله دارد؛ "
                  f"روند آرشیو {trend_pct:+.1f}٪ است و شرط تخفیف/روند برای خرید فوری کامل نیست.")
    return {"decision": decision, "benchmark_status": "usable",
        "benchmark_source": product.get("marketplace") or product.get("source_id"),
        "benchmark_observations": len(window), "benchmark_from_date": window[0][0].isoformat(),
        "benchmark_to_date": window[-1][0].isoformat(), "benchmark_median": round(historical_median),
        "benchmark_lower_quartile": round(lower_quartile), "benchmark_discount_pct": round(discount, 2),
        "benchmark_trend_pct": round(trend_pct, 2), "benchmark_only": True,
        "forecast_training": False, "reason": reason}


DEAL_DISCOUNT_PCT = 5.0
DEAL_ALERT_COOLDOWN = timedelta(hours=24)
MAX_DEAL_SAMPLE_AGE = timedelta(minutes=20)


def _seller_offer_rows(listings, source, source_url=None):
    """Keep only fresh, explicitly new/in-stock offers with a direct offer URL."""
    grouped = {}
    excluded_terms = ("کارکرده", "دست دوم", "استوک", "بدون رجیستر", "رجیستر نشده")
    for item in listings or []:
        seller = str(item.get("seller") or "").strip()
        capacity = item.get("capacity")
        evidence = str(item.get("evidence") or "")
        price = item.get("price")
        offer_url = str(item.get("offer_url") or "").strip()
        parsed_url = urlparse(offer_url)
        verified_offer = (
            item.get("availability_status") == "in_stock"
            and item.get("condition_status") == "new"
            and parsed_url.scheme in {"http", "https"}
            and bool(parsed_url.netloc)
        )
        if (not seller or capacity != "8/256"
                or item.get("freshness_status") != "fresh" or not verified_offer):
            continue
        if any(term in evidence.lower() for term in excluded_terms):
            continue
        if isinstance(price, bool) or not isinstance(price, (int, float)) or price <= 0:
            continue
        current = grouped.get(seller)
        if current is None or float(price) < current["price"]:
            grouped[seller] = {
                "seller": seller, "price": float(price), "source": source,
                "source_url": offer_url,
            }
    return list(grouped.values())


def find_deal_candidates(record, minimum_discount_pct=DEAL_DISCOUNT_PCT):
    """Find unusually cheap, verified in-stock new offers against peers on the same source."""
    if record.get("status") != "ok":
        return []
    if (record.get("quality_audit") or {}).get("status") not in {"passed", "warning"}:
        return []
    candidates = []
    sources = [
        ("موبایل‌آی‌آر", record.get("listings", []), record.get("url")),
        ("ایمالز", (record.get("emalls") or {}).get("listings", []), (record.get("emalls") or {}).get("url")),
    ]
    for source_name, listings, source_url in sources:
        if not source_url:
            continue
        offers = _seller_offer_rows(listings, source_name, source_url)
        for offer in offers:
            peers = [item["price"] for item in offers if item["seller"] != offer["seller"]]
            if len(peers) < 3:
                continue
            reference = median(peers)
            discount = (reference - offer["price"]) / reference * 100 if reference else 0
            if discount + 1e-9 < minimum_discount_pct:
                continue
            candidates.append({
                "name": record.get("name", "مدل نامشخص"),
                "seller": offer["seller"],
                "source": source_name,
                "source_url": offer["source_url"],
                "price": round(offer["price"]),
                "peer_median": round(reference),
                "discount_pct": round(discount, 2),
                "capacity": "8/256",
                "evidence": "قیمت تازه با موجودی تأییدشده، کالای نو و لینک مستقیم پیشنهاد فروشنده با حداقل سه فروشنده دیگر مقایسه شده است؛ پیش از پرداخت مشخصات و شرایط را دوباره بررسی کن.",
            })
    return sorted(candidates, key=lambda item: item["discount_pct"], reverse=True)


def _deal_alert_was_sent(history, current_record, candidate, now):
    current_stamp = _record_time(current_record)
    for row in history:
        if row is current_record:
            continue
        stamp = _record_time(row)
        if stamp is None or current_stamp is None or not timedelta(0) <= now - stamp <= DEAL_ALERT_COOLDOWN:
            continue
        if row.get("name") != candidate["name"]:
            continue
        for sent in row.get("deal_alerts_sent", []):
            if (sent.get("seller") == candidate["seller"]
                    and sent.get("source") == candidate["source"]
                    and sent.get("price")
                    and abs(sent["price"] - candidate["price"]) / candidate["price"] <= 0.01):
                return True
    return False


def collect_actionable_deals(history, now=None):
    """Return fresh candidate deals from the newest valid sample for each model."""
    now = now or datetime.now(IRAN_TZ)
    latest = {}
    for row in history:
        name = row.get("name")
        stamp = _record_time(row)
        if name not in WATCHED_MODEL_NAMES or stamp is None or not timedelta(0) <= now - stamp <= MAX_DEAL_SAMPLE_AGE:
            continue
        if name not in latest or stamp > _record_time(latest[name]):
            latest[name] = row
    result = []
    for row in latest.values():
        for candidate in find_deal_candidates(row):
            if not _deal_alert_was_sent(history, row, candidate, now):
                result.append(candidate)
    return sorted(result, key=lambda item: item["discount_pct"], reverse=True)[:8]


def _format_deal_candidates(candidates):
    if not candidates:
        return []
    lines = ["", "🔥 فرصت قیمت:"]
    for item in candidates:
        price_text = _fa_digits(f"{item['price']:,}".replace(",", "٬"))
        discount_text = _fa_digits(f"{item['discount_pct']:.1f}")
        lines.append(
            f"⚡ {escape(str(item['name']))}  |  {price_text} تومان  |  "
            f"{discount_text}٪ ارزان‌تر  |  {escape(str(item['seller']))}  |  "
            f"{_telegram_link(item['source_url'])}"
        )
    lines.append("⚠️ پیش از خرید، موجودی و شرایط کالا را با فروشنده تأیید کن.")
    return lines


def _record_time(row):
    value = row.get("observed_at_iran") or row.get("observed_at_utc") or row.get("observed_at")
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(IRAN_TZ)
    except (TypeError, ValueError):
        return None


def _comparison_price(row):
    """Return the same source-consistent market price used by the report."""
    if row.get("status") != "ok":
        return None
    if (row.get("quality_audit") or {}).get("status") not in {"passed", "warning"}:
        return None
    freshness = row.get("listing_freshness")
    if not isinstance(freshness, dict) or freshness.get("fresh", 0) < 3:
        return None
    comparison = (row.get("source_comparison") or {}).get("status")
    price = row.get("forecast_price")
    if price is None and comparison in {None, "mobile_ir_only", "unavailable"}:
        price = row.get("market_median")
    if price is None or isinstance(price, bool):
        return None
    try:
        price = float(price)
    except (TypeError, ValueError):
        return None
    return price if price > 0 else None


def collect_short_term_momentum(history, now=None):
    """Detect persistent short-term moves using recent seller updates and cache-aware samples."""
    now = now or datetime.now(IRAN_TZ)
    alerts = []
    window = timedelta(minutes=30)
    for name in WATCHED_MODEL_NAMES:
        candidates = []
        for row in history:
            if row.get("name") != name or row.get("status") != "ok":
                continue
            if (row.get("quality_audit") or {}).get("status") not in {"passed", "warning"}:
                continue
            stamp = _record_time(row)
            price = _comparison_price(row)
            if stamp is None or price is None or not timedelta(0) <= now - stamp <= window:
                continue
            recent_sellers = {
                item.get("seller") for item in row.get("listings", [])
                if item.get("seller")
                and item.get("freshness_status") == "fresh"
                and isinstance(item.get("age_hours"), (int, float))
                and 0 <= item["age_hours"] <= 0.5
            }
            if len(recent_sellers) < 3:
                continue
            cache_age = (row.get("source_fetch") or {}).get("cache_age_seconds")
            if isinstance(cache_age, (int, float)) and cache_age > 120:
                continue
            candidates.append((stamp, price, row))
        candidates.sort(key=lambda item: item[0])
        if len(candidates) < 3 or (candidates[-1][0] - candidates[0][0]) < timedelta(minutes=8):
            continue
        recently_alerted = False
        for prior in history:
            if prior.get("name") != name or not prior.get("momentum_alert_sent_at_iran"):
                continue
            try:
                sent_at = datetime.fromisoformat(str(prior["momentum_alert_sent_at_iran"]).replace("Z", "+00:00"))
                if sent_at.tzinfo is None:
                    sent_at = sent_at.replace(tzinfo=IRAN_TZ)
                if timedelta(0) <= now - sent_at.astimezone(IRAN_TZ) <= timedelta(minutes=30):
                    recently_alerted = True
                    break
            except (TypeError, ValueError):
                continue
        if recently_alerted:
            continue
        prices = [item[1] for item in candidates]
        changes = [(b - a) / a * 100 for a, b in zip(prices, prices[1:]) if a > 0]
        if len(changes) < 2:
            continue
        net_change = (prices[-1] - prices[0]) / prices[0] * 100
        same_direction = sum(change > 0 for change in changes) if net_change > 0 else sum(change < 0 for change in changes)
        if abs(net_change) < 1.0 or same_direction < 2:
            continue
        latest_row = candidates[-1][2]
        direction = "افزایش سریع" if net_change > 0 else "افت سریع"
        key = f"{name}|{candidates[0][0].isoformat()}|{candidates[-1][0].isoformat()}|{round(net_change, 2)}"
        if latest_row.get("momentum_alert_sent_key") == key:
            continue
        alerts.append({
            "name": name, "direction": direction, "change_pct": round(net_change, 2),
            "from_price": round(prices[0]), "to_price": round(prices[-1]),
            "sample_count": len(candidates), "latest_row": latest_row, "key": key,
        })
    return alerts


def _price_change_text(rows, latest):
    """Compare the latest valid quote with the immediately preceding valid quote."""
    current_price = _comparison_price(latest)
    current_time = _record_time(latest)
    if current_price is None or current_time is None:
        return "📊 ⚪ —"

    previous = []
    for row in rows:
        stamp = _record_time(row)
        price = _comparison_price(row)
        if stamp is not None and stamp < current_time and price is not None:
            previous.append((stamp, price))
    if not previous:
        return "📊 ⚪ —"

    previous_time, previous_price = max(previous, key=lambda item: item[0])
    change = (current_price - previous_price) / previous_price * 100
    if change > 0.00005:
        return f"📊 🔺 {change:+.2f}٪"
    if change < -0.00005:
        return f"📊 🔻 {change:+.2f}٪"
    return "📊 ➖ ۰٫۰۰٪"


def _recent_alert_exists(records, now):
    for row in reversed(records):
        if not row.get("buy_alert_sent"):
            continue
        stamp = _record_time(row)
        if stamp and timedelta(0) <= now - stamp <= ALERT_COOLDOWN:
            return True
    return False


def _format_alert(name, advice):
    return (
        f"زمان خرید مناسب تشخیص داده شد\n{ name }\n"
        f"قیمت فعلی: {advice['current_price']:,} تومان\n"
        f"میانه ۱۴ روز اخیر: {advice['reference_median_14d']:,} تومان\n"
        f"اختلاف: {advice['discount_vs_14d_median_pct']:.1f}٪ پایین‌تر\n"
        f"دلیل: {advice['reason']}\n"
        "این هشدار بر پایه داده‌های موجود است و تضمین‌کننده کمترین قیمت آینده نیست."
    )


def _chart_date(value):
    """Parse Gregorian or Jalali YYYY-MM-DD dates without inventing observations."""
    raw = str(value or "")
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date() if int(raw[:4]) >= 2000 else _jalali_date_to_gregorian(raw)
    except (TypeError, ValueError):
        return None


def build_price_trend_chart(history, model_name, external_data=None):
    """Render a premium dark dashboard while preserving exact source observations."""
    daily_prices = {}
    for row in history:
        if row.get("name") != model_name or row.get("status") != "ok":
            continue
        if (row.get("quality_audit") or {}).get("status") not in {"passed", "warning"}:
            continue
        stamp = _record_time(row)
        price = _comparison_price(row)
        if stamp is not None and price is not None:
            daily_prices.setdefault(stamp.date(), []).append(price)

    external_data = external_data or {"products": [], "supplemental_evidence": []}
    benchmark_series = []
    for product in external_data.get("products", []):
        if product.get("watchlist_name") != model_name or product.get("capacity") != "8/256":
            continue
        points = []
        for date_text, price in product.get("series", []):
            point_date = _chart_date(date_text)
            if point_date and isinstance(price, (int, float)) and price > 0:
                points.append((point_date, price / 1_000_000))
        if points:
            benchmark_series.append((str(product.get("marketplace") or product.get("source_id") or "External benchmark"), sorted(points)))

    supplemental = {}
    for item in external_data.get("supplemental_evidence", []):
        if item.get("watchlist_name") != model_name or item.get("capacity") != "8/256":
            continue
        point_date = _chart_date(item.get("observed_date_jalali") or item.get("observed_date"))
        price = item.get("price_toman")
        if point_date and isinstance(price, (int, float)) and price > 0:
            source = str(item.get("marketplace") or item.get("source") or "Supplemental snapshot")
            supplemental.setdefault(source, []).append((point_date, price / 1_000_000))

    if not daily_prices and not benchmark_series and not supplemental:
        return None

    # Premium dark dashboard styling; plotted values remain the original observations.
    fig, ax = plt.subplots(figsize=(12, 7), dpi=180)
    fig.patch.set_facecolor("#08111f")
    ax.set_facecolor("#101d30")
    fig.subplots_adjust(left=0.085, right=0.965, top=0.79, bottom=0.19)

    all_prices = []
    if daily_prices:
        dates = sorted(daily_prices)
        prices_millions = [median(daily_prices[day]) / 1_000_000 for day in dates]
        all_prices.extend(prices_millions)
        # Split the local line whenever a calendar day is missing; never imply daily observations.
        segments = []
        segment = []
        for day, price in zip(dates, prices_millions):
            if segment and (day - segment[-1][0]).days > 1:
                segments.append(segment)
                segment = []
            segment.append((day, price))
        if segment:
            segments.append(segment)
        for index, points in enumerate(segments):
            seg_dates, seg_prices = zip(*points)
            if len(points) >= 2:
                ax.plot(seg_dates, seg_prices, color="#27d7ff", linewidth=8, alpha=0.09,
                        solid_capstyle="round", zorder=3)
                ax.plot(seg_dates, seg_prices, color="#35d8f2", linewidth=3.2,
                        marker="o", markersize=6.5, markerfacecolor="#08111f",
                        markeredgecolor="#8cf3ff", markeredgewidth=1.8,
                        solid_capstyle="round",
                        label="LIVE MARKET · qualified" if index == 0 else None, zorder=5)
            else:
                ax.scatter(seg_dates, seg_prices, color="#35d8f2", marker="o", s=58,
                           edgecolors="#8cf3ff", linewidths=1.4,
                           label="LIVE MARKET · single observation" if index == 0 else None, zorder=5)
        ax.scatter([dates[-1]], [prices_millions[-1]], s=150, color="#35d8f2",
                   edgecolors="#d8fbff", linewidths=1.5, zorder=7)
        ax.annotate(f"{prices_millions[-1]:,.1f}M",
                    xy=(dates[-1], prices_millions[-1]), xytext=(12, 15),
                    textcoords="offset points", color="#08111f", fontsize=10,
                    fontweight="bold",
                    bbox=dict(boxstyle="round,pad=0.45", fc="#8cf3ff", ec="none"),
                    zorder=8)

    for source, points in benchmark_series:
        dates, prices = zip(*points)
        all_prices.extend(prices)
        ax.plot(dates, prices, color="#ffbd69", linewidth=2.2, marker="s",
                markersize=5, linestyle=(0, (5, 3)), alpha=0.95,
                label=f"HISTORICAL · {source}", zorder=4)

    for source, points in supplemental.items():
        dates, prices = zip(*sorted(points))
        all_prices.extend(prices)
        ax.scatter(dates, prices, marker="D", s=72, color="#d58bff",
                   edgecolors="#f3dcff", linewidths=1.1,
                   label=f"SNAPSHOT · {source}", zorder=6)

    # Header hierarchy and restrained accent details.
    fig.text(0.085, 0.925, "PRICE WATCH  /  MARKET INTELLIGENCE",
             color="#7f9bb9", fontsize=9, fontweight="bold")
    fig.text(0.085, 0.865, model_name, color="#f4f8ff",
             fontsize=21, fontweight="bold")
    fig.text(0.085, 0.825, "8/256 GB     •     PRICE HISTORY",
             color="#9bb1c9", fontsize=10, fontweight="medium")
    latest_live_stamp = max(
        (_record_time(row) for row in history
         if row.get("name") == model_name and row.get("status") == "ok"
         and (row.get("quality_audit") or {}).get("status") in {"passed", "warning"}
         and _comparison_price(row) is not None and _record_time(row) is not None),
        default=None,
    )
    live_age = (datetime.now(IRAN_TZ) - latest_live_stamp) if latest_live_stamp else None
    live_is_fresh = bool(live_age is not None and timedelta(0) <= live_age <= timedelta(hours=2))
    live_badge = ("LIVE  •  QUALIFIED" if live_is_fresh else
                  "LOCAL HISTORY  •  STALE" if daily_prices else "HISTORICAL  •  BENCHMARK ONLY")
    live_color = "#72f0d0" if live_is_fresh else "#ffbd69"
    live_fill = "#123b3a" if live_is_fresh else "#49351f"
    fig.text(0.965, 0.91, live_badge,
             color=live_color, fontsize=9, fontweight="bold", ha="right",
             bbox=dict(boxstyle="round,pad=0.55", fc=live_fill, ec=live_color, lw=0.8))
    fig.add_artist(plt.Line2D([0.085, 0.965], [0.795, 0.795],
                              transform=fig.transFigure, color="#29415b", linewidth=1.0))
    fig.add_artist(plt.Line2D([0.085, 0.22], [0.795, 0.795],
                              transform=fig.transFigure, color="#35d8f2", linewidth=2.8))

    ax.set_ylabel("PRICE  ·  MILLION TOMAN", color="#9bb1c9",
                  fontsize=9, fontweight="bold", labelpad=13)
    ax.set_xlabel("OBSERVATION DATE", color="#9bb1c9",
                  fontsize=9, fontweight="bold", labelpad=15)
    ax.xaxis.set_major_locator(mdates.AutoDateLocator(minticks=3, maxticks=8))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%d %b %y"))
    ax.tick_params(axis="x", colors="#a9bdd2", labelsize=8, length=0, pad=10)
    ax.tick_params(axis="y", colors="#a9bdd2", labelsize=9, length=0, pad=9)
    ax.grid(True, axis="y", color="#30445d", linestyle=(0, (3, 5)), linewidth=0.8, alpha=0.75)
    ax.grid(True, axis="x", color="#25384e", linestyle=":", linewidth=0.6, alpha=0.45)
    for spine in ax.spines.values():
        spine.set_color("#30445d")
        spine.set_linewidth(0.8)
    ax.margins(x=0.055, y=0.22)

    legend = ax.legend(loc="upper left", bbox_to_anchor=(0.0, 1.16),
                       ncol=2, frameon=True, fontsize=8,
                       facecolor="#17283d", edgecolor="#30445d",
                       framealpha=1.0, labelcolor="#d9e7f5",
                       handlelength=2.8, columnspacing=1.6)
    for text_item in legend.get_texts():
        text_item.set_fontweight("medium")

    fig.text(0.085, 0.075,
             "SOURCE-AWARE SERIES  •  MISSING DAYS LEFT EMPTY  •  NO INTERPOLATION",
             color="#7189a4", fontsize=8, fontweight="bold")
    fig.text(0.965, 0.075, "MARKET TRACKER",
             color="#35d8f2", fontsize=8, fontweight="bold", ha="right")

    output = BytesIO()
    fig.savefig(output, format="png", facecolor=fig.get_facecolor(),
                bbox_inches="tight", pad_inches=0.22)
    plt.close(fig)
    output.seek(0)
    return output

def _send_telegram_message(token, chat_id, message):
    telegram_post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={"chat_id": chat_id, "text": message, "parse_mode": "HTML",
              "disable_web_page_preview": True},
        timeout=20,
    )


def _send_telegram_chart(token, chat_id, model_name, chart, caption_lines):
    chart_note = (
        f"📱 <b>{escape(model_name)}</b>\n"
        "📈 نمودار روند قیمت | واحد: میلیون تومان\n"
        "ℹ️ منابع جداگانه‌اند؛ روزهای بدون مشاهده به هم وصل نشده‌اند."
    )
    # Always send the chart first. Model details follow as text messages,
    # so Telegram clients display the image before its corresponding analysis.
    if len(chart_note) > 1024:
        raise RuntimeError(f"Telegram photo caption exceeds 1024 characters for {model_name}.")
    telegram_post(
        f"https://api.telegram.org/bot{token}/sendPhoto",
        data={"chat_id": chat_id, "caption": chart_note, "parse_mode": "HTML"},
        files={"photo": ("price-trend.png", chart, "image/png")},
        timeout=40,
    )

    details = "\n".join(caption_lines)
    if len(details) > 3900:
        chunks = []
        current = []
        current_length = 0
        for line in caption_lines:
            extra = len(line) + (1 if current else 0)
            if current and current_length + extra > 3900:
                chunks.append("\n".join(current))
                current = []
                current_length = 0
            current.append(line)
            current_length += len(line) + (1 if len(current) > 1 else 0)
        if current:
            chunks.append("\n".join(current))
    else:
        chunks = [details]
    for chunk in chunks:
        if chunk:
            _send_telegram_message(token, chat_id, chunk)


def periodic_report_is_due(history, event_name, now):
    """Send one routine digest per hour, independent of GitHub queue delays."""
    if event_name not in {"schedule", "push", "workflow_dispatch"}:
        return False
    # A user-triggered manual run explicitly requests a fresh report, so bypass
    # the routine hourly cooldown for that one run.
    if event_name == "workflow_dispatch":
        return True
    last_sent = next(
        (row.get("periodic_report_sent_at_iran") for row in reversed(history)
         if row.get("periodic_report_sent_at_iran")),
        None,
    )
    if not last_sent:
        return True
    try:
        sent_at = datetime.fromisoformat(str(last_sent).replace("Z", "+00:00"))
        if sent_at.tzinfo is None:
            sent_at = sent_at.replace(tzinfo=now.tzinfo)
        sent_at = sent_at.astimezone(now.tzinfo)
    except (TypeError, ValueError):
        return True
    return now - sent_at >= timedelta(minutes=55)


def main():
    history = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    now = datetime.now(IRAN_TZ)
    names = sorted(WATCHED_MODEL_NAMES)
    report_lines = [
        "📱 گزارش یکپارچه پایش و تحلیل قیمت گوشی",
        f"🕒 زمان گزارش: {_fa_digits(now.strftime('%Y-%m-%d %H:%M'))}",
        "🔴⬆️ افزایش  |  🟢⬇️ کاهش  |  🟡↔️ متناقض  |  ⚪ نامشخص",
        "",
    ]
    model_sections = []
    external_history = load_historical_context()
    news_signal = classify_news_market_pressure(history, now.astimezone(timezone.utc))
    for name in names:
        rows = [row for row in history if row.get("name") == name]
        eligible = [
            row for row in rows
            if row.get("status") == "ok"
            and (row.get("quality_audit") or {}).get("status") in {"passed", "warning"}
        ]
        valid_live_rows = [
            row for row in rows
            if _comparison_price(row) is not None
            and _record_time(row) is not None
            and timedelta(0) <= now - _record_time(row) <= timedelta(hours=2)
        ]
        latest_live = max(valid_live_rows, key=_record_time) if valid_live_rows else None
        offer_rows = [
            row for row in rows
            if isinstance(row.get("best_fresh_offer"), dict)
            and _record_time(row) is not None
            and timedelta(0) <= now - _record_time(row) <= timedelta(hours=2)
            and (row.get("quality_audit") or {}).get("status") in {"passed", "warning"}
        ]
        latest_offer_row = max(offer_rows, key=_record_time) if offer_rows else None
        best_offer = latest_offer_row.get("best_fresh_offer") if latest_offer_row else None
        if best_offer:
            try:
                offer_updated = datetime.fromisoformat(str(best_offer.get("updated_at_utc")).replace("Z", "+00:00"))
                if offer_updated.tzinfo is None:
                    offer_updated = offer_updated.replace(tzinfo=timezone.utc)
                offer_age_now = (now.astimezone(timezone.utc) - offer_updated.astimezone(timezone.utc)).total_seconds() / 3600
                if offer_age_now < -0.1 or offer_age_now > 48:
                    best_offer = None
                else:
                    refreshed_others = []
                    for other in best_offer.get("other_offers", []):
                        try:
                            other_stamp = datetime.fromisoformat(str(other.get("updated_at_utc")).replace("Z", "+00:00"))
                            if other_stamp.tzinfo is None:
                                other_stamp = other_stamp.replace(tzinfo=timezone.utc)
                            other_age = (now.astimezone(timezone.utc) - other_stamp.astimezone(timezone.utc)).total_seconds() / 3600
                            if 0 <= other_age <= 48:
                                refreshed_others.append({**other, "age_hours": round(other_age, 1)})
                        except (TypeError, ValueError):
                            continue
                    best_offer = {
                        **best_offer,
                        "age_hours": round(max(0, offer_age_now), 1),
                        "other_offers": refreshed_others,
                    }
            except (TypeError, ValueError):
                best_offer = None
        advice = evaluate_purchase(eligible) if eligible else {"decision": "insufficient_data"}
        live_price = _comparison_price(latest_live) if latest_live else None
        if live_price is None and advice.get("decision") == "buy_now":
            advice = {
                **advice, "decision": "wait",
                "reason": "آخرین قیمت زنده با کیفیت کافی تأیید نشده است؛ بر مبنای قیمت قدیمی یا منابع متناقض خرید فوری توصیه نمی‌شود.",
            }
        if advice.get("decision") == "insufficient_data" and live_price is not None:
            benchmark_advice = evaluate_external_benchmark_purchase(name, live_price, external_history, now)
            if benchmark_advice.get("benchmark_status") == "usable":
                advice = benchmark_advice
        historical = historical_context_for_model(name, external_history)
        outlook = directional_outlook_for_model(rows, historical, news_signal, now, advice)
        external_price = _external_price_reference(name, external_history)
        if live_price is None and external_price is None:
            raise RuntimeError(f"No verified price source for {name}; refusing to send an incomplete report.")
        live_source_urls = []
        if latest_live:
            comparison = latest_live.get("source_comparison") or {}
            comparison_status = comparison.get("status")
            source_urls = {
                "mobile.ir": latest_live.get("url"),
                "technolife": (latest_live.get("technolife") or {}).get("product_url"),
                "torob": (latest_live.get("torob") or {}).get("product_url"),
                "digikala": (latest_live.get("digikala") or {}).get("product_url"),
            }
            if comparison_status == "agree":
                live_source_urls = [source_urls.get(source) for source in (comparison.get("sources") or {})]
            elif comparison_status == "divergence":
                live_source_urls = list(source_urls.values())
            elif comparison_status == "mobile_ir_only":
                live_source_urls = [source_urls["mobile.ir"]]
            elif comparison_status and comparison_status.endswith("_only"):
                source_name = comparison_status.removesuffix("_only")
                live_source_urls = [source_urls.get(source_name)]
        model_sections.append((name, _format_model_block(
            name, live_price, external_price, outlook, advice, live_source_urls, best_offer,
            latest_live.get("source_comparison") if latest_live else None,
            latest_live.get("provider_market_summaries") if latest_live else None,
        )))

    report_lines.extend([
        "",
        "ℹ️ قیمت تاریخی جایگزین، قیمت لحظه‌ای نیست و با تاریخ و منبع مشخص شده است. جهت‌ها برآورد احتمالی‌اند.",
    ])

    deals = collect_actionable_deals(history, now)
    report_lines.extend(_format_deal_candidates(deals))
    momentum = collect_short_term_momentum(history, now)
    urgent_lines = ["⚠️ هشدار تغییر کوتاه‌مدت قیمت گوشی"]
    for item in momentum:
        arrow = "🔺" if item["change_pct"] > 0 else "🔻"
        urgent_lines.append(
            f"{arrow} {item['name']}: {item['direction']} {abs(item['change_pct']):.2f}٪ "
            f"در {item['sample_count']} نمونه؛ از {item['from_price']:,} به {item['to_price']:,} تومان."
        )
    urgent_lines.extend(_format_deal_candidates(deals))
    event_name = os.getenv("GITHUB_EVENT_NAME", "")
    # Use a persisted send timestamp rather than the run's minute: GitHub can queue schedules late.
    periodic_report_due = periodic_report_is_due(history, event_name, now)
    should_send = periodic_report_due or bool(momentum) or bool(deals)
    if should_send:
        token = os.getenv("TELEGRAM_BOT_TOKEN")
        chat_id = os.getenv("TELEGRAM_CHAT_ID")
        if not token or not chat_id:
            raise RuntimeError("Telegram alert/report requested, but Telegram secrets are unavailable.")
        if periodic_report_due:
            # Exactly four Telegram posts: one photo per model, with all model details in its caption.
            for model_name, model_lines in model_sections:
                chart = build_price_trend_chart(history, model_name, external_history)
                if chart is None:
                    raise RuntimeError(f"No chart data available for {model_name}; refusing to send a text-only post.")
                _send_telegram_chart(token, chat_id, model_name, chart, model_lines)
        else:
            _send_telegram_message(token, chat_id, "\n".join(urgent_lines))
        sent_at = now.isoformat()
        if periodic_report_due and history:
            # This row was added by the current sampling run, so the history merge keeps the marker.
            history[-1]["periodic_report_sent_at_iran"] = sent_at
        for item in momentum:
            item["latest_row"]["momentum_alert_sent_key"] = item["key"]
            item["latest_row"]["momentum_alert_sent_at_iran"] = sent_at
        for candidate in deals:
            for row in reversed(history):
                if row.get("name") == candidate["name"] and row.get("status") == "ok":
                    stamp = _record_time(row)
                    if stamp and 0 <= (now - stamp).total_seconds() <= 15 * 60:
                        row.setdefault("deal_alerts_sent", []).append({
                            "seller": candidate["seller"], "source": candidate["source"],
                            "price": candidate["price"], "sent_at_iran": sent_at,
                        })
                        break
        print(f"Sent {'periodic report' if periodic_report_due else 'actionable alert'}; momentum={len(momentum)}, deals={len(deals)}.")
    else:
        print(f"No actionable alert; periodic report not due. Event: {event_name or 'unknown'}.")

    HISTORY_FILE.write_text(json.dumps(history, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
