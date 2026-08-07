"""Issue #62: a committed mutation must reach clients even if Redis blinks."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.services.ws_outbox import (
    WS_CHANNEL,
    WsOutboxError,
    WsOutboxPublisher,
    WsOutboxScheduler,
    encode_event,
    enqueue_event,
)


NOW = datetime(2026, 8, 7, 12, 0, tzinfo=UTC)


class Result:
    def __init__(self, rows: list[Mapping[str, Any]] | None = None) -> None:
        self.rows = list(rows or [])
        self.rowcount = len(self.rows)

    def mappings(self) -> "Result":
        return self

    def all(self) -> list[Mapping[str, Any]]:
        return self.rows

    def one_or_none(self) -> Mapping[str, Any] | None:
        return self.rows[0] if self.rows else None


@dataclass
class OutboxSession:
    rows: list[dict[str, Any]]
    calls: list[tuple[str, Any]] = field(default_factory=list)
    commits: int = 0

    async def execute(
        self,
        statement: object,
        params: Any = None,
    ) -> Result:
        sql = str(statement)
        self.calls.append((sql, params))
        if "SELECT id, event_id, channel" in sql:
            due = [
                row
                for row in self.rows
                if row["next_attempt_at"] <= params["now"]
                and row["attempt"] < params["max_attempts"]
            ][: params["limit"]]
            return Result(due)
        if "UPDATE ws_event_outbox" in sql and "next_attempt_at" in sql:
            targets = params.get("ids")
            for row in self.rows:
                if targets is not None and row["id"] in targets:
                    row["next_attempt_at"] = params["next_attempt_at"]
                elif targets is None and row["id"] == params.get("id"):
                    row["attempt"] = params["attempt"]
                    row["next_attempt_at"] = params["next_attempt_at"]
                    row["last_error"] = params["error"]
            return Result()
        if "DELETE FROM ws_event_outbox" in sql and "id = ANY" in sql:
            self.rows = [
                row for row in self.rows if row["id"] not in params["ids"]
            ]
            return Result()
        if "DELETE FROM ws_event_outbox" in sql:
            keep = [
                row
                for row in self.rows
                if row["created_at"] >= params["cutoff"]
            ]
            removed = len(self.rows) - len(keep)
            self.rows = keep
            result = Result()
            result.rowcount = removed
            return result
        if "count(*) AS pending" in sql:
            return Result(
                [
                    {
                        "pending": len(self.rows),
                        "oldest": min(
                            (row["created_at"] for row in self.rows),
                            default=None,
                        ),
                        "stuck": sum(
                            1
                            for row in self.rows
                            if row["attempt"] >= params["max_attempts"]
                        ),
                    }
                ]
            )
        return Result()

    async def commit(self) -> None:
        self.commits += 1


class OutboxDatabase:
    def __init__(self, session: OutboxSession) -> None:
        self.session_instance = session

    def session(self) -> Any:
        session = self.session_instance

        class Context:
            async def __aenter__(self) -> OutboxSession:
                return session

            async def __aexit__(self, *_args: object) -> None:
                return None

        return Context()


@dataclass
class FakeRedis:
    published: list[tuple[str, str]] = field(default_factory=list)
    fail_times: int = 0

    async def publish(self, channel: str, payload: str) -> int:
        if self.fail_times > 0:
            self.fail_times -= 1
            raise ConnectionError("redis is down")
        self.published.append((channel, payload))
        return 1


def outbox_row(
    identifier: int,
    *,
    attempt: int = 0,
    payload: str | None = None,
    due: datetime | None = None,
) -> dict[str, Any]:
    return {
        "id": identifier,
        "event_id": f"event-{identifier}",
        "channel": "alarms",
        "payload": payload
        or encode_event("alarms", "update", {"guid": f"alarm-{identifier}"}),
        "attempt": attempt,
        "next_attempt_at": due or NOW,
        "created_at": NOW,
    }


def publisher(
    session: OutboxSession,
    redis: FakeRedis,
    **kwargs: Any,
) -> WsOutboxPublisher:
    return WsOutboxPublisher(
        database=OutboxDatabase(session),
        redis=redis,
        wall_clock=lambda: NOW,
        **kwargs,
    )


def test_encoded_events_match_the_gateway_envelope() -> None:
    payload = encode_event("alarms", "update", {"guid": "alarm-1"})

    assert json.loads(payload) == {
        "ch": "alarms",
        "type": "update",
        "data": {"guid": "alarm-1"},
    }
    assert len(payload.encode("utf-8")) <= 1_048_576


def test_oversized_events_are_refused_at_write_time() -> None:
    with pytest.raises(WsOutboxError, match="too large"):
        encode_event("alarms", "update", {"note": "x" * 1_048_600})


@pytest.mark.asyncio
async def test_enqueue_writes_inside_the_callers_transaction() -> None:
    session = OutboxSession([])

    await enqueue_event(
        session,
        channel="alarms",
        event_type="update",
        data={"guid": "alarm-1"},
        now=NOW,
    )

    # No commit of its own: the event becomes visible with the business change.
    assert session.commits == 0
    sql, params = session.calls[0]
    assert "INSERT INTO ws_event_outbox" in sql
    assert params["channel"] == "alarms"


@pytest.mark.asyncio
async def test_drain_publishes_and_removes_delivered_events() -> None:
    session = OutboxSession([outbox_row(1), outbox_row(2)])
    redis = FakeRedis()

    delivered = await publisher(session, redis).drain_once()

    assert delivered == 2
    assert [channel for channel, _ in redis.published] == [
        WS_CHANNEL,
        WS_CHANNEL,
    ]
    assert session.rows == []


@pytest.mark.asyncio
async def test_events_survive_a_redis_outage_and_replay_after() -> None:
    session = OutboxSession([outbox_row(1)])
    redis = FakeRedis(fail_times=1)
    active = publisher(session, redis)

    assert await active.drain_once() == 0
    # The event is still there, with its failure recorded.
    assert len(session.rows) == 1
    assert session.rows[0]["attempt"] == 1
    assert session.rows[0]["last_error"] == "ConnectionError"

    session.rows[0]["next_attempt_at"] = NOW
    assert await active.drain_once() == 1
    assert session.rows == []


@pytest.mark.asyncio
async def test_one_bad_event_does_not_block_the_batch_behind_it() -> None:
    session = OutboxSession([outbox_row(1), outbox_row(2), outbox_row(3)])
    redis = FakeRedis(fail_times=1)

    delivered = await publisher(session, redis).drain_once()

    assert delivered == 2
    assert [row["id"] for row in session.rows] == [1]


@pytest.mark.asyncio
async def test_failed_events_back_off_instead_of_spinning() -> None:
    session = OutboxSession([outbox_row(1, attempt=3)])
    redis = FakeRedis(fail_times=1)

    await publisher(session, redis).drain_once()

    assert session.rows[0]["attempt"] == 4
    assert session.rows[0]["next_attempt_at"] > NOW


@pytest.mark.asyncio
async def test_poison_events_stop_being_claimed() -> None:
    session = OutboxSession([outbox_row(1, attempt=12)])
    redis = FakeRedis()

    assert await publisher(session, redis).drain_once() == 0
    assert redis.published == []
    # Kept for diagnosis rather than silently dropped.
    assert len(session.rows) == 1


@pytest.mark.asyncio
async def test_claimed_events_are_hidden_from_a_second_publisher() -> None:
    session = OutboxSession([outbox_row(1)])
    redis = FakeRedis()
    active = publisher(session, redis)

    await active._claim(NOW)

    assert session.rows[0]["next_attempt_at"] > NOW


@pytest.mark.asyncio
async def test_backlog_reports_depth_and_oldest_age() -> None:
    session = OutboxSession(
        [outbox_row(1), outbox_row(2, attempt=12)]
    )
    session.rows[0]["created_at"] = NOW - timedelta(seconds=45)

    backlog = await publisher(session, FakeRedis()).backlog()

    assert backlog["pending"] == 2
    assert backlog["stuck"] == 1
    assert backlog["oldest_age_s"] == 45.0


@pytest.mark.asyncio
async def test_purge_drops_events_past_the_retention_window() -> None:
    session = OutboxSession([outbox_row(1), outbox_row(2)])
    session.rows[0]["created_at"] = NOW - timedelta(days=2)

    purged = await publisher(session, FakeRedis()).purge_expired()

    assert purged == 1
    assert [row["id"] for row in session.rows] == [2]


@pytest.mark.asyncio
async def test_scheduler_keeps_draining_after_a_failure() -> None:
    drains = 0

    class FlakyPublisher:
        async def drain_once(self) -> int:
            nonlocal drains
            drains += 1
            if drains == 1:
                raise RuntimeError("transient")
            return 0

    scheduler = WsOutboxScheduler(
        publisher=FlakyPublisher(),  # type: ignore[arg-type]
        poll_interval_s=0.001,
    )
    await scheduler.start()
    for _ in range(200):
        if drains >= 2:
            break
        await asyncio.sleep(0.001)
    await scheduler.stop()

    assert drains >= 2
    assert scheduler.is_running is False


@pytest.mark.asyncio
async def test_malformed_rows_are_rejected_rather_than_published() -> None:
    session = OutboxSession([outbox_row(1)])
    session.rows[0]["payload"] = ""
    redis = FakeRedis()

    with pytest.raises(WsOutboxError):
        await publisher(session, redis).drain_once()
    assert redis.published == []
