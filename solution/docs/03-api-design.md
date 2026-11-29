# API Design (Draft)

## Endpoint

```http
GET /v1/homes/{home_id}/monthly-summaries/{yyyy-mm}
Authorization: Bearer <token>
```

- `{yyyy-mm}` is a **local calendar month** in the home's timezone, not a UTC month. Local August 2026 starts at 2026-07-31T22:00Z. Both the readings and the spot prices line up with local months.
- **Authentication** goes in the `Authorization` header, not in the request parameters.
- **Authorization** checks that the caller can access that home.
- A range endpoint can be added later: `GET /v1/homes/{home_id}/monthly-summaries?from=2026-08&to=2026-10`.

## Response

```json
{
  "home_id": "home_004",
  "month": "2026-08",
  "timezone": "Europe/Stockholm",
  "tariff_type": "fixed",
  "consumption_kwh": "…",
  "currency": "SEK",
  "energy_cost": "…",
  "monthly_fee": "59.00",
  "total_cost": "…",
  "average_spot_price": { "value": "…", "unit": "SEK/kWh" },
  "completeness": {
    "status": "complete",
    "expected_hours": 744,
    "hours_with_consumption": 744,
    "hours_with_price": 744,
    "unsubscribed_hours": 0
  },
  "status": "final",
  "is_final": true,
  "calculated_at": "2026-11-26T03:00:00Z"
}
```

For the prototype, monetary amounts are decimal strings rounded half up to two places. `total_cost` is calculated from the unrounded energy cost and fee, so it can differ by one cent from the sum of the displayed components.

The default finality cut-off is 30 local calendar days after the month ends. The job updates `status` when it runs; `is_final` is `true` for both `final` and `restated`. A previously final summary whose calculated values change becomes `restated`; the prototype does not keep a history table.

## Changes from the first draft

The first draft had: request `home_id`, UTC month and some form of verification; response `home_id`, UTC month, kWh, cost amount, currency, average spot price and completeness (`complete | partial | none_available`); endpoint `/v1/monthly-summary`.

| Change | Reason |
|---|---|
| Local month instead of UTC month | A UTC month moves the first local hours of a month into the previous month. |
| Home and month in the path | The response is a resource that belongs to a home. |
| Separate `energy_cost`, `monthly_fee` and `total_cost` | One `cost` field hides what is included. |
| Currency from the home or subscription | SE homes use SEK and NO homes use NOK. |
| Money as decimal strings, or integers in öre | Avoids floating-point rounding errors. |
| `tariff_type` added | Explains why fixed and dynamic results behave differently. |
| Spot price unit given; average must be defined | An unweighted market average and an effective price (cost ÷ kWh) are different. The spot price doesn't affect a fixed-tariff bill. `home_006`'s average must cover both price areas. |
| Completeness includes hour counts | Shows why a month is partial. |
| `is_final` and `calculated_at` added | Late corrections can still change a month. |
| `status` (`provisional`, `final`, `restated`) and `unsubscribed_hours` added | Show whether a final month was changed later, and why part of the usage has no energy cost. See [06-processing-pipeline.md](./06-processing-pipeline.md). |

## Error and missing-data behaviour

| Case | Response |
|---|---|
| Unknown home, or the caller has no access | `404` or `403` |
| Home exists, but there are no usable readings for the month | `200` with `completeness.status = none_available`. Unknown amounts are `null`, not zero; independently known values, such as a calculated fee or spot-price average, can still be returned. |
| Some hours are missing | Values calculated from available hours only, `completeness.status = partial`. No estimates. |

If no summary has been calculated at all, fields that cannot be determined from the home record are `null`, including `calculated_at`. A known fee is returned only if it has actually been calculated.

## Versioning

- `/v1` stays in the path.
- Adding optional fields doesn't break clients, so it stays in v1.
- Renaming fields or changing their meaning needs `/v2`.
