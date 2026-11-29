"""Tests for validation, daylight-saving handling, and reading versions."""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from energy_summary.pipeline.load import SourceRow
from energy_summary.pipeline.readings import clean_readings
from energy_summary.pipeline.reference import Home

HOME = Home(
    home_id="home_001",
    country="SE",
    price_area="SE3",
    timezone="Europe/Stockholm",
    valid_from=date(2020, 1, 1),
    valid_to=None,
)


def _row(
    local: str,
    value: str,
    ingested: str,
    line: int,
    source: str = "pulse",
) -> SourceRow:
    return SourceRow(
        "meter_readings.csv",
        line,
        {
            "home_id": HOME.home_id,
            "measured_at_local": local,
            "kwh": value,
            "source": source,
            "ingested_at_utc": ingested,
        },
    )


def test_repeated_hour_is_ordered_by_ingestion_time() -> None:
    """Both occurrences of the autumn hour survive in UTC."""
    later = _row("2026-10-25 02:00:00", "1.008", "2026-10-25T07:00:00Z", 2)
    earlier = _row("2026-10-25 02:00:00", "0.871", "2026-10-25T06:00:00Z", 3)

    readings, rejected = clean_readings([later, earlier], [HOME])

    assert rejected == []
    assert [(item.hour_utc, item.kwh) for item in readings] == [
        (datetime(2026, 10, 25, 0, tzinfo=UTC), Decimal("0.871")),
        (datetime(2026, 10, 25, 1, tzinfo=UTC), Decimal("1.008")),
    ]
    assert all("dst_resolved_by_order" in item.quality_flags for item in readings)


@pytest.mark.parametrize(
    ("local", "reason"),
    [
        ("2026-10-25 02:00:00", "ambiguous_local_time"),
        ("2026-03-29 02:00:00", "nonexistent_local_time"),
    ],
)
def test_unassignable_local_hours_are_rejected(local: str, reason: str) -> None:
    """A lone repeated hour and a skipped spring hour cannot be assigned."""
    row = _row(local, "1", "2026-10-25T06:00:00Z", 2)

    readings, rejected = clean_readings([row], [HOME])

    assert readings == []
    assert [item.reason for item in rejected] == [reason]


def test_ambiguous_corrections_are_flagged_without_replacing_originals() -> None:
    """A third ambiguous reading cannot be assigned to either occurrence."""
    rows = [
        _row("2026-10-25 02:00:00", "1", "2026-10-25T06:00:00Z", 2),
        _row("2026-10-25 02:00:00", "2", "2026-10-25T07:00:00Z", 3),
        _row("2026-10-25 02:00:00", "9", "2026-10-26T07:00:00Z", 4),
    ]

    readings, rejected = clean_readings(rows, [HOME])

    assert [item.kwh for item in readings] == [Decimal("1"), Decimal("2")]
    assert [item.reason for item in rejected] == ["ambiguous_dst_correction"]


def test_conflicting_ambiguous_corrections_preserve_original_hours() -> None:
    """Unassignable later corrections cannot invalidate either original hour."""
    rows = [
        _row("2026-10-25 02:00:00", "1", "2026-10-25T06:00:00Z", 2),
        _row("2026-10-25 02:00:00", "2", "2026-10-25T07:00:00Z", 3),
        _row("2026-10-25 02:00:00", "3", "2026-10-26T07:00:00Z", 4),
        _row("2026-10-25 02:00:00", "4", "2026-10-26T07:00:00Z", 5),
    ]

    readings, rejected = clean_readings(rows, [HOME])

    assert [item.kwh for item in readings] == [Decimal("1"), Decimal("2")]
    assert [item.reason for item in rejected] == [
        "ambiguous_dst_correction",
        "ambiguous_dst_correction",
    ]


def test_latest_version_wins_regardless_of_file_order() -> None:
    """An earlier version cannot replace a later correction."""
    rows = [
        _row("2026-09-03 00:00:00", "1.262", "2026-09-23T22:00:00Z", 2),
        _row("2026-09-03 00:00:00", "1.173", "2026-09-03T04:00:00Z", 3),
    ]

    readings, rejected = clean_readings(rows, [HOME])

    assert rejected == []
    assert len(readings) == 1
    assert readings[0].kwh == Decimal("1.262")
    assert readings[0].ingested_at_utc == datetime(2026, 9, 23, 22, tzinfo=UTC)
    assert "corrected" in readings[0].quality_flags


def test_identical_replays_count_once_and_keep_latest_ingestion() -> None:
    """A replay advances ingestion time without changing consumption."""
    rows = [
        _row("2026-09-12 00:00:00", "1.176", "2026-09-12T04:00:00Z", 2),
        _row("2026-09-12 00:00:00", "1.176", "2026-09-13T12:00:00Z", 3),
    ]

    readings, rejected = clean_readings(rows, [HOME])

    assert rejected == []
    assert len(readings) == 1
    assert readings[0].kwh == Decimal("1.176")
    assert readings[0].ingested_at_utc == datetime(2026, 9, 13, 12, tzinfo=UTC)
    assert "corrected" not in readings[0].quality_flags


def test_equal_timestamp_conflict_excludes_the_hour() -> None:
    """Different values with the same latest ingestion time have no winner."""
    rows = [
        _row("2026-09-03 00:00:00", "1", "2026-09-03T04:00:00Z", 2),
        _row("2026-09-03 00:00:00", "2", "2026-09-03T04:00:00Z", 3),
    ]

    readings, rejected = clean_readings(rows, [HOME])

    assert readings == []
    assert len(rejected) == 2
    assert {item.reason for item in rejected} == {"same_timestamp_conflict"}


def test_later_valid_version_resolves_an_earlier_conflict() -> None:
    """A2 permits a later, unambiguous reading to resolve an earlier tie."""
    rows = [
        _row("2026-09-03 00:00:00", "1", "2026-09-03T04:00:00Z", 2),
        _row("2026-09-03 00:00:00", "2", "2026-09-03T04:00:00Z", 3),
        _row("2026-09-03 00:00:00", "3", "2026-09-04T04:00:00Z", 4),
    ]

    readings, rejected = clean_readings(rows, [HOME])

    assert [item.kwh for item in readings] == [Decimal("3")]
    assert len(rejected) == 2
    assert {item.reason for item in rejected} == {"same_timestamp_conflict"}


@pytest.mark.parametrize(
    ("value", "source"),
    [("-1", "pulse"), ("NaN", "pulse"), ("2", "unknown")],
)
def test_invalid_later_reading_cannot_replace_valid_reading(
    value: str, source: str
) -> None:
    """Validation happens before selecting the winning version."""
    rows = [
        _row("2026-09-03 00:00:00", "1", "2026-09-03T04:00:00Z", 2),
        _row("2026-09-03 00:00:00", value, "2026-09-04T04:00:00Z", 3, source),
    ]

    readings, rejected = clean_readings(rows, [HOME])

    assert [item.kwh for item in readings] == [Decimal("1")]
    assert len(rejected) == 1


def test_wh_is_converted_without_an_upper_consumption_limit() -> None:
    """hanport_v2 is in Wh, even for an unusually large positive value."""
    rows = [
        _row("2026-09-20 00:00:00", "814", "2026-09-20T04:00:00Z", 2, "hanport_v2"),
        _row(
            "2026-09-20 01:00:00",
            "10000000",
            "2026-09-20T05:00:00Z",
            3,
            "hanport_v2",
        ),
    ]

    readings, rejected = clean_readings(rows, [HOME])

    assert rejected == []
    assert [item.kwh for item in readings] == [Decimal("0.814"), Decimal("10000")]
    assert all("unit_converted" in item.quality_flags for item in readings)


def test_large_wh_reading_is_converted_without_losing_decimal_digits() -> None:
    """The absence of a consumption ceiling must not truncate valid values."""
    row = _row(
        "2026-09-20 00:00:00",
        "123456789012345678901234567890123",
        "2026-09-20T04:00:00Z",
        2,
        "hanport_v2",
    )

    readings, rejected = clean_readings([row], [HOME])

    assert rejected == []
    assert readings[0].kwh == Decimal("123456789012345678901234567890.123")
