from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.application import create_app
from app.api.auth import AuthenticatedPrincipal, JwtCodec
from app.api.bigscreen import (
    BigscreenDataError,
    BigscreenQueryService,
    BigscreenRecords,
)
from app.core.config import Settings


NOW = datetime(2026, 7, 26, 10, 0, tzinfo=UTC)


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


@dataclass
class FakeBigscreenRepository:
    records: BigscreenRecords
    calls: int = 0

    async def load(self) -> BigscreenRecords:
        self.calls += 1
        return self.records


class FakeRealtimeRedis:
    def __init__(self, values: dict[str, object]) -> None:
        self.values = values
        self.calls: list[tuple[str, tuple[str, ...]]] = []

    async def hmget(
        self,
        key: str,
        point_ids: list[str],
    ) -> list[object]:
        self.calls.append((key, tuple(point_ids)))
        return [self.values.get(point_id) for point_id in point_ids]


def realtime(
    value: str,
    saved_at: datetime,
) -> str:
    return json.dumps(
        {
            "value": value,
            "save_time": saved_at.timestamp(),
        }
    )


@pytest.mark.asyncio
async def test_bigscreen_snapshot_uses_actual_values_and_marks_stale() -> None:
    records = BigscreenRecords(
        room={
            "resource_id": "room-301",
            "name": "机房 301",
        },
        heat_points=(
            {
                "resource_id": "temp-1",
                "name": "温度",
                "device_name": "1#温湿度",
            },
            {
                "resource_id": "temp-2",
                "name": "回风温度",
                "device_name": "1#精密空调",
            },
            {
                "resource_id": "temp-3",
                "name": "温度",
                "device_name": "2#温湿度",
            },
        ),
        metric_points=(
            {
                "resource_id": "pue-1",
                "metric": "pue",
            },
            {
                "resource_id": "it-load-1",
                "metric": "it_load",
            },
            {
                "resource_id": "ups-load-1",
                "metric": "ups_load",
            },
            {
                "resource_id": "ups-load-2",
                "metric": "ups_load",
            },
        ),
    )
    redis = FakeRealtimeRedis(
        {
            "temp-1": realtime("23.4", NOW - timedelta(seconds=5)),
            "temp-2": realtime("29.1", NOW - timedelta(seconds=70)),
            "temp-3": realtime("NaN", NOW),
            "pue-1": realtime("1.32", NOW - timedelta(seconds=2)),
            "it-load-1": realtime("68", NOW - timedelta(seconds=4)),
            "ups-load-1": realtime("42", NOW - timedelta(seconds=3)),
            "ups-load-2": realtime("44", NOW - timedelta(seconds=6)),
        }
    )
    service = BigscreenQueryService(
        repository=FakeBigscreenRepository(records),
        redis=redis,
        wall_clock=lambda: NOW,
    )

    result = await service.snapshot()

    assert result["generated_at"] == NOW.isoformat()
    assert result["room"] == {
        "resource_id": "room-301",
        "name": "机房 301",
    }
    assert result["heatmap"] == [
        {
            "point_id": "temp-1",
            "name": "温度",
            "device_name": "1#温湿度",
            "value": 23.4,
            "save_time": (NOW - timedelta(seconds=5)).isoformat(),
            "stale": False,
        },
        {
            "point_id": "temp-2",
            "name": "回风温度",
            "device_name": "1#精密空调",
            "value": 29.1,
            "save_time": (NOW - timedelta(seconds=70)).isoformat(),
            "stale": True,
        },
        {
            "point_id": "temp-3",
            "name": "温度",
            "device_name": "2#温湿度",
            "value": None,
            "save_time": None,
            "stale": True,
        },
    ]
    assert result["kpis"] == {
        "pue": {
            "value": 1.32,
            "save_time": (NOW - timedelta(seconds=2)).isoformat(),
            "stale": False,
            "samples": 1,
        },
        "it_load": {
            "value": 68.0,
            "save_time": (NOW - timedelta(seconds=4)).isoformat(),
            "stale": False,
            "samples": 1,
        },
        "cold_aisle_temp": {
            "value": 23.4,
            "save_time": (NOW - timedelta(seconds=5)).isoformat(),
            "stale": False,
            "samples": 1,
        },
        "ups_load": {
            "value": 43.0,
            "save_time": (NOW - timedelta(seconds=6)).isoformat(),
            "stale": False,
            "samples": 2,
        },
    }
    assert redis.calls == [
        (
            "dcm:realtime:points",
            (
                "temp-1",
                "temp-2",
                "temp-3",
                "pue-1",
                "it-load-1",
                "ups-load-1",
                "ups-load-2",
            ),
        )
    ]


@pytest.mark.asyncio
async def test_bigscreen_snapshot_is_bounded_and_rejects_duplicate_points() -> None:
    duplicate = {
        "resource_id": "temp-1",
        "name": "温度",
        "device_name": "1#温湿度",
    }
    service = BigscreenQueryService(
        repository=FakeBigscreenRepository(
            BigscreenRecords(
                room={"resource_id": "room-301", "name": "机房 301"},
                heat_points=(duplicate, duplicate),
                metric_points=(),
            )
        ),
        redis=FakeRealtimeRedis({}),
        wall_clock=lambda: NOW,
    )

    with pytest.raises(BigscreenDataError, match="duplicate"):
        await service.snapshot()

    too_many = tuple(
        {
            "resource_id": f"temp-{index}",
            "name": "温度",
            "device_name": f"{index}#温湿度",
        }
        for index in range(61)
    )
    service = BigscreenQueryService(
        repository=FakeBigscreenRepository(
            BigscreenRecords(
                room={"resource_id": "room-301", "name": "机房 301"},
                heat_points=too_many,
                metric_points=(),
            )
        ),
        redis=FakeRealtimeRedis({}),
        wall_clock=lambda: NOW,
    )
    with pytest.raises(BigscreenDataError, match="heatmap"):
        await service.snapshot()


@dataclass
class FakeBigscreenService:
    payload: dict[str, Any] | None = None
    error: Exception | None = None

    async def snapshot(self) -> dict[str, Any]:
        if self.error is not None:
            raise self.error
        assert self.payload is not None
        return self.payload


@pytest.mark.asyncio
async def test_bigscreen_route_is_read_only_for_both_roles() -> None:
    codec = JwtCodec(
        secret="test-jwt-secret-with-enough-entropy",
        expire_hours=8,
        wall_clock=lambda: NOW,
    )
    viewer = codec.issue(
        AuthenticatedPrincipal(
            username="viewer1",
            display_name="Viewer 1",
            role="viewer",
        )
    )
    admin = codec.issue(
        AuthenticatedPrincipal(
            username="tong",
            display_name="Tong",
            role="admin",
        )
    )
    service = FakeBigscreenService(
        payload={
            "generated_at": NOW.isoformat(),
            "room": None,
            "heatmap": [],
            "kpis": {},
        }
    )
    app = create_app(
        settings=settings(),
        bigscreen_service=service,
        token_codec=codec,
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            unauthorized = await client.get("/api/v1/bigscreen")
            viewer_response = await client.get(
                "/api/v1/bigscreen",
                headers={"Authorization": f"Bearer {viewer}"},
            )
            admin_response = await client.get(
                "/api/v1/bigscreen",
                headers={"Authorization": f"Bearer {admin}"},
            )
            service.error = RuntimeError("database secret")
            unavailable = await client.get(
                "/api/v1/bigscreen",
                headers={"Authorization": f"Bearer {viewer}"},
            )

    assert unauthorized.status_code == 401
    assert viewer_response.status_code == 200
    assert admin_response.status_code == 200
    assert unavailable.status_code == 503
    assert unavailable.json() == {
        "detail": "bigscreen query unavailable"
    }
