# Tibber Data Engineer Case: Working Notes

Notes from working through the case: the data profile, design decisions and agreed assumptions.

## Case summary

Build a pipeline that produces a **monthly energy summary per home** from four CSV extracts, served through an API. The case asks for:

- the grain and sourcing of consumption, prices, homes and subscriptions
- an API contract, including versioning and missing-data behaviour
- likely data defects, with which are fixed and which are accepted
- assumptions and open questions
- how the design scales to 1 million homes and handles late corrections

## Documents

| File | Contents |
|---|---|
| [01-data-findings.md](./docs/01-data-findings.md) | The source files and the data defects found |
| [02-architecture.md](./docs/02-architecture.md) | Components, data layers and storage choices |
| [03-api-design.md](./docs/03-api-design.md) | API endpoint, request and response |
| [04-assumptions-and-rules.md](./docs/04-assumptions-and-rules.md) | Agreed assumptions and calculation rules |
| [05-open-questions.md](./docs/05-open-questions.md) | Questions for the data owner or the business |
| [06-processing-pipeline.md](./docs/06-processing-pipeline.md) | From raw files to clean hourly readings to monthly summaries; corrections, scheduling, monitoring and scale |
| [07-prototype-plan.md](./docs/07-prototype-plan.md) | Prototype structure and tests; what the prototype includes vs what production adds |
| [08-data-model.md](./docs/08-data-model.md) | Tables and columns for the prototype; production indexes, partitioning and extra tables |

The runnable prototype lives in [prototype/](./prototype/README.md); its README covers setup, running the job and API, and the tests. For the repository overview, see the [root README](../README.md).

## Status

| Topic | Status |
|---|---|
| Data profiling | Done |
| High-level architecture | Agreed |
| Data storage | Agreed: Postgres; TimescaleDB with monthly partitions for hourly data |
| API grain and fields | Drafted |
| Assumptions | Agreed |
| Subscription proration | Agreed |
| Clock-change handling | Agreed |
| Processing pipeline (raw → clean hourly data → monthly summary) | Designed |
| Scaling and late corrections | Designed (storage and pipeline) |
| Prototype | Built: job, API and tests. See [prototype/](./prototype/README.md) and [07-prototype-plan.md](./docs/07-prototype-plan.md) |
