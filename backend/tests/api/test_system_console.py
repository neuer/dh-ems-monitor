from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from app.api.application import create_app
from app.api.security import (
    AuthenticatedPrincipal,
    require_admin,
    require_authenticated,
)
from app.core.config import Settings
from app.core.credentials import CredentialCipher
from app.collector.token_store import RedisTokenStore
from app.services.system_console import (
    DatabaseSystemConsoleRepository,
    InvalidSystemRequestError,
    SystemConsoleService,
    SystemDataError,
    merge_system_settings,
    public_system_settings,
)


NOW = datetime(2026, 7, 26, 8, 0, tzinfo=UTC)


def settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": (
            "postgresql+asyncpg://tester:testpass@database:5432/testdb"
        ),
        "redis_url": "redis://cache:6379/3",
        "secret_key": Fernet.generate_key().decode(),
        "jwt_secret": "test-jwt-secret-with-enough-entropy",
        "mock_ad_users": "tong:admin:devpass,viewer1:viewer:devpass",
    }
    values.update(overrides)
    return Settings(
        **values,
        _env_file=None,
    )


def stored_settings(cipher: CredentialCipher) -> dict[str, dict[str, Any]]:
    return {
        "ems": {
            "base_url": "http://mock-ems:9000",
            "username": "admin",
            "password_enc": cipher.encrypt(
                SecretStr("mockpass")
            ),
            "version": "20170714124155",
            "recv_host": "collector",
            "recv_port": 8800,
            "allowed_sources": ["172.18.0.2"],
            "trusted_proxies": [],
        },
        "heartbeat": {"interval_s": 15, "fail_threshold": 2},
        "debounce": {"window_min": 5},
        "storm": {
            "global_per_min": 50,
            "device_per_min": 10,
            "summary_interval_min": 5,
        },
        "remind": {"levels": [1, 2], "interval_min": 30},
        "recover_notice": {
            "enabled": True,
            "levels": [1, 2, 3],
            "channels": ["wecom"],
        },
        "freshness": {"data_stall_alarm_s": 60},
        "backfill": {
            "batch_points": 100,
            "batch_gap_s": 2,
            "init_data_days": 7,
            "init_alarm_days": 30,
        },
        "reconcile": {"daily_at": "02:30"},
        "voice": {"provider": "none", "fallback": "sms"},
        "webhook": {
            "allowed_cidrs": ["10.0.0.0/8"],
            "allowed_ports": [80, 443],
        },
        "wecom": {
            "mode": "group_robot",
            "webhook_url": cipher.encrypt(
                SecretStr(
                    "https://qyapi.weixin.qq.com/cgi-bin/webhook/send"
                    "?key=wecom-secret"
                )
            ),
        },
        "smtp": {
            "host": "smtp.internal",
            "port": 465,
            "user": "dcm",
            "password_enc": cipher.encrypt(SecretStr("smtp-secret")),
            "from": "dcm@example.com",
        },
        "sms": {
            "base_url": "http://sms.internal:8080/send",
            "app_key": "dcm",
            "app_secret_enc": cipher.encrypt(
                SecretStr("sms-secret")
            ),
        },
    }


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, Any] = {
            "dcm:ems:active_token": "must-never-leak",
            "dcm:ems:connected_since": "2026-07-26T07:00:00+00:00",
            "dcm:ems:last_healthy_at": "2026-07-26T07:59:55+00:00",
            "dcm:ems:heartbeat-streak": "241",
            "dcm:collector:freshness-state": "healthy",
            "dcm:backup:last-success-at": "2026-07-26T01:00:00+00:00",
        }
        self.hashes: dict[str, dict[str, Any]] = {
            "dcm:collector:data-push": {
                "last_at": "2026-07-26T07:59:58+00:00",
                "period": str(int(NOW.timestamp()) - 3),
                "pages": "4",
            },
            "dcm:collector:alarm-push": {
                "last_at": "2026-07-26T07:59:50+00:00",
                "items": "2",
            },
            "dcm:collector:reconcile-status": {
                "status": "success",
                "last_at": "2026-07-26T02:30:04+00:00",
                "fixed": "3",
                "trigger": "schedule",
            },
        }
        self.streams = {
            "dcm:ingress:data": 7,
            "dcm:ingress:alarm": 2,
        }

    async def exists(self, key: str) -> int:
        return int(key in self.values)

    async def get(self, key: str) -> Any:
        return self.values.get(key)

    async def hgetall(self, key: str) -> dict[str, Any]:
        return self.hashes.get(key, {})

    async def xlen(self, key: str) -> int:
        return self.streams.get(key, 0)


@dataclass
class FakeRepository:
    settings_payload: dict[str, dict[str, Any]]
    health_calls: list[tuple[datetime, datetime]] = field(
        default_factory=list
    )
    job_calls: list[str] = field(default_factory=list)
    update_calls: list[dict[str, Any]] = field(default_factory=list)
    audit_calls: list[dict[str, Any]] = field(default_factory=list)

    async def health_facts(
        self,
        *,
        day_start: datetime,
        now: datetime,
    ) -> dict[str, Any]:
        self.health_calls.append((day_start, now))
        return {
            "rows_today": 120_045,
            "today_occur": 14,
            "today_recover": 9,
            "rate_per_s": 18.75,
            "storm_active": False,
            "credentials_ok": True,
            "channels_ok": False,
            "webhooks_ok": True,
            "heartbeat": {"interval_s": 15, "fail_threshold": 2},
        }

    async def jobs(self, *, kind: str) -> dict[str, list[dict[str, Any]]]:
        self.job_calls.append(kind)
        return {
            "sync": [
                {
                    "id": 5,
                    "trigger": "manual",
                    "started_at": NOW - timedelta(minutes=2),
                    "ended_at": NOW - timedelta(minutes=1),
                    "status": "success",
                    "stats": {"added": 1},
                    "error": None,
                }
            ],
            "backfill": [
                {
                    "id": 8,
                    "kind": "data",
                    "window_start": NOW - timedelta(days=1),
                    "window_end": NOW,
                    "status": "running",
                    "batches_total": 10,
                    "batches_done": 4,
                    "trigger": "manual",
                    "error": None,
                    "created_at": NOW - timedelta(minutes=3),
                    "ended_at": None,
                }
            ],
        }

    async def load_settings(self) -> dict[str, dict[str, Any]]:
        return self.settings_payload

    async def update_settings(
        self,
        *,
        patch: dict[str, Any],
        username: str,
        client_ip: str,
        cipher: CredentialCipher,
    ) -> dict[str, dict[str, Any]]:
        self.update_calls.append(
            {
                "patch": patch,
                "username": username,
                "client_ip": client_ip,
            }
        )
        self.settings_payload = merge_system_settings(
            self.settings_payload,
            patch,
            cipher,
        )
        return self.settings_payload

    async def audit(
        self,
        **kwargs: Any,
    ) -> dict[str, Any]:
        self.audit_calls.append(kwargs)
        return {
            "page": kwargs["page"],
            "page_size": kwargs["page_size"],
            "total": 1,
            "items": [
                {
                    "id": 91,
                    "created_at": NOW,
                    "username": "tong",
                    "action": "config_change",
                    "object_type": "webhook_endpoint",
                    "object_id": "ems",
                    "before": {
                        "username": "admin",
                        "password_enc": "ciphertext",
                        "url": "https://hooks.example.invalid/private",
                    },
                    "after": {
                        "username": "operator",
                        "nested": {"token": "opaque"},
                    },
                    "client_ip": "192.0.2.8",
                }
            ],
        }


@pytest.mark.asyncio
async def test_health_aggregates_runtime_facts_without_token_or_secret() -> None:
    resolved = settings()
    cipher = CredentialCipher(resolved.secret_key)
    repository = FakeRepository(stored_settings(cipher))
    service = SystemConsoleService(
        repository=repository,
        redis=FakeRedis(),
        cipher=cipher,
        disk_usage=lambda _path: SimpleNamespace(
            total=1_000,
            used=437,
            free=563,
        ),
        disk_path=Path("/var/lib/dcm/exports"),
        wall_clock=lambda: NOW,
    )

    payload = await service.health()

    assert payload["ems_session"] == {
        "online": True,
        "connected_since": "2026-07-26T07:00:00+00:00",
        "last_heartbeat_at": "2026-07-26T07:59:55+00:00",
        "heartbeat_streak": 241,
        "token_refreshed_at": "2026-07-26T07:00:00+00:00",
    }
    assert payload["data_push"] == {
        "last_at": "2026-07-26T07:59:58+00:00",
        "period": int(NOW.timestamp()) - 3,
        "pages": 4,
        "latency_ms": 1_000,
        "rows_today": 120_045,
        "stalled": False,
    }
    assert payload["alarm_push"]["today_occur"] == 14
    assert payload["alarm_push"]["today_recover"] == 9
    assert payload["reconcile"]["fixed"] == 3
    assert payload["queue"] == {
        "backlog": 9,
        "peak_today": 9,
        "rate_per_s": 18.75,
    }
    assert payload["selfmon"] == {
        "credentials_ok": True,
        "channels_ok": False,
        "webhooks_ok": True,
        "disk_used_pct": 43.7,
        "last_backup_at": "2026-07-26T01:00:00+00:00",
    }
    assert "must-never-leak" not in repr(payload)
    assert "token" not in payload["ems_session"]
    assert repository.health_calls == [
        (datetime(2026, 7, 25, 16, tzinfo=UTC), NOW)
    ]


@pytest.mark.asyncio
async def test_health_fails_closed_on_malformed_runtime_state() -> None:
    resolved = settings()
    cipher = CredentialCipher(resolved.secret_key)
    redis = FakeRedis()
    redis.values["dcm:ems:last_healthy_at"] = "not-a-date"
    service = SystemConsoleService(
        repository=FakeRepository(stored_settings(cipher)),
        redis=redis,
        cipher=cipher,
        disk_usage=lambda _path: SimpleNamespace(
            total=1_000,
            used=437,
            free=563,
        ),
        disk_path=Path("/var/lib/dcm/exports"),
        wall_clock=lambda: NOW,
    )

    with pytest.raises(SystemDataError):
        await service.health()


@pytest.mark.asyncio
async def test_health_records_the_observed_daily_queue_peak_best_effort() -> None:
    class QueuePeakRedis(FakeRedis):
        def __init__(self) -> None:
            super().__init__()
            self.evals: list[tuple[str, int, str, int, int]] = []

        async def eval(
            self,
            script: str,
            key_count: int,
            key: str,
            backlog: int,
            ttl: int,
        ) -> int:
            self.evals.append((script, key_count, key, backlog, ttl))
            current = int(self.values.get(key, 0))
            observed = max(current, backlog)
            self.values[key] = str(observed)
            return observed

    resolved = settings()
    cipher = CredentialCipher(resolved.secret_key)
    redis = QueuePeakRedis()
    service = SystemConsoleService(
        repository=FakeRepository(stored_settings(cipher)),
        redis=redis,
        cipher=cipher,
        disk_usage=lambda _path: SimpleNamespace(
            total=1_000,
            used=437,
            free=563,
        ),
        disk_path=Path("/var/lib/dcm/exports"),
        wall_clock=lambda: NOW,
    )

    first = await service.health()
    redis.streams = {"dcm:ingress:data": 0, "dcm:ingress:alarm": 0}
    second = await service.health()

    assert first["queue"]["peak_today"] == 9
    assert second["queue"]["peak_today"] == 9
    assert redis.evals[0][1:] == (
        1,
        "dcm:system:queue-peak:2026-07-26",
        9,
        28_800,
    )


@pytest.mark.asyncio
async def test_token_store_tracks_consecutive_healthy_checkpoints() -> None:
    class TokenRedis:
        def __init__(self) -> None:
            self.values: dict[str, str] = {}

        async def get(self, key: str) -> str | None:
            return self.values.get(key)

        async def set(self, key: str, value: str) -> None:
            self.values[key] = str(value)

        async def delete(self, key: str) -> None:
            self.values.pop(key, None)

    redis = TokenRedis()
    store = RedisTokenStore(redis)
    await store.set("opaque")
    await store.set_checkpoint(NOW - timedelta(seconds=15))
    await store.set_checkpoint(NOW)

    assert redis.values["dcm:ems:heartbeat-streak"] == "2"
    await store.clear()
    assert "dcm:ems:heartbeat-streak" not in redis.values
    assert await store.get_checkpoint() == NOW


def test_settings_are_strict_and_credentials_are_write_only() -> None:
    resolved = settings()
    cipher = CredentialCipher(resolved.secret_key)
    original = stored_settings(cipher)

    public = public_system_settings(original)
    assert public["ems"]["password_configured"] is True
    assert public["wecom"]["webhook_configured"] is True
    assert public["smtp"]["password_configured"] is True
    assert public["sms"]["app_secret_configured"] is True
    assert "password_enc" not in repr(public)
    assert "wecom-secret" not in repr(public)
    assert "smtp-secret" not in repr(public)
    assert "sms-secret" not in repr(public)
    updated = merge_system_settings(
        original,
        {
            "ems": {
                "username": "operator",
                "password": "new-secret",
            },
            "debounce": {"window_min": 8},
            "wecom": {
                "webhook_url": (
                    "https://qyapi.weixin.qq.com/cgi-bin/webhook/send"
                    "?key=changed-wecom"
                )
            },
            "smtp": {"password": "changed-smtp"},
            "sms": {"app_secret": "changed-sms"},
        },
        cipher,
    )

    assert updated["ems"]["username"] == "operator"
    assert updated["ems"]["password_enc"] != original["ems"]["password_enc"]
    assert cipher.decrypt(updated["ems"]["password_enc"]).get_secret_value() == (
        "new-secret"
    )
    assert updated["debounce"] == {"window_min": 8}
    assert cipher.decrypt(
        updated["wecom"]["webhook_url"]
    ).get_secret_value().endswith("changed-wecom")
    assert cipher.decrypt(
        updated["smtp"]["password_enc"]
    ).get_secret_value() == "changed-smtp"
    assert cipher.decrypt(
        updated["sms"]["app_secret_enc"]
    ).get_secret_value() == "changed-sms"
    assert original["ems"]["username"] == "admin"


def test_fresh_install_can_read_unconfigured_ems_settings() -> None:
    resolved = settings()
    cipher = CredentialCipher(resolved.secret_key)
    unconfigured = stored_settings(cipher)
    unconfigured["ems"].update(
        {
            "base_url": "",
            "username": "",
            "password_enc": "",
            "recv_host": "",
        }
    )

    public = public_system_settings(unconfigured)

    assert public["ems"]["base_url"] == ""
    assert public["ems"]["username"] == ""
    assert public["ems"]["recv_host"] == ""
    assert public["ems"]["password_configured"] is False


@pytest.mark.parametrize(
    "patch",
    [
        {"heartbeat": {"interval_s": 20}},
        {"backfill": {"batch_points": 101}},
        {"backfill": {"batch_gap_s": 1}},
        {"ems": {"base_url": "file:///etc/passwd"}},
        {"ems": {"recv_port": 0}},
        {"ems": {"allowed_sources": ["not-a-cidr"]}},
        {"recover_notice": {"channels": ["sms"]}},
        {"voice": {"provider": "vendor"}},
        {"wecom": {"webhook_url": "https://example.invalid/hook"}},
        {"smtp": {"host": "bad/host"}},
        {"sms": {"base_url": "file:///etc/passwd"}},
        {"sms": {"app_secret_enc": "ciphertext"}},
        {"unknown": {"enabled": True}},
    ],
)
def test_settings_reject_values_that_break_locked_runtime_contract(
    patch: dict[str, Any],
) -> None:
    resolved = settings()
    cipher = CredentialCipher(resolved.secret_key)
    with pytest.raises(InvalidSystemRequestError):
        merge_system_settings(stored_settings(cipher), patch, cipher)


def test_system_console_schema_has_filter_indexes_and_idempotent_migration(
) -> None:
    root = Path(__file__).resolve().parents[3]
    schema = (root / "schema.sql").read_text()
    migration = (
        root / "deploy/migrations/012_system_console.sql"
    ).read_text()

    for index in ("idx_audit_username_time", "idx_audit_action_time"):
        assert f"CREATE INDEX {index}" in schema
        assert f"CREATE INDEX IF NOT EXISTS {index}" in migration
    assert "lower(username), created_at DESC, id DESC" in schema
    assert "action, created_at DESC, id DESC" in schema
    assert "trusted_proxies" in migration
    assert "NOT (value ? 'trusted_proxies')" in migration
    assert '"base_url":""' in schema
    assert "http://EMS_IP:PORT" in migration


def test_system_health_query_uses_the_schema_manual_close_column() -> None:
    import inspect

    source = inspect.getsource(
        DatabaseSystemConsoleRepository.health_facts
    )
    assert "AND NOT manual_closed" in source
    assert "manually_closed" not in source


def test_system_job_repository_does_not_normalize_rows_twice() -> None:
    import inspect

    source = inspect.getsource(DatabaseSystemConsoleRepository.jobs)
    assert "_sync_job(" not in source
    assert "_backfill_job(" not in source


def test_audit_repository_does_not_normalize_rows_twice() -> None:
    import inspect

    source = inspect.getsource(DatabaseSystemConsoleRepository.audit)
    assert "_audit_row(" not in source


@pytest.mark.asyncio
async def test_audit_defaults_to_shanghai_30_days_and_redacts_recursively(
) -> None:
    resolved = settings()
    cipher = CredentialCipher(resolved.secret_key)
    repository = FakeRepository(stored_settings(cipher))
    service = SystemConsoleService(
        repository=repository,
        redis=FakeRedis(),
        cipher=cipher,
        disk_usage=lambda _path: SimpleNamespace(
            total=100,
            used=20,
            free=80,
        ),
        disk_path=Path("/var/lib/dcm/exports"),
        wall_clock=lambda: NOW,
    )

    result = await service.audit(
        username=" tong ",
        action=" config_change ",
        begin=None,
        end=None,
        page=2,
        page_size=20,
    )

    call = repository.audit_calls[0]
    assert call["username"] == "tong"
    assert call["action"] == "config_change"
    assert call["begin"] == NOW - timedelta(days=30)
    assert call["end"] == NOW
    assert result["items"][0]["before"]["password_enc"] == "[REDACTED]"
    assert result["items"][0]["before"]["url"] == "[REDACTED]"
    assert result["items"][0]["after"]["nested"]["token"] == "[REDACTED]"
    assert "ciphertext" not in repr(result)
    assert "hooks.example.invalid" not in repr(result)
    assert "opaque" not in repr(result)


@pytest.mark.asyncio
async def test_audit_rejects_naive_reversed_or_overlong_windows() -> None:
    resolved = settings()
    cipher = CredentialCipher(resolved.secret_key)
    service = SystemConsoleService(
        repository=FakeRepository(stored_settings(cipher)),
        redis=FakeRedis(),
        cipher=cipher,
        disk_usage=lambda _path: SimpleNamespace(
            total=100,
            used=20,
            free=80,
        ),
        disk_path=Path("/var/lib/dcm/exports"),
        wall_clock=lambda: NOW,
    )

    for begin, end in (
        (datetime(2026, 1, 1), NOW),
        (NOW, NOW - timedelta(seconds=1)),
        (NOW - timedelta(days=366), NOW),
    ):
        with pytest.raises(InvalidSystemRequestError):
            await service.audit(
                username=None,
                action=None,
                begin=begin,
                end=end,
                page=1,
                page_size=20,
            )


@dataclass
class FakeSystemService:
    calls: list[tuple[Any, ...]] = field(default_factory=list)

    async def health(self) -> dict[str, Any]:
        self.calls.append(("health",))
        return {"ems_session": {"online": True}}

    async def jobs(self, *, kind: str) -> dict[str, Any]:
        self.calls.append(("jobs", kind))
        return {"sync": [], "backfill": []}

    async def settings(self) -> dict[str, Any]:
        self.calls.append(("settings",))
        return {"ems": {"password_configured": True}}

    async def update_settings(
        self,
        *,
        patch: dict[str, Any],
        username: str,
        client_ip: str,
    ) -> dict[str, Any]:
        self.calls.append(("update", patch, username, client_ip))
        return {"ems": {"password_configured": True}}

    async def audit(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("audit", kwargs))
        return {"page": 1, "page_size": 20, "total": 0, "items": []}


@pytest.mark.asyncio
async def test_system_api_enforces_viewer_and_admin_boundaries() -> None:
    service = FakeSystemService()
    app = create_app(settings=settings(), system_service=service)

    async def viewer() -> AuthenticatedPrincipal:
        return AuthenticatedPrincipal(username="viewer1", role="viewer")

    async def admin() -> AuthenticatedPrincipal:
        return AuthenticatedPrincipal(username="tong", role="admin")

    app.dependency_overrides[require_authenticated] = viewer
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            health = await client.get("/api/v1/system/health")
            jobs = await client.get("/api/v1/system/jobs?kind=all")
            settings_denied = await client.get("/api/v1/settings")
            audit_denied = await client.get("/api/v1/audit")
    assert health.status_code == 200
    assert jobs.status_code == 200
    assert settings_denied.status_code == 403
    assert audit_denied.status_code == 403

    app.dependency_overrides[require_admin] = admin
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            read = await client.get("/api/v1/settings")
            update = await client.put(
                "/api/v1/settings",
                json={"debounce": {"window_min": 8}},
            )
            audit = await client.get(
                "/api/v1/audit",
                params={"page": 1, "page_size": 20},
            )
    assert read.status_code == 200
    assert update.status_code == 200
    assert audit.status_code == 200
    assert (
        "update",
        {"debounce": {"window_min": 8.0}},
        "tong",
        "127.0.0.1",
    ) in service.calls


@pytest.mark.asyncio
async def test_system_api_accepts_write_only_notification_credentials() -> None:
    service = FakeSystemService()
    app = create_app(settings=settings(), system_service=service)

    async def admin() -> AuthenticatedPrincipal:
        return AuthenticatedPrincipal(username="tong", role="admin")

    app.dependency_overrides[require_admin] = admin
    payload = {
        "wecom": {
            "mode": "group_robot",
            "webhook_url": (
                "https://qyapi.weixin.qq.com/cgi-bin/webhook/send"
                "?key=secret"
            ),
        },
        "smtp": {
            "host": "smtp.internal",
            "port": 465,
            "user": "dcm",
            "password": "mail-secret",
            "from": "dcm@example.com",
        },
        "sms": {
            "base_url": "http://sms.internal:8080/send",
            "app_key": "dcm",
            "app_secret": "sms-secret",
        },
    }
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            response = await client.put("/api/v1/settings", json=payload)

    assert response.status_code == 200
    call = next(item for item in service.calls if item[0] == "update")
    assert call[1]["wecom"]["webhook_url"].get_secret_value().endswith(
        "key=secret"
    )
    assert call[1]["smtp"]["password"].get_secret_value() == "mail-secret"
    assert call[1]["smtp"]["from"] == "dcm@example.com"
    assert call[1]["sms"]["app_secret"].get_secret_value() == "sms-secret"
    assert "mail-secret" not in repr(response.json())
    assert "sms-secret" not in repr(response.json())


@pytest.mark.asyncio
async def test_audit_client_ip_only_trusts_configured_reverse_proxy() -> None:
    service = FakeSystemService()
    app = create_app(
        settings=settings(api_trusted_proxies="127.0.0.1/32"),
        system_service=service,
    )

    async def admin() -> AuthenticatedPrincipal:
        return AuthenticatedPrincipal(username="tong", role="admin")

    app.dependency_overrides[require_admin] = admin
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(
                app=app,
                client=("127.0.0.1", 123),
            ),
            base_url="http://test",
        ) as client:
            response = await client.put(
                "/api/v1/settings",
                json={"debounce": {"window_min": 8}},
                headers={
                    "X-Forwarded-For": "198.51.100.77, 127.0.0.1"
                },
            )
    assert response.status_code == 200
    assert (
        "update",
        {"debounce": {"window_min": 8.0}},
        "tong",
        "198.51.100.77",
    ) in service.calls

    direct_service = FakeSystemService()
    direct_app = create_app(
        settings=settings(api_trusted_proxies="192.0.2.0/24"),
        system_service=direct_service,
    )
    direct_app.dependency_overrides[require_admin] = admin
    async with direct_app.router.lifespan_context(direct_app):
        async with AsyncClient(
            transport=ASGITransport(
                app=direct_app,
                client=("127.0.0.1", 123),
            ),
            base_url="http://test",
        ) as client:
            direct = await client.put(
                "/api/v1/settings",
                json={"debounce": {"window_min": 8}},
                headers={"X-Forwarded-For": "203.0.113.9"},
            )
    assert direct.status_code == 200
    assert (
        "update",
        {"debounce": {"window_min": 8.0}},
        "tong",
        "127.0.0.1",
    ) in direct_service.calls


@pytest.mark.asyncio
async def test_system_api_has_safe_validation_and_dependency_errors() -> None:
    class FailingSystemService(FakeSystemService):
        async def health(self) -> dict[str, Any]:
            raise RuntimeError("redis://user:secret@cache")

        async def update_settings(self, **kwargs: Any) -> dict[str, Any]:
            raise InvalidSystemRequestError("plaintext password")

    app = create_app(settings=settings(), system_service=FailingSystemService())

    async def viewer() -> AuthenticatedPrincipal:
        return AuthenticatedPrincipal(username="viewer1", role="viewer")

    async def admin() -> AuthenticatedPrincipal:
        return AuthenticatedPrincipal(username="tong", role="admin")

    app.dependency_overrides[require_authenticated] = viewer
    app.dependency_overrides[require_admin] = admin
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            health = await client.get("/api/v1/system/health")
            invalid = await client.put(
                "/api/v1/settings",
                json={"ems": {"password": "new-secret"}},
            )
            extra = await client.put(
                "/api/v1/settings",
                json={"ems": {"password_enc": "ciphertext"}},
            )

    assert health.status_code == 503
    assert health.json() == {"detail": "system health unavailable"}
    assert invalid.status_code == 422
    assert invalid.json() == {"detail": "invalid system settings"}
    assert extra.status_code == 422
    assert "secret" not in repr(health.json()).lower()
    assert "ciphertext" not in repr(extra.json())
