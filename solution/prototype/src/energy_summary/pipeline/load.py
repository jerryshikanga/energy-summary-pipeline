"""Load and validate complete CSV snapshots before touching the database."""

import csv
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

REQUIRED_COLUMNS: dict[str, tuple[str, ...]] = {
    "homes.csv": ("home_id", "country", "price_area", "valid_from", "valid_to"),
    "subscriptions.csv": (
        "subscription_id",
        "home_id",
        "started_at",
        "ended_at",
        "tariff_type",
        "monthly_fee",
        "fixed_price",
        "currency",
    ),
    "spot_prices.csv": ("price_area", "hour_utc", "price", "currency", "unit"),
    "meter_readings.csv": (
        "home_id",
        "measured_at_local",
        "kwh",
        "source",
        "ingested_at_utc",
    ),
}


class InputError(ValueError):
    """A snapshot is incomplete or cannot be read safely."""


class RowError(ValueError):
    """A source row cannot be normalized; its message is a rejection reason."""


@dataclass(frozen=True, slots=True)
class RejectedRow:
    """A rejected source row and its audit information."""

    source_file: str
    line_number: int
    reason: str
    raw_row: dict[str, str]


@dataclass(frozen=True, slots=True)
class SourceRow:
    """A CSV row with its original source location."""

    source_file: str
    line_number: int
    values: dict[str, str]
    malformed: bool = False

    def reject(self, reason: str) -> RejectedRow:
        """Build an audit record for this row.

        Args:
            reason: Machine-readable explanation of the rejection.

        Returns:
            The rejected row and its original values.
        """
        return RejectedRow(self.source_file, self.line_number, reason, self.values)


@dataclass(frozen=True, slots=True)
class SnapshotRows:
    """The source rows from all four files in one complete snapshot."""

    homes: list[SourceRow]
    subscriptions: list[SourceRow]
    prices: list[SourceRow]
    readings: list[SourceRow]

    @property
    def rows_read(self) -> int:
        """Return the number of input rows, excluding CSV headers."""
        return sum(
            len(rows)
            for rows in (self.homes, self.subscriptions, self.prices, self.readings)
        )


def check_inputs(data_path: Path) -> None:
    """Check that all required files exist and contain bytes.

    Args:
        data_path: Directory containing the complete snapshot.

    Raises:
        InputError: If a required file is missing or empty.
        OSError: If a file cannot be inspected.
    """
    for name in REQUIRED_COLUMNS:
        path = data_path / name
        if not path.is_file():
            raise InputError(f"missing input file: {name}")
        if path.stat().st_size == 0:
            raise InputError(f"empty input file: {name}")


def _read_csv(path: Path, columns: tuple[str, ...]) -> list[SourceRow]:
    with path.open(newline="", encoding="utf-8-sig") as file:
        reader = csv.reader(file, strict=True)
        try:
            header = next(reader, None)
            if header is None or len(header) != len(set(header)):
                raise InputError(f"invalid header in {path.name}")
            if not set(columns).issubset(header):
                raise InputError(f"missing required columns in {path.name}")
            result = []
            for values in reader:
                if not values:
                    continue
                raw = dict(zip(header, values, strict=False))
                if len(values) > len(header):
                    raw["__extra_fields__"] = ",".join(values[len(header) :])
                result.append(
                    SourceRow(
                        path.name, reader.line_num, raw, len(values) != len(header)
                    )
                )
        except csv.Error as error:
            raise InputError(f"invalid CSV in {path.name}") from error
    if not result:
        raise InputError(f"empty input file: {path.name} has no data rows")
    return result


def read_snapshot(data_path: Path) -> SnapshotRows:
    """Read a complete snapshot before any database operation.

    Args:
        data_path: Directory containing the required CSV files.

    Returns:
        All source rows with file names and line numbers.

    Raises:
        InputError: If a file is missing, empty, or has an invalid CSV header.
        OSError: If a file cannot be read.
    """
    check_inputs(data_path)
    rows = {
        name: _read_csv(data_path / name, columns)
        for name, columns in REQUIRED_COLUMNS.items()
    }
    return SnapshotRows(
        rows["homes.csv"],
        rows["subscriptions.csv"],
        rows["spot_prices.csv"],
        rows["meter_readings.csv"],
    )


def required(row: SourceRow, name: str) -> str:
    """Extract a required field from a well-formed row.

    Args:
        row: Source CSV row.
        name: Required column name.

    Returns:
        The trimmed field value.

    Raises:
        RowError: If the row shape or required value is invalid.
    """
    if row.malformed:
        raise RowError("malformed_row")
    value = row.values.get(name, "").strip()
    if not value:
        raise RowError(f"missing_{name}")
    return value


def decimal_value(value: str) -> Decimal:
    """Parse a finite decimal value without introducing floating point.

    Args:
        value: Source decimal text.

    Returns:
        The exact finite decimal.

    Raises:
        RowError: If the value is malformed or non-finite.
    """
    try:
        result = Decimal(value)
    except InvalidOperation as error:
        raise RowError("invalid_decimal") from error
    if not result.is_finite():
        raise RowError("invalid_decimal")
    return result


def scale_down(value: Decimal, decimal_places: int) -> Decimal:
    """Divide a finite decimal by a power of ten without context rounding.

    Args:
        value: Finite source value.
        decimal_places: Number of decimal places to shift.

    Returns:
        The exact scaled value.

    Raises:
        ValueError: If the value is not finite.
    """
    parts = value.as_tuple()
    if not isinstance(parts.exponent, int):
        raise ValueError("value must be finite")
    return Decimal((parts.sign, parts.digits, parts.exponent - decimal_places))
