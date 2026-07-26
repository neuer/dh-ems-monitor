from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from sqlalchemy import text


SHANGHAI = ZoneInfo("Asia/Shanghai")
MAX_STATS_RANGE = timedelta(days=365)


class InvalidAlarmStatsQueryError(ValueError):
    """An alarm statistics query is outside the bounded contract."""


class AlarmStatsDataError(RuntimeError):
    """Stored alarm statistics state violates the response contract."""


@dataclass(frozen=True, slots=True)
class AlarmStatsQuery:
    begin: datetime
    end: datetime
    include_silenced: bool


@dataclass(frozen=True, slots=True)
class AlarmStatsRecords:
    summary: Mapping[str, Any]
    previous_total: Any
    by_level: tuple[Mapping[str, Any], ...]
    by_type: tuple[Mapping[str, Any], ...]
    top_devices: tuple[Mapping[str, Any], ...]
    top_points: tuple[Mapping[str, Any], ...]
    daily: tuple[Mapping[str, Any], ...]


class AlarmStatsRepository(Protocol):
    async def query(
        self,
        query: AlarmStatsQuery,
    ) -> AlarmStatsRecords: ...


class DatabaseProvider(Protocol):
    def session(self) -> Any: ...


class DatabaseAlarmStatsRepository:
    def __init__(self, database: DatabaseProvider) -> None:
        self._database = database

    async def query(
        self,
        query: AlarmStatsQuery,
    ) -> AlarmStatsRecords:
        base = (
            "a.occurred "
            "AND a.event_time >= :begin "
            "AND a.event_time < :end"
        )
        eligible = (
            "TRUE"
            if query.include_silenced
            else "NOT a.silenced AND NOT a.masked"
        )
        params = {
            "begin": query.begin,
            "end": query.end,
        }
        duration = query.end - query.begin
        async with self._database.session() as session:
            summary_result = await session.execute(
                text(
                    f"""
                    SELECT
                      count(*) FILTER (WHERE {eligible}) AS total,
                      avg(
                        EXTRACT(EPOCH FROM (a.ack_time - a.event_time))
                      ) FILTER (
                        WHERE {eligible}
                          AND a.acked
                          AND a.ack_time IS NOT NULL
                          AND a.ack_time >= a.event_time
                      ) AS mtta_avg_s,
                      percentile_cont(0.5) WITHIN GROUP (
                        ORDER BY EXTRACT(
                          EPOCH FROM (a.ack_time - a.event_time)
                        )
                      ) FILTER (
                        WHERE {eligible}
                          AND a.acked
                          AND a.ack_time IS NOT NULL
                          AND a.ack_time >= a.event_time
                      ) AS mtta_median_s,
                      avg(
                        EXTRACT(EPOCH FROM (a.recover_time - a.event_time))
                      ) FILTER (
                        WHERE {eligible}
                          AND a.recovered
                          AND a.recover_time IS NOT NULL
                          AND a.recover_time >= a.event_time
                      ) AS mttr_avg_s,
                      count(*) FILTER (
                        WHERE a.silenced OR a.masked
                      ) AS silenced_blocked,
                      count(*) FILTER (
                        WHERE {eligible}
                          AND a.dedup_parent_guid IS NOT NULL
                      ) AS debounce_merged,
                      count(*) FILTER (
                        WHERE {eligible}
                          AND (
                            (a.acked AND a.ack_time IS NULL)
                            OR (NOT a.acked AND a.ack_time IS NOT NULL)
                            OR a.ack_time < a.event_time
                            OR (a.recovered AND a.recover_time IS NULL)
                            OR (
                              NOT a.recovered
                              AND a.recover_time IS NOT NULL
                            )
                            OR a.recover_time < a.event_time
                          )
                      ) AS invalid_lifecycle
                    FROM alarms AS a
                    WHERE {base}
                    """
                ),
                params,
            )
            previous_result = await session.execute(
                text(
                    f"""
                    SELECT count(*)
                    FROM alarms AS a
                    WHERE a.occurred
                      AND a.event_time >= :previous_begin
                      AND a.event_time < :previous_end
                      AND {eligible}
                    """
                ),
                {
                    "previous_begin": query.begin - duration,
                    "previous_end": query.begin,
                },
            )
            level_result = await session.execute(
                text(
                    f"""
                    SELECT a.level, count(*) AS count
                    FROM alarms AS a
                    WHERE {base}
                      AND {eligible}
                    GROUP BY a.level
                    ORDER BY a.level
                    """
                ),
                params,
            )
            type_result = await session.execute(
                text(
                    f"""
                    SELECT a.event_type, count(*) AS count
                    FROM alarms AS a
                    WHERE {base}
                      AND {eligible}
                    GROUP BY a.event_type
                    ORDER BY a.event_type NULLS LAST
                    """
                ),
                params,
            )
            device_result = await session.execute(
                text(
                    f"""
                    WITH alarm_devices AS (
                      SELECT
                        CASE
                          WHEN a.resource_kind = 'device'
                            THEN a.resource_id
                          WHEN a.resource_kind = 'point'
                            THEN point.parent_id
                          ELSE NULL
                        END AS device_id
                      FROM alarms AS a
                      LEFT JOIN points AS point
                        ON a.resource_kind = 'point'
                       AND point.resource_id = a.resource_id
                      WHERE {base}
                        AND {eligible}
                    )
                    SELECT
                      alarm_devices.device_id AS resource_id,
                      COALESCE(
                        max(device.name),
                        alarm_devices.device_id
                      ) AS name,
                      count(*) AS count
                    FROM alarm_devices
                    LEFT JOIN devices AS device
                      ON device.resource_id = alarm_devices.device_id
                    WHERE alarm_devices.device_id IS NOT NULL
                    GROUP BY alarm_devices.device_id
                    ORDER BY count(*) DESC, alarm_devices.device_id
                    LIMIT 10
                    """
                ),
                params,
            )
            point_result = await session.execute(
                text(
                    f"""
                    SELECT
                      a.resource_id,
                      COALESCE(max(point.name), a.resource_id) AS name,
                      count(*) AS count
                    FROM alarms AS a
                    LEFT JOIN points AS point
                      ON point.resource_id = a.resource_id
                    WHERE {base}
                      AND {eligible}
                      AND a.resource_kind = 'point'
                    GROUP BY a.resource_id
                    ORDER BY count(*) DESC, a.resource_id
                    LIMIT 10
                    """
                ),
                params,
            )
            daily_result = await session.execute(
                text(
                    f"""
                    SELECT
                      (
                        a.event_time AT TIME ZONE 'Asia/Shanghai'
                      )::date AS day,
                      a.level,
                      count(*) AS count
                    FROM alarms AS a
                    WHERE {base}
                      AND {eligible}
                    GROUP BY day, a.level
                    ORDER BY day, a.level
                    """
                ),
                params,
            )
        return AlarmStatsRecords(
            summary=summary_result.mappings().one(),
            previous_total=previous_result.scalar_one(),
            by_level=tuple(level_result.mappings().all()),
            by_type=tuple(type_result.mappings().all()),
            top_devices=tuple(device_result.mappings().all()),
            top_points=tuple(point_result.mappings().all()),
            daily=tuple(daily_result.mappings().all()),
        )


class AlarmStatsService:
    def __init__(self, *, repository: AlarmStatsRepository) -> None:
        self._repository = repository

    async def stats(
        self,
        *,
        begin: datetime,
        end: datetime,
        include_silenced: bool,
    ) -> dict[str, Any]:
        begin_utc = _query_time(begin)
        end_utc = _query_time(end)
        if (
            end_utc <= begin_utc
            or end_utc - begin_utc > MAX_STATS_RANGE
        ):
            raise InvalidAlarmStatsQueryError(
                "invalid alarm statistics window"
            )
        if not isinstance(include_silenced, bool):
            raise InvalidAlarmStatsQueryError(
                "invalid alarm statistics inclusion switch"
            )
        query = AlarmStatsQuery(
            begin=begin_utc,
            end=end_utc,
            include_silenced=include_silenced,
        )
        records = await self._repository.query(query)
        return _response(query, records)


def _response(
    query: AlarmStatsQuery,
    records: AlarmStatsRecords,
) -> dict[str, Any]:
    summary = records.summary
    total = _count(summary.get("total"), "total")
    invalid_lifecycle = _count(
        summary.get("invalid_lifecycle"),
        "invalid lifecycle",
    )
    if invalid_lifecycle:
        raise AlarmStatsDataError(
            "stored alarm lifecycle timestamps are invalid"
        )
    previous_total = _count(records.previous_total, "previous total")
    by_level = {str(level): 0 for level in range(1, 6)}
    seen_levels: set[str] = set()
    for row in records.by_level:
        level = _integer(row.get("level"), "level", minimum=1, maximum=5)
        key = str(level)
        if key in seen_levels:
            raise AlarmStatsDataError("duplicate alarm level statistics")
        seen_levels.add(key)
        by_level[key] = _count(row.get("count"), "level count")
    if sum(by_level.values()) != total:
        raise AlarmStatsDataError("alarm level statistics do not sum")

    by_type: dict[str, int] = {}
    for row in records.by_type:
        raw_type = row.get("event_type")
        if raw_type is None:
            key = "unknown"
        else:
            key = str(
                _integer(
                    raw_type,
                    "event type",
                    minimum=-32_768,
                    maximum=32_767,
                )
            )
        if key in by_type:
            raise AlarmStatsDataError("duplicate alarm type statistics")
        by_type[key] = _count(row.get("count"), "type count")
    if sum(by_type.values()) != total:
        raise AlarmStatsDataError("alarm type statistics do not sum")

    daily = _daily(query, records.daily)
    if sum(
        count
        for item in daily
        for count in item["by_level"].values()
    ) != total:
        raise AlarmStatsDataError("daily alarm statistics do not sum")

    return {
        "total": total,
        "delta_pct": (
            None
            if previous_total == 0
            else round(
                (total - previous_total) * 100 / previous_total,
                2,
            )
        ),
        "mtta_avg_s": _optional_metric(
            summary.get("mtta_avg_s"),
            "MTTA average",
        ),
        "mtta_median_s": _optional_metric(
            summary.get("mtta_median_s"),
            "MTTA median",
        ),
        "mttr_avg_s": _optional_metric(
            summary.get("mttr_avg_s"),
            "MTTR average",
        ),
        "by_level": by_level,
        "by_type": by_type,
        "top_devices": _top(records.top_devices, total),
        "top_points": _top(records.top_points, total),
        "daily": daily,
        "silenced_blocked": _count(
            summary.get("silenced_blocked"),
            "silenced or masked count",
        ),
        "debounce_merged": _bounded_count(
            summary.get("debounce_merged"),
            "debounce count",
            maximum=total,
        ),
    }


def _daily(
    query: AlarmStatsQuery,
    rows: tuple[Mapping[str, Any], ...],
) -> list[dict[str, Any]]:
    start_day = query.begin.astimezone(SHANGHAI).date()
    end_day = (
        query.end - timedelta(microseconds=1)
    ).astimezone(SHANGHAI).date()
    values: dict[date, dict[str, int]] = {}
    seen: set[tuple[date, str]] = set()
    for row in rows:
        day = row.get("day")
        if (
            not isinstance(day, date)
            or isinstance(day, datetime)
            or not start_day <= day <= end_day
        ):
            raise AlarmStatsDataError("invalid daily alarm date")
        level = _integer(
            row.get("level"),
            "daily level",
            minimum=1,
            maximum=5,
        )
        levels = values.setdefault(
            day,
            {str(item): 0 for item in range(1, 6)},
        )
        key = str(level)
        identity = (day, key)
        if identity in seen:
            raise AlarmStatsDataError("duplicate daily alarm statistics")
        seen.add(identity)
        levels[key] = _count(row.get("count"), "daily count")

    result: list[dict[str, Any]] = []
    current = start_day
    while current <= end_day:
        result.append(
            {
                "date": current.isoformat(),
                "by_level": values.get(
                    current,
                    {str(level): 0 for level in range(1, 6)},
                ),
            }
        )
        current += timedelta(days=1)
    return result


def _top(
    rows: tuple[Mapping[str, Any], ...],
    total: int,
) -> list[dict[str, Any]]:
    if len(rows) > 10:
        raise AlarmStatsDataError("too many alarm Top rows")
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    previous_count: int | None = None
    for row in rows:
        resource_id = _stored_text(
            row.get("resource_id"),
            "Top resource id",
            maximum=256,
        )
        name = _stored_text(
            row.get("name"),
            "Top resource name",
            maximum=512,
        )
        count = _bounded_count(
            row.get("count"),
            "Top count",
            maximum=total,
        )
        if (
            resource_id in seen
            or (previous_count is not None and count > previous_count)
        ):
            raise AlarmStatsDataError("invalid alarm Top ordering")
        seen.add(resource_id)
        previous_count = count
        result.append(
            {
                "resource_id": resource_id,
                "name": name,
                "count": count,
                "percentage": (
                    0.0
                    if total == 0
                    else round(count * 100 / total, 2)
                ),
            }
        )
    return result


def _query_time(value: object) -> datetime:
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise InvalidAlarmStatsQueryError(
            "invalid alarm statistics timestamp"
        )
    return value.astimezone(UTC)


def _count(value: object, field: str) -> int:
    return _integer(
        value,
        field,
        minimum=0,
        maximum=9_223_372_036_854_775_807,
    )


def _bounded_count(value: object, field: str, *, maximum: int) -> int:
    return _integer(value, field, minimum=0, maximum=maximum)


def _integer(
    value: object,
    field: str,
    *,
    minimum: int,
    maximum: int,
) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not minimum <= value <= maximum
    ):
        raise AlarmStatsDataError(f"invalid alarm statistics {field}")
    return value


def _optional_metric(value: object, field: str) -> float | None:
    if value is None:
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float, Decimal))
    ):
        raise AlarmStatsDataError(f"invalid alarm statistics {field}")
    result = float(value)
    if not math.isfinite(result) or result < 0:
        raise AlarmStatsDataError(f"invalid alarm statistics {field}")
    return round(result, 3)


def _stored_text(value: object, field: str, *, maximum: int) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > maximum
        or any(ord(character) < 32 for character in value)
    ):
        raise AlarmStatsDataError(f"invalid alarm statistics {field}")
    return value
