from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest

from app.collector.config_sync import (
    ConfigSyncCommandConsumer,
    ConfigSyncRuntime,
    ManualConfigSyncDispatcher,
    SyncJobResult,
)


@dataclass
class FakeService:
    calls: list[tuple[str, int | None]] = field(default_factory=list)

    async def sync(
        self,
        trigger: str,
        *,
        job_id: int | None = None,
    ) -> SyncJobResult:
        self.calls.append((trigger, job_id))
        return SyncJobResult(
            id=job_id or 1,
            trigger=trigger,
            status="success",
        )


@dataclass
class FakeScheduler:
    jobs: list[tuple[Any, str, dict[str, Any]]] = field(
        default_factory=list
    )
    started: bool = False
    stopped: bool = False

    def add_job(
        self,
        function: Any,
        trigger: str,
        **kwargs: Any,
    ) -> None:
        self.jobs.append((function, trigger, kwargs))

    def start(self) -> None:
        self.started = True

    def shutdown(self, *, wait: bool) -> None:
        assert wait is False
        self.stopped = True


@pytest.mark.asyncio
async def test_runtime_registers_single_daily_two_am_job() -> None:
    service = FakeService()
    scheduler = FakeScheduler()
    runtime = ConfigSyncRuntime(
        service=service,
        scheduler=scheduler,
    )

    await runtime.start()

    assert scheduler.started is True
    assert len(scheduler.jobs) == 1
    function, trigger, options = scheduler.jobs[0]
    assert trigger == "cron"
    assert options == {
        "hour": 2,
        "minute": 0,
        "id": "config-sync-daily",
        "replace_existing": True,
        "coalesce": True,
        "max_instances": 1,
    }
    await function()
    assert service.calls == [("schedule", None)]
    assert runtime.is_running is True

    await runtime.stop()
    assert scheduler.stopped is True
    assert runtime.is_running is False


@dataclass
class FakeConsumer:
    events: list[str] = field(default_factory=list)
    is_running: bool = False

    async def start(self) -> None:
        self.events.append("start")
        self.is_running = True

    async def stop(self) -> None:
        self.events.append("stop")
        self.is_running = False


@pytest.mark.asyncio
async def test_runtime_owns_durable_command_consumer() -> None:
    consumer = FakeConsumer()
    scheduler = FakeScheduler()
    runtime = ConfigSyncRuntime(
        service=FakeService(),
        scheduler=scheduler,
        consumer=consumer,
    )

    await runtime.start()
    assert consumer.events == ["start"]
    assert runtime.is_running is True

    consumer.is_running = False
    assert runtime.is_running is False
    consumer.is_running = True
    await runtime.stop()
    assert consumer.events == ["start", "stop"]


@pytest.mark.asyncio
async def test_runtime_owns_freshness_and_daily_reconcile() -> None:
    class FakeReconciler:
        def __init__(self) -> None:
            self.calls: list[str] = []

        async def reconcile(self, trigger: str) -> int:
            self.calls.append(trigger)
            return 0

    monitor = FakeConsumer()
    scheduler = FakeScheduler()
    reconciler = FakeReconciler()
    runtime = ConfigSyncRuntime(
        service=FakeService(),
        scheduler=scheduler,
        reconciler=reconciler,
        freshness_monitor=monitor,
        reconcile_hour=4,
        reconcile_minute=45,
    )

    await runtime.start()

    assert monitor.events == ["start"]
    assert len(scheduler.jobs) == 2
    function, trigger, options = scheduler.jobs[1]
    assert trigger == "cron"
    assert options == {
        "hour": 4,
        "minute": 45,
        "id": "alarm-reconcile-daily",
        "replace_existing": True,
        "coalesce": True,
        "max_instances": 1,
    }
    await function()
    assert reconciler.calls == ["schedule"]

    await runtime.stop()
    assert monitor.events == ["start", "stop"]


@dataclass
class FakeRedis:
    values: dict[str, str] = field(default_factory=dict)
    entries: list[tuple[str, dict[str, str]]] = field(
        default_factory=list
    )
    history: list[tuple[str, dict[str, str]]] = field(
        default_factory=list
    )
    trimmed: list[tuple[str, str, bool]] = field(default_factory=list)

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def set(self, key: str, value: str) -> None:
        self.values[key] = value

    async def setnx(self, key: str, value: str) -> bool:
        if key in self.values:
            return False
        self.values[key] = value
        return True

    async def xadd(
        self,
        stream: str,
        fields: dict[str, str],
        **_kwargs: Any,
    ) -> str:
        self.entries.append((stream, fields))
        return "55-0"

    async def xtrim(
        self,
        stream: str,
        *,
        minid: str,
        approximate: bool,
    ) -> int:
        self.trimmed.append((stream, minid, approximate))
        return 0

    async def xrevrange(
        self,
        stream: str,
        *,
        max: str,
        min: str,
        count: int,
    ) -> list[tuple[str, dict[str, str]]]:
        assert stream == "dcm:collector:jobs"
        assert (max, min, count) == ("+", "-", 1)
        return self.history[-1:]


@pytest.mark.asyncio
async def test_consumer_maps_persistent_commands_and_reuses_manual_job() -> None:
    redis = FakeRedis()
    service = FakeService()
    consumer = ConfigSyncCommandConsumer(
        redis=redis,
        service=service,
    )

    assert await consumer.process_entry(
        "1-0",
        {
            "type": "config_compare",
            "trigger": "startup",
        },
    )
    assert await consumer.process_entry(
        "2-0",
        {
            "type": "config_compare",
            "trigger": "manual",
            "job_id": "91",
        },
    )
    assert not await consumer.process_entry(
        "3-0",
        {"type": "backfill"},
    )

    assert service.calls == [
        ("startup", None),
        ("manual", 91),
    ]
    assert redis.values["dcm:collector:config-sync-cursor"] == "2-0"
    assert redis.trimmed == [
        ("dcm:collector:jobs", "1-0", False),
        ("dcm:collector:jobs", "2-0", False),
    ]


@pytest.mark.asyncio
async def test_self_monitor_does_not_block_later_config_compare() -> None:
    redis = FakeRedis()
    service = FakeService()
    consumer = ConfigSyncCommandConsumer(
        redis=redis,
        service=service,
    )

    assert await consumer.process_entry(
        "1-0",
        {
            "type": "self_monitor",
            "reason": "EMS ingress allowed_sources is empty",
            "level": "1",
        },
    )
    assert await consumer.process_entry(
        "2-0",
        {
            "type": "config_compare",
            "trigger": "schedule",
        },
    )

    assert service.calls == [("schedule", None)]
    assert redis.values["dcm:collector:config-sync-cursor"] == "2-0"


@pytest.mark.asyncio
async def test_self_monitor_command_enters_platform_alarm_pipeline() -> None:
    calls: list[tuple[str, str, int, datetime]] = []

    class FakePublisher:
        async def occur(
            self,
            alarm_type: str,
            *,
            reason: str,
            level: int,
            event_time: datetime,
        ) -> str:
            calls.append((alarm_type, reason, level, event_time))
            return "platform-guid"

    redis = FakeRedis()
    consumer = ConfigSyncCommandConsumer(
        redis=redis,
        service=FakeService(),
        platform_alarm_publisher=FakePublisher(),
    )

    assert await consumer.process_entry(
        "3-0",
        {
            "type": "self_monitor",
            "code": "100",
            "reason": "EMS credential rejected",
            "level": "1",
            "event_time": "2026-07-24T00:00:00+00:00",
        },
    )

    assert calls == [
        (
            "ems_session",
            "EMS credential rejected",
            1,
            datetime(2026, 7, 24, tzinfo=UTC),
        )
    ]
    assert redis.values["dcm:collector:config-sync-cursor"] == "3-0"


@pytest.mark.asyncio
async def test_legacy_self_monitor_without_time_uses_consumer_clock() -> None:
    calls: list[datetime] = []
    now = datetime(2026, 7, 24, 0, 2, tzinfo=UTC)

    class FakePublisher:
        async def occur(
            self,
            _alarm_type: str,
            *,
            reason: str,
            level: int,
            event_time: datetime,
        ) -> str:
            assert reason == "legacy collector fault"
            assert level == 1
            calls.append(event_time)
            return "legacy-guid"

    redis = FakeRedis()
    consumer = ConfigSyncCommandConsumer(
        redis=redis,
        service=FakeService(),
        platform_alarm_publisher=FakePublisher(),
        wall_clock=lambda: now,
    )

    assert await consumer.process_entry(
        "3-1",
        {
            "type": "self_monitor",
            "code": "",
            "reason": "legacy collector fault",
            "level": "1",
        },
    )

    assert calls == [now]
    assert redis.values["dcm:collector:config-sync-cursor"] == "3-1"


@pytest.mark.asyncio
async def test_self_monitor_recovery_closes_platform_alarm() -> None:
    calls: list[tuple[str, datetime, str]] = []

    class FakePublisher:
        async def recover(
            self,
            alarm_type: str,
            *,
            event_time: datetime,
            description: str,
        ) -> str:
            calls.append((alarm_type, event_time, description))
            return "platform-guid"

    redis = FakeRedis()
    consumer = ConfigSyncCommandConsumer(
        redis=redis,
        service=FakeService(),
        platform_alarm_publisher=FakePublisher(),
    )

    assert await consumer.process_entry(
        "4-0",
        {
            "type": "self_monitor_recover",
            "alarm_type": "ems_session",
            "reason": "EMS session restored",
            "event_time": "2026-07-24T00:01:00+00:00",
        },
    )

    assert calls == [
        (
            "ems_session",
            datetime(2026, 7, 24, 0, 1, tzinfo=UTC),
            "EMS session restored",
        )
    ]
    assert redis.values["dcm:collector:config-sync-cursor"] == "4-0"


@pytest.mark.asyncio
async def test_new_consumer_starts_after_historical_stream_tail() -> None:
    redis = FakeRedis(
        history=[
            (
                "44-0",
                {"type": "config_compare", "trigger": "startup"},
            )
        ]
    )
    consumer = ConfigSyncCommandConsumer(
        redis=redis,
        service=FakeService(),
    )

    cursor = await consumer.initial_cursor()

    assert cursor == "44-0"
    assert redis.values["dcm:collector:config-sync-cursor"] == "44-0"


@pytest.mark.asyncio
async def test_terminal_commands_do_not_block_later_stream_entries() -> None:
    class RejectingBackfillService:
        async def run_jobs(
            self,
            job_ids: list[int],
            *,
            point_ids: list[str],
        ) -> None:
            assert job_ids == [7]
            assert point_ids == []
            raise ValueError("requested backfill point is not active")

        async def run_reconnect(
            self,
            *,
            window_start: datetime,
            window_end: datetime,
            request_key: str,
        ) -> None:
            raise AssertionError(
                (window_start, window_end, request_key)
            )

    class OrderedRedis(FakeRedis):
        reads = 0

        async def xread(
            self,
            streams: dict[str, str],
            *,
            count: int,
            block: int,
        ) -> list[tuple[str, list[tuple[str, dict[str, str]]]]]:
            self.reads += 1
            if self.reads == 1:
                assert streams == {"dcm:collector:jobs": "0-0"}
                return [
                    (
                        "dcm:collector:jobs",
                        [
                            (
                                "1-0",
                                {
                                    "type": "backfill",
                                    "job_ids": "[7]",
                                    "point_ids": "[]",
                                },
                            ),
                            (
                                "2-0",
                                {"type": "removed_command"},
                            ),
                            (
                                "3-0",
                                {
                                    "type": "config_compare",
                                    "trigger": "reconnect",
                                },
                            ),
                        ],
                    )
                ]
            assert streams == {"dcm:collector:jobs": "3-0"}
            raise asyncio.CancelledError

    async def no_wait(_delay: float) -> None:
        return None

    redis = OrderedRedis(
        values={"dcm:collector:config-sync-cursor": "0-0"}
    )
    service = FakeService()
    consumer = ConfigSyncCommandConsumer(
        redis=redis,
        service=service,
        backfill_service=RejectingBackfillService(),
        sleep=no_wait,
    )

    with pytest.raises(asyncio.CancelledError):
        await consumer.run()

    assert service.calls == [("schedule", None)]
    assert redis.values["dcm:collector:config-sync-cursor"] == "3-0"
    assert redis.entries == [
        (
            "dcm:collector:jobs-dead-letter",
            {"source_id": "1-0", "error_type": "ValueError"},
        ),
        (
            "dcm:collector:jobs-dead-letter",
            {
                "source_id": "2-0",
                "error_type": "unsupported_command",
            },
        ),
    ]
    assert redis.trimmed == [
        ("dcm:collector:jobs", "1-0", False),
        ("dcm:collector:jobs", "2-0", False),
        ("dcm:collector:jobs", "3-0", False),
    ]


@pytest.mark.asyncio
async def test_backfill_is_executed_before_later_compare_on_same_cursor() -> None:
    events: list[str] = []

    class FakeBackfillService:
        async def run_jobs(
            self,
            job_ids: list[int],
            *,
            point_ids: list[str],
        ) -> None:
            assert job_ids == [10, 11]
            assert point_ids == ["point-1"]
            events.append("backfill")

        async def run_reconnect(
            self,
            *,
            window_start: datetime,
            window_end: datetime,
            request_key: str,
        ) -> None:
            raise AssertionError(
                (window_start, window_end, request_key)
            )

    class OrderedService(FakeService):
        async def sync(
            self,
            trigger: str,
            *,
            job_id: int | None = None,
        ) -> SyncJobResult:
            events.append("compare")
            return await super().sync(trigger, job_id=job_id)

    redis = FakeRedis()
    service = OrderedService()
    consumer = ConfigSyncCommandConsumer(
        redis=redis,
        service=service,
        backfill_service=FakeBackfillService(),
    )

    assert await consumer.process_entry(
        "1-0",
        {
            "type": "backfill",
            "job_ids": "[10,11]",
            "point_ids": '["point-1"]',
        },
    )
    assert await consumer.process_entry(
        "2-0",
        {
            "type": "config_compare",
            "trigger": "reconnect",
        },
    )

    assert events == ["backfill", "compare"]
    assert redis.values["dcm:collector:config-sync-cursor"] == "2-0"


@pytest.mark.asyncio
async def test_reconnect_command_creates_and_runs_backfill_plan() -> None:
    calls: list[tuple[datetime, datetime]] = []

    class FakeBackfillService:
        async def run_jobs(
            self,
            job_ids: list[int],
            *,
            point_ids: list[str],
        ) -> None:
            raise AssertionError((job_ids, point_ids))

        async def run_reconnect(
            self,
            *,
            window_start: datetime,
            window_end: datetime,
            request_key: str,
        ) -> None:
            assert request_key == "collector-stream:9-0"
            calls.append((window_start, window_end))

    redis = FakeRedis()
    consumer = ConfigSyncCommandConsumer(
        redis=redis,
        service=FakeService(),
        backfill_service=FakeBackfillService(),
    )

    assert await consumer.process_entry(
        "9-0",
        {
            "type": "backfill",
            "trigger": "reconnect",
            "window_start": "2026-07-20T00:00:00+00:00",
            "window_end": "2026-07-20T01:00:00+00:00",
        },
    )

    assert calls == [
        (
            datetime(2026, 7, 20, tzinfo=UTC),
            datetime(2026, 7, 20, 1, tzinfo=UTC),
        )
    ]
    assert redis.values["dcm:collector:config-sync-cursor"] == "9-0"


@pytest.mark.asyncio
async def test_failed_command_retries_from_persisted_cursor() -> None:
    class FailingService(FakeService):
        async def sync(
            self,
            trigger: str,
            *,
            job_id: int | None = None,
        ) -> SyncJobResult:
            raise RuntimeError("database unavailable")

    class RetryRedis(FakeRedis):
        cursors: list[str]

        def __init__(self) -> None:
            super().__init__(
                values={
                    "dcm:collector:config-sync-cursor": "0-0"
                }
            )
            self.cursors = []

        async def xread(
            self,
            streams: dict[str, str],
            *,
            count: int,
            block: int,
        ) -> list[tuple[str, list[tuple[str, dict[str, str]]]]]:
            assert (count, block) == (25, 1_000)
            cursor = streams["dcm:collector:jobs"]
            self.cursors.append(cursor)
            if len(self.cursors) == 1:
                return [
                    (
                        "dcm:collector:jobs",
                        [
                            (
                                "1-0",
                                {
                                    "type": "config_compare",
                                    "trigger": "schedule",
                                },
                            )
                        ],
                    )
                ]
            raise asyncio.CancelledError

    async def no_wait(_delay: float) -> None:
        return None

    redis = RetryRedis()
    consumer = ConfigSyncCommandConsumer(
        redis=redis,
        service=FailingService(),
        sleep=no_wait,
    )

    with pytest.raises(asyncio.CancelledError):
        await consumer.run()

    assert redis.cursors == ["0-0", "0-0"]
    assert redis.values["dcm:collector:config-sync-cursor"] == "0-0"


@pytest.mark.asyncio
async def test_consumer_dependency_failures_back_off_to_sixty_seconds() -> None:
    class FailingRedis(FakeRedis):
        attempts = 0

        async def xread(
            self,
            streams: dict[str, str],
            *,
            count: int,
            block: int,
        ) -> list[object]:
            self.attempts += 1
            if self.attempts == 5:
                raise asyncio.CancelledError
            raise RuntimeError("redis unavailable")

    delays: list[float] = []

    async def record_delay(delay: float) -> None:
        delays.append(delay)

    consumer = ConfigSyncCommandConsumer(
        redis=FailingRedis(
            values={"dcm:collector:config-sync-cursor": "0-0"}
        ),
        service=FakeService(),
        sleep=record_delay,
    )

    with pytest.raises(asyncio.CancelledError):
        await consumer.run()

    assert delays == [1, 2, 4, 8]


@dataclass
class FakeRepository:
    finished: list[tuple[int, str, str | None]] = field(
        default_factory=list
    )
    audit_identities: list[tuple[str | None, str | None]] = field(
        default_factory=list
    )

    async def create_job(
        self,
        trigger: str,
        *,
        username: str | None = None,
        client_ip: str | None = None,
    ) -> int:
        assert trigger == "manual"
        self.audit_identities.append((username, client_ip))
        return 81

    async def finish_job(
        self,
        job_id: int,
        *,
        status: str,
        stats: object,
        error: str | None,
    ) -> None:
        assert stats is None
        self.finished.append((job_id, status, error))


@pytest.mark.asyncio
async def test_manual_dispatcher_creates_running_job_then_enqueues() -> None:
    redis = FakeRedis()
    repository = FakeRepository()
    dispatcher = ManualConfigSyncDispatcher(
        repository=repository,
        redis=redis,
    )

    result = await dispatcher.dispatch(
        username="admin",
        client_ip="192.0.2.40",
    )

    assert result == SyncJobResult(
        id=81,
        trigger="manual",
        status="running",
    )
    assert redis.entries == [
        (
            "dcm:collector:jobs",
            {
                "type": "config_compare",
                "trigger": "manual",
                "job_id": "81",
            },
        )
    ]
    assert repository.finished == []
    assert repository.audit_identities == [
        ("admin", "192.0.2.40")
    ]


@pytest.mark.asyncio
async def test_manual_dispatcher_seeds_cursor_before_collector_start() -> None:
    redis = FakeRedis(
        history=[("44-0", {"type": "self_monitor"})]
    )
    dispatcher = ManualConfigSyncDispatcher(
        repository=FakeRepository(),
        redis=redis,
    )

    await dispatcher.dispatch(
        username="admin",
        client_ip="192.0.2.40",
    )

    assert redis.values["dcm:collector:config-sync-cursor"] == "44-0"
    assert redis.entries[-1][1]["job_id"] == "81"


@pytest.mark.asyncio
async def test_manual_dispatch_failure_closes_job_without_leaking_error() -> None:
    class FailingRedis(FakeRedis):
        async def xadd(
            self,
            stream: str,
            fields: dict[str, str],
        ) -> str:
            raise RuntimeError("sensitive redis details")

    repository = FakeRepository()
    emitted: list[tuple[int | None, str, int]] = []

    async def emit(code: int | None, reason: str, level: int) -> None:
        emitted.append((code, reason, level))

    dispatcher = ManualConfigSyncDispatcher(
        repository=repository,
        redis=FailingRedis(),
        self_monitor=emit,
    )

    with pytest.raises(
        RuntimeError,
        match="configuration sync dispatch failed",
    ):
        await dispatcher.dispatch(
            username="admin",
            client_ip="192.0.2.40",
        )

    assert repository.finished == [
        (
            81,
            "failed",
            "RuntimeError: configuration sync dispatch failed",
        )
    ]
    assert emitted == [
        (
            None,
            "RuntimeError: configuration sync dispatch failed",
            1,
        )
    ]


@pytest.mark.asyncio
async def test_manual_cursor_failure_is_safe_and_self_monitored() -> None:
    class CursorFailureRedis(FakeRedis):
        async def get(self, key: str) -> str | None:
            raise OSError("sensitive redis details")

    emitted: list[tuple[int | None, str, int]] = []

    async def emit(code: int | None, reason: str, level: int) -> None:
        emitted.append((code, reason, level))

    dispatcher = ManualConfigSyncDispatcher(
        repository=FakeRepository(),
        redis=CursorFailureRedis(),
        self_monitor=emit,
    )

    with pytest.raises(
        RuntimeError,
        match="configuration sync dispatch failed",
    ):
        await dispatcher.dispatch(
            username="admin",
            client_ip="192.0.2.40",
        )

    assert emitted == [
        (
            None,
            "OSError: configuration sync dispatch failed",
            1,
        )
    ]


@pytest.mark.asyncio
async def test_manual_job_create_failure_is_safe_and_self_monitored() -> None:
    class CreateFailureRepository(FakeRepository):
        async def create_job(
            self,
            trigger: str,
            *,
            username: str | None = None,
            client_ip: str | None = None,
        ) -> int:
            raise OSError("sensitive database details")

    emitted: list[tuple[int | None, str, int]] = []

    async def emit(code: int | None, reason: str, level: int) -> None:
        emitted.append((code, reason, level))

    dispatcher = ManualConfigSyncDispatcher(
        repository=CreateFailureRepository(),
        redis=FakeRedis(),
        self_monitor=emit,
    )

    with pytest.raises(
        RuntimeError,
        match="configuration sync dispatch failed",
    ) as captured:
        await dispatcher.dispatch(
            username="admin",
            client_ip="192.0.2.40",
        )

    assert "sensitive" not in str(captured.value)
    assert emitted == [
        (
            None,
            "OSError: configuration sync dispatch failed",
            1,
        )
    ]


@pytest.mark.asyncio
async def test_cancelled_manual_job_create_closes_committed_job() -> None:
    entered = asyncio.Event()
    release = asyncio.Event()

    class BlockingRepository(FakeRepository):
        async def create_job(
            self,
            trigger: str,
            *,
            username: str | None = None,
            client_ip: str | None = None,
        ) -> int:
            entered.set()
            await release.wait()
            return 81

    repository = BlockingRepository()
    redis = FakeRedis()
    dispatcher = ManualConfigSyncDispatcher(
        repository=repository,
        redis=redis,
    )
    task = asyncio.create_task(
        dispatcher.dispatch(
            username="admin",
            client_ip="192.0.2.40",
        )
    )
    await asyncio.wait_for(entered.wait(), timeout=1)

    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert redis.entries == []
    assert repository.finished == [
        (
            81,
            "failed",
            "CancelledError: configuration sync dispatch cancelled",
        )
    ]


@pytest.mark.asyncio
async def test_cancelled_manual_dispatch_finishes_inflight_enqueue() -> None:
    entered = asyncio.Event()
    release = asyncio.Event()

    class BlockingRedis(FakeRedis):
        async def xadd(
            self,
            stream: str,
            fields: dict[str, str],
        ) -> str:
            entered.set()
            await release.wait()
            return "82-0"

    repository = FakeRepository()
    dispatcher = ManualConfigSyncDispatcher(
        repository=repository,
        redis=BlockingRedis(),
    )
    task = asyncio.create_task(
        dispatcher.dispatch(
            username="admin",
            client_ip="192.0.2.40",
        )
    )
    await asyncio.wait_for(entered.wait(), timeout=1)

    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert repository.finished == []
