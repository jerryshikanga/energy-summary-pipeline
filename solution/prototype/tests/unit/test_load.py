"""Tests for preflight input checks without accessing a file system."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from energy_summary.config import Settings
from energy_summary.pipeline.load import InputError, check_inputs
from energy_summary.pipeline.run import run_job


def test_missing_input_is_rejected() -> None:
    """Every required input must be present."""
    with patch.object(Path, "is_file", return_value=False):
        with pytest.raises(InputError, match="missing"):
            check_inputs(Path("/unused"))


def test_empty_input_is_rejected() -> None:
    """An empty input is rejected before loading or writing anything."""
    with (
        patch.object(Path, "is_file", return_value=True),
        patch.object(Path, "stat", return_value=SimpleNamespace(st_size=0)),
        pytest.raises(InputError, match="empty"),
    ):
        check_inputs(Path("/unused"))


def test_input_preflight_precedes_database_access() -> None:
    """A failed preflight does not create tables or a job-run record."""
    settings = Settings("unused", "unused", Path("/unused"))

    with (
        patch(
            "energy_summary.pipeline.run.read_snapshot",
            side_effect=InputError("missing CSV"),
        ),
        patch("energy_summary.pipeline.run.create_tables") as create_tables,
        pytest.raises(InputError, match="missing"),
    ):
        run_job(settings)

    create_tables.assert_not_called()
