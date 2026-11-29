# Prompt: implement the energy summary prototype

Copy everything below the line into a new session.

---

You are implementing a small prototype for the Tibber Data Engineer case in this repository. The design is already agreed and documented. Your job is to build **only the prototype**, test-first, and keep iterating until every check passes.

## 1. Read first (source of truth)

Read these before writing any code. If anything below conflicts with them, the docs win; if the docs conflict with each other, stop and ask me.

- `solution/docs/01-data-findings.md`: the data defects the prototype must handle
- `solution/docs/03-api-design.md`: the API contract and response fields
- `solution/docs/04-assumptions-and-rules.md`: agreed rules A1–A14 and edge cases
- `solution/docs/06-processing-pipeline.md`: processing steps (use the prototype parts only)
- `solution/docs/07-prototype-plan.md`: **the prototype plan: structure, services, job steps, tests**
- `solution/docs/08-data-model.md`: tables, columns and "How the prototype writes"
- `solution/prototype/README.md`: prototype vs production summary
- Source data: `data/*.csv` (mounted read-only; never modify)

## 2. Scope: prototype only

Build what `07-prototype-plan.md` and the "Prototype tables" / "How the prototype writes" sections of `08-data-model.md` describe. **Do not implement anything listed as production** in the "Prototype vs production" table or the "Production changes" section of doc 08. In particular, do NOT build:

- incremental deliveries, staging tables, `ingest_batches`, checksums, object storage
- `pending_readings`, `months_to_recompute`, `monthly_summary_history`, `summary_version`, `quarantine`
- TimescaleDB, partitioning, compression, exclusion constraints, extra indexes (primary keys only)
- the `source_version` suggestion (not agreed)
- pandas or polars, schedulers, monitoring, identity providers, read replicas, connection pooling

## 3. Agreed decisions to implement

**Stack:** Python 3.12, Flask (API), Postgres 16 (plain), pure Python processing (`csv`, `datetime`, `zoneinfo`, `decimal`), psycopg 3, pytest, Docker Compose. The job is a separate service, never an API endpoint.

**Structure:** exactly as in `07-prototype-plan.md` under `solution/prototype/` (`src/energy_summary/{config.py,db.py,schema.sql,pipeline/,api/}`, `tests/{unit,integration,api}`, `Dockerfile`, `docker-compose.yml` with services `db`, `job`, `api`, `tests`).

**Tables (seven):** `homes`, `subscriptions`, `spot_prices`, `hourly_readings`, `monthly_summaries`, `rejected_rows`, `job_runs`, with the columns and types from doc 08. Money and prices are `numeric`, never float. Time is `timestamptz` in UTC. Months are a `date` holding the first day of the local month. `quality_flags` is `text[]`.

**Input rule:** each set of CSVs is a **complete snapshot**. A new set **replaces** the previous one; corrections arrive inside it as reading versions with a later `ingested_at_utc`.

**Job steps:**
1. Fail before writing anything unless all four CSVs are present and non-empty.
2. Load and normalise homes, subscriptions and prices. Derive timezone from country (A3). Infer blank price units from the country (A5). Convert prices and fixed prices to SEK/kWh or NOK/kWh (A6).
3. Validate readings and convert `hanport_v2` Wh to kWh (A4). There is no upper kWh limit. Convert local time to UTC; the two readings at the repeated autumn hour are ordered by ingestion time. A lone repeated-hour reading and a nonexistent spring-forward local time are rejected and flagged. Group by `(home_id, hour_utc)` and keep the latest `ingested_at_utc` (A2), so identical replays count once. Different values with the same ingestion time are rejected (`same_timestamp_conflict`) and the hour is left out.
4. Calculate every relevant home-month: price area per **hour** (A13), unsubscribed hours counted in consumption but with no energy cost (A8), fee prorated by subscribed local days with exclusive end dates (A1, A7), completeness `complete` / `partial` / `none_available`, `null` for unknown amounts (A9), half-up rounding with the total rounded from unrounded components (A11).
5. In **one data transaction**: delete and reload homes, subscriptions, spot prices and readings; upsert only the summaries whose values or status changed (ignore `calculated_at` and `job_run_id` in the comparison, so unchanged rows keep them); delete summaries the set no longer produces. Job-run bookkeeping goes in a separate transaction so a failed run is still recorded.

**Finality (A12):** `provisional` until 30 local calendar days after the month ends; then `final`. A change to a `final` summary becomes `restated`. No history table. The status updates on the next job run. Make "now" injectable so tests can control it.

**API:** `GET /v1/homes/{home_id}/monthly-summaries/{yyyy-mm}` with `Authorization: Bearer <token>` (static token from an environment variable). Responses:
- `200` with the summary
- `401` for a missing or wrong token
- `400` for a bad month format
- `404` for an unknown home
- `200` with `none_available` and `null` amounts for a known home with no usable readings

The response fields are those in doc 03.

**Configuration:** database URL, API token and data path come from environment variables. Put local values in `.env`, which is git-ignored; commit a `.env.example` without secrets.

## 4. Coding standards

Follow https://gist.githubusercontent.com/minimaxir/10b780671ee5d695b4369b987413b38f/raw/f06ad4f1430a8d9f268b160a755dab817384c93c/AGENTS.md, with these project-specific exceptions:

- **Use pip, not uv.** Declare dependencies and tool configuration in `pyproject.toml`, with a `dev` extra for test and lint tools. Install with `pip install -e ".[dev]"` in a `.venv` and in the Docker image.
- **No polars or pandas.** Processing is pure Python by agreement.
- **Ignore the Jupyter-specific rules** (no `ipykernel`, `ipywidgets` or `tqdm`).
- **Mocking:** unit tests mock or avoid the database and file system and run without Docker. Integration and API tests deliberately use the real Postgres from Docker Compose and the real CSVs, because they verify the data findings end to end.

Everything else applies. That includes:
- Ruff for formatting and linting, with an 88-character line limit and import sorting.
- mypy with no errors, type hints everywhere and no `Any` unless unavoidable.
- Docstrings with Args/Returns/Raises on public functions.
- `logging` instead of `print`, `orjson` for JSON, specific exceptions only, no mutable default arguments.
- At most 5 parameters per function, dataclasses for data containers, no emoji, no commented-out code, and no redundant comments.

## 5. Way of working: tests first, then loop

1. **Scaffold** `pyproject.toml` (with ruff, mypy and pytest configuration), the `Dockerfile`, `docker-compose.yml` and the empty package layout.
2. **Write the tests first.** Each test goes in its own saved file before you run it. Use Arrange-Act-Assert. Include every test listed in `07-prototype-plan.md`:
   - **Unit tests, one per rule:**
     - clock change
     - latest version wins
     - exact replays
     - equal-timestamp conflict
     - input check
     - Wh readings
     - price units
     - fixed price
     - effective dates
     - fee proration (`home_002`: 9 days, 17.70 SEK)
     - price area per hour (`home_006`)
     - unsubscribed hours
     - completeness
     - expected hours (744 / 720 / 745)
     - rounding
     - finality and `restated`
   - **Integration tests (real CSVs, real Postgres):**
     - `home_009` August: partial, 720/744
     - `home_003` August: partial, 734/744
     - `home_002` September: 504 unsubscribed hours, fee 17.70 SEK
     - `home_005` September uses the corrected values
     - the Sep 12 replays are counted once
     - every home has 745 expected hours in October
     - the `home_017` 814 Wh reading becomes 0.814 kWh
     - running the job twice rewrites no summaries and leaves `calculated_at` unchanged
     - a set without the Sep 23 corrections followed by the full set recalculates `home_005` (and gives `restated` if already final); build the reduced set in a temp directory
     - a set with a reading removed recalculates that summary
     - an empty or missing CSV fails the run and leaves the data unchanged
   - **API tests:** every status code above, the documented fields, and `null` amounts for `none_available`.
3. **Confirm the tests fail** for the right reason (missing implementation, not broken tests).
4. **Implement in small steps.** After each step, run the full check loop:
   ```bash
   ruff format --check .
   ruff check .
   mypy src tests
   pytest tests/unit
   docker compose run --rm tests   # integration + API tests against Postgres
   ```
5. **Keep looping:** read the failures, fix the code (not the tests, unless a test contradicts the docs, in which case say so explicitly), and rerun. Don't stop or hand back while any check fails. Don't weaken, skip or delete tests to make them pass.
6. **Final end-to-end check in Docker Compose**, from a clean state:
   ```bash
   docker compose down -v
   docker compose up -d --build db api
   docker compose run --rm job
   docker compose run --rm tests
   ```
   Then `curl` the running API with the token for at least:
   - `home_002/2026-09` (fee 17.70 SEK, 504 unsubscribed hours)
   - `home_009/2026-08` (partial)
   - an unknown home (`404`)
   - a bad month (`400`)
   - no token (`401`)

   Run the job a second time and confirm that no summaries were rewritten.
7. **Update `solution/prototype/README.md`** with how to run it. In `solution/docs/07-prototype-plan.md`, change the status from "planned, not built yet" to "built". Do not change any agreed design decision.

## 6. Done means

- `ruff format --check`, `ruff check`, `mypy` and all unit, integration and API tests pass.
- The Docker Compose end-to-end check works from a clean volume.
- No production-only features were added.
- Finish with a short report: what was built, the commands run with their results, and any place where the docs were ambiguous and which interpretation you chose.
