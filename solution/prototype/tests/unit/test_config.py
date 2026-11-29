"""Tests for safe configuration handling."""

from pathlib import Path

from energy_summary.config import Settings


def test_settings_repr_does_not_expose_credentials() -> None:
    """Failure reports must not display database passwords or API tokens."""
    settings = Settings(
        "postgresql://user:example-password@localhost/database",
        "example-token",
        Path("/data"),
    )

    representation = repr(settings)

    assert "example-password" not in representation
    assert "example-token" not in representation
