from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient

import app.api.application as application_module
from app.api.application import create_app
from app.api.auth import AuthenticatedPrincipal, JwtCodec
from app.core.config import Settings
from app.services.notification_config import (
    InvalidNotificationConfigError,
    NotificationConfigConflictError,
    NotificationConfigNotFoundError,
)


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


@pytest.mark.asyncio
async def test_notification_service_dependency_failure_is_safe_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class BrokenFactory:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def load(self) -> Any:
            raise RuntimeError("database DSN and provider response")

    monkeypatch.setattr(
        application_module,
        "NotificationAdapterFactory",
        BrokenFactory,
    )
    app = SimpleNamespace(
        state=SimpleNamespace(
            notification_service=None,
            notification_service_lock=application_module.asyncio.Lock(),
            notification_adapters=None,
            settings=settings(),
            redis=object(),
            database=object(),
        )
    )

    with pytest.raises(HTTPException) as captured:
        await application_module._notification_service(app)

    assert captured.value.status_code == 503
    assert captured.value.detail == "notification service unavailable"


def bearer(codec: JwtCodec, *, role: str) -> dict[str, str]:
    token = codec.issue(
        AuthenticatedPrincipal(
            username="tong" if role == "admin" else "viewer1",
            display_name="Test User",
            role=role,
        )
    )
    return {"Authorization": f"Bearer {token}"}


MATRIX = [
    {
        "level": level,
        "voice": level <= 2,
        "sms": level <= 3,
        "wecom": True,
        "email": level <= 4,
        "group_id": 1,
    }
    for level in range(1, 6)
]
GROUP = {
    "id": 1,
    "name": "动环运维组",
    "members": [
        {
            "id": 7,
            "name": "张三",
            "phone": "13800138000",
            "email": "zhangsan@example.com",
            "wecom": "zhangsan",
            "enabled": True,
        }
    ],
}
GROUP_INPUT = {
    "name": GROUP["name"],
    "members": [
        {
            key: value
            for key, value in GROUP["members"][0].items()
            if key != "id"
        }
    ],
}
LOG = {
    "id": 19,
    "alarm_guid": None,
    "alarm_content": None,
    "kind": "test",
    "channel": "wecom",
    "receiver": "zhangsan",
    "status": "sent",
    "attempt": 1,
    "next_attempt_at": None,
    "sent_at": NOW.isoformat(),
    "error": None,
    "detail": "fake",
    "cost_ms": 1,
    "created_at": NOW.isoformat(),
}


@dataclass
class FakeNotificationService:
    error: Exception | None = None
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def _record(self, name: str, values: dict[str, Any]) -> None:
        self.calls.append((name, values))
        if self.error is not None:
            raise self.error

    async def matrix(self) -> list[dict[str, Any]]:
        self._record("matrix", {})
        return MATRIX

    async def update_matrix(self, rows: list[dict[str, Any]], **kwargs: Any):
        self._record("update_matrix", {"rows": rows, **kwargs})
        return rows

    async def groups(self) -> list[dict[str, Any]]:
        self._record("groups", {})
        return [GROUP]

    async def create_group(self, **kwargs: Any) -> dict[str, Any]:
        self._record("create_group", kwargs)
        return GROUP

    async def update_group(
        self,
        group_id: int,
        **kwargs: Any,
    ) -> dict[str, Any]:
        self._record("update_group", {"group_id": group_id, **kwargs})
        return GROUP

    async def delete_group(
        self,
        group_id: int,
        **kwargs: Any,
    ) -> dict[str, bool]:
        self._record("delete_group", {"group_id": group_id, **kwargs})
        return {"ok": True}

    async def logs(self, **kwargs: Any) -> dict[str, Any]:
        self._record("logs", kwargs)
        return {
            "total": 1,
            "page": kwargs["page"],
            "page_size": kwargs["page_size"],
            "items": [LOG],
        }

    async def template_preview(self, *, level: int) -> dict[str, Any]:
        self._record("template_preview", {"level": level})
        return {
            "level": level,
            "alarm": "[动环监控] 2级告警\n位置：园区A/机房301",
            "remind": "[动环监控] 2级未确认重复提醒",
            "recover": "[动环监控] 2级告警已恢复",
            "storm_summary": "[动环监控] 风暴汇总（52 条）",
        }

    async def test(self, **kwargs: Any) -> dict[str, Any]:
        self._record("test", kwargs)
        return LOG


@pytest.mark.asyncio
async def test_notification_routes_enforce_roles_and_forward_identity() -> None:
    resolved_settings = settings()
    codec = JwtCodec(
        secret=resolved_settings.jwt_secret.get_secret_value(),
        expire_hours=8,
        wall_clock=lambda: NOW,
    )
    service = FakeNotificationService()
    app = create_app(
        settings=resolved_settings,
        token_codec=codec,
        notification_service=service,
    )
    transport = ASGITransport(app=app, client=("192.0.2.44", 1234))

    async with AsyncClient(
        transport=transport,
        base_url="http://testserver",
    ) as client:
        viewer = bearer(codec, role="viewer")
        admin = bearer(codec, role="admin")
        assert (
            await client.get("/api/v1/notify/matrix", headers=viewer)
        ).status_code == 403
        assert (
            await client.get("/api/v1/notify/groups", headers=viewer)
        ).status_code == 403
        logs = await client.get(
            "/api/v1/notify/logs"
            "?channel=wecom&status=sent&kind=test&q=zhang&page=2&page_size=10",
            headers=viewer,
        )
        matrix = await client.get("/api/v1/notify/matrix", headers=admin)
        groups = await client.get("/api/v1/notify/groups", headers=admin)
        preview = await client.get(
            "/api/v1/notify/template-preview?level=2",
            headers=admin,
        )
        updated = await client.put(
            "/api/v1/notify/matrix",
            headers=admin,
            json=MATRIX,
        )
        created = await client.post(
            "/api/v1/notify/groups",
            headers=admin,
            json=GROUP_INPUT,
        )
        changed = await client.put(
            "/api/v1/notify/groups/1",
            headers=admin,
            json=GROUP_INPUT,
        )
        tested = await client.post(
            "/api/v1/notify/test",
            headers=admin,
            json={
                "channel": "wecom",
                "member_id": 7,
                "text": "动环通知渠道测试",
            },
        )
        deleted = await client.delete(
            "/api/v1/notify/groups/1",
            headers=admin,
        )

    assert logs.status_code == 200
    assert logs.json()["items"][0]["receiver"] == "zhangsan"
    assert "text" not in logs.text
    assert matrix.json() == MATRIX
    assert groups.json() == [GROUP]
    assert preview.json()["level"] == 2
    assert updated.json() == MATRIX
    assert created.status_code == 201
    assert changed.status_code == 200
    assert tested.json()["kind"] == "test"
    assert "text" not in tested.text
    assert deleted.json() == {"ok": True}

    update_call = next(
        values
        for name, values in service.calls
        if name == "update_matrix"
    )
    assert update_call["username"] == "tong"
    assert update_call["client_ip"] == "192.0.2.44"
    log_call = next(
        values for name, values in service.calls if name == "logs"
    )
    assert log_call == {
        "channel": "wecom",
        "status": "sent",
        "kind": "test",
        "q": "zhang",
        "page": 2,
        "page_size": 10,
    }
    test_call = next(
        values for name, values in service.calls if name == "test"
    )
    assert test_call["member_id"] == 7
    assert test_call["username"] == "tong"
    assert test_call["client_ip"] == "192.0.2.44"


@pytest.mark.asyncio
async def test_notification_requests_reject_partial_matrix_and_unsafe_test() -> (
    None
):
    resolved_settings = settings()
    codec = JwtCodec(
        secret=resolved_settings.jwt_secret.get_secret_value(),
        expire_hours=8,
        wall_clock=lambda: NOW,
    )
    service = FakeNotificationService()
    app = create_app(
        settings=resolved_settings,
        token_codec=codec,
        notification_service=service,
    )
    transport = ASGITransport(app=app)
    admin = bearer(codec, role="admin")

    async with AsyncClient(
        transport=transport,
        base_url="http://testserver",
    ) as client:
        partial = await client.put(
            "/api/v1/notify/matrix",
            headers=admin,
            json=MATRIX[:4],
        )
        duplicate = await client.put(
            "/api/v1/notify/matrix",
            headers=admin,
            json=[MATRIX[0], *MATRIX[:4]],
        )
        no_contact = await client.post(
            "/api/v1/notify/groups",
            headers=admin,
            json={
                "name": "空组",
                "members": [
                    {
                        "name": "无联系方式",
                        "phone": None,
                        "email": None,
                        "wecom": None,
                        "enabled": True,
                    }
                ],
            },
        )
        unsafe = await client.post(
            "/api/v1/notify/test",
            headers=admin,
            json={
                "channel": "wecom",
                "member_id": 7,
                "text": "请访问 https://example.com",
            },
        )

    assert partial.status_code == 422
    assert duplicate.status_code == 422
    assert no_contact.status_code == 422
    assert unsafe.status_code == 422
    assert service.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (NotificationConfigNotFoundError(), 404),
        (NotificationConfigConflictError(), 409),
        (InvalidNotificationConfigError(), 422),
        (RuntimeError("database details"), 503),
    ],
)
async def test_notification_errors_are_mapped_without_internal_details(
    error: Exception,
    expected: int,
) -> None:
    resolved_settings = settings()
    codec = JwtCodec(
        secret=resolved_settings.jwt_secret.get_secret_value(),
        expire_hours=8,
        wall_clock=lambda: NOW,
    )
    app = create_app(
        settings=resolved_settings,
        token_codec=codec,
        notification_service=FakeNotificationService(error=error),
    )
    transport = ASGITransport(app=app)

    async with AsyncClient(
        transport=transport,
        base_url="http://testserver",
    ) as client:
        response = await client.get(
            "/api/v1/notify/matrix",
            headers=bearer(codec, role="admin"),
        )

    assert response.status_code == expected
    assert "database details" not in response.text
