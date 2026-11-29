"""Run the separate snapshot-processing job."""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime

from energy_summary.config import Settings
from energy_summary.db import (
    ProcessedSnapshot,
    create_tables,
    finish_run,
    start_run,
    write_snapshot,
)
from energy_summary.pipeline.load import read_snapshot
from energy_summary.pipeline.readings import clean_readings
from energy_summary.pipeline.reference import (
    ReferenceData,
    normalize_homes,
    normalize_prices,
    normalize_subscriptions,
)
from energy_summary.pipeline.summarise import calculate_summaries

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class JobResult:
    """Counts from a successfully published snapshot."""

    job_run_id: int
    rows_read: int
    rows_rejected: int
    summaries_written: int
    summaries_deleted: int


def run_job(settings: Settings, now: datetime | None = None) -> JobResult:
    """Validate, calculate, and atomically publish one complete snapshot.

    Args:
        settings: Database and input configuration.
        now: Optional timezone-aware clock for finality and calculation timestamps.

    Returns:
        The successful run identifier and processing counts.

    Raises:
        ValueError: If the snapshot or provided time is invalid.
        OSError: If a source file cannot be read.
        psycopg.Error: If database bookkeeping or publication fails.
    """
    clock = now if now is not None else datetime.now(UTC)
    if clock.tzinfo is None or clock.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    clock = clock.astimezone(UTC)
    rows = read_snapshot(settings.data_path)
    create_tables(settings)
    run_id = start_run(settings)
    rows_rejected = 0
    succeeded = False
    try:
        homes, rejected_homes = normalize_homes(rows.homes)
        subscriptions, rejected_subscriptions = normalize_subscriptions(
            rows.subscriptions, homes
        )
        prices, rejected_prices = normalize_prices(rows.prices)
        readings, rejected_readings = clean_readings(rows.readings, homes)
        rejected = (
            rejected_homes
            + rejected_subscriptions
            + rejected_prices
            + rejected_readings
        )
        rows_rejected = len(rejected)
        reference = ReferenceData(homes, subscriptions, prices)
        summaries = calculate_summaries(reference, readings, clock)
        snapshot = ProcessedSnapshot(reference, readings, summaries, rejected)
        counts = write_snapshot(settings, run_id, snapshot, clock)
        succeeded = True
        result = JobResult(
            run_id,
            rows.rows_read,
            rows_rejected,
            counts.summaries_written,
            counts.summaries_deleted,
        )
        logger.info(
            "Job %d: read=%d rejected=%d summaries_written=%d summaries_deleted=%d",
            result.job_run_id,
            result.rows_read,
            result.rows_rejected,
            result.summaries_written,
            result.summaries_deleted,
        )
        return result
    finally:
        finish_run(
            settings,
            run_id,
            "succeeded" if succeeded else "failed",
            rows.rows_read,
            rows_rejected,
        )


def main() -> None:
    """Run the job using environment configuration.

    Raises:
        ValueError: If configuration or snapshot data is invalid.
        OSError: If a source file cannot be read.
        psycopg.Error: If the database cannot be updated.
    """
    logging.basicConfig(
        level=logging.INFO, format="%(levelname)s %(name)s: %(message)s"
    )
    run_job(Settings.from_environment())


if __name__ == "__main__":
    main()
