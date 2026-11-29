# Processing Pipeline

How the source data becomes clean hourly readings, and how those become monthly summaries. This covers the periodic job described in [02-architecture.md](./02-architecture.md), using the rules in [04-assumptions-and-rules.md](./04-assumptions-and-rules.md).

## Overview

```text
Source deliveries
   │
   ▼
1. Land raw files ─────────── object storage, unchanged
   │
   ▼
2. Load and validate ──────── staging tables; bad rows quarantined
   │
   ├──► 3. Reference data ─── homes, subscriptions, prices (normalised)
   │
   ▼
4. Clean hourly readings ──── UTC, kWh, deduplicated, latest version wins
   │
   ▼  (affected home-months marked for recompute)
5. Monthly summaries ──────── costs, fee, completeness
   │
   ▼
6. Publish ────────────────── API reads the new version
```

Each stage only reads the output of the previous stage, so any stage can be rerun on its own.

## 1. Land raw files

- Every delivery is stored **unchanged** in object storage, under its source and arrival date, e.g. `raw/meter_readings/2026-09-23/<batch_id>.csv`.
- A `batch` record stores the batch id, file name, checksum, row count and arrival time.
- A file whose checksum has already been loaded is skipped. Delivering the same file twice therefore does nothing.

Raw files are never edited. If a cleaning rule changes or a bug is found, history is rebuilt by replaying them.

## 2. Load and validate

Raw rows are bulk-loaded (`COPY`) into staging tables, each row tagged with its `batch_id`.

Row-level checks:

| Check | On failure |
|---|---|
| Required fields present, types parse | Quarantine the row |
| `home_id` is known | Quarantine the row and alert |
| `kwh` is not negative | Quarantine the row |
| Local timestamp exists (not in the skipped spring hour) | Quarantine the row |

Quarantined rows are stored with a reason. They don't stop the batch: one bad row should not hold back a million good ones. Alerts fire when the share of rejected rows in a batch exceeds a threshold.

## 3. Reference data

### Homes

Stored as effective-dated rows: `home_id, country, price_area, timezone, valid_from, valid_to`.

- `timezone` is derived from `country`: SE → `Europe/Stockholm`, NO → `Europe/Oslo` (A3).
- Periods are `[valid_from, valid_to)` (A7). Overlapping periods for the same home are rejected.
- A home may change price area but not country (A14). A change of country is rejected and flagged.

### Subscriptions

Stored as effective-dated rows: `subscription_id, home_id, tariff_type, monthly_fee, fixed_price, currency, started_at, ended_at`.

- Periods are `[started_at, ended_at)` (A7). Overlapping subscriptions for the same home are rejected.
- `fixed_price` is converted to price per kWh in the main currency unit (A6): SEK öre/kWh ÷ 100, NOK NOK/MWh ÷ 1,000.
- `currency` must match the home's country.

### Spot prices

Stored as `price_area, hour_utc, price_per_kwh, currency`, with one row per area and hour.

- Blank units are filled in from the area's country (A5): SE `ore/kWh`, NO `NOK/MWh`.
- All prices are converted to **SEK/kWh or NOK/kWh**: öre/kWh ÷ 100, NOK/MWh ÷ 1,000.
- A price far outside the area's normal range is flagged, since it may be in the wrong unit.
- Reference rows with the same key use the last processed value. The price CSV has no ingestion timestamp, so an older file processed later can overwrite a newer price. The prototype avoids this by replacing all reference data with each complete set of CSVs.

All money and price values are stored as exact decimals (`numeric`), not floating point.

## 4. Clean hourly readings

Output table (TimescaleDB hypertable, monthly partitions):

| Column | Meaning |
|---|---|
| `home_id`, `hour_utc` | Primary key |
| `kwh` | Consumption in kWh |
| `source` | `pulse`, `hanport_v2`, … |
| `ingested_at_utc` | When this version arrived |
| `batch_id` | Which delivery it came from |
| `quality_flags` | E.g. `unit_converted`, `dst_resolved_by_order` |

Steps, in this order:

1. **Validate and convert units.** Reject malformed or negative consumption, and divide `hanport_v2` values by 1,000 (A4). The prototype has no upper consumption limit, so an incorrectly scaled positive reading can still pass.
2. **Convert local time to UTC** using the home's timezone. For the repeated hour on the autumn clock change, order the presumed original readings by ingestion time (see the clock-change rule). A lone ambiguous reading is buffered across deliveries until its presumed partner arrives. The prototype treats each set of CSVs as complete, so both readings are always present; a lone one is rejected and flagged.
3. **Apply the latest version.** A reading with a later `ingested_at_utc` replaces the stored version (A2), including an identical replay: its later ingestion time is retained, although consumption doesn't change. An older version cannot overwrite it. A possible improvement, using a source-supplied version instead, is described in [08-data-model.md](./08-data-model.md#suggested-improvement-not-agreed-not-used-in-calculations); it is not part of the current design.
4. **Quarantine conflicts.** Different values for the same home and UTC hour with the same ingestion time have no winner. Mark the hour unresolved and exclude it from summaries until a later valid version resolves it.
5. **Mark affected months.** An insert, changed value or changed resolution state adds `(home_id, local month)` to `months_to_recompute`. A replay that only advances ingestion time does not change the summary.

Superseded versions are not kept in this table; they remain in the raw files and staging history for audits.

Missing hours are **not** filled in (A9). The gaps show up in the completeness counts.

## 5. Monthly summaries

### Which months are recomputed

The job processes only the home-months in `months_to_recompute`. They are added when:

| Change | Months marked |
|---|---|
| A reading is added or corrected | That home and local month |
| A spot price is added or corrected | Every home in that price area for that month |
| A home or subscription record changes | That home, for every month the change covers |
| A new month starts | Every active home, for the new month |

This keeps a daily run small. A full rebuild remains possible by marking every month.

### Calculation per home and local month

The job builds one row for every local hour in the month: 744 for August, 720 for September, 745 for October. It joins each hour to:

- the clean reading for that hour, if any;
- the home record valid at that hour, which gives the price area (A13);
- the subscription valid at that hour, if any;
- the spot price for that area and hour.

Then it calculates:

| Field | Calculation |
|---|---|
| `consumption_kwh` | Sum of kWh over all hours with a reading, subscribed or not (A8) |
| `energy_cost` | Sum over subscribed hours with a reading: kWh × spot price (dynamic) or kWh × fixed price (fixed) |
| `monthly_fee` | Prorated by subscribed local days (A1); summed if there is more than one subscription |
| `total_cost` | `energy_cost + monthly_fee` |
| `average_spot_price` | Unweighted mean of the hourly spot prices for the home's area(s) over the month; changes if open question 4 is answered differently |
| `expected_hours` | Hours in the local month |
| `hours_with_consumption` | Hours with a clean reading |
| `hours_with_price` | Subscribed dynamic hours with a reading that also have a spot price; fixed-price hours always count |
| `unsubscribed_hours` | Hours with no subscription |
| `currency` | From the home's country |
| `tariff_type` | From the subscription; `mixed` if it changed during the month |

Final monetary amounts are rounded half up to 2 decimals only at this point (A11). The total is calculated from the unrounded energy cost and fee, so it can differ by one cent from the sum of their displayed values.

### Completeness

| Status | When |
|---|---|
| `none_available` | No usable readings for the month; unknown amounts are `null` |
| `complete` | A reading for every expected hour and a price for every hour that needs one |
| `partial` | Anything in between |

Hours without a subscription don't make a month partial: no price is needed for them.

### Examples from this dataset

| Home | Month | Result |
|---|---|---|
| `home_002` | Sep | Consumption over all 720 hours; energy cost and 17.70 SEK fee for Sep 1–9 only; 504 unsubscribed hours |
| `home_003` | Aug | `partial`: 734 of 744 hours |
| `home_005` | Sep | Corrected values used for Sep 3–11; `complete` |
| `home_006` | Sep | SE3 prices before Sep 15, SE4 prices from Sep 15 |
| `home_009` | Aug | `partial`: 720 of 744 hours (Aug 14 missing) |
| `home_017` | Sep–Oct | 360 `hanport_v2` readings (264 in Sep, 96 in Oct) divided by 1,000 |

## 6. Publish

Summaries are written to `monthly_summaries`, keyed on `(home_id, month)`:

- Each recomputed run writes new rows with a new `summary_version` and `calculated_at`, then switches them in within one transaction. The API never sees a half-updated month.
- If a recomputed row is unchanged, it is not rewritten.
- The previous version of a changed row is copied to `monthly_summary_history`, so it's possible to show what a customer saw earlier.

### Status of a month

| Status | Meaning | API `is_final` |
|---|---|---|
| `provisional` | Before the cut-off (the prototype defaults to 30 local calendar days after month end, A12) | `false` |
| `final` | After the cut-off, no changes since | `true` |
| `restated` | Changed after it became final | `true` |

A finalisation step runs each day. It marks months that have passed the cut-off as `final` and compresses their hourly partition.

A correction to a `final` month is still applied. The month becomes `restated`, and an alert is raised, because a customer may already have been billed.

## Scheduling

| Job | When | What |
|---|---|---|
| Ingest readings | Every hour, or as each delivery arrives | Stages 1, 2 and 4 |
| Ingest prices | When day-ahead prices are published, plus corrections | Stages 1–3 |
| Ingest homes and subscriptions | On change, or daily | Stages 1–3 |
| Recompute summaries | Daily, after ingestion | Stages 5 and 6 for marked months |
| Finalise | Daily | Mark months final, compress partitions |

A workflow tool such as Airflow or Dagster runs the jobs and retries failed steps. Because every step is idempotent, a retry or rerun gives the same result.

## Monitoring

| Check | Alert when |
|---|---|
| Delivery arrived | No reading batch within the expected window |
| Rejected rows | Share of quarantined rows in a batch exceeds a threshold |
| Price coverage | An area is missing prices for an hour before the summaries run |
| Completeness | Share of `partial` home-months rises above normal |
| Unit anomalies | Readings or prices outside their plausible range |
| Restatements | A `final` month changes |
| Freshness | Summaries for the current month are older than a day |

## How each data defect is handled

| # | Defect | Handling | Fixed or accepted |
|---|---|---|---|
| 1 | Duplicate readings (Sep 12) | Counted once; the latest ingestion time is retained in step 4.3 | Fixed |
| 2 | Late corrections (`home_005`, `home_011`) | Latest version wins in step 4.3; month recomputed | Fixed, under A2 |
| 3 | Missing readings (`home_003`, `home_009`) | Not filled in; month marked `partial` with hour counts | Accepted and reported |
| 4 | Clock change (Oct 25) | UTC conversion before deduplication | Fixed; ambiguous corrections flagged |
| 5 | `hanport_v2` in Wh (`home_017`) | Divided by 1,000; range check | Fixed, under A4 |
| 6 | Missing price units | Inferred from area; converted to per kWh | Fixed, under A5 |
| 7 | Price area change (`home_006`) | Area chosen per hour | Fixed |
| 8 | Subscription gaps (`home_002`) | Unsubscribed hours counted but not charged; fee prorated | Accepted and reported |

## At 1 million homes

- **Loading:** bulk `COPY` into staging, then set-based SQL into the hourly table. About 280 rows per second on average is well within Postgres limits.
- **Recomputing:** only marked home-months are processed, so a normal day touches the current month plus a few corrected ones. The month's work is split into batches by `home_id` and run in parallel.
- **Partitions:** recomputing a month reads its own partition plus 1–2 hours of the neighbouring one. Final months are compressed.
- **Serving:** the API reads `monthly_summaries` only, through a read replica if load grows.
- **Rebuilds:** a full replay from raw files is possible but rare; it runs month by month so that the API keeps serving the current published versions.
