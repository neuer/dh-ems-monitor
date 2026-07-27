from __future__ import annotations

import asyncio
import json
import logging
import secrets
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from sqlalchemy import text

from app.schemas.ems_alarm import AlarmMessage, parse_alarm_payload
from app.services.silences import SilenceMatcher
from app.worker.noise import NoiseDecision, NoiseReducer

LOGGER = logging.getLogger(__name__)

_ALARM_COLUMNS = """
guid, resource_id, resource_kind, occurred, level, event_type,
content, snapshot, event_time, event_location, event_source,
masked, silenced, storm_merged, dedup_count, dedup_parent_guid,
last_occur_at, recovered, recover_time, recover_source,
acked, ack_by, ack_time, ack_note,
manual_closed, closed_by, closed_time, closed_note,
remind_count,
ems_accept_time, ems_accept_des, ems_accept_by,
ems_confirm_time, ems_confirm_des, ems_confirm_by
"""

_OCCURRENCE_UPSERT = text(
    f"""
    INSERT INTO alarms (
      guid, resource_id, resource_kind, occurred, level, event_type, content,
      snapshot, event_time, event_location, event_source,
      masked, silenced, silence_rule_id, storm_merged, dedup_parent_guid,
      last_occur_at
    )
    VALUES (
      :guid, :resource_id, :resource_kind, true, :level, :event_type, :content,
      :snapshot, :lifecycle_time, :event_location, :event_source,
      :masked, :silenced, :silence_rule_id, :storm_merged,
      :dedup_parent_guid, :lifecycle_time
    )
    ON CONFLICT (guid) DO UPDATE SET
      resource_id = EXCLUDED.resource_id,
      resource_kind = EXCLUDED.resource_kind,
      occurred = true,
      level = EXCLUDED.level,
      event_type = EXCLUDED.event_type,
      content = EXCLUDED.content,
      snapshot = EXCLUDED.snapshot,
      event_time = EXCLUDED.event_time,
      event_location = EXCLUDED.event_location,
      event_source = EXCLUDED.event_source,
      masked = EXCLUDED.masked,
      silenced = EXCLUDED.silenced,
      silence_rule_id = EXCLUDED.silence_rule_id,
      storm_merged = CASE
        WHEN alarms.occurred THEN alarms.storm_merged
        ELSE EXCLUDED.storm_merged
      END,
      dedup_parent_guid = CASE
        WHEN alarms.occurred THEN alarms.dedup_parent_guid
        ELSE EXCLUDED.dedup_parent_guid
      END,
      last_occur_at = GREATEST(
        COALESCE(alarms.last_occur_at, EXCLUDED.event_time),
        EXCLUDED.event_time
      ),
      updated_at = now()
    WHERE alarms.event_time IS NULL
       OR alarms.event_time < EXCLUDED.event_time
    RETURNING {_ALARM_COLUMNS}
    """
)

_RECOVERY_UPSERT = text(
    f"""
    INSERT INTO alarms (
      guid, resource_id, resource_kind, occurred, recovered,
      recover_time, recover_des, recover_by, recover_source
    )
    VALUES (
      :guid, :resource_id, :resource_kind, false, true,
      :lifecycle_time, :description, :actor, :recover_source
    )
    ON CONFLICT (guid) DO UPDATE SET
      resource_id = EXCLUDED.resource_id,
      recovered = true,
      recover_time = EXCLUDED.recover_time,
      recover_des = EXCLUDED.recover_des,
      recover_by = EXCLUDED.recover_by,
      recover_source = :recover_source,
      updated_at = now()
    WHERE alarms.recover_time IS NULL
       OR alarms.recover_time < EXCLUDED.recover_time
    RETURNING {_ALARM_COLUMNS}
    """
)

_ACCEPT_UPSERT = text(
    f"""
    INSERT INTO alarms (
      guid, resource_id, occurred,
      ems_accept_time, ems_accept_des, ems_accept_by
    )
    VALUES (
      :guid, :resource_id, false,
      :lifecycle_time, :description, :actor
    )
    ON CONFLICT (guid) DO UPDATE SET
      resource_id = EXCLUDED.resource_id,
      ems_accept_time = EXCLUDED.ems_accept_time,
      ems_accept_des = EXCLUDED.ems_accept_des,
      ems_accept_by = EXCLUDED.ems_accept_by,
      updated_at = now()
    WHERE (
      :lifecycle_time IS NOT NULL
      AND (
        alarms.ems_accept_time IS NULL
        OR alarms.ems_accept_time < :lifecycle_time
      )
    ) OR (
      :lifecycle_time IS NULL
      AND alarms.ems_accept_time IS NULL
      AND alarms.ems_accept_des IS NULL
      AND alarms.ems_accept_by IS NULL
    )
    RETURNING {_ALARM_COLUMNS}
    """
)

_CONFIRM_UPSERT = text(
    f"""
    INSERT INTO alarms (
      guid, resource_id, occurred,
      ems_confirm_time, ems_confirm_des, ems_confirm_by
    )
    VALUES (
      :guid, :resource_id, false,
      :lifecycle_time, :description, :actor
    )
    ON CONFLICT (guid) DO UPDATE SET
      resource_id = EXCLUDED.resource_id,
      ems_confirm_time = EXCLUDED.ems_confirm_time,
      ems_confirm_des = EXCLUDED.ems_confirm_des,
      ems_confirm_by = EXCLUDED.ems_confirm_by,
      updated_at = now()
    WHERE (
      :lifecycle_time IS NOT NULL
      AND (
        alarms.ems_confirm_time IS NULL
        OR alarms.ems_confirm_time < :lifecycle_time
      )
    ) OR (
      :lifecycle_time IS NULL
      AND alarms.ems_confirm_time IS NULL
      AND alarms.ems_confirm_des IS NULL
      AND alarms.ems_confirm_by IS NULL
    )
    RETURNING {_ALARM_COLUMNS}
    """
)

_COMMIT_ALARM = """
local message_id = ARGV[1]
local event_count = tonumber(ARGV[2])
local lease_token = ARGV[3]
if redis.call('GET', KEYS[5]) ~= lease_token then
  return redis.error_reply('worker alarm singleton lease lost')
end
local argument_index = 4
for _ = 1, event_count do
  local action = ARGV[argument_index]
  local guid = ARGV[argument_index + 1]
  local payload = ARGV[argument_index + 2]
  redis.call('PUBLISH', KEYS[2], payload)
  redis.call(
    'XADD',
    KEYS[1],
    'MAXLEN',
    '~',
    '10000',
    '*',
    'type',
    'alarm_lifecycle',
    'source_id',
    message_id,
    'action',
    action,
    'guid',
    guid
  )
  argument_index = argument_index + 3
end
redis.call('XDEL', KEYS[4], message_id)
redis.call('SET', KEYS[3], message_id)
return {event_count, event_count}
"""

_DEAD_LETTER = """
if redis.call('GET', KEYS[4]) ~= ARGV[3] then
  return redis.error_reply('worker alarm singleton lease lost')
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
  return redis.error_reply('worker alarm singleton lease lost')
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


class SingletonAlarmLeaseUnavailable(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class AlarmEvent:
    action: str
    guid: str
    payload: str


@dataclass(frozen=True, slots=True)
class AlarmWriteResult:
    events: tuple[AlarmEvent, ...]


class AlarmRepository(Protocol):
    async def apply(
        self,
        source_id: str,
        message: AlarmMessage,
    ) -> AlarmWriteResult: ...

    async def acknowledge(self, source_id: str) -> None: ...

    async def cleanup_acknowledged(self, cursor: str) -> None: ...


class AlarmNotificationRouter(Protocol):
    async def route_lifecycle(
        self,
        session: Any,
        message: AlarmMessage,
        row: Mapping[str, Any],
    ) -> int: ...


class AlarmWebhookRouter(Protocol):
    async def route_lifecycle(
        self,
        session: Any,
        message: AlarmMessage,
        row: Mapping[str, Any],
    ) -> int: ...


class DatabaseAlarmRepository:
    def __init__(
        self,
        *,
        database: Any,
        silence_matcher: SilenceMatcher | None = None,
        noise_reducer: NoiseReducer | None = None,
        notification_router: AlarmNotificationRouter | None = None,
        webhook_router: AlarmWebhookRouter | None = None,
    ) -> None:
        self._database = database
        self._silence_matcher = silence_matcher
        self._noise_reducer = noise_reducer
        self._notification_router = notification_router
        self._webhook_router = webhook_router

    async def apply(
        self,
        source_id: str,
        message: AlarmMessage,
    ) -> AlarmWriteResult:
        source_ms, source_seq = _stream_id(source_id)
        async with self._database.session() as session:
            outbox_result = await session.execute(
                text(
                    "SELECT result FROM alarm_ingest_outbox "
                    "WHERE source_id = :source_id FOR UPDATE"
                ),
                {"source_id": source_id},
            )
            persisted = outbox_result.scalar_one_or_none()
            if persisted is not None:
                return _write_result_from_payload(persisted)

            await session.execute(
                text(
                    "INSERT INTO alarm_msg_log "
                    "(guid, msg_type, payload) "
                    "VALUES (:guid, :msg_type, CAST(:payload AS jsonb))"
                ),
                {
                    "guid": message.guid,
                    "msg_type": message.msg_type,
                    "payload": json.dumps(
                        message.raw_payload,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                },
            )
            statement = {
                0: _OCCURRENCE_UPSERT,
                1: _RECOVERY_UPSERT,
                2: _ACCEPT_UPSERT,
                3: _CONFIRM_UPSERT,
            }[message.msg_type]
            unknown_time_without_metadata = (
                message.msg_type in {2, 3}
                and message.lifecycle_time is None
                and message.description is None
                and message.actor is None
            )
            silence_rule_id = None
            if (
                message.msg_type == 0
                and self._silence_matcher is not None
            ):
                assert message.level is not None
                assert message.lifecycle_time is not None
                silence_rule_id = await self._silence_matcher.match(
                    session,
                    resource_kind=message.resource_kind,
                    resource_id=message.resource_id,
                    level=message.level,
                    occurred_at=message.lifecycle_time,
                )
            noise_decision = NoiseDecision()
            if (
                message.msg_type == 0
                and self._noise_reducer is not None
            ):
                noise_decision = await self._noise_reducer.decide(
                    session,
                    message,
                    silenced=silence_rule_id is not None,
                )
            alarm_result = await session.execute(
                statement,
                {
                    "guid": message.guid,
                    "resource_id": message.resource_id,
                    "resource_kind": message.resource_kind,
                    "lifecycle_time": message.lifecycle_time,
                    "level": message.level,
                    "event_type": message.event_type,
                    "content": message.content,
                    "snapshot": message.snapshot,
                    "event_location": message.event_location,
                    "event_source": message.event_source,
                    "masked": message.masked,
                    "silenced": silence_rule_id is not None,
                    "silence_rule_id": silence_rule_id,
                    "storm_merged": noise_decision.storm_merged,
                    "dedup_parent_guid": (
                        noise_decision.dedup_parent_guid
                    ),
                    "description": (
                        "" if unknown_time_without_metadata else message.description
                    ),
                    "actor": "" if unknown_time_without_metadata else message.actor,
                    "recover_source": (
                        "reconcile"
                        if message.ingest_source == "reconcile"
                        else (
                            "platform"
                            if message.ingest_source == "platform"
                            else "ems"
                        )
                    ),
                },
            )
            row = alarm_result.mappings().one_or_none()
            if (
                row is not None
                and message.ingest_source != "init"
                and self._notification_router is not None
            ):
                # ConfigError must fail closed: never write a successful
                # outbox without durable notification intents (issue #4).
                await self._notification_router.route_lifecycle(
                    session,
                    message,
                    row,
                )
            if (
                row is not None
                and message.ingest_source != "init"
                and self._webhook_router is not None
            ):
                await self._webhook_router.route_lifecycle(
                    session,
                    message,
                    row,
                )
            event = (
                None
                if row is None or message.ingest_source == "init"
                else _event_for(message=message, row=row)
            )
            result = AlarmWriteResult(events=() if event is None else (event,))
            await session.execute(
                text(
                    "INSERT INTO alarm_ingest_outbox "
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
                    "DELETE FROM alarm_ingest_outbox "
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


class AlarmStreamConsumer:
    def __init__(
        self,
        *,
        redis: Any,
        repository: AlarmRepository,
        stream: str = "dcm:ingress:alarm",
        cursor_key: str = "dcm:worker:alarm-cursor",
        lease_key: str = "dcm:worker:alarm-lease",
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        wall_clock: Callable[[], datetime] = (lambda: datetime.now(UTC)),
        lease_ttl_s: int = 30,
        lease_renew_interval_s: float = 10,
    ) -> None:
        if lease_ttl_s <= 0:
            raise ValueError("lease_ttl_s must be positive")
        if lease_renew_interval_s <= 0 or lease_renew_interval_s >= lease_ttl_s:
            raise ValueError("lease_renew_interval_s must be below lease_ttl_s")
        self._redis = redis
        self._repository = repository
        self._stream = stream
        self._cursor_key = cursor_key
        self._lease_key = lease_key
        self._sleep = sleep
        self._wall_clock = wall_clock
        self._lease_ttl_s = lease_ttl_s
        self._lease_renew_interval_s = lease_renew_interval_s
        self._lease_token = secrets.token_urlsafe(32)
        self._lease_acquired = False
        self._task: asyncio.Task[None] | None = None
        self._cursor: str | None = None

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        if self.is_running:
            raise RuntimeError("alarm stream consumer is already running")
        acquired = await self._redis.set(
            self._lease_key,
            self._lease_token,
            nx=True,
            ex=self._lease_ttl_s,
        )
        if not acquired:
            raise SingletonAlarmLeaseUnavailable(
                "worker alarm singleton lease is already held"
            )
        self._lease_acquired = True
        try:
            self._cursor = await self.initial_cursor()
            await self.cleanup_consumed(self._cursor)
            self._task = asyncio.create_task(
                self._supervise(),
                name="worker-alarm-stream-supervisor",
            )
        except BaseException:
            await self._release_lease()
            raise

    async def stop(self) -> None:
        task = self._task
        self._task = None
        self._cursor = None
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
            raise RuntimeError("alarm stream consumer is not running")
        await asyncio.shield(task)

    async def _supervise(self) -> None:
        consumer_task = asyncio.create_task(
            self.run(),
            name="worker-alarm-stream-consumer",
        )
        lease_task = asyncio.create_task(
            self._maintain_lease(),
            name="worker-alarm-lease-renewal",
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
            raise RuntimeError("worker alarm supervisor stopped")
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
                raise SingletonAlarmLeaseUnavailable(
                    "worker alarm singleton lease was lost"
                )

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
                "worker alarm lease release failed: %s",
                type(exc).__name__,
            )

    async def run(self) -> None:
        cursor = self._cursor
        if cursor is None:
            cursor = await self.initial_cursor()
        failure_delay = 1
        while True:
            try:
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
                    "alarm stream consumer failed: %s",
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
                        "alarm stream cursor reload failed: %s",
                        type(cursor_exc).__name__,
                    )
                await self._sleep(failure_delay)
                failure_delay = min(failure_delay * 2, 60)

    async def initial_cursor(self) -> str:
        await self._redis.setnx(self._cursor_key, "0-0")
        cursor = await self._redis.get(self._cursor_key)
        if cursor is None:
            raise RuntimeError("alarm stream cursor is unavailable")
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

    async def process_entry(
        self,
        message_id: str,
        fields: Mapping[Any, Any],
    ) -> bool:
        _stream_id(message_id)
        try:
            message = parse_alarm_entry(
                fields,
                now=self._wall_clock(),
            )
        except (TypeError, UnicodeError, ValueError) as exc:
            LOGGER.warning(
                "invalid alarm stream entry quarantined: %s",
                type(exc).__name__,
            )
            await self._redis.eval(
                _DEAD_LETTER,
                4,
                "dcm:worker:alarm-dead-letter",
                self._cursor_key,
                self._stream,
                self._lease_key,
                message_id,
                type(exc).__name__,
                self._lease_token,
            )
            # Issue #34: collector wait can observe quarantine vs success.
            await self._redis.set(
                f"dcm:worker:alarm-dead:{message_id}",
                "1",
                ex=86_400,
            )
            return False

        result = await self._repository.apply(message_id, message)
        event_arguments = tuple(
            argument
            for event in result.events
            for argument in (
                event.action,
                event.guid,
                event.payload,
            )
        )
        await self._redis.eval(
            _COMMIT_ALARM,
            5,
            "dcm:internal:events",
            "dcm:ws:events",
            self._cursor_key,
            self._stream,
            self._lease_key,
            message_id,
            str(len(result.events)),
            self._lease_token,
            *event_arguments,
        )
        await self._repository.acknowledge(message_id)
        await self._redis.set(
            f"dcm:worker:alarm-applied:{message_id}",
            "1",
            ex=86_400,
        )
        return True


def parse_alarm_entry(
    fields: Mapping[Any, Any],
    *,
    now: datetime | None = None,
) -> AlarmMessage:
    values = {_redis_text(key): _redis_text(value) for key, value in fields.items()}
    if values.get("kind") != "alarm":
        raise ValueError("invalid alarm stream kind")
    raw = values.get("payload")
    if raw is None:
        raise ValueError("alarm stream payload is missing")
    payload = json.loads(raw)
    return parse_alarm_payload(payload, now=now)


def _event_for(
    *,
    message: AlarmMessage,
    row: Mapping[str, Any],
) -> AlarmEvent | None:
    if not bool(row["occurred"]):
        return None
    action = {
        0: "occur",
        1: "recover",
        2: "ems_accept",
        3: "ems_confirm",
    }[message.msg_type]
    if message.msg_type == 0:
        event_type = "alarm"
        data = _alarm_object(row)
    elif message.msg_type == 1:
        event_type = "update"
        data = {
            "guid": message.guid,
            "recovered": bool(row["recovered"]),
            "recover_time": _iso_optional(row["recover_time"]),
            "recover_source": row["recover_source"],
        }
    elif message.msg_type == 2:
        event_type = "update"
        data = {
            "guid": message.guid,
            "ems_accept_time": _iso_optional(row["ems_accept_time"]),
            "ems_accept_des": row["ems_accept_des"],
            "ems_accept_by": row["ems_accept_by"],
        }
    else:
        event_type = "update"
        data = {
            "guid": message.guid,
            "ems_confirm_time": _iso_optional(row["ems_confirm_time"]),
            "ems_confirm_des": row["ems_confirm_des"],
            "ems_confirm_by": row["ems_confirm_by"],
        }
    return AlarmEvent(
        action=action,
        guid=message.guid,
        payload=json.dumps(
            {
                "ch": "alarms",
                "type": event_type,
                "data": data,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ),
    )


def _alarm_object(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "guid": row["guid"],
        "resource_id": row["resource_id"],
        "resource_kind": row["resource_kind"],
        "occurred": bool(row["occurred"]),
        "level": row["level"],
        "event_type": row["event_type"],
        "content": row["content"],
        "snapshot": row["snapshot"],
        "event_time": _iso_optional(row["event_time"]),
        "event_location": row["event_location"],
        "event_source": row["event_source"],
        "masked": bool(row["masked"]),
        "silenced": bool(row["silenced"]),
        "storm_merged": bool(row["storm_merged"]),
        "dedup_count": row["dedup_count"],
        "dedup_parent_guid": row["dedup_parent_guid"],
        "last_occur_at": _iso_optional(row["last_occur_at"]),
        "recovered": bool(row["recovered"]),
        "recover_time": _iso_optional(row["recover_time"]),
        "recover_source": row["recover_source"],
        "acked": bool(row["acked"]),
        "ack_by": row["ack_by"],
        "ack_time": _iso_optional(row["ack_time"]),
        "ack_note": row["ack_note"],
        "manual_closed": bool(row["manual_closed"]),
        "closed_by": row["closed_by"],
        "closed_time": _iso_optional(row["closed_time"]),
        "closed_note": row["closed_note"],
        "remind_count": row["remind_count"],
        "ems_accept_time": _iso_optional(row["ems_accept_time"]),
        "ems_confirm_time": _iso_optional(row["ems_confirm_time"]),
    }


def _write_result_payload(
    result: AlarmWriteResult,
) -> dict[str, Any]:
    return {
        "events": [
            {
                "action": event.action,
                "guid": event.guid,
                "payload": event.payload,
            }
            for event in result.events
        ]
    }


def _write_result_from_payload(
    payload: object,
) -> AlarmWriteResult:
    if isinstance(payload, str):
        payload = json.loads(payload)
    if not isinstance(payload, Mapping):
        raise ValueError("invalid alarm outbox result")
    raw_events = payload.get("events")
    if not isinstance(raw_events, list):
        raise ValueError("invalid alarm outbox result")
    events: list[AlarmEvent] = []
    for raw_event in raw_events:
        if not isinstance(raw_event, Mapping):
            raise ValueError("invalid alarm outbox result")
        events.append(
            AlarmEvent(
                action=_nonempty_string(
                    raw_event.get("action"),
                    "outbox action",
                ),
                guid=_nonempty_string(
                    raw_event.get("guid"),
                    "outbox guid",
                ),
                payload=_nonempty_string(
                    raw_event.get("payload"),
                    "outbox payload",
                ),
            )
        )
    return AlarmWriteResult(events=tuple(events))


def _nonempty_string(value: object, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"invalid alarm {name}")
    return value


def _iso_optional(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, datetime):
        raise ValueError("invalid alarm database timestamp")
    return (
        value.astimezone(UTC)
        .isoformat()
        .replace(
            "+00:00",
            "Z",
        )
    )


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
