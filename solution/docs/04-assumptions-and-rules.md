# Assumptions and Rules

All assumptions below have been agreed.

## Assumptions

| # | Topic | Assumption |
|---|---|---|
| A1 | Subscription fee | A customer pays the monthly fee only for the part of the month they are subscribed. |
| A2 | Corrections | When a reading is corrected, the most recently ingested version is the true one. Conflicting values with the same ingestion time have no winner: quarantine the conflict and exclude that hour until a later valid version resolves it. |
| A3 | Meter timestamps | `measured_at_local` is the **start** of the hour, in `Europe/Stockholm` (SE) or `Europe/Oslo` (NO). |
| A4 | `hanport_v2` readings | Values are in **Wh**; divide by 1,000. |
| A5 | Missing price units | Inferred from the area: SE areas are **öre/kWh**, NO areas are **NOK/MWh**. Rows that don't fit are flagged. |
| A6 | Fixed-price unit | The same unit as that country's spot prices: `74.50` SEK is **öre/kWh** and `620.00` NOK is **NOK/MWh**. This is the riskiest assumption. |
| A7 | Effective dates | `valid_from` and `started_at` are **inclusive**; `valid_to` and `ended_at` are **exclusive**. `home_006` supports this: one record ends on Sep 15 and the next starts on Sep 15. |
| A8 | Usage without a subscription | Counted in consumption, but with **no energy cost**. The number of unsubscribed hours is reported. |
| A9 | Missing data | No estimates. Calculate from the hours available and mark the month **partial**. A missing price makes the cost partial too. With no readings, return `none_available` and use `null` for unknown amounts. |
| A10 | What cost includes | Spot or fixed energy cost plus the subscription fee. **No VAT, grid fees or markups.** |
| A11 | Rounding | Calculate at full precision; round final monetary amounts to 2 decimals using half-up rounding. Calculate the total from the unrounded components before rounding. |
| A12 | Finality | A month is **provisional** until a cut-off. The prototype defaults to 30 local calendar days from the start of the next month. A change to a previously final summary marks it **restated**. |
| A13 | Price area | Use the area that applies to each **hour**, not to the whole month. |
| A14 | Country | A customer cannot move between countries; a home may change price area only within its country. |

Under A11, the displayed total can differ by one cent from the sum of the displayed, separately rounded components.

For A12, August 2026 reaches the default cut-off on **October 1 at 00:00 local time**. The prototype's status changes on the next manual job run, not automatically at the cut-off.

## Rule: prorating the subscription fee

Following A1 and A7:

- **Subscribed days** = local dates from `max(started_at, month start)` up to, but not including, `min(ended_at, next month start)`. An empty `ended_at` means the subscription runs to the end of the month.
- **Fee** = `monthly_fee × subscribed days ÷ days in the month`.
- If a home has more than one subscription in a month, prorate each and add them. This also covers a fee change during the month.
- Energy cost uses the same boundaries because of A8.

Example, `home_002` in September 2026:

- The subscription ending Sep 10 covers **Sep 1–9 = 9 days**.
- Sep 10–30 (21 days) has no subscription; the next one starts Oct 1.
- Fee = **59 × 9 ÷ 30 = 17.70 SEK**.

## Example: usage without a subscription (A8)

For `home_002` in September 2026, the subscription ends at Sep 10 00:00 local time (exclusive), and the next starts on Oct 1.

| Local period | Hours | Included in consumption? | Included in energy cost? |
|---|---|---|---|
| Sep 1–9 | 216 (9 × 24) | Yes | Yes, using the hourly spot price |
| Sep 10–30 | 504 (21 × 24) | Yes | No, under A8 |

The monthly summary therefore includes consumption from all valid, deduplicated September readings, but energy cost only from the subscribed hours. It reports **504 unsubscribed hours**. The Sep 12 replay must not increase either consumption or this hour count.

The subscription fee is **17.70 SEK**, calculated separately as above. No energy charge for the unsubscribed period does **not** mean zero consumption.

## Rule: clock changes and corrections

Readings are converted to UTC **before** "latest version wins" (A2) is applied. Otherwise the second `02:00` on 2026-10-25 replaces the first, October gets 744 hours instead of 745, and a real reading is lost.

Example, `home_001` on 2026-10-25:

| Local label | Offset | UTC hour | kWh | Ingested |
|---|---|---|---|---|
| 02:00 (first) | +02:00, summer time | 00:00Z | 0.871 | 06:00Z |
| 02:00 (second) | +01:00, winter time | 01:00Z | 1.008 | 07:00Z |

Steps:

1. Take the timezone from the home's country.
2. Convert local time to UTC.
3. For a repeated local hour, order its first-delivered readings by `ingested_at_utc`: the earlier one is summer time, the later one winter time. The data supports this, because normal readings arrive exactly 6 hours after their UTC hour.
4. Apply "latest version wins" on `(home_id, measured_at_utc)`.
5. Do everything after that in UTC: join prices on `(price_area, hour_utc)` and assign each hour to a local month. Expected hours are 745 in October, 743 in March and 24 × days otherwise.

The source does not prove that the two presumed original readings are distinct hours rather than a reading and a replay. Ordering them this way is an assumption.

Edge cases:

| Case | Handling |
|---|---|
| Only one reading for a repeated hour | Production: buffer it across deliveries; do not count it until the presumed partner arrives. Prototype: each set of CSVs is complete, so a lone reading can't be assigned to either hour; reject and flag it. |
| Correction for a repeated hour | It can't be matched to one of the two hours. Keep the originals and flag the correction. |
| Reading at a local hour that doesn't exist (spring clock change) | Reject and flag. |
| More than two readings for a repeated hour | Flag for review. |
| Fee proration | Unchanged; October 25 is still one day. |

Before a later version replaces an existing reading, validate its type, source and units, and reject negative consumption. The prototype has no agreed upper consumption limit: an incorrectly scaled positive reading can still replace a good one.
