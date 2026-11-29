# Architecture

## Components

1. **API**: serves monthly summaries.
2. **Data store**: holds the prepared summaries and the detailed data they come from.
3. **Periodic job**: reads the source data, cleans it and builds or updates the summaries.

```text
Source data → processing / aggregation → stored monthly summaries → API
```

The API reads prepared summaries. It doesn't read CSVs or calculate bills on each request. The job is described in [06-processing-pipeline.md](./06-processing-pipeline.md).

## Why a data store instead of reading CSVs with pandas

pandas can aggregate too, so aggregation isn't the main reason. A store gives:

- persistence between runs
- predictable API response times
- safe concurrent access
- controlled updates when data is corrected

## Job requirements

- **Idempotent**: rerunning it gives the same result and doesn't create duplicates.
- **Recomputes past months**: late corrections can change months that were already summarised.
- **Records completeness**: a missing summary and a summary built from incomplete data are different things.

## Two layers of data

| Layer | Grain comes from | Grain | Purpose |
|---|---|---|---|
| **Detailed** (clean hourly data) | The source data | Home × UTC hour | Corrections, hourly pricing, investigations, future views |
| **Serving** (monthly summaries) | What the API needs | Home × local calendar month | Fast API reads |

The design starts from what the API needs, then checks it against what the source data can provide. The detailed layer keeps the finest grain available because:

1. Late corrections change individual hours, and a month total can only be fixed by recomputing it from those hours.
2. Dynamic cost is the sum of each hour's kWh × that hour's price. Total kWh × average price is wrong.
3. Daily or hourly views can be added later without reloading the raw files.

## Data storage

This section describes the production design. The prototype uses a simplified version; see [07-prototype-plan.md](./07-prototype-plan.md).

### Volumes at production scale

At about 1 million readings per hour:

| Measure | Volume |
|---|---|
| Hourly readings per day | About 24 million |
| Hourly readings per month | About 720 million |
| Monthly summaries per month | About 1 million (one per home) |
| Write rate | About 280 rows per second |

The write rate is modest for Postgres. The challenge is storage growth and recomputing a month, which means scanning hundreds of millions of rows.

### Decision

| Data | Store | Reason |
|---|---|---|
| **Raw source files** | Object storage, e.g. S3 | Original deliveries are kept unchanged, so history can be replayed when a cleaning rule changes or a bug is found. |
| **Clean hourly data** | **Postgres with TimescaleDB**, partitioned by month | Large, time-ordered data that is written in bulk and scanned by month. |
| **Monthly summaries** | **Postgres** | Small table read by many API requests by `home_id` and month. |
| **Reference data** (homes, subscriptions, prices) | **Postgres** | Small, effective-dated tables joined during processing. |

Everything stays on Postgres. ClickHouse was considered for the hourly data but not chosen: TimescaleDB handles the expected volumes, avoids running a second database technology, and keeps SQL and tooling the same across layers.

### Hourly data: monthly partitions

The hourly table is a TimescaleDB hypertable on `measured_at_utc`, with **one chunk (partition) per month**.

- **Corrections touch only the affected months.** A late correction for September rewrites rows in the September partition and leaves the others alone.
- **Recomputing a month scans only its partition.** A local month starts 1–2 hours before the UTC month boundary, so it also reads the edge of the neighbouring partition.
- **Compression after the finality cut-off.** Partitions are compressed once a month is final (A12), when corrections become rare. Corrections can still be written to compressed partitions, just more slowly.
- **Retention.** Old partitions can be dropped or moved to cheaper storage as whole units. How long to keep them is an open question.

Monthly summaries are computed by the processing job, not by TimescaleDB continuous aggregates. They depend on business rules (subscription periods, proration, price-area changes, completeness) that are clearer and easier to test in the job.

### Keeping the API fast

The processing job scans large amounts of data; the API makes many small lookups. To stop the job slowing the API down:

- The monthly summary table has a primary key on `(home_id, month)`.
- The job writes all summaries for a month, then makes them visible together, so the API never sees a half-updated month.
- As load grows, the API reads from a **read replica** or a separate Postgres instance that holds only the serving data.

### Keeping later changes cheap

Only the processing job reads the hourly data. The API depends only on the monthly summary table, so the hourly store can change later without changing the API.

Move away from this setup only when a measured limit is reached, for example:

- recomputing a month takes longer than the time available for it, or
- storage costs exceed the agreed budget.
