from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from app.api.application import create_app
from app.api.auth import AuthenticatedPrincipal, JwtCodec
from app.core.config import Settings
from app.core.credentials import CredentialCipher
from app.services.webhook_security import WebhookTargetValidator
from app.services.webhooks import DatabaseWebhookEndpointService


NOW = datetime(2026, 7, 26, 8, 0, tzinfo=UTC)


def settings() -> Settings:
    return Settings(
        database_url=(
            "postgresql+asyncpg://tester:testpass@database:5432/testdb"
        ),
        redis_url="redis://cache:6379/3",
        secret_key=Fernet.generate_key().decode("ascii"),
        jwt_secret="test-jwt-secret-with-enough-entropy",
        mock_ad=True,
        mock_ad_users="viewer1:viewer:viewpass",
        _env_file=None,
    )


def bearer(codec: JwtCodec, *, role: str) -> dict[str, str]:
    token = codec.issue(
        AuthenticatedPrincipal(
            username="tong" if role == "admin" else "viewer1",
            display_name="Test User",
            role=role,
        )
    )
    return {"Authorization": f"Bearer {token}"}


def endpoint_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": 7,
        "name": "SOC",
        "url": "http://soc.internal:8080/events",
        "secret_configured": True,
        "enabled": True,
        "level_filter": [1, 2, 3],
        "event_filter": ["occur", "recover", "ack"],
        "fail_count": 0,
        "disabled_note": None,
        "created_at": NOW.isoformat(),
        "updated_at": NOW.isoformat(),
    }
    payload.update(overrides)
    return payload


@dataclass
class FakeWebhookService:
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    async def list(self) -> list[dict[str, Any]]:
        self.calls.append(("list", {}))
        return [endpoint_payload()]

    async def create(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("create", kwargs))
        return endpoint_payload()

    async def update(
        self,
        endpoint_id: int,
        **kwargs: Any,
    ) -> dict[str, Any]:
        self.calls.append(
            ("update", {"endpoint_id": endpoint_id, **kwargs})
        )
        return endpoint_payload(name=kwargs["name"])

    async def delete(
        self,
        endpoint_id: int,
        **kwargs: Any,
    ) -> dict[str, bool]:
        self.calls.append(
            ("delete", {"endpoint_id": endpoint_id, **kwargs})
        )
        return {"ok": True}

    async def test(
        self,
        endpoint_id: int,
        **kwargs: Any,
    ) -> dict[str, Any]:
        self.calls.append(
            ("test", {"endpoint_id": endpoint_id, **kwargs})
        )
        return {
            "id": 19,
            "endpoint_id": endpoint_id,
            "alarm_guid": None,
            "event": "test",
            "status": "sent",
            "attempt": 1,
            "next_attempt_at": None,
            "http_code": 204,
            "cost_ms": 20,
            "error": None,
            "created_at": NOW.isoformat(),
            "updated_at": NOW.isoformat(),
        }

    async def deliveries(
        self,
        endpoint_id: int,
        *,
        page: int,
        page_size: int,
    ) -> dict[str, Any]:
        self.calls.append(
            (
                "deliveries",
                {
                    "endpoint_id": endpoint_id,
                    "page": page,
                    "page_size": page_size,
                },
            )
        )
        return {
            "total": 0,
            "page": page,
            "page_size": page_size,
            "items": [],
        }


@pytest.mark.asyncio
async def test_webhook_routes_are_admin_only_and_never_return_secret() -> None:
    resolved_settings = settings()
    codec = JwtCodec(
        secret=resolved_settings.jwt_secret.get_secret_value(),
        expire_hours=8,
        wall_clock=lambda: NOW,
    )
    service = FakeWebhookService()
    app = create_app(
        settings=resolved_settings,
        token_codec=codec,
        webhook_service=service,
    )
    transport = ASGITransport(app=app, client=("192.0.2.44", 1234))
    create_body = {
        "name": "SOC",
        "url": "http://soc.internal:8080/events",
        "secret": "0123456789abcdef",
        "enabled": True,
        "level_filter": [1, 2, 3],
        "event_filter": ["occur", "recover", "ack"],
    }

    async with AsyncClient(
        transport=transport,
        base_url="http://testserver",
    ) as client:
        assert (
            await client.get(
                "/api/v1/webhooks",
                headers=bearer(codec, role="viewer"),
            )
        ).status_code == 403
        created = await client.post(
            "/api/v1/webhooks",
            headers=bearer(codec, role="admin"),
            json=create_body,
        )
        listed = await client.get(
            "/api/v1/webhooks",
            headers=bearer(codec, role="admin"),
        )
        updated = await client.put(
            "/api/v1/webhooks/7",
            headers=bearer(codec, role="admin"),
            json={
                key: value
                for key, value in create_body.items()
                if key != "secret"
            },
        )
        tested = await client.post(
            "/api/v1/webhooks/7/test",
            headers=bearer(codec, role="admin"),
        )
        deliveries = await client.get(
            "/api/v1/webhooks/7/deliveries?page=2&page_size=10",
            headers=bearer(codec, role="admin"),
        )
        deleted = await client.delete(
            "/api/v1/webhooks/7",
            headers=bearer(codec, role="admin"),
        )

    assert created.status_code == 201
    assert '"secret":' not in created.text
    assert "0123456789abcdef" not in created.text
    assert listed.status_code == 200
    assert '"secret":' not in listed.text
    assert updated.status_code == 200
    update_call = next(
        call for call in service.calls if call[0] == "update"
    )
    assert update_call[1]["secret"] is None
    assert tested.status_code == 200
    assert deliveries.json()["page"] == 2
    assert deleted.json() == {"ok": True}
    create_call = next(call for call in service.calls if call[0] == "create")
    assert create_call[1]["username"] == "tong"
    assert create_call[1]["client_ip"] == "192.0.2.44"
    assert create_call[1]["secret"].get_secret_value() == (
        "0123456789abcdef"
    )


@pytest.mark.asyncio
async def test_webhook_request_rejects_duplicate_filters_and_blank_secret() -> None:
    resolved_settings = settings()
    codec = JwtCodec(
        secret=resolved_settings.jwt_secret.get_secret_value(),
        expire_hours=8,
        wall_clock=lambda: NOW,
    )
    service = FakeWebhookService()
    app = create_app(
        settings=resolved_settings,
        token_codec=codec,
        webhook_service=service,
    )
    transport = ASGITransport(app=app)

    async with AsyncClient(
        transport=transport,
        base_url="http://testserver",
    ) as client:
        response = await client.post(
            "/api/v1/webhooks",
            headers=bearer(codec, role="admin"),
            json={
                "name": "SOC",
                "url": "http://soc.internal:8080/events",
                "secret": "  ",
                "level_filter": [1, 1],
                "event_filter": ["occur", "occur"],
            },
        )

    assert response.status_code == 422
    assert service.calls == []
    assert "  " not in response.text


class FakeResult:
    def __init__(
        self,
        rows: list[Mapping[str, Any]] | None = None,
    ) -> None:
        self.rows = list(rows or [])
        self.rowcount = len(self.rows)

    def mappings(self) -> FakeResult:
        return self

    def one_or_none(self) -> Mapping[str, Any] | None:
        if not self.rows:
            return None
        assert len(self.rows) == 1
        return self.rows[0]

    def all(self) -> list[Mapping[str, Any]]:
        return self.rows


@dataclass
class EndpointSession:
    results: list[FakeResult]
    calls: list[tuple[str, Any]] = field(default_factory=list)
    committed: bool = False

    async def execute(
        self,
        statement: object,
        params: Any = None,
    ) -> FakeResult:
        self.calls.append((str(statement), params))
        assert self.results
        return self.results.pop(0)

    async def commit(self) -> None:
        self.committed = True


class EndpointDatabase:
    def __init__(self, session: EndpointSession) -> None:
        self.session_value = session

    @asynccontextmanager
    async def session(self) -> AsyncIterator[EndpointSession]:
        yield self.session_value


@dataclass
class StaticResolver:
    calls: list[tuple[str, int]] = field(default_factory=list)

    async def __call__(self, host: str, port: int) -> tuple[str, ...]:
        self.calls.append((host, port))
        return ("10.2.3.4",)


@pytest.mark.asyncio
async def test_database_create_validates_encrypts_and_audits_without_secret() -> (
    None
):
    credential_cipher = CredentialCipher(
        SecretStr(Fernet.generate_key().decode("ascii"))
    )
    inserted = {
        "id": 7,
        "name": "SOC",
        "url": "http://soc.internal:8080/events",
        "enabled": True,
        "level_filter": [1, 2, 3],
        "event_filter": ["occur", "recover", "ack"],
        "fail_count": 0,
        "disabled_note": None,
        "created_at": NOW,
        "updated_at": NOW,
    }
    session = EndpointSession(
        [
            FakeResult(
                [
                    {
                        "value": {
                            "allowed_cidrs": ["10.0.0.0/8"],
                            "allowed_ports": [8080],
                        }
                    }
                ]
            ),
            FakeResult([inserted]),
            FakeResult(),
        ]
    )
    resolver = StaticResolver()
    service = DatabaseWebhookEndpointService(
        database=EndpointDatabase(session),
        cipher=credential_cipher,
        validator=WebhookTargetValidator(resolver=resolver),
        wall_clock=lambda: NOW,
    )

    response = await service.create(
        name="SOC",
        url="http://soc.internal:8080/events",
        secret=SecretStr("0123456789abcdef"),
        enabled=True,
        level_filter=[1, 2, 3],
        event_filter=["occur", "recover", "ack"],
        username="tong",
        client_ip="192.0.2.44",
    )

    assert response == {
        **inserted,
        "secret_configured": True,
    }
    assert resolver.calls == [("soc.internal", 8080)]
    assert session.committed is True
    insert_sql, insert_params = session.calls[1]
    assert "INSERT INTO webhook_endpoints" in insert_sql
    assert insert_params["secret_enc"] != "0123456789abcdef"
    assert (
        credential_cipher.decrypt(
            insert_params["secret_enc"]
        ).get_secret_value()
        == "0123456789abcdef"
    )
    audit_sql, audit_params = session.calls[2]
    assert "INSERT INTO audit_logs" in audit_sql
    assert "secret" not in str(audit_params).lower()
    assert "0123456789abcdef" not in str(session.calls)
