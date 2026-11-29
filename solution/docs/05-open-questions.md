# Open Questions

Questions to confirm with the data owner or the business. The assumption used until then is in brackets.

## Data owner

1. Are the later `home_005` and `home_011` readings for Sep 3–11 real corrections? [Yes; latest wins, A2]
2. Are `hanport_v2` values in Wh? [Yes, A4]
3. What unit are blank spot prices in, especially all of `NO5`? [Same as the area's country, A5]
4. What unit is `fixed_price` in? [Same as the country's spot prices, A6]
5. Can meter readings include a UTC timestamp or UTC offset, e.g. `2026-10-25T02:00:00+01:00`? This would remove the clock-change ambiguity. [Ambiguous hours resolved by ingestion order]
6. Are end dates (`valid_to`, `ended_at`) exclusive? [Yes, A7]
7. Why do `home_004`'s and `home_007`'s subscriptions start before their home records? Is home history missing?
8. Why does `home_002` have readings between Sep 10 and Oct 1 with no subscription?
9. Could the meter source send a version number or source-update timestamp with each reading? This is a suggested improvement, not an agreed change: arrival time may not order versions correctly when deliveries are retried or delayed. [Latest `ingested_at_utc` wins, A2]
10. How will the data actually be delivered: complete snapshots, or incremental files with only new and corrected rows? [Prototype: each set of CSVs is complete and replaces the previous one, with corrections inside it as later-ingested versions. Production design: incremental deliveries]

## Business

1. Should hours without a subscription be billed? [No energy cost, A8]
2. Should cost include VAT, grid fees or markups? [No, A10]
3. When is a month final, and what happens to corrections after that? [Prototype default: 30 local calendar days after the month ends; changes to a previously final summary are restated, A12]
4. Which spot price average should customers see: the market average, or their effective price per kWh?
5. Should a month with no data return a summary marked `none_available` or `404`? [Prototype: `200`, `none_available`, and `null` for unknown amounts]
6. How long must hourly readings be kept, for billing disputes or legal reasons? This sets how long monthly partitions are retained.

## Platform

1. Will the database be self-hosted or a managed service? Some managed Postgres services don't offer TimescaleDB, or offer it without compression.
