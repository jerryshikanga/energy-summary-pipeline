"""API contract tests against real PostgreSQL and the real source snapshot."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import monotonic, sleep
from typing import cast
from uuid import uuid4

import orjson
import psycopg
import pytest
from flask.testing import FlaskClient
from psycopg.conninfo import make_conninfo

from energy_summary.api.app import create_app
from energy_summary.config import Settings
from energy_summary.pipeline.run import run_job
from tests.conftest import TEST_NOW
from tests.integration.test_pipeline import _copy_snapshot, _filter_csv


@pytest.fixture
def client(baseline_settings: Settings) -> Iterator[FlaskClient]:
    """Create an API client backed by the isolated populated database."""
    app = create_app(baseline_settings)
    with app.test_client() as test_client:
        yield test_client


def _body(data: bytes) -> dict[str, object]:
    return cast(dict[str, object], orjson.loads(data))


def _authorization(settings: Settings) -> dict[str, str]:
    return {"Authorization": f"Bearer {settings.api_token}"}


def _wait_for_blocked_query(settings: Settings, application_name: str) -> None:
    deadline = monotonic() + 10
    with psycopg.connect(settings.database_url, autocommit=True) as connection:
        while monotonic() < deadline:
            row = connection.execute(
                """
                SELECT 1 FROM pg_stat_activity
                WHERE application_name = %s AND wait_event_type = 'Lock'
                """,
                (application_name,),
            ).fetchone()
            if row is not None:
                return
            sleep(0.02)
    raise AssertionError("API query did not block on the test transaction")


def test_documented_response_fields_and_decimal_strings(
    client: FlaskClient, baseline_settings: Settings
) -> None:
    """The API exposes the documented resource and completeness fields."""
    response = client.get(
        "/v1/homes/home_002/monthly-summaries/2026-09",
        headers=_authorization(baseline_settings),
    )

    assert response.status_code == 200
    body = _body(response.data)
    assert set(body) == {
        "home_id",
        "month",
        "timezone",
        "tariff_type",
        "consumption_kwh",
        "currency",
        "energy_cost",
        "monthly_fee",
        "total_cost",
        "average_spot_price",
        "completeness",
        "status",
        "is_final",
        "calculated_at",
    }
    assert body["home_id"] == "home_002"
    assert body["month"] == "2026-09"
    assert body["currency"] == "SEK"
    assert body["monthly_fee"] == "17.70"
    assert body["status"] == "final"
    assert body["is_final"] is True
    assert isinstance(body["consumption_kwh"], str)
    assert isinstance(body["energy_cost"], str)
    assert isinstance(body["total_cost"], str)
    assert isinstance(body["calculated_at"], str)
    assert body["calculated_at"].endswith("Z")
    average = body["average_spot_price"]
    assert isinstance(average, dict)
    assert set(average) == {"value", "unit"}
    assert isinstance(average["value"], str)
    assert average["unit"] == "SEK/kWh"
    assert body["completeness"] == {
        "status": "complete",
        "expected_hours": 720,
        "hours_with_consumption": 720,
        "hours_with_price": 216,
        "unsubscribed_hours": 504,
    }


def test_partial_month_is_reported(
    client: FlaskClient, baseline_settings: Settings
) -> None:
    """The API exposes the known home_009 August coverage gap."""
    response = client.get(
        "/v1/homes/home_009/monthly-summaries/2026-08",
        headers=_authorization(baseline_settings),
    )

    assert response.status_code == 200
    completeness = _body(response.data)["completeness"]
    assert isinstance(completeness, dict)
    assert completeness["status"] == "partial"
    assert completeness["hours_with_consumption"] == 720
    assert completeness["expected_hours"] == 744


@pytest.mark.parametrize("header", [None, "Bearer wrong", "Basic wrong"])
def test_missing_or_wrong_token_is_unauthorized(
    client: FlaskClient, header: str | None
) -> None:
    """Authorization requires the configured static bearer token."""
    headers = {} if header is None else {"Authorization": header}

    response = client.get(
        "/v1/homes/home_001/monthly-summaries/2026-08", headers=headers
    )

    assert response.status_code == 401


@pytest.mark.parametrize("month", ["2026-8", "2026-00", "2026-13", "0000-01", "bad"])
def test_invalid_month_returns_bad_request(
    client: FlaskClient, baseline_settings: Settings, month: str
) -> None:
    """Month must be a valid four-digit year and two-digit month."""
    response = client.get(
        f"/v1/homes/home_001/monthly-summaries/{month}",
        headers=_authorization(baseline_settings),
    )

    assert response.status_code == 400


def test_unknown_home_returns_not_found(
    client: FlaskClient, baseline_settings: Settings
) -> None:
    """A valid token does not make an unknown home exist."""
    response = client.get(
        "/v1/homes/unknown/monthly-summaries/2026-08",
        headers=_authorization(baseline_settings),
    )

    assert response.status_code == 404


def test_known_home_without_a_calculated_summary_has_unknown_amounts(
    client: FlaskClient, baseline_settings: Settings
) -> None:
    """An uncalculated month has null unknown values, not fabricated zeros."""
    response = client.get(
        "/v1/homes/home_001/monthly-summaries/2030-01",
        headers=_authorization(baseline_settings),
    )

    assert response.status_code == 200
    body = _body(response.data)
    assert body["timezone"] == "Europe/Stockholm"
    assert body["currency"] == "SEK"
    assert body["tariff_type"] is None
    assert body["consumption_kwh"] is None
    assert body["energy_cost"] is None
    assert body["monthly_fee"] is None
    assert body["total_cost"] is None
    assert body["average_spot_price"] == {"value": None, "unit": "SEK/kWh"}
    assert body["status"] is None
    assert body["is_final"] is None
    assert body["calculated_at"] is None
    assert body["completeness"] == {
        "status": "none_available",
        "expected_hours": 744,
        "hours_with_consumption": None,
        "hours_with_price": None,
        "unsubscribed_hours": None,
    }


def test_no_readings_retains_independently_known_values(
    fresh_settings: Settings, tmp_path: Path
) -> None:
    """A computed no-reading month may still know its fee and average price."""
    reduced = _copy_snapshot(fresh_settings, tmp_path)
    _filter_csv(
        reduced / "meter_readings.csv",
        lambda row: (
            not (
                row["home_id"] == "home_001"
                and row["measured_at_local"].startswith("2026-08")
            )
        ),
    )
    settings = Settings(fresh_settings.database_url, fresh_settings.api_token, reduced)
    run_job(settings, now=TEST_NOW)
    app = create_app(settings)

    with app.test_client() as test_client:
        response = test_client.get(
            "/v1/homes/home_001/monthly-summaries/2026-08",
            headers=_authorization(settings),
        )

    assert response.status_code == 200
    body = _body(response.data)
    assert body["consumption_kwh"] is None
    assert body["energy_cost"] is None
    assert body["total_cost"] is None
    assert body["monthly_fee"] == "59.00"
    assert isinstance(body["average_spot_price"], dict)
    assert body["average_spot_price"]["value"] is not None
    assert isinstance(body["completeness"], dict)
    assert body["completeness"]["status"] == "none_available"


def test_api_does_not_mix_snapshots_when_a_home_is_removed(
    fresh_settings: Settings,
) -> None:
    """A concurrent replacement cannot combine an old home with a new summary."""
    run_job(fresh_settings, now=TEST_NOW)
    application_name = f"prototype_api_test_{uuid4().hex}"
    api_settings = Settings(
        make_conninfo(fresh_settings.database_url, application_name=application_name),
        fresh_settings.api_token,
        fresh_settings.data_path,
    )

    def request_summary() -> tuple[int, dict[str, object]]:
        with create_app(api_settings).test_client() as test_client:
            response = test_client.get(
                "/v1/homes/home_001/monthly-summaries/2026-08",
                headers=_authorization(api_settings),
            )
            return response.status_code, _body(response.data)

    with psycopg.connect(fresh_settings.database_url) as writer:
        writer.execute("LOCK TABLE monthly_summaries IN ACCESS EXCLUSIVE MODE")
        writer.execute("DELETE FROM homes WHERE home_id = %s", ("home_001",))
        writer.execute(
            "DELETE FROM monthly_summaries WHERE home_id = %s", ("home_001",)
        )
        with ThreadPoolExecutor(max_workers=1) as executor:
            response = executor.submit(request_summary)
            try:
                _wait_for_blocked_query(fresh_settings, application_name)
                writer.commit()
            finally:
                writer.rollback()
            status, body = response.result(timeout=10)

    if status == 200:
        completeness = body["completeness"]
        assert isinstance(completeness, dict)
        assert completeness["status"] == "complete"
    else:
        assert status == 404
