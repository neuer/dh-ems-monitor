from __future__ import annotations

import asyncio
import json
import logging
import math
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from sqlalchemy import text

from app.collector.backfill import _historical_alarms, _stream_id


LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ActiveAlarmRef:
    guid: str
    resource_id: str
    event_time: datetime


@dataclass(frozen=True, slots=True)
class CollectorRuntimeSettings:
    freshness_threshold_s: int
    backfill_batch_gap_s: float
    reconcile_hour: int
    reconcile_minute: int


class MonitoringRepository(Protocol):
    async def active_alarms(self) -> tuple[ActiveAlarmRef, ...]: ...


class DatabaseMonitoringRepository:
    def __init__(self, database: Any) -> None:
        self._database = database

    async def active_alarms(self) -> tuple[ActiveAlarmRef, ...]:
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    SELECT guid, resource_id, event_time
                    FROM alarms
                    WHERE resource_kind IN ('point', 'device', 'space')
                      AND occurred
                      AND NOT recovered
                      AND NOT manual_closed
                      AND event_time IS NOT NULL
                    ORDER BY event_time, guid
                    """
                )
            )
            rows = result.all()
        alarms: list[ActiveAlarmRef] = []
        for guid, resource_id, event_time in rows:
            if (
                not isinstance(guid, str)
                or not guid
                or not isinstance(resource_id, str)
                or not resource_id
                or not isinstance(event_time, datetime)
                or event_time.tzinfo is None
            ):
                raise ValueError("invalid active alarm row")
            alarms.append(
                ActiveAlarmRef(
                    guid=guid,
                    resource_id=resource_id,
                    event_time=event_time.astimezone(UTC),
                )
            )
        return tuple(alarms)

    async def collector_runtime_settings(
        self,
    ) -> CollectorRuntimeSettings:
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    SELECT key, value
                    FROM app_settings
                    WHERE key IN ('freshness', 'backfill', 'reconcile')
                    """
                )
            )
            values = {
                str(key): value
                for key, value in result.all()
            }
        freshness = values.get("freshness")
        backfill = values.get("backfill")
        reconcile = values.get("reconcile")
        if (
            not isinstance(freshness, Mapping)
            or not isinstance(backfill, Mapping)
            or not isinstance(reconcile, Mapping)
        ):
            raise ValueError("collector settings are unavailable")
        threshold = freshness.get("data_stall_alarm_s")
        if (
            isinstance(threshold, bool)
            or not isinstance(threshold, int)
            or not 60 <= threshold <= 3_600
        ):
            raise ValueError("invalid data freshness threshold")
        batch_gap = backfill.get("batch_gap_s")
        if (
            isinstance(batch_gap, bool)
            or not isinstance(batch_gap, (int, float))
            or not math.isfinite(batch_gap)
            or not 2 <= batch_gap <= 60
        ):
            raise ValueError("invalid backfill batch gap")
        daily_at = reconcile.get("daily_at")
        try:
            hour_text, minute_text = str(daily_at).split(":", 1)
            hour = int(hour_text)
            minute = int(minute_text)
        except (TypeError, ValueError) as exc:
            raise ValueError("invalid reconcile schedule") from exc
        if (
            not isinstance(daily_at, str)
            or len(daily_at) != 5
            or not 0 <= hour <= 23
            or not 0 <= minute <= 59
        ):
            raise ValueError("invalid reconcile schedule")
        return CollectorRuntimeSettings(
            freshness_threshold_s=threshold,
            backfill_batch_gap_s=float(batch_gap),
            reconcile_hour=hour,
            reconcile_minute=minute,
        )

    async def freshness_threshold_s(self) -> int:
        settings = await self.collector_runtime_settings()
        return settings.freshness_threshold_s


class ReconcileClient(Protocol):
    async def offline_alarm(
        self,
        config: object,
        token: str,
        *,
        window_start: datetime,
        window_end: datetime,
        resource_ids: list[str],
        recover_states: list[int] | None = None,
    ) -> dict[str, Any]: ...


class ReconcileSessionManager(Protocol):
    def session_snapshot(self) -> object | None: ...


class AlarmReconciler:
    """Correct missed EMS recovery messages without writing to the EMS."""

    def __init__(
        self,
        *,
        session_manager: ReconcileSessionManager,
        client: ReconcileClient,
        repository: MonitoringRepository,
        redis: Any,
        wall_clock: Callable[[], datetime] = (
            lambda: datetime.now(UTC)
        ),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        status_key: str = "dcm:collector:reconcile-status",
        execution_lock: asyncio.Lock | None = None,
    ) -> None:
        self._session_manager = session_manager
        self._client = client
        self._repository = repository
        self._redis = redis
        self._wall_clock = wall_clock
        self._sleep = sleep
        self._status_key = status_key
        self._lock = execution_lock or asyncio.Lock()

    async def reconcile(self, trigger: str) -> int:
        if trigger not in {"schedule", "backfill"}:
            raise ValueError("invalid alarm reconcile trigger")
        async with self._lock:
            try:
                return await self._reconcile(trigger)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                await self._redis.hset(
                    self._status_key,
                    mapping={
                        "status": "failed",
                        "error_type": type(exc).__name__,
                        "trigger": trigger,
                    },
                )
                raise

    async def _reconcile(self, trigger: str) -> int:
        now = _aware_utc(self._wall_clock(), "reconcile clock")
        active = await self._repository.active_alarms()
        if not active:
            await self._store_success(
                trigger=trigger,
                completed_at=now,
                fixed=0,
            )
            return 0

        snapshot = self._session_manager.session_snapshot()
        if snapshot is None:
            raise RuntimeError("EMS session is unavailable")
        config = getattr(snapshot, "config", None)
        token = getattr(snapshot, "token", None)
        if config is None or not isinstance(token, str) or not token:
            raise RuntimeError("EMS session is unavailable")

        active_by_guid = {alarm.guid: alarm for alarm in active}
        resources = sorted(
            {alarm.resource_id for alarm in active}
        )
        start = min(alarm.event_time for alarm in active)
        if start > now:
            raise ValueError("active alarm time is in the future")

        fixed: set[str] = set()
        seen: set[tuple[str, datetime]] = set()
        for window_start, window_end in _day_slices(start, now):
            response = await self._client.offline_alarm(
                config,
                token,
                window_start=window_start,
                window_end=window_end,
                resource_ids=resources,
                recover_states=[1],
            )
            alarms = _historical_alarms(
                response,
                ingest_source="reconcile",
                expected_resources=frozenset(resources),
                window_start=window_start,
                window_end=window_end,
            )
            for alarm in alarms:
                message_guid = alarm.get("guid")
                active_alarm = active_by_guid.get(str(message_guid))
                if (
                    active_alarm is None
                    or alarm.get("resource_id")
                    != active_alarm.resource_id
                ):
                    continue
                if alarm.get("msg_type") != 1:
                    raise ValueError(
                        "EMS reconcile response contains non-recovery"
                    )
                lifecycle = alarm["event_recover"]["recover_time"]
                recovered_at = datetime.fromtimestamp(lifecycle, UTC)
                key = (str(message_guid), recovered_at)
                if key in seen:
                    continue
                seen.add(key)
                message_id = await self._redis.xadd(
                    "dcm:ingress:alarm",
                    {
                        "kind": "alarm",
                        "payload": json.dumps(
                            alarm,
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ),
                    },
                )
                await self._wait_for_alarm_worker(str(message_id))
                fixed.add(str(message_guid))

        await self._store_success(
            trigger=trigger,
            completed_at=now,
            fixed=len(fixed),
        )
        return len(fixed)

    async def _store_success(
        self,
        *,
        trigger: str,
        completed_at: datetime,
        fixed: int,
    ) -> None:
        await self._redis.hset(
            self._status_key,
            mapping={
                "status": "success",
                "last_at": completed_at.isoformat(),
                "fixed": fixed,
                "trigger": trigger,
            },
        )
        await self._redis.hdel(
            self._status_key,
            "error_type",
        )

    async def _wait_for_alarm_worker(self, message_id: str) -> None:
        target = _stream_id(message_id)
        async with asyncio.timeout(30):
            while True:
                raw_cursor = await self._redis.get(
                    "dcm:worker:alarm-cursor"
                )
                if (
                    raw_cursor is not None
                    and _stream_id(str(raw_cursor)) >= target
                ):
                    return
                await self._sleep(0.05)


# Atomic edge publish for platform self-monitor (issue #7).
# KEYS[1]=active hash, KEYS[2]=alarm stream
# ARGV[1]=alarm_type, ARGV[2]=guid, ARGV[3]=payload json
_PLATFORM_OCCUR_LUA = """
local active = redis.call('HGET', KEYS[1], ARGV[1])
if active then
  return active
end
redis.call('XADD', KEYS[2], '*', 'kind', 'alarm', 'payload', ARGV[3])
redis.call('HSET', KEYS[1], ARGV[1], ARGV[2])
return ARGV[2]
"""

# ARGV[1]=alarm_type, ARGV[2]=payload json with __PLATFORM_GUID__ placeholder
_PLATFORM_RECOVER_LUA = """
local active = redis.call('HGET', KEYS[1], ARGV[1])
if not active then
  return false
end
local payload = string.gsub(ARGV[2], '__PLATFORM_GUID__', active, 2)
redis.call('XADD', KEYS[2], '*', 'kind', 'alarm', 'payload', payload)
redis.call('HDEL', KEYS[1], ARGV[1])
return active
"""

_PLATFORM_GUID_PLACEHOLDER = "__PLATFORM_GUID__"


class PlatformAlarmPublisher:
    """Publish platform incidents through the existing alarm pipeline."""

    def __init__(
        self,
        *,
        redis: Any,
        stream: str = "dcm:ingress:alarm",
        active_key: str = "dcm:platform:active-alarms",
    ) -> None:
        self._redis = redis
        self._stream = stream
        self._active_key = active_key

    async def occur(
        self,
        alarm_type: str,
        *,
        reason: str,
        level: int,
        event_time: datetime,
    ) -> str:
        _validate_platform_alarm(alarm_type, reason, level)
        occurred_at = _aware_utc(event_time, "platform event time")
        guid = str(
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                (
                    f"dh-ems:platform:{alarm_type}:"
                    f"{int(occurred_at.timestamp())}"
                ),
            )
        )
        raw = {
            "guid": guid,
            "resource_id": f"platform:{alarm_type}",
            "msg_type": 0,
            "event_location": "platform",
            "event_source": "collector",
            "masked": 0,
            "event_alarm": {
                "event_type": 701,
                "event_snapshot": "",
                "event_level": str(level),
                "event_time": int(occurred_at.timestamp()),
                "content": reason,
            },
        }
        payload = {
            **raw,
            "_raw_payload": raw,
            "_ingest_source": "platform",
            "_resource_kind": "platform",
        }
        # Atomic edge: XADD + HSET in one Lua so concurrent/crash cannot
        # double-open the same platform alarm type (issue #7).
        result = await self._redis.eval(
            _PLATFORM_OCCUR_LUA,
            2,
            self._active_key,
            self._stream,
            alarm_type,
            guid,
            json.dumps(
                payload,
                ensure_ascii=False,
                separators=(",", ":"),
            ),
        )
        return str(result)

    async def recover(
        self,
        alarm_type: str,
        *,
        event_time: datetime,
        description: str,
    ) -> str | None:
        if not alarm_type or not description:
            raise ValueError("invalid platform alarm recovery")
        recovered_at = _aware_utc(
            event_time,
            "platform recovery time",
        )
        raw = {
            "guid": _PLATFORM_GUID_PLACEHOLDER,
            "resource_id": f"platform:{alarm_type}",
            "msg_type": 1,
            "event_recover": {
                "recover_time": int(recovered_at.timestamp()),
                "recover_des": description,
                "recover_by": "platform",
            },
        }
        payload = {
            **raw,
            "_raw_payload": raw,
            "_ingest_source": "platform",
            "_resource_kind": "platform",
        }
        result = await self._redis.eval(
            _PLATFORM_RECOVER_LUA,
            2,
            self._active_key,
            self._stream,
            alarm_type,
            json.dumps(
                payload,
                ensure_ascii=False,
                separators=(",", ":"),
            ),
        )
        if result is None or result is False:
            return None
        return str(result)


class DataFreshnessMonitor:
    def __init__(
        self,
        *,
        redis: Any,
        publisher: PlatformAlarmPublisher,
        threshold_s: int,
        wall_clock: Callable[[], datetime] = (
            lambda: datetime.now(UTC)
        ),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        check_interval_s: float = 1,
    ) -> None:
        if threshold_s <= 0:
            raise ValueError("freshness threshold must be positive")
        if check_interval_s <= 0:
            raise ValueError("freshness interval must be positive")
        self._redis = redis
        self._publisher = publisher
        self._threshold_s = threshold_s
        self._wall_clock = wall_clock
        self._sleep = sleep
        self._check_interval_s = check_interval_s
        self._task: asyncio.Task[None] | None = None

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def startup(self) -> None:
        now = _aware_utc(self._wall_clock(), "freshness clock")
        await self._redis.setnx(
            "dcm:collector:freshness-started-at",
            now.isoformat(),
        )

    async def start(self) -> None:
        if self.is_running:
            raise RuntimeError("freshness monitor is already running")
        await self.startup()
        self._task = asyncio.create_task(
            self.run(),
            name="collector-data-freshness-monitor",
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

    async def run(self) -> None:
        while True:
            try:
                await self.check_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOGGER.warning(
                    "data freshness check failed: %s",
                    type(exc).__name__,
                )
            await self._sleep(self._check_interval_s)

    async def check_once(self) -> bool:
        now = _aware_utc(self._wall_clock(), "freshness clock")
        data_push = await self._redis.hgetall(
            "dcm:collector:data-push"
        )
        raw_reference = data_push.get("last_at")
        if raw_reference is None:
            raw_reference = await self._redis.get(
                "dcm:collector:freshness-started-at"
            )
        if raw_reference is None:
            await self.startup()
            raw_reference = await self._redis.get(
                "dcm:collector:freshness-started-at"
            )
        reference = _required_aware_datetime(raw_reference)
        stale = (
            now - reference
            >= timedelta(seconds=self._threshold_s)
        )
        state = await self._redis.get(
            "dcm:collector:freshness-state"
        )
        if stale and state != "stale":
            await self._publisher.occur(
                "data_stall",
                reason=(
                    f"EMS 数据推送已中断 "
                    f"{self._threshold_s} 秒"
                ),
                level=1,
                event_time=reference
                + timedelta(seconds=self._threshold_s),
            )
            await self._redis.set(
                "dcm:collector:freshness-state",
                "stale",
            )
        elif not stale and state == "stale":
            await self._publisher.recover(
                "data_stall",
                event_time=now,
                description="EMS 数据推送已恢复",
            )
            await self._redis.set(
                "dcm:collector:freshness-state",
                "healthy",
            )
        elif state is None:
            await self._redis.set(
                "dcm:collector:freshness-state",
                "healthy",
            )
        return stale


def _day_slices(
    start: datetime,
    end: datetime,
) -> tuple[tuple[datetime, datetime], ...]:
    start = _aware_utc(start, "reconcile window start")
    end = _aware_utc(end, "reconcile window end")
    if end < start:
        raise ValueError("invalid reconcile window")
    if end == start:
        return ()
    result: list[tuple[datetime, datetime]] = []
    cursor = start
    while cursor < end:
        window_end = min(cursor + timedelta(days=1), end)
        result.append((cursor, window_end))
        cursor = window_end
    return tuple(result)


def _validate_platform_alarm(
    alarm_type: str,
    reason: str,
    level: int,
) -> None:
    if (
        not alarm_type
        or not reason
        or len(reason) > 500
        or isinstance(level, bool)
        or level not in {1, 2, 3, 4, 5}
    ):
        raise ValueError("invalid platform alarm")


def _aware_utc(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError(f"invalid {name}")
    return value.astimezone(UTC)


def _required_aware_datetime(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("invalid stored timestamp")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("invalid stored timestamp") from exc
    return _aware_utc(parsed, "stored timestamp")
