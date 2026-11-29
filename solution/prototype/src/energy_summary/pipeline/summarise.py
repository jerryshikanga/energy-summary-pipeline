"""Calculate complete local-month summaries and finality."""

from calendar import monthrange
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal, localcontext
from itertools import chain
from zoneinfo import ZoneInfo

from energy_summary.pipeline.readings import Reading
from energy_summary.pipeline.reference import (
    COUNTRY_CURRENCIES,
    COUNTRY_TIMEZONES,
    ReferenceData,
    Subscription,
    active_on,
)

MONEY_PRECISION = Decimal("0.01")
PRICE_PRECISION = Decimal("0.000001")


@dataclass(frozen=True, slots=True)
class MonthlySummary:
    """Calculated response values for one home and local month."""

    home_id: str
    month: date
    timezone: str
    currency: str
    tariff_type: str
    consumption_kwh: Decimal | None
    energy_cost: Decimal | None
    monthly_fee: Decimal
    total_cost: Decimal | None
    average_spot_price: Decimal | None
    expected_hours: int
    hours_with_consumption: int
    hours_with_price: int
    unsubscribed_hours: int
    completeness_status: str
    status: str

    def comparison_values(self) -> tuple[object, ...]:
        """Return response values excluding finality and run metadata.

        Returns:
            Values used to detect a change to calculated results.
        """
        return (
            self.timezone,
            self.currency,
            self.tariff_type,
            self.consumption_kwh,
            self.energy_cost,
            self.monthly_fee,
            self.total_cost,
            self.average_spot_price,
            self.expected_hours,
            self.hours_with_consumption,
            self.hours_with_price,
            self.unsubscribed_hours,
            self.completeness_status,
        )


def _next_month(month: date) -> date:
    if month.day != 1:
        raise ValueError("month must be the first day of a month")
    if month.month == 12:
        return date(month.year + 1, 1, 1)
    return date(month.year, month.month + 1, 1)


def _utc_bounds(month: date, timezone: str) -> tuple[datetime, datetime]:
    zone = ZoneInfo(timezone)
    start = datetime.combine(month, time.min, tzinfo=zone).astimezone(UTC)
    end = datetime.combine(_next_month(month), time.min, tzinfo=zone).astimezone(UTC)
    return start, end


def expected_hours(month: date, timezone: str) -> int:
    """Count real hours in a local calendar month.

    Args:
        month: First day of the local month.
        timezone: IANA timezone of the home.

    Returns:
        The number of UTC hours in the month.

    Raises:
        ValueError: If month is not its first day.
    """
    if month.day != 1:
        raise ValueError("month must be the first day of a month")
    zone = ZoneInfo(timezone)
    last_day = monthrange(month.year, month.month)[1]
    start = datetime(month.year, month.month, 1, tzinfo=zone)
    last = datetime(month.year, month.month, last_day, 23, tzinfo=zone)
    start_offset = start.utcoffset()
    last_offset = last.utcoffset()
    if start_offset is None or last_offset is None:
        raise ValueError("timezone has no UTC offset")
    local_duration = last.replace(tzinfo=None) - start.replace(tzinfo=None)
    duration = local_duration - (last_offset - start_offset)
    return int(duration.total_seconds() // 3600) + 1


def _numeric_bounds(values: Iterable[Decimal]) -> tuple[int, int]:
    highest = 0
    lowest = 0
    for value in values:
        exponent = value.as_tuple().exponent
        if not isinstance(exponent, int):
            raise ValueError("calculation values must be finite")
        if value:
            highest = max(highest, value.adjusted())
            lowest = min(lowest, exponent)
    return highest, lowest


def _working_precision(
    reference: ReferenceData, readings: list[Reading], subscriptions: list[Subscription]
) -> int:
    usage_high, usage_low = _numeric_bounds(reading.kwh for reading in readings)
    price_high, price_low = _numeric_bounds(
        chain(
            (price.price_per_kwh for price in reference.prices),
            (
                subscription.fixed_price_per_kwh
                for subscription in subscriptions
                if subscription.fixed_price_per_kwh is not None
            ),
        )
    )
    fee_high, fee_low = _numeric_bounds(item.monthly_fee for item in subscriptions)
    count = max(len(readings), len(reference.prices), len(subscriptions), 31)
    carry_digits = len(str(count))
    highest = max(
        usage_high + carry_digits,
        usage_high + price_high + 1 + carry_digits,
        price_high + carry_digits,
        fee_high + 2 + carry_digits,
        0,
    )
    lowest = min(usage_low, usage_low + price_low, price_low, fee_low, -6)
    # Allow for carries and terminating day/hour divisors before final rounding.
    return max(28, highest - lowest + count.bit_length() + 3)


def prorate_fee(month: date, subscriptions: list[Subscription]) -> Decimal:
    """Calculate the unrounded subscription fee for a local month.

    Args:
        month: First day of the local month.
        subscriptions: This home's normalized subscription periods.

    Returns:
        Sum of each fee prorated by its subscribed local days.

    Raises:
        ValueError: If month is not its first day.
    """
    end = _next_month(month)
    days_in_month = Decimal((end - month).days)
    fee_high, fee_low = _numeric_bounds(item.monthly_fee for item in subscriptions)
    count = max(len(subscriptions), 31)
    precision = (
        fee_high + 2 + len(str(count)) - min(fee_low, -2) + count.bit_length() + 3
    )
    with localcontext() as context:
        context.prec = max(context.prec, precision)
        weighted_fee = Decimal(0)
        for subscription in subscriptions:
            start = max(month, subscription.started_at)
            stop = min(end, subscription.ended_at or end)
            days = max((stop - start).days, 0)
            weighted_fee += subscription.monthly_fee * Decimal(days)
        return weighted_fee / days_in_month


def calculate_status(
    month: date,
    timezone: str,
    now: datetime,
    previous_status: str | None,
    values_changed: bool,
) -> str:
    """Determine finality at the local cutoff and preserve restatements.

    Args:
        month: First day of the local month.
        timezone: IANA timezone of the home.
        now: Time at which the job runs, with a timezone.
        previous_status: Previously published status, if any.
        values_changed: Whether published calculation values changed.

    Returns:
        Provisional, final, or restated status.

    Raises:
        ValueError: If the month, timestamp, or previous status is invalid.
    """
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    if previous_status not in {None, "provisional", "final", "restated"}:
        raise ValueError("invalid previous summary status")
    if previous_status == "restated":
        return "restated"
    if previous_status == "final":
        return "restated" if values_changed else "final"
    cutoff = _next_month(month) + timedelta(days=30)
    return (
        "final"
        if now.astimezone(ZoneInfo(timezone)).date() >= cutoff
        else "provisional"
    )


def _overlaps_month(start: date, end: date | None, month: date) -> bool:
    return start < _next_month(month) and (end is None or end > month)


def _round(value: Decimal, precision: Decimal) -> Decimal:
    return value.quantize(precision, rounding=ROUND_HALF_UP)


def calculate_month(
    home_id: str,
    month: date,
    reference: ReferenceData,
    readings: list[Reading],
    now: datetime,
) -> MonthlySummary:
    """Calculate one home's summary from its available hourly data.

    Args:
        home_id: Home whose month is being calculated.
        month: First day of the local month.
        reference: Normalized home, subscription, and price records.
        readings: Clean hourly readings, possibly for multiple homes.
        now: Time used to calculate finality.

    Returns:
        Summary values rounded only after summing unrounded components.

    Raises:
        ValueError: If the home or its fixed price is invalid.
    """
    subscriptions = reference.subscriptions_by_home.get(home_id, [])
    with localcontext() as context:
        context.prec = max(
            context.prec, _working_precision(reference, readings, subscriptions)
        )
        return _calculate_month(home_id, month, reference, readings, now)


def _calculate_month(
    home_id: str,
    month: date,
    reference: ReferenceData,
    readings: list[Reading],
    now: datetime,
) -> MonthlySummary:
    home_periods = reference.homes_by_id.get(home_id)
    if not home_periods:
        raise ValueError("unknown home")
    home = home_periods[0]
    subscriptions = reference.subscriptions_by_home.get(home_id, [])
    tariff_types = {
        subscription.tariff_type
        for subscription in subscriptions
        if _overlaps_month(subscription.started_at, subscription.ended_at, month)
    }
    tariff = (
        "none"
        if not tariff_types
        else tariff_types.pop()
        if len(tariff_types) == 1
        else "mixed"
    )
    start, end = _utc_bounds(month, home.timezone)
    readings_by_hour = {
        reading.hour_utc: reading
        for reading in readings
        if reading.home_id == home_id and start <= reading.hour_utc < end
    }

    consumption = Decimal(0)
    energy = Decimal(0)
    price_sum = Decimal(0)
    price_count = 0
    consumption_hours = 0
    priced_hours = 0
    priced_readings = 0
    subscribed_readings = 0
    unsubscribed_hours = 0
    hour = start
    while hour < end:
        day = hour.astimezone(ZoneInfo(home.timezone)).date()
        period = next(
            (
                item
                for item in home_periods
                if active_on(item.valid_from, item.valid_to, day)
            ),
            None,
        )
        subscription = next(
            (
                item
                for item in subscriptions
                if active_on(item.started_at, item.ended_at, day)
            ),
            None,
        )
        spot = (
            reference.prices_by_key.get((period.price_area, hour))
            if period is not None
            else None
        )
        if spot is not None:
            price_sum += spot.price_per_kwh
            price_count += 1
        if subscription is None:
            unsubscribed_hours += 1
        elif subscription.tariff_type == "fixed":
            if subscription.fixed_price_per_kwh is None:
                raise ValueError("fixed subscription has no price")
            priced_hours += 1
        reading = readings_by_hour.get(hour)
        if reading is not None:
            consumption_hours += 1
            consumption += reading.kwh
            if subscription is not None:
                subscribed_readings += 1
                if subscription.tariff_type == "fixed":
                    if subscription.fixed_price_per_kwh is None:
                        raise ValueError("fixed subscription has no price")
                    energy += reading.kwh * subscription.fixed_price_per_kwh
                    priced_readings += 1
                elif spot is not None:
                    energy += reading.kwh * spot.price_per_kwh
                    priced_hours += 1
                    priced_readings += 1
        hour += timedelta(hours=1)

    expected = expected_hours(month, home.timezone)
    if consumption_hours == 0:
        completeness = "none_available"
    elif consumption_hours == expected and priced_readings == subscribed_readings:
        completeness = "complete"
    else:
        completeness = "partial"
    energy_known = consumption_hours > 0 and (
        subscribed_readings == 0 or priced_readings > 0
    )
    fee = prorate_fee(month, subscriptions)
    return MonthlySummary(
        home_id=home_id,
        month=month,
        timezone=home.timezone,
        currency=COUNTRY_CURRENCIES[home.country],
        tariff_type=tariff,
        consumption_kwh=consumption if consumption_hours else None,
        energy_cost=_round(energy, MONEY_PRECISION) if energy_known else None,
        monthly_fee=_round(fee, MONEY_PRECISION),
        total_cost=_round(energy + fee, MONEY_PRECISION) if energy_known else None,
        average_spot_price=(
            _round(price_sum / Decimal(price_count), PRICE_PRECISION)
            if price_count
            else None
        ),
        expected_hours=expected,
        hours_with_consumption=consumption_hours,
        hours_with_price=priced_hours,
        unsubscribed_hours=unsubscribed_hours,
        completeness_status=completeness,
        status=calculate_status(month, home.timezone, now, None, False),
    )


def calculate_summaries(
    reference: ReferenceData, readings: list[Reading], now: datetime
) -> list[MonthlySummary]:
    """Calculate all home-months represented by the complete snapshot.

    Args:
        reference: Normalized reference data.
        readings: Clean readings from the snapshot.
        now: Time used to calculate finality.

    Returns:
        A summary for each represented month in each active home period.
    """
    readings_by_home: dict[str, list[Reading]] = {}
    months: set[date] = set()
    for reading in readings:
        readings_by_home.setdefault(reading.home_id, []).append(reading)
        zone = ZoneInfo(reference.homes_by_id[reading.home_id][0].timezone)
        local = reading.hour_utc.astimezone(zone)
        months.add(date(local.year, local.month, 1))
    for price in reference.prices:
        zone = ZoneInfo(COUNTRY_TIMEZONES[price.price_area[:2]])
        local = price.hour_utc.astimezone(zone)
        months.add(date(local.year, local.month, 1))
    summaries = []
    for home_id, home_periods in reference.homes_by_id.items():
        for month in sorted(months):
            if any(
                _overlaps_month(home.valid_from, home.valid_to, month)
                for home in home_periods
            ):
                summaries.append(
                    calculate_month(
                        home_id,
                        month,
                        reference,
                        readings_by_home.get(home_id, []),
                        now,
                    )
                )
    return summaries
