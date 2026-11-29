"""Database fixtures isolated from the API and job's application schema."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from energy_summary.config import Settings
from energy_summary.pipeline.run import run_job
from psycopg import sql
from psycopg.conninfo import make_conninfo

TEST_NOW = datetime(2026, 11, 15, 12, tzinfo=UTC)


@contextmanager
def _isolated_settings() -> Iterator[Settings]:
    database_url = os.environ["DATABASE_URL"]
    schema = f"prototype_test_{uuid4().hex}"
    with psycopg.connect(database_url, autocommit=True) as connection:
        connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    try:
        yield Settings(
            database_url=make_conninfo(database_url, options=f"-csearch_path={schema}"),
            api_token=os.environ["API_TOKEN"],
            data_path=Path(os.environ["DATA_PATH"]),
        )
    finally:
        with psycopg.connect(database_url, autocommit=True) as connection:
            connection.execute(
                sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema))
            )


@pytest.fixture(scope="session")
def baseline_settings() -> Iterator[Settings]:
    """Provide one populated real database schema for read-only assertions."""
    with _isolated_settings() as settings:
        run_job(settings, now=TEST_NOW)
        yield settings


@pytest.fixture
def fresh_settings() -> Iterator[Settings]:
    """Provide a fresh real database schema for a mutating test."""
    with _isolated_settings() as settings:
        yield settings
