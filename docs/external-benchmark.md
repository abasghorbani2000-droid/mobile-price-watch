# External historical price benchmarks

The curated external dataset is stored in `data/external_history.json`.

## Interpretation

- The two Tindex series are exact 8GB/256GB Digikala product-listing histories.
- Tindex describes sampling at roughly three-day intervals; missing dates are not zero prices.
- These are single-listing prices, not multi-seller market medians.
- Honor X7d and Redmi Note 17 observations are isolated supplementary snapshots, not continuous series.
- All external observations are excluded from forecast training and market-median aggregation.
- The benchmark report compares the latest quality-checked market quote with the external listing's reported history. It keeps observed-series extrema separate from source-reported extrema.
- Historical Iranian prices are converted to USD using the verified daily free-market USD/Toman series, matched on the same date or an adjacent calendar day.
- The workflow's benchmark report now prints per-model coverage for Iranian market-median observations, single-marketplace Iranian history, and international observations. It also reports paired sample counts by tested lag and chronological holdout results.
- A single-marketplace Iranian series remains exploratory only and is never promoted to a purchase signal, even when its historical correlation passes.

## Run

```bash
python -m unittest discover -s tests -v
python benchmark_report.py
```

The GitHub Actions workflow runs the benchmark report after safely merging the latest market history. The report is printed to the workflow log and does not change the compact Telegram price alert.
