"""Post-sampling quality gates. Detects data inconsistencies; never mutates code."""
import re
from statistics import median
MIN_PRICE, MAX_PRICE, MIN_SELLERS = 10_000_000, 300_000_000, 3

def audit_record(record, previous_records=None):
    previous_records = previous_records or []
    errors, warnings = [], []
    listings = record.get("listings") or []
    sellers = [re.sub(r"\s+", " ", str(x.get("seller", "")).strip().casefold().replace("ي", "ی").replace("ك", "ک")) for x in listings]
    prices = [x.get("price") for x in listings]
    if record.get("status") == "fetch_error": warnings.append("mobile_ir_fetch_failed")
    if listings and any(not seller for seller in sellers): errors.append("listing_missing_seller")
    if any(not isinstance(p, (int,float)) or isinstance(p,bool) or not MIN_PRICE <= p <= MAX_PRICE for p in prices): errors.append("listing_price_out_of_bounds")
    if any(x.get("capacity") != "8/256" for x in listings): errors.append("listing_capacity_not_verified")
    fresh_listings = [x for x in listings if x.get("freshness_status", "fresh") == "fresh"]
    distinct = len({re.sub(r"\s+", " ", str(x.get("seller", "")).strip().casefold().replace("ي", "ی").replace("ك", "ک")) for x in fresh_listings})
    if record.get("unique_sellers") != distinct: errors.append("seller_count_mismatch")
    if record.get("market_median") is not None and distinct < MIN_SELLERS: errors.append("market_median_without_minimum_sellers")
    stale_count = sum(x.get("freshness_status") == "stale" for x in listings)
    unknown_count = sum(x.get("freshness_status") == "unknown" for x in listings)
    if stale_count: warnings.append("stale_mobile_listings_excluded")
    if unknown_count: warnings.append("undated_mobile_listings_excluded")
    emalls = record.get("emalls") or {}
    elist = emalls.get("listings") or []
    efresh = [x for x in elist if x.get("freshness_status", "fresh") == "fresh"]
    esellers = {str(x.get("seller","")).strip() for x in efresh}
    if emalls.get("market_median") is not None and len(esellers) < MIN_SELLERS: errors.append("emalls_median_without_minimum_sellers")
    if any(x.get("capacity") != "8/256" for x in elist): errors.append("emalls_capacity_not_verified")
    if any(x.get("freshness_status") == "unknown" for x in elist):
        warnings.append("undated_emalls_listings_excluded")
    if any(x.get("freshness_status") == "stale" for x in elist):
        warnings.append("stale_emalls_listings_excluded")
    technolife = record.get("technolife") or {}
    xlist = technolife.get("listings") or []
    if any(x.get("capacity") != "8/256" for x in xlist):
        errors.append("technolife_capacity_not_verified")
    if any(not isinstance(x.get("price"), (int, float)) or isinstance(x.get("price"), bool)
           or not MIN_PRICE <= x.get("price") <= MAX_PRICE for x in xlist):
        errors.append("technolife_listing_price_out_of_bounds")
    if any(not x.get("seller") for x in xlist):
        errors.append("technolife_listing_missing_seller")
    digikala = record.get("digikala") or {}
    dlist = digikala.get("listings") or []
    if any(x.get("capacity") != "8/256" for x in dlist):
        errors.append("digikala_capacity_not_verified")
    if any(not isinstance(x.get("price"), (int, float)) or isinstance(x.get("price"), bool)
           or not MIN_PRICE <= x.get("price") <= MAX_PRICE for x in dlist):
        errors.append("digikala_listing_price_out_of_bounds")
    if any(not x.get("seller") for x in dlist):
        errors.append("digikala_listing_missing_seller")
    torob = record.get("torob") or {}
    tlist = torob.get("listings") or []
    if any(x.get("capacity") != "8/256" for x in tlist):
        errors.append("torob_capacity_not_verified")
    if any(not isinstance(x.get("price"), (int, float)) or isinstance(x.get("price"), bool)
           or not MIN_PRICE <= x.get("price") <= MAX_PRICE for x in tlist):
        errors.append("torob_listing_price_out_of_bounds")
    if any(not x.get("seller") for x in tlist):
        errors.append("torob_listing_missing_seller")
    if any(x.get("freshness_status") == "unknown" for x in tlist):
        warnings.append("undated_torob_listings_excluded_from_fresh_minimum")
    if any(x.get("freshness_status") == "stale" for x in tlist):
        warnings.append("stale_torob_listings_excluded_from_fresh_minimum")
    provider_summaries = record.get("provider_market_summaries") or {}
    for source, summary in provider_summaries.items():
        if not isinstance(summary, dict):
            errors.append(f"invalid_provider_summary:{source}")
            continue
        source_median = summary.get("market_median")
        source_sellers = summary.get("unique_sellers", 0)
        if source_median is not None:
            if not isinstance(source_median, (int, float)) or isinstance(source_median, bool) or not MIN_PRICE <= source_median <= MAX_PRICE:
                errors.append(f"provider_median_out_of_bounds:{source}")
            if not isinstance(source_sellers, int) or source_sellers < MIN_SELLERS:
                errors.append(f"provider_median_without_minimum_sellers:{source}")
    comparison = (record.get("source_comparison") or {}).get("status")
    if comparison == "agree":
        sources = (record.get("source_comparison") or {}).get("sources") or {}
        if len(sources) < 2:
            errors.append("consensus_without_two_independent_sources")
        else:
            values = [value for value in sources.values() if isinstance(value, (int, float)) and not isinstance(value, bool)]
            if len(values) != len(sources):
                errors.append("invalid_source_comparison_values")
            elif int(median(values)) != record.get("consensus_median"):
                errors.append("consensus_value_does_not_match_source_medians")
            elif median(values) and (max(values) - min(values)) / median(values) * 100 > 8:
                errors.append("consensus_sources_exceed_agreement_tolerance")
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
            "checks":{"mobile_listing_count":len(listings),"mobile_fresh_listing_count":len(fresh_listings),
                      "mobile_unique_sellers":distinct,"emalls_listing_count":len(elist),
                      "emalls_fresh_listing_count":len(efresh),"emalls_unique_sellers":len(esellers),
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
