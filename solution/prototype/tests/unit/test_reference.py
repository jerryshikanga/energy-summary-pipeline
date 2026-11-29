"""Tests for reference-data normalization and effective dates."""

from datetime import date
from decimal import Decimal

import pytest

from energy_summary.pipeline.load import SourceRow
from energy_summary.pipeline.reference import (
    active_on,
    normalize_homes,
    normalize_prices,
    normalize_subscriptions,
)


def _home_row(country: str, area: str, start: str, line: int) -> SourceRow:
    return SourceRow(
        "homes.csv",
        line,
        {
            "home_id": "home_001",
            "country": country,
            "price_area": area,
            "valid_from": start,
            "valid_to": "",
        },
    )


@pytest.mark.parametrize(
    "case",
    [
        ("SE3", "SEK", "74.50", "", "0.745", True),
        ("SE4", "SEK", "74.50", "ore/kWh", "0.745", False),
        ("SE4", "SEK", "74.50", " ore/kWh ", "0.745", False),
        ("SE3", "SEK", "74.50", "  ", "0.745", True),
        (
            "SE3",
            "SEK",
            "123456789012345678901234567890123",
            "ore/kWh",
            "1234567890123456789012345678901.23",
            False,
        ),
        ("NO5", "NOK", "620.00", "", "0.620", True),
        ("NO1", "NOK", "620.00", "NOK/MWh", "0.620", False),
    ],
)
def test_spot_price_units_are_inferred_and_converted(
    case: tuple[str, str, str, str, str, bool],
) -> None:
    """Prices are stored per kWh, preserving whether the unit was inferred."""
    area, currency, value, unit, expected, inferred = case
    row = SourceRow(
        "spot_prices.csv",
        2,
        {
            "price_area": area,
            "hour_utc": "2026-09-01T00:00:00Z",
            "price": value,
            "currency": currency,
            "unit": unit,
        },
    )

    prices, rejected = normalize_prices([row])

    assert rejected == []
    assert prices[0].price_per_kwh == Decimal(expected)
    assert prices[0].unit_original == unit
    assert prices[0].unit_inferred is inferred


def test_wrong_country_price_unit_is_rejected() -> None:
    """A supplied unit inconsistent with its area's country is flagged."""
    row = SourceRow(
        "spot_prices.csv",
        2,
        {
            "price_area": "SE3",
            "hour_utc": "2026-09-01T00:00:00Z",
            "price": "74.50",
            "currency": "SEK",
            "unit": "NOK/MWh",
        },
    )

    prices, rejected = normalize_prices([row])

    assert prices == []
    assert len(rejected) == 1


@pytest.mark.parametrize(
    ("country", "area", "currency", "original", "expected"),
    [
        ("SE", "SE3", "SEK", "74.50", "0.745"),
        ("NO", "NO1", "NOK", "620.00", "0.620"),
    ],
)
def test_fixed_price_uses_the_countrys_spot_price_unit(
    country: str, area: str, currency: str, original: str, expected: str
) -> None:
    """Fixed prices are converted using the agreed country-specific units."""
    homes, home_rejected = normalize_homes([_home_row(country, area, "2020-01-01", 2)])
    row = SourceRow(
        "subscriptions.csv",
        2,
        {
            "subscription_id": "sub_001",
            "home_id": "home_001",
            "started_at": "2020-01-01",
            "ended_at": "",
            "tariff_type": "fixed",
            "monthly_fee": "59",
            "fixed_price": original,
            "currency": currency,
        },
    )

    subscriptions, rejected = normalize_subscriptions([row], homes)

    assert home_rejected == []
    assert rejected == []
    assert subscriptions[0].fixed_price_original == Decimal(original)
    assert subscriptions[0].fixed_price_per_kwh == Decimal(expected)


def test_effective_dates_are_inclusive_at_start_and_exclusive_at_end() -> None:
    """The end date itself is not part of an effective period."""
    start = date(2026, 9, 1)
    end = date(2026, 9, 10)

    assert not active_on(start, end, date(2026, 8, 31))
    assert active_on(start, end, start)
    assert active_on(start, end, date(2026, 9, 9))
    assert not active_on(start, end, end)


def test_home_country_cannot_change() -> None:
    """A later period in another country is rejected under A14."""
    rows = [
        _home_row("SE", "SE3", "2020-01-01", 2),
        _home_row("NO", "NO1", "2026-01-01", 3),
    ]

    homes, rejected = normalize_homes(rows)

    assert len(homes) == 1
    assert homes[0].timezone == "Europe/Stockholm"
    assert [item.reason for item in rejected] == ["country_changed"]


def test_duplicate_price_key_keeps_last_valid_row() -> None:
    """The last processed price for a key wins within a snapshot."""
    first = SourceRow(
        "spot_prices.csv",
        2,
        {
            "price_area": "SE3",
            "hour_utc": "2026-09-01T00:00:00Z",
            "price": "50",
            "currency": "SEK",
            "unit": "ore/kWh",
        },
    )
    second = SourceRow(first.source_file, 3, {**first.values, "price": "75"})

    prices, rejected = normalize_prices([first, second])

    assert rejected == []
    assert len(prices) == 1
    assert prices[0].price_per_kwh == Decimal("0.75")
