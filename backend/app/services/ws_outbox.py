"""Transactional outbox for WebSocket fan-out of API-side mutations.

Issue #62: acknowledging, closing and quick-silencing an alarm committed the
database change and then published to Redis best-effort. A publish failure was
logged and aborted the rest of the batch, so the database said "acknowledged"
while every connected client kept showing the old state until something else
happened to refresh it. The ingest paths already solve this with an outbox;
the API side now uses the same shape.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text


LOGGER = logging.getLogger(__name__)

WS_CHANNEL = "dcm:ws:events"

_MAX_PAYLOAD_BYTES = 1_048_576
# Poison rows keep their backoff instead of being deleted, so a payload the
# gateway rejects stays visible for diagnosis rather than vanishing.
_MAX_ATTEMPTS = 12
_RETENTION = timedelta(days=1)


class WsOutboxError(RuntimeError):
    """An event cannot be stored or replayed under the outbox contract."""


@dataclass(frozen=True, slots=True)
class WsOutboxEvent:
    id: int
    event_id: str
    channel: str
    payload: str
    attempt: int


def encode_event(
    channel: str,
    event_type: str,
    data: Mapping[str, Any],
) -> str:
    payload = json.dumps(
        {"ch": channel, "type": event_type, "data": dict(data)},
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )
    if len(payload.encode("utf-8")) > _MAX_PAYLOAD_BYTES:
        raise WsOutboxError("websocket event is too large")
    return payload


async def enqueue_event(
    session: Any,
    *,
    channel: str,
    event_type: str,
    data: Mapping[str, Any],
    now: datetime,
) -> None:
    """Write one event inside the caller's transaction.

    The caller must not commit on behalf of the outbox; the event becomes
    visible exactly when the business change does.
    """
    await session.execute(
        text(
            """
            INSERT INTO ws_event_outbox (
              channel, payload, next_attempt_at, created_at
            )
            VALUES (:channel, :payload, :now, :now)
            """
        ),
        {
            "channel": channel,
            "payload": encode_event(channel, event_type, data),
            "now": now,
        },
    )


class WsOutboxPublisher:
    """Drain the outbox into Redis, one claimed batch at a time."""

    def __init__(
        self,
        *,
        database: Any,
        redis: Any,
        batch_size: int = 64,
        publish_timeout_s: float = 2.0,
        wall_clock: Callable[[], datetime] = (
            lambda: datetime.now(UTC)
        ),
    ) -> None:
        if batch_size < 1 or publish_timeout_s <= 0:
            raise ValueError("invalid ws outbox publisher bounds")
        self._database = database
        self._redis = redis
        self._batch_size = batch_size
        self._publish_timeout_s = publish_timeout_s
        self._wall_clock = wall_clock

    async def drain_once(self) -> int:
        now = self._wall_clock().astimezone(UTC)
        events = await self._claim(now)
        if not events:
            return 0
        delivered: list[int] = []
        failed: list[tuple[int, int, str]] = []
        for event in events:
            try:
                await asyncio.wait_for(
                    self._redis.publish(WS_CHANNEL, event.payload),
                    timeout=self._publish_timeout_s,
                )
            except Exception as exc:
                # Each event retries on its own schedule, so one bad payload
                # cannot block the batch behind it (issue #62).
                failed.append(
                    (event.id, event.attempt + 1, type(exc).__name__)
                )
            else:
                delivered.append(event.id)
        await self._settle(delivered, failed, now)
        return len(delivered)

    async def _claim(self, now: datetime) -> list[WsOutboxEvent]:
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    SELECT id, event_id, channel, payload, attempt
                    FROM ws_event_outbox
                    WHERE next_attempt_at <= :now
                      AND attempt < :max_attempts
                    ORDER BY next_attempt_at, id
                    FOR UPDATE SKIP LOCKED
                    LIMIT :limit
                    """
                ),
                {
                    "now": now,
                    "limit": self._batch_size,
                    "max_attempts": _MAX_ATTEMPTS,
                },
            )
            rows = result.mappings().all()
            claimed = [_event(row) for row in rows]
            if claimed:
                # Push the due time out while this batch is in flight so a
                # second publisher does not pick the same rows up.
                await session.execute(
                    text(
                        """
                        UPDATE ws_event_outbox
                        SET next_attempt_at = :next_attempt_at
                        WHERE id = ANY(CAST(:ids AS bigint[]))
                        """
                    ),
                    {
                        "ids": [event.id for event in claimed],
                        "next_attempt_at": now + timedelta(seconds=30),
                    },
                )
            await session.commit()
        return claimed

    async def _settle(
        self,
        delivered: Iterable[int],
        failed: Iterable[tuple[int, int, str]],
        now: datetime,
    ) -> None:
        delivered_ids = list(delivered)
        failures = list(failed)
        if not delivered_ids and not failures:
            return
        async with self._database.session() as session:
            if delivered_ids:
                await session.execute(
                    text(
                        """
                        DELETE FROM ws_event_outbox
                        WHERE id = ANY(CAST(:ids AS bigint[]))
                        """
                    ),
                    {"ids": delivered_ids},
                )
            for event_id, attempt, error in failures:
                await session.execute(
                    text(
                        """
                        UPDATE ws_event_outbox
                        SET attempt = :attempt,
                            next_attempt_at = :next_attempt_at,
                            last_error = :error
                        WHERE id = :id
                        """
                    ),
                    {
                        "id": event_id,
                        "attempt": attempt,
                        "next_attempt_at": now + _backoff(attempt),
                        "error": error[:128],
                    },
                )
            await session.commit()

    async def purge_expired(self) -> int:
        """Drop events too old to be useful to a client that reconnects."""
        now = self._wall_clock().astimezone(UTC)
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    DELETE FROM ws_event_outbox
                    WHERE created_at < :cutoff
                    """
                ),
                {"cutoff": now - _RETENTION},
            )
            await session.commit()
        rowcount = getattr(result, "rowcount", 0)
        return rowcount if isinstance(rowcount, int) and rowcount > 0 else 0

    async def backlog(self) -> dict[str, Any]:
        """Depth, oldest age and stuck count, for monitoring."""
        now = self._wall_clock().astimezone(UTC)
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    SELECT
                      count(*) AS pending,
                      min(created_at) AS oldest,
                      count(*) FILTER (
                        WHERE attempt >= :max_attempts
                      ) AS stuck
                    FROM ws_event_outbox
                    """
                ),
                {"max_attempts": _MAX_ATTEMPTS},
            )
            row = result.mappings().one_or_none() or {}
        oldest = row.get("oldest")
        return {
            "pending": _count(row.get("pending")),
            "stuck": _count(row.get("stuck")),
            "oldest_age_s": (
                round((now - oldest).total_seconds(), 3)
                if isinstance(oldest, datetime)
                else None
            ),
        }


class WsOutboxScheduler:
    """Run the publisher on an interval, surviving transient failures."""

    def __init__(
        self,
        *,
        publisher: WsOutboxPublisher,
        poll_interval_s: float = 1.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if poll_interval_s <= 0:
            raise ValueError("poll_interval_s must be positive")
        self._publisher = publisher
        self._poll_interval_s = poll_interval_s
        self._sleep = sleep
        self._task: asyncio.Task[None] | None = None

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        if self.is_running:
            raise RuntimeError("ws outbox scheduler is already running")
        self._task = asyncio.create_task(
            self._run(),
            name="api-ws-outbox-publisher",
        )

    async def stop(self) -> None:
        task = self._task
        self._task = None
        if task is None:
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def _run(self) -> None:
        while True:
            try:
                await self._publisher.drain_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOGGER.warning(
                    "ws outbox drain failed error_type=%s",
                    type(exc).__name__,
                )
            await self._sleep(self._poll_interval_s)


def _backoff(attempt: int) -> timedelta:
    return timedelta(seconds=min(60.0, 2.0 ** min(attempt, 6)))


def _count(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


def _event(row: Mapping[str, Any]) -> WsOutboxEvent:
    identifier = row.get("id")
    channel = row.get("channel")
    payload = row.get("payload")
    attempt = row.get("attempt")
    if (
        isinstance(identifier, bool)
        or not isinstance(identifier, int)
        or identifier <= 0
        or not isinstance(channel, str)
        or not channel
        or not isinstance(payload, str)
        or not payload
        or isinstance(attempt, bool)
        or not isinstance(attempt, int)
        or attempt < 0
    ):
        raise WsOutboxError("ws outbox row is invalid")
    return WsOutboxEvent(
        id=identifier,
        event_id=str(row.get("event_id") or ""),
        channel=channel,
        payload=payload,
        attempt=attempt,
    )
