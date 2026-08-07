from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from app.schemas.ems_alarm import AlarmMessage
from app.worker.notification_pipeline import (
    DatabaseNotificationPipeline,
    FailureTransition,
    NotificationPipelineScheduler,
    failure_transition,
)
from app.worker.notifications import Receiver, SendResult


NOW = datetime(2026, 7, 26, 6, 0, tzinfo=UTC)
REPOSITORY_ROOT = Path(__file__).resolve().parents[3]


def occurrence_message(
    *,
    guid: str = "alarm-1",
    ingest_source: str = "realtime",
    resource_kind: str = "point",
) -> AlarmMessage:
    return AlarmMessage(
        guid=guid,
        resource_id="point-1",
        msg_type=0,
        lifecycle_time=NOW,
        event_type=2,
        level=1,
        content="输出电压过高 https://must-not-leak.example",
        snapshot="238.6",
        event_location="A区 UPS机房",
        event_source="EMS",
        masked=False,
        description=None,
        actor=None,
        raw_payload={},
        ingest_source=ingest_source,
        resource_kind=resource_kind,
    )


def recovery_message(*, guid: str = "alarm-1") -> AlarmMessage:
    return AlarmMessage(
        guid=guid,
        resource_id="point-1",
        msg_type=1,
        lifecycle_time=NOW + timedelta(minutes=2),
        event_type=None,
        level=None,
        content=None,
        snapshot=None,
        event_location=None,
        event_source=None,
        masked=False,
        description="指标恢复",
        actor="EMS",
        raw_payload={},
    )


def alarm_row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "guid": "alarm-1",
        "resource_id": "point-1",
        "resource_kind": "point",
        "occurred": True,
        "level": 1,
        "event_type": 2,
        "content": "输出电压过高 https://must-not-leak.example",
        "snapshot": "238.6",
        "event_time": NOW,
        "event_location": "A区 UPS机房",
        "event_source": "EMS",
        "masked": False,
        "silenced": False,
        "storm_merged": False,
        "dedup_parent_guid": None,
        "recovered": False,
        "recover_time": None,
        "acked": False,
        "manual_closed": False,
        "remind_count": 0,
        "last_remind_at": None,
    }
    row.update(overrides)
    return row


def member_row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "member_id": 7,
        "name": "值班员",
        "phone": "13800000001",
        "email": "ops@example.com",
        "wecom": "ops-user",
        "voice": True,
        "sms": True,
        "wecom_enabled": True,
        "email_enabled": True,
    }
    row.update(overrides)
    return row


class FakeResult:
    def __init__(
        self,
        *,
        rows: list[Mapping[str, Any]] | None = None,
        scalar: Any = None,
        rowcount: int = 0,
    ) -> None:
        self.rows = list(rows or [])
        self.scalar = scalar
        self.rowcount = rowcount

    def mappings(self) -> FakeResult:
        return self

    def all(self) -> list[Mapping[str, Any]]:
        return self.rows

    def one_or_none(self) -> Mapping[str, Any] | None:
        if not self.rows:
            return None
        assert len(self.rows) == 1
        return self.rows[0]

    def scalar_one_or_none(self) -> Any:
        return self.scalar


@dataclass
class RoutingSession:
    members: list[Mapping[str, Any]] = field(
        default_factory=lambda: [member_row()]
    )
    settings: dict[str, Mapping[str, Any]] = field(
        default_factory=dict
    )
    alarms: list[Mapping[str, Any]] = field(default_factory=list)
    summaries: list[Mapping[str, Any]] = field(default_factory=list)
    calls: list[tuple[str, Any]] = field(default_factory=list)
    committed: bool = False

    async def execute(
        self,
        statement: object,
        params: Any = None,
    ) -> FakeResult:
        sql = str(statement)
        self.calls.append((sql, params))
        if "FROM notify_matrix" in sql:
            return FakeResult(rows=self.members)
        if "FROM app_settings" in sql:
            keys = [params["key"]]
            return FakeResult(
                rows=[
                    {"key": key, "value": self.settings[key]}
                    for key in keys
                    if key in self.settings
                ]
            )
        if "FROM alarms AS a" in sql:
            return FakeResult(rows=self.alarms)
        if "FROM storm_summary_outbox" in sql:
            return FakeResult(rows=self.summaries)
        if "INSERT INTO notifications" in sql:
            return FakeResult(
                rowcount=len(params) if isinstance(params, list) else 1
            )
        return FakeResult()

    async def commit(self) -> None:
        self.committed = True


class RoutingDatabase:
    def __init__(self, session: RoutingSession) -> None:
        self.session_instance = session

    @asynccontextmanager
    async def session(self) -> AsyncIterator[RoutingSession]:
        yield self.session_instance


@pytest.mark.asyncio
async def test_occurrence_routes_four_per_receiver_in_same_session() -> None:
    session = RoutingSession()
    pipeline = DatabaseNotificationPipeline(
        database=None,
        adapters={},
    )

    count = await pipeline.route_lifecycle(
        session,
        occurrence_message(),
        alarm_row(),
    )

    assert count == 4
    assert len(session.calls) == 2
    query_sql, query_params = session.calls[0]
    assert "FROM notify_matrix" in query_sql
    assert query_params == {"level": 1}
    insert_sql, inserted = session.calls[1]
    assert "ON CONFLICT (dedupe_key) DO NOTHING" in insert_sql
    assert {item["channel"] for item in inserted} == {
        "voice",
        "sms",
        "wecom",
        "email",
    }
    assert all(item["kind"] == "alarm" for item in inserted)
    assert all(item["alarm_guid"] == "alarm-1" for item in inserted)
    assert all("http://" not in item["text"] for item in inserted)
    assert all("https://" not in item["text"] for item in inserted)
    assert all("1级" in item["text"] for item in inserted)
    assert len({item["dedupe_key"] for item in inserted}) == 4
    assert session.committed is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "overrides",
    [
        {"masked": True},
        {"silenced": True},
        {"storm_merged": True},
        {"dedup_parent_guid": "parent-1"},
        {"occurred": False},
    ],
)
async def test_suppressed_occurrence_never_reads_matrix_or_routes(
    overrides: dict[str, Any],
) -> None:
    session = RoutingSession()
    pipeline = DatabaseNotificationPipeline(
        database=None,
        adapters={},
    )

    count = await pipeline.route_lifecycle(
        session,
        occurrence_message(),
        alarm_row(**overrides),
    )

    assert count == 0
    assert session.calls == []


@pytest.mark.asyncio
async def test_occurrence_after_recovery_routes_recover_notice() -> None:
    """recover-before-occur: completing occurrence on recovered row emits recover."""
    session = RoutingSession(
        settings={
            "recover_notice": {
                "enabled": True,
                "levels": [1, 2, 3],
                "channels": ["wecom"],
            }
        }
    )
    pipeline = DatabaseNotificationPipeline(
        database=None,
        adapters={},
    )
    row = alarm_row(
        recovered=True,
        recover_time=NOW + timedelta(minutes=1),
    )

    count = await pipeline.route_lifecycle(
        session,
        occurrence_message(),
        row,
    )

    assert count == 1
    inserted = session.calls[-1][1]
    assert len(inserted) == 1
    assert inserted[0]["kind"] == "recover"
    assert inserted[0]["channel"] == "wecom"
    assert "已恢复" in inserted[0]["text"]


@pytest.mark.asyncio
async def test_platform_occurrence_uses_self_monitor_kind() -> None:
    session = RoutingSession()
    pipeline = DatabaseNotificationPipeline(
        database=None,
        adapters={},
    )
    row = alarm_row(
        guid="platform-1",
        resource_id="platform:ems_session",
        resource_kind="platform",
        event_source="collector",
    )

    count = await pipeline.route_lifecycle(
        session,
        occurrence_message(
            guid="platform-1",
            ingest_source="platform",
            resource_kind="platform",
        ),
        row,
    )

    assert count == 4
    inserted = session.calls[-1][1]
    assert {item["kind"] for item in inserted} == {"selfmon"}


@pytest.mark.asyncio
async def test_recovery_cancels_reminders_then_routes_configured_wecom() -> None:
    session = RoutingSession(
        settings={
            "recover_notice": {
                "enabled": True,
                "levels": [1, 2, 3],
                "channels": ["wecom"],
            }
        }
    )
    pipeline = DatabaseNotificationPipeline(
        database=None,
        adapters={},
    )
    row = alarm_row(
        recovered=True,
        recover_time=NOW + timedelta(minutes=2),
    )

    count = await pipeline.route_lifecycle(
        session,
        recovery_message(),
        row,
    )

    assert count == 1
    assert "UPDATE notifications" in session.calls[0][0]
    assert "kind = 'remind'" in session.calls[0][0]
    assert "status = 'cancelled'" in session.calls[0][0]
    inserted = session.calls[-1][1]
    assert len(inserted) == 1
    assert inserted[0]["kind"] == "recover"
    assert inserted[0]["channel"] == "wecom"
    assert "已恢复" in inserted[0]["text"]


@pytest.mark.asyncio
async def test_recovery_for_suppressed_alarm_only_cancels_reminders() -> None:
    session = RoutingSession()
    pipeline = DatabaseNotificationPipeline(
        database=None,
        adapters={},
    )

    count = await pipeline.route_lifecycle(
        session,
        recovery_message(),
        alarm_row(recovered=True, silenced=True),
    )

    assert count == 0
    assert len(session.calls) == 1
    assert "status = 'cancelled'" in session.calls[0][0]


@pytest.mark.asyncio
async def test_due_reminder_routes_matrix_and_advances_alarm_once() -> None:
    session = RoutingSession(
        settings={"remind": {"levels": [1, 2], "interval_min": 30}},
        alarms=[alarm_row()],
    )
    pipeline = DatabaseNotificationPipeline(
        database=RoutingDatabase(session),
        adapters={},
    )

    count = await pipeline.route_due_reminders(NOW)

    assert count == 4
    assert session.committed is True
    alarm_select = next(
        call for call in session.calls if "FROM alarms AS a" in call[0]
    )
    assert "FOR UPDATE SKIP LOCKED" in alarm_select[0]
    assert alarm_select[1]["due_before"] == NOW - timedelta(minutes=30)
    update = next(
        call for call in session.calls if "UPDATE alarms" in call[0]
    )
    assert update[1]["remind_count"] == 1
    inserted = next(
        params
        for sql, params in session.calls
        if "INSERT INTO notifications" in sql
    )
    assert {item["kind"] for item in inserted} == {"remind"}
    assert all(":remind:1:" in item["dedupe_key"] for item in inserted)


@pytest.mark.asyncio
async def test_storm_summary_routes_by_highest_severity_and_marks_routed() -> None:
    summary = {
        "id": 9,
        "window_start": NOW - timedelta(minutes=5),
        "window_end": NOW,
        "first_event_at": NOW - timedelta(minutes=4),
        "last_event_at": NOW - timedelta(minutes=1),
        "alarm_count": 18,
        "level_counts": {"1": 2, "2": 16},
        "device_counts": {"device-1": 18},
    }
    session = RoutingSession(summaries=[summary])
    pipeline = DatabaseNotificationPipeline(
        database=RoutingDatabase(session),
        adapters={},
    )

    count = await pipeline.route_due_storm_summaries(NOW)

    assert count == 4
    matrix = next(
        call for call in session.calls if "FROM notify_matrix" in call[0]
    )
    assert matrix[1] == {"level": 1}
    inserted = next(
        params
        for sql, params in session.calls
        if "INSERT INTO notifications" in sql
    )
    assert all(item["alarm_guid"] is None for item in inserted)
    assert all(item["kind"] == "storm_summary" for item in inserted)
    assert all("18" in item["text"] for item in inserted)
    routed = next(
        call
        for call in session.calls
        if "UPDATE storm_summary_outbox" in call[0]
    )
    assert routed[1] == {"summary_id": 9, "routed_at": NOW}
    assert session.committed is True


@pytest.mark.parametrize(
    ("attempt", "status", "delay"),
    [
        (1, "retrying", timedelta(minutes=1)),
        (2, "retrying", timedelta(minutes=5)),
        (3, "retrying", timedelta(minutes=15)),
        (4, "failed", None),
    ],
)
def test_failure_transition_is_initial_plus_three_retries(
    attempt: int,
    status: str,
    delay: timedelta | None,
) -> None:
    assert failure_transition(attempt, NOW) == FailureTransition(
        status=status,
        next_attempt_at=None if delay is None else NOW + delay,
    )


@dataclass
class FakeAdapter:
    result: SendResult
    calls: list[tuple[str, list[Receiver], str]] = field(
        default_factory=list
    )
    delivery_ids: list[str] = field(default_factory=list)
    idempotent: bool = False

    async def send(
        self,
        kind: str,
        receivers: list[Receiver],
        text: str,
        delivery_id: str = "",
    ) -> SendResult:
        self.calls.append((kind, receivers, text))
        self.delivery_ids.append(delivery_id)
        return self.result


@dataclass
class DeliverySession:
    deliveries: list[Mapping[str, Any]]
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
            rows = self.deliveries[:1]
            self.deliveries = self.deliveries[1:]
            return FakeResult(rows=rows)
        if "status = 'sending'" in sql and "SELECT id" in sql:
            return FakeResult(rows=[{"id": params.get("notification_id", 1)}])
        return FakeResult(rowcount=1)

    async def commit(self) -> None:
        self.commits += 1


class DeliveryDatabase:
    def __init__(self, session: DeliverySession) -> None:
        self.session_instance = session

    @asynccontextmanager
    async def session(self) -> AsyncIterator[DeliverySession]:
        yield self.session_instance


@dataclass
class FakeReporter:
    events: list[tuple[str, str, datetime]] = field(
        default_factory=list
    )

    async def opened(self, channel: str, now: datetime) -> None:
        self.events.append(("opened", channel, now))

    async def recovered(self, channel: str, now: datetime) -> None:
        self.events.append(("recovered", channel, now))


DELIVERY_ID = "3b2a1c0d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"


def delivery_row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": 11,
        "delivery_id": DELIVERY_ID,
        "kind": "alarm",
        "channel": "sms",
        "receiver": "13800000001",
        "text": "一级告警",
        "attempt": 0,
        "consecutive_failures": 0,
        "circuit_open_until": None,
    }
    row.update(overrides)
    return row


@pytest.mark.asyncio
async def test_delivery_success_marks_sent_and_resets_channel_state() -> None:
    adapter = FakeAdapter(SendResult(True, "fake", 7))
    session = DeliverySession([delivery_row()])
    pipeline = DatabaseNotificationPipeline(
        database=DeliveryDatabase(session),
        adapters={"sms": adapter},
    )

    processed = await pipeline.deliver_due(NOW, limit=10)

    assert processed == 1
    assert len(adapter.calls) == 1
    assert adapter.calls[0][0] == "alarm"
    assert adapter.calls[0][1][0].phone == "13800000001"
    update = next(
        params
        for sql, params in session.calls
        if "SET status = 'sent'" in sql
    )
    assert update == {
        "notification_id": 11,
        "attempt": 1,
        "sent_at": NOW,
        "detail": "fake",
        "cost_ms": 7,
    }
    state = next(
        params
        for sql, params in session.calls
        if "INSERT INTO notification_channel_state" in sql
    )
    assert state["channel"] == "sms"
    assert state["consecutive_failures"] == 0
    assert state["circuit_open_until"] is None
    # claim commit + terminal commit (+ empty follow-up exit)
    assert session.commits >= 2


@pytest.mark.asyncio
async def test_explicit_test_delivery_targets_only_requested_notification() -> None:
    adapter = FakeAdapter(SendResult(True, "fake", 1))
    session = DeliverySession(
        [delivery_row(id=19, kind="test", channel="wecom", receiver="ops")]
    )
    pipeline = DatabaseNotificationPipeline(
        database=DeliveryDatabase(session),
        adapters={"wecom": adapter},
    )

    delivered = await pipeline.deliver_one(19, now=NOW)

    assert delivered is True
    select_sql, select_params = next(
        (sql, params)
        for sql, params in session.calls
        if "LEFT JOIN notification_channel_state" in sql
    )
    assert "notification.id = :notification_id" in select_sql
    assert "next_attempt_at <= :now" not in select_sql
    assert select_params == {"notification_id": 19}
    assert adapter.calls[0][0] == "test"
    assert adapter.calls[0][1][0].wecom_account == "ops"


@pytest.mark.asyncio
async def test_tenth_consecutive_failure_opens_persistent_circuit() -> None:
    adapter = FakeAdapter(
        SendResult(False, "network_error", 9)
    )
    reporter = FakeReporter()
    session = DeliverySession(
        [delivery_row(consecutive_failures=9)]
    )
    pipeline = DatabaseNotificationPipeline(
        database=DeliveryDatabase(session),
        adapters={"sms": adapter},
        reporter=reporter,
    )

    processed = await pipeline.deliver_due(NOW, limit=1)

    assert processed == 1
    update = next(
        params
        for sql, params in session.calls
        if "SET status = :status" in sql
    )
    assert update["status"] == "retrying"
    assert update["attempt"] == 1
    assert update["next_attempt_at"] == NOW + timedelta(minutes=1)
    assert update["error"] == "network_error"
    state = next(
        params
        for sql, params in session.calls
        if "INSERT INTO notification_channel_state" in sql
    )
    assert state["consecutive_failures"] == 10
    assert state["circuit_open_until"] == NOW + timedelta(minutes=5)
    assert reporter.events == [("opened", "sms", NOW)]


@pytest.mark.asyncio
async def test_open_circuit_defers_without_calling_or_counting_attempt() -> None:
    adapter = FakeAdapter(SendResult(True, "fake", 1))
    session = DeliverySession(
        [
            delivery_row(
                consecutive_failures=10,
                circuit_open_until=NOW + timedelta(minutes=4),
            )
        ]
    )
    pipeline = DatabaseNotificationPipeline(
        database=DeliveryDatabase(session),
        adapters={"sms": adapter},
    )

    assert await pipeline.deliver_due(NOW, limit=1) == 1

    assert adapter.calls == []
    deferred = next(
        params
        for sql, params in session.calls
        if "detail = 'circuit_open'" in sql
    )
    assert deferred["next_attempt_at"] == NOW + timedelta(minutes=4)


@pytest.mark.asyncio
async def test_half_open_success_recovers_circuit_and_self_monitor() -> None:
    adapter = FakeAdapter(SendResult(True, "fake", 1))
    reporter = FakeReporter()
    session = DeliverySession(
        [
            delivery_row(
                consecutive_failures=10,
                circuit_open_until=NOW - timedelta(seconds=1),
            )
        ]
    )
    pipeline = DatabaseNotificationPipeline(
        database=DeliveryDatabase(session),
        adapters={"sms": adapter},
        reporter=reporter,
    )

    assert await pipeline.deliver_due(NOW, limit=1) == 1

    assert reporter.events == [("recovered", "sms", NOW)]


@pytest.mark.asyncio
async def test_fourth_total_failure_is_terminal_after_three_retries() -> None:
    adapter = FakeAdapter(
        SendResult(False, "http_error", 5)
    )
    session = DeliverySession([delivery_row(attempt=3)])
    pipeline = DatabaseNotificationPipeline(
        database=DeliveryDatabase(session),
        adapters={"sms": adapter},
    )

    assert await pipeline.deliver_due(NOW, limit=1) == 1

    update = next(
        params
        for sql, params in session.calls
        if "SET status = :status" in sql
    )
    assert update["status"] == "failed"
    assert update["attempt"] == 4
    assert update["next_attempt_at"] is None


@pytest.mark.asyncio
async def test_delivery_revalidates_and_cancels_inactive_reminders() -> None:
    session = DeliverySession([])
    pipeline = DatabaseNotificationPipeline(
        database=DeliveryDatabase(session),
        adapters={},
    )

    assert await pipeline.deliver_due(NOW, limit=1) == 0

    cancel_sql, cancel_params = next(
        (sql, params)
        for sql, params in session.calls
        if "notification.kind = 'remind'" in sql
    )
    assert "status = 'cancelled'" in cancel_sql
    for state in (
        "NOT alarm.recovered",
        "NOT alarm.acked",
        "NOT alarm.manual_closed",
        "NOT alarm.silenced",
        "NOT alarm.storm_merged",
    ):
        assert state in cancel_sql
    assert cancel_params == {"now": NOW}


@dataclass
class FakePipeline:
    calls: list[tuple[str, datetime]] = field(default_factory=list)

    async def route_due_storm_summaries(self, now: datetime) -> int:
        self.calls.append(("storm", now))
        return 1

    async def route_due_reminders(self, now: datetime) -> int:
        self.calls.append(("remind", now))
        return 2

    async def deliver_due(self, now: datetime, *, limit: int) -> int:
        self.calls.append((f"deliver:{limit}", now))
        return 3


@pytest.mark.asyncio
async def test_scheduler_runs_storm_reminder_then_delivery() -> None:
    pipeline = FakePipeline()
    scheduler = NotificationPipelineScheduler(
        pipeline=pipeline,
        wall_clock=lambda: NOW,
        delivery_batch_size=100,
    )

    assert await scheduler.run_once() == (1, 2, 3)
    assert pipeline.calls == [
        ("storm", NOW),
        ("remind", NOW),
        ("deliver:100", NOW),
    ]


@pytest.mark.asyncio
async def test_scheduler_isolates_stage_failures_and_still_delivers(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class PartiallyFailingPipeline(FakePipeline):
        async def route_due_storm_summaries(
            self,
            now: datetime,
        ) -> int:
            self.calls.append(("storm", now))
            raise RuntimeError("poisoned storm summary")

        async def route_due_reminders(self, now: datetime) -> int:
            self.calls.append(("remind", now))
            raise RuntimeError("invalid reminder setting")

    pipeline = PartiallyFailingPipeline()
    scheduler = NotificationPipelineScheduler(
        pipeline=pipeline,
        wall_clock=lambda: NOW,
        delivery_batch_size=100,
    )

    assert await scheduler.run_once() == (0, 0, 3)
    assert pipeline.calls == [
        ("storm", NOW),
        ("remind", NOW),
        ("deliver:100", NOW),
    ]
    assert "notification pipeline stage failed: storm" in caplog.text
    assert "notification pipeline stage failed: remind" in caplog.text
    assert "poisoned storm summary" not in caplog.text
    assert "invalid reminder setting" not in caplog.text


def test_schema_and_migration_persist_retry_and_circuit_state() -> None:
    schema = (REPOSITORY_ROOT / "schema.sql").read_text(
        encoding="utf-8"
    )
    migration = (
        REPOSITORY_ROOT
        / "deploy/migrations/008_notification_pipeline.sql"
    ).read_text(encoding="utf-8")

    for sql in (schema, migration):
        assert "dedupe_key" in sql
        assert "text" in sql
        assert "notification_channel_state" in sql
        assert "circuit_open_until" in sql
        assert "cancelled" in sql
        assert "ux_notifications_dedupe" in sql
    for constraint in (
        "ck_notifications_kind",
        "ck_notifications_channel",
        "ck_notifications_status",
        "ck_notifications_attempt",
        "ck_notifications_text",
    ):
        assert f"CONSTRAINT {constraint}" in schema
        assert f"conname = '{constraint}'" in migration
