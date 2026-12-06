"""Post-sampling quality gates. Detects data inconsistencies; never mutates code."""
from statistics import median
MIN_PRICE, MAX_PRICE, MIN_SELLERS = 10_000_000, 300_000_000, 3

def audit_record(record, previous_records=None):
    previous_records = previous_records or []
    errors, warnings = [], []
    listings = record.get("listings") or []
    sellers = [str(x.get("seller", "")).strip() for x in listings]
    prices = [x.get("price") for x in listings]
    if record.get("status") == "fetch_error": warnings.append("mobile_ir_fetch_failed")
    if listings and any(not seller for seller in sellers): errors.append("listing_missing_seller")
    if any(not isinstance(p, (int,float)) or isinstance(p,bool) or not MIN_PRICE <= p <= MAX_PRICE for p in prices): errors.append("listing_price_out_of_bounds")
    if any(x.get("capacity") != "8/256" for x in listings): errors.append("listing_capacity_not_verified")
    distinct = len(set(sellers))
    if record.get("unique_sellers") != distinct: errors.append("seller_count_mismatch")
    if record.get("market_median") is not None and distinct < MIN_SELLERS: errors.append("market_median_without_minimum_sellers")
    emalls = record.get("emalls") or {}
    elist = emalls.get("listings") or []
    esellers = {str(x.get("seller","")).strip() for x in elist}
    if emalls.get("market_median") is not None and len(esellers) < MIN_SELLERS: errors.append("emalls_median_without_minimum_sellers")
    if any(x.get("capacity") != "8/256" for x in elist): errors.append("emalls_capacity_not_verified")
    comparison = (record.get("source_comparison") or {}).get("status")
    if comparison == "divergence":
        if record.get("consensus_median") is not None or record.get("forecast_price") is not None: errors.append("divergent_sources_used_as_consensus")
        warnings.append("source_divergence")
    if comparison == "agree" and record.get("consensus_median") is None: errors.append("consensus_missing_despite_agreement")
    price = record.get("forecast_price")
    if price is not None and (not isinstance(price,(int,float)) or price <= 0): errors.append("invalid_forecast_input")
    old = [x.get("forecast_price") or x.get("market_median") for x in previous_records if x.get("status") == "ok" and (x.get("forecast_price") or x.get("market_median"))][-12:]
    movement = None
    if price and old:
        baseline = median(old)
        movement = abs(price-baseline)/baseline*100 if baseline else 0
        if movement >= 15: warnings.append("large_price_movement_review")
    status = "rejected" if errors else ("warning" if warnings else "passed")
    return {"status":status,"errors":sorted(set(errors)),"warnings":sorted(set(warnings)),
            "checks":{"mobile_listing_count":len(listings),"mobile_unique_sellers":distinct,
                      "emalls_listing_count":len(elist),"emalls_unique_sellers":len(esellers),
                      "large_movement_pct":round(movement,2) if movement is not None else None},
            "policy":"No automatic code mutation; critical data errors block forecast use."}

def audit_latest_batch(history, expected_names):
    latest = {}
    for row in history:
        name = row.get("name")
        if name in expected_names:
            stamp = row.get("observed_at_utc") or row.get("observed_at")
            prev = latest.get(name,{}).get("observed_at_utc") or latest.get(name,{}).get("observed_at")
            if name not in latest or str(stamp) > str(prev): latest[name] = row
    missing = sorted(set(expected_names)-set(latest))
    failed = {n:(r.get("quality_audit") or {}).get("status","missing_audit") for n,r in latest.items()
              if (r.get("quality_audit") or {}).get("status") not in {"passed","warning"}}
    warning_models = sorted(
        n for n, r in latest.items()
        if (r.get("quality_audit") or {}).get("status") == "warning"
    )
    return {"status":"failed" if missing or failed else "passed","missing_models":missing,
            "failed_models":failed,"warning_models":warning_models,"audited_models":sorted(latest)}
