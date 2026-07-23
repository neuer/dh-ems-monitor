from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

import pytest
from pydantic import SecretStr

from app.collector.config_sync import (
    ConfigSnapshot,
    ConfigSyncError,
    ConfigSyncService,
    DevicePresenceTracker,
    EmsDevice,
    EmsPoint,
    EmsSpace,
    ExistingConfig,
    SyncStats,
    UnknownResourceDebouncer,
    build_configuration_drift_monitor,
    calculate_sync_stats,
)
from app.collector.session import (
    EmsConnectionConfig,
    EmsSessionSnapshot,
)


def ems_config() -> EmsConnectionConfig:
    return EmsConnectionConfig(
        base_url="http://mock-ems:9000",
        username="admin",
        password=SecretStr("mockpass"),
        version="20170714124155",
        recv_host="collector",
        recv_port=8800,
    )


@dataclass
class FakeSessionManager:
    snapshot: EmsSessionSnapshot | None

    def session_snapshot(self) -> EmsSessionSnapshot | None:
        return self.snapshot


@dataclass
class FakeConfigClient:
    device_count: int = 101
    point_batches: list[list[str]] = field(default_factory=list)
    fail: Exception | None = None

    async def get_space_list(
        self,
        config: EmsConnectionConfig,
        token: str,
    ) -> dict[str, Any]:
        if self.fail is not None:
            raise self.fail
        return {
            "total_count": 1,
            "resource_count": 1,
            "resources": [
                {
                    "resource_id": "room-1",
                    "name": "机房301",
                    "space_type": "5",
                    "parent_id": "floor-1",
                    "location": "华东园区/1号楼/3F/机房301",
                }
            ]
        }

    async def get_device_list(
        self,
        config: EmsConnectionConfig,
        token: str,
    ) -> dict[str, Any]:
        return {
            "total_count": self.device_count,
            "resource_count": self.device_count,
            "resources": [
                {
                    "resource_id": f"device-{index:03d}",
                    "name": f"{index}#设备",
                    "device_type": "UPS",
                    "parent_id": "room-1",
                    "location": "机房301",
                }
                for index in range(self.device_count)
            ]
        }

    async def get_spot_list(
        self,
        config: EmsConnectionConfig,
        token: str,
        device_ids: list[str],
    ) -> dict[str, Any]:
        self.point_batches.append(device_ids)
        return {
            "resource_count": len(device_ids),
            "devices": [
                {
                    "resource_id": device_id,
                    "points": [
                        {
                            "resource_id": f"{device_id}-point",
                            "name": "输出电压",
                            "spot_type": "1",
                            "unit": "V",
                            "mapper": "",
                            "access": "r",
                            "parent_id": device_id,
                            "event_rules": [
                                "id=rule-1;operator=>;operand=235"
                            ],
                            "filter": "max=260;min=180;times=2",
                        }
                    ],
                }
                for device_id in device_ids
            ]
        }


@dataclass
class FakeSyncRepository:
    events: list[str] = field(default_factory=list)
    snapshot: ConfigSnapshot | None = None

    async def create_job(self, trigger: str) -> int:
        self.events.append(f"job:create:{trigger}")
        return 17

    async def apply_snapshot(
        self,
        snapshot: ConfigSnapshot,
    ) -> SyncStats:
        self.events.append("snapshot:apply")
        self.snapshot = snapshot
        return SyncStats(
            added=203,
            changed=0,
            deleted=0,
            spaces=1,
            devices=101,
            points=101,
        )

    async def finish_job(
        self,
        job_id: int,
        *,
        status: str,
        stats: SyncStats | None,
        error: str | None,
    ) -> None:
        assert job_id > 0
        if status == "success":
            assert error is None
            assert stats is not None
        else:
            assert error is not None
            assert stats is None
        self.events.append(f"job:finish:{status}")


@pytest.mark.asyncio
async def test_full_sync_pulls_points_in_fifty_device_batches() -> None:
    client = FakeConfigClient()
    repository = FakeSyncRepository()
    self_monitor: list[tuple[int | None, str, int]] = []

    async def emit(code: int | None, reason: str, level: int) -> None:
        self_monitor.append((code, reason, level))

    service = ConfigSyncService(
        session_manager=FakeSessionManager(
            EmsSessionSnapshot(config=ems_config(), token="opaque")
        ),
        client=client,
        repository=repository,
        self_monitor=emit,
    )

    result = await service.sync("startup")

    assert result.status == "success"
    assert result.id == 17
    assert [len(batch) for batch in client.point_batches] == [50, 50, 1]
    assert repository.events == [
        "job:create:startup",
        "snapshot:apply",
        "job:finish:success",
    ]
    assert repository.snapshot is not None
    assert len(repository.snapshot.points) == 101
    assert repository.snapshot.points[0].event_rules_raw == (
        "id=rule-1;operator=>;operand=235",
    )
    assert repository.snapshot.points[0].filter_raw == (
        "max=260;min=180;times=2"
    )
    assert self_monitor == []


@pytest.mark.asyncio
async def test_sync_failure_finishes_job_and_emits_self_monitor() -> None:
    class FailureRepository(FakeSyncRepository):
        async def finish_job(
            self,
            job_id: int,
            *,
            status: str,
            stats: SyncStats | None,
            error: str | None,
        ) -> None:
            assert job_id == 17
            assert status == "failed"
            assert stats is None
            assert error == "RuntimeError: configuration sync failed"
            self.events.append("job:finish:failed")

    repository = FailureRepository()
    emitted: list[tuple[int | None, str, int]] = []

    async def emit(code: int | None, reason: str, level: int) -> None:
        emitted.append((code, reason, level))

    service = ConfigSyncService(
        session_manager=FakeSessionManager(
            EmsSessionSnapshot(config=ems_config(), token="opaque")
        ),
        client=FakeConfigClient(fail=RuntimeError("contains-sensitive-data")),
        repository=repository,
        self_monitor=emit,
    )

    result = await service.sync("manual")

    assert result.status == "failed"
    assert result.error == "RuntimeError: configuration sync failed"
    assert "contains-sensitive-data" not in repr(result)
    assert repository.events == [
        "job:create:manual",
        "job:finish:failed",
    ]
    assert emitted == [
        (
            None,
            "RuntimeError: configuration sync failed",
            1,
        )
    ]


@pytest.mark.asyncio
async def test_partial_configuration_response_never_soft_deletes() -> None:
    class PartialClient(FakeConfigClient):
        async def get_device_list(
            self,
            config: EmsConnectionConfig,
            token: str,
        ) -> dict[str, Any]:
            payload = await super().get_device_list(config, token)
            payload["resources"].pop()
            return payload

    repository = FakeSyncRepository()
    service = ConfigSyncService(
        session_manager=FakeSessionManager(
            EmsSessionSnapshot(config=ems_config(), token="opaque")
        ),
        client=PartialClient(device_count=2),
        repository=repository,
    )

    result = await service.sync("schedule")

    assert result.status == "failed"
    assert result.error == "ConfigSyncError: configuration sync failed"
    assert repository.snapshot is None
    assert repository.events == [
        "job:create:schedule",
        "job:finish:failed",
    ]


@pytest.mark.asyncio
async def test_missing_spot_device_wrapper_never_soft_deletes() -> None:
    class PartialSpotClient(FakeConfigClient):
        async def get_spot_list(
            self,
            config: EmsConnectionConfig,
            token: str,
            device_ids: list[str],
        ) -> dict[str, Any]:
            payload = await super().get_spot_list(
                config,
                token,
                device_ids,
            )
            payload["devices"].pop()
            return payload

    repository = FakeSyncRepository()
    service = ConfigSyncService(
        session_manager=FakeSessionManager(
            EmsSessionSnapshot(config=ems_config(), token="opaque")
        ),
        client=PartialSpotClient(device_count=2),
        repository=repository,
    )

    result = await service.sync("schedule")

    assert result.status == "failed"
    assert repository.snapshot is None


@pytest.mark.asyncio
async def test_missing_point_raw_field_never_overwrites_local_value() -> None:
    class MissingRawClient(FakeConfigClient):
        async def get_spot_list(
            self,
            config: EmsConnectionConfig,
            token: str,
            device_ids: list[str],
        ) -> dict[str, Any]:
            payload = await super().get_spot_list(
                config,
                token,
                device_ids,
            )
            del payload["devices"][0]["points"][0]["filter"]
            return payload

    repository = FakeSyncRepository()
    service = ConfigSyncService(
        session_manager=FakeSessionManager(
            EmsSessionSnapshot(config=ems_config(), token="opaque")
        ),
        client=MissingRawClient(device_count=1),
        repository=repository,
    )

    result = await service.sync("schedule")

    assert result.status == "failed"
    assert repository.snapshot is None


@pytest.mark.asyncio
async def test_sync_without_active_session_is_recorded_as_failure() -> None:
    repository = FakeSyncRepository()
    service = ConfigSyncService(
        session_manager=FakeSessionManager(None),
        client=FakeConfigClient(),
        repository=repository,
    )

    result = await service.sync("schedule")

    assert result.status == "failed"
    assert result.error == "ConfigSyncError: configuration sync failed"


@pytest.mark.asyncio
async def test_job_create_failure_still_emits_self_monitor() -> None:
    class CreateFailureRepository(FakeSyncRepository):
        async def create_job(self, trigger: str) -> int:
            raise RuntimeError("sensitive database details")

    emitted: list[tuple[int | None, str, int]] = []

    async def emit(code: int | None, reason: str, level: int) -> None:
        emitted.append((code, reason, level))

    service = ConfigSyncService(
        session_manager=FakeSessionManager(None),
        client=FakeConfigClient(),
        repository=CreateFailureRepository(),
        self_monitor=emit,
    )

    with pytest.raises(
        ConfigSyncError,
        match="configuration sync persistence failed",
    ):
        await service.sync("startup")

    assert emitted == [
        (
            None,
            "RuntimeError: configuration sync failed",
            1,
        )
    ]


@pytest.mark.asyncio
async def test_job_finish_failure_still_emits_self_monitor() -> None:
    class FinishFailureRepository(FakeSyncRepository):
        async def finish_job(
            self,
            job_id: int,
            *,
            status: str,
            stats: SyncStats | None,
            error: str | None,
        ) -> None:
            raise RuntimeError("sensitive database details")

    emitted: list[tuple[int | None, str, int]] = []

    async def emit(code: int | None, reason: str, level: int) -> None:
        emitted.append((code, reason, level))

    service = ConfigSyncService(
        session_manager=FakeSessionManager(
            EmsSessionSnapshot(config=ems_config(), token="opaque")
        ),
        client=FakeConfigClient(device_count=1),
        repository=FinishFailureRepository(),
        self_monitor=emit,
    )

    with pytest.raises(
        ConfigSyncError,
        match="configuration sync persistence failed",
    ):
        await service.sync("schedule")

    assert emitted == [
        (
            None,
            "RuntimeError: configuration sync failed",
            1,
        )
    ]


@pytest.mark.asyncio
async def test_cancelled_sync_closes_running_job() -> None:
    entered = asyncio.Event()

    class BlockingClient(FakeConfigClient):
        async def get_space_list(
            self,
            config: EmsConnectionConfig,
            token: str,
        ) -> dict[str, Any]:
            entered.set()
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

    @dataclass
    class CancellationRepository(FakeSyncRepository):
        terminal: tuple[str, str | None] | None = None

        async def finish_job(
            self,
            job_id: int,
            *,
            status: str,
            stats: SyncStats | None,
            error: str | None,
        ) -> None:
            assert stats is None
            self.terminal = (status, error)

    repository = CancellationRepository()
    service = ConfigSyncService(
        session_manager=FakeSessionManager(
            EmsSessionSnapshot(config=ems_config(), token="opaque")
        ),
        client=BlockingClient(),
        repository=repository,
    )
    task = asyncio.create_task(service.sync("schedule"))
    await asyncio.wait_for(entered.wait(), timeout=1)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert repository.terminal == (
        "failed",
        "CancelledError: configuration sync cancelled",
    )


@pytest.mark.asyncio
async def test_existing_manual_job_is_reused_by_collector() -> None:
    repository = FakeSyncRepository()
    service = ConfigSyncService(
        session_manager=FakeSessionManager(
            EmsSessionSnapshot(config=ems_config(), token="opaque")
        ),
        client=FakeConfigClient(device_count=1),
        repository=repository,
    )

    result = await service.sync("manual", job_id=29)

    assert result.id == 29
    assert repository.events == [
        "snapshot:apply",
        "job:finish:success",
    ]


def test_snapshot_validation_rejects_duplicate_and_orphan_points() -> None:
    space = EmsSpace(
        resource_id="room-1",
        name="机房",
        space_type=5,
        parent_id="floor-1",
        location="3F",
    )
    device = EmsDevice(
        resource_id="device-1",
        name="UPS",
        device_type="UPS",
        parent_id="room-1",
        location="机房",
    )
    point = EmsPoint(
        resource_id="point-1",
        name="电压",
        spot_type=1,
        unit="V",
        mapper="",
        access="r",
        parent_id="missing-device",
        event_rules_raw=(),
        filter_raw="",
    )

    with pytest.raises(ConfigSyncError):
        ConfigSnapshot(
            spaces=(space, space),
            devices=(device,),
            points=(),
        )
    with pytest.raises(ConfigSyncError):
        ConfigSnapshot(
            spaces=(space,),
            devices=(device,),
            points=(point,),
        )


def test_sync_stats_count_add_change_restore_and_soft_delete() -> None:
    snapshot = ConfigSnapshot(
        spaces=(
            EmsSpace("space-new", "新空间", 5, "", "A"),
            EmsSpace("space-same", "原空间", 5, "", "B"),
        ),
        devices=(
            EmsDevice("dev-change", "新名称", "UPS", "space-same", "B"),
        ),
        points=(
            EmsPoint(
                "point-restore",
                "电压",
                1,
                "V",
                "",
                "r",
                "dev-change",
                ("raw-rule",),
                "raw-filter",
            ),
        ),
    )
    existing = ExistingConfig(
        spaces={
            "space-same": {
                "name": "原空间",
                "space_type": 5,
                "parent_id": "",
                "location": "B",
                "is_deleted": False,
            },
            "space-delete": {
                "name": "旧空间",
                "space_type": 5,
                "parent_id": "",
                "location": "C",
                "is_deleted": False,
            },
        },
        devices={
            "dev-change": {
                "name": "旧名称",
                "device_type": "UPS",
                "parent_id": "space-same",
                "location": "B",
                "is_deleted": False,
            }
        },
        points={
            "point-restore": {
                "name": "电压",
                "spot_type": 1,
                "unit": "V",
                "mapper": "",
                "access": "r",
                "parent_id": "dev-change",
                "event_rules_raw": ["raw-rule"],
                "filter_raw": "raw-filter",
                "is_deleted": True,
            }
        },
    )

    stats = calculate_sync_stats(snapshot, existing)

    assert (
        stats.added,
        stats.changed,
        stats.deleted,
        stats.spaces,
        stats.devices,
        stats.points,
    ) == (1, 2, 1, 2, 1, 1)
    differences = stats.as_dict()["differences"]
    assert [
        (
            difference["resource_kind"],
            difference["resource_id"],
            difference["action"],
        )
        for difference in differences
    ] == [
        ("space", "space-new", "added"),
        ("space", "space-delete", "deleted"),
        ("device", "dev-change", "changed"),
        ("point", "point-restore", "changed"),
    ]
    assert differences[2]["changes"] == {
        "name": {
            "before": "旧名称",
            "after": "新名称",
        }
    }
    assert differences[3]["changes"]["is_deleted"] == {
        "before": True,
        "after": False,
    }


def test_sync_stats_treat_database_null_as_empty_optional_text() -> None:
    snapshot = ConfigSnapshot(
        spaces=(EmsSpace("space-1", "机房", 5, "", ""),),
        devices=(
            EmsDevice("device-1", "UPS", "", "space-1", ""),
        ),
        points=(
            EmsPoint(
                "point-1",
                "状态",
                2,
                "",
                "",
                "",
                "device-1",
                (),
                "",
            ),
        ),
    )
    existing = ExistingConfig(
        spaces={
            "space-1": {
                "name": "机房",
                "space_type": 5,
                "parent_id": None,
                "location": None,
                "is_deleted": False,
            }
        },
        devices={
            "device-1": {
                "name": "UPS",
                "device_type": None,
                "parent_id": "space-1",
                "location": None,
                "is_deleted": False,
            }
        },
        points={
            "point-1": {
                "name": "状态",
                "spot_type": 2,
                "unit": None,
                "mapper": None,
                "access": None,
                "parent_id": "device-1",
                "event_rules_raw": [],
                "filter_raw": None,
                "is_deleted": False,
            }
        },
    )

    assert calculate_sync_stats(snapshot, existing).changed == 0


@pytest.mark.asyncio
async def test_unknown_resource_compare_is_globally_debounced() -> None:
    now = 100.0
    triggers: list[str] = []

    async def trigger(reason: str) -> None:
        triggers.append(reason)

    debouncer = UnknownResourceDebouncer(
        trigger=trigger,
        clock=lambda: now,
        window_s=600,
    )

    assert await debouncer.observe("point-a") is True
    now += 599
    assert await debouncer.observe("point-b") is False
    now += 1
    assert await debouncer.observe("point-c") is True
    assert triggers == ["unknown:point-a", "unknown:point-c"]


@pytest.mark.asyncio
async def test_failed_unknown_compare_can_retry_immediately() -> None:
    calls = 0

    async def trigger(_reason: str) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("dependency down")

    debouncer = UnknownResourceDebouncer(
        trigger=trigger,
        clock=lambda: 100.0,
    )

    with pytest.raises(RuntimeError, match="dependency down"):
        await debouncer.observe("point-a")
    assert await debouncer.observe("point-b") is True
    assert calls == 2


@pytest.mark.asyncio
async def test_three_missing_periods_mark_device_stale_and_compare_once() -> None:
    stale_calls: list[tuple[set[str], bool]] = []
    compares: list[str] = []

    async def mark(device_ids: set[str], stale: bool) -> None:
        stale_calls.append((device_ids, stale))

    async def compare(reason: str) -> None:
        compares.append(reason)

    tracker = DevicePresenceTracker(
        mark_stale=mark,
        trigger_compare=compare,
    )
    known = {"device-a", "device-b"}

    for _ in range(2):
        assert await tracker.observe_period({"device-a"}, known) == set()
    assert await tracker.observe_period({"device-a"}, known) == {
        "device-b"
    }
    assert await tracker.observe_period({"device-a"}, known) == set()
    assert stale_calls == [({"device-b"}, True)]
    assert compares == ["missing_devices"]

    await tracker.observe_period(known, known)
    assert stale_calls[-1] == ({"device-b"}, False)


@pytest.mark.asyncio
async def test_failed_stale_callback_is_retried_next_period() -> None:
    calls = 0

    async def mark(_device_ids: set[str], _stale: bool) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("redis unavailable")

    async def compare(_reason: str) -> None:
        return None

    tracker = DevicePresenceTracker(
        mark_stale=mark,
        trigger_compare=compare,
    )
    known = {"device-a"}

    await tracker.observe_period(set(), known)
    await tracker.observe_period(set(), known)
    with pytest.raises(RuntimeError, match="redis unavailable"):
        await tracker.observe_period(set(), known)
    assert await tracker.observe_period(set(), known) == {"device-a"}
    assert calls == 2


@pytest.mark.asyncio
async def test_production_drift_monitor_restores_persisted_stale_set() -> None:
    class FakeRedis:
        stale = {"device-a"}

        async def smembers(self, _key: str) -> set[str]:
            return set(self.stale)

        async def sadd(self, _key: str, *values: str) -> None:
            self.stale.update(values)

        async def srem(self, _key: str, *values: str) -> None:
            self.stale.difference_update(values)

    async def compare(_reason: str) -> None:
        return None

    redis = FakeRedis()
    monitor = await build_configuration_drift_monitor(
        redis=redis,
        trigger_compare=compare,
    )

    await monitor.observe_device_period(
        {"device-a"},
        {"device-a"},
    )

    assert redis.stale == set()
