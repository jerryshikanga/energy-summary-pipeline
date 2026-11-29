"""Normalize homes, subscriptions, and spot prices."""

from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal

from energy_summary.pipeline.load import (
    RejectedRow,
    RowError,
    SourceRow,
    decimal_value,
    required,
    scale_down,
)

COUNTRY_TIMEZONES = {"SE": "Europe/Stockholm", "NO": "Europe/Oslo"}
COUNTRY_CURRENCIES = {"SE": "SEK", "NO": "NOK"}
COUNTRY_UNITS = {"SE": "ore/kWh", "NO": "NOK/MWh"}
COUNTRY_PRICE_DECIMALS = {"SE": 2, "NO": 3}


@dataclass(frozen=True, slots=True)
class Home:
    """A normalized effective-dated home period."""

    home_id: str
    country: str
    price_area: str
    timezone: str
    valid_from: date
    valid_to: date | None


@dataclass(frozen=True, slots=True)
class Subscription:
    """A normalized effective-dated subscription."""

    subscription_id: str
    home_id: str
    tariff_type: str
    monthly_fee: Decimal
    fixed_price_original: Decimal | None
    fixed_price_per_kwh: Decimal | None
    currency: str
    started_at: date
    ended_at: date | None


@dataclass(frozen=True, slots=True)
class SpotPrice:
    """An hourly spot price with original and normalized units."""

    price_area: str
    hour_utc: datetime
    price_original: Decimal
    unit_original: str
    unit_inferred: bool
    price_per_kwh: Decimal
    currency: str


@dataclass(slots=True)
class ReferenceData:
    """Normalized reference rows and lookup indexes for calculation."""

    homes: list[Home]
    subscriptions: list[Subscription]
    prices: list[SpotPrice]
    homes_by_id: dict[str, list[Home]] = field(init=False, repr=False)
    subscriptions_by_home: dict[str, list[Subscription]] = field(init=False, repr=False)
    prices_by_key: dict[tuple[str, datetime], SpotPrice] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self.homes_by_id = {}
        self.subscriptions_by_home = {}
        for home in self.homes:
            self.homes_by_id.setdefault(home.home_id, []).append(home)
        for subscription in self.subscriptions:
            self.subscriptions_by_home.setdefault(subscription.home_id, []).append(
                subscription
            )
        for home_periods in self.homes_by_id.values():
            home_periods.sort(key=lambda home: home.valid_from)
        for subscription_periods in self.subscriptions_by_home.values():
            subscription_periods.sort(key=lambda subscription: subscription.started_at)
        self.prices_by_key = {
            (price.price_area, price.hour_utc): price for price in self.prices
        }


def active_on(start: date, end: date | None, day: date) -> bool:
    """Test an inclusive-start, exclusive-end effective period.

    Args:
        start: Inclusive first date.
        end: Exclusive last date, or None for an open period.
        day: Local date to check.

    Returns:
        Whether the period contains the given day.
    """
    return start <= day and (end is None or day < end)


def _period(row: SourceRow, start_name: str, end_name: str) -> tuple[date, date | None]:
    start = date.fromisoformat(required(row, start_name))
    end_text = row.values.get(end_name, "").strip()
    end = date.fromisoformat(end_text) if end_text else None
    if end is not None and end <= start:
        raise RowError("invalid_effective_period")
    return start, end


def _utc_hour(value: str) -> datetime:
    timestamp = datetime.fromisoformat(value)
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise RowError("missing_timezone")
    timestamp = timestamp.astimezone(UTC)
    if timestamp.minute or timestamp.second or timestamp.microsecond:
        raise RowError("not_an_hour")
    return timestamp


def _reason(error: ValueError, fallback: str) -> str:
    return str(error) if isinstance(error, RowError) else fallback


def normalize_homes(rows: list[SourceRow]) -> tuple[list[Home], list[RejectedRow]]:
    """Normalize home periods and reject unsupported country changes.

    Args:
        rows: Home CSV rows.

    Returns:
        Normalized home periods and rejected source rows.
    """
    homes: dict[tuple[str, date], Home] = {}
    countries: dict[str, str] = {}
    rejected = []
    for row in rows:
        try:
            home_id = required(row, "home_id")
            country = required(row, "country")
            area = required(row, "price_area")
            if country not in COUNTRY_TIMEZONES or not area.startswith(country):
                raise RowError("invalid_country_or_area")
            start, end = _period(row, "valid_from", "valid_to")
            if home_id in countries and countries[home_id] != country:
                raise RowError("country_changed")
            countries[home_id] = country
            home = Home(home_id, country, area, COUNTRY_TIMEZONES[country], start, end)
            homes[(home_id, start)] = home
        except ValueError as error:
            rejected.append(row.reject(_reason(error, "invalid_home")))
    return list(homes.values()), rejected


def normalize_subscriptions(
    rows: list[SourceRow], homes: list[Home]
) -> tuple[list[Subscription], list[RejectedRow]]:
    """Normalize subscriptions, currency, dates, and fixed prices.

    Args:
        rows: Subscription CSV rows.
        homes: Valid normalized home periods.

    Returns:
        Normalized subscriptions and rejected source rows.
    """
    countries = {home.home_id: home.country for home in homes}
    subscriptions: dict[str, Subscription] = {}
    rejected = []
    for row in rows:
        try:
            subscription_id = required(row, "subscription_id")
            home_id = required(row, "home_id")
            if home_id not in countries:
                raise RowError("unknown_home")
            country = countries[home_id]
            currency = required(row, "currency")
            if currency != COUNTRY_CURRENCIES[country]:
                raise RowError("currency_mismatch")
            tariff = required(row, "tariff_type")
            if tariff not in {"dynamic", "fixed"}:
                raise RowError("invalid_tariff_type")
            fee = decimal_value(required(row, "monthly_fee"))
            if fee < 0:
                raise RowError("invalid_monthly_fee")
            original_text = row.values.get("fixed_price", "").strip()
            if (tariff == "fixed") != bool(original_text):
                raise RowError("invalid_fixed_price")
            original = decimal_value(original_text) if original_text else None
            price = (
                scale_down(original, COUNTRY_PRICE_DECIMALS[country])
                if original is not None
                else None
            )
            start, end = _period(row, "started_at", "ended_at")
            subscriptions[subscription_id] = Subscription(
                subscription_id,
                home_id,
                tariff,
                fee,
                original,
                price,
                currency,
                start,
                end,
            )
        except ValueError as error:
            rejected.append(row.reject(_reason(error, "invalid_subscription")))
    return list(subscriptions.values()), rejected


def normalize_prices(
    rows: list[SourceRow],
) -> tuple[list[SpotPrice], list[RejectedRow]]:
    """Infer missing price units and convert prices to currency per kWh.

    Args:
        rows: Spot-price CSV rows.

    Returns:
        The last valid price for each area and hour, and rejected rows.
    """
    prices: dict[tuple[str, datetime], SpotPrice] = {}
    rejected = []
    for row in rows:
        try:
            area = required(row, "price_area")
            country = area[:2]
            if country not in COUNTRY_CURRENCIES:
                raise RowError("invalid_price_area")
            currency = required(row, "currency")
            if currency != COUNTRY_CURRENCIES[country]:
                raise RowError("currency_mismatch")
            original_unit = row.values.get("unit", "")
            normalized_unit = original_unit.strip()
            unit = normalized_unit or COUNTRY_UNITS[country]
            if unit != COUNTRY_UNITS[country]:
                raise RowError("unsupported_price_unit")
            original = decimal_value(required(row, "price"))
            hour = _utc_hour(required(row, "hour_utc"))
            prices[(area, hour)] = SpotPrice(
                area,
                hour,
                original,
                original_unit,
                not normalized_unit,
                scale_down(original, COUNTRY_PRICE_DECIMALS[country]),
                currency,
            )
        except ValueError as error:
            rejected.append(row.reject(_reason(error, "invalid_price")))
    return list(prices.values()), rejected
