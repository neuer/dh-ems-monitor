from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from sqlalchemy import text


class OverviewDataError(RuntimeError):
    """Stored overview state violates the internal read contract."""


@dataclass(frozen=True, slots=True)
class OverviewRecords:
    devices: tuple[dict[str, Any], ...]
    alarm_by_level: tuple[dict[str, Any], ...]
    alarm_by_device_type: tuple[dict[str, Any], ...]
    recent_alarms: tuple[dict[str, Any], ...]
    trend: tuple[dict[str, Any], ...]


class OverviewRepository(Protocol):
    async def load(
        self,
        *,
        window_start: datetime,
        window_end: datetime,
        stale_ids: set[str],
    ) -> OverviewRecords: ...


class DatabaseProvider(Protocol):
    def session(self) -> Any: ...


class DatabaseOverviewRepository:
    """Load a bounded, internally consistent overview snapshot."""

    _ACTIVE_ALARM = """
      a.occurred
      AND NOT a.recovered
      AND NOT a.manual_closed
    """

    def __init__(self, database: DatabaseProvider) -> None:
        self._database = database

    async def load(
        self,
        *,
        window_start: datetime,
        window_end: datetime,
        stale_ids: set[str],
    ) -> OverviewRecords:
        del stale_ids
        params = {
            "window_start": window_start,
            "window_end": window_end,
        }
        async with self._database.session() as session:
            devices_result = await session.execute(
                text(
                    """
                    SELECT resource_id, name, device_type, comm_status
                    FROM devices
                    WHERE NOT is_deleted
                    ORDER BY name, resource_id
                    """
                )
            )
            levels_result = await session.execute(
                text(
                    f"""
                    SELECT level, count(*)::integer AS count
                    FROM alarms AS a
                    WHERE {self._ACTIVE_ALARM}
                      AND level BETWEEN 1 AND 5
                    GROUP BY level
                    ORDER BY level
                    """
                )
            )
            types_result = await session.execute(
                text(
                    f"""
                    SELECT
                      COALESCE(pd.device_type, dd.device_type, '')
                        AS device_type,
                      count(*)::integer AS count
                    FROM alarms AS a
                    LEFT JOIN points AS p
                      ON a.resource_kind = 'point'
                     AND p.resource_id = a.resource_id
                     AND NOT p.is_deleted
                    LEFT JOIN devices AS pd
                      ON pd.resource_id = p.parent_id
                     AND NOT pd.is_deleted
                    LEFT JOIN devices AS dd
                      ON a.resource_kind = 'device'
                     AND dd.resource_id = a.resource_id
                     AND NOT dd.is_deleted
                    WHERE {self._ACTIVE_ALARM}
                      AND (
                        pd.resource_id IS NOT NULL
                        OR dd.resource_id IS NOT NULL
                      )
                    GROUP BY COALESCE(pd.device_type, dd.device_type, '')
                    ORDER BY device_type
                    """
                )
            )
            recent_result = await session.execute(
                text(
                    """
                    SELECT
                      guid, resource_id, resource_kind, occurred, level,
                      event_type, content, snapshot, event_time,
                      event_location, event_source, masked, silenced,
                      storm_merged, dedup_count, dedup_parent_guid,
                      last_occur_at, recovered, recover_time,
                      recover_source, acked, ack_by, ack_time, ack_note,
                      manual_closed, closed_by, closed_time, closed_note,
                      remind_count, ems_accept_time, ems_confirm_time
                    FROM alarms
                    WHERE occurred
                    ORDER BY event_time DESC NULLS LAST, guid
                    LIMIT 20
                    """
                )
            )
            trend_result = await session.execute(
                text(
                    """
                    SELECT
                      date_trunc('hour', event_time) AS bucket,
                      level,
                      count(*)::integer AS count
                    FROM alarms
                    WHERE occurred
                      AND event_time >= :window_start
                      AND event_time < :window_end
                      AND level BETWEEN 1 AND 5
                    GROUP BY bucket, level
                    ORDER BY bucket, level
                    """
                ),
                params,
            )
        return OverviewRecords(
            devices=_mapping_rows(devices_result),
            alarm_by_level=_mapping_rows(levels_result),
            alarm_by_device_type=_mapping_rows(types_result),
            recent_alarms=_mapping_rows(recent_result),
            trend=_mapping_rows(trend_result),
        )


@dataclass(frozen=True, slots=True)
class _SubsystemDefinition:
    name: str
    en: str
    abbr: str
    keywords: tuple[str, ...]


_SUBSYSTEMS = (
    _SubsystemDefinition(
        "供配电",
        "POWER",
        "PWR",
        ("ups", "配电", "电池", "发电", "柴油", "电力", "pdu", "ats"),
    ),
    _SubsystemDefinition(
        "制冷暖通",
        "HVAC",
        "HVAC",
        ("空调", "冷水", "冷却", "制冷", "风机", "hvac"),
    ),
    _SubsystemDefinition(
        "环境动力",
        "ENVIRONMENT",
        "ENV",
        (),
    ),
    _SubsystemDefinition(
        "消防",
        "FIRE",
        "FIRE",
        ("消防", "烟感", "火灾"),
    ),
    _SubsystemDefinition(
        "安防",
        "SECURITY",
        "SEC",
        ("门禁", "安防", "视频", "红外"),
    ),
)


class OverviewQueryService:
    def __init__(
        self,
        *,
        repository: OverviewRepository,
        redis: Any,
        wall_clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._repository = repository
        self._redis = redis
        self._wall_clock = wall_clock

    async def snapshot(self) -> dict[str, Any]:
        now = _aware_utc(self._wall_clock(), field="wall clock")
        current_hour = now.replace(minute=0, second=0, microsecond=0)
        window_start = current_hour - timedelta(hours=23)
        stale_raw = await self._redis.smembers(
            "dcm:devices:data-stale"
        )
        stale_ids = {_text(item, field="stale device id") for item in stale_raw}

        (
            records,
            token_exists,
            connected_since,
            last_healthy_at,
            data_push,
            alarm_push,
            data_backlog,
            alarm_backlog,
        ) = await asyncio.gather(
            self._repository.load(
                window_start=window_start,
                window_end=now,
                stale_ids=stale_ids,
            ),
            self._redis.exists("dcm:ems:active_token"),
            self._redis.get("dcm:ems:connected_since"),
            self._redis.get("dcm:ems:last_healthy_at"),
            self._redis.hgetall("dcm:collector:data-push"),
            self._redis.hgetall("dcm:collector:alarm-push"),
            self._redis.xlen("dcm:ingress:data"),
            self._redis.xlen("dcm:ingress:alarm"),
        )
        devices, subsystem_devices = _devices(
            records.devices,
            stale_ids=stale_ids,
        )
        alarm_by_level = _alarm_levels(records.alarm_by_level)
        subsystem_alarms = _subsystem_alarm_counts(
            records.alarm_by_device_type
        )
        connected_at = _redis_datetime_value(
            connected_since,
            field="connected_since",
        )
        healthy_at = _redis_datetime_value(
            last_healthy_at,
            field="last_healthy_at",
        )
        checkpoint_age = (
            (now - healthy_at).total_seconds()
            if healthy_at is not None
            else None
        )
        online = (
            bool(token_exists)
            and connected_at is not None
            and checkpoint_age is not None
            and -5 <= checkpoint_age <= 60
        )

        return {
            "generated_at": now.isoformat(),
            "alarm_by_level": alarm_by_level,
            "devices": devices,
            "subsystems": _subsystem_payload(
                subsystem_devices,
                subsystem_alarms,
            ),
            "link": {
                "online": online,
                "connected_since": (
                    connected_at.isoformat()
                    if online
                    else None
                ),
                "last_data_push_at": _hash_datetime(
                    data_push,
                    field="last_data_push_at",
                ),
                "last_alarm_push_at": _hash_datetime(
                    alarm_push,
                    field="last_alarm_push_at",
                ),
                "queue_backlog": _non_negative_int(
                    data_backlog,
                    field="data queue backlog",
                )
                + _non_negative_int(
                    alarm_backlog,
                    field="alarm queue backlog",
                ),
            },
            "recent_alarms": [
                _serialize_alarm(row) for row in records.recent_alarms
            ],
            "trend_24h": _trend(
                records.trend,
                window_start=window_start,
            ),
        }


def _mapping_rows(result: Any) -> tuple[dict[str, Any], ...]:
    return tuple(dict(row) for row in result.mappings().all())


def _devices(
    rows: tuple[dict[str, Any], ...],
    *,
    stale_ids: set[str],
) -> tuple[dict[str, Any], dict[str, tuple[int, int]]]:
    total = 0
    online = 0
    offline_names: list[str] = []
    subsystems = {
        definition.name: [0, 0] for definition in _SUBSYSTEMS
    }
    seen: set[str] = set()
    for row in rows:
        resource_id = _text(row.get("resource_id"), field="device id")
        if resource_id in seen:
            raise OverviewDataError("duplicate overview device")
        seen.add(resource_id)
        name = _text(row.get("name"), field="device name")
        device_type = _optional_text(
            row.get("device_type"),
            field="device type",
        )
        status = row.get("comm_status")
        if status not in (0, 1):
            raise OverviewDataError("invalid device communication status")
        is_online = status == 1 and resource_id not in stale_ids
        subsystem = _classify(device_type)
        counters = subsystems[subsystem.name]
        counters[0] += 1
        counters[1] += int(is_online)
        total += 1
        online += int(is_online)
        if not is_online:
            offline_names.append(name)
    return (
        {
            "total": total,
            "online": online,
            "offline": total - online,
            "offline_list": sorted(offline_names),
        },
        {
            name: (counts[0], counts[1])
            for name, counts in subsystems.items()
        },
    )


def _alarm_levels(rows: tuple[dict[str, Any], ...]) -> dict[str, int]:
    result = {str(level): 0 for level in range(1, 6)}
    for row in rows:
        level = row.get("level")
        if not isinstance(level, int) or isinstance(level, bool) or level not in range(
            1,
            6,
        ):
            raise OverviewDataError("invalid overview alarm level")
        result[str(level)] += _non_negative_int(
            row.get("count"),
            field="alarm level count",
        )
    return result


def _subsystem_alarm_counts(
    rows: tuple[dict[str, Any], ...],
) -> dict[str, int]:
    counts = {definition.name: 0 for definition in _SUBSYSTEMS}
    for row in rows:
        device_type = _optional_text(
            row.get("device_type"),
            field="alarm device type",
        )
        counts[_classify(device_type).name] += _non_negative_int(
            row.get("count"),
            field="subsystem alarm count",
        )
    return counts


def _subsystem_payload(
    device_counts: dict[str, tuple[int, int]],
    alarm_counts: dict[str, int],
) -> list[dict[str, Any]]:
    payload = []
    for definition in _SUBSYSTEMS:
        devices, online = device_counts[definition.name]
        health = round(online / devices * 100) if devices else 100
        payload.append(
            {
                "name": definition.name,
                "en": definition.en,
                "abbr": definition.abbr,
                "health": health,
                "devices": devices,
                "online": online,
                "active_alarms": alarm_counts[definition.name],
            }
        )
    return payload


def _classify(device_type: str | None) -> _SubsystemDefinition:
    normalized = (device_type or "").casefold()
    for definition in _SUBSYSTEMS:
        if definition.keywords and any(
            keyword in normalized for keyword in definition.keywords
        ):
            return definition
    return _SUBSYSTEMS[2]


def _serialize_alarm(row: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in row.items():
        if isinstance(value, datetime):
            result[key] = _aware_utc(
                value,
                field=f"alarm {key}",
            ).isoformat()
        else:
            result[key] = value
    event_time = row.get("event_time")
    if event_time is not None and not isinstance(event_time, datetime):
        raise OverviewDataError("invalid alarm event_time")
    return result


def _trend(
    rows: tuple[dict[str, Any], ...],
    *,
    window_start: datetime,
) -> list[dict[str, int]]:
    result = []
    by_bucket: dict[int, dict[str, int]] = {}
    for offset in range(24):
        ts = int((window_start + timedelta(hours=offset)).timestamp())
        item = {
            "ts": ts,
            **{str(level): 0 for level in range(1, 6)},
            "total": 0,
        }
        result.append(item)
        by_bucket[ts] = item
    for row in rows:
        bucket = row.get("bucket")
        if not isinstance(bucket, datetime):
            raise OverviewDataError("invalid trend bucket")
        ts = int(_aware_utc(bucket, field="trend bucket").timestamp())
        level = row.get("level")
        if not isinstance(level, int) or isinstance(level, bool) or level not in range(
            1,
            6,
        ):
            raise OverviewDataError("invalid trend alarm level")
        count = _non_negative_int(
            row.get("count"),
            field="trend alarm count",
        )
        if ts in by_bucket:
            by_bucket[ts][str(level)] += count
            by_bucket[ts]["total"] += count
    return result


def _hash_datetime(value: object, *, field: str) -> str | None:
    if not isinstance(value, Mapping):
        raise OverviewDataError(f"invalid {field} metadata")
    return _redis_datetime(value.get("last_at"), field=field)


def _redis_datetime(value: object, *, field: str) -> str | None:
    parsed = _redis_datetime_value(value, field=field)
    return parsed.isoformat() if parsed is not None else None


def _redis_datetime_value(
    value: object,
    *,
    field: str,
) -> datetime | None:
    if value is None:
        return None
    text_value = _text(value, field=field)
    try:
        parsed = datetime.fromisoformat(text_value)
    except ValueError as exc:
        raise OverviewDataError(f"invalid {field}") from exc
    return _aware_utc(parsed, field=field)


def _aware_utc(value: datetime, *, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise OverviewDataError(f"{field} must be timezone-aware")
    return value.astimezone(UTC)


def _text(value: object, *, field: str) -> str:
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise OverviewDataError(f"invalid {field}") from exc
    if not isinstance(value, str) or not value:
        raise OverviewDataError(f"invalid {field}")
    return value


def _optional_text(value: object, *, field: str) -> str | None:
    if value is None:
        return None
    return _text(value, field=field)


def _non_negative_int(value: object, *, field: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise OverviewDataError(f"invalid {field}")
    return value
