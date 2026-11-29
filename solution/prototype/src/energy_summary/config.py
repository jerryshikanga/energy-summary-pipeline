"""Environment-based configuration for the job and API."""

import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Settings:
    """Connection, authentication, and input settings."""

    database_url: str = field(repr=False)
    api_token: str = field(repr=False)
    data_path: Path

    @classmethod
    def from_environment(cls) -> "Settings":
        """Read the required environment variables.

        Returns:
            Settings for the current process.

        Raises:
            ValueError: If a required variable is missing or empty.
        """
        names = ("DATABASE_URL", "API_TOKEN", "DATA_PATH")
        values = {name: os.environ.get(name, "") for name in names}
        missing = [name for name, value in values.items() if not value]
        if missing:
            raise ValueError(f"Missing environment variables: {', '.join(missing)}")
        return cls(
            values["DATABASE_URL"], values["API_TOKEN"], Path(values["DATA_PATH"])
        )
