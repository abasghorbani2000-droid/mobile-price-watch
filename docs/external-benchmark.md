# External historical price benchmarks

The curated external dataset is stored in `data/external_history.json`.

## Interpretation

- The two Tindex series are exact 8GB/256GB Digikala product-listing histories.
- Tindex describes sampling at roughly three-day intervals; missing dates are not zero prices.
- These are single-listing prices, not multi-seller market medians.
- Honor X7d and Redmi Note 17 observations are isolated supplementary snapshots, not continuous series.
- All external observations are excluded from forecast training and market-median aggregation.
- The benchmark report compares the latest quality-checked market quote with the external listing's reported history. It keeps observed-series extrema separate from source-reported extrema.
- Historical exchange-rate adjustment is intentionally omitted until a verified date-aligned FX series is available.

## Run

```bash
python -m unittest discover -s tests -v
python benchmark_report.py
```

The GitHub Actions workflow runs the benchmark report after safely merging the latest market history. The report is printed to the workflow log and does not change the compact Telegram price alert.
