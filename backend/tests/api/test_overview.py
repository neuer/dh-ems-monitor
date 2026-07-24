from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.application import create_app
from app.api.auth import AuthenticatedPrincipal, JwtCodec
from app.api.overview import (
    OverviewDataError,
    OverviewQueryService,
    OverviewRecords,
)
from app.core.config import Settings


NOW = datetime(2026, 7, 24, 2, 30, tzinfo=UTC)


def settings() -> Settings:
    return Settings(
        database_url=(
            "postgresql+asyncpg://tester:testpass@database:5432/testdb"
        ),
        redis_url="redis://cache:6379/3",
        secret_key="test-fernet-key",
        jwt_secret="test-jwt-secret-with-enough-entropy",
        mock_ad=True,
        mock_ad_users="viewer1:viewer:viewpass",
        _env_file=None,
    )


def alarm_row(
    guid: str,
    *,
    level: int = 1,
    event_time: datetime = NOW,
) -> dict[str, Any]:
    return {
        "guid": guid,
        "resource_id": "point-1",
        "resource_kind": "point",
        "occurred": True,
        "level": level,
        "event_type": 2,
        "content": "回风温度过高",
        "snapshot": "28.6",
        "event_time": event_time,
        "event_location": "华东园区/1号楼/机房301",
        "event_source": "1#精密空调",
        "masked": False,
        "silenced": False,
        "storm_merged": False,
        "dedup_count": 1,
        "dedup_parent_guid": None,
        "last_occur_at": event_time,
        "recovered": False,
        "recover_time": None,
        "recover_source": None,
        "acked": False,
        "ack_by": None,
        "ack_time": None,
        "ack_note": None,
        "manual_closed": False,
        "closed_by": None,
        "closed_time": None,
        "closed_note": None,
        "remind_count": 0,
        "ems_accept_time": None,
        "ems_confirm_time": None,
    }


@dataclass
class FakeOverviewRepository:
    records: OverviewRecords
    calls: list[tuple[datetime, datetime, set[str]]] = field(
        default_factory=list
    )

    async def load(
        self,
        *,
        window_start: datetime,
        window_end: datetime,
        stale_ids: set[str],
    ) -> OverviewRecords:
        self.calls.append((window_start, window_end, set(stale_ids)))
        return self.records


class FakeOverviewRedis:
    def __init__(self) -> None:
        self.exists_calls: list[str] = []
        self.get_calls: list[str] = []

    async def smembers(self, key: str) -> set[str]:
        assert key == "dcm:devices:data-stale"
        return {"ups-2"}

    async def exists(self, key: str) -> int:
        self.exists_calls.append(key)
        assert key == "dcm:ems:active_token"
        return 1

    async def get(self, key: str) -> str | None:
        self.get_calls.append(key)
        return {
            "dcm:ems:connected_since": (
                NOW - timedelta(hours=3)
            ).isoformat(),
            "dcm:ems:last_healthy_at": (
                NOW - timedelta(seconds=5)
            ).isoformat(),
        }[key]

    async def hgetall(self, key: str) -> dict[str, str]:
        if key == "dcm:collector:data-push":
            return {"last_at": (NOW - timedelta(seconds=8)).isoformat()}
        assert key == "dcm:collector:alarm-push"
        return {"last_at": (NOW - timedelta(seconds=18)).isoformat()}

    async def xlen(self, key: str) -> int:
        return {
            "dcm:ingress:data": 3,
            "dcm:ingress:alarm": 4,
        }[key]


@pytest.mark.asyncio
async def test_overview_snapshot_covers_fr101_to_fr105() -> None:
    records = OverviewRecords(
        devices=(
            {
                "resource_id": "ups-1",
                "name": "1#UPS",
                "device_type": "UPS",
                "comm_status": 1,
            },
            {
                "resource_id": "ups-2",
                "name": "2#UPS",
                "device_type": "UPS",
                "comm_status": 1,
            },
            {
                "resource_id": "ac-1",
                "name": "1#精密空调",
                "device_type": "精密空调",
                "comm_status": 0,
            },
            {
                "resource_id": "env-1",
                "name": "1#虚拟设备",
                "device_type": "虚拟设备",
                "comm_status": 1,
            },
            {
                "resource_id": "fire-1",
                "name": "1#烟感",
                "device_type": "烟感",
                "comm_status": 1,
            },
            {
                "resource_id": "door-1",
                "name": "1#门禁",
                "device_type": "门禁",
                "comm_status": 1,
            },
        ),
        alarm_by_level=(
            {"level": 1, "count": 2},
            {"level": 3, "count": 1},
        ),
        alarm_by_device_type=(
            {"device_type": "UPS", "count": 2},
            {"device_type": "精密空调", "count": 1},
        ),
        recent_alarms=(
            alarm_row("alarm-new"),
            alarm_row(
                "alarm-old",
                level=3,
                event_time=NOW - timedelta(minutes=10),
            ),
        ),
        trend=(
            {
                "bucket": NOW.replace(minute=0),
                "level": 1,
                "count": 2,
            },
            {
                "bucket": NOW.replace(minute=0),
                "level": 3,
                "count": 1,
            },
        ),
    )
    repository = FakeOverviewRepository(records)
    redis = FakeOverviewRedis()
    service = OverviewQueryService(
        repository=repository,
        redis=redis,
        wall_clock=lambda: NOW,
    )

    result = await service.snapshot()

    assert result["generated_at"] == NOW.isoformat()
    assert result["alarm_by_level"] == {
        "1": 2,
        "2": 0,
        "3": 1,
        "4": 0,
        "5": 0,
    }
    assert result["devices"] == {
        "total": 6,
        "online": 4,
        "offline": 2,
        "offline_list": ["1#精密空调", "2#UPS"],
    }
    subsystem = {
        item["name"]: item for item in result["subsystems"]
    }
    assert list(subsystem) == [
        "供配电",
        "制冷暖通",
        "环境动力",
        "消防",
        "安防",
    ]
    assert subsystem["供配电"] == {
        "name": "供配电",
        "en": "POWER",
        "abbr": "PWR",
        "health": 50,
        "devices": 2,
        "online": 1,
        "active_alarms": 2,
    }
    assert subsystem["制冷暖通"]["health"] == 0
    assert subsystem["环境动力"]["devices"] == 1
    assert result["link"] == {
        "online": True,
        "connected_since": (NOW - timedelta(hours=3)).isoformat(),
        "last_data_push_at": (NOW - timedelta(seconds=8)).isoformat(),
        "last_alarm_push_at": (NOW - timedelta(seconds=18)).isoformat(),
        "queue_backlog": 7,
    }
    assert [item["guid"] for item in result["recent_alarms"]] == [
        "alarm-new",
        "alarm-old",
    ]
    assert len(result["trend_24h"]) == 24
    assert result["trend_24h"][-1] == {
        "ts": int(NOW.replace(minute=0).timestamp()),
        "1": 2,
        "2": 0,
        "3": 1,
        "4": 0,
        "5": 0,
        "total": 3,
    }
    assert repository.calls == [
        (
            NOW.replace(minute=0) - timedelta(hours=23),
            NOW,
            {"ups-2"},
        )
    ]
    assert redis.exists_calls == ["dcm:ems:active_token"]
    assert "dcm:ems:active_token" not in redis.get_calls


@pytest.mark.asyncio
async def test_overview_does_not_report_an_expired_session_token_online() -> None:
    class StaleSessionRedis(FakeOverviewRedis):
        async def get(self, key: str) -> str | None:
            if key == "dcm:ems:last_healthy_at":
                return (NOW - timedelta(seconds=61)).isoformat()
            return await super().get(key)

    records = OverviewRecords(
        devices=(),
        alarm_by_level=(),
        alarm_by_device_type=(),
        recent_alarms=(),
        trend=(),
    )
    service = OverviewQueryService(
        repository=FakeOverviewRepository(records),
        redis=StaleSessionRedis(),
        wall_clock=lambda: NOW,
    )

    result = await service.snapshot()

    assert result["link"]["online"] is False
    assert result["link"]["connected_since"] is None


@pytest.mark.asyncio
async def test_overview_rejects_invalid_stored_timestamps() -> None:
    records = OverviewRecords(
        devices=(),
        alarm_by_level=(),
        alarm_by_device_type=(),
        recent_alarms=(
            alarm_row(
                "bad-time",
                event_time=datetime(2026, 7, 24, 2, 0),
            ),
        ),
        trend=(),
    )
    service = OverviewQueryService(
        repository=FakeOverviewRepository(records),
        redis=FakeOverviewRedis(),
        wall_clock=lambda: NOW,
    )

    with pytest.raises(OverviewDataError):
        await service.snapshot()


@dataclass
class FakeOverviewService:
    payload: dict[str, Any] | None = None
    error: Exception | None = None

    async def snapshot(self) -> dict[str, Any]:
        if self.error is not None:
            raise self.error
        assert self.payload is not None
        return self.payload


@pytest.mark.asyncio
async def test_overview_route_requires_jwt_and_hides_dependency_errors() -> None:
    codec = JwtCodec(
        secret="test-jwt-secret-with-enough-entropy",
        expire_hours=8,
        wall_clock=lambda: NOW,
    )
    token = codec.issue(
        AuthenticatedPrincipal(
            username="viewer1",
            display_name="Viewer 1",
            role="viewer",
        )
    )
    service = FakeOverviewService(payload={"generated_at": NOW.isoformat()})
    app = create_app(
        settings=settings(),
        overview_service=service,
        token_codec=codec,
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            unauthorized = await client.get("/api/v1/overview")
            authorized = await client.get(
                "/api/v1/overview",
                headers={"Authorization": f"Bearer {token}"},
            )
            service.error = RuntimeError("database secret")
            unavailable = await client.get(
                "/api/v1/overview",
                headers={"Authorization": f"Bearer {token}"},
            )

    assert unauthorized.status_code == 401
    assert authorized.status_code == 200
    assert authorized.json() == {"generated_at": NOW.isoformat()}
    assert unavailable.status_code == 503
    assert unavailable.json() == {
        "detail": "overview query unavailable"
    }
