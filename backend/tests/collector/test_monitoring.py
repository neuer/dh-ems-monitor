from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.collector.backfill import (
    BackfillJob,
    BackfillJobSpec,
    BackfillService,
)
from app.collector.client import EmsNorthboundClient
from app.collector.config_sync import (
    ConfigSyncCommandConsumer,
    SyncJobResult,
)
from app.collector.hooks import RedisSessionHooks
from app.collector.monitoring import (
    ActiveAlarmRef,
    AlarmReconciler,
    DataFreshnessMonitor,
    PlatformAlarmPublisher,
)
from app.collector.session import (
    EmsConnectionConfig,
    EmsSessionManager,
    HeartbeatAction,
    SessionState,
)
from app.schemas.ems_alarm import parse_alarm_payload
from mock_ems.application import ServerConfig, create_app as create_mock_app
from mock_ems.push import ACK
from mock_ems.topology import Device, EventRule, Point, Topology


def utc(day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(2026, 7, day, hour, minute, tzinfo=UTC)


def ems_config() -> EmsConnectionConfig:
    return EmsConnectionConfig(
        base_url="http://mock-ems:9000",
        username="admin",
        password=SecretStr("mockpass"),
        version="20170714124155",
        recv_host="collector",
        recv_port=8800,
    )


def recovery(
    *,
    guid: str,
    resource_id: str = "point-1",
    recovered_at: datetime,
) -> dict[str, Any]:
    return {
        "guid": guid,
        "resource_id": resource_id,
        "msg_type": 1,
        "event_recover": {
            "recover_time": int(recovered_at.timestamp()),
            "recover_des": "EMS 历史恢复",
            "recover_by": "",
        },
    }


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.hashes: dict[str, dict[str, str]] = {}
        self.entries: list[tuple[str, dict[str, str], str]] = []
        self._sequence = 0
        self.alarm_cursor: str | None = None

    async def get(self, key: str) -> str | None:
        if key == "dcm:worker:alarm-cursor":
            return self.alarm_cursor
        return self.values.get(key)

    async def set(self, key: str, value: str) -> None:
        self.values[key] = str(value)

    async def setnx(self, key: str, value: str) -> bool:
        if key in self.values:
            return False
        self.values[key] = str(value)
        return True

    async def hget(self, key: str, field: str) -> str | None:
        return self.hashes.get(key, {}).get(field)

    async def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    async def hset(
        self,
        key: str,
        field: str | None = None,
        value: str | None = None,
        *,
        mapping: dict[str, Any] | None = None,
    ) -> int:
        target = self.hashes.setdefault(key, {})
        values = (
            {field: value}
            if mapping is None and field is not None
            else mapping or {}
        )
        target.update(
            {
                str(item_key): str(item_value)
                for item_key, item_value in values.items()
            }
        )
        return len(values)

    async def hdel(self, key: str, field: str) -> int:
        target = self.hashes.setdefault(key, {})
        return int(target.pop(field, None) is not None)

    async def xadd(
        self,
        stream: str,
        fields: dict[str, str],
    ) -> str:
        self._sequence += 1
        message_id = f"{self._sequence}-0"
        self.entries.append((stream, fields, message_id))
        if stream == "dcm:ingress:alarm":
            self.alarm_cursor = message_id
        return message_id

    async def eval(
        self,
        script: str,
        numkeys: int,
        *args: Any,
    ) -> Any:
        keys = list(args[:numkeys])
        argv = list(args[numkeys:])
        if "HSET" in script and "XADD" in script and "return ARGV[2]" in script:
            # platform occur
            active_key, stream = keys
            alarm_type, guid, payload = argv
            existing = self.hashes.get(active_key, {}).get(alarm_type)
            if existing is not None:
                return existing
            await self.xadd(stream, {"kind": "alarm", "payload": payload})
            await self.hset(active_key, alarm_type, guid)
            return guid
        if "HDEL" in script and "XADD" in script:
            active_key, stream = keys
            alarm_type, payload_template = argv
            existing = self.hashes.get(active_key, {}).get(alarm_type)
            if existing is None:
                return False
            payload = str(payload_template).replace(
                "__PLATFORM_GUID__",
                existing,
                2,
            )
            await self.xadd(stream, {"kind": "alarm", "payload": payload})
            await self.hdel(active_key, alarm_type)
            return existing
        raise AssertionError(f"unsupported eval script: {script[:80]}")


@dataclass
class FakeSessionManager:
    snapshot: object | None

    def session_snapshot(self) -> object | None:
        return self.snapshot


class FakeReconcileRepository:
    def __init__(self, alarms: tuple[ActiveAlarmRef, ...]) -> None:
        self.alarms = alarms
        self.reads = 0

    async def active_alarms(self) -> tuple[ActiveAlarmRef, ...]:
        self.reads += 1
        return self.alarms


class FakeReconcileClient:
    def __init__(
        self,
        responses: list[dict[str, Any]],
    ) -> None:
        self.responses = responses
        self.calls: list[dict[str, Any]] = []

    async def offline_alarm(
        self,
        _config: object,
        _token: str,
        *,
        window_start: datetime,
        window_end: datetime,
        resource_ids: list[str],
        recover_states: list[int] | None = None,
    ) -> dict[str, Any]:
        self.calls.append(
            {
                "window_start": window_start,
                "window_end": window_end,
                "resource_ids": resource_ids,
                "recover_states": recover_states,
            }
        )
        return self.responses.pop(0)


@pytest.mark.asyncio
async def test_offline_alarm_can_request_recoveries_only() -> None:
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "error_code": 0,
                "error_msg": "ok",
                "data": {"total": 0, "alarms": []},
            },
        )

    client = EmsNorthboundClient(
        http_client=httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        )
    )

    await client.offline_alarm(
        ems_config(),
        "opaque",
        window_start=utc(20),
        window_end=utc(21),
        resource_ids=["point-1"],
        recover_states=[1],
    )
    await client.aclose()

    body = json.loads(requests[0].content)["data"]
    assert body["is_recover"] == [1]


@pytest.mark.asyncio
async def test_reconcile_slices_days_and_only_updates_active_guid() -> None:
    redis = FakeRedis()
    repository = FakeReconcileRepository(
        (
            ActiveAlarmRef(
                guid="active-guid",
                resource_id="point-1",
                event_time=utc(20),
            ),
        )
    )
    client = FakeReconcileClient(
        [
            {
                "total": 1,
                "alarms": [
                    recovery(
                        guid="not-active",
                        recovered_at=utc(20, 12),
                    )
                ],
            },
            {
                "total": 1,
                "alarms": [
                    recovery(
                        guid="active-guid",
                        recovered_at=utc(21, 12),
                    )
                ],
            },
        ]
    )
    reconciler = AlarmReconciler(
        session_manager=FakeSessionManager(
            snapshot=type(
                "Snapshot",
                (),
                {"config": ems_config(), "token": "opaque"},
            )()
        ),
        client=client,
        repository=repository,
        redis=redis,
        wall_clock=lambda: utc(21, 12),
        sleep=lambda _delay: _no_wait(),
    )

    fixed = await reconciler.reconcile("schedule")

    assert fixed == 1
    assert len(client.calls) == 2
    assert all(
        call["window_end"] - call["window_start"]
        <= timedelta(days=1)
        for call in client.calls
    )
    assert all(
        call["recover_states"] == [1] for call in client.calls
    )
    alarm_entries = [
        fields
        for stream, fields, _message_id in redis.entries
        if stream == "dcm:ingress:alarm"
    ]
    assert len(alarm_entries) == 1
    message = parse_alarm_payload(
        json.loads(alarm_entries[0]["payload"]),
        now=utc(22),
    )
    assert message.guid == "active-guid"
    assert message.ingest_source == "reconcile"
    assert "_ingest_source" not in message.raw_payload
    assert redis.hashes["dcm:collector:reconcile-status"] == {
        "status": "success",
        "last_at": utc(21, 12).isoformat(),
        "fixed": "1",
        "trigger": "schedule",
    }


@pytest.mark.asyncio
async def test_reconcile_rejects_active_guid_with_wrong_resource() -> None:
    redis = FakeRedis()
    reconciler = AlarmReconciler(
        session_manager=FakeSessionManager(
            snapshot=type(
                "Snapshot",
                (),
                {"config": ems_config(), "token": "opaque"},
            )()
        ),
        client=FakeReconcileClient(
            [
                {
                    "total": 1,
                    "alarms": [
                        recovery(
                            guid="active-guid",
                            resource_id="point-2",
                            recovered_at=utc(20, 12),
                        )
                    ],
                }
            ]
        ),
        repository=FakeReconcileRepository(
            (
                ActiveAlarmRef(
                    guid="active-guid",
                    resource_id="point-1",
                    event_time=utc(20),
                ),
                ActiveAlarmRef(
                    guid="other-guid",
                    resource_id="point-2",
                    event_time=utc(20),
                ),
            )
        ),
        redis=redis,
        wall_clock=lambda: utc(21),
    )

    assert await reconciler.reconcile("schedule") == 0
    assert all(
        stream != "dcm:ingress:alarm"
        for stream, _fields, _message_id in redis.entries
    )


@pytest.mark.asyncio
async def test_reconcile_without_active_alarms_is_success_without_ems() -> None:
    redis = FakeRedis()
    client = FakeReconcileClient([])
    reconciler = AlarmReconciler(
        session_manager=FakeSessionManager(snapshot=None),
        client=client,
        repository=FakeReconcileRepository(()),
        redis=redis,
        wall_clock=lambda: utc(24),
    )

    assert await reconciler.reconcile("backfill") == 0

    assert client.calls == []
    assert redis.hashes["dcm:collector:reconcile-status"]["fixed"] == "0"
    assert redis.hashes["dcm:collector:reconcile-status"]["trigger"] == "backfill"


@pytest.mark.asyncio
async def test_late_imported_active_alarm_is_checked_from_its_event_time() -> None:
    redis = FakeRedis()
    redis.hashes["dcm:collector:reconcile-status"] = {
        "status": "success",
        "last_at": utc(22).isoformat(),
        "fixed": "0",
        "trigger": "schedule",
    }
    client = FakeReconcileClient(
        [
            {
                "total": 1,
                "alarms": [
                    recovery(
                        guid="late-guid",
                        recovered_at=utc(20, 12),
                    )
                ],
            },
            {"total": 0, "alarms": []},
            {"total": 0, "alarms": []},
        ]
    )
    reconciler = AlarmReconciler(
        session_manager=FakeSessionManager(
            snapshot=type(
                "Snapshot",
                (),
                {"config": ems_config(), "token": "opaque"},
            )()
        ),
        client=client,
        repository=FakeReconcileRepository(
            (
                ActiveAlarmRef(
                    guid="late-guid",
                    resource_id="point-1",
                    event_time=utc(20),
                ),
            )
        ),
        redis=redis,
        wall_clock=lambda: utc(23),
        sleep=lambda _delay: _no_wait(),
    )

    assert await reconciler.reconcile("schedule") == 1

    assert client.calls[0]["window_start"] == utc(20)
    assert len(client.calls) == 3


@pytest.mark.asyncio
async def test_drop_recovery_remains_queryable_for_reconciliation() -> None:
    epoch = int(utc(23, 20).timestamp())
    topology = _rule_topology()
    mock_app = create_mock_app(
        config=ServerConfig(
            push_interval_s=3_600,
            push_allowed_hosts=frozenset({"collector"}),
        ),
        topology=topology,
        telemetry_clock=lambda: epoch,
        session_clock=lambda: 0,
        control_clock=lambda: 0,
        token_factory=lambda: "reconcile-token",
    )
    client = EmsNorthboundClient(
        http_client=httpx.AsyncClient(
            transport=httpx.ASGITransport(app=mock_app)
        )
    )
    config = ems_config()
    token = await client.login(config)
    await client.subscribe_alarm(config, token)
    service = mock_app.state.mock_ems
    service.control.set_value(
        "point-1",
        10,
        event_time=epoch,
    )
    delivered: list[dict[str, Any]] = []

    async def deliver(
        _url: str,
        payload: dict[str, Any],
            headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        delivered.append(payload)
        return ACK

    await service.push.push_once(deliver, timestamp=epoch)
    occurrence = delivered[0]["data"]["alarms"][0]
    service.control.drop_recovery = True
    service.control.set_value(
        "point-1",
        0,
        event_time=epoch + 10,
    )
    await service.push.push_once(deliver, timestamp=epoch + 10)

    assert len(delivered) == 1
    assert [
        item["msg_type"] for item in service.push.alarm_history
    ] == [0, 1]

    redis = FakeRedis()
    reconciler = AlarmReconciler(
        session_manager=FakeSessionManager(
            snapshot=type(
                "Snapshot",
                (),
                {"config": config, "token": token},
            )()
        ),
        client=client,
        repository=FakeReconcileRepository(
            (
                ActiveAlarmRef(
                    guid=occurrence["guid"],
                    resource_id="point-1",
                    event_time=datetime.fromtimestamp(epoch, UTC),
                ),
            )
        ),
        redis=redis,
        wall_clock=lambda: datetime.fromtimestamp(epoch + 20, UTC),
        sleep=lambda _delay: _no_wait(),
    )

    assert await reconciler.reconcile("schedule") == 1
    queued = json.loads(redis.entries[0][1]["payload"])
    assert queued["guid"] == occurrence["guid"]
    assert queued["msg_type"] == 1
    assert queued["_ingest_source"] == "reconcile"
    await client.aclose()


@pytest.mark.asyncio
async def test_data_freshness_alarm_is_edge_triggered_and_recovers() -> None:
    redis = FakeRedis()
    reference = utc(24, 0)
    now = reference
    redis.hashes["dcm:collector:data-push"] = {
        "last_at": reference.isoformat(),
        "period": str(int(reference.timestamp())),
        "pages": "3",
    }
    publisher = PlatformAlarmPublisher(redis=redis)
    monitor = DataFreshnessMonitor(
        redis=redis,
        publisher=publisher,
        threshold_s=60,
        wall_clock=lambda: now,
    )

    now = reference + timedelta(seconds=60)
    assert await monitor.check_once() is True
    assert await monitor.check_once() is True

    alarm_entries = [
        fields for _stream, fields, _message_id in redis.entries
    ]
    assert len(alarm_entries) == 1
    occurrence = parse_alarm_payload(
        json.loads(alarm_entries[0]["payload"]),
        now=now,
    )
    assert occurrence.ingest_source == "platform"
    assert occurrence.resource_kind == "platform"
    assert occurrence.resource_id == "platform:data_stall"
    assert occurrence.level == 1

    now = reference + timedelta(seconds=61)
    redis.hashes["dcm:collector:data-push"]["last_at"] = now.isoformat()
    assert await monitor.check_once() is False

    assert len(redis.entries) == 2
    recovery_message = parse_alarm_payload(
        json.loads(redis.entries[1][1]["payload"]),
        now=now,
    )
    assert recovery_message.msg_type == 1
    assert recovery_message.guid == occurrence.guid
    assert redis.values["dcm:collector:freshness-state"] == "healthy"


@pytest.mark.asyncio
async def test_freshness_startup_grace_does_not_alarm_immediately() -> None:
    redis = FakeRedis()
    now = utc(24)
    monitor = DataFreshnessMonitor(
        redis=redis,
        publisher=PlatformAlarmPublisher(redis=redis),
        threshold_s=60,
        wall_clock=lambda: now,
    )

    await monitor.startup()
    assert await monitor.check_once() is False

    assert redis.entries == []
    assert redis.values["dcm:collector:freshness-started-at"] == now.isoformat()


@pytest.mark.asyncio
async def test_a5_disconnect_120_alerts_recovers_and_backfills() -> None:
    epoch = int(utc(23, 20).timestamp())
    monotonic_now = 0.0
    wall_now = datetime.fromtimestamp(epoch, UTC)
    topology = _rule_topology()
    mock_app = create_mock_app(
        config=ServerConfig(
            push_interval_s=3_600,
            push_allowed_hosts=frozenset({"collector"}),
        ),
        topology=topology,
        telemetry_clock=lambda: epoch + int(monotonic_now),
        session_clock=lambda: monotonic_now,
        control_clock=lambda: monotonic_now,
        token_factory=lambda: f"token-{int(monotonic_now)}",
    )
    client = EmsNorthboundClient(
        http_client=httpx.AsyncClient(
            transport=httpx.ASGITransport(app=mock_app)
        )
    )
    redis = FakeRedis()
    token_store = _FakeTokenStore()
    manager = EmsSessionManager(
        config_provider=lambda: _config_value(),
        client=client,
        token_store=token_store,
        hooks=RedisSessionHooks(
            redis,
            wall_clock=lambda: wall_now,
        ).as_hooks(),
        wall_clock=lambda: wall_now,
    )
    await manager.establish_session(recovering_since=None)
    assert manager.state is SessionState.CONNECTED
    redis.entries.clear()

    await redis.hset(
        "dcm:collector:data-push",
        mapping={
            "last_at": wall_now.isoformat(),
            "period": epoch,
            "pages": 1,
        },
    )
    freshness = DataFreshnessMonitor(
        redis=redis,
        publisher=PlatformAlarmPublisher(redis=redis),
        threshold_s=60,
        wall_clock=lambda: wall_now,
    )
    await freshness.startup()

    service = mock_app.state.mock_ems
    service.control.disconnect(120)
    service.control.trigger_alarm(
        point_id="point-1",
        level=1,
        content="A5 断线历史告警",
        event_time=epoch + 10,
    )
    monotonic_now = 10
    wall_now = datetime.fromtimestamp(epoch + 10, UTC)

    async def no_delivery(
        _url: str,
        _payload: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        raise AssertionError("disconnect must stop online delivery")

    await service.push.push_once(
        no_delivery,
        timestamp=epoch + 10,
    )
    assert service.control.state()["triggered_alarms"] == 0

    monotonic_now = 60
    wall_now = datetime.fromtimestamp(epoch + 60, UTC)
    assert await freshness.check_once() is True
    platform_occurrences = [
        parse_alarm_payload(
            json.loads(fields["payload"]),
            now=wall_now,
        )
        for stream, fields, _message_id in redis.entries
        if stream == "dcm:ingress:alarm"
    ]
    assert len(platform_occurrences) == 1
    assert platform_occurrences[0].resource_kind == "platform"
    assert platform_occurrences[0].lifecycle_time == wall_now

    assert await manager.heartbeat_once() is HeartbeatAction.CONTINUE
    assert await manager.heartbeat_once() is HeartbeatAction.RECONNECT
    assert manager.state is SessionState.DISCONNECTED

    monotonic_now = 120
    wall_now = datetime.fromtimestamp(epoch + 120, UTC)
    await manager.establish_session(
        recovering_since=datetime.fromtimestamp(epoch, UTC)
    )
    assert manager.state is SessionState.CONNECTED
    reconnect_commands = [
        (message_id, fields)
        for stream, fields, message_id in redis.entries
        if stream == "dcm:collector:jobs"
    ]
    assert [fields["type"] for _, fields in reconnect_commands] == [
        "self_monitor",
        "backfill",
        "config_compare",
        "self_monitor_recover",
    ]

    backfill_repository = _A5BackfillRepository()
    monitoring_repository = FakeReconcileRepository(())
    reconciler = AlarmReconciler(
        session_manager=manager,
        client=client,
        repository=monitoring_repository,
        redis=redis,
        wall_clock=lambda: wall_now,
    )
    history_lock = asyncio.Lock()
    backfill = BackfillService(
        session_manager=manager,
        client=client,
        repository=backfill_repository,
        redis=redis,
        reconcile=reconciler.reconcile,
        execution_lock=history_lock,
    )
    sync_service = _FakeSyncService()
    consumer = ConfigSyncCommandConsumer(
        redis=redis,
        service=sync_service,
        backfill_service=backfill,
        platform_alarm_publisher=PlatformAlarmPublisher(
            redis=redis
        ),
    )
    for message_id, fields in reconnect_commands:
        assert await consumer.process_entry(message_id, fields)

    assert [job.kind for job in backfill_repository.created] == [
        "alarm",
        "data",
    ]
    assert backfill_repository.completed == [
        "alarm",
        "data",
    ]
    assert len(backfill_repository.values) == 1
    source, values = backfill_repository.values[0]
    assert source == "backfill"
    assert {value.time for value in values} == {
        datetime.fromtimestamp(epoch, UTC)
    }
    backfilled_alarms = [
        parse_alarm_payload(
            json.loads(fields["payload"]),
            now=wall_now,
        )
        for stream, fields, _message_id in redis.entries
        if stream == "dcm:ingress:alarm"
        and json.loads(fields["payload"]).get("_ingest_source")
        == "backfill"
    ]
    assert len(backfilled_alarms) == 1
    assert backfilled_alarms[0].content == "A5 断线历史告警"
    assert redis.hashes["dcm:collector:reconcile-status"][
        "trigger"
    ] == "backfill"
    assert sync_service.calls == [("schedule", None)]

    await redis.hset(
        "dcm:collector:data-push",
        mapping={
            "last_at": wall_now.isoformat(),
            "period": epoch + 120,
            "pages": 1,
        },
    )
    assert await freshness.check_once() is False
    platform_lifecycle = [
        parse_alarm_payload(
            json.loads(fields["payload"]),
            now=wall_now,
        )
        for stream, fields, _message_id in redis.entries
        if stream == "dcm:ingress:alarm"
        and json.loads(fields["payload"]).get("_ingest_source")
        == "platform"
    ]
    assert {
        resource_id: [
            message.msg_type
            for message in platform_lifecycle
            if message.resource_id == resource_id
        ]
        for resource_id in {
            message.resource_id for message in platform_lifecycle
        }
    } == {
        "platform:data_stall": [0, 1],
        "platform:ems_session": [0, 1],
    }
    await client.aclose()


async def _no_wait() -> None:
    return None


async def _config_value() -> EmsConnectionConfig:
    return ems_config()


@dataclass
class _FakeTokenStore:
    token: str | None = None
    checkpoint: datetime | None = None

    async def get(self) -> str | None:
        return self.token

    async def set(self, token: str) -> None:
        self.token = token

    async def clear(self) -> None:
        self.token = None

    async def get_checkpoint(self) -> datetime | None:
        return self.checkpoint

    async def set_checkpoint(self, value: datetime) -> None:
        self.checkpoint = value


@dataclass
class _A5BackfillRepository:
    jobs: dict[int, BackfillJob] = field(default_factory=dict)
    created: list[BackfillJob] = field(default_factory=list)
    completed: list[str] = field(default_factory=list)
    values: list[tuple[str, list[object]]] = field(
        default_factory=list
    )
    _next_id: int = 1

    async def create_plan(
        self,
        specs: tuple[BackfillJobSpec, ...],
        *,
        username: str | None,
        action: str,
        reject_active_initialize: bool = False,
        request_key: str | None = None,
    ) -> tuple[BackfillJob, ...]:
        assert username is None
        assert action == "reconnect"
        assert not reject_active_initialize
        assert request_key is not None
        result: list[BackfillJob] = []
        for spec in specs:
            job = BackfillJob(
                id=self._next_id,
                kind=spec.kind,
                window_start=spec.window_start,
                window_end=spec.window_end,
                status="queued",
                batches_done=0,
                trigger=spec.trigger,
            )
            self._next_id += 1
            self.jobs[job.id] = job
            self.created.append(job)
            result.append(job)
        return tuple(result)

    async def load_job(self, job_id: int) -> BackfillJob:
        return self.jobs[job_id]

    async def active_point_filters(self) -> dict[str, str | None]:
        return {"point-1": "min=-20;max=20"}

    async def active_resource_ids(self) -> tuple[str, ...]:
        return ("point-1",)

    async def mark_running(
        self,
        _job_id: int,
        *,
        batches_total: int,
    ) -> None:
        assert batches_total >= 1

    async def store_values(
        self,
        _job_id: int,
        *,
        values: list[object],
        source: str,
        batches_done: int,
    ) -> None:
        assert batches_done == 1
        self.values.append((source, values))

    async def mark_batch_done(
        self,
        _job_id: int,
        *,
        batches_done: int,
    ) -> None:
        assert batches_done == 1

    async def refresh_aggregates(
        self,
        *,
        window_start: datetime,
        window_end: datetime,
    ) -> None:
        assert window_start < window_end

    async def finish_job(
        self,
        job_id: int,
        *,
        status: str,
        error: str | None,
    ) -> None:
        assert status == "success"
        assert error is None
        self.completed.append(self.jobs[job_id].kind)


@dataclass
class _FakeSyncService:
    calls: list[tuple[str, int | None]] = field(default_factory=list)

    async def sync(
        self,
        trigger: str,
        *,
        job_id: int | None = None,
    ) -> SyncJobResult:
        self.calls.append((trigger, job_id))
        return SyncJobResult(
            id=1,
            trigger=trigger,
            status="success",
        )


def _rule_topology() -> Topology:
    device = Device(
        resource_id="device-1",
        name="测试设备",
        device_type="virtual",
        parent_id="room-1",
        location="project_root/room-1",
    )
    point = Point(
        resource_id="point-1",
        name="测试测点",
        spot_type="1",
        parent_id=device.resource_id,
        unit="V",
        mapper="",
        baseline=0,
        amplitude=0,
        normal_value=0,
        rules=(
            EventRule(
                rule_id="high",
                operator=">",
                operand=5,
                restore_operator="<",
                restore_operand=3,
                level=1,
                content="测试越限",
            ),
        ),
        filter_raw="min=-20;max=20;times=2",
        period_s=40,
        phase=0,
        flip_interval_s=600,
        flip_phase_s=0,
        noise_seed="monitoring",
    )
    return Topology(
        spaces=(),
        devices=(device,),
        points=(point,),
        _points_by_device={device.resource_id: (point,)},
    )
