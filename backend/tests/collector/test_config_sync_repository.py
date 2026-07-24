from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from typing import Any

import pytest

from app.collector.config_sync import (
    ConfigSnapshot,
    DatabaseConfigSyncRepository,
    EmsDevice,
    EmsPoint,
    EmsSpace,
    SyncStats,
)


class FakeMappingResult:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def mappings(self) -> FakeMappingResult:
        return self

    def all(self) -> list[dict[str, Any]]:
        return self._rows

    def scalar_one(self) -> int:
        return 42


@dataclass
class FakeSession:
    calls: list[tuple[str, Any]] = field(default_factory=list)
    commits: int = 0

    async def execute(
        self,
        statement: object,
        params: Any = None,
    ) -> FakeMappingResult:
        sql = " ".join(str(statement).split())
        self.calls.append((sql, params))
        return FakeMappingResult([])

    async def commit(self) -> None:
        self.commits += 1


@dataclass
class FakeDatabase:
    session_value: FakeSession

    @asynccontextmanager
    async def session(self) -> Any:
        yield self.session_value


def sample_snapshot() -> ConfigSnapshot:
    return ConfigSnapshot(
        spaces=(EmsSpace("space-1", "机房", 5, "", "3F"),),
        devices=(
            EmsDevice(
                "device-1",
                "UPS",
                "UPS",
                "space-1",
                "机房",
            ),
        ),
        points=(
            EmsPoint(
                "point-1",
                "输出电压",
                1,
                "V",
                "1=正常;0=异常",
                "r",
                "device-1",
                ("id=r1;operator=>;operand=235",),
                "filter=DefFilter;max=260;min=180;times=2",
            ),
        ),
    )


@pytest.mark.asyncio
async def test_repository_persists_snapshot_and_soft_delete_sets() -> None:
    session = FakeSession()
    repository = DatabaseConfigSyncRepository(FakeDatabase(session))

    stats = await repository.apply_snapshot(sample_snapshot())

    assert (
        stats.added,
        stats.changed,
        stats.deleted,
        stats.spaces,
        stats.devices,
        stats.points,
    ) == (3, 0, 0, 1, 1, 1)
    assert len(stats.differences) == 3
    assert session.commits == 1
    point_upsert = next(
        params
        for sql, params in session.calls
        if sql.startswith("INSERT INTO points")
    )
    assert point_upsert[0]["event_rules_raw"] == [
        "id=r1;operator=>;operand=235"
    ]
    assert point_upsert[0]["filter_raw"] == (
        "filter=DefFilter;max=260;min=180;times=2"
    )
    delete_params = [
        params["resource_ids"]
        for sql, params in session.calls
        if sql.startswith("UPDATE")
        and "SET is_deleted = true" in sql
    ]
    assert delete_params == [
        ["point-1"],
        ["device-1"],
        ["space-1"],
    ]


@pytest.mark.asyncio
async def test_repository_records_job_lifecycle_with_json_stats() -> None:
    session = FakeSession()
    repository = DatabaseConfigSyncRepository(FakeDatabase(session))
    stats = SyncStats(3, 2, 1, 1, 1, 1)

    job_id = await repository.create_job(
        "manual",
        username="admin",
        client_ip="192.0.2.50",
    )
    await repository.finish_job(
        job_id,
        status="success",
        stats=stats,
        error=None,
    )

    assert job_id == 42
    assert session.commits == 2
    assert session.calls[0][1] == {"trigger": "manual"}
    assert session.calls[1][1] == {
        "username": "admin",
        "object_id": "42",
        "after": '{"trigger":"manual"}',
        "client_ip": "192.0.2.50",
    }
    assert session.calls[2][1] == {
        "job_id": 42,
        "status": "success",
        "stats": stats.as_dict(),
        "error": None,
    }


@pytest.mark.asyncio
async def test_repository_preserves_empty_point_raw_strings() -> None:
    session = FakeSession()
    repository = DatabaseConfigSyncRepository(FakeDatabase(session))
    original = sample_snapshot()
    point = replace(
        original.points[0],
        mapper="",
        access="",
        event_rules_raw=(),
        filter_raw="",
    )

    await repository.apply_snapshot(
        ConfigSnapshot(
            spaces=original.spaces,
            devices=original.devices,
            points=(point,),
        )
    )

    point_upsert = next(
        params
        for sql, params in session.calls
        if sql.startswith("INSERT INTO points")
    )
    assert point_upsert[0]["mapper"] == ""
    assert point_upsert[0]["access"] == ""
    assert point_upsert[0]["event_rules_raw"] == []
    assert point_upsert[0]["filter_raw"] == ""
