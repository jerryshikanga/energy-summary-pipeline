"""PostgreSQL schema, job bookkeeping, and atomic snapshot writes."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from importlib.resources import files

import orjson
import psycopg
from psycopg import sql
from psycopg.rows import TupleRow
from psycopg.types.json import Jsonb

from energy_summary.config import Settings
from energy_summary.pipeline.load import RejectedRow
from energy_summary.pipeline.readings import Reading
from energy_summary.pipeline.reference import ReferenceData
from energy_summary.pipeline.summarise import MonthlySummary, calculate_status


@dataclass(frozen=True, slots=True)
class ProcessedSnapshot:
    """Data to publish in a single transaction."""

    reference: ReferenceData
    readings: list[Reading]
    summaries: list[MonthlySummary]
    rejected: list[RejectedRow]


@dataclass(frozen=True, slots=True)
class WriteCounts:
    """Numbers of inserted or updated and deleted summaries."""

    summaries_written: int
    summaries_deleted: int


def create_tables(settings: Settings) -> None:
    """Create the seven prototype tables if necessary.

    Args:
        settings: PostgreSQL connection configuration.

    Raises:
        OSError: If the packaged schema cannot be read.
        psycopg.Error: If schema creation fails.
    """
    schema = files("energy_summary").joinpath("schema.sql").read_text(encoding="utf-8")
    with psycopg.connect(settings.database_url) as connection:
        connection.execute(schema)


def start_run(settings: Settings) -> int:
    """Insert a running job record in a separate transaction.

    Args:
        settings: PostgreSQL connection configuration.

    Returns:
        The new job-run identifier.

    Raises:
        RuntimeError: If PostgreSQL does not return the new identifier.
        psycopg.Error: If the record cannot be inserted.
    """
    with psycopg.connect(settings.database_url) as connection:
        row = connection.execute(
            """
            INSERT INTO job_runs (started_at, status, rows_read, rows_rejected)
            VALUES (%s, 'running', 0, 0) RETURNING job_run_id
            """,
            (datetime.now(UTC),),
        ).fetchone()
        if row is None:
            raise RuntimeError("job-run insert did not return an identifier")
        return int(row[0])


def finish_run(
    settings: Settings, run_id: int, status: str, rows_read: int, rows_rejected: int
) -> None:
    """Finish job bookkeeping independently of the data transaction.

    Args:
        settings: PostgreSQL connection configuration.
        run_id: Identifier returned by start_run.
        status: Succeeded or failed.
        rows_read: Number of input data rows.
        rows_rejected: Number of rejected source rows.

    Raises:
        RuntimeError: If the job-run record does not exist.
        psycopg.Error: If the record cannot be updated.
    """
    with psycopg.connect(settings.database_url) as connection:
        cursor = connection.execute(
            """
            UPDATE job_runs
            SET finished_at = %s, status = %s, rows_read = %s, rows_rejected = %s
            WHERE job_run_id = %s
            """,
            (datetime.now(UTC), status, rows_read, rows_rejected, run_id),
        )
        if cursor.rowcount != 1:
            raise RuntimeError("job-run record not found")


def _copy_rows(
    connection: psycopg.Connection[TupleRow],
    statement: str,
    rows: Iterable[tuple[object, ...]],
) -> None:
    with connection.cursor().copy(statement) as copy:
        for row in rows:
            copy.write_row(row)


def _replace_inputs(
    connection: psycopg.Connection[TupleRow], snapshot: ProcessedSnapshot
) -> None:
    for table in ("hourly_readings", "spot_prices", "subscriptions", "homes"):
        connection.execute(sql.SQL("DELETE FROM {}").format(sql.Identifier(table)))
    _copy_rows(
        connection,
        """
        COPY homes (home_id, country, price_area, timezone, valid_from, valid_to)
        FROM STDIN
        """,
        (
            (
                home.home_id,
                home.country,
                home.price_area,
                home.timezone,
                home.valid_from,
                home.valid_to,
            )
            for home in snapshot.reference.homes
        ),
    )
    _copy_rows(
        connection,
        """
        COPY subscriptions
        (subscription_id, home_id, tariff_type, monthly_fee, fixed_price_original,
         fixed_price_per_kwh, currency, started_at, ended_at) FROM STDIN
        """,
        (
            (
                item.subscription_id,
                item.home_id,
                item.tariff_type,
                item.monthly_fee,
                item.fixed_price_original,
                item.fixed_price_per_kwh,
                item.currency,
                item.started_at,
                item.ended_at,
            )
            for item in snapshot.reference.subscriptions
        ),
    )
    _copy_rows(
        connection,
        """
        COPY spot_prices
        (price_area, hour_utc, price_original, unit_original, unit_inferred,
         price_per_kwh, currency) FROM STDIN
        """,
        (
            (
                price.price_area,
                price.hour_utc,
                price.price_original,
                price.unit_original,
                price.unit_inferred,
                price.price_per_kwh,
                price.currency,
            )
            for price in snapshot.reference.prices
        ),
    )
    _copy_rows(
        connection,
        """
        COPY hourly_readings
        (home_id, hour_utc, measured_at_local, kwh, kwh_original, source,
         ingested_at_utc, quality_flags) FROM STDIN
        """,
        (
            (
                reading.home_id,
                reading.hour_utc,
                reading.measured_at_local,
                reading.kwh,
                reading.kwh_original,
                reading.source,
                reading.ingested_at_utc,
                list(reading.quality_flags),
            )
            for reading in snapshot.readings
        ),
    )


def _append_rejections(
    connection: psycopg.Connection[TupleRow], run_id: int, rows: list[RejectedRow]
) -> None:
    _copy_rows(
        connection,
        """
        COPY rejected_rows (job_run_id, source_file, line_number, reason, raw_row)
        FROM STDIN
        """,
        (
            (
                run_id,
                row.source_file,
                row.line_number,
                row.reason,
                Jsonb(row.raw_row, dumps=orjson.dumps),
            )
            for row in rows
        ),
    )


def _write_summaries(
    connection: psycopg.Connection[TupleRow],
    summaries: list[MonthlySummary],
    run_id: int,
    now: datetime,
) -> WriteCounts:
    rows = connection.execute(
        """
        SELECT home_id, month, timezone, currency, tariff_type, consumption_kwh,
               energy_cost, monthly_fee, total_cost, average_spot_price,
               expected_hours, hours_with_consumption, hours_with_price,
               unsubscribed_hours, completeness_status, status
        FROM monthly_summaries
        """
    )
    previous: dict[tuple[str, date], tuple[tuple[object, ...], str]] = {}
    for row in rows:
        previous[(row[0], row[1])] = (tuple(row[2:-1]), row[-1])

    written = 0
    current: set[tuple[str, date]] = set()
    for summary in summaries:
        key = (summary.home_id, summary.month)
        current.add(key)
        old = previous.get(key)
        values = summary.comparison_values()
        status = summary.status
        if old is not None:
            status = calculate_status(
                summary.month, summary.timezone, now, old[1], old[0] != values
            )
            if old[0] == values and old[1] == status:
                continue
        connection.execute(
            """
            INSERT INTO monthly_summaries (
                home_id, month, timezone, currency, tariff_type, consumption_kwh,
                energy_cost, monthly_fee, total_cost, average_spot_price,
                expected_hours, hours_with_consumption, hours_with_price,
                unsubscribed_hours, completeness_status, status, calculated_at,
                job_run_id
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s)
            ON CONFLICT (home_id, month) DO UPDATE SET
                timezone = EXCLUDED.timezone,
                currency = EXCLUDED.currency,
                tariff_type = EXCLUDED.tariff_type,
                consumption_kwh = EXCLUDED.consumption_kwh,
                energy_cost = EXCLUDED.energy_cost,
                monthly_fee = EXCLUDED.monthly_fee,
                total_cost = EXCLUDED.total_cost,
                average_spot_price = EXCLUDED.average_spot_price,
                expected_hours = EXCLUDED.expected_hours,
                hours_with_consumption = EXCLUDED.hours_with_consumption,
                hours_with_price = EXCLUDED.hours_with_price,
                unsubscribed_hours = EXCLUDED.unsubscribed_hours,
                completeness_status = EXCLUDED.completeness_status,
                status = EXCLUDED.status,
                calculated_at = EXCLUDED.calculated_at,
                job_run_id = EXCLUDED.job_run_id
            """,
            (summary.home_id, summary.month, *values, status, now, run_id),
        )
        written += 1
    obsolete = previous.keys() - current
    for key in obsolete:
        connection.execute(
            "DELETE FROM monthly_summaries WHERE home_id = %s AND month = %s", key
        )
    return WriteCounts(written, len(obsolete))


def write_snapshot(
    settings: Settings, run_id: int, snapshot: ProcessedSnapshot, now: datetime
) -> WriteCounts:
    """Replace inputs and publish only changed summaries in one transaction.

    Args:
        settings: PostgreSQL connection configuration.
        run_id: Identifier of the separately recorded job run.
        snapshot: Normalized input rows, summaries, and rejections.
        now: Calculation timestamp assigned to changed summaries.

    Returns:
        Counts of written and deleted summaries.

    Raises:
        psycopg.Error: If any data write fails; the transaction is rolled back.
    """
    with psycopg.connect(settings.database_url) as connection:
        _replace_inputs(connection, snapshot)
        counts = _write_summaries(connection, snapshot.summaries, run_id, now)
        _append_rejections(connection, run_id, snapshot.rejected)
    return counts
