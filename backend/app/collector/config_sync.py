from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
import logging
from time import monotonic
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import Text, bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

from app.collector.session import (
    EmsConnectionConfig,
    EmsSessionSnapshot,
)


LOGGER = logging.getLogger("collector.config_sync")


class ConfigSyncError(RuntimeError):
    """A safe, non-sensitive configuration synchronization failure."""


@dataclass(frozen=True, slots=True)
class EmsSpace:
    resource_id: str
    name: str
    space_type: int
    parent_id: str
    location: str


@dataclass(frozen=True, slots=True)
class EmsDevice:
    resource_id: str
    name: str
    device_type: str
    parent_id: str
    location: str


@dataclass(frozen=True, slots=True)
class EmsPoint:
    resource_id: str
    name: str
    spot_type: int
    unit: str
    mapper: str
    access: str
    parent_id: str
    event_rules_raw: tuple[str, ...]
    filter_raw: str


@dataclass(frozen=True, slots=True)
class ConfigSnapshot:
    spaces: tuple[EmsSpace, ...]
    devices: tuple[EmsDevice, ...]
    points: tuple[EmsPoint, ...]

    def __post_init__(self) -> None:
        _require_unique(
            (item.resource_id for item in self.spaces),
            "space",
        )
        _require_unique(
            (item.resource_id for item in self.devices),
            "device",
        )
        _require_unique(
            (item.resource_id for item in self.points),
            "point",
        )
        device_ids = {item.resource_id for item in self.devices}
        if any(item.parent_id not in device_ids for item in self.points):
            raise ConfigSyncError(
                "configuration snapshot contains orphan points"
            )


@dataclass(frozen=True, slots=True)
class ExistingConfig:
    spaces: Mapping[str, Mapping[str, Any]]
    devices: Mapping[str, Mapping[str, Any]]
    points: Mapping[str, Mapping[str, Any]]


@dataclass(frozen=True, slots=True)
class SyncDifference:
    resource_kind: str
    resource_id: str
    action: str
    changes: Mapping[str, Mapping[str, Any]]

    def as_dict(self) -> dict[str, Any]:
        return {
            "resource_kind": self.resource_kind,
            "resource_id": self.resource_id,
            "action": self.action,
            "changes": {
                key: dict(value)
                for key, value in self.changes.items()
            },
        }


@dataclass(frozen=True, slots=True)
class SyncStats:
    added: int
    changed: int
    deleted: int
    spaces: int
    devices: int
    points: int
    differences: tuple[SyncDifference, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "added": self.added,
            "changed": self.changed,
            "deleted": self.deleted,
            "spaces": self.spaces,
            "devices": self.devices,
            "points": self.points,
            "differences": [
                difference.as_dict()
                for difference in self.differences
            ],
        }


@dataclass(frozen=True, slots=True)
class SyncJobResult:
    id: int
    trigger: str
    status: str
    stats: SyncStats | None = None
    error: str | None = None


class SessionSnapshotProvider(Protocol):
    def session_snapshot(self) -> EmsSessionSnapshot | None: ...


class ConfigClient(Protocol):
    async def get_space_list(
        self,
        config: EmsConnectionConfig,
        token: str,
    ) -> dict[str, Any]: ...

    async def get_device_list(
        self,
        config: EmsConnectionConfig,
        token: str,
    ) -> dict[str, Any]: ...

    async def get_spot_list(
        self,
        config: EmsConnectionConfig,
        token: str,
        device_ids: list[str],
    ) -> dict[str, Any]: ...


class SyncRepository(Protocol):
    async def create_job(
        self,
        trigger: str,
        *,
        username: str | None = None,
        client_ip: str | None = None,
    ) -> int: ...

    async def apply_snapshot(
        self,
        snapshot: ConfigSnapshot,
    ) -> SyncStats: ...

    async def finish_job(
        self,
        job_id: int,
        *,
        status: str,
        stats: SyncStats | None,
        error: str | None,
    ) -> None: ...


class DatabaseProvider(Protocol):
    def session(self) -> AbstractAsyncContextManager[Any]: ...


class DatabaseConfigSyncRepository:
    """Apply one complete EMS snapshot in one database transaction."""

    def __init__(self, database: DatabaseProvider) -> None:
        self._database = database

    async def create_job(
        self,
        trigger: str,
        *,
        username: str | None = None,
        client_ip: str | None = None,
    ) -> int:
        if trigger not in {"startup", "schedule", "manual"}:
            raise ValueError("invalid configuration sync trigger")
        if trigger == "manual" and (
            not username or not client_ip
        ):
            raise ValueError("manual sync audit identity is required")
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    INSERT INTO sync_jobs (trigger)
                    VALUES (:trigger)
                    RETURNING id
                    """
                ),
                {"trigger": trigger},
            )
            job_id = int(result.scalar_one())
            if trigger == "manual":
                await session.execute(
                    text(
                        """
                        INSERT INTO audit_logs (
                          username, action, object_type, object_id,
                          after, client_ip
                        )
                        VALUES (
                          :username, 'sync', 'sync_job', :object_id,
                          CAST(:after AS jsonb), :client_ip
                        )
                        """
                    ),
                    {
                        "username": username,
                        "object_id": str(job_id),
                        "after": '{"trigger":"manual"}',
                        "client_ip": client_ip,
                    },
                )
            await session.commit()
            return job_id

    async def apply_snapshot(
        self,
        snapshot: ConfigSnapshot,
    ) -> SyncStats:
        async with self._database.session() as session:
            existing = ExistingConfig(
                spaces=await self._load_group(session, "spaces"),
                devices=await self._load_group(session, "devices"),
                points=await self._load_group(session, "points"),
            )
            stats = calculate_sync_stats(snapshot, existing)
            if snapshot.spaces:
                await session.execute(
                    _SPACE_UPSERT,
                    [
                        {
                            **asdict(item),
                            "parent_id": item.parent_id or None,
                            "location": item.location or None,
                        }
                        for item in snapshot.spaces
                    ],
                )
            if snapshot.devices:
                await session.execute(
                    _DEVICE_UPSERT,
                    [
                        {
                            **asdict(item),
                            "device_type": item.device_type or None,
                            "parent_id": item.parent_id or None,
                            "location": item.location or None,
                        }
                        for item in snapshot.devices
                    ],
                )
            if snapshot.points:
                await session.execute(
                    _POINT_UPSERT,
                    [
                        {
                            **asdict(item),
                            "unit": item.unit,
                            "mapper": item.mapper,
                            "access": item.access,
                            "event_rules_raw": list(
                                item.event_rules_raw
                            ),
                            "filter_raw": item.filter_raw,
                        }
                        for item in snapshot.points
                    ],
                )
            await self._soft_delete_missing(
                session,
                "points",
                [item.resource_id for item in snapshot.points],
            )
            await self._soft_delete_missing(
                session,
                "devices",
                [item.resource_id for item in snapshot.devices],
            )
            await self._soft_delete_missing(
                session,
                "spaces",
                [item.resource_id for item in snapshot.spaces],
            )
            await session.commit()
            return stats

    async def finish_job(
        self,
        job_id: int,
        *,
        status: str,
        stats: SyncStats | None,
        error: str | None,
    ) -> None:
        if status not in {"success", "failed"}:
            raise ValueError("invalid terminal sync job status")
        if (status == "success") != (stats is not None):
            raise ValueError("sync job stats do not match status")
        if (status == "failed") != (error is not None):
            raise ValueError("sync job error does not match status")
        async with self._database.session() as session:
            await session.execute(
                _FINISH_JOB,
                {
                    "job_id": job_id,
                    "status": status,
                    "stats": (
                        None if stats is None else stats.as_dict()
                    ),
                    "error": error,
                },
            )
            await session.commit()

    @staticmethod
    async def _load_group(
        session: Any,
        table: str,
    ) -> dict[str, Mapping[str, Any]]:
        if table == "spaces":
            columns = (
                "resource_id, name, space_type, parent_id, "
                "location, is_deleted"
            )
        elif table == "devices":
            columns = (
                "resource_id, name, device_type, parent_id, "
                "location, is_deleted"
            )
        elif table == "points":
            columns = (
                "resource_id, name, spot_type, unit, mapper, access, "
                "parent_id, event_rules_raw, filter_raw, is_deleted"
            )
        else:
            raise ValueError("invalid configuration table")
        result = await session.execute(
            text(f"SELECT {columns} FROM {table}")
        )
        return {
            str(row["resource_id"]): dict(row)
            for row in result.mappings().all()
        }

    @staticmethod
    async def _soft_delete_missing(
        session: Any,
        table: str,
        resource_ids: list[str],
    ) -> None:
        if table not in {"spaces", "devices", "points"}:
            raise ValueError("invalid configuration table")
        statement = text(
            f"""
            UPDATE {table}
            SET is_deleted = true, synced_at = now()
            WHERE NOT is_deleted
              AND resource_id != ALL(:resource_ids)
            """
        ).bindparams(
            bindparam(
                "resource_ids",
                type_=ARRAY(Text),
            )
        )
        await session.execute(
            statement,
            {"resource_ids": resource_ids},
        )


_SPACE_UPSERT = text(
    """
    INSERT INTO spaces (
      resource_id, name, space_type, parent_id, location,
      is_deleted, synced_at
    )
    VALUES (
      :resource_id, :name, :space_type, :parent_id, :location,
      false, now()
    )
    ON CONFLICT (resource_id) DO UPDATE SET
      name = EXCLUDED.name,
      space_type = EXCLUDED.space_type,
      parent_id = EXCLUDED.parent_id,
      location = EXCLUDED.location,
      is_deleted = false,
      synced_at = now()
    """
)

_DEVICE_UPSERT = text(
    """
    INSERT INTO devices (
      resource_id, name, device_type, parent_id, location,
      is_deleted, synced_at
    )
    VALUES (
      :resource_id, :name, :device_type, :parent_id, :location,
      false, now()
    )
    ON CONFLICT (resource_id) DO UPDATE SET
      name = EXCLUDED.name,
      device_type = EXCLUDED.device_type,
      parent_id = EXCLUDED.parent_id,
      location = EXCLUDED.location,
      is_deleted = false,
      synced_at = now()
    """
)

_POINT_UPSERT = text(
    """
    INSERT INTO points (
      resource_id, name, spot_type, unit, mapper, access,
      parent_id, event_rules_raw, filter_raw, is_deleted, synced_at
    )
    VALUES (
      :resource_id, :name, :spot_type, :unit, :mapper, :access,
      :parent_id, :event_rules_raw, :filter_raw, false, now()
    )
    ON CONFLICT (resource_id) DO UPDATE SET
      name = EXCLUDED.name,
      spot_type = EXCLUDED.spot_type,
      unit = EXCLUDED.unit,
      mapper = EXCLUDED.mapper,
      access = EXCLUDED.access,
      parent_id = EXCLUDED.parent_id,
      event_rules_raw = EXCLUDED.event_rules_raw,
      filter_raw = EXCLUDED.filter_raw,
      is_deleted = false,
      synced_at = now()
    """
).bindparams(
    bindparam("event_rules_raw", type_=ARRAY(Text)),
)

_FINISH_JOB = text(
    """
    UPDATE sync_jobs
    SET ended_at = now(),
        status = :status,
        stats = :stats,
        error = :error
    WHERE id = :job_id AND status = 'running'
    """
).bindparams(
    bindparam("stats", type_=JSONB),
)


async def _noop_self_monitor(
    _code: int | None,
    _reason: str,
    _level: int,
) -> None:
    return None


class ConfigSyncService:
    def __init__(
        self,
        *,
        session_manager: SessionSnapshotProvider,
        client: ConfigClient,
        repository: SyncRepository,
        self_monitor: Callable[
            [int | None, str, int],
            Awaitable[None],
        ] = _noop_self_monitor,
    ) -> None:
        self._session_manager = session_manager
        self._client = client
        self._repository = repository
        self._self_monitor = self_monitor
        self._lock = asyncio.Lock()

    async def sync(
        self,
        trigger: str,
        *,
        job_id: int | None = None,
    ) -> SyncJobResult:
        if trigger not in {"startup", "schedule", "manual"}:
            raise ValueError("invalid configuration sync trigger")
        async with self._lock:
            active_job_id = job_id
            try:
                if active_job_id is None:
                    active_job_id = await self._repository.create_job(
                        trigger
                    )
                snapshot = self._session_manager.session_snapshot()
                if snapshot is None:
                    raise ConfigSyncError(
                        "active EMS session unavailable"
                    )
                config = await self._pull_snapshot(snapshot)
                stats = await self._repository.apply_snapshot(config)
                await self._repository.finish_job(
                    active_job_id,
                    status="success",
                    stats=stats,
                    error=None,
                )
                return SyncJobResult(
                    id=active_job_id,
                    trigger=trigger,
                    status="success",
                    stats=stats,
                )
            except asyncio.CancelledError:
                if active_job_id is not None:
                    await self._finish_after_cancellation(
                        active_job_id
                    )
                raise
            except Exception as exc:
                error = (
                    f"{type(exc).__name__}: "
                    "configuration sync failed"
                )
                persisted = (
                    active_job_id is not None
                    and await self._finish_failure(
                        active_job_id,
                        error,
                    )
                )
                await self._emit_self_monitor(error)
                if not persisted:
                    raise ConfigSyncError(
                        "configuration sync persistence failed"
                    ) from exc
                assert active_job_id is not None
                return SyncJobResult(
                    id=active_job_id,
                    trigger=trigger,
                    status="failed",
                    error=error,
                )

    async def _finish_failure(
        self,
        job_id: int,
        error: str,
    ) -> bool:
        try:
            await self._repository.finish_job(
                job_id,
                status="failed",
                stats=None,
                error=error,
            )
        except Exception as exc:
            LOGGER.warning(
                "configuration sync job finalization failed: %s",
                type(exc).__name__,
            )
            return False
        return True

    async def _finish_after_cancellation(self, job_id: int) -> None:
        try:
            await asyncio.shield(
                self._repository.finish_job(
                    job_id,
                    status="failed",
                    stats=None,
                    error=(
                        "CancelledError: "
                        "configuration sync cancelled"
                    ),
                )
            )
        except Exception as exc:
            LOGGER.warning(
                "cancelled configuration sync job cleanup failed: %s",
                type(exc).__name__,
            )

    async def _emit_self_monitor(self, error: str) -> None:
        try:
            await self._self_monitor(None, error, 1)
        except Exception as exc:
            LOGGER.warning(
                "configuration sync self-monitor emission failed: %s",
                type(exc).__name__,
            )

    async def _pull_snapshot(
        self,
        session: EmsSessionSnapshot,
    ) -> ConfigSnapshot:
        config = session.config
        token = session.token
        spaces_payload = await self._client.get_space_list(
            config,
            token,
        )
        devices_payload = await self._client.get_device_list(
            config,
            token,
        )
        spaces = tuple(
            _parse_space(item)
            for item in _counted_object_list(
                spaces_payload,
                "resources",
                require_total=True,
            )
        )
        devices = tuple(
            _parse_device(item)
            for item in _counted_object_list(
                devices_payload,
                "resources",
                require_total=True,
            )
        )
        points: list[EmsPoint] = []
        device_ids = [item.resource_id for item in devices]
        for offset in range(0, len(device_ids), 50):
            response = await self._client.get_spot_list(
                config,
                token,
                device_ids[offset : offset + 50],
            )
            requested_ids = set(device_ids[offset : offset + 50])
            wrappers = _counted_object_list(
                response,
                "devices",
                require_total=False,
            )
            returned_ids = [
                _required_string(device, "resource_id")
                for device in wrappers
            ]
            if (
                len(returned_ids) != len(set(returned_ids))
                or set(returned_ids) != requested_ids
            ):
                raise ConfigSyncError(
                    "incomplete EMS spot configuration response"
                )
            for device, device_id in zip(
                wrappers,
                returned_ids,
                strict=True,
            ):
                for point in _object_list(device, "points"):
                    parsed = _parse_point(point)
                    if parsed.parent_id != device_id:
                        raise ConfigSyncError(
                            "EMS point parent does not match device"
                        )
                    points.append(parsed)
        return ConfigSnapshot(
            spaces=spaces,
            devices=devices,
            points=tuple(points),
        )


class SyncService(Protocol):
    async def sync(
        self,
        trigger: str,
        *,
        job_id: int | None = None,
    ) -> SyncJobResult: ...


class Scheduler(Protocol):
    def add_job(
        self,
        function: Callable[[], Awaitable[None]],
        trigger: str,
        **kwargs: Any,
    ) -> None: ...

    def start(self) -> None: ...

    def shutdown(self, *, wait: bool) -> None: ...


class ConsumerLifecycle(Protocol):
    @property
    def is_running(self) -> bool: ...

    async def start(self) -> None: ...

    async def stop(self) -> None: ...


class AlarmReconcileService(Protocol):
    async def reconcile(self, trigger: str) -> int: ...


class ConfigSyncRuntime:
    """Own the singleton 02:00 scheduler for configuration sync."""

    def __init__(
        self,
        *,
        service: SyncService,
        scheduler: Scheduler | None = None,
        consumer: ConsumerLifecycle | None = None,
        reconciler: AlarmReconcileService | None = None,
        freshness_monitor: ConsumerLifecycle | None = None,
        reconcile_hour: int = 2,
        reconcile_minute: int = 30,
    ) -> None:
        if (
            isinstance(reconcile_hour, bool)
            or not isinstance(reconcile_hour, int)
            or not 0 <= reconcile_hour <= 23
            or isinstance(reconcile_minute, bool)
            or not isinstance(reconcile_minute, int)
            or not 0 <= reconcile_minute <= 59
        ):
            raise ValueError("invalid reconcile schedule")
        self._service = service
        self._scheduler = scheduler or AsyncIOScheduler(
            timezone=ZoneInfo("Asia/Shanghai")
        )
        self._consumer = consumer
        self._reconciler = reconciler
        self._freshness_monitor = freshness_monitor
        self._reconcile_hour = reconcile_hour
        self._reconcile_minute = reconcile_minute
        self._started = False

    @property
    def is_running(self) -> bool:
        return self._started and (
            self._consumer is None or self._consumer.is_running
        ) and (
            self._freshness_monitor is None
            or self._freshness_monitor.is_running
        )

    async def start(self) -> None:
        if self._started:
            raise RuntimeError(
                "configuration sync runtime is already running"
            )
        if self._consumer is not None:
            await self._consumer.start()
        try:
            if self._freshness_monitor is not None:
                await self._freshness_monitor.start()
            self._scheduler.add_job(
                self._run_scheduled_sync,
                "cron",
                hour=2,
                minute=0,
                id="config-sync-daily",
                replace_existing=True,
                coalesce=True,
                max_instances=1,
            )
            if self._reconciler is not None:
                self._scheduler.add_job(
                    self._run_scheduled_reconcile,
                    "cron",
                    hour=self._reconcile_hour,
                    minute=self._reconcile_minute,
                    id="alarm-reconcile-daily",
                    replace_existing=True,
                    coalesce=True,
                    max_instances=1,
                )
            self._scheduler.start()
            self._started = True
        except Exception:
            try:
                if self._freshness_monitor is not None:
                    await self._freshness_monitor.stop()
            finally:
                if self._consumer is not None:
                    await self._consumer.stop()
            raise

    async def stop(self) -> None:
        if not self._started:
            return
        try:
            self._scheduler.shutdown(wait=False)
        finally:
            try:
                if self._freshness_monitor is not None:
                    await self._freshness_monitor.stop()
            finally:
                try:
                    if self._consumer is not None:
                        await self._consumer.stop()
                finally:
                    self._started = False

    async def _run_scheduled_sync(self) -> None:
        await self._service.sync("schedule")

    async def _run_scheduled_reconcile(self) -> None:
        if self._reconciler is not None:
            await self._reconciler.reconcile("schedule")


class ConfigSyncCommandConsumer:
    """Consume durable session/manual comparison requests from Redis."""

    def __init__(
        self,
        *,
        redis: Any,
        service: SyncService,
        backfill_service: Any | None = None,
        platform_alarm_publisher: Any | None = None,
        stream: str = "dcm:collector:jobs",
        cursor_key: str = "dcm:collector:config-sync-cursor",
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        wall_clock: Callable[[], datetime] = (
            lambda: datetime.now(UTC)
        ),
    ) -> None:
        self._redis = redis
        self._service = service
        self._backfill_service = backfill_service
        self._platform_alarm_publisher = platform_alarm_publisher
        self._stream = stream
        self._cursor_key = cursor_key
        self._sleep = sleep
        self._wall_clock = wall_clock
        self._task: asyncio.Task[None] | None = None
        self._cursor: str | None = None

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        if self.is_running:
            raise RuntimeError(
                "configuration sync consumer is already running"
            )
        self._cursor = await self.initial_cursor()
        self._task = asyncio.create_task(
            self.run(),
            name="config-sync-command-consumer",
        )

    async def stop(self) -> None:
        task = self._task
        self._task = None
        self._cursor = None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    async def run(self) -> None:
        cursor = self._cursor
        if cursor is None:
            cursor = await self.initial_cursor()
        failure_delay = 1
        while True:
            try:
                batches = await self._redis.xread(
                    {self._stream: cursor},
                    count=25,
                    block=1_000,
                )
                for _stream_name, entries in batches:
                    for message_id, fields in entries:
                        next_cursor = _redis_text(message_id)
                        try:
                            handled = await self.process_entry(
                                next_cursor,
                                fields,
                            )
                        except ValueError as exc:
                            await self._dead_letter(
                                next_cursor,
                                type(exc).__name__,
                            )
                            await self._advance_cursor(next_cursor)
                            handled = True
                        if not handled:
                            await self._dead_letter(
                                next_cursor,
                                "unsupported_command",
                            )
                            await self._advance_cursor(next_cursor)
                        cursor = next_cursor
                failure_delay = 1
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOGGER.warning(
                    "configuration sync command consumer failed: %s",
                    type(exc).__name__,
                )
                await self._sleep(failure_delay)
                failure_delay = min(failure_delay * 2, 60)

    async def initial_cursor(self) -> str:
        return await _ensure_stream_cursor(
            self._redis,
            stream=self._stream,
            cursor_key=self._cursor_key,
        )

    async def process_entry(
        self,
        message_id: str,
        fields: Mapping[Any, Any],
    ) -> bool:
        values = {
            _redis_text(key): _redis_text(value)
            for key, value in fields.items()
        }
        entry_type = values.get("type")
        if entry_type == "self_monitor_recover":
            if self._platform_alarm_publisher is not None:
                alarm_type = values.get("alarm_type")
                reason = values.get("reason")
                raw_event_time = values.get("event_time")
                event_time = _aware_datetime(
                    (
                        raw_event_time
                        if raw_event_time is not None
                        else self._wall_clock().isoformat()
                    ),
                    "self-monitor recovery event_time",
                )
                if (
                    not isinstance(alarm_type, str)
                    or not alarm_type
                    or not isinstance(reason, str)
                    or not reason
                ):
                    raise ValueError(
                        "invalid self-monitor recovery command"
                    )
                await self._platform_alarm_publisher.recover(
                    alarm_type,
                    event_time=event_time,
                    description=reason,
                )
            await self._advance_cursor(message_id)
            return True
        if entry_type == "self_monitor":
            if self._platform_alarm_publisher is not None:
                reason = values.get("reason")
                raw_level = values.get("level")
                raw_event_time = values.get("event_time")
                event_time = _aware_datetime(
                    (
                        raw_event_time
                        if raw_event_time is not None
                        else self._wall_clock().isoformat()
                    ),
                    "self-monitor event_time",
                )
                if (
                    not isinstance(reason, str)
                    or not reason
                    or raw_level is None
                    or not raw_level.isdigit()
                    or int(raw_level) not in {1, 2, 3, 4, 5}
                ):
                    raise ValueError("invalid self-monitor command")
                await self._platform_alarm_publisher.occur(
                    _self_monitor_alarm_type(values),
                    reason=reason,
                    level=int(raw_level),
                    event_time=event_time,
                )
            await self._advance_cursor(message_id)
            return True
        if entry_type == "backfill":
            if self._backfill_service is None:
                return False
            raw_job_ids = values.get("job_ids")
            if raw_job_ids is not None:
                job_ids = _positive_integer_list(
                    raw_job_ids,
                    "backfill job_ids",
                )
                point_ids = _string_list(
                    values.get("point_ids", "[]"),
                    "backfill point_ids",
                )
                await self._backfill_service.run_jobs(
                    job_ids,
                    point_ids=point_ids,
                )
            else:
                window_start = _aware_datetime(
                    values.get("window_start"),
                    "backfill window_start",
                )
                window_end = _aware_datetime(
                    values.get("window_end"),
                    "backfill window_end",
                )
                if window_end <= window_start:
                    raise ValueError("invalid backfill window")
                await self._backfill_service.run_reconnect(
                    window_start=window_start,
                    window_end=window_end,
                    request_key=f"collector-stream:{message_id}",
                )
            await self._advance_cursor(message_id)
            return True
        if entry_type != "config_compare":
            return False
        raw_trigger = values.get("trigger", "schedule")
        trigger = (
            raw_trigger
            if raw_trigger in {"startup", "manual"}
            else "schedule"
        )
        raw_job_id = values.get("job_id")
        job_id = (
            int(raw_job_id)
            if raw_job_id is not None and raw_job_id.isdigit()
            else None
        )
        await self._service.sync(trigger, job_id=job_id)
        await self._advance_cursor(message_id)
        return True

    async def _advance_cursor(self, message_id: str) -> None:
        await self._redis.set(self._cursor_key, message_id)
        try:
            await self._redis.xtrim(
                self._stream,
                minid=message_id,
                approximate=False,
            )
        except Exception as exc:
            LOGGER.warning(
                "collector command stream trim failed: %s",
                type(exc).__name__,
            )

    async def _dead_letter(
        self,
        message_id: str,
        error_type: str,
    ) -> None:
        await self._redis.xadd(
            "dcm:collector:jobs-dead-letter",
            {
                "source_id": message_id,
                "error_type": error_type,
            },
            maxlen=1_000,
            approximate=True,
        )


def _positive_integer_list(raw: str, name: str) -> list[int]:
    try:
        value = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid {name}") from exc
    if (
        not isinstance(value, list)
        or not value
        or any(
            isinstance(item, bool)
            or not isinstance(item, int)
            or item < 1
            for item in value
        )
    ):
        raise ValueError(f"invalid {name}")
    return value


def _string_list(raw: str, name: str) -> list[str]:
    try:
        value = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid {name}") from exc
    if not isinstance(value, list) or any(
        not isinstance(item, str) or not item for item in value
    ):
        raise ValueError(f"invalid {name}")
    return value


def _aware_datetime(raw: str | None, name: str) -> datetime:
    if raw is None:
        raise ValueError(f"invalid {name}")
    try:
        value = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(f"invalid {name}") from exc
    if value.tzinfo is None:
        raise ValueError(f"invalid {name}")
    return value


def _self_monitor_alarm_type(values: Mapping[str, str]) -> str:
    reason = values.get("reason", "").lower()
    if "configuration sync" in reason:
        return "config_sync"
    if "allowed_sources" in reason:
        return "ems_ingress_configuration"
    return "ems_session"


class ManualConfigSyncDispatcher:
    """Create an auditable job before handing work to collector."""

    def __init__(
        self,
        *,
        repository: SyncRepository,
        redis: Any,
        stream: str = "dcm:collector:jobs",
        self_monitor: Callable[
            [int | None, str, int],
            Awaitable[None],
        ] = _noop_self_monitor,
    ) -> None:
        self._repository = repository
        self._redis = redis
        self._stream = stream
        self._self_monitor = self_monitor

    async def dispatch(
        self,
        *,
        username: str,
        client_ip: str,
    ) -> SyncJobResult:
        if not username or not client_ip:
            raise ValueError("manual sync audit identity is required")
        try:
            await _ensure_stream_cursor(
                self._redis,
                stream=self._stream,
                cursor_key="dcm:collector:config-sync-cursor",
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            error = (
                f"{type(exc).__name__}: "
                "configuration sync dispatch failed"
            )
            await self._emit_self_monitor(error)
            raise RuntimeError(
                "configuration sync dispatch failed"
            ) from exc
        create_task = asyncio.create_task(
            self._repository.create_job(
                "manual",
                username=username,
                client_ip=client_ip,
            )
        )
        try:
            job_id = await asyncio.shield(create_task)
        except asyncio.CancelledError as cancelled:
            try:
                job_id = await create_task
            except (Exception, asyncio.CancelledError):
                raise cancelled
            await self._finish_cancelled_job(job_id)
            raise cancelled
        except Exception as exc:
            error = (
                f"{type(exc).__name__}: "
                "configuration sync dispatch failed"
            )
            await self._emit_self_monitor(error)
            raise RuntimeError(
                "configuration sync dispatch failed"
            ) from exc
        enqueue_task = asyncio.create_task(
            self._redis.xadd(
                self._stream,
                {
                    "type": "config_compare",
                    "trigger": "manual",
                    "job_id": str(job_id),
                },
            )
        )
        try:
            await asyncio.shield(enqueue_task)
        except asyncio.CancelledError:
            try:
                await enqueue_task
            except Exception as exc:
                error = (
                    f"{type(exc).__name__}: "
                    "configuration sync dispatch failed"
                )
                try:
                    await self._repository.finish_job(
                        job_id,
                        status="failed",
                        stats=None,
                        error=error,
                    )
                except Exception as finish_exc:
                    LOGGER.warning(
                        "cancelled manual sync cleanup failed: %s",
                        type(finish_exc).__name__,
                    )
                await self._emit_self_monitor(error)
            raise
        except Exception as exc:
            error = (
                f"{type(exc).__name__}: "
                "configuration sync dispatch failed"
            )
            try:
                await self._repository.finish_job(
                    job_id,
                    status="failed",
                    stats=None,
                    error=error,
                )
            except Exception as finish_exc:
                LOGGER.warning(
                    "manual sync dispatch finalization failed: %s",
                    type(finish_exc).__name__,
                )
            await self._emit_self_monitor(error)
            raise RuntimeError(
                "configuration sync dispatch failed"
            ) from exc
        return SyncJobResult(
            id=job_id,
            trigger="manual",
            status="running",
        )

    async def _finish_cancelled_job(self, job_id: int) -> None:
        try:
            await asyncio.shield(
                self._repository.finish_job(
                    job_id,
                    status="failed",
                    stats=None,
                    error=(
                        "CancelledError: configuration sync "
                        "dispatch cancelled"
                    ),
                )
            )
        except Exception as exc:
            LOGGER.warning(
                "cancelled manual sync cleanup failed: %s",
                type(exc).__name__,
            )

    async def _emit_self_monitor(self, error: str) -> None:
        try:
            await self._self_monitor(None, error, 1)
        except Exception as exc:
            LOGGER.warning(
                "manual sync self-monitor emission failed: %s",
                type(exc).__name__,
            )


class UnknownResourceDebouncer:
    def __init__(
        self,
        *,
        trigger: Callable[[str], Awaitable[None]],
        clock: Callable[[], float] = monotonic,
        window_s: float = 600,
    ) -> None:
        if window_s <= 0:
            raise ValueError("window_s must be positive")
        self._trigger = trigger
        self._clock = clock
        self._window_s = window_s
        self._last_triggered_at: float | None = None
        self._lock = asyncio.Lock()

    async def observe(self, resource_id: str) -> bool:
        async with self._lock:
            now = self._clock()
            if (
                self._last_triggered_at is not None
                and now - self._last_triggered_at < self._window_s
            ):
                return False
            self._last_triggered_at = now
        try:
            await self._trigger(f"unknown:{resource_id}")
        except (Exception, asyncio.CancelledError):
            async with self._lock:
                if self._last_triggered_at == now:
                    self._last_triggered_at = None
            raise
        return True


class DevicePresenceTracker:
    def __init__(
        self,
        *,
        mark_stale: Callable[[set[str], bool], Awaitable[None]],
        trigger_compare: Callable[[str], Awaitable[None]],
        initial_stale: set[str] | None = None,
    ) -> None:
        self._mark_stale = mark_stale
        self._trigger_compare = trigger_compare
        self._missing_counts: dict[str, int] = {}
        self._stale = set(initial_stale or ())
        self._lock = asyncio.Lock()

    async def observe_period(
        self,
        present: set[str],
        known: set[str],
    ) -> set[str]:
        async with self._lock:
            recovered = self._stale & present
            self._stale -= recovered
            for device_id in present:
                self._missing_counts.pop(device_id, None)
            newly_stale: set[str] = set()
            for device_id in known - present:
                count = self._missing_counts.get(device_id, 0) + 1
                self._missing_counts[device_id] = count
                if count >= 3 and device_id not in self._stale:
                    self._stale.add(device_id)
                    newly_stale.add(device_id)
        try:
            if recovered:
                await self._mark_stale(recovered, False)
            if newly_stale:
                await self._mark_stale(newly_stale, True)
                await self._trigger_compare("missing_devices")
        except (Exception, asyncio.CancelledError):
            async with self._lock:
                self._stale.update(recovered)
                self._stale.difference_update(newly_stale)
                for device_id in newly_stale:
                    self._missing_counts[device_id] = 2
            raise
        return newly_stale


class RedisDeviceStalenessStore:
    def __init__(
        self,
        redis: Any,
        *,
        key: str = "dcm:devices:data-stale",
    ) -> None:
        self._redis = redis
        self._key = key

    async def current(self) -> set[str]:
        values = await self._redis.smembers(self._key)
        return {_redis_text(value) for value in values}

    async def mark(
        self,
        device_ids: set[str],
        stale: bool,
    ) -> None:
        if not device_ids:
            return
        ordered_ids = sorted(device_ids)
        if stale:
            await self._redis.sadd(self._key, *ordered_ids)
        else:
            await self._redis.srem(self._key, *ordered_ids)


class ConfigurationDriftMonitor:
    def __init__(
        self,
        *,
        unknown_resources: UnknownResourceDebouncer,
        device_presence: DevicePresenceTracker,
    ) -> None:
        self._unknown_resources = unknown_resources
        self._device_presence = device_presence

    async def observe_unknown_resource(
        self,
        resource_id: str,
    ) -> bool:
        return await self._unknown_resources.observe(resource_id)

    async def observe_device_period(
        self,
        present: set[str],
        known: set[str],
    ) -> set[str]:
        return await self._device_presence.observe_period(
            present,
            known,
        )


async def build_configuration_drift_monitor(
    *,
    redis: Any,
    trigger_compare: Callable[[str], Awaitable[None]],
) -> ConfigurationDriftMonitor:
    stale_store = RedisDeviceStalenessStore(redis)
    return ConfigurationDriftMonitor(
        unknown_resources=UnknownResourceDebouncer(
            trigger=trigger_compare,
        ),
        device_presence=DevicePresenceTracker(
            mark_stale=stale_store.mark,
            trigger_compare=trigger_compare,
            initial_stale=await stale_store.current(),
        ),
    )


def calculate_sync_stats(
    snapshot: ConfigSnapshot,
    existing: ExistingConfig,
) -> SyncStats:
    added = 0
    changed = 0
    deleted = 0
    differences: list[SyncDifference] = []
    groups: tuple[
        tuple[
            str,
            tuple[Any, ...],
            Mapping[str, Mapping[str, Any]],
        ],
        ...,
    ] = (
        ("space", snapshot.spaces, existing.spaces),
        ("device", snapshot.devices, existing.devices),
        ("point", snapshot.points, existing.points),
    )
    for resource_kind, incoming, stored in groups:
        incoming_ids = {item.resource_id for item in incoming}
        for item in incoming:
            previous = stored.get(item.resource_id)
            if previous is None:
                added += 1
                differences.append(
                    SyncDifference(
                        resource_kind=resource_kind,
                        resource_id=item.resource_id,
                        action="added",
                        changes={},
                    )
                )
                continue
            values = asdict(item)
            item_changes: dict[str, dict[str, Any]] = {}
            if bool(previous.get("is_deleted")):
                item_changes["is_deleted"] = {
                    "before": True,
                    "after": False,
                }
            for key, value in values.items():
                if key == "resource_id":
                    continue
                before = previous.get(key)
                if _comparable(before) != _comparable(value):
                    item_changes[key] = {
                        "before": before,
                        "after": value,
                    }
            if item_changes:
                changed += 1
                differences.append(
                    SyncDifference(
                        resource_kind=resource_kind,
                        resource_id=item.resource_id,
                        action="changed",
                        changes=item_changes,
                    )
                )
        for resource_id, stored_values in stored.items():
            if (
                resource_id not in incoming_ids
                and not bool(stored_values.get("is_deleted"))
            ):
                deleted += 1
                differences.append(
                    SyncDifference(
                        resource_kind=resource_kind,
                        resource_id=resource_id,
                        action="deleted",
                        changes={},
                    )
                )
    return SyncStats(
        added=added,
        changed=changed,
        deleted=deleted,
        spaces=len(snapshot.spaces),
        devices=len(snapshot.devices),
        points=len(snapshot.points),
        differences=tuple(differences),
    )


def _parse_space(item: Mapping[str, Any]) -> EmsSpace:
    return EmsSpace(
        resource_id=_required_string(item, "resource_id"),
        name=_required_string(item, "name"),
        space_type=_integer(item, "space_type"),
        parent_id=_optional_string(item, "parent_id"),
        location=_optional_string(item, "location"),
    )


def _parse_device(item: Mapping[str, Any]) -> EmsDevice:
    return EmsDevice(
        resource_id=_required_string(item, "resource_id"),
        name=_required_string(item, "name"),
        device_type=_optional_string(item, "device_type"),
        parent_id=_optional_string(item, "parent_id"),
        location=_optional_string(item, "location"),
    )


def _parse_point(item: Mapping[str, Any]) -> EmsPoint:
    if "event_rules" not in item:
        raise ConfigSyncError("invalid EMS point event_rules")
    raw_rules = item["event_rules"]
    if not isinstance(raw_rules, list) or not all(
        isinstance(value, str) for value in raw_rules
    ):
        raise ConfigSyncError("invalid EMS point event_rules")
    return EmsPoint(
        resource_id=_required_string(item, "resource_id"),
        name=_required_string(item, "name"),
        spot_type=_integer(item, "spot_type"),
        unit=_raw_string(item, "unit"),
        mapper=_raw_string(item, "mapper"),
        access=_raw_string(item, "access"),
        parent_id=_required_string(item, "parent_id"),
        event_rules_raw=tuple(raw_rules),
        filter_raw=_raw_string(item, "filter"),
    )


def _object_list(
    payload: Mapping[str, Any],
    key: str,
) -> list[Mapping[str, Any]]:
    value = payload.get(key)
    if not isinstance(value, list) or not all(
        isinstance(item, dict) for item in value
    ):
        raise ConfigSyncError(f"invalid EMS configuration {key}")
    return value


def _counted_object_list(
    payload: Mapping[str, Any],
    key: str,
    *,
    require_total: bool,
) -> list[Mapping[str, Any]]:
    values = _object_list(payload, key)
    if _integer(payload, "resource_count") != len(values):
        raise ConfigSyncError(
            f"incomplete EMS configuration {key}"
        )
    if (
        require_total
        and _integer(payload, "total_count") != len(values)
    ):
        raise ConfigSyncError(
            f"incomplete EMS configuration {key}"
        )
    return values


def _required_string(item: Mapping[str, Any], key: str) -> str:
    value = item.get(key)
    if not isinstance(value, str) or not value:
        raise ConfigSyncError(f"invalid EMS configuration {key}")
    return value


def _optional_string(item: Mapping[str, Any], key: str) -> str:
    value = item.get(key, "")
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ConfigSyncError(f"invalid EMS configuration {key}")
    return value


def _raw_string(item: Mapping[str, Any], key: str) -> str:
    if key not in item or not isinstance(item[key], str):
        raise ConfigSyncError(f"invalid EMS configuration {key}")
    return item[key]


def _integer(item: Mapping[str, Any], key: str) -> int:
    value = item.get(key)
    if isinstance(value, bool):
        raise ConfigSyncError(f"invalid EMS configuration {key}")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigSyncError(
            f"invalid EMS configuration {key}"
        ) from exc


def _require_unique(values: Any, kind: str) -> None:
    sequence = list(values)
    if len(sequence) != len(set(sequence)):
        raise ConfigSyncError(
            f"configuration snapshot contains duplicate {kind} ids"
        )


def _comparable(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, list):
        return tuple(value)
    return value


def _redis_text(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8")
    return str(value)


async def _ensure_stream_cursor(
    redis: Any,
    *,
    stream: str,
    cursor_key: str,
) -> str:
    stored = await redis.get(cursor_key)
    if stored is not None:
        return _redis_text(stored)
    tail = await redis.xrevrange(
        stream,
        max="+",
        min="-",
        count=1,
    )
    baseline = _redis_text(tail[0][0]) if tail else "0-0"
    await redis.setnx(cursor_key, baseline)
    winner = await redis.get(cursor_key)
    return baseline if winner is None else _redis_text(winner)
