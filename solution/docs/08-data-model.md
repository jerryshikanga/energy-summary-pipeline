# Data Model

The tables for the prototype, and what changes in production. The prototype and production use the same core tables and keys. The prototype reloads a complete set of CSVs on each run; production loads incremental deliveries and adds tables for that, for history and for scale, plus indexes and partitioning.

Conventions in both:

- Money and prices are `numeric`, never floating point (A11).
- Time is stored as `timestamptz` in UTC. The original local timestamp is kept only for tracing.
- A month is stored as a `date` holding the first day of the local month, e.g. `2026-08-01`.
- Effective-dated rows use `[from, to)`: inclusive start, exclusive end, `NULL` end means open (A7).

## Prototype tables

```text
homes ─────────┐
subscriptions ─┼──► (job) ──► hourly_readings ──► monthly_summaries ◄── API
spot_prices ───┘                    │
                              rejected_rows      job_runs
```

### `homes`

One row per home and validity period. Needed by the job for price area and timezone, and by the API to tell an unknown home (`404`) from a home with no data (`none_available`).

| Column | Type | Notes |
|---|---|---|
| `home_id` | `text` | |
| `country` | `text` | `SE` or `NO`; check constraint |
| `price_area` | `text` | `SE3`, `SE4`, `NO1`, `NO5` |
| `timezone` | `text` | Derived: `Europe/Stockholm` or `Europe/Oslo` (A3) |
| `valid_from` | `date` | Inclusive |
| `valid_to` | `date` | Exclusive; `NULL` = current |

Primary key: `(home_id, valid_from)`.

### `subscriptions`

| Column | Type | Notes |
|---|---|---|
| `subscription_id` | `text` | Primary key |
| `home_id` | `text` | |
| `tariff_type` | `text` | `dynamic` or `fixed` |
| `monthly_fee` | `numeric` | Full-month fee |
| `fixed_price_original` | `numeric` | As delivered |
| `fixed_price_per_kwh` | `numeric` | Converted to SEK/kWh or NOK/kWh (A6); `NULL` for dynamic |
| `currency` | `text` | Must match the home's country |
| `started_at` | `date` | Inclusive |
| `ended_at` | `date` | Exclusive; `NULL` = active |

Check: `fixed_price_per_kwh` is set if and only if `tariff_type = 'fixed'`.

### `spot_prices`

| Column | Type | Notes |
|---|---|---|
| `price_area` | `text` | |
| `hour_utc` | `timestamptz` | |
| `price_original` | `numeric` | As delivered |
| `unit_original` | `text` | As delivered; may be empty |
| `unit_inferred` | `boolean` | `true` when the unit was blank and filled in (A5) |
| `price_per_kwh` | `numeric` | SEK/kWh or NOK/kWh |
| `currency` | `text` | |

Primary key: `(price_area, hour_utc)`.

### `hourly_readings`

One row per home and UTC hour: the winning version from the current set of CSVs. Hours with an equal-time conflict have no row; the conflicting versions go to `rejected_rows`.

| Column | Type | Notes |
|---|---|---|
| `home_id` | `text` | |
| `hour_utc` | `timestamptz` | Start of the hour |
| `measured_at_local` | `timestamp` | As delivered, for tracing |
| `kwh` | `numeric` | After unit conversion |
| `kwh_original` | `numeric` | As delivered |
| `source` | `text` | `pulse`, `hanport_v2` |
| `ingested_at_utc` | `timestamptz` | When the kept version arrived. The latest one wins (A2). |
| `quality_flags` | `text[]` | E.g. `unit_converted`, `dst_resolved_by_order`, `corrected` |

Primary key: `(home_id, hour_utc)`. This key is what enforces "one reading per hour" after latest-version-wins.

### `monthly_summaries`

One row per home and local month. The API reads only this table and `homes`.

| Column | Type | Notes |
|---|---|---|
| `home_id` | `text` | |
| `month` | `date` | First day of the local month |
| `timezone` | `text` | |
| `currency` | `text` | |
| `tariff_type` | `text` | `dynamic`, `fixed`, `mixed` or `none` |
| `consumption_kwh` | `numeric` | All hours with a usable reading (A8); `NULL` when unknown |
| `energy_cost` | `numeric(14,2)` | Subscribed hours only |
| `monthly_fee` | `numeric(10,2)` | Prorated fee actually charged (A1) |
| `total_cost` | `numeric(14,2)` | |
| `average_spot_price` | `numeric(12,6)` | Per kWh, unweighted |
| `expected_hours` | `smallint` | 743, 744, 745, 720… |
| `hours_with_consumption` | `smallint` | |
| `hours_with_price` | `smallint` | |
| `unsubscribed_hours` | `smallint` | |
| `completeness_status` | `text` | `complete`, `partial`, `none_available` |
| `status` | `text` | `provisional`, `final` or `restated` |
| `calculated_at` | `timestamptz` | |
| `job_run_id` | `bigint` | Which run produced it |

Primary key: `(home_id, month)`. This is the API's only lookup, so no other index is needed.

### `rejected_rows`

| Column | Type | Notes |
|---|---|---|
| `id` | `bigserial` | Primary key |
| `job_run_id` | `bigint` | |
| `source_file` | `text` | E.g. `meter_readings.csv` |
| `line_number` | `integer` | Line in the file |
| `reason` | `text` | E.g. `kwh_out_of_range`, `unknown_home`, `nonexistent_local_time`, `same_timestamp_conflict` |
| `raw_row` | `jsonb` | The row as delivered |

### `job_runs`

| Column | Type | Notes |
|---|---|---|
| `job_run_id` | `bigserial` | Primary key |
| `started_at`, `finished_at` | `timestamptz` | |
| `status` | `text` | `running`, `succeeded`, `failed` |
| `rows_read`, `rows_rejected` | `integer` | |

### How the prototype writes

Each set of CSVs is treated as a **complete snapshot** of everything known. A new set **replaces** the previous one; corrections arrive inside it as reading versions with a later `ingested_at_utc`. Incremental deliveries are a production concern.

Before writing anything, the job checks that all four files are present and non-empty. If any is missing or empty, the run fails and the stored data is left unchanged, so a truncated set can't wipe out data.

The data writes for a run are **one transaction**: if it fails, the previous data stays visible. Job-run bookkeeping may use a separate transaction so a failure can still be recorded.

| Table | Write |
|---|---|
| `homes`, `subscriptions`, `spot_prices` | Replaced: delete all rows, then insert the normalised rows from the set |
| `hourly_readings` | Replaced: Python groups versions by `(home_id, hour_utc)` and keeps the latest `ingested_at_utc` (A2). Equal-time conflicting values have no winner: they go to `rejected_rows` and the hour is left out. |
| `monthly_summaries` | Recalculate every relevant home-month, then upsert only when response values or status differ. `calculated_at` and `job_run_id` are excluded from the comparison, so an unchanged summary keeps both. Summaries for home-months the set no longer produces are deleted. |
| `rejected_rows` | Appended, tagged with `job_run_id` |
| `job_runs` | One row inserted per run |

The input tables are replaced, but summaries are not. The stored summaries are what the new ones are compared against: a change to a `final` summary becomes `restated`. No history table is needed for that.

Properties:

- **Idempotent business data:** rerunning the same set without crossing the finality cut-off rewrites no summaries. The input tables are reloaded with identical content. `job_runs` and rejected-row audit records may still grow.
- **Removed rows disappear:** a reading, price or home missing from the new set is gone after the run, and the affected summaries are recalculated.
- **Every run is a rebuild:** a calculation rule change takes effect on the next run, so no separate `--rebuild` is needed.

## Production changes

### Extra tables

| Table | Purpose |
|---|---|
| `ingest_batches` | One row per delivered file: source, object storage path, checksum (unique), row count, arrival time. A file already loaded is skipped. |
| `staging_meter_readings`, `staging_spot_prices`, … | Raw rows bulk-loaded with `COPY`, tagged with `batch_id`. **Unlogged**, no indexes; emptied after each batch is processed. |
| `quarantine` | Replaces `rejected_rows`; kept over time and linked to `batch_id`. |
| `months_to_recompute` | `(home_id, month)` primary key, plus `reason` and `marked_at`. Marking is `INSERT … ON CONFLICT DO NOTHING`, so it is idempotent. |
| `pending_readings` | Unpaired readings for the repeated clock-change hour, kept across deliveries until the presumed partner arrives. Primary key `(home_id, measured_at_local, ingested_at_utc)`. |
| `monthly_summary_history` | Previous versions of each summary: same columns plus `summary_version` and `superseded_at`. Primary key `(home_id, month, summary_version)`. Shows what a customer saw before a restatement. |

`monthly_summaries` also gets `summary_version`.

`hourly_readings` also gets `batch_id`: the delivery the kept version came from, for audits.

### Indexes and constraints

| Table | Index or constraint | Why |
|---|---|---|
| `hourly_readings` | Primary key `(home_id, hour_utc)` **only** | Supports latest-version upserts and reading one home's month. Every extra index slows down 24M writes a day. |
| `spot_prices` | Primary key `(price_area, hour_utc)` | The join used for every dynamic hour |
| `homes` | `EXCLUDE USING gist (home_id WITH =, daterange(valid_from, valid_to) WITH &&)` | The database rejects overlapping periods for one home. Needs `btree_gist`. Also serves lookups by `home_id`. |
| `subscriptions` | Same exclusion constraint on `daterange(started_at, ended_at)`, plus index on `home_id` | Rejects overlapping subscriptions |
| `monthly_summaries` | Primary key `(home_id, month)` | The API lookup; also covers the range endpoint (`home_id`, `month` between) |
| `monthly_summaries` | Partial index on `(month) WHERE status = 'provisional'` | The daily finalisation step finds months to finalise without scanning everything |
| `months_to_recompute` | Primary key `(home_id, month)` | De-duplicates marks |
| `quarantine` | Index on `(batch_id)` and `(reason, created_at)` | Investigations and rejection-rate alerts |
| `ingest_batches` | Unique index on `checksum` | Skips repeated deliveries |
| All | Foreign keys from readings, subscriptions and summaries to the home | Integrity; checked on the small tables, but **not** on `hourly_readings`, where validation happens in staging instead to keep writes fast |

### Partitioning and storage

| Table | Production setup |
|---|---|
| `hourly_readings` | **TimescaleDB hypertable** on `hour_utc`, one chunk per month. Compression on chunks of final months, `segmentby = home_id`, `orderby = hour_utc`, so one home's month stays fast to read. Retention policy drops or archives old chunks (period is an open question). |
| `spot_prices` | Hypertable on `hour_utc`, monthly chunks. Small (about 744 rows per area per month), but kept on the same tooling as readings. |
| `monthly_summaries` | About 1M rows per month, 12M per year: a plain table is fine for years. Range-partition by `month` later if needed. |
| `monthly_summary_history` | Range-partitioned by `month`, so old history can be archived. |

### Other improvements

- **Incremental deliveries instead of complete sets.** Rows from a new delivery are upserted from staging with `WHERE excluded.ingested_at_utc > hourly_readings.ingested_at_utc`, so the same rule (A2) applies across stored and incoming versions. Postgres rejects an upsert that touches the same row twice, so versions within a delivery are de-duplicated first. An equal-time conflict marks the stored hour unresolved until a later valid version arrives. Only summaries in `months_to_recompute` are recalculated, not every home-month.
- **Deletions handled explicitly.** Deliveries stay append-only. Removing data (for example a withdrawn home) needs a separate, audited process. Rebuilds run month by month from the raw files.
- **Serving separated from processing.** The API reads `monthly_summaries` and `homes` from a read replica, so heavy job queries can't slow it down.
- **Connection pooling** (e.g. PgBouncer) between API instances and Postgres.
- **Autovacuum tuned** on `monthly_summaries` and `months_to_recompute`, which are updated often.
- **Separate database roles:** the job can write; the API can only read.

### Suggested improvement (not agreed, not used in calculations)

`ingested_at_utc` records when **we** received a row, not which version the source considers newer. If a delivery is retried or delayed, an old value could arrive after its correction and win under A2.

A possible fix is a `source_version` column on `hourly_readings`: a version number or update time supplied by the meter source. It would decide which version wins, with `ingested_at_utc` breaking ties. This needs the meter source to supply the field (open question 9), so it is **not** part of the current design or calculations.
