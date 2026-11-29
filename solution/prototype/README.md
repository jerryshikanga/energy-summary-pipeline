# Prototype

A small, runnable version of the design in [../docs/](../docs/). It shows that the agreed rules produce correct monthly summaries from the case data. It is not a production system.

**Status: built.** The full plan is in [07-prototype-plan.md](../docs/07-prototype-plan.md).

## Stack

| Part | Choice |
|---|---|
| API | Flask |
| Database | Postgres |
| Job | Pure Python processing (standard library; a Postgres driver is required for database access), run as a separate Docker Compose service, not an API endpoint |
| Running it | Docker Compose: `db`, `job`, `api`, `tests` |
| Tests | pytest: unit, integration and API |

## Layout

```text
prototype/
├── docker-compose.yml
├── Dockerfile
├── pyproject.toml
├── .env.example
├── README.md                # this file
├── src/energy_summary/
│   ├── config.py
│   ├── db.py
│   ├── schema.sql
│   ├── pipeline/            # load, reference, readings, summarise, run
│   └── api/app.py
└── tests/
    ├── unit/
    ├── integration/
    └── api/
```

## Run with Docker Compose

From `solution/prototype`:

1. Copy `.env.example` to `.env`. Set a local PostgreSQL password and API
   token, and put the same password in `DATABASE_URL`. Use URL-safe values;
   the example database hostname `db` is the Compose service name. `.env` is
   ignored by Git and excluded from the image.
2. Start the API and database, then run the separate job:

   ```bash
   docker compose up -d --build db api
   docker compose run --rm job
   ```

3. Load the local variables and request a summary:

   ```bash
   set -a; . ./.env; set +a
   curl -H "Authorization: Bearer ${API_TOKEN}" \
     "http://127.0.0.1:${API_PORT}/v1/homes/home_002/monthly-summaries/2026-09"
   ```

4. Run the database-backed integration and API tests:

   ```bash
   docker compose run --rm tests
   ```

The job reads `../../data` through a read-only mount. Each run requires all
four non-empty CSVs and replaces the previous snapshot. After changing code,
rebuild the job and API images with `docker compose build job api`. The tests
mount the current source and tests read-only; they use isolated PostgreSQL
schemas and do not alter the API's published data.

`docker compose down` stops the services without deleting the database.
`docker compose down -v` also **deletes this prototype's local database
volume**; use it only when a clean rebuild is intended.

## Local checks

With Python 3.12 installed:

```bash
python3.12 -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
ruff format --check .
ruff check .
mypy src tests
pytest tests/unit
docker compose run --rm tests
```

Unit tests need neither Docker nor a database. The final command runs
integration and API tests against Compose PostgreSQL and the real CSVs.

## Prototype interpretation details

- On a repeat snapshot the input tables, including readings, are physically
  reloaded; identical values remain identical and unchanged summaries retain
  their original `calculated_at` and `job_run_id`.
- A missing, empty, or header-only CSV fails preflight before any database
  write, including a job-run record. Later failures are recorded separately.
- Home-months are calculated for months represented by spot prices or usable
  readings when a home has an effective period in that month. If no summary
  was calculated, the API reports `none_available` and leaves unknown
  amounts and counts null; expected hours are derived from the local calendar.
- `hours_with_price` counts subscribed dynamic hours with both a reading and
  price; subscribed fixed-price hours count even if the reading is missing.
- No numerical threshold is specified for an unusual spot price, so the
  prototype flags invalid units and currencies rather than inventing a
  numeric range.

## What the prototype implements

- Every calculation rule in [04-assumptions-and-rules.md](../docs/04-assumptions-and-rules.md): clock change, latest version wins, exact replays, Wh → kWh, price units, effective dates, fee proration, price area per hour, unsubscribed hours, completeness.
- Clean hourly readings and monthly summaries stored in Postgres.
- The API endpoint from [03-api-design.md](../docs/03-api-design.md), with a static bearer token.
- Tests that check each assumption and each data finding.

## What changes in production

| Area | Prototype | Production |
|---|---|---|
| Source data | A complete set of CSVs; each new set replaces the previous one, and a missing or empty file fails the run | Raw deliveries kept unchanged in object storage, tracked per batch |
| Hourly storage | Plain Postgres table | TimescaleDB with monthly partitions, compression and retention |
| Processing | Pure Python, in memory; every home-month recalculated each run | Bulk load and set-based SQL; only changed home-months recalculated |
| Database writes | One transaction: input tables replaced, only changed summaries rewritten | Incremental upserts per delivery from staging; deletions through a separate, audited process |
| Tables and indexes | Seven tables, primary keys only ([08-data-model.md](../docs/08-data-model.md)) | Extra tables for batches, recompute queue, pending clock-change readings and history; exclusion constraints, TimescaleDB partitions |
| Corrections | Inside the set: latest `ingested_at_utc` wins; equal-time conflicts are rejected | Same rule across stored and incoming versions, applied to each new delivery |
| Month status | `provisional`, `final` or `restated`; default 30-day cut-off, no history table | Same statuses, with summary history |
| Scheduling | Run manually | Workflow tool with retries |
| Monitoring | Logs | Alerts on deliveries, rejected rows, missing prices, anomalies, freshness |
| Authentication | One static token | Identity provider; callers see only their own homes |
| Serving | Single Flask process | Several instances behind a load balancer, read replica |

The full comparison is in [07-prototype-plan.md](../docs/07-prototype-plan.md#prototype-vs-production). In both versions the calculation rules, data grains, API contract and job/API split stay the same.
