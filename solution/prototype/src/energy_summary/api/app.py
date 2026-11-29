"""Authenticated, read-only monthly-summary API."""

import hmac
import re
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import TypedDict, cast

import orjson
import psycopg
from flask import Flask, Response, request
from psycopg.rows import dict_row

from energy_summary.config import Settings
from energy_summary.pipeline.reference import COUNTRY_CURRENCIES
from energy_summary.pipeline.summarise import expected_hours


class _HomeRow(TypedDict):
    country: str
    timezone: str


class _SummaryRow(TypedDict):
    home_id: str
    month: date
    timezone: str
    currency: str
    tariff_type: str
    consumption_kwh: Decimal | None
    energy_cost: Decimal | None
    monthly_fee: Decimal | None
    total_cost: Decimal | None
    average_spot_price: Decimal | None
    expected_hours: int
    hours_with_consumption: int
    hours_with_price: int
    unsubscribed_hours: int
    completeness_status: str
    status: str
    calculated_at: datetime


def _json(payload: dict[str, object], status: int = 200) -> Response:
    return Response(
        orjson.dumps(payload), status=status, content_type="application/json"
    )


def _parse_month(value: str) -> date:
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}", value) is None:
        raise ValueError("month must use yyyy-mm")
    return date(int(value[:4]), int(value[5:]), 1)


def _decimal_string(value: Decimal | None) -> str | None:
    return str(value) if value is not None else None


def _summary_payload(row: _SummaryRow) -> dict[str, object]:
    calculated_at = row["calculated_at"].astimezone(UTC).isoformat()
    return {
        "home_id": row["home_id"],
        "month": f"{row['month'].year:04d}-{row['month'].month:02d}",
        "timezone": row["timezone"],
        "tariff_type": row["tariff_type"],
        "consumption_kwh": _decimal_string(row["consumption_kwh"]),
        "currency": row["currency"],
        "energy_cost": _decimal_string(row["energy_cost"]),
        "monthly_fee": _decimal_string(row["monthly_fee"]),
        "total_cost": _decimal_string(row["total_cost"]),
        "average_spot_price": {
            "value": _decimal_string(row["average_spot_price"]),
            "unit": f"{row['currency']}/kWh",
        },
        "completeness": {
            "status": row["completeness_status"],
            "expected_hours": row["expected_hours"],
            "hours_with_consumption": row["hours_with_consumption"],
            "hours_with_price": row["hours_with_price"],
            "unsubscribed_hours": row["unsubscribed_hours"],
        },
        "status": row["status"],
        "is_final": row["status"] in {"final", "restated"},
        "calculated_at": calculated_at.replace("+00:00", "Z"),
    }


def _missing_payload(home_id: str, month: date, home: _HomeRow) -> dict[str, object]:
    currency = COUNTRY_CURRENCIES[home["country"]]
    return {
        "home_id": home_id,
        "month": f"{month.year:04d}-{month.month:02d}",
        "timezone": home["timezone"],
        "tariff_type": None,
        "consumption_kwh": None,
        "currency": currency,
        "energy_cost": None,
        "monthly_fee": None,
        "total_cost": None,
        "average_spot_price": {"value": None, "unit": f"{currency}/kWh"},
        "completeness": {
            "status": "none_available",
            "expected_hours": expected_hours(month, home["timezone"]),
            "hours_with_consumption": None,
            "hours_with_price": None,
            "unsubscribed_hours": None,
        },
        "status": None,
        "is_final": None,
        "calculated_at": None,
    }


def create_app(settings: Settings | None = None) -> Flask:
    """Create the authenticated API application.

    Args:
        settings: Explicit configuration, or None to read the environment.

    Returns:
        A Flask application that reads published summaries.

    Raises:
        ValueError: If required configuration or the API token is missing.
    """
    configuration = settings if settings is not None else Settings.from_environment()
    if not configuration.api_token:
        raise ValueError("API token must not be empty")
    app = Flask(__name__)

    @app.get("/v1/homes/<home_id>/monthly-summaries/<month>")
    def monthly_summary(home_id: str, month: str) -> Response:
        """Return the requested authenticated home-month resource."""
        scheme, separator, supplied_token = request.headers.get(
            "Authorization", ""
        ).partition(" ")
        if (
            scheme.lower() != "bearer"
            or not separator
            or not hmac.compare_digest(
                supplied_token.encode("utf-8"), configuration.api_token.encode("utf-8")
            )
        ):
            return _json({"error": "unauthorized"}, 401)
        try:
            local_month = _parse_month(month)
        except ValueError:
            return _json({"error": "invalid month"}, 400)

        with psycopg.connect(
            configuration.database_url, row_factory=dict_row
        ) as connection:
            row = connection.execute(
                """
                SELECT h.country AS home_country, h.timezone AS home_timezone,
                       s.home_id, s.month, s.timezone, s.currency, s.tariff_type,
                       s.consumption_kwh, s.energy_cost, s.monthly_fee, s.total_cost,
                       s.average_spot_price, s.expected_hours, s.hours_with_consumption,
                       s.hours_with_price, s.unsubscribed_hours, s.completeness_status,
                       s.status, s.calculated_at
                FROM homes AS h
                LEFT JOIN monthly_summaries AS s
                    ON s.home_id = h.home_id AND s.month = %s
                WHERE h.home_id = %s
                ORDER BY h.valid_from DESC LIMIT 1
                """,
                (local_month, home_id),
            ).fetchone()
        if row is None:
            return _json({"error": "home not found"}, 404)
        if row["home_id"] is None:
            home = _HomeRow(country=row["home_country"], timezone=row["home_timezone"])
            return _json(_missing_payload(home_id, local_month, home))
        return _json(_summary_payload(cast(_SummaryRow, row)))

    return app


def main() -> None:
    """Start the single-process prototype API.

    Raises:
        ValueError: If required environment configuration is missing.
    """
    create_app().run(host="0.0.0.0", port=5000)


if __name__ == "__main__":
    main()
