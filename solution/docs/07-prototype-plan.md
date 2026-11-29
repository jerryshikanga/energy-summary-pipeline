# Prototype Plan

A small, runnable version of the design, built to show that the rules in [04-assumptions-and-rules.md](./04-assumptions-and-rules.md) produce correct monthly summaries from the case data. It is **not** a production system: it simplifies scale, scheduling and operations, but applies the same calculation rules.

Status: **built.**

## Choices

| Area | Choice | Reason |
|---|---|---|
| API | **Flask** | Small and familiar; one read-only endpoint doesn't need Django. |
| Database | **Postgres** | Matches the production design; easy to run with Docker Compose. |
| Processing | **Pure Python** (standard library `csv`, `datetime`, `zoneinfo`, `decimal`) | 45,000 rows fit easily in memory. No pandas is needed; a Postgres driver is still required for database access. |
| Running it | **Docker Compose** | One command starts the database, job and API. |
| Job | **Separate service**, not an API endpoint | The API only reads. A full reload shouldn't run inside an HTTP request, and API users shouldn't be able to trigger it. Matches the production split. |
| Tests | **pytest** | Unit, integration and API tests. |

## Structure

```text
solution/prototype/
├── docker-compose.yml       # db, job, api, tests
├── Dockerfile               # one image used by job, api and tests
├── pyproject.toml           # package, dependencies and development tools
├── .env.example             # local configuration template, no secrets
├── README.md                # how to run it; prototype vs production
├── src/energy_summary/
│   ├── config.py            # database URL, API token, data path (from environment)
│   ├── db.py                # connection and table creation
│   ├── schema.sql           # tables (see below)
│   ├── pipeline/
│   │   ├── load.py          # read the CSVs
│   │   ├── reference.py     # homes, subscriptions, prices; unit conversion
│   │   ├── readings.py      # Wh→kWh, local→UTC, replays, latest version wins
│   │   ├── summarise.py     # monthly kWh, cost, fee, completeness
│   │   └── run.py           # job entry point
│   └── api/
│       └── app.py           # Flask app
└── tests/
    ├── unit/                # each rule on tiny hand-written inputs
    ├── integration/         # full job on the real CSVs, checked in Postgres
    └── api/                 # endpoint behaviour
```

The CSVs are mounted read-only from the repository's `data/` folder.

## Docker Compose services

| Service | What it does | How it runs |
|---|---|---|
| `db` | Postgres | Always on, with a health check |
| `job` | Reads the CSVs, writes clean hourly readings and monthly summaries | `docker compose run --rm job`, runs once and exits |
| `api` | Serves monthly summaries | Always on |
| `tests` | Runs pytest against `db` | `docker compose run --rm tests` |

## Tables

| Table | Key | Contents |
|---|---|---|
| `homes` | `(home_id, valid_from)` | Normalised home periods with timezone; the API uses it to tell an unknown home from one with no data |
| `subscriptions` | `subscription_id` | Normalised subscriptions, fixed price per kWh |
| `spot_prices` | `(price_area, hour_utc)` | Prices converted to per kWh, with the original value and unit |
| `hourly_readings` | `(home_id, hour_utc)` | The winning reading per hour: kWh, source, ingestion time, quality flags |
| `monthly_summaries` | `(home_id, month)` | The fields returned by the API |
| `rejected_rows` | `id` | Rows that failed a check, with the reason |
| `job_runs` | `job_run_id` | One row per job run, with counts and status |

Columns, types, and the production indexes and partitioning are in [08-data-model.md](./08-data-model.md).

## Job

Runs the steps from [06-processing-pipeline.md](./06-processing-pipeline.md) with pure Python.

**Input rule:** each set of CSVs is a **complete snapshot** of everything known. A new set **replaces** the previous one. Corrections arrive inside it, as reading versions with a later `ingested_at_utc`. Incremental deliveries are left to production.

1. Check that all four CSVs are present and non-empty; otherwise fail before writing anything.
2. Load and normalise homes, subscriptions and prices.
3. Validate readings, convert `hanport_v2` Wh → kWh and resolve local times to UTC (paired repeated-hour readings must be in the same set; a lone reading is rejected). For each `(home_id, hour_utc)`, keep the latest `ingested_at_utc` (A2), so an identical replay counts once. Equal-time conflicting values are rejected and the hour is left out.
4. Calculate every relevant home-month from the set.
5. In one data transaction: replace homes, subscriptions, prices and readings; upsert only the summaries whose values or status changed (a change to a `final` summary becomes `restated`); delete summaries the set no longer produces.

Job-run bookkeeping can use a separate transaction so a failed run is recorded even when the data transaction rolls back.

Every run is effectively a rebuild, so a rule change or a removed source row takes effect on the next run without a special mode. Rerunning the same set without crossing the finality cut-off rewrites no summaries; run and rejection audit records may still be appended. Write details are in [08-data-model.md](./08-data-model.md#how-the-prototype-writes).

## API

```http
GET /v1/homes/{home_id}/monthly-summaries/{yyyy-mm}
Authorization: Bearer <token>
```

Returns the response in [03-api-design.md](./03-api-design.md).

| Case | Response |
|---|---|
| Valid request | `200` with the summary |
| Missing or wrong token | `401` |
| Month not in `yyyy-mm` format | `400` |
| Unknown home | `404` |
| Known home, no usable readings for the month | `200` with `completeness.status = none_available`; unknown amounts are `null`, while independently known values may be returned |

## Tests

### Unit tests: one per rule

| Rule | Check |
|---|---|
| Clock change | Two readings labelled 02:00 on 2026-10-25 become 00:00Z and 01:00Z, ordered by ingestion time |
| Latest version wins | The version with the latest `ingested_at_utc` is kept, regardless of row order in the file |
| Exact replays | Identical versions count once |
| Equal-timestamp conflict | Conflicting readings are rejected and the hour is left out |
| Input check | A missing or empty CSV fails the run before anything is written |
| Wh readings | `hanport_v2` values are divided by 1,000 |
| Price units | Blank units are inferred; öre/kWh and NOK/MWh convert to per-kWh |
| Fixed price | Converted to per-kWh in the same way |
| Effective dates | End dates are exclusive |
| Fee proration | Subscription ending Sep 10 → 9 days → 17.70 SEK |
| Price area per hour | `home_006` uses SE3 before Sep 15 and SE4 from Sep 15 |
| Unsubscribed hours | Counted in consumption, not in energy cost |
| Completeness | `complete`, `partial` and `none_available` cases |
| Expected hours | 744 in August, 720 in September, 745 in October |
| Rounding | Half-up monetary rounding; the total is rounded from unrounded components |
| Finality | Default 30-day local cut-off; changes to a previously final summary become `restated` |

### Integration tests: the job on the real CSVs

| Check | Expected |
|---|---|
| `home_009`, August | `partial`, 720 of 744 hours |
| `home_003`, August | `partial`, 734 of 744 hours |
| `home_002`, September | 504 unsubscribed hours, fee 17.70 SEK |
| `home_005`, September | Corrected values used, not added to the originals |
| Sep 12 duplicates | Counted once |
| Every home, October | 745 expected hours |
| `home_017` | The 814 Wh reading at Sep 20 00:00 local becomes 0.814 kWh |
| Running the job twice at the same finality state | Reloaded readings have unchanged values; no summaries rewritten (`calculated_at` unchanged) |
| A set without the Sep 23 corrections, then the full set | `home_005` September is recalculated with the corrected values; `restated` if it was already final |
| A set with a reading removed | The reading is gone and the affected summary is recalculated |
| A set with an empty or missing CSV | The run fails; stored readings and summaries are unchanged |

### API tests

The status codes in the table above, the documented response fields, and `null` for unknown amounts when there are no usable readings.

## Prototype vs production

| Area | Prototype | Production |
|---|---|---|
| Source data | A complete set of CSVs from the mounted `data/` folder; each new set replaces the previous one | Deliveries stored unchanged in object storage (e.g. S3), recorded in a batch table, duplicate files skipped by checksum |
| Hourly storage | Plain Postgres table | Postgres with **TimescaleDB**, one partition per month, compressed after finalisation, with a retention policy |
| Reference data | Read from CSVs on each run | Effective-dated Postgres tables, with overlap checks |
| Processing | Pure Python, in memory, all data at once | Bulk `COPY` into staging, then set-based SQL in Postgres, processed in batches by `home_id`. pandas (or Polars) is a useful intermediate step for larger extracts, but at 720M rows a month the data shouldn't be pulled into Python memory at all |
| Database writes | One transaction: input tables replaced, only changed summaries rewritten | Incremental upserts per delivery from staging, latest version wins in SQL; deletions through a separate, audited process (see [08-data-model.md](./08-data-model.md)) |
| Indexes and partitioning | Primary keys only | Exclusion constraints on effective dates, partial and supporting indexes, TimescaleDB chunks and compression (see [08-data-model.md](./08-data-model.md)) |
| What is recalculated | Every home-month, on every run (only changed rows are written) | Only home-months marked as changed in `months_to_recompute` |
| Corrections | Inside the set: latest `ingested_at_utc` wins; equal-time conflicts are rejected | Same rule, applied across stored and incoming versions: each delivery can replace earlier versions and mark months for recalculation |
| Ambiguous repeated hour | Paired readings must be in the same set; a lone reading is rejected | An unpaired reading is buffered in `pending_readings` until its partner arrives; monitored |
| Rejected rows | `rejected_rows` table, appended per run with `job_run_id` | Quarantine tables kept over time, with rejection-rate alerts |
| Month status | `provisional`, `final` or `restated`; default 30-day cut-off, no history table | Same statuses; previous versions kept in `monthly_summary_history` |
| Publishing | Changed summaries upserted in the run's transaction | New summary versions switched in per month in one transaction; unchanged rows not rewritten |
| Scheduling | Run manually with `docker compose run` | Workflow tool (e.g. Airflow or Dagster) with retries: hourly ingestion, daily recalculation and finalisation |
| Monitoring | Log output | Alerts for late deliveries, rejected rows, missing prices, partial months, unit anomalies, restatements, freshness |
| Authentication | One static token from an environment variable | Real identity provider; callers can only read their own homes |
| API serving | Single Flask process | Several instances behind a load balancer, reading from a Postgres read replica |
| Configuration and secrets | Environment variables in Docker Compose | Secrets manager |

What stays the same in both: the calculation rules, the data grains, the API contract and the separation between the job (writes) and the API (reads).
