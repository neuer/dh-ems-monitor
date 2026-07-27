from __future__ import annotations

import asyncio
import json
import logging
import math
import secrets
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from time import monotonic
from typing import Any, Protocol

from sqlalchemy import text

LOGGER = logging.getLogger(__name__)
MAX_FUTURE_SKEW_S = 300


_COMMIT_REALTIME = """
local message_id = ARGV[1]
local discarded = tonumber(ARGV[2])
local cache_count = tonumber(ARGV[3])
local device_event_count = tonumber(ARGV[4])
local overview_event_count = tonumber(ARGV[5])
local status_count = tonumber(ARGV[6])
local lease_token = ARGV[7]
if redis.call('GET', KEYS[7]) ~= lease_token then
  return redis.error_reply('worker singleton lease lost')
end
local argument_index = 8

local cached = 0
local updated_points = {}
for _ = 1, cache_count do
  local point_id = ARGV[argument_index]
  local payload = ARGV[argument_index + 1]
  local previous = redis.call('HGET', KEYS[1], point_id)
  local should_write = true
  if previous then
    local old_ok, old_value = pcall(cjson.decode, previous)
    local new_ok, new_value = pcall(cjson.decode, payload)
    if old_ok and new_ok
      and tonumber(old_value['save_time'])
      and tonumber(new_value['save_time'])
      and tonumber(old_value['save_time'])
        > tonumber(new_value['save_time']) then
      should_write = false
    end
  end
  if should_write then
    redis.call('HSET', KEYS[1], point_id, payload)
    updated_points[point_id] = true
    cached = cached + 1
  end
  argument_index = argument_index + 2
end

local published = 0
for _ = 1, device_event_count do
  local payload = ARGV[argument_index]
  local point_count = tonumber(ARGV[argument_index + 1])
  local status_changed = ARGV[argument_index + 2] == '1'
  local payload_ok, event_value = pcall(cjson.decode, payload)
  if not payload_ok then
    return redis.error_reply('invalid worker device event')
  end
  local filtered_points = {}
  argument_index = argument_index + 3
  for point_index = 1, point_count do
    local point_id = ARGV[argument_index]
    if updated_points[point_id] then
      table.insert(
        filtered_points,
        cjson.encode(event_value['data']['points'][point_index])
      )
    end
    argument_index = argument_index + 1
  end
  local should_publish = (
    status_changed
    or point_count == 0
    or #filtered_points > 0
  )
  if should_publish then
    local device_event = (
      '{"ch":'
      .. cjson.encode(event_value['ch'])
      .. ',"type":"values","data":{"status":'
      .. tostring(tonumber(event_value['data']['status']))
      .. ',"points":['
      .. table.concat(filtered_points, ',')
      .. ']}}'
    )
    redis.call('PUBLISH', KEYS[3], device_event)
    published = published + 1
  end
end

for _ = 1, overview_event_count do
  redis.call('PUBLISH', KEYS[3], ARGV[argument_index])
  published = published + 1
  argument_index = argument_index + 1
end

for _ = 1, status_count do
  redis.call(
    'XADD',
    KEYS[2],
    'MAXLEN',
    '~',
    '10000',
    '*',
    'type',
    'device_status',
    'source_id',
    message_id,
    'device_id',
    ARGV[argument_index],
    'previous_status',
    ARGV[argument_index + 1],
    'status',
    ARGV[argument_index + 2],
    'event_time',
    ARGV[argument_index + 3]
  )
  argument_index = argument_index + 4
end

if discarded > 0 then
  redis.call(
    'HINCRBY',
    KEYS[5],
    'invalid_realtime_values',
    discarded
  )
end
redis.call('XDEL', KEYS[6], message_id)
redis.call('SET', KEYS[4], message_id)
return {cached, published, status_count}
"""

_DEAD_LETTER = """
if redis.call('GET', KEYS[4]) ~= ARGV[3] then
  return redis.error_reply('worker singleton lease lost')
end
redis.call(
  'XADD',
  KEYS[1],
  'MAXLEN',
  '~',
  '1000',
  '*',
  'source_id',
  ARGV[1],
  'error_type',
  ARGV[2]
)
redis.call('XDEL', KEYS[3], ARGV[1])
redis.call('SET', KEYS[2], ARGV[1])
return 1
"""

_CLEAN_CONSUMED = """
if redis.call('GET', KEYS[2]) ~= ARGV[2] then
  return redis.error_reply('worker singleton lease lost')
end
redis.call('XTRIM', KEYS[1], 'MINID', ARGV[1])
redis.call('XDEL', KEYS[1], ARGV[1])
return 1
"""

_RENEW_LEASE = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  redis.call('EXPIRE', KEYS[1], tonumber(ARGV[2]))
  return 1
end
return 0
"""

_RELEASE_LEASE = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('DEL', KEYS[1])
end
return 0
"""


class SingletonLeaseUnavailable(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class PointSample:
    point_id: str
    device_id: str
    raw_value: str
    save_time: int


@dataclass(frozen=True, slots=True)
class DeviceSample:
    device_id: str
    status: int
    points: tuple[PointSample, ...]


@dataclass(frozen=True, slots=True)
class RealtimePage:
    period: int
    page_no: int
    page_size: int
    devices: tuple[DeviceSample, ...]


@dataclass(frozen=True, slots=True)
class RealtimeValue:
    point_id: str
    device_id: str
    value: float
    raw_value: str
    save_time: datetime


@dataclass(frozen=True, slots=True)
class DeviceStatusChange:
    device_id: str
    previous_status: int
    status: int
    changed_at: datetime


@dataclass(frozen=True, slots=True)
class PointDefinition:
    parent_id: str
    filter_raw: str | None


@dataclass(frozen=True, slots=True)
class RealtimeWriteResult:
    cache_values: tuple[RealtimeValue, ...]
    accepted_devices: tuple[DeviceSample, ...]
    status_changes: tuple[DeviceStatusChange, ...]
    discarded_values: int


class RealtimeRepository(Protocol):
    async def apply(
        self,
        source_id: str,
        page: RealtimePage,
    ) -> RealtimeWriteResult: ...

    async def acknowledge(self, source_id: str) -> None: ...

    async def cleanup_acknowledged(self, cursor: str) -> None: ...

    async def active_point_ids(self) -> frozenset[str]: ...


class DatabaseRealtimeRepository:
    def __init__(self, *, database: Any) -> None:
        self._database = database

    async def apply(
        self,
        source_id: str,
        page: RealtimePage,
    ) -> RealtimeWriteResult:
        source_ms, source_seq = _stream_id(source_id)
        points = tuple(point for device in page.devices for point in device.points)
        point_ids = list(dict.fromkeys(point.point_id for point in points))
        device_ids = list(dict.fromkeys(device.device_id for device in page.devices))
        observed_at = _utc_from_timestamp(page.period)

        async with self._database.session() as session:
            outbox_result = await session.execute(
                text(
                    "SELECT result "
                    "FROM realtime_ingest_outbox "
                    "WHERE source_id = :source_id "
                    "FOR UPDATE"
                ),
                {"source_id": source_id},
            )
            persisted = outbox_result.scalar_one_or_none()
            if persisted is not None:
                return _write_result_from_payload(persisted)

            definitions: dict[str, PointDefinition] = {}
            if point_ids:
                filter_result = await session.execute(
                    text(
                        "SELECT resource_id, filter_raw, parent_id "
                        "FROM points "
                        "WHERE resource_id = ANY("
                        "CAST(:point_ids AS text[])) "
                        "AND NOT is_deleted"
                    ),
                    {"point_ids": point_ids},
                )
                definitions = {
                    resource_id: PointDefinition(
                        parent_id=parent_id,
                        filter_raw=filter_raw,
                    )
                    for resource_id, filter_raw, parent_id in filter_result.all()
                }
            values, discarded = filter_point_values(
                page,
                definitions,
            )

            device_rows: dict[
                str,
                tuple[int, datetime | None],
            ] = {}
            if device_ids:
                device_result = await session.execute(
                    text(
                        "SELECT resource_id, comm_status, last_seen "
                        "FROM devices "
                        "WHERE resource_id = ANY("
                        "CAST(:device_ids AS text[])) "
                        "AND NOT is_deleted "
                        "FOR UPDATE"
                    ),
                    {"device_ids": device_ids},
                )
                device_rows = {
                    resource_id: (status, last_seen)
                    for resource_id, status, last_seen in device_result.all()
                }

            persisted_values = tuple(
                value for value in values if value.device_id in device_rows
            )
            discarded += len(values) - len(persisted_values)
            accepted_devices = tuple(
                device
                for device in page.devices
                if device.device_id in device_rows
                and (
                    device_rows[device.device_id][1] is None
                    or device_rows[device.device_id][1] <= observed_at
                )
            )
            status_changes = tuple(
                DeviceStatusChange(
                    device_id=device.device_id,
                    previous_status=device_rows[device.device_id][0],
                    status=device.status,
                    changed_at=observed_at,
                )
                for device in accepted_devices
                if device_rows[device.device_id][0] != device.status
            )

            if persisted_values:
                await session.execute(
                    text(
                        "INSERT INTO point_values "
                        "(time, point_id, value, source) "
                        "VALUES "
                        "(:time, :point_id, :value, 'realtime') "
                        "ON CONFLICT (point_id, time) DO NOTHING"
                    ),
                    [
                        {
                            "time": value.save_time,
                            "point_id": value.point_id,
                            "value": value.value,
                        }
                        for value in persisted_values
                    ],
                )
            if accepted_devices:
                await session.execute(
                    text(
                        "UPDATE devices "
                        "SET comm_status = :status, "
                        "last_seen = :last_seen "
                        "WHERE resource_id = :device_id "
                        "AND (last_seen IS NULL "
                        "OR last_seen <= :last_seen)"
                    ),
                    [
                        {
                            "device_id": device.device_id,
                            "status": device.status,
                            "last_seen": observed_at,
                        }
                        for device in accepted_devices
                    ],
                )
            if status_changes:
                await session.execute(
                    text(
                        "INSERT INTO device_status_log "
                        "(time, device_id, status) "
                        "VALUES (:time, :device_id, :status)"
                    ),
                    [
                        {
                            "time": change.changed_at,
                            "device_id": change.device_id,
                            "status": change.status,
                        }
                        for change in status_changes
                    ],
                )
            # Cache every persisted point sample. Device last_seen / status
            # still only advance for accepted periods; Lua compares save_time
            # per point so reordered pages do not leave Redis behind DB (#6).
            result = RealtimeWriteResult(
                cache_values=persisted_values,
                accepted_devices=accepted_devices,
                status_changes=status_changes,
                discarded_values=discarded,
            )
            await session.execute(
                text(
                    "INSERT INTO realtime_ingest_outbox "
                    "(source_id, source_ms, source_seq, result) "
                    "VALUES ("
                    ":source_id, :source_ms, :source_seq, "
                    "CAST(:result AS jsonb))"
                ),
                {
                    "source_id": source_id,
                    "source_ms": source_ms,
                    "source_seq": source_seq,
                    "result": json.dumps(
                        _write_result_payload(result),
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                },
            )
            await session.commit()
            return result

    async def acknowledge(self, source_id: str) -> None:
        await self.cleanup_acknowledged(source_id)

    async def cleanup_acknowledged(self, cursor: str) -> None:
        source_ms, source_seq = _stream_id(cursor)
        async with self._database.session() as session:
            await session.execute(
                text(
                    "DELETE FROM realtime_ingest_outbox "
                    "WHERE source_ms < :source_ms "
                    "OR (source_ms = :source_ms "
                    "AND source_seq <= :source_seq)"
                ),
                {
                    "source_ms": source_ms,
                    "source_seq": source_seq,
                },
            )
            await session.commit()

    async def active_point_ids(self) -> frozenset[str]:
        async with self._database.session() as session:
            result = await session.execute(
                text("SELECT resource_id FROM points WHERE NOT is_deleted")
            )
            return frozenset(str(resource_id) for (resource_id,) in result.all())


class DataStreamConsumer:
    def __init__(
        self,
        *,
        redis: Any,
        repository: RealtimeRepository,
        stream: str = "dcm:ingress:data",
        cursor_key: str = "dcm:worker:data-cursor",
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        wall_clock: Callable[[], datetime] = (lambda: datetime.now(UTC)),
        monotonic_clock: Callable[[], float] = monotonic,
        cache_reconcile_interval_s: float = 300,
        lease_key: str = "dcm:worker:data-lease",
        lease_ttl_s: int = 30,
        lease_renew_interval_s: float = 10,
    ) -> None:
        if cache_reconcile_interval_s <= 0:
            raise ValueError("cache_reconcile_interval_s must be positive")
        if lease_ttl_s <= 0:
            raise ValueError("lease_ttl_s must be positive")
        if lease_renew_interval_s <= 0 or lease_renew_interval_s >= lease_ttl_s:
            raise ValueError("lease_renew_interval_s must be below lease_ttl_s")
        self._redis = redis
        self._repository = repository
        self._stream = stream
        self._cursor_key = cursor_key
        self._sleep = sleep
        self._wall_clock = wall_clock
        self._monotonic_clock = monotonic_clock
        self._cache_reconcile_interval_s = cache_reconcile_interval_s
        self._lease_key = lease_key
        self._lease_ttl_s = lease_ttl_s
        self._lease_renew_interval_s = lease_renew_interval_s
        self._lease_token = secrets.token_urlsafe(32)
        self._lease_acquired = False
        self._task: asyncio.Task[None] | None = None
        self._cursor: str | None = None
        self._next_cache_reconcile_at: float | None = None

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        if self.is_running:
            raise RuntimeError("data stream consumer is already running")
        acquired = await self._redis.set(
            self._lease_key,
            self._lease_token,
            nx=True,
            ex=self._lease_ttl_s,
        )
        if not acquired:
            raise SingletonLeaseUnavailable(
                "worker data singleton lease is already held"
            )
        self._lease_acquired = True
        try:
            self._cursor = await self.initial_cursor()
            await self.cleanup_consumed(self._cursor)
            self._task = asyncio.create_task(
                self._supervise(),
                name="worker-data-stream-supervisor",
            )
        except BaseException:
            await self._release_lease()
            raise

    async def stop(self) -> None:
        task = self._task
        self._task = None
        self._cursor = None
        self._next_cache_reconcile_at = None
        try:
            if task is not None:
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
        finally:
            await self._release_lease()

    async def wait(self) -> None:
        task = self._task
        if task is None:
            raise RuntimeError("data stream consumer is not running")
        await asyncio.shield(task)

    async def _supervise(self) -> None:
        consumer_task = asyncio.create_task(
            self.run(),
            name="worker-data-stream-consumer",
        )
        lease_task = asyncio.create_task(
            self._maintain_lease(),
            name="worker-data-lease-renewal",
        )
        tasks = {consumer_task, lease_task}
        try:
            done, pending = await asyncio.wait(
                tasks,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                task.result()
            raise RuntimeError("worker data supervisor stopped")
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _maintain_lease(self) -> None:
        while True:
            await asyncio.sleep(self._lease_renew_interval_s)
            renewed = await self._redis.eval(
                _RENEW_LEASE,
                1,
                self._lease_key,
                self._lease_token,
                str(self._lease_ttl_s),
            )
            if int(renewed) != 1:
                raise SingletonLeaseUnavailable("worker data singleton lease was lost")

    async def _release_lease(self) -> None:
        if not self._lease_acquired:
            return
        self._lease_acquired = False
        try:
            await self._redis.eval(
                _RELEASE_LEASE,
                1,
                self._lease_key,
                self._lease_token,
            )
        except Exception as exc:
            LOGGER.warning(
                "worker data lease release failed: %s",
                type(exc).__name__,
            )

    async def run(self) -> None:
        cursor = self._cursor
        if cursor is None:
            cursor = await self.initial_cursor()
        failure_delay = 1
        while True:
            try:
                now = self._monotonic_clock()
                if (
                    self._next_cache_reconcile_at is None
                    or now >= self._next_cache_reconcile_at
                ):
                    await self.reconcile_cache()
                    self._next_cache_reconcile_at = (
                        self._monotonic_clock() + self._cache_reconcile_interval_s
                    )
                batches = await self._redis.xread(
                    {self._stream: cursor},
                    count=1,
                    block=1_000,
                )
                for _stream_name, entries in batches:
                    for message_id, fields in entries:
                        next_cursor = _redis_text(message_id)
                        await self.process_entry(
                            next_cursor,
                            fields,
                        )
                        cursor = next_cursor
                failure_delay = 1
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOGGER.warning(
                    "data stream consumer failed: %s",
                    type(exc).__name__,
                )
                try:
                    persisted = await self._redis.get(self._cursor_key)
                    if persisted is not None:
                        persisted_text = _redis_text(persisted)
                        await self._repository.cleanup_acknowledged(persisted_text)
                        if _stream_id(persisted_text) > (_stream_id(cursor)):
                            cursor = persisted_text
                except Exception as cursor_exc:
                    LOGGER.warning(
                        "data stream cursor reload failed: %s",
                        type(cursor_exc).__name__,
                    )
                await self._sleep(failure_delay)
                failure_delay = min(failure_delay * 2, 60)

    async def initial_cursor(self) -> str:
        await self._redis.setnx(self._cursor_key, "0-0")
        cursor = await self._redis.get(self._cursor_key)
        if cursor is None:
            raise RuntimeError("data stream cursor is unavailable")
        cursor_text = _redis_text(cursor)
        _stream_id(cursor_text)
        return cursor_text

    async def cleanup_consumed(self, cursor: str) -> None:
        _stream_id(cursor)
        await self._repository.cleanup_acknowledged(cursor)
        await self._redis.eval(
            _CLEAN_CONSUMED,
            2,
            self._stream,
            self._lease_key,
            cursor,
            self._lease_token,
        )

    async def reconcile_cache(self) -> None:
        active_points = await self._repository.active_point_ids()
        cursor = 0
        while True:
            cursor, values = await self._redis.hscan(
                "dcm:realtime:points",
                cursor,
                count=500,
            )
            stale = tuple(
                _redis_text(point_id)
                for point_id in values
                if _redis_text(point_id) not in active_points
            )
            if stale:
                await self._redis.hdel(
                    "dcm:realtime:points",
                    *stale,
                )
            if cursor == 0:
                return

    async def process_entry(
        self,
        message_id: str,
        fields: Mapping[Any, Any],
    ) -> bool:
        try:
            page = parse_data_entry(
                fields,
                now=self._wall_clock(),
            )
        except (UnicodeError, ValueError) as exc:
            LOGGER.warning(
                "invalid data stream entry quarantined: %s",
                type(exc).__name__,
            )
            await self._redis.eval(
                _DEAD_LETTER,
                4,
                "dcm:worker:data-dead-letter",
                self._cursor_key,
                self._stream,
                self._lease_key,
                message_id,
                type(exc).__name__,
                self._lease_token,
            )
            return False
        result = await self._repository.apply(message_id, page)
        cache_arguments = tuple(
            argument
            for value in result.cache_values
            for argument in (
                value.point_id,
                json.dumps(
                    {
                        "value": value.raw_value,
                        "save_time": int(value.save_time.timestamp()),
                        "source": "realtime",
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            )
        )
        changed_devices = {change.device_id for change in result.status_changes}
        values_by_device: dict[
            str,
            tuple[RealtimeValue, ...],
        ] = {
            device.device_id: tuple(
                value
                for value in result.cache_values
                if value.device_id == device.device_id
            )
            for device in result.accepted_devices
        }
        device_event_arguments = tuple(
            argument
            for device in result.accepted_devices
            for argument in (
                _device_event(
                    device=device,
                    values=values_by_device[device.device_id],
                ),
                str(len(values_by_device[device.device_id])),
                ("1" if device.device_id in changed_devices else "0"),
                *(value.point_id for value in values_by_device[device.device_id]),
            )
        )
        overview_events = tuple(
            _overview_status_event(change) for change in result.status_changes
        )
        status_arguments = tuple(
            argument
            for change in result.status_changes
            for argument in (
                change.device_id,
                str(change.previous_status),
                str(change.status),
                _iso_utc(change.changed_at),
            )
        )
        await self._redis.eval(
            _COMMIT_REALTIME,
            7,
            "dcm:realtime:points",
            "dcm:internal:events",
            "dcm:ws:events",
            self._cursor_key,
            "dcm:worker:metrics",
            self._stream,
            self._lease_key,
            message_id,
            str(result.discarded_values),
            str(len(result.cache_values)),
            str(len(result.accepted_devices)),
            str(len(overview_events)),
            str(len(result.status_changes)),
            self._lease_token,
            *cache_arguments,
            *device_event_arguments,
            *overview_events,
            *status_arguments,
        )
        await self._repository.acknowledge(message_id)
        return True


def parse_data_entry(
    fields: Mapping[Any, Any],
    *,
    now: datetime | None = None,
) -> RealtimePage:
    values = {_redis_text(key): _redis_text(value) for key, value in fields.items()}
    if values.get("kind") != "data":
        raise ValueError("invalid data stream kind")
    raw_payload = values.get("payload")
    if raw_payload is None:
        raise ValueError("data stream payload is missing")
    payload = json.loads(raw_payload)
    if not isinstance(payload, Mapping):
        raise ValueError("invalid data stream payload")
    data = payload.get("data")
    if not isinstance(data, Mapping):
        raise ValueError("invalid data stream data")
    period = _positive_integer(data.get("period"), "period")
    _utc_from_timestamp(period)
    current = now or datetime.now(UTC)
    if period > int(current.timestamp()) + MAX_FUTURE_SKEW_S:
        raise ValueError("future data stream period")
    page_no = _positive_integer(data.get("page_no"), "page_no")
    page_size = _positive_integer(
        data.get("page_size"),
        "page_size",
    )
    if page_no > page_size:
        raise ValueError("invalid data stream page_no")
    raw_devices = data.get("devices")
    if not isinstance(raw_devices, list):
        raise ValueError("invalid data stream devices")
    devices: list[DeviceSample] = []
    seen_devices: set[str] = set()
    seen_points: set[str] = set()
    for raw_device in raw_devices:
        if not isinstance(raw_device, Mapping):
            raise ValueError("invalid data stream device")
        device_id = _nonempty_string(
            raw_device.get("resource_id"),
            "device resource_id",
        )
        if device_id in seen_devices:
            raise ValueError("duplicate data stream device resource_id")
        seen_devices.add(device_id)
        status = raw_device.get("status")
        if (
            isinstance(status, bool)
            or not isinstance(status, int)
            or status not in {0, 1}
        ):
            raise ValueError("invalid data stream device status")
        raw_points = raw_device.get("points")
        if raw_points is None:
            raw_points = []
        if not isinstance(raw_points, list):
            raise ValueError("invalid data stream points")
        points: list[PointSample] = []
        for raw_point in raw_points:
            if not isinstance(raw_point, Mapping):
                raise ValueError("invalid data stream point")
            point_id = _nonempty_string(
                raw_point.get("resource_id"),
                "point resource_id",
            )
            if point_id in seen_points:
                raise ValueError("duplicate data stream point resource_id")
            seen_points.add(point_id)
            raw_value = raw_point.get("real_value")
            if not isinstance(raw_value, str):
                raise ValueError("invalid data stream real_value")
            save_time = raw_point.get("save_time")
            if (
                isinstance(save_time, bool)
                or not isinstance(save_time, int)
                or save_time < 0
            ):
                raise ValueError("invalid data stream save_time")
            if save_time > period + MAX_FUTURE_SKEW_S:
                raise ValueError("future data stream save_time")
            points.append(
                PointSample(
                    point_id=point_id,
                    device_id=device_id,
                    raw_value=raw_value,
                    save_time=save_time,
                )
            )
        devices.append(
            DeviceSample(
                device_id=device_id,
                status=status,
                points=tuple(points),
            )
        )
    return RealtimePage(
        period=period,
        page_no=page_no,
        page_size=page_size,
        devices=tuple(devices),
    )


def filter_point_values(
    page: RealtimePage,
    definitions: Mapping[str, PointDefinition],
) -> tuple[tuple[RealtimeValue, ...], int]:
    values: list[RealtimeValue] = []
    discarded = 0
    for device in page.devices:
        for point in device.points:
            definition = definitions.get(point.point_id)
            if definition is None or definition.parent_id != point.device_id:
                discarded += 1
                continue
            raw_value = point.raw_value.strip()
            try:
                value = float(raw_value)
                save_time = _utc_from_timestamp(point.save_time)
            except (OverflowError, OSError, ValueError):
                discarded += 1
                continue
            if not raw_value or not math.isfinite(value):
                discarded += 1
                continue
            minimum, maximum = _filter_bounds(definition.filter_raw)
            if (minimum is not None and value < minimum) or (
                maximum is not None and value > maximum
            ):
                discarded += 1
                continue
            values.append(
                RealtimeValue(
                    point_id=point.point_id,
                    device_id=point.device_id,
                    value=value,
                    raw_value=point.raw_value,
                    save_time=save_time,
                )
            )
    return tuple(values), discarded


def _write_result_payload(
    result: RealtimeWriteResult,
) -> dict[str, Any]:
    return {
        "cache_values": [
            {
                "point_id": value.point_id,
                "device_id": value.device_id,
                "value": value.value,
                "raw_value": value.raw_value,
                "save_time": int(value.save_time.timestamp()),
            }
            for value in result.cache_values
        ],
        "accepted_devices": [
            {
                "device_id": device.device_id,
                "status": device.status,
            }
            for device in result.accepted_devices
        ],
        "status_changes": [
            {
                "device_id": change.device_id,
                "previous_status": change.previous_status,
                "status": change.status,
                "changed_at": int(change.changed_at.timestamp()),
            }
            for change in result.status_changes
        ],
        "discarded_values": result.discarded_values,
    }


def _write_result_from_payload(
    payload: object,
) -> RealtimeWriteResult:
    if isinstance(payload, str):
        payload = json.loads(payload)
    if not isinstance(payload, Mapping):
        raise ValueError("invalid realtime outbox result")
    raw_values = payload.get("cache_values")
    raw_devices = payload.get("accepted_devices")
    raw_changes = payload.get("status_changes")
    discarded = payload.get("discarded_values")
    if (
        not isinstance(raw_values, list)
        or not isinstance(raw_devices, list)
        or not isinstance(raw_changes, list)
        or isinstance(discarded, bool)
        or not isinstance(discarded, int)
        or discarded < 0
    ):
        raise ValueError("invalid realtime outbox result")
    try:
        values = tuple(
            RealtimeValue(
                point_id=_nonempty_string(
                    item["point_id"],
                    "outbox point_id",
                ),
                device_id=_nonempty_string(
                    item["device_id"],
                    "outbox device_id",
                ),
                value=float(item["value"]),
                raw_value=_required_string(
                    item["raw_value"],
                    "outbox raw_value",
                ),
                save_time=_utc_from_timestamp(
                    _nonnegative_integer(
                        item["save_time"],
                        "outbox save_time",
                    )
                ),
            )
            for item in raw_values
            if isinstance(item, Mapping)
        )
        devices = tuple(
            DeviceSample(
                device_id=_nonempty_string(
                    item["device_id"],
                    "outbox device_id",
                ),
                status=_status(item["status"]),
                points=(),
            )
            for item in raw_devices
            if isinstance(item, Mapping)
        )
        changes = tuple(
            DeviceStatusChange(
                device_id=_nonempty_string(
                    item["device_id"],
                    "outbox device_id",
                ),
                previous_status=_status(item["previous_status"]),
                status=_status(item["status"]),
                changed_at=_utc_from_timestamp(
                    _nonnegative_integer(
                        item["changed_at"],
                        "outbox changed_at",
                    )
                ),
            )
            for item in raw_changes
            if isinstance(item, Mapping)
        )
    except (KeyError, TypeError) as exc:
        raise ValueError("invalid realtime outbox result") from exc
    if (
        len(values) != len(raw_values)
        or len(devices) != len(raw_devices)
        or len(changes) != len(raw_changes)
        or any(not math.isfinite(value.value) for value in values)
    ):
        raise ValueError("invalid realtime outbox result")
    return RealtimeWriteResult(
        cache_values=values,
        accepted_devices=devices,
        status_changes=changes,
        discarded_values=discarded,
    )


def _filter_bounds(
    filter_raw: str | None,
) -> tuple[float | None, float | None]:
    if not filter_raw:
        return None, None
    parts: dict[str, str] = {}
    for fragment in filter_raw.split(";"):
        key, separator, value = fragment.partition("=")
        if separator:
            parts[key.strip().lower()] = value.strip()

    def bound(name: str) -> float | None:
        raw = parts.get(name)
        if raw is None:
            return None
        try:
            value = float(raw)
        except ValueError:
            return None
        return value if math.isfinite(value) else None

    return bound("min"), bound("max")


def _device_event(
    *,
    device: DeviceSample,
    values: tuple[RealtimeValue, ...],
) -> str:
    return json.dumps(
        {
            "ch": f"device:{device.device_id}",
            "type": "values",
            "data": {
                "status": device.status,
                "points": [
                    {
                        "id": value.point_id,
                        "v": value.raw_value,
                        "t": int(value.save_time.timestamp()),
                    }
                    for value in values
                ],
            },
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _overview_status_event(
    change: DeviceStatusChange,
) -> str:
    return json.dumps(
        {
            "ch": "overview",
            "type": "stats",
            "data": {
                "device": {
                    "id": change.device_id,
                    "status": change.status,
                    "t": int(change.changed_at.timestamp()),
                }
            },
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _iso_utc(value: datetime) -> str:
    return (
        value.astimezone(UTC)
        .isoformat()
        .replace(
            "+00:00",
            "Z",
        )
    )


def _utc_from_timestamp(value: int) -> datetime:
    try:
        return datetime.fromtimestamp(value, UTC)
    except (OverflowError, OSError) as exc:
        raise ValueError("invalid data stream timestamp") from exc


def _positive_integer(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"invalid data stream {name}")
    return value


def _nonnegative_integer(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"invalid data stream {name}")
    return value


def _status(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value not in {0, 1}:
        raise ValueError("invalid realtime outbox status")
    return value


def _nonempty_string(value: object, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"invalid data stream {name}")
    return value


def _required_string(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"invalid data stream {name}")
    return value


def _redis_text(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8")
    if isinstance(value, str):
        return value
    return str(value)


def _stream_id(value: str) -> tuple[int, int]:
    milliseconds, separator, sequence = value.partition("-")
    if separator != "-" or not milliseconds.isdigit() or not sequence.isdigit():
        raise ValueError("invalid Redis stream ID")
    return int(milliseconds), int(sequence)
