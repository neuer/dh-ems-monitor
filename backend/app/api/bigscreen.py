from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol

from sqlalchemy import text


MetricKey = Literal["pue", "it_load", "ups_load"]
_METRICS: tuple[MetricKey, ...] = ("pue", "it_load", "ups_load")
_FRESHNESS = timedelta(seconds=60)
_FUTURE_TOLERANCE = timedelta(seconds=5)


class BigscreenDataError(RuntimeError):
    """Stored bigscreen state violates the bounded read contract."""


@dataclass(frozen=True, slots=True)
class BigscreenRecords:
    room: Mapping[str, Any] | None
    heat_points: tuple[Mapping[str, Any], ...]
    metric_points: tuple[Mapping[str, Any], ...]


class BigscreenRepository(Protocol):
    async def load(self) -> BigscreenRecords: ...


class DatabaseProvider(Protocol):
    def session(self) -> Any: ...


class DatabaseBigscreenRepository:
    """Select deterministic temperature and KPI point candidates."""

    _TEMPERATURE_PREDICATE = """
      p.spot_type = 1
      AND p.unit IN ('℃', '°C', '°c')
      AND p.name ILIKE '%温度%'
      AND NOT p.is_deleted
      AND NOT d.is_deleted
    """

    def __init__(self, database: DatabaseProvider) -> None:
        self._database = database

    async def load(self) -> BigscreenRecords:
        async with self._database.session() as session:
            room_result = await session.execute(
                text(
                    f"""
                    SELECT
                      s.resource_id,
                      s.name,
                      count(*)::integer AS temperature_points
                    FROM spaces AS s
                    JOIN devices AS d
                      ON d.parent_id = s.resource_id
                    JOIN points AS p
                      ON p.parent_id = d.resource_id
                    WHERE s.space_type = 5
                      AND NOT s.is_deleted
                      AND {self._TEMPERATURE_PREDICATE}
                    GROUP BY s.resource_id, s.name
                    ORDER BY
                      temperature_points DESC,
                      s.name,
                      s.resource_id
                    LIMIT 1
                    """
                )
            )
            room_row = room_result.mappings().one_or_none()
            heat_rows: tuple[dict[str, Any], ...] = ()
            if room_row is not None:
                room_id = room_row["resource_id"]
                heat_result = await session.execute(
                    text(
                        f"""
                        SELECT
                          p.resource_id,
                          p.name,
                          d.name AS device_name
                        FROM points AS p
                        JOIN devices AS d
                          ON d.resource_id = p.parent_id
                        WHERE d.parent_id = :room_id
                          AND {self._TEMPERATURE_PREDICATE}
                        ORDER BY d.name, p.name, p.resource_id
                        LIMIT 60
                        """
                    ),
                    {"room_id": room_id},
                )
                heat_rows = tuple(
                    dict(row)
                    for row in heat_result.mappings().all()
                )
            metric_result = await session.execute(
                text(
                    """
                    SELECT
                      p.resource_id,
                      CASE
                        WHEN p.name ILIKE '%PUE%'
                          THEN 'pue'
                        WHEN p.name ILIKE '%IT%'
                          AND p.name ILIKE '%负载%'
                          THEN 'it_load'
                        WHEN (
                          d.name ILIKE '%UPS%'
                          OR d.device_type ILIKE '%UPS%'
                        )
                          AND p.name ILIKE '%负载%'
                          THEN 'ups_load'
                      END AS metric
                    FROM points AS p
                    JOIN devices AS d
                      ON d.resource_id = p.parent_id
                    WHERE p.spot_type = 1
                      AND NOT p.is_deleted
                      AND NOT d.is_deleted
                      AND (
                        p.name ILIKE '%PUE%'
                        OR (
                          p.name ILIKE '%IT%'
                          AND p.name ILIKE '%负载%'
                        )
                        OR (
                          (
                            d.name ILIKE '%UPS%'
                            OR d.device_type ILIKE '%UPS%'
                          )
                          AND p.name ILIKE '%负载%'
                        )
                      )
                    ORDER BY metric, p.resource_id
                    LIMIT 1000
                    """
                )
            )
        return BigscreenRecords(
            room=(
                None
                if room_row is None
                else {
                    "resource_id": room_row["resource_id"],
                    "name": room_row["name"],
                }
            ),
            heat_points=heat_rows,
            metric_points=tuple(
                dict(row)
                for row in metric_result.mappings().all()
            ),
        )


class BigscreenQueryService:
    def __init__(
        self,
        *,
        repository: BigscreenRepository,
        redis: Any,
        wall_clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._repository = repository
        self._redis = redis
        self._wall_clock = wall_clock

    async def snapshot(self) -> dict[str, Any]:
        now = _aware_utc(self._wall_clock())
        records = await self._repository.load()
        room = _room(records.room)
        heat_rows = _heat_rows(records.heat_points)
        metric_rows = _metric_rows(records.metric_points)
        if room is None and heat_rows:
            raise BigscreenDataError("heatmap exists without room")

        point_ids = [
            row["resource_id"]
            for row in (*heat_rows, *metric_rows)
        ]
        if len(point_ids) != len(set(point_ids)):
            raise BigscreenDataError("duplicate bigscreen point")
        raw_values = (
            []
            if not point_ids
            else await self._redis.hmget(
                "dcm:realtime:points",
                point_ids,
            )
        )
        if not isinstance(raw_values, (list, tuple)) or len(
            raw_values
        ) != len(point_ids):
            raise BigscreenDataError("invalid realtime point response")
        readings = {
            point_id: _reading(raw, now)
            for point_id, raw in zip(
                point_ids,
                raw_values,
                strict=True,
            )
        }
        heatmap = [
            _heat_payload(row, readings[row["resource_id"]])
            for row in heat_rows
        ]
        grouped: dict[str, list[_Reading]] = {
            metric: [] for metric in _METRICS
        }
        for row in metric_rows:
            reading = readings[row["resource_id"]]
            if reading is not None:
                grouped[row["metric"]].append(reading)
        heat_readings = [
            reading
            for row in heat_rows
            if (
                reading := readings[row["resource_id"]]
            ) is not None
        ]
        return {
            "generated_at": now.isoformat(),
            "room": room,
            "heatmap": heatmap,
            "kpis": {
                "pue": _metric(grouped["pue"], precision=2),
                "it_load": _metric(
                    grouped["it_load"],
                    precision=1,
                ),
                "cold_aisle_temp": _metric(
                    heat_readings,
                    precision=1,
                ),
                "ups_load": _metric(
                    grouped["ups_load"],
                    precision=1,
                ),
            },
        }


@dataclass(frozen=True, slots=True)
class _Reading:
    value: float
    saved_at: datetime
    stale: bool


def _room(raw: Mapping[str, Any] | None) -> dict[str, str] | None:
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise BigscreenDataError("invalid bigscreen room")
    return {
        "resource_id": _text(
            raw.get("resource_id"),
            "room resource id",
        ),
        "name": _text(raw.get("name"), "room name"),
    }


def _heat_rows(
    rows: tuple[Mapping[str, Any], ...],
) -> tuple[dict[str, str], ...]:
    if not isinstance(rows, tuple) or len(rows) > 60:
        raise BigscreenDataError("invalid heatmap bounds")
    return tuple(
        {
            "resource_id": _text(
                row.get("resource_id"),
                "heat point id",
            ),
            "name": _text(row.get("name"), "heat point name"),
            "device_name": _text(
                row.get("device_name"),
                "heat device name",
            ),
        }
        for row in rows
        if _mapping(row, "heat point")
    )


def _metric_rows(
    rows: tuple[Mapping[str, Any], ...],
) -> tuple[dict[str, str], ...]:
    if not isinstance(rows, tuple) or len(rows) > 1000:
        raise BigscreenDataError("invalid metric point bounds")
    normalized: list[dict[str, str]] = []
    for row in rows:
        _mapping(row, "metric point")
        metric = row.get("metric")
        if metric not in _METRICS:
            raise BigscreenDataError("invalid metric key")
        normalized.append(
            {
                "resource_id": _text(
                    row.get("resource_id"),
                    "metric point id",
                ),
                "metric": metric,
            }
        )
    return tuple(normalized)


def _mapping(
    value: object,
    field: str,
) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise BigscreenDataError(f"invalid {field}")
    return value


def _text(value: object, field: str) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 256
        or any(ord(character) < 32 for character in value)
    ):
        raise BigscreenDataError(f"invalid {field}")
    return value


def _reading(raw: object, now: datetime) -> _Reading | None:
    try:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        payload = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(payload, Mapping):
            return None
        value = payload.get("value")
        save_time = payload.get("save_time")
        if (
            not isinstance(value, str)
            or not value
            or not math.isfinite(float(value))
            or isinstance(save_time, bool)
            or not isinstance(save_time, (int, float))
            or not math.isfinite(float(save_time))
        ):
            return None
        saved_at = datetime.fromtimestamp(float(save_time), tz=UTC)
    except (
        json.JSONDecodeError,
        OverflowError,
        OSError,
        TypeError,
        UnicodeDecodeError,
        ValueError,
    ):
        return None
    age = now - saved_at
    return _Reading(
        value=float(value),
        saved_at=saved_at,
        stale=age >= _FRESHNESS or age < -_FUTURE_TOLERANCE,
    )


def _heat_payload(
    row: Mapping[str, str],
    reading: _Reading | None,
) -> dict[str, Any]:
    return {
        "point_id": row["resource_id"],
        "name": row["name"],
        "device_name": row["device_name"],
        "value": None if reading is None else reading.value,
        "save_time": (
            None
            if reading is None
            else reading.saved_at.isoformat()
        ),
        "stale": reading is None or reading.stale,
    }


def _metric(
    readings: list[_Reading],
    *,
    precision: int,
) -> dict[str, Any]:
    selected = [reading for reading in readings if not reading.stale]
    stale = False
    if not selected:
        selected = readings
        stale = True
    if not selected:
        return {
            "value": None,
            "save_time": None,
            "stale": True,
            "samples": 0,
        }
    return {
        "value": round(
            sum(reading.value for reading in selected) / len(selected),
            precision,
        ),
        "save_time": min(
            reading.saved_at for reading in selected
        ).isoformat(),
        "stale": stale,
        "samples": len(selected),
    }


def _aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise BigscreenDataError("bigscreen clock must include timezone")
    return value.astimezone(UTC)
