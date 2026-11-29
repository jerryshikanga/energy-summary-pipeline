# Data Findings

## Source files

| File | Rows | Grain | Notes |
|---|---|---|---|
| `homes.csv` | 21 | Home × validity period | 20 homes: 12 in SE (SE3, SE4) and 8 in NO (NO1, NO5). `home_006` has two records. |
| `subscriptions.csv` | 21 | Subscription | 17 dynamic and 4 fixed. `home_002` has two subscriptions. |
| `meter_readings.csv` | 45,032 | Home × local hour | Local timestamps from 2026-08-01 00:00 to 2026-10-31 23:00. Sources: `pulse` and `hanport_v2`. |
| `spot_prices.csv` | 8,836 | Price area × UTC hour | 2,209 hours per area, from 2026-07-31T22:00Z to 2026-10-31T22:00Z, which is exactly local Aug 1 to the end of Oct. |

Example homes:

- `home_001`: dynamic tariff since 2024-04-24, SE3, complete August readings.
- `home_004`: fixed tariff (74.50 SEK, 59 SEK/month fee) since 2023-03-18, SE4, readings for Aug–Oct.

## Defects that give wrong numbers if handled naively

### 1. Duplicate meter readings

Every home has **24 extra readings for 2026-09-12**. They have the same kWh as the originals but were ingested about a day later. Summing all rows counts that day twice.

### 2. Late corrections with different values

`home_005` and `home_011` each have **216 later readings for Sep 3–11**, ingested about 20 days after the originals, with **different kWh**. These look like corrections. Their Sep 12 duplicates are identical replays, as in defect 1.

| Home | Local hour | Original | Later version |
|---|---|---|---|
| `home_005` | 2026-09-03 00:00 | 1.173 kWh, ingested Sep 3 | 1.262 kWh, ingested Sep 23 |
| `home_011` | 2026-09-03 00:00 | 0.611 kWh, ingested Sep 3 | 0.683 kWh, ingested Sep 23 |

Summing both versions for `home_005` would give 2.435 kWh for one hour.

### 3. Missing readings hidden by row counts

- `home_003` has **36 missing hours** (10 in Aug, 7 in Sep, 19 in Oct). For example, 2026-08-01 20:00 is missing between 19:00 and 21:00.
- `home_009` has **no readings for 2026-08-14** (24 hours). It still has 2,209 rows, the expected total, because the Sep 12 duplicates offset the gap.

A correct-looking row count doesn't prove completeness. Missing hours are not zero consumption.

### 4. Clock change (daylight saving time)

On 2026-10-25 clocks went back, so local 02:00 happened twice. Every home has two different readings labelled `02:00` that day. Deduplicating on the local timestamp would lose a real hour. Meter readings are in local time but prices are in UTC, so the join needs a timezone conversion.

### 5. Meter values in a different unit

`home_017` has **360 `hanport_v2` readings between 731 and 8,060**, while its `pulse` readings are 0.6–8. The `hanport_v2` values are most likely Wh, not kWh.

### 6. Missing and mixed spot-price units

- All **2,209 `NO5`** prices have a blank unit. `NO1` has 37 blanks, `SE3` 50 and `SE4` 50.
- The filled-in units are `ore/kWh` (SE) and `NOK/MWh` (NO).

Prices must be converted to one unit before multiplying by kWh.

### 7. Price area changes during a month

`home_006` moves from **SE3 to SE4 on 2026-09-15**. Using one area for all of September gives wrong prices for part of the month.

### 8. Subscription and home timelines don't line up

- `home_002`'s subscription ends on **2026-09-10** and the next starts on **2026-10-01**, but it has readings in between.
- `home_004` (subscription 2023-03-18, home record 2025-03-04) and `home_007` (subscription 2021-03-05, home record 2025-02-20) have subscriptions that start before the home record. This doesn't affect Aug–Oct 2026, so it's tracked as an open question, not a defect.
