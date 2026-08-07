from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from app.collector.application import create_collector_app
from app.collector.client import EmsNorthboundClient
from app.core.config import Settings
from app.core.credentials import CredentialCipher
from tests.collector.session_redis import execute_session_script
from mock_ems.application import ServerConfig, create_app as create_mock_app
from mock_ems.topology import MockConfig, build_topology


class FakeResult:
    def __init__(self, value: dict[str, Any]) -> None:
        self._value = value

    def scalar_one_or_none(self) -> dict[str, Any]:
        return self._value


class FakeKnownResult:
    def __init__(
        self,
        rows: list[tuple[str, dict[str, Any]]] | None = None,
    ) -> None:
        self._rows = rows or []

    def all(self) -> list[tuple[str, Any]]:
        return self._rows


class FakeSession:
    def __init__(self, value: dict[str, Any]) -> None:
        self._value = value

    async def execute(
        self,
        statement: object,
        _parameters: object = None,
    ) -> FakeResult | FakeKnownResult:
        if "UNION ALL" in str(statement):
            return FakeKnownResult()
        if "key IN ('freshness', 'backfill', 'reconcile')" in str(
            statement
        ):
            return FakeKnownResult(
                [
                    (
                        "freshness",
                        {"data_stall_alarm_s": 75},
                    ),
                    (
                        "backfill",
                        {
                            "batch_points": 100,
                            "batch_gap_s": 2.5,
                            "init_data_days": 5,
                            "init_alarm_days": 20,
                        },
                    ),
                    ("reconcile", {"daily_at": "04:45"}),
                ]
            )
        return FakeResult(self._value)


class FakeDatabase:
    def __init__(self, value: dict[str, Any]) -> None:
        self._value = value
        self.disposed = False

    @asynccontextmanager
    async def session(self):
        yield FakeSession(self._value)

    async def dispose(self) -> None:
        self.disposed = True


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.hashes: dict[str, dict[str, str]] = {}
        self.sets: dict[str, set[str]] = {}
        self.stream: list[dict[str, str]] = []
        self.expires: dict[str, int] = {}
        self.closed = False

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def set(self, key: str, value: str) -> None:
        self.values[key] = value

    async def eval(
        self,
        script: str,
        _numkeys: int,
        key: str,
        *args: Any,
    ) -> int:
        return execute_session_script(
            self.hashes,
            self.expires,
            script,
            key,
            args,
        )

    async def setnx(self, key: str, value: str) -> bool:
        if key in self.values:
            return False
        self.values[key] = value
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
        selected = (
            {field: value}
            if mapping is None and field is not None
            else mapping or {}
        )
        self.hashes.setdefault(key, {}).update(
            {
                str(item_key): str(item_value)
                for item_key, item_value in selected.items()
            }
        )
        return len(selected)

    async def hdel(self, key: str, field: str) -> int:
        return int(
            self.hashes.setdefault(key, {}).pop(field, None)
            is not None
        )

    async def delete(self, key: str) -> None:
        self.values.pop(key, None)

    async def xadd(
        self,
        _stream: str,
        fields: dict[str, str],
    ) -> None:
        self.stream.append(fields)

    async def xrevrange(
        self,
        _stream: str,
        *,
        max: str,
        min: str,
        count: int,
    ) -> list[tuple[str, dict[str, str]]]:
        assert (max, min, count) == ("+", "-", 1)
        return []

    async def xread(
        self,
        _streams: dict[str, str],
        *,
        count: int,
        block: int,
    ) -> list[object]:
        assert (count, block) == (25, 1_000)
        await asyncio.Event().wait()
        return []

    async def sadd(self, key: str, *values: str) -> None:
        self.sets.setdefault(key, set()).update(values)

    async def srem(self, key: str, *values: str) -> None:
        self.sets.setdefault(key, set()).difference_update(values)

    async def smembers(self, key: str) -> set[str]:
        return set(self.sets.get(key, set()))

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_real_collector_runtime_connects_db_redis_and_mock_ems() -> None:
    secret_key = Fernet.generate_key().decode("ascii")
    cipher = CredentialCipher(SecretStr(secret_key))
    database = FakeDatabase(
        {
            "base_url": "http://mock-ems:9000",
            "username": "admin",
            "password_enc": cipher.encrypt(SecretStr("mockpass")),
            "version": "20170714124155",
            "recv_host": "collector",
            "recv_port": 8800,
            "allowed_sources": ["127.0.0.1"],
        }
    )
    redis = FakeRedis()
    settings = Settings(
        env="test",
        database_url=(
            "postgresql+asyncpg://tester:testpass@database:5432/testdb"
        ),
        redis_url="redis://cache:6379/3",
        secret_key=secret_key,
        jwt_secret="test-jwt-secret",
        _env_file=None,
    )
    mock_app = create_mock_app(
        config=ServerConfig(
            push_interval_s=3_600,
            push_allowed_hosts=frozenset({"collector"}),
        ),
        topology=build_topology(MockConfig(device_count=3), seed=19),
    )
    ems_client = EmsNorthboundClient(
        http_client=httpx.AsyncClient(
            transport=ASGITransport(app=mock_app)
        )
    )
    collector_app = create_collector_app(
        settings=settings,
        database=database,
        redis_client=redis,
        ems_client=ems_client,
    )

    async with collector_app.router.lifespan_context(collector_app):
        for _ in range(100):
            if redis.hashes.get("dcm:ems:session", {}).get("token"):
                break
            await asyncio.sleep(0)
        async with AsyncClient(
            transport=ASGITransport(app=collector_app),
            base_url="http://collector",
        ) as client:
            response = await client.get("/healthz")

        assert response.status_code == 200
        assert redis.hashes["dcm:ems:session"]["token"]
        sessions = mock_app.state.mock_ems.sessions.active()
        assert len(sessions) == 1
        assert sessions[0].data_subscribed is True
        assert sessions[0].alarm_subscribed is True
        assert redis.stream == [
            {"type": "config_compare", "trigger": "startup"}
        ]
        command_consumer = (
            collector_app.state.config_sync_runtime._consumer
        )
        assert command_consumer._backfill_service is not None
        assert (
            command_consumer._backfill_service._execution_lock
            is collector_app.state.config_sync_runtime._reconciler._lock
        )
        assert command_consumer._backfill_service._batch_gap_s == 2.5
        assert (
            collector_app.state.config_sync_runtime._reconcile_hour
            == 4
        )
        assert (
            collector_app.state.config_sync_runtime._reconcile_minute
            == 45
        )
        assert (
            collector_app.state.config_sync_runtime
            ._freshness_monitor._threshold_s
            == 75
        )
        assert (
            collector_app.state.config_sync_runtime
            ._freshness_monitor.is_running
        )
        assert "dcm:collector:freshness-started-at" in redis.values
        drift_monitor = (
            collector_app.state.configuration_drift_monitor
        )
        assert await drift_monitor.observe_unknown_resource(
            "unknown-point"
        )
        for _ in range(2):
            assert (
                await drift_monitor.observe_device_period(
                    {"device-1"},
                    {"device-1", "device-2"},
                )
                == set()
            )
        assert await drift_monitor.observe_device_period(
            {"device-1"},
            {"device-1", "device-2"},
        ) == {"device-2"}
        assert redis.sets["dcm:devices:data-stale"] == {
            "device-2"
        }
        await drift_monitor.observe_device_period(
            {"device-1", "device-2"},
            {"device-1", "device-2"},
        )
        assert redis.sets["dcm:devices:data-stale"] == set()
        assert [
            item["trigger"]
            for item in redis.stream
            if item["type"] == "config_compare"
        ] == [
            "startup",
            "unknown:unknown-point",
            "missing_devices",
        ]

    assert "token" not in redis.hashes["dcm:ems:session"]
    assert mock_app.state.mock_ems.sessions.active() == ()
    assert redis.closed is True
    assert database.disposed is True
