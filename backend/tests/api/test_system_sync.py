from __future__ import annotations

from dataclasses import dataclass, field

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.application import create_app
from app.api.security import AuthenticatedPrincipal, require_admin
from app.collector.config_sync import SyncJobResult
from app.core.config import Settings


def settings() -> Settings:
    return Settings(
        database_url=(
            "postgresql+asyncpg://tester:testpass@database:5432/testdb"
        ),
        redis_url="redis://cache:6379/3",
        secret_key="test-fernet-key",
        jwt_secret="test-jwt-secret",
        _env_file=None,
    )


@dataclass
class FakeDispatcher:
    calls: list[str] = field(default_factory=list)

    async def dispatch(self) -> SyncJobResult:
        self.calls.append("dispatch")
        return SyncJobResult(
            id=73,
            trigger="manual",
            status="running",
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
    assert dispatcher.calls == ["dispatch"]
