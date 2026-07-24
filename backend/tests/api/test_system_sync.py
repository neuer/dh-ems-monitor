from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.application import create_app
from app.api.security import AuthenticatedPrincipal, require_admin
from app.collector.config_sync import SyncJobResult
from app.collector.backfill import (
    ActiveInitializationError,
    BackfillJob,
)
from app.core.config import Settings


def settings() -> Settings:
    return Settings(
        database_url=(
            "postgresql+asyncpg://tester:testpass@database:5432/testdb"
        ),
        redis_url="redis://cache:6379/3",
        secret_key="test-fernet-key",
        jwt_secret="test-jwt-secret-with-enough-entropy",
        mock_ad_users="tong:admin:devpass",
        _env_file=None,
    )


@dataclass
class FakeDispatcher:
    calls: list[tuple[str, str]] = field(default_factory=list)

    async def dispatch(
        self,
        *,
        username: str,
        client_ip: str,
    ) -> SyncJobResult:
        self.calls.append((username, client_ip))
        return SyncJobResult(
            id=73,
            trigger="manual",
            status="running",
        )


@dataclass
class FakeBackfillDispatcher:
    calls: list[tuple[object, ...]] = field(default_factory=list)

    async def dispatch_manual(
        self,
        *,
        username: str,
        kind: str,
        window_start: datetime,
        window_end: datetime,
        point_ids: list[str] | None,
    ) -> tuple[BackfillJob, ...]:
        self.calls.append(
            (
                "manual",
                username,
                kind,
                window_start,
                window_end,
                point_ids,
            )
        )
        return (
            BackfillJob(
                id=91,
                kind="data",
                window_start=window_start,
                window_end=window_end,
                status="queued",
                batches_done=0,
                trigger="manual",
            ),
        )

    async def dispatch_initialize(
        self,
        *,
        username: str,
        alarm_days: int,
        data_days: int,
    ) -> tuple[BackfillJob, ...]:
        self.calls.append(
            ("initialize", username, alarm_days, data_days)
        )
        end = datetime(2026, 7, 24, tzinfo=UTC)
        return (
            BackfillJob(
                id=92,
                kind="init_alarm",
                window_start=datetime(2026, 7, 23, tzinfo=UTC),
                window_end=end,
                status="queued",
                batches_done=0,
                trigger="deploy",
            ),
        )


@pytest.mark.asyncio
async def test_manual_sync_api_is_fail_closed_without_principal() -> None:
    dispatcher = FakeDispatcher()
    app = create_app(
        settings=settings(),
        sync_dispatcher=dispatcher,
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            response = await client.post("/api/v1/system/sync")

    assert response.status_code == 401
    assert dispatcher.calls == []


@pytest.mark.asyncio
async def test_authenticated_admin_can_enqueue_manual_sync() -> None:
    dispatcher = FakeDispatcher()
    app = create_app(
        settings=settings(),
        sync_dispatcher=dispatcher,
    )

    async def admin() -> AuthenticatedPrincipal:
        return AuthenticatedPrincipal(
            username="admin",
            role="admin",
        )

    app.dependency_overrides[require_admin] = admin

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            response = await client.post("/api/v1/system/sync")

    assert response.status_code == 200
    assert response.json() == {
        "id": 73,
        "trigger": "manual",
        "status": "running",
        "stats": None,
        "error": None,
    }
    assert dispatcher.calls == [("admin", "127.0.0.1")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "body"),
    [
        (
            "/api/v1/system/backfill",
            {
                "kind": "data",
                "window_start": "2026-07-20T00:00:00Z",
                "window_end": "2026-07-21T00:00:00Z",
            },
        ),
        (
            "/api/v1/system/initialize",
            {"alarm_days": 30, "data_days": 7},
        ),
    ],
)
async def test_backfill_apis_are_fail_closed_without_principal(
    path: str,
    body: dict[str, object],
) -> None:
    dispatcher = FakeBackfillDispatcher()
    app = create_app(
        settings=settings(),
        sync_dispatcher=FakeDispatcher(),
        backfill_dispatcher=dispatcher,
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            response = await client.post(path, json=body)

    assert response.status_code == 401
    assert dispatcher.calls == []


@pytest.mark.asyncio
async def test_admin_can_enqueue_manual_backfill() -> None:
    dispatcher = FakeBackfillDispatcher()
    app = create_app(
        settings=settings(),
        sync_dispatcher=FakeDispatcher(),
        backfill_dispatcher=dispatcher,
    )

    async def admin() -> AuthenticatedPrincipal:
        return AuthenticatedPrincipal(username="admin", role="admin")

    app.dependency_overrides[require_admin] = admin
    body = {
        "kind": "data",
        "window_start": "2026-07-20T00:00:00Z",
        "window_end": "2026-07-21T00:00:00Z",
        "point_ids": ["point-1"],
    }

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            response = await client.post(
                "/api/v1/system/backfill",
                json=body,
            )

    assert response.status_code == 202
    assert response.json() == [
        {
            "id": 91,
            "kind": "data",
            "window_start": "2026-07-20T00:00:00Z",
            "window_end": "2026-07-21T00:00:00Z",
            "status": "queued",
            "batches_done": 0,
            "trigger": "manual",
            "batches_total": None,
            "error": None,
        }
    ]
    assert dispatcher.calls == [
        (
            "manual",
            "admin",
            "data",
            datetime(2026, 7, 20, tzinfo=UTC),
            datetime(2026, 7, 21, tzinfo=UTC),
            ["point-1"],
        )
    ]


@pytest.mark.asyncio
async def test_admin_can_enqueue_initialization_with_defaults() -> None:
    dispatcher = FakeBackfillDispatcher()
    app = create_app(
        settings=settings(),
        sync_dispatcher=FakeDispatcher(),
        backfill_dispatcher=dispatcher,
    )

    async def admin() -> AuthenticatedPrincipal:
        return AuthenticatedPrincipal(username="admin", role="admin")

    app.dependency_overrides[require_admin] = admin

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            response = await client.post(
                "/api/v1/system/initialize",
                json={},
            )

    assert response.status_code == 202
    assert dispatcher.calls == [("initialize", "admin", 30, 7)]


@pytest.mark.asyncio
async def test_second_active_initialization_returns_conflict() -> None:
    class ConflictingDispatcher(FakeBackfillDispatcher):
        async def dispatch_initialize(
            self,
            *,
            username: str,
            alarm_days: int,
            data_days: int,
        ) -> tuple[BackfillJob, ...]:
            raise ActiveInitializationError("internal detail")

    app = create_app(
        settings=settings(),
        sync_dispatcher=FakeDispatcher(),
        backfill_dispatcher=ConflictingDispatcher(),
    )

    async def admin() -> AuthenticatedPrincipal:
        return AuthenticatedPrincipal(username="admin", role="admin")

    app.dependency_overrides[require_admin] = admin

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            response = await client.post(
                "/api/v1/system/initialize",
                json={},
            )

    assert response.status_code == 409
    assert response.json() == {
        "detail": "initialization plan is already active"
    }


@pytest.mark.asyncio
async def test_manual_backfill_rejects_naive_or_reversed_window() -> None:
    dispatcher = FakeBackfillDispatcher()
    app = create_app(
        settings=settings(),
        sync_dispatcher=FakeDispatcher(),
        backfill_dispatcher=dispatcher,
    )

    async def admin() -> AuthenticatedPrincipal:
        return AuthenticatedPrincipal(username="admin", role="admin")

    app.dependency_overrides[require_admin] = admin

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            naive = await client.post(
                "/api/v1/system/backfill",
                json={
                    "kind": "data",
                    "window_start": "2026-07-20T00:00:00",
                    "window_end": "2026-07-21T00:00:00",
                },
            )
            reversed_window = await client.post(
                "/api/v1/system/backfill",
                json={
                    "kind": "data",
                    "window_start": "2026-07-21T00:00:00Z",
                    "window_end": "2026-07-20T00:00:00Z",
                },
            )

    assert naive.status_code == 422
    assert reversed_window.status_code == 422
    assert dispatcher.calls == []
