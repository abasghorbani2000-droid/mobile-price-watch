# Unusually low seller offers

The purchase advisor includes a separate Telegram section for offers that deserve manual checking.

## Detection rules

- Only exact 8GB RAM / 256GB storage listings are considered.
- Offers are grouped by seller within the same source; repeated offers from one seller are reduced to the lowest active listed price.
- Each candidate must be at least 5% below the median price of at least three other independent sellers on that same source.
- Mobile.ir and Emalls are compared independently; their seller lists are not mixed.
- Listings marked used, second-hand, stock/used, or unregistered are excluded when those terms appear in the evidence text.
- The alert includes product, seller, price, peer median, discount percentage, and source product page.
- The same seller/source/price candidate is suppressed for 24 hours after a successful Telegram report.

## Important limitations

A candidate is an unusually low displayed offer, not a confirmed flash sale. A price-comparison site may have stale data or a listing that changes at checkout. Before paying, confirm directly with the seller: stock, final price, sealed/new condition, registration, warranty, and delivery terms.

The current automated candidate scan uses the seller listings collected from Mobile.ir and Emalls. Other sites are included only after a product-specific listing and its price can be verified reliably; historical or stale snapshots are not treated as live deals.


## Model identity protection

The watchlist treats Redmi 15 4G and Redmi Note 15 4G as separate products. Emalls search results and the product page H1 must both match the required model terms; Redmi 15 excludes titles containing `Note`. Do not compare prices or train forecasts across these two models.
