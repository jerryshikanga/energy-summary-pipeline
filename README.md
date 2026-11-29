# Tibber Data Engineer Case: Monthly Energy Summaries

This is my solution to the Tibber Data Engineer case. It builds a **monthly energy summary per home** (consumption, cost, fees and data completeness) from four CSV extracts and serves it through an API.

The repository has two parts:

- **Design documents**: data findings, architecture, API contract, assumptions, open questions, and how the design scales to 1 million homes and handles late corrections.
- **A runnable prototype**: a Python job that loads the CSVs into PostgreSQL and calculates the summaries, a Flask API that serves them, and pytest tests.

The prototype shows that the agreed rules give correct results on the case data. It is not production-ready; the differences are listed in the [prototype guide](./solution/prototype/README.md#what-changes-in-production).

## Start here

| If you want to… | Go to |
|---|---|
| Read the original brief | [Tibber-Data-Engineer-Case.pdf](./Tibber-Data-Engineer-Case.pdf) and [README.txt](./README.txt) |
| See the input data | [data/](./data/) |
| Read the design | [solution/README.md](./solution/README.md) (index of all design documents) |
| Run the prototype and tests | [solution/prototype/README.md](./solution/prototype/README.md) |

Suggested reading order: [data findings](./solution/docs/01-data-findings.md) → [assumptions and rules](./solution/docs/04-assumptions-and-rules.md) → [architecture](./solution/docs/02-architecture.md) → [API design](./solution/docs/03-api-design.md) → [processing pipeline](./solution/docs/06-processing-pipeline.md) → [open questions](./solution/docs/05-open-questions.md).

## Quick start

Requires Docker with Docker Compose. From `solution/prototype`:

```bash
cp .env.example .env     # then set a database password and an API token
docker compose up -d --build db api
docker compose run --rm job
```

Then request a summary:

```http
GET /v1/homes/{home_id}/monthly-summaries/{yyyy-mm}
Authorization: Bearer <token>
```

The [prototype guide](./solution/prototype/README.md) has the full steps, an example `curl` request, and how to run the tests.

## Key decisions

- **Months are local calendar months** in the home's timezone, so clock changes give 743- or 745-hour months.
- **Corrections**: the most recently ingested version of a reading wins; exact replays don't double-count, and same-time conflicts are excluded.
- **Fees are prorated** by subscription effective dates; consumption in hours without a subscription is counted but not charged.
- **Missing data is reported, not estimated**: every summary has a completeness block and a `provisional`, `final` or `restated` status.
- **The job and API are separate**: the job writes summaries to PostgreSQL, the API only reads them.

All the rules are in [04-assumptions-and-rules.md](./solution/docs/04-assumptions-and-rules.md).

## Repository layout

```text
.
├── README.md                       # this file
├── README.txt                      # original case instructions
├── Tibber-Data-Engineer-Case.pdf   # original case brief
├── data/                           # the four input CSVs
└── solution/
    ├── README.md                   # design index and status
    ├── docs/                       # design documents 01–08
    └── prototype/                  # runnable job, API and tests
```
