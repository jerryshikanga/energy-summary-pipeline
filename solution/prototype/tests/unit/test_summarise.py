"""Tests for local-month calculations and finality."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from energy_summary.pipeline.readings import Reading
from energy_summary.pipeline.reference import (
    Home,
    ReferenceData,
    SpotPrice,
    Subscription,
)
from energy_summary.pipeline.summarise import (
    calculate_month,
    calculate_status,
    expected_hours,
    prorate_fee,
)

ZONE = ZoneInfo("Europe/Stockholm")
NOW = datetime(2026, 11, 15, tzinfo=UTC)
SEPTEMBER = date(2026, 9, 1)


def _home(area: str = "SE3", start: date = date(2020, 1, 1)) -> Home:
    return Home("home_006", "SE", area, ZONE.key, start, None)


def _subscription(
    tariff: str = "dynamic",
    end: date | None = None,
    fee: str = "59",
    fixed_price: str | None = None,
) -> Subscription:
    fixed = Decimal(fixed_price) if fixed_price is not None else None
    return Subscription(
        "sub_001",
        "home_006",
        tariff,
        Decimal(fee),
        fixed,
        fixed,
        "SEK",
        date(2020, 1, 1),
        end,
    )


def _reading(local: datetime, value: str = "1") -> Reading:
    hour = local.replace(tzinfo=ZONE).astimezone(UTC)
    amount = Decimal(value)
    return Reading(
        "home_006",
        hour,
        local,
        amount,
        amount,
        "pulse",
        hour + timedelta(hours=6),
        (),
    )


def _price(area: str, reading: Reading, price: str) -> SpotPrice:
    amount = Decimal(price)
    return SpotPrice(
        area,
        reading.hour_utc,
        amount * 100,
        "ore/kWh",
        False,
        amount,
        "SEK",
    )


def test_fee_proration_counts_nine_subscribed_days() -> None:
    """The exclusive September 10 end produces the agreed 17.70 fee."""
    subscriptions = [_subscription(end=date(2026, 9, 10))]

    fee = prorate_fee(SEPTEMBER, subscriptions)

    assert fee == Decimal("17.70")


def test_price_area_is_selected_for_each_hour() -> None:
    """home_006 uses SE3 before the move and SE4 starting September 15."""
    homes = [
        Home("home_006", "SE", "SE3", ZONE.key, date(2020, 1, 1), date(2026, 9, 15)),
        _home("SE4", date(2026, 9, 15)),
    ]
    readings = [
        _reading(datetime(2026, 9, 14, 23)),
        _reading(datetime(2026, 9, 15, 0)),
    ]
    prices = [
        _price("SE3", readings[0], "1"),
        _price("SE4", readings[1], "3"),
    ]
    reference = ReferenceData(homes, [_subscription()], prices)

    summary = calculate_month("home_006", SEPTEMBER, reference, readings, NOW)

    assert summary.energy_cost == Decimal("4.00")
    assert summary.average_spot_price == Decimal("2.000000")
    assert summary.hours_with_price == 2


def test_unsubscribed_hours_count_in_usage_but_not_cost() -> None:
    """Usage after the exclusive end is not billed for energy."""
    readings = [
        _reading(datetime(2026, 9, 9, 23), "1"),
        _reading(datetime(2026, 9, 10, 0), "2"),
    ]
    prices = [_price("SE3", item, "1") for item in readings]
    reference = ReferenceData([_home()], [_subscription(end=date(2026, 9, 10))], prices)

    summary = calculate_month("home_006", SEPTEMBER, reference, readings, NOW)

    assert summary.consumption_kwh == Decimal("3")
    assert summary.energy_cost == Decimal("1.00")
    assert summary.monthly_fee == Decimal("17.70")
    assert summary.unsubscribed_hours == 504
    assert summary.hours_with_price == 1


def test_completeness_covers_complete_partial_and_no_readings() -> None:
    """Fixed-price data can be complete without any spot prices."""
    month = date(2026, 8, 1)
    first = datetime(2026, 8, 1)
    readings = [_reading(first + timedelta(hours=hour)) for hour in range(744)]
    reference = ReferenceData(
        [_home()], [_subscription("fixed", fixed_price="0.5")], []
    )

    complete = calculate_month("home_006", month, reference, readings, NOW)
    partial = calculate_month("home_006", month, reference, readings[:-1], NOW)
    none = calculate_month("home_006", month, reference, [], NOW)

    assert complete.completeness_status == "complete"
    assert complete.hours_with_price == 744
    assert partial.completeness_status == "partial"
    assert partial.hours_with_consumption == 743
    assert none.completeness_status == "none_available"
    assert none.consumption_kwh is None
    assert none.energy_cost is None
    assert none.total_cost is None
    assert none.monthly_fee == Decimal("59.00")


def test_fixed_price_hours_count_even_when_readings_are_missing() -> None:
    """Fixed subscription hours have a known price without meter readings."""
    month = date(2026, 8, 1)
    reference = ReferenceData(
        [_home()], [_subscription("fixed", fixed_price="0.5")], []
    )

    partial = calculate_month(
        "home_006", month, reference, [_reading(datetime(2026, 8, 1))], NOW
    )
    none = calculate_month("home_006", month, reference, [], NOW)

    assert partial.completeness_status == "partial"
    assert partial.hours_with_price == 744
    assert none.completeness_status == "none_available"
    assert none.hours_with_price == 744
    assert none.energy_cost is None


def test_fixed_coverage_does_not_make_an_unpriced_dynamic_reading_known() -> None:
    """Fixed hours without readings cannot supply a missing dynamic price."""
    month = date(2026, 8, 1)
    fixed = replace(
        _subscription("fixed", fixed_price="0.5"),
        started_at=month,
        ended_at=date(2026, 8, 2),
    )
    dynamic = replace(
        _subscription(), subscription_id="sub_002", started_at=date(2026, 8, 2)
    )
    reference = ReferenceData([_home()], [fixed, dynamic], [])

    summary = calculate_month(
        "home_006", month, reference, [_reading(datetime(2026, 8, 2))], NOW
    )

    assert summary.hours_with_price == 24
    assert summary.energy_cost is None
    assert summary.total_cost is None
    assert summary.completeness_status == "partial"


def test_missing_dynamic_price_makes_an_otherwise_complete_month_partial() -> None:
    """A missing required spot price must not be interpreted as zero."""
    month = date(2026, 8, 1)
    readings = [
        _reading(datetime(2026, 8, 1) + timedelta(hours=hour)) for hour in range(744)
    ]
    prices = [_price("SE3", item, "1") for item in readings[:-1]]
    reference = ReferenceData([_home()], [_subscription()], prices)

    summary = calculate_month("home_006", month, reference, readings, NOW)

    assert summary.completeness_status == "partial"
    assert summary.hours_with_consumption == 744
    assert summary.hours_with_price == 743
    assert summary.energy_cost == Decimal("743.00")


def test_missing_all_required_prices_does_not_create_zero_energy_cost() -> None:
    """A charge that cannot be calculated is unknown rather than zero."""
    readings = [_reading(datetime(2026, 9, 1))]
    reference = ReferenceData([_home()], [_subscription()], [])

    summary = calculate_month("home_006", SEPTEMBER, reference, readings, NOW)

    assert summary.completeness_status == "partial"
    assert summary.energy_cost is None
    assert summary.total_cost is None
    assert summary.monthly_fee == Decimal("59.00")


def test_unsubscribed_hours_do_not_make_a_complete_month_partial() -> None:
    """No price is required for hours with no subscription."""
    month = date(2026, 8, 1)
    readings = [
        _reading(datetime(2026, 8, 1) + timedelta(hours=hour)) for hour in range(744)
    ]
    reference = ReferenceData([_home()], [], [])

    summary = calculate_month("home_006", month, reference, readings, NOW)

    assert summary.completeness_status == "complete"
    assert summary.unsubscribed_hours == 744
    assert summary.energy_cost == Decimal("0.00")
    assert summary.monthly_fee == Decimal("0.00")


def test_large_consumption_is_summed_without_truncating_decimal_digits() -> None:
    """Unsubscribed usage has no artificial upper limit or precision loss."""
    readings = [
        _reading(datetime(2026, 9, 1), "123456789012345678901234567890.123"),
        _reading(datetime(2026, 9, 1, 1), "0.001"),
    ]
    reference = ReferenceData([_home()], [], [])

    summary = calculate_month("home_006", SEPTEMBER, reference, readings, NOW)

    assert summary.consumption_kwh == Decimal("123456789012345678901234567890.124")
    assert summary.energy_cost == Decimal("0.00")


def test_large_reading_and_small_price_round_from_the_exact_product() -> None:
    """A large reading just below a half-cent charge must round down."""
    readings = [_reading(datetime(2026, 9, 1), "499999999999999999999999999999.9")]
    reference = ReferenceData(
        [_home()],
        [
            _subscription(
                "fixed", fee="0", fixed_price="0.00000000000000000000000000000001"
            )
        ],
        [],
    )

    summary = calculate_month("home_006", SEPTEMBER, reference, readings, NOW)

    assert summary.energy_cost == Decimal("0.00")
    assert summary.total_cost == Decimal("0.00")


@pytest.mark.parametrize(
    ("month", "expected"),
    [
        (date(2026, 8, 1), 744),
        (date(2026, 9, 1), 720),
        (date(2026, 10, 1), 745),
        (date(2026, 3, 1), 743),
    ],
)
def test_expected_hours_follow_the_local_calendar(month: date, expected: int) -> None:
    """Clock changes change the number of real hours in a local month."""
    assert expected_hours(month, ZONE.key) == expected


def test_half_up_total_uses_unrounded_components() -> None:
    """The rounded total can differ from the displayed component sum."""
    readings = [_reading(datetime(2026, 9, 1))]
    reference = ReferenceData(
        [_home()], [_subscription("fixed", fee="0.005", fixed_price="0.005")], []
    )

    summary = calculate_month("home_006", SEPTEMBER, reference, readings, NOW)

    assert summary.energy_cost == Decimal("0.01")
    assert summary.monthly_fee == Decimal("0.01")
    assert summary.total_cost == Decimal("0.01")


def test_multiple_prorated_fees_round_an_exact_half_up() -> None:
    """Recurring proration fractions must not round an exact half cent down."""
    base = _subscription("fixed", fee="0.01", fixed_price="0")
    subscriptions = [
        replace(
            base,
            subscription_id="sub_1",
            started_at=SEPTEMBER,
            ended_at=date(2026, 9, 2),
        ),
        replace(
            base,
            subscription_id="sub_2",
            started_at=date(2026, 9, 2),
            ended_at=date(2026, 9, 9),
        ),
        replace(
            base,
            subscription_id="sub_3",
            started_at=date(2026, 9, 9),
            ended_at=date(2026, 9, 16),
        ),
    ]
    reference = ReferenceData([_home()], subscriptions, [])

    summary = calculate_month(
        "home_006", SEPTEMBER, reference, [_reading(datetime(2026, 9, 1))], NOW
    )

    assert summary.monthly_fee == Decimal("0.01")
    assert summary.total_cost == Decimal("0.01")


def test_finality_cutoff_and_restatement() -> None:
    """August finalizes at October 1 local midnight; later changes restate."""
    month = date(2026, 8, 1)
    before = datetime(2026, 9, 30, 21, 59, tzinfo=UTC)
    cutoff = datetime(2026, 9, 30, 22, tzinfo=UTC)

    assert calculate_status(month, ZONE.key, before, None, False) == "provisional"
    assert calculate_status(month, ZONE.key, cutoff, "provisional", False) == "final"
    assert calculate_status(month, ZONE.key, cutoff, "final", True) == "restated"
    assert calculate_status(month, ZONE.key, cutoff, "restated", False) == "restated"
