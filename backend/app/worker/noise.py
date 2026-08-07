from __future__ import annotations

import asyncio
import json
import logging
import math
from collections import Counter, OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Any, Protocol

from sqlalchemy import text

from app.schemas.ems_alarm import AlarmMessage

LOGGER = logging.getLogger(__name__)


# Sentinel so a cached "this point has no parent" is not re-queried.
_MISSING = object()


class NoiseConfigError(RuntimeError):
    """Stored alarm-noise settings violate the internal contract."""


@dataclass(frozen=True, slots=True)
class NoiseConfig:
    debounce_window: timedelta
    storm_window: timedelta
    global_per_min: int
    device_per_min: int
    summary_interval: timedelta


@dataclass(frozen=True, slots=True)
class NoiseDecision:
    dedup_parent_guid: str | None = None
    storm_merged: bool = False


@dataclass(frozen=True, slots=True)
class StormSummary:
    id: int
    window_start: datetime
    window_end: datetime
    first_event_at: datetime
    last_event_at: datetime
    alarm_count: int
    level_counts: dict[str, int]
    device_counts: dict[str, int]


class NoiseReducer(Protocol):
    async def decide(
        self,
        session: Any,
        message: AlarmMessage,
        *,
        silenced: bool,
    ) -> NoiseDecision: ...


class StormSummaryRepository(Protocol):
    async def flush_due(
        self,
        now: datetime,
    ) -> tuple[StormSummary, ...]: ...


def parse_noise_settings(
    values: Mapping[str, object],
) -> NoiseConfig:
    debounce = _setting_mapping(values, "debounce")
    storm = _setting_mapping(values, "storm")
    debounce_window = _minutes_duration(
        debounce.get("window_min"),
        "debounce.window_min",
    )
    summary_interval = _minutes_duration(
        storm.get("summary_interval_min"),
        "storm.summary_interval_min",
    )
    return NoiseConfig(
        debounce_window=debounce_window,
        storm_window=timedelta(minutes=1),
        global_per_min=_positive_integer(
            storm.get("global_per_min"),
            "storm.global_per_min",
        ),
        device_per_min=_positive_integer(
            storm.get("device_per_min"),
            "storm.device_per_min",
        ),
        summary_interval=summary_interval,
    )


class DatabaseNoiseReducer:
    """Decide debounce and storm suppression for one alarm occurrence.

    Issue #67: an alarm storm is exactly when this path runs hottest, and it
    used to re-read the noise settings and the point-to-device mapping for
    every single message. Neither changes between messages in any meaningful
    way, so both are cached with a short TTL and an explicit invalidation
    hook, taking two round trips per alarm off the storm path.
    """

    def __init__(
        self,
        *,
        settings_ttl_s: float = 30.0,
        topology_cache_size: int = 4_096,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        if settings_ttl_s <= 0 or topology_cache_size < 1:
            raise ValueError("invalid noise reducer cache bounds")
        self._settings_ttl_s = settings_ttl_s
        self._topology_cache_size = topology_cache_size
        self._clock = clock
        self._config: NoiseConfig | None = None
        self._config_loaded_at = 0.0
        self._device_ids: OrderedDict[str, str | None] = OrderedDict()

    def invalidate(self) -> None:
        """Drop both caches after a settings or topology change."""
        self._config = None
        self._device_ids.clear()

    async def _config_for(self, session: Any) -> NoiseConfig:
        cached = self._config
        now = self._clock()
        if (
            cached is not None
            and now - self._config_loaded_at < self._settings_ttl_s
        ):
            return cached
        config = await _load_noise_config(session)
        self._config = config
        self._config_loaded_at = now
        return config

    async def _cached_device_id(
        self,
        session: Any,
        *,
        resource_kind: str,
        resource_id: str,
    ) -> str | None:
        if resource_kind == "device":
            return resource_id
        if resource_kind != "point":
            return None
        cached = self._device_ids.get(resource_id, _MISSING)
        if cached is not _MISSING:
            self._device_ids.move_to_end(resource_id)
            return cached  # type: ignore[return-value]
        device_id = await _device_id(
            session,
            resource_kind=resource_kind,
            resource_id=resource_id,
        )
        self._device_ids[resource_id] = device_id
        if len(self._device_ids) > self._topology_cache_size:
            self._device_ids.popitem(last=False)
        return device_id

    async def decide(
        self,
        session: Any,
        message: AlarmMessage,
        *,
        silenced: bool,
    ) -> NoiseDecision:
        if silenced or message.masked:
            return NoiseDecision()
        if message.msg_type != 0:
            raise ValueError("noise reduction only accepts alarm occurrences")
        if message.lifecycle_time is None:
            raise ValueError("alarm occurrence has no lifecycle time")

        existing_result = await session.execute(
            text(
                """
                SELECT occurred, dedup_parent_guid, storm_merged
                FROM alarms
                WHERE guid = :guid
                FOR UPDATE
                """
            ),
            {"guid": message.guid},
        )
        existing = existing_result.mappings().one_or_none()
        if existing is not None and _stored_bool(
            existing.get("occurred"),
            "alarms.occurred",
        ):
            parent = existing.get("dedup_parent_guid")
            if parent is not None and (not isinstance(parent, str) or not parent):
                raise NoiseConfigError("invalid alarms.dedup_parent_guid")
            return NoiseDecision(
                dedup_parent_guid=parent,
                storm_merged=_stored_bool(
                    existing.get("storm_merged"),
                    "alarms.storm_merged",
                ),
            )

        config = await self._config_for(session)
        occurred_at = message.lifecycle_time
        dedup_result = await session.execute(
            text(
                """
                SELECT a.guid
                FROM alarms AS a
                WHERE a.occurred
                  AND NOT a.manual_closed
                  AND a.resource_kind = :resource_kind
                  AND a.resource_id = :resource_id
                  AND a.event_type IS NOT DISTINCT FROM :event_type
                  AND NOT a.silenced
                  AND NOT a.masked
                  AND a.dedup_parent_guid IS NULL
                  AND a.event_time > :window_start
                  AND a.event_time <= :occurred_at
                ORDER BY a.event_time, a.guid
                LIMIT 1
                FOR UPDATE
                """
            ),
            {
                "resource_kind": message.resource_kind,
                "resource_id": message.resource_id,
                "event_type": message.event_type,
                "window_start": occurred_at - config.debounce_window,
                "occurred_at": occurred_at,
            },
        )
        parent = dedup_result.scalar_one_or_none()
        if parent is not None:
            if not isinstance(parent, str) or not parent:
                raise NoiseConfigError("invalid debounce parent guid")
            await session.execute(
                text(
                    """
                    UPDATE alarms
                    SET dedup_count = dedup_count + 1,
                        last_occur_at = GREATEST(
                          COALESCE(last_occur_at, event_time),
                          :occurred_at
                        ),
                        updated_at = now()
                    WHERE guid = :guid
                    """
                ),
                {
                    "guid": parent,
                    "occurred_at": occurred_at,
                },
            )
            return NoiseDecision(dedup_parent_guid=parent)

        if message.ingest_source == "init":
            return NoiseDecision()

        device_id = await self._cached_device_id(
            session,
            resource_kind=message.resource_kind,
            resource_id=message.resource_id,
        )
        count_result = await session.execute(
            text(
                """
                SELECT
                  count(*)::integer AS global_count,
                  count(*) FILTER (
                    WHERE CAST(:device_id AS text) IS NOT NULL
                      AND CASE
                        WHEN a.resource_kind = 'point' THEN p.parent_id
                        WHEN a.resource_kind = 'device' THEN a.resource_id
                        ELSE NULL
                      END = CAST(:device_id AS text)
                  )::integer AS device_count
                FROM alarms AS a
                LEFT JOIN points AS p
                  ON a.resource_kind = 'point'
                 AND p.resource_id = a.resource_id
                WHERE a.occurred
                  AND NOT a.recovered
                  AND NOT a.manual_closed
                  AND NOT a.silenced
                  AND NOT a.masked
                  AND a.dedup_parent_guid IS NULL
                  AND a.event_time > :window_start
                  AND a.event_time <= :occurred_at
                """
            ),
            {
                "device_id": device_id,
                "window_start": occurred_at - config.storm_window,
                "occurred_at": occurred_at,
            },
        )
        counts = count_result.mappings().one()
        global_count = _stored_nonnegative_integer(
            counts.get("global_count"),
            "storm global count",
        )
        device_count = _stored_nonnegative_integer(
            counts.get("device_count"),
            "storm device count",
        )
        return NoiseDecision(
            storm_merged=(
                global_count + 1 > config.global_per_min
                or (
                    device_id is not None
                    and device_count + 1 > config.device_per_min
                )
            )
        )


class DatabaseStormSummaryRepository:
    def __init__(self, *, database: Any) -> None:
        self._database = database

    async def flush_due(
        self,
        now: datetime,
    ) -> tuple[StormSummary, ...]:
        normalized_now = _utc_datetime(now, "storm summary clock")
        async with self._database.session() as session:
            first_result = await session.execute(
                text(
                    """
                    SELECT min(created_at)
                    FROM alarms
                    WHERE occurred
                      AND storm_merged
                      AND storm_summary_id IS NULL
                    """
                )
            )
            raw_window_start = first_result.scalar_one_or_none()
            if raw_window_start is None:
                return ()
            config = await _load_noise_config(session)
            window_start = _utc_datetime(
                raw_window_start,
                "storm summary window start",
            )
            window_end = window_start + config.summary_interval
            if normalized_now < window_end:
                return ()

            due_result = await session.execute(
                text(
                    """
                    SELECT
                      a.guid, a.event_time, a.created_at, a.level,
                      CASE
                        WHEN a.resource_kind = 'point' THEN p.parent_id
                        WHEN a.resource_kind = 'device' THEN a.resource_id
                        ELSE NULL
                      END AS device_id
                    FROM alarms AS a
                    LEFT JOIN points AS p
                      ON a.resource_kind = 'point'
                     AND p.resource_id = a.resource_id
                    WHERE a.occurred
                      AND a.storm_merged
                      AND a.storm_summary_id IS NULL
                      AND a.created_at < :window_end
                    ORDER BY a.created_at, a.guid
                    FOR UPDATE OF a SKIP LOCKED
                    """
                ),
                {"window_end": window_end},
            )
            rows = due_result.mappings().all()
            if not rows:
                return ()

            guids: list[str] = []
            event_times: list[datetime] = []
            levels: Counter[str] = Counter()
            devices: Counter[str] = Counter()
            for row in rows:
                guid = row.get("guid")
                if not isinstance(guid, str) or not guid:
                    raise NoiseConfigError("invalid storm alarm guid")
                guids.append(guid)
                event_times.append(
                    _utc_datetime(
                        row.get("event_time"),
                        "storm alarm event_time",
                    )
                )
                level = _stored_positive_integer(
                    row.get("level"),
                    "storm alarm level",
                )
                levels[str(level)] += 1
                device_id = row.get("device_id")
                if device_id is not None:
                    if not isinstance(device_id, str) or not device_id:
                        raise NoiseConfigError("invalid storm alarm device_id")
                    devices[device_id] += 1

            level_counts = dict(sorted(levels.items()))
            device_counts = dict(sorted(devices.items()))
            first_event_at = min(event_times)
            last_event_at = max(event_times)
            insert_result = await session.execute(
                text(
                    """
                    INSERT INTO storm_summary_outbox (
                      window_start, window_end,
                      first_event_at, last_event_at,
                      alarm_count, level_counts, device_counts
                    )
                    VALUES (
                      :window_start, :window_end,
                      :first_event_at, :last_event_at,
                      :alarm_count,
                      CAST(:level_counts AS jsonb),
                      CAST(:device_counts AS jsonb)
                    )
                    RETURNING id
                    """
                ),
                {
                    "window_start": window_start,
                    "window_end": window_end,
                    "first_event_at": first_event_at,
                    "last_event_at": last_event_at,
                    "alarm_count": len(guids),
                    "level_counts": json.dumps(
                        level_counts,
                        separators=(",", ":"),
                    ),
                    "device_counts": json.dumps(
                        device_counts,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                },
            )
            summary_id = _stored_positive_integer(
                insert_result.scalar_one(),
                "storm summary id",
            )
            await session.execute(
                text(
                    """
                    UPDATE alarms
                    SET storm_summary_id = :summary_id,
                        updated_at = now()
                    WHERE guid = ANY(CAST(:guids AS text[]))
                      AND storm_summary_id IS NULL
                    """
                ),
                {
                    "summary_id": summary_id,
                    "guids": guids,
                },
            )
            await session.commit()
            return (
                StormSummary(
                    id=summary_id,
                    window_start=window_start,
                    window_end=window_end,
                    first_event_at=first_event_at,
                    last_event_at=last_event_at,
                    alarm_count=len(guids),
                    level_counts=level_counts,
                    device_counts=device_counts,
                ),
            )


class StormSummaryScheduler:
    def __init__(
        self,
        *,
        repository: StormSummaryRepository,
        poll_interval_s: float = 1,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        wall_clock: Callable[[], datetime] = (lambda: datetime.now(UTC)),
    ) -> None:
        if (
            isinstance(poll_interval_s, bool)
            or not isinstance(poll_interval_s, (int, float))
            or not math.isfinite(float(poll_interval_s))
            or poll_interval_s <= 0
        ):
            raise ValueError("poll_interval_s must be positive")
        self._repository = repository
        self._poll_interval_s = float(poll_interval_s)
        self._sleep = sleep
        self._wall_clock = wall_clock
        self._task: asyncio.Task[None] | None = None

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        if self.is_running:
            raise RuntimeError("storm summary scheduler is already running")
        self._task = asyncio.create_task(
            self.run(),
            name="worker-storm-summary-scheduler",
        )

    async def stop(self) -> None:
        task = self._task
        self._task = None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    async def wait(self) -> None:
        task = self._task
        if task is None:
            raise RuntimeError("storm summary scheduler is not running")
        await asyncio.shield(task)

    async def run_once(self) -> tuple[StormSummary, ...]:
        return await self._repository.flush_due(self._wall_clock())

    async def run(self) -> None:
        while True:
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOGGER.warning(
                    "storm summary scheduler failed: %s",
                    type(exc).__name__,
                )
            await self._sleep(self._poll_interval_s)


async def _load_noise_config(session: Any) -> NoiseConfig:
    result = await session.execute(
        text(
            """
            SELECT key, value
            FROM app_settings
            WHERE key IN ('debounce', 'storm')
            FOR SHARE
            """
        )
    )
    rows = result.mappings().all()
    values: dict[str, object] = {}
    for row in rows:
        key = row.get("key")
        if not isinstance(key, str) or key not in {"debounce", "storm"}:
            raise NoiseConfigError("invalid alarm-noise setting key")
        if key in values:
            raise NoiseConfigError(f"duplicate app_settings.{key}")
        values[key] = row.get("value")
    return parse_noise_settings(values)


async def _device_id(
    session: Any,
    *,
    resource_kind: str,
    resource_id: str,
) -> str | None:
    if resource_kind == "device":
        return resource_id
    if resource_kind != "point":
        return None
    result = await session.execute(
        text(
            """
            SELECT parent_id
            FROM points
            WHERE resource_id = :resource_id
            """
        ),
        {"resource_id": resource_id},
    )
    value = result.scalar_one_or_none()
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise NoiseConfigError("invalid point parent_id")
    return value


def _setting_mapping(
    values: Mapping[str, object],
    key: str,
) -> Mapping[str, object]:
    value = values.get(key)
    if not isinstance(value, Mapping):
        raise NoiseConfigError(f"app_settings.{key} is missing or invalid")
    return value


def _positive_number(value: object, name: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
        or value <= 0
    ):
        raise NoiseConfigError(f"app_settings.{name} is invalid")
    return float(value)


def _minutes_duration(value: object, name: str) -> timedelta:
    minutes = _positive_number(value, name)
    try:
        return timedelta(minutes=minutes)
    except OverflowError as exc:
        raise NoiseConfigError(f"app_settings.{name} is invalid") from exc


def _positive_integer(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise NoiseConfigError(f"app_settings.{name} is invalid")
    return value


def _stored_bool(value: object, name: str) -> bool:
    if not isinstance(value, bool):
        raise NoiseConfigError(f"invalid {name}")
    return value


def _stored_nonnegative_integer(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise NoiseConfigError(f"invalid {name}")
    return value


def _stored_positive_integer(value: object, name: str) -> int:
    result = _stored_nonnegative_integer(value, name)
    if result == 0:
        raise NoiseConfigError(f"invalid {name}")
    return result


def _utc_datetime(value: object, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise NoiseConfigError(f"invalid {name}")
    return value.astimezone(UTC)
