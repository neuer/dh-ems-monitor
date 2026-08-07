"""Issue #59: one slow provider must not stall every other channel."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import pytest

from app.worker.notification_pipeline import (
    DatabaseNotificationPipeline,
    NotificationPipelineScheduler,
)
from app.worker.notifications import Receiver, SendResult
from tests.worker.test_notification_pipeline import (
    NOW,
    DELIVERY_ID,
    FakeResult,
)


def row(
    notification_id: int,
    channel: str,
    *,
    kind: str = "alarm",
) -> dict[str, Any]:
    return {
        "id": notification_id,
        "delivery_id": DELIVERY_ID,
        "kind": kind,
        "channel": channel,
        "receiver": (
            "13800000001" if channel in {"sms", "voice"} else "ops@example.com"
        ),
        "text": "一级告警",
        "attempt": 0,
        "consecutive_failures": 0,
        "circuit_open_until": None,
    }


@dataclass
class ChannelSession:
    """Serves rows per channel, so each drain claims only its own work."""

    queues: dict[str, list[Mapping[str, Any]]]
    calls: list[tuple[str, Any]] = field(default_factory=list)
    commits: int = 0

    async def execute(
        self,
        statement: object,
        params: Any = None,
    ) -> FakeResult:
        sql = str(statement)
        self.calls.append((sql, params))
        if (
            "FROM notifications AS notification" in sql
            and "LEFT JOIN notification_channel_state" in sql
        ):
            channel = (params or {}).get("channel_filter")
            pending = self.queues.get(channel or "", [])
            if not pending:
                return FakeResult(rows=[])
            return FakeResult(rows=[pending.pop(0)])
        if "status = 'sending'" in sql and "SELECT id" in sql:
            return FakeResult(
                rows=[{"id": (params or {}).get("notification_id", 1)}]
            )
        return FakeResult(rowcount=1)

    async def commit(self) -> None:
        self.commits += 1


class ChannelDatabase:
    def __init__(self, session: ChannelSession) -> None:
        self.session_instance = session

    def session(self) -> Any:
        session = self.session_instance

        class Context:
            async def __aenter__(self) -> ChannelSession:
                return session

            async def __aexit__(self, *_args: object) -> None:
                return None

        return Context()


@dataclass
class SlowAdapter:
    result: SendResult
    delay_s: float = 0.0
    idempotent: bool = False
    started: list[float] = field(default_factory=list)
    finished: list[float] = field(default_factory=list)

    async def send(
        self,
        kind: str,
        receivers: list[Receiver],
        text: str,
        delivery_id: str = "",
    ) -> SendResult:
        self.started.append(asyncio.get_running_loop().time())
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        self.finished.append(asyncio.get_running_loop().time())
        return self.result


@pytest.mark.asyncio
async def test_a_stalled_channel_does_not_hold_up_the_others() -> None:
    slow = SlowAdapter(SendResult(True, "ok", 1), delay_s=0.2)
    fast_wecom = SlowAdapter(SendResult(True, "ok", 1))
    fast_email = SlowAdapter(SendResult(True, "ok", 1))
    session = ChannelSession(
        {
            "sms": [row(1, "sms")],
            "wecom": [row(2, "wecom")],
            "email": [row(3, "email")],
        }
    )
    pipeline = DatabaseNotificationPipeline(
        database=ChannelDatabase(session),
        adapters={
            "sms": slow,
            "wecom": fast_wecom,
            "email": fast_email,
        },
    )

    processed = await pipeline.deliver_due(now=NOW)

    assert processed == 3
    # Both fast channels completed before the slow one did.
    assert fast_wecom.finished[0] < slow.finished[0]
    assert fast_email.finished[0] < slow.finished[0]


@pytest.mark.asyncio
async def test_each_channel_claims_only_its_own_rows() -> None:
    adapters = {
        channel: SlowAdapter(SendResult(True, "ok", 1))
        for channel in ("sms", "wecom", "email")
    }
    session = ChannelSession(
        {
            "sms": [row(1, "sms"), row(2, "sms")],
            "wecom": [row(3, "wecom")],
            "email": [],
        }
    )
    pipeline = DatabaseNotificationPipeline(
        database=ChannelDatabase(session),
        adapters=adapters,
    )

    processed = await pipeline.deliver_due(now=NOW)

    assert processed == 3
    filters = {
        params["channel_filter"]
        for sql, params in session.calls
        if "LEFT JOIN notification_channel_state" in sql
        and isinstance(params, dict)
        and "channel_filter" in params
    }
    assert filters == {"sms", "wecom", "email"}


@pytest.mark.asyncio
async def test_a_channel_pool_runs_its_deliveries_concurrently() -> None:
    slow = SlowAdapter(SendResult(True, "ok", 1), delay_s=0.1)
    session = ChannelSession({"sms": [row(index, "sms") for index in range(1, 5)]})
    pipeline = DatabaseNotificationPipeline(
        database=ChannelDatabase(session),
        adapters={"sms": slow},
        channel_concurrency={"sms": 4},
    )

    processed = await pipeline.deliver_due(now=NOW)

    assert processed == 4
    # Four 100 ms sends overlapped rather than summing to 400 ms.
    assert max(slow.finished) - min(slow.started) < 0.35


@pytest.mark.asyncio
async def test_voice_stays_serial_by_default() -> None:
    pipeline = DatabaseNotificationPipeline(
        database=ChannelDatabase(ChannelSession({})),
        adapters={},
    )

    assert pipeline.channel_concurrency["voice"] == 1


@pytest.mark.asyncio
async def test_one_failing_channel_keeps_the_others_progress() -> None:
    class BrokenAdapter(SlowAdapter):
        async def send(self, *args: object, **kwargs: object) -> SendResult:
            raise AssertionError("unreachable")

    class BrokenSession(ChannelSession):
        async def execute(
            self,
            statement: object,
            params: Any = None,
        ) -> FakeResult:
            sql = str(statement)
            if (
                "LEFT JOIN notification_channel_state" in sql
                and (params or {}).get("channel_filter") == "sms"
            ):
                raise ConnectionError("channel query failed")
            return await super().execute(statement, params)

    session = BrokenSession(
        {
            "sms": [row(1, "sms")],
            "wecom": [row(2, "wecom")],
        }
    )
    pipeline = DatabaseNotificationPipeline(
        database=ChannelDatabase(session),
        adapters={
            "sms": BrokenAdapter(SendResult(True, "ok", 1)),
            "wecom": SlowAdapter(SendResult(True, "ok", 1)),
        },
    )

    processed = await pipeline.deliver_due(now=NOW)

    assert processed == 1


@pytest.mark.asyncio
async def test_high_priority_alarms_sort_ahead_of_tests_and_reminders() -> None:
    session = ChannelSession({"sms": [row(1, "sms")]})
    pipeline = DatabaseNotificationPipeline(
        database=ChannelDatabase(session),
        adapters={"sms": SlowAdapter(SendResult(True, "ok", 1))},
    )

    await pipeline.deliver_due(now=NOW)

    select_sql = next(
        sql
        for sql, _ in session.calls
        if "LEFT JOIN notification_channel_state" in sql
    )
    priority = select_sql.index("WHEN 'alarm' THEN 0")
    due = select_sql.index("notification.next_attempt_at,\n")
    # Priority is the leading sort key; due time only breaks ties within it.
    assert priority < due


@pytest.mark.asyncio
async def test_shutdown_lets_the_round_in_flight_finish() -> None:
    slow = SlowAdapter(SendResult(True, "ok", 1), delay_s=0.05)
    session = ChannelSession({"sms": [row(1, "sms")]})
    pipeline = DatabaseNotificationPipeline(
        database=ChannelDatabase(session),
        adapters={"sms": slow},
    )
    scheduler = NotificationPipelineScheduler(
        pipeline=pipeline,
        poll_interval_s=0.01,
        shutdown_grace_s=5.0,
        wall_clock=lambda: NOW,
    )

    await scheduler.start()
    await asyncio.sleep(0.01)
    await scheduler.stop()

    # The delivery completed rather than being cancelled halfway, so no row
    # is left in 'sending' for the reclaim to turn into 'unknown'.
    assert len(slow.finished) == len(slow.started)
    assert scheduler.is_running is False


@pytest.mark.asyncio
async def test_shutdown_still_cancels_when_the_grace_expires() -> None:
    stuck = SlowAdapter(SendResult(True, "ok", 1), delay_s=30.0)
    session = ChannelSession({"sms": [row(1, "sms")]})
    pipeline = DatabaseNotificationPipeline(
        database=ChannelDatabase(session),
        adapters={"sms": stuck},
    )
    scheduler = NotificationPipelineScheduler(
        pipeline=pipeline,
        poll_interval_s=0.01,
        shutdown_grace_s=0.05,
        wall_clock=lambda: NOW,
    )

    await scheduler.start()
    await asyncio.sleep(0.01)
    await scheduler.stop()

    assert scheduler.is_running is False
    assert stuck.finished == []


@pytest.mark.asyncio
async def test_round_housekeeping_runs_once_not_once_per_row() -> None:
    session = ChannelSession(
        {"sms": [row(index, "sms") for index in range(1, 4)]}
    )
    pipeline = DatabaseNotificationPipeline(
        database=ChannelDatabase(session),
        adapters={"sms": SlowAdapter(SendResult(True, "ok", 1))},
        channel_concurrency={"sms": 1},
    )

    await pipeline.deliver_due(now=NOW)

    reclaims = [
        sql
        for sql, _ in session.calls
        if "detail = 'sending_reclaimed'" in sql
    ]
    assert len(reclaims) == 1
