"""Validate, convert, and deduplicate hourly meter readings."""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from energy_summary.pipeline.load import (
    RejectedRow,
    RowError,
    SourceRow,
    decimal_value,
    required,
    scale_down,
)
from energy_summary.pipeline.reference import Home


@dataclass(frozen=True, slots=True)
class Reading:
    """A winning normalized reading for one home and UTC hour."""

    home_id: str
    hour_utc: datetime
    measured_at_local: datetime
    kwh: Decimal
    kwh_original: Decimal
    source: str
    ingested_at_utc: datetime
    quality_flags: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _Candidate:
    row: SourceRow
    home_id: str
    local: datetime
    kwh: Decimal
    original: Decimal
    source: str
    ingested: datetime
    flags: tuple[str, ...]


def _candidate(row: SourceRow, homes: dict[str, Home]) -> _Candidate:
    home_id = required(row, "home_id")
    if home_id not in homes:
        raise RowError("unknown_home")
    local = datetime.fromisoformat(required(row, "measured_at_local"))
    if local.tzinfo is not None or local.minute or local.second or local.microsecond:
        raise RowError("invalid_local_hour")
    source = required(row, "source")
    if source not in {"pulse", "hanport_v2"}:
        raise RowError("invalid_source")
    original = decimal_value(required(row, "kwh"))
    if original < 0:
        raise RowError("negative_consumption")
    ingested = datetime.fromisoformat(required(row, "ingested_at_utc"))
    if ingested.tzinfo is None or ingested.utcoffset() is None:
        raise RowError("missing_ingestion_timezone")
    flags = ("unit_converted",) if source == "hanport_v2" else ()
    kwh = scale_down(original, 3) if source == "hanport_v2" else original
    return _Candidate(
        row, home_id, local, kwh, original, source, ingested.astimezone(UTC), flags
    )


def _utc_options(local: datetime, timezone: str) -> tuple[datetime, ...]:
    zone = ZoneInfo(timezone)
    options = []
    for fold in (0, 1):
        utc = local.replace(tzinfo=zone, fold=fold).astimezone(UTC)
        if utc.astimezone(zone).replace(tzinfo=None) == local and utc not in options:
            options.append(utc)
    return tuple(sorted(options))


def _as_reading(
    candidate: _Candidate, hour: datetime, extra_flags: tuple[str, ...] = ()
) -> Reading:
    return Reading(
        candidate.home_id,
        hour,
        candidate.local,
        candidate.kwh,
        candidate.original,
        candidate.source,
        candidate.ingested,
        candidate.flags + extra_flags,
    )


def _versions_by_time(candidates: list[_Candidate]) -> dict[datetime, list[_Candidate]]:
    versions: dict[datetime, list[_Candidate]] = {}
    for candidate in candidates:
        versions.setdefault(candidate.ingested, []).append(candidate)
    return versions


def _select_version(
    hour: datetime, candidates: list[_Candidate]
) -> tuple[Reading | None, list[RejectedRow]]:
    versions = _versions_by_time(candidates)
    rejected: list[RejectedRow] = []
    conflicted = set()
    for ingested, group in versions.items():
        if len({candidate.kwh for candidate in group}) > 1:
            conflicted.add(ingested)
            rejected.extend(
                candidate.row.reject("same_timestamp_conflict") for candidate in group
            )
    latest = max(versions)
    if latest in conflicted:
        return None, rejected
    winner = versions[latest][0]
    corrected = any(
        candidate.kwh != winner.kwh
        for timestamp, group in versions.items()
        if timestamp not in conflicted and timestamp < latest
        for candidate in group
    )
    flags = ("corrected",) if corrected else ()
    return _as_reading(winner, hour, flags), rejected


def _resolve_ambiguous(
    candidates: list[_Candidate], hours: tuple[datetime, ...]
) -> tuple[list[Reading], list[RejectedRow]]:
    versions = _versions_by_time(candidates)
    ordered = sorted(versions.items())
    conflicts = {
        timestamp
        for timestamp, group in ordered[:2]
        if len({candidate.kwh for candidate in group}) > 1
    }
    rejected: list[RejectedRow] = []
    if conflicts:
        for index, (timestamp, group) in enumerate(ordered):
            reason = (
                "same_timestamp_conflict"
                if timestamp in conflicts
                else "ambiguous_local_time"
                if index < 2
                else "ambiguous_dst_correction"
            )
            rejected.extend(candidate.row.reject(reason) for candidate in group)
        return [], rejected
    if len(ordered) < 2:
        return [], [
            candidate.row.reject("ambiguous_local_time") for candidate in candidates
        ]
    readings = [
        _as_reading(group[0], hour, ("dst_resolved_by_order",))
        for (_, group), hour in zip(ordered[:2], hours, strict=True)
    ]
    for _, group in ordered[2:]:
        rejected.extend(
            candidate.row.reject("ambiguous_dst_correction") for candidate in group
        )
    return readings, rejected


def clean_readings(
    rows: list[SourceRow], homes: list[Home]
) -> tuple[list[Reading], list[RejectedRow]]:
    """Validate and resolve all readings in a complete snapshot.

    Args:
        rows: Meter-reading CSV rows.
        homes: Valid normalized home periods.

    Returns:
        One winning reading per home and UTC hour, plus rejected rows.
    """
    homes_by_id = {home.home_id: home for home in homes}
    ordinary: dict[tuple[str, datetime], list[_Candidate]] = {}
    ambiguous: dict[
        tuple[str, datetime], tuple[tuple[datetime, ...], list[_Candidate]]
    ] = {}
    rejected = []
    for row in rows:
        try:
            candidate = _candidate(row, homes_by_id)
            options = _utc_options(
                candidate.local, homes_by_id[candidate.home_id].timezone
            )
            if not options:
                raise RowError("nonexistent_local_time")
            if len(options) == 1:
                ordinary.setdefault((candidate.home_id, options[0]), []).append(
                    candidate
                )
            else:
                key = (candidate.home_id, candidate.local)
                ambiguous.setdefault(key, (options, []))[1].append(candidate)
        except ValueError as error:
            reason = str(error) if isinstance(error, RowError) else "invalid_reading"
            rejected.append(row.reject(reason))

    readings = []
    for (_, hour), candidates in ordinary.items():
        winner, failures = _select_version(hour, candidates)
        rejected.extend(failures)
        if winner is not None:
            readings.append(winner)
    for options, candidates in ambiguous.values():
        resolved, failures = _resolve_ambiguous(candidates, options)
        readings.extend(resolved)
        rejected.extend(failures)
    readings.sort(key=lambda reading: (reading.home_id, reading.hour_utc))
    return readings, rejected
