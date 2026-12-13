# Looker Studio report on the certified marts

The dashboard reads only the four marts in `ccl_certified_metrics`. They are written
nightly by `scripts/export_certified_metrics.py` from MetricFlow saved queries
(`dbt/models/semantic/saved_queries.yml`), so the dashboard shows the same numbers as the
agent. `scripts/parity.py` checks that.

Groups under 10 customers are already suppressed in the marts: the value is NULL and the
metric name is listed in `suppressed_metrics`. The report never touches gold or any table
with a `customer_key`, which is why it is safe to share by link.

## Marts

| Mart | Grain | Metrics |
| --- | --- | --- |
| `kpis_by_month` | `metric_time__month` | all 12 certified metrics, plus `ordering_customers` and `retention_cohort_size_m1/m3/m6` (the companion counts) |
| `kpis_by_country` | month × `customer__country` | active, new and returning customers; purchase frequency; historical CLV (SEK); reachable and ordering customers |
| `kpis_by_traffic_source` | month × `customer__traffic_source` | the same as by country, plus month-1 retention and its cohort size |
| `kpis_by_rfm_segment` | `customer__rfm_segment` (current snapshot) | ordering customers, repeat purchase rate, historical CLV (SEK), at-risk and reachable customers |

Every row also has `metric_version` (the git SHA of the definitions) and `exported_at`.

## Build it (about 20 minutes)

1. **Data sources.** At [lookerstudio.google.com](https://lookerstudio.google.com), go to
   **Create → Data source → BigQuery**. Choose project `ccl-surendrathota-01`, dataset
   `ccl_certified_metrics`, and add one data source per mart.
   - **Credentials:** owner's credentials. Viewers then see the marts through you, and
     only the marts.
   - **Field types:** set rate metrics (`repeat_purchase_rate`, `retention_rate_*`) to
     *Percent*, and `historical_clv_sek` to *Currency (SEK)*.
   - **Aggregation:** set every metric to *None*, or use *Average* only where one row maps
     to one cell. The marts are already aggregated, and summing distinct-customer counts
     across months or countries double-counts.
2. **Page 1, Overview** (`kpis_by_month`):
   - Scorecards for the latest month: active customers, new customers, repeat purchase
     rate and reachable customers.
   - A time series of active, new and returning customers by `metric_time__month`.
   - A time series of month-1, month-3 and month-6 retention by cohort month.
3. **Page 2, Markets** (`kpis_by_country`): a geo chart or table of active customers and
   historical CLV by country, with a month filter control.
4. **Page 3, Channels** (`kpis_by_traffic_source`): a bar chart of new customers and month-1
   retention by `customer__traffic_source`.
5. **Page 4, Segments** (`kpis_by_rfm_segment`): a table of ordering, at-risk and reachable
   customers and CLV by segment.
6. **On every page:**
   - **Suppressed cells.** In each chart's *Style → Missing data*, choose *Line breaks* or
     show them as `–`, never *Show as zero*. Add a note: "– = fewer than 10 customers
     (suppressed)". A table can show the `suppressed_metrics` column.
   - **Freshness footer.** Add a scorecard with `MAX(exported_at)` and a text field with
     `metric_version`, so anyone can see which definitions and which night the numbers
     come from.
7. **Share.** Use **Share → Manage access → Anyone with the link → Viewer**. Then put the
   link in the README, under *Links*.

## Caveats to show in the report

- "New customers" means first purchase, not signup.
- Historical CLV is net revenue in SEK (fixed planning rate in seed `fx_rates`), not
  margin.
- Snapshot metrics (`at_risk_customers`, `reachable_customers`, the RFM page) are as of the
  last nightly run (on demand).
- The marts expire if the nightly job is not run for 60 days (BigQuery sandbox).
