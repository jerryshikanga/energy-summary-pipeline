"""End-to-end snapshot tests using the real CSVs and PostgreSQL."""

import csv
import shutil
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest

from energy_summary.config import Settings
from energy_summary.pipeline.load import InputError
from energy_summary.pipeline.run import run_job
from tests.conftest import TEST_NOW


def _rows(settings: Settings, query: str, *parameters: str) -> list[tuple[object, ...]]:
    with psycopg.connect(settings.database_url) as connection:
        result: list[tuple[object, ...]] = connection.execute(
            query, parameters
        ).fetchall()
    return result


def _summary(settings: Settings, home: str, month: str) -> tuple[object, ...]:
    rows = _rows(
        settings,
        """
        SELECT completeness_status, hours_with_consumption, expected_hours,
               unsubscribed_hours, monthly_fee, consumption_kwh, status,
               calculated_at, job_run_id
        FROM monthly_summaries WHERE home_id = %s AND month = %s
        """,
        home,
        month,
    )
    assert len(rows) == 1
    return rows[0]


def _copy_snapshot(settings: Settings, tmp_path: Path) -> Path:
    target = tmp_path / "snapshot"
    shutil.copytree(settings.data_path, target)
    return target


def _filter_csv(path: Path, keep: Callable[[dict[str, str]], bool]) -> None:
    with path.open(newline="", encoding="utf-8") as source:
        reader = csv.DictReader(source)
        assert reader.fieldnames is not None
        fields = reader.fieldnames
        rows = [row for row in reader if keep(row)]
    with path.open("w", newline="", encoding="utf-8") as destination:
        writer = csv.DictWriter(destination, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def _september_consumption_from_raw(path: Path, home: str) -> Decimal:
    versions: dict[str, tuple[datetime, Decimal]] = {}
    with path.open(newline="", encoding="utf-8") as source:
        for row in csv.DictReader(source):
            local = row["measured_at_local"]
            if row["home_id"] != home or not local.startswith("2026-09"):
                continue
            ingested = datetime.fromisoformat(row["ingested_at_utc"])
            if local not in versions or ingested > versions[local][0]:
                versions[local] = (ingested, Decimal(row["kwh"]))
    return sum((version[1] for version in versions.values()), Decimal(0))


def test_missing_day_is_partial_despite_replays(baseline_settings: Settings) -> None:
    """home_009 August is 720/744, regardless of September's replays."""
    summary = _summary(baseline_settings, "home_009", "2026-08-01")

    assert summary[:3] == ("partial", 720, 744)


def test_scattered_missing_hours_are_partial(baseline_settings: Settings) -> None:
    """home_003 August has 734 usable hours."""
    summary = _summary(baseline_settings, "home_003", "2026-08-01")

    assert summary[:3] == ("partial", 734, 744)


def test_subscription_gap_and_prorated_fee(baseline_settings: Settings) -> None:
    """home_002 has 504 unsubscribed hours and pays 17.70 SEK in September."""
    summary = _summary(baseline_settings, "home_002", "2026-09-01")

    assert summary[1:5] == (720, 720, 504, Decimal("17.70"))


def test_corrections_replace_original_values(baseline_settings: Settings) -> None:
    """home_005's September sum uses the latest version of each raw hour."""
    expected = _september_consumption_from_raw(
        baseline_settings.data_path / "meter_readings.csv", "home_005"
    )

    summary = _summary(baseline_settings, "home_005", "2026-09-01")
    corrected = _rows(
        baseline_settings,
        """
        SELECT kwh FROM hourly_readings
        WHERE home_id = %s AND hour_utc = %s
        """,
        "home_005",
        "2026-09-02T22:00:00Z",
    )

    assert summary[5] == expected
    assert corrected == [(Decimal("1.262"),)]


def test_september_replays_are_counted_once(baseline_settings: Settings) -> None:
    """Each local September 12 hour contributes one retained reading."""
    result = _rows(
        baseline_settings,
        """
        SELECT count(*), min(ingested_at_utc)
        FROM hourly_readings
        WHERE home_id = %s
          AND hour_utc >= %s::timestamptz AND hour_utc < %s::timestamptz
        """,
        "home_005",
        "2026-09-11T22:00:00Z",
        "2026-09-12T22:00:00Z",
    )

    assert result[0][0] == 24
    assert result[0][1] == datetime(2026, 9, 13, 12, tzinfo=UTC)


def test_october_has_745_expected_hours_for_every_home(
    baseline_settings: Settings,
) -> None:
    """The autumn clock change is included for all 20 homes."""
    rows = _rows(
        baseline_settings,
        "SELECT home_id, expected_hours FROM monthly_summaries WHERE month = %s",
        "2026-10-01",
    )

    assert len(rows) == 20
    assert {row[1] for row in rows} == {745}


def test_hanport_reading_is_converted_from_wh(baseline_settings: Settings) -> None:
    """The delivered 814 Wh reading is stored as 0.814 kWh."""
    rows = _rows(
        baseline_settings,
        """
        SELECT kwh, kwh_original, quality_flags FROM hourly_readings
        WHERE home_id = %s AND hour_utc = %s
        """,
        "home_017",
        "2026-09-19T22:00:00Z",
    )

    assert rows == [(Decimal("0.814"), Decimal("814.0"), ["unit_converted"])]


def test_large_wh_reading_is_stored_and_summed_exactly(
    fresh_settings: Settings, tmp_path: Path
) -> None:
    """Unsubscribed consumption keeps every digit even for very large readings."""
    snapshot = _copy_snapshot(fresh_settings, tmp_path)
    path = snapshot / "meter_readings.csv"
    with path.open(newline="", encoding="utf-8") as source:
        reader = csv.DictReader(source)
        assert reader.fieldnames is not None
        fields = reader.fieldnames
        rows = list(reader)
    for row in rows:
        if (
            row["home_id"] == "home_002"
            and row["measured_at_local"] == "2026-09-20 00:00:00"
        ):
            row["kwh"] = "123456789012345678901234567890123"
            row["source"] = "hanport_v2"
    with path.open("w", newline="", encoding="utf-8") as destination:
        writer = csv.DictWriter(destination, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    settings = Settings(fresh_settings.database_url, fresh_settings.api_token, snapshot)

    run_job(settings, now=TEST_NOW)

    reading = _rows(
        settings,
        "SELECT kwh FROM hourly_readings WHERE home_id = %s AND hour_utc = %s",
        "home_002",
        "2026-09-19T22:00:00Z",
    )
    totals = _rows(
        settings,
        """
        SELECT consumption_kwh, (
            SELECT sum(kwh) FROM hourly_readings
            WHERE home_id = %s AND hour_utc >= %s::timestamptz
              AND hour_utc < %s::timestamptz
        )
        FROM monthly_summaries WHERE home_id = %s AND month = %s
        """,
        "home_002",
        "2026-08-31T22:00:00Z",
        "2026-09-30T22:00:00Z",
        "home_002",
        "2026-09-01",
    )
    assert reading == [(Decimal("123456789012345678901234567890.123"),)]
    assert totals[0][0] == totals[0][1]


def test_identical_snapshot_does_not_rewrite_summaries(
    fresh_settings: Settings,
) -> None:
    """Reloaded readings remain identical and summary metadata is retained."""
    run_job(fresh_settings, now=TEST_NOW)
    before_readings = _rows(
        fresh_settings,
        """
        SELECT home_id, hour_utc, measured_at_local, kwh, kwh_original, source,
               ingested_at_utc, quality_flags
        FROM hourly_readings ORDER BY home_id, hour_utc
        """,
    )
    before_summaries = _rows(
        fresh_settings,
        "SELECT * FROM monthly_summaries ORDER BY home_id, month",
    )

    result = run_job(fresh_settings, now=TEST_NOW + timedelta(minutes=1))

    after_readings = _rows(
        fresh_settings,
        """
        SELECT home_id, hour_utc, measured_at_local, kwh, kwh_original, source,
               ingested_at_utc, quality_flags
        FROM hourly_readings ORDER BY home_id, hour_utc
        """,
    )
    after_summaries = _rows(
        fresh_settings,
        "SELECT * FROM monthly_summaries ORDER BY home_id, month",
    )
    assert result.summaries_written == 0
    assert after_readings == before_readings
    assert after_summaries == before_summaries


def test_next_run_finalizes_without_restatement(fresh_settings: Settings) -> None:
    """Crossing the local cutoff updates status even without changed values."""
    before_cutoff = datetime(2026, 9, 30, 21, 59, tzinfo=UTC)
    at_cutoff = datetime(2026, 9, 30, 22, tzinfo=UTC)
    run_job(fresh_settings, now=before_cutoff)
    before = _summary(fresh_settings, "home_001", "2026-08-01")

    run_job(fresh_settings, now=at_cutoff)
    after = _summary(fresh_settings, "home_001", "2026-08-01")

    assert before[6] == "provisional"
    assert after[6] == "final"
    assert after[5] == before[5]
    assert after[7] != before[7]


def test_late_corrections_restate_a_previously_final_month(
    fresh_settings: Settings, tmp_path: Path
) -> None:
    """A full snapshot changes a final summary built without the corrections."""
    reduced = _copy_snapshot(fresh_settings, tmp_path)

    def keep(row: dict[str, str]) -> bool:
        return not (
            row["home_id"] in {"home_005", "home_011"}
            and "2026-09-03" <= row["measured_at_local"][:10] <= "2026-09-11"
            and row["ingested_at_utc"] >= "2026-09-23"
        )

    _filter_csv(reduced / "meter_readings.csv", keep)
    reduced_settings = Settings(
        fresh_settings.database_url, fresh_settings.api_token, reduced
    )
    run_job(reduced_settings, now=TEST_NOW)
    before = _summary(fresh_settings, "home_005", "2026-09-01")

    result = run_job(fresh_settings, now=TEST_NOW + timedelta(minutes=1))
    after = _summary(fresh_settings, "home_005", "2026-09-01")

    assert before[6] == "final"
    assert after[6] == "restated"
    assert after[5] != before[5]
    assert after[7] != before[7]
    assert result.summaries_written >= 1


def test_removed_reading_recalculates_its_summary(
    fresh_settings: Settings, tmp_path: Path
) -> None:
    """A row absent from a complete replacement snapshot disappears."""
    run_job(fresh_settings, now=TEST_NOW)
    before = _summary(fresh_settings, "home_001", "2026-08-01")
    reduced = _copy_snapshot(fresh_settings, tmp_path)
    _filter_csv(
        reduced / "meter_readings.csv",
        lambda row: (
            not (
                row["home_id"] == "home_001"
                and row["measured_at_local"] == "2026-08-01 00:00:00"
            )
        ),
    )
    reduced_settings = Settings(
        fresh_settings.database_url, fresh_settings.api_token, reduced
    )

    run_job(reduced_settings, now=TEST_NOW + timedelta(minutes=1))
    after = _summary(fresh_settings, "home_001", "2026-08-01")
    removed = _rows(
        fresh_settings,
        "SELECT kwh FROM hourly_readings WHERE home_id = %s AND hour_utc = %s",
        "home_001",
        "2026-07-31T22:00:00Z",
    )

    assert removed == []
    assert isinstance(before[1], int)
    assert after[1] == before[1] - 1
    assert after[5] != before[5]
    assert after[6] == "restated"


@pytest.mark.parametrize("kind", ["missing", "empty", "header_only"])
def test_invalid_snapshot_causes_no_database_writes(
    fresh_settings: Settings, tmp_path: Path, kind: str
) -> None:
    """Missing, empty, and header-only inputs leave all stored data untouched."""
    run_job(fresh_settings, now=TEST_NOW)
    before = _summary(fresh_settings, "home_001", "2026-08-01")
    before_counts = _rows(
        fresh_settings,
        """
        SELECT (SELECT count(*) FROM hourly_readings),
               (SELECT count(*) FROM monthly_summaries),
               (SELECT count(*) FROM job_runs)
        """,
    )
    target = tmp_path / "snapshot"
    target.mkdir()
    for source in fresh_settings.data_path.glob("*.csv"):
        if source.name != "homes.csv":
            shutil.copy(source, target / source.name)
    if kind == "empty":
        (target / "homes.csv").write_text("", encoding="utf-8")
    elif kind == "header_only":
        (target / "homes.csv").write_text(
            "home_id,country,price_area,valid_from,valid_to\n", encoding="utf-8"
        )
    settings = Settings(fresh_settings.database_url, fresh_settings.api_token, target)

    with pytest.raises(InputError):
        run_job(settings, now=TEST_NOW + timedelta(minutes=1))

    assert _summary(fresh_settings, "home_001", "2026-08-01") == before
    assert (
        _rows(
            fresh_settings,
            """
        SELECT (SELECT count(*) FROM hourly_readings),
               (SELECT count(*) FROM monthly_summaries),
               (SELECT count(*) FROM job_runs)
        """,
        )
        == before_counts
    )


def test_removed_home_deletes_its_old_summaries(
    fresh_settings: Settings, tmp_path: Path
) -> None:
    """Summaries not produced by the replacement set are removed."""
    run_job(fresh_settings, now=TEST_NOW)
    reduced = _copy_snapshot(fresh_settings, tmp_path)
    _filter_csv(reduced / "homes.csv", lambda row: row["home_id"] != "home_001")
    settings = Settings(fresh_settings.database_url, fresh_settings.api_token, reduced)

    result = run_job(settings, now=TEST_NOW + timedelta(minutes=1))

    assert (
        _rows(
            fresh_settings, "SELECT home_id FROM homes WHERE home_id = %s", "home_001"
        )
        == []
    )
    assert (
        _rows(
            fresh_settings,
            "SELECT home_id FROM monthly_summaries WHERE home_id = %s",
            "home_001",
        )
        == []
    )
    assert _rows(
        fresh_settings,
        """
        SELECT reason, raw_row->>'home_id' FROM rejected_rows
        WHERE job_run_id = %s AND reason = 'unknown_home' LIMIT 1
        """,
        str(result.job_run_id),
    ) == [("unknown_home", "home_001")]


def test_failed_data_transaction_rolls_back_and_records_failure(
    fresh_settings: Settings, tmp_path: Path
) -> None:
    """A database error preserves old business data and records a failed run."""
    run_job(fresh_settings, now=TEST_NOW)
    before = _summary(fresh_settings, "home_001", "2026-08-01")
    changed = _copy_snapshot(fresh_settings, tmp_path)
    path = changed / "subscriptions.csv"
    with path.open(newline="", encoding="utf-8") as source:
        reader = csv.DictReader(source)
        assert reader.fieldnames is not None
        fields = reader.fieldnames
        rows = list(reader)
    for row in rows:
        if row["home_id"] == "home_001":
            row["monthly_fee"] = "99999999999"
    with path.open("w", newline="", encoding="utf-8") as destination:
        writer = csv.DictWriter(destination, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    settings = Settings(fresh_settings.database_url, fresh_settings.api_token, changed)

    with pytest.raises(psycopg.errors.NumericValueOutOfRange):
        run_job(settings, now=TEST_NOW + timedelta(minutes=1))

    assert _summary(fresh_settings, "home_001", "2026-08-01") == before
    assert _rows(
        fresh_settings,
        "SELECT status FROM job_runs ORDER BY job_run_id",
    ) == [("succeeded",), ("failed",)]
