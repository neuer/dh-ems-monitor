from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient

import app.collector.application as collector_application
from app.collector.application import create_collector_app
from app.collector.ingress import (
    ACK,
    _ENQUEUE_BATCH,
    DatabaseKnownResourceProvider,
    DatabaseIngressPolicyProvider,
    EmsPushIngress,
    IngressPolicy,
    KnownResources,
)
from app.core.config import Settings


class FakeRedis:
    def __init__(
        self,
        *,
        with_active_token: bool = False,
        last_healthy_at: str | None = "",
    ) -> None:
        self.values: dict[str, str] = {}
        # The whole EMS session lives in one hash (#61). Active session token
        # is optional; when present, push must match (#12). Without a token the
        # ingress only accepts pushes inside the grace window after the last
        # healthy session (#55), and most tests here are about parsing and
        # enqueueing, so they model a live session.
        session: dict[str, str] = {"generation": "1"}
        if with_active_token:
            session["token"] = "active-token"
        if last_healthy_at == "":
            last_healthy_at = datetime.now(UTC).isoformat()
        if last_healthy_at is not None:
            session["last_healthy_at"] = last_healthy_at
        self.hashes: dict[str, dict[str, str]] = {
            "dcm:ems:session": session
        }
        self.entries: list[tuple[str, dict[str, str]]] = []
        self.dedup: set[str] = set()
        self.closed = False
        self.eval_calls = 0

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def hset(
        self,
        key: str,
        *,
        mapping: dict[str, Any],
    ) -> int:
        target = self.hashes.setdefault(key, {})
        target.update(
            {
                str(field): str(value)
                for field, value in mapping.items()
            }
        )
        return len(mapping)

    async def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    async def hincrby(self, key: str, field: str, amount: int) -> int:
        target = self.hashes.setdefault(key, {})
        current = int(target.get(field, 0)) + amount
        target[field] = current
        return current

    async def eval(
        self,
        _script: str,
        numkeys: int,
        *values: str,
    ) -> list[int] | int:
        if "dcm:leader:" in str(values[0]):
            # Leader lease acquire/renew/release share the eval entry point.
            return 1
        self.eval_calls += 1
        keys = values[:numkeys]
        arguments = values[numkeys:]
        stream = keys[0]
        kind = arguments[0]
        added: list[int] = []
        for index, dedup_key in enumerate(keys[1:], start=1):
            if dedup_key in self.dedup:
                continue
            self.dedup.add(dedup_key)
            offset = 3 + (index - 1) * 2
            fields = {
                "kind": kind,
                "idempotency_key": arguments[offset],
                "payload": arguments[offset + 1],
            }
            self.entries.append((stream, fields))
            added.append(index)
        return added

    async def aclose(self) -> None:
        self.closed = True


class FakePolicyResult:
    def __init__(self, value: dict[str, Any]) -> None:
        self.value = value

    def scalar_one_or_none(self) -> dict[str, Any]:
        return self.value


class FakePolicySession:
    def __init__(self, database: "FakePolicyDatabase") -> None:
        self.database = database

    async def execute(
        self,
        statement: object,
        parameters: dict[str, Any] | None = None,
    ) -> FakePolicyResult | FakeKnownResult:
        if "UPDATE app_settings" in str(statement):
            assert parameters is not None
            self.database.value["allowed_sources"] = json.loads(parameters["sources"])
            return FakePolicyResult(self.database.value)
        if "UNION ALL" in str(statement):
            self.database.known_reads += 1
            return FakeKnownResult(self.database.known_rows)
        self.database.reads += 1
        return FakePolicyResult(self.database.value)

    async def commit(self) -> None:
        return None


class FakePolicyDatabase:
    def __init__(
        self,
        value: dict[str, Any],
        *,
        known_rows: list[tuple[str, str]] | None = None,
    ) -> None:
        self.value = value
        self.reads = 0
        self.known_reads = 0
        self.known_rows = known_rows or []
        self.disposed = False

    @asynccontextmanager
    async def session(self):
        yield FakePolicySession(self)

    async def dispose(self) -> None:
        self.disposed = True


class FakeManager:
    is_running = True
    state = "connected"

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None


class FakeKnownResult:
    def __init__(
        self,
        rows: list[tuple[str, str]] | None = None,
    ) -> None:
        self.rows = rows or [
            ("space-1", "space"),
            ("device-1", "device"),
            ("point-1", "point"),
        ]

    def all(self) -> list[tuple[str, str]]:
        return self.rows


class FakeKnownSession:
    def __init__(self, database: "FakeKnownDatabase") -> None:
        self.database = database

    async def execute(self, _statement: object) -> FakeKnownResult:
        self.database.reads += 1
        return FakeKnownResult()


class FakeKnownDatabase:
    def __init__(self) -> None:
        self.reads = 0

    @asynccontextmanager
    async def session(self):
        yield FakeKnownSession(self)


async def policy() -> IngressPolicy:
    return IngressPolicy(
        expected_version="20170714124155",
        allowed_sources=("172.20.0.0/16",),
    )


@pytest.mark.asyncio
async def test_valid_duplicate_data_push_refreshes_received_timestamp() -> None:
    redis = FakeRedis()
    now = datetime.fromtimestamp(1_721_865_700, UTC)
    ingress = EmsPushIngress(
        redis=redis,
        policy_provider=policy,
        wall_clock=lambda: now,
    )
    payload = {
        "version": "20170714124155",
        "data": {
            "period": 1_721_865_600,
            "page_no": 1,
            "page_size": 3,
            "devices": [],
        },
    }

    await ingress.receive_data(
        payload,
        peer_ip="172.20.0.3",
        token=None,
    )
    now += timedelta(seconds=5)
    await ingress.receive_data(
        payload,
        peer_ip="172.20.0.3",
        token=None,
    )

    assert len(redis.entries) == 1
    assert redis.hashes["dcm:collector:data-push"] == {
        "last_at": now.isoformat(),
        "period": "1721865600",
        "pages": "3",
    }


@pytest.mark.asyncio
async def test_data_push_normalizes_page_alias_before_enqueue() -> None:
    redis = FakeRedis(with_active_token=True)
    ingress = EmsPushIngress(
        redis=redis,
        policy_provider=policy,
    )

    result = await ingress.receive_data(
        {
            "version": "20170714124155",
            "data": {
                "period": 1_721_865_600,
                "page_no": 1,
                "page_num": 1,
                "devices": [
                    {
                        "resource_id": "device-1",
                        "status": 1,
                        "points": [
                            {
                                "resource_id": "point-1",
                                "real_value": "23.8",
                                "save_time": 1_721_865_600,
                            }
                        ],
                    }
                ],
            },
        },
        peer_ip="172.20.0.3",
        token="active-token",
    )

    assert result == {
        "error_code": 0,
        "error_msg": "ok",
        "data": {"status": True},
    }
    assert len(redis.entries) == 1
    stream, fields = redis.entries[0]
    assert stream == "dcm:ingress:data"
    assert fields["kind"] == "data"
    assert fields["idempotency_key"] == "1721865600:1"
    queued = json.loads(fields["payload"])
    assert queued["data"]["page_size"] == 1
    assert "page_num" not in queued["data"]


@pytest.mark.asyncio
async def test_data_push_endpoint_returns_exact_v223_ack() -> None:
    redis = FakeRedis(with_active_token=True)
    app = _collector_app(redis, _loopback_policy)

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://collector",
    ) as client:
        response = await client.post(
            "/north/online_data_push",
            headers={"token": "active-token"},
            json={
                "version": "20170714124155",
                "data": {
                    "period": 1_721_865_600,
                    "page_no": 1,
                    "page_size": 1,
                    "devices": [],
                },
            },
        )

    assert response.status_code == 200
    assert response.json() == {
        "error_code": 0,
        "error_msg": "ok",
        "data": {"status": True},
    }


@pytest.mark.asyncio
async def test_denied_source_returns_protocol_error_without_enqueue() -> None:
    redis = FakeRedis()

    async def denied_policy() -> IngressPolicy:
        return IngressPolicy(
            expected_version="20170714124155",
            allowed_sources=("10.0.0.0/8",),
        )

    app = _collector_app(redis, denied_policy)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://collector",
    ) as client:
        response = await client.post(
            "/north/online_data_push",
            json={
                "version": "20170714124155",
                "data": {
                    "period": 1_721_865_600,
                    "page_no": 1,
                    "page_size": 1,
                    "devices": [],
                },
            },
        )

    assert response.status_code == 200
    assert response.json() == {
        "error_code": 1,
        "error_msg": "request rejected",
        "data": {"status": False},
    }
    assert redis.entries == []


@pytest.mark.asyncio
async def test_source_is_authorized_before_body_is_parsed() -> None:
    redis = FakeRedis()
    policy_reads = 0

    async def denied_policy() -> IngressPolicy:
        nonlocal policy_reads
        policy_reads += 1
        return IngressPolicy(
            expected_version="20170714124155",
            allowed_sources=("10.0.0.0/8",),
        )

    app = _collector_app(redis, denied_policy)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://collector",
    ) as client:
        response = await client.post(
            "/north/online_data_push",
            content=b"not-json",
        )

    assert response.json()["error_code"] == 1
    assert policy_reads == 1
    assert redis.entries == []


@pytest.mark.asyncio
async def test_present_invalid_token_returns_code_2_without_enqueue() -> None:
    redis = FakeRedis(with_active_token=True)
    app = _collector_app(redis, _loopback_policy)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://collector",
    ) as client:
        response = await client.post(
            "/north/online_data_push",
            headers={"token": "wrong-token"},
            json={
                "version": "20170714124155",
                "data": {
                    "period": 1_721_865_600,
                    "page_no": 1,
                    "page_size": 1,
                    "devices": [],
                },
            },
        )

    assert response.status_code == 200
    assert response.json() == {
        "error_code": 2,
        "error_msg": "token invalid",
        "data": {"status": False},
    }
    assert redis.entries == []


@pytest.mark.asyncio
async def test_token_is_authorized_before_body_is_parsed() -> None:
    redis = FakeRedis(with_active_token=True)
    app = _collector_app(redis, _loopback_policy)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://collector",
    ) as client:
        response = await client.post(
            "/north/online_data_push",
            headers={"token": "wrong-token"},
            content=b"not-json",
        )

    assert response.status_code == 200
    assert response.json() == {
        "error_code": 2,
        "error_msg": "token invalid",
        "data": {"status": False},
    }
    assert redis.entries == []


@pytest.mark.asyncio
async def test_token_store_failure_returns_receiver_error() -> None:
    class FailingTokenRedis(FakeRedis):
        async def hgetall(self, _key: str) -> dict[str, str]:
            raise ConnectionError("redis unavailable")

    redis = FailingTokenRedis()
    app = _collector_app(redis, _loopback_policy)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://collector",
    ) as client:
        response = await client.post(
            "/north/online_data_push",
            headers={"token": "active-token"},
            json={
                "version": "20170714124155",
                "data": {
                    "period": 1_721_865_600,
                    "page_no": 1,
                    "page_size": 1,
                    "devices": [],
                },
            },
        )

    assert response.status_code == 200
    assert response.json() == {
        "error_code": 1,
        "error_msg": "receiver unavailable",
        "data": {"status": False},
    }
    assert redis.entries == []


@pytest.mark.asyncio
async def test_oversized_push_is_rejected_before_ingress() -> None:
    class RecordingIngress:
        def __init__(self) -> None:
            self.received = False

        async def authorize(self, **_kwargs: Any) -> IngressPolicy:
            return IngressPolicy(
                expected_version="20170714124155",
                allowed_sources=("127.0.0.1",),
            )

        async def receive_data(
            self,
            _payload: object,
            **_kwargs: Any,
        ) -> dict[str, Any]:
            self.received = True
            return {
                "error_code": 0,
                "error_msg": "ok",
                "data": {"status": True},
            }

    ingress = RecordingIngress()
    app = create_collector_app(
        settings=_settings(),
        manager=object(),
        ingress=ingress,  # type: ignore[arg-type]
    )
    body = b'{"value":"' + b"x" * (4 * 1024 * 1024) + b'"}'
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://collector",
    ) as client:
        response = await client.post(
            "/north/online_data_push",
            content=body,
        )

    assert response.status_code == 200
    assert response.json() == {
        "error_code": 1,
        "error_msg": "request rejected",
        "data": {"status": False},
    }
    assert ingress.received is False


def test_oversized_push_chunk_is_not_copied() -> None:
    body = bytearray(b"x" * (4 * 1024 * 1024))

    with pytest.raises(ValueError, match="too large"):
        collector_application._append_push_chunk(body, b"x")

    assert len(body) == 4 * 1024 * 1024


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("endpoint", "payload"),
    [
        ("/north/online_data_push", None),
        ("/north/online_data_push", []),
        ("/north/online_alarm_push", "invalid"),
        ("/north/online_alarm_push", 1),
    ],
)
async def test_non_object_push_returns_protocol_error(
    endpoint: str,
    payload: object,
) -> None:
    redis = FakeRedis()
    app = _collector_app(redis, _loopback_policy)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://collector",
    ) as client:
        response = await client.post(endpoint, json=payload)

    assert response.status_code == 200
    assert response.json() == {
        "error_code": 1,
        "error_msg": "request rejected",
        "data": {"status": False},
    }
    assert redis.entries == []


@pytest.mark.asyncio
async def test_alarm_push_normalizes_aliases_before_enqueue() -> None:
    redis = FakeRedis()
    now = datetime.fromtimestamp(1_721_865_700, UTC)
    ingress = EmsPushIngress(
        redis=redis,
        policy_provider=_loopback_policy,
        wall_clock=lambda: now,
    )
    app = create_collector_app(
        settings=_settings(),
        manager=FakeManager(),
        ingress=ingress,
    )
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://collector",
    ) as client:
        response = await client.post(
            "/north/online_alarm_push",
            json={
                "version": "20170714124155",
                "data": {
                    "alarm": [
                        {
                            "guid": "alarm-1",
                            "resource_ids": ["point-1"],
                            "msg_type": 0,
                            "event_alarm": {
                                "event_type": 1,
                                "event_snapshot": "23.8",
                                "event_level": "1",
                                "event_time": 1_721_865_600,
                                "content": "温度高",
                                "event_suggest": "检查空调",
                            },
                        }
                    ]
                },
            },
        )

    assert response.status_code == 200
    assert response.json() == {
        "error_code": 0,
        "error_msg": "ok",
        "data": {"status": True},
    }
    assert len(redis.entries) == 1
    stream, fields = redis.entries[0]
    assert stream == "dcm:ingress:alarm"
    assert fields["kind"] == "alarm"
    assert fields["idempotency_key"] == "alarm-1:0:1721865600"
    queued = json.loads(fields["payload"])
    assert queued["resource_id"] == "point-1"
    assert queued["guid"] == "alarm-1"
    assert queued["_raw_payload"]["resource_ids"] == ["point-1"]
    assert "resource_id" not in queued["_raw_payload"]
    status = redis.hashes["dcm:collector:alarm-push"]
    assert status["last_at"] == now.isoformat()
    assert status["items"] == "1"
    # Stage timings ride along with the status write (issue #56).
    assert int(status["body_bytes"]) > 0
    assert {"read_ms", "parse_ms", "ack_ms"} <= set(status)


@pytest.mark.asyncio
async def test_future_alarm_lifecycle_is_rejected_before_enqueue() -> None:
    redis = FakeRedis()
    ingress = EmsPushIngress(
        redis=redis,
        policy_provider=policy,
        wall_clock=lambda: datetime.fromtimestamp(100, UTC),
    )

    with pytest.raises(ValueError, match="future"):
        await ingress.receive_alarm(
            {
                "version": "20170714124155",
                "data": {
                    "alarms": [
                        {
                            "guid": "future-alarm",
                            "resource_id": "point-1",
                            "msg_type": 1,
                            "event_recover": {
                                "recover_time": 401,
                            },
                        }
                    ]
                },
            },
            peer_ip="172.20.0.3",
            token=None,
        )

    assert redis.entries == []


@pytest.mark.asyncio
async def test_alarm_rejected_by_worker_contract_is_not_acked_or_enqueued() -> None:
    redis = FakeRedis()
    ingress = EmsPushIngress(
        redis=redis,
        policy_provider=policy,
        wall_clock=lambda: datetime.fromtimestamp(100, UTC),
    )

    with pytest.raises(ValueError, match="event_level"):
        await ingress.receive_alarm(
            {
                "version": "20170714124155",
                "data": {
                    "alarms": [
                        {
                            "guid": "invalid-occurrence",
                            "resource_id": "point-1",
                            "msg_type": 0,
                            "event_alarm": {
                                "event_time": 100,
                                "content": "缺少告警等级",
                            },
                        }
                    ]
                },
            },
            peer_ip="172.20.0.3",
            token=None,
        )

    assert redis.entries == []


@pytest.mark.asyncio
async def test_ems_cannot_spoof_internal_initialization_source() -> None:
    redis = FakeRedis()
    ingress = EmsPushIngress(
        redis=redis,
        policy_provider=policy,
        wall_clock=lambda: datetime.fromtimestamp(100, UTC),
    )

    await ingress.receive_alarm(
        {
            "version": "20170714124155",
            "data": {
                "alarms": [
                    {
                        "guid": "source-spoof",
                        "resource_id": "point-1",
                        "msg_type": 0,
                        "_ingest_source": "init",
                        "event_alarm": {
                            "event_time": 100,
                            "event_level": "1",
                        },
                    }
                ]
            },
        },
        peer_ip="172.20.0.3",
        token=None,
    )

    queued = json.loads(redis.entries[0][1]["payload"])
    assert queued["_ingest_source"] == "realtime"
    assert queued["_raw_payload"]["_ingest_source"] == "init"


@pytest.mark.asyncio
async def test_unhashable_alarm_field_cannot_block_worker_after_ack() -> None:
    redis = FakeRedis()
    ingress = EmsPushIngress(
        redis=redis,
        policy_provider=policy,
        wall_clock=lambda: datetime.fromtimestamp(100, UTC),
    )

    with pytest.raises(ValueError, match="masked"):
        await ingress.receive_alarm(
            {
                "version": "20170714124155",
                "data": {
                    "alarms": [
                        {
                            "guid": "invalid-masked",
                            "resource_id": "point-1",
                            "msg_type": 0,
                            "masked": [],
                            "event_alarm": {
                                "event_time": 100,
                                "event_level": "1",
                            },
                        }
                    ]
                },
            },
            peer_ip="172.20.0.3",
            token=None,
        )

    assert redis.entries == []


@pytest.mark.asyncio
async def test_malformed_point_is_rejected_before_enqueue() -> None:
    redis = FakeRedis()
    app = _collector_app(redis, _loopback_policy)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://collector",
    ) as client:
        response = await client.post(
            "/north/online_data_push",
            json={
                "version": "20170714124155",
                "data": {
                    "period": 1_721_865_600,
                    "page_no": 1,
                    "page_size": 1,
                    "devices": [
                        {
                            "resource_id": "device-1",
                            "status": 1,
                            "points": [
                                {
                                    "resource_id": "point-1",
                                    "real_value": "23.8",
                                }
                            ],
                        }
                    ],
                },
            },
        )

    assert response.status_code == 200
    assert response.json()["error_code"] == 1
    assert response.json()["data"] == {"status": False}
    assert redis.entries == []


@pytest.mark.asyncio
async def test_conflicting_page_aliases_are_rejected() -> None:
    redis = FakeRedis()
    ingress = EmsPushIngress(
        redis=redis,
        policy_provider=policy,
    )

    with pytest.raises(ValueError, match="page"):
        await ingress.receive_data(
            {
                "version": "20170714124155",
                "data": {
                    "period": 1_721_865_600,
                    "page_no": 1,
                    "page_size": 2,
                    "page_num": 3,
                    "devices": [],
                },
            },
            peer_ip="172.20.0.3",
            token=None,
        )

    assert redis.entries == []


@pytest.mark.asyncio
async def test_trusted_proxy_chain_resolves_first_untrusted_client() -> None:
    redis = FakeRedis()

    async def proxied_policy() -> IngressPolicy:
        return IngressPolicy(
            expected_version="20170714124155",
            allowed_sources=("172.20.0.0/16",),
            trusted_proxies=("10.0.0.0/8",),
        )

    ingress = EmsPushIngress(
        redis=redis,
        policy_provider=proxied_policy,
    )
    result = await ingress.receive_data(
        {
            "version": "20170714124155",
            "data": {
                "period": 1_721_865_600,
                "page_no": 1,
                "page_size": 1,
                "devices": [],
            },
        },
        peer_ip="10.0.0.3",
        forwarded_for="172.20.0.3, 10.0.0.2",
        token=None,
    )

    assert result["error_code"] == 0
    assert len(redis.entries) == 1


@pytest.mark.asyncio
async def test_database_policy_is_validated_and_cached_for_fast_ack() -> None:
    database = FakePolicyDatabase(
        {
            "version": "20170714124155",
            "allowed_sources": ["172.20.0.3", "10.0.0.0/8"],
            "trusted_proxies": ["10.1.0.0/16"],
        }
    )
    provider = DatabaseIngressPolicyProvider(
        database=database,
        env="prod",
        cache_ttl_s=30,
        clock=lambda: 100.0,
    )

    first = await provider()
    second = await provider()

    assert first == IngressPolicy(
        expected_version="20170714124155",
        allowed_sources=("172.20.0.3", "10.0.0.0/8"),
        trusted_proxies=("10.1.0.0/16",),
    )
    assert second is first
    assert database.reads == 1


@pytest.mark.asyncio
async def test_expired_policy_serves_stale_while_refreshing() -> None:
    now = [100.0]
    database = FakePolicyDatabase(
        {
            "version": "20170714124155",
            "allowed_sources": ["172.20.0.3"],
        }
    )
    provider = DatabaseIngressPolicyProvider(
        database=database,
        env="prod",
        cache_ttl_s=30,
        clock=lambda: now[0],
    )
    first = await provider()
    database.value = {
        "version": "20170714124155",
        "allowed_sources": ["172.20.0.4"],
    }
    now[0] = 131.0

    stale = await provider()
    await asyncio.sleep(0)
    refreshed = await provider()

    assert stale is first
    assert refreshed.allowed_sources == ("172.20.0.4",)
    assert database.reads == 2
    await provider.aclose()


@pytest.mark.asyncio
async def test_dev_policy_resolves_only_mock_ems_addresses() -> None:
    database = FakePolicyDatabase(
        {
            "base_url": "http://mock-ems:9000",
            "version": "20170714124155",
        }
    )
    resolved_hosts: list[str] = []

    async def resolver(host: str) -> tuple[str, ...]:
        resolved_hosts.append(host)
        return ("172.20.0.3",)

    provider = DatabaseIngressPolicyProvider(
        database=database,
        env="dev",
        resolver=resolver,
    )

    actual = await provider()

    assert actual.allowed_sources == ("172.20.0.3",)
    assert resolved_hosts == ["mock-ems"]
    assert database.value["allowed_sources"] == ["172.20.0.3"]


@pytest.mark.asyncio
async def test_dev_policy_replaces_stale_compose_address() -> None:
    database = FakePolicyDatabase(
        {
            "base_url": "http://mock-ems:9000",
            "version": "20170714124155",
            "allowed_sources": ["172.20.0.99"],
        }
    )

    async def resolver(_host: str) -> tuple[str, ...]:
        return ("172.20.0.3",)

    provider = DatabaseIngressPolicyProvider(
        database=database,
        env="dev",
        resolver=resolver,
    )

    actual = await provider()

    assert actual.allowed_sources == ("172.20.0.3",)
    assert database.value["allowed_sources"] == ["172.20.0.3"]


@pytest.mark.asyncio
async def test_collector_runtime_builds_production_ingress() -> None:
    redis = FakeRedis()
    database = FakePolicyDatabase(
        {
            "version": "20170714124155",
            "allowed_sources": ["127.0.0.1"],
        }
    )

    class DriftMonitor:
        def __init__(self) -> None:
            self.unknown: list[str] = []

        async def observe_unknown_resource(
            self,
            resource_id: str,
        ) -> bool:
            self.unknown.append(resource_id)
            return True

        async def observe_device_period(
            self,
            _present: set[str],
            _known: set[str],
        ) -> set[str]:
            return set()

    monitor = DriftMonitor()
    app = create_collector_app(
        settings=_settings(),
        manager=FakeManager(),
        database=database,
        redis_client=redis,
        configuration_drift_monitor=monitor,
    )

    async with app.router.lifespan_context(app):
        assert database.reads == 1
        assert database.known_reads == 1
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://collector",
        ) as client:
            response = await client.post(
                "/north/online_data_push",
                json={
                    "version": "20170714124155",
                    "data": {
                        "period": 1_721_865_600,
                        "page_no": 1,
                        "page_size": 1,
                        "devices": [
                            {
                                "resource_id": "new-device",
                                "status": 1,
                                "points": [],
                            }
                        ],
                    },
                },
            )
        await asyncio.sleep(0)

    assert response.json()["error_code"] == 0
    assert len(redis.entries) == 1
    assert monitor.unknown == ["new-device"]


@pytest.mark.asyncio
async def test_empty_production_allowlist_emits_l1_self_monitor() -> None:
    database = FakePolicyDatabase(
        {
            "version": "20170714124155",
            "allowed_sources": [],
        }
    )
    events: list[tuple[int | None, str, int]] = []

    async def self_monitor(
        code: int | None,
        reason: str,
        level: int,
    ) -> None:
        events.append((code, reason, level))

    provider = DatabaseIngressPolicyProvider(
        database=database,
        env="prod",
        self_monitor=self_monitor,
    )

    policy_value = await provider()

    assert policy_value.allowed_sources == ()
    assert events == [
        (
            None,
            "EMS ingress allowed_sources is empty",
            1,
        )
    ]


@pytest.mark.asyncio
async def test_empty_allowlist_self_monitor_is_edge_triggered() -> None:
    now = [100.0]
    database = FakePolicyDatabase(
        {
            "version": "20170714124155",
            "allowed_sources": [],
        }
    )
    events: list[str] = []

    async def self_monitor(
        _code: int | None,
        reason: str,
        _level: int,
    ) -> None:
        events.append(reason)

    provider = DatabaseIngressPolicyProvider(
        database=database,
        env="prod",
        cache_ttl_s=30,
        clock=lambda: now[0],
        self_monitor=self_monitor,
    )
    await provider()
    now[0] = 131.0
    await provider()
    await asyncio.sleep(0)

    assert events == ["EMS ingress allowed_sources is empty"]
    await provider.aclose()


@pytest.mark.asyncio
async def test_unknown_data_resource_triggers_drift_monitor() -> None:
    redis = FakeRedis()

    class DriftMonitor:
        def __init__(self) -> None:
            self.unknown: list[str] = []

        async def observe_unknown_resource(
            self,
            resource_id: str,
        ) -> bool:
            self.unknown.append(resource_id)
            return True

        async def observe_device_period(
            self,
            _present: set[str],
            _known: set[str],
        ) -> set[str]:
            return set()

    monitor = DriftMonitor()

    async def known_resources() -> KnownResources:
        return KnownResources(
            devices=frozenset({"device-1"}),
            points=frozenset({"known-point"}),
            spaces=frozenset(),
        )

    ingress = EmsPushIngress(
        redis=redis,
        policy_provider=policy,
        drift_monitor=monitor,
        known_resources=known_resources,
    )
    await ingress.receive_data(
        {
            "version": "20170714124155",
            "data": {
                "period": 1_721_865_600,
                "page_no": 1,
                "page_size": 1,
                "devices": [
                    {
                        "resource_id": "device-1",
                        "status": 1,
                        "points": [
                            {
                                "resource_id": "new-point",
                                "real_value": "23.8",
                                "save_time": 1_721_865_600,
                            }
                        ],
                    }
                ],
            },
        },
        peer_ip="172.20.0.3",
        token=None,
    )
    await asyncio.sleep(0)

    assert monitor.unknown == ["new-point"]


@pytest.mark.asyncio
async def test_full_period_observes_device_presence_once() -> None:
    redis = FakeRedis()

    class DriftMonitor:
        def __init__(self) -> None:
            self.periods: list[tuple[set[str], set[str]]] = []

        async def observe_unknown_resource(
            self,
            _resource_id: str,
        ) -> bool:
            return False

        async def observe_device_period(
            self,
            present: set[str],
            known: set[str],
        ) -> set[str]:
            self.periods.append((present, known))
            return set()

    monitor = DriftMonitor()

    async def known_resources() -> KnownResources:
        return KnownResources(
            devices=frozenset({"device-1", "device-2", "device-3"}),
            points=frozenset(),
            spaces=frozenset(),
        )

    ingress = EmsPushIngress(
        redis=redis,
        policy_provider=policy,
        drift_monitor=monitor,
        known_resources=known_resources,
    )
    for page_no, device_id in (
        (2, "device-2"),
        (1, "device-1"),
    ):
        await ingress.receive_data(
            {
                "version": "20170714124155",
                "data": {
                    "period": 1_721_865_600,
                    "page_no": page_no,
                    "page_size": 2,
                    "devices": [
                        {
                            "resource_id": device_id,
                            "status": 1,
                            "points": [],
                        }
                    ],
                },
            },
            peer_ip="172.20.0.3",
            token=None,
        )
        await asyncio.sleep(0)

    assert monitor.periods == [
        (
            {"device-1", "device-2"},
            {"device-1", "device-2", "device-3"},
        )
    ]


@pytest.mark.asyncio
async def test_known_resources_are_loaded_and_cached() -> None:
    database = FakeKnownDatabase()
    provider = DatabaseKnownResourceProvider(
        database=database,
        cache_ttl_s=30,
        clock=lambda: 100.0,
    )

    first = await provider()
    second = await provider()

    assert first == KnownResources(
        spaces=frozenset({"space-1"}),
        devices=frozenset({"device-1"}),
        points=frozenset({"point-1"}),
    )
    assert second is first
    assert database.reads == 1


@pytest.mark.asyncio
async def test_unknown_alarm_resource_triggers_drift_monitor() -> None:
    redis = FakeRedis()

    class DriftMonitor:
        def __init__(self) -> None:
            self.unknown: list[str] = []

        async def observe_unknown_resource(
            self,
            resource_id: str,
        ) -> bool:
            self.unknown.append(resource_id)
            return True

    monitor = DriftMonitor()

    async def known_resources() -> KnownResources:
        return KnownResources(
            spaces=frozenset(),
            devices=frozenset(),
            points=frozenset({"known-point"}),
        )

    ingress = EmsPushIngress(
        redis=redis,
        policy_provider=policy,
        drift_monitor=monitor,
        known_resources=known_resources,
    )
    await ingress.receive_alarm(
        {
            "version": "20170714124155",
            "data": {
                "alarms": [
                    {
                        "guid": "alarm-2",
                        "resource_id": "new-point",
                        "msg_type": 1,
                        "event_recover": {
                            "recover_time": 1_721_865_601,
                            "recover_des": "恢复",
                            "recover_by": "EMS",
                        },
                    }
                ]
            },
        },
        peer_ip="172.20.0.3",
        token=None,
    )
    await asyncio.sleep(0)

    assert monitor.unknown == ["new-point"]


@pytest.mark.asyncio
async def test_drift_monitor_failure_does_not_break_stored_ack() -> None:
    redis = FakeRedis()

    class FailingDriftMonitor:
        async def observe_unknown_resource(
            self,
            _resource_id: str,
        ) -> bool:
            raise RuntimeError("drift unavailable")

        async def observe_device_period(
            self,
            _present: set[str],
            _known: set[str],
        ) -> set[str]:
            return set()

    async def known_resources() -> KnownResources:
        return KnownResources(
            spaces=frozenset(),
            devices=frozenset(),
            points=frozenset(),
        )

    ingress = EmsPushIngress(
        redis=redis,
        policy_provider=policy,
        drift_monitor=FailingDriftMonitor(),
        known_resources=known_resources,
    )
    result = await ingress.receive_data(
        {
            "version": "20170714124155",
            "data": {
                "period": 1_721_865_600,
                "page_no": 1,
                "page_size": 1,
                "devices": [
                    {
                        "resource_id": "new-device",
                        "status": 1,
                        "points": [],
                    }
                ],
            },
        },
        peer_ip="172.20.0.3",
        token=None,
    )

    assert result["error_code"] == 0
    assert len(redis.entries) == 1


@pytest.mark.asyncio
async def test_queue_failure_returns_retryable_protocol_error() -> None:
    class FailingRedis(FakeRedis):
        async def eval(
            self,
            _script: str,
            _numkeys: int,
            *_values: str,
        ) -> list[int]:
            raise ConnectionError("redis unavailable")

    redis = FailingRedis()
    app = _collector_app(redis, _loopback_policy)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://collector",
    ) as client:
        response = await client.post(
            "/north/online_data_push",
            json={
                "version": "20170714124155",
                "data": {
                    "period": 1_721_865_600,
                    "page_no": 1,
                    "page_size": 1,
                    "devices": [],
                },
            },
        )

    assert response.status_code == 200
    assert response.json() == {
        "error_code": 1,
        "error_msg": "queue unavailable",
        "data": {"status": False},
    }


@pytest.mark.asyncio
async def test_saturated_data_stream_returns_retryable_error_without_ack() -> None:
    class SaturatedRedis(FakeRedis):
        async def eval(
            self,
            _script: str,
            _numkeys: int,
            *_values: str,
        ) -> list[int]:
            return [-1]

    redis = SaturatedRedis()
    app = _collector_app(redis, _loopback_policy)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://collector",
    ) as client:
        response = await client.post(
            "/north/online_data_push",
            json={
                "version": "20170714124155",
                "data": {
                    "period": 1_721_865_600,
                    "page_no": 1,
                    "page_size": 1,
                    "devices": [],
                },
            },
        )

    assert response.status_code == 200
    assert response.json() == {
        "error_code": 1,
        "error_msg": "queue saturated",
        "data": {"status": False},
    }
    assert redis.entries == []


def test_ingress_lua_deduplicates_before_capacity_without_writing() -> None:
    assert _ENQUEUE_BATCH.index("'EXISTS'") < (_ENQUEUE_BATCH.index("'XLEN'"))
    assert _ENQUEUE_BATCH.index("'XLEN'") < (_ENQUEUE_BATCH.index("'XADD'"))
    assert "seen_keys[dedup_key]" in _ENQUEUE_BATCH


@pytest.mark.asyncio
async def test_saturated_stream_still_acknowledges_an_existing_page() -> None:
    class FullStreamRedis(FakeRedis):
        async def eval(
            self,
            _script: str,
            numkeys: int,
            *values: str,
        ) -> list[int]:
            keys = values[:numkeys]
            arguments = values[numkeys:]
            candidates = [key for key in keys[1:] if key not in self.dedup]
            assert int(arguments[2]) == 32
            if 32 + len(candidates) > int(arguments[2]):
                return [-1]
            return []

    redis = FullStreamRedis()
    redis.dedup.add("dcm:ingress:data:dedup:1721865600:1")
    ingress = EmsPushIngress(
        redis=redis,
        policy_provider=policy,
    )

    result = await ingress.receive_data(
        {
            "version": "20170714124155",
            "data": {
                "period": 1_721_865_600,
                "page_no": 1,
                "page_size": 1,
                "devices": [],
            },
        },
        peer_ip="172.20.0.3",
        token=None,
    )

    assert result == ACK
    assert redis.entries == []


@pytest.mark.asyncio
async def test_future_data_period_is_rejected_before_enqueue() -> None:
    redis = FakeRedis()
    ingress = EmsPushIngress(
        redis=redis,
        policy_provider=policy,
        wall_clock=lambda: datetime.fromtimestamp(100, UTC),
    )

    with pytest.raises(ValueError, match="future"):
        await ingress.receive_data(
            {
                "version": "20170714124155",
                "data": {
                    "period": 401,
                    "page_no": 1,
                    "page_size": 1,
                    "devices": [],
                },
            },
            peer_ip="172.20.0.3",
            token=None,
        )

    assert redis.entries == []


@pytest.mark.asyncio
async def test_drift_observation_cannot_delay_fast_ack() -> None:
    redis = FakeRedis()
    started = asyncio.Event()
    release = asyncio.Event()

    class SlowDriftMonitor:
        async def observe_unknown_resource(
            self,
            _resource_id: str,
        ) -> bool:
            started.set()
            await release.wait()
            return True

        async def observe_device_period(
            self,
            _present: set[str],
            _known: set[str],
        ) -> set[str]:
            return set()

    async def known_resources() -> KnownResources:
        return KnownResources(
            spaces=frozenset(),
            devices=frozenset(),
            points=frozenset(),
        )

    ingress = EmsPushIngress(
        redis=redis,
        policy_provider=policy,
        drift_monitor=SlowDriftMonitor(),
        known_resources=known_resources,
    )
    result = await asyncio.wait_for(
        ingress.receive_data(
            {
                "version": "20170714124155",
                "data": {
                    "period": 1_721_865_600,
                    "page_no": 1,
                    "page_size": 1,
                    "devices": [
                        {
                            "resource_id": "new-device",
                            "status": 1,
                            "points": [],
                        }
                    ],
                },
            },
            peer_ip="172.20.0.3",
            token=None,
        ),
        timeout=0.1,
    )

    assert result["error_code"] == 0
    await asyncio.wait_for(started.wait(), timeout=0.1)
    release.set()
    await ingress.aclose()


@pytest.mark.asyncio
async def test_blocked_drift_observation_queue_is_bounded() -> None:
    redis = FakeRedis()
    started = asyncio.Event()
    release = asyncio.Event()

    class DriftMonitor:
        async def observe_unknown_resource(
            self,
            _resource_id: str,
        ) -> bool:
            return True

        async def observe_device_period(
            self,
            _present: set[str],
            _known: set[str],
        ) -> set[str]:
            return set()

    async def blocked_known_resources() -> KnownResources:
        started.set()
        await release.wait()
        return KnownResources(
            spaces=frozenset(),
            devices=frozenset(),
            points=frozenset(),
        )

    ingress = EmsPushIngress(
        redis=redis,
        policy_provider=policy,
        drift_monitor=DriftMonitor(),
        known_resources=blocked_known_resources,
        max_drift_queue=2,
    )
    for period in range(1, 11):
        await ingress.receive_data(
            {
                "version": "20170714124155",
                "data": {
                    "period": period,
                    "page_no": 1,
                    "page_size": 2,
                    "devices": [
                        {
                            "resource_id": f"device-{period}",
                            "status": 1,
                            "points": [],
                        }
                    ],
                },
            },
            peer_ip="172.20.0.3",
            token=None,
        )
        await asyncio.sleep(0)

    await asyncio.wait_for(started.wait(), timeout=0.1)
    assert ingress.pending_drift_observations <= 2
    assert len(redis.entries) == 10
    release.set()
    await ingress.aclose()


@pytest.mark.asyncio
async def test_collector_shutdown_closes_ingress() -> None:
    class ClosableIngress:
        def __init__(self) -> None:
            self.closed = False

        async def aclose(self) -> None:
            self.closed = True

    ingress = ClosableIngress()
    app = create_collector_app(
        settings=_settings(),
        manager=FakeManager(),
        database=FakePolicyDatabase({}),
        redis_client=FakeRedis(),
        ingress=ingress,
    )

    async with app.router.lifespan_context(app):
        pass

    assert ingress.closed is True


@pytest.mark.asyncio
async def test_data_period_page_and_alarm_lifecycle_are_idempotent() -> None:
    redis = FakeRedis()
    ingress = EmsPushIngress(
        redis=redis,
        policy_provider=policy,
    )
    data_push = {
        "version": "20170714124155",
        "data": {
            "period": 1_721_865_600,
            "page_no": 1,
            "page_size": 1,
            "devices": [],
        },
    }
    for _ in range(2):
        await ingress.receive_data(
            data_push,
            peer_ip="172.20.0.3",
            token=None,
        )
    occurrence = {
        "version": "20170714124155",
        "data": {
            "alarms": [
                {
                    "guid": "alarm-3",
                    "resource_id": "point-1",
                        "msg_type": 0,
                        "event_alarm": {
                            "event_time": 1_721_865_600,
                            "event_level": "1",
                        },
                }
            ]
        },
    }
    for _ in range(2):
        await ingress.receive_alarm(
            occurrence,
            peer_ip="172.20.0.3",
            token=None,
        )
    await ingress.receive_alarm(
        {
            "version": "20170714124155",
            "data": {
                "alarms": [
                    {
                        "guid": "alarm-3",
                        "resource_id": "point-1",
                        "msg_type": 1,
                        "event_recover": {
                            "recover_time": 1_721_865_601,
                        },
                    }
                ]
            },
        },
        peer_ip="172.20.0.3",
        token=None,
    )

    assert [
        (stream, fields["idempotency_key"]) for stream, fields in redis.entries
    ] == [
        ("dcm:ingress:data", "1721865600:1"),
        (
            "dcm:ingress:alarm",
            "alarm-3:0:1721865600",
        ),
        (
            "dcm:ingress:alarm",
            "alarm-3:1:1721865601",
        ),
    ]


def test_enqueue_script_writes_stream_before_dedup_marker() -> None:
    assert "'SETNX'" not in _ENQUEUE_BATCH
    assert "'EXISTS'" in _ENQUEUE_BATCH
    assert _ENQUEUE_BATCH.index("'XADD'") < _ENQUEUE_BATCH.index("'SET'")


@pytest.mark.asyncio
async def test_malformed_alarm_lifecycle_is_rejected_before_enqueue() -> None:
    redis = FakeRedis()
    ingress = EmsPushIngress(
        redis=redis,
        policy_provider=policy,
    )

    with pytest.raises(ValueError, match="event_alarm"):
        await ingress.receive_alarm(
            {
                "version": "20170714124155",
                "data": {
                    "alarms": [
                        {
                            "guid": "alarm-invalid",
                            "resource_id": "point-1",
                            "msg_type": 0,
                            "event_alarm": [],
                        }
                    ]
                },
            },
            peer_ip="172.20.0.3",
            token=None,
        )

    assert redis.entries == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "item",
    [
        {
            "guid": "alarm-missing-section",
            "resource_id": "point-1",
            "msg_type": 0,
        },
        {
            "guid": "alarm-missing-time",
            "resource_id": "point-1",
            "msg_type": 0,
            "event_alarm": {},
        },
        {
            "guid": "alarm-invalid-time",
            "resource_id": "point-1",
            "msg_type": 1,
            "event_recover": {"recover_time": "invalid"},
        },
    ],
)
async def test_alarm_requires_matching_lifecycle_timestamp(
    item: dict[str, Any],
) -> None:
    redis = FakeRedis()
    ingress = EmsPushIngress(
        redis=redis,
        policy_provider=policy,
    )

    with pytest.raises(ValueError, match="time|event_alarm"):
        await ingress.receive_alarm(
            {
                "version": "20170714124155",
                "data": {"alarms": [item]},
            },
            peer_ip="172.20.0.3",
            token=None,
        )

    assert redis.entries == []


@pytest.mark.asyncio
async def test_alarm_string_lifecycle_time_is_canonicalized() -> None:
    redis = FakeRedis()
    ingress = EmsPushIngress(
        redis=redis,
        policy_provider=policy,
    )

    await ingress.receive_alarm(
        {
            "version": "20170714124155",
            "data": {
                "alarms": [
                    {
                        "guid": "alarm:accepted",
                        "resource_id": "point-1",
                        "msg_type": 2,
                        "event_accept": {
                            "accept_time": "1721865602",
                        },
                    }
                ]
            },
        },
        peer_ip="172.20.0.3",
        token=None,
    )

    _, fields = redis.entries[0]
    assert fields["idempotency_key"] == ("alarm%3Aaccepted:2:1721865602")
    queued = json.loads(fields["payload"])
    assert queued["event_accept"]["accept_time"] == 1_721_865_602


@pytest.mark.asyncio
async def test_alarm_batch_uses_one_atomic_redis_round_trip() -> None:
    redis = FakeRedis()
    ingress = EmsPushIngress(
        redis=redis,
        policy_provider=policy,
    )

    await ingress.receive_alarm(
        {
            "version": "20170714124155",
            "data": {
                "alarms": [
                    {
                        "guid": f"alarm-{index}",
                        "resource_id": "point-1",
                            "msg_type": 0,
                            "event_alarm": {
                                "event_time": 1_721_865_600 + index,
                                "event_level": "1",
                            },
                    }
                    for index in range(2)
                ]
            },
        },
        peer_ip="172.20.0.3",
        token=None,
    )

    assert redis.eval_calls == 1
    assert len(redis.entries) == 2


@pytest.mark.asyncio
async def test_duplicate_alarm_items_in_one_batch_enqueue_once() -> None:
    redis = FakeRedis()
    ingress = EmsPushIngress(
        redis=redis,
        policy_provider=policy,
    )
    alarm = {
        "guid": "alarm-duplicate",
        "resource_id": "point-1",
        "msg_type": 0,
        "event_alarm": {
            "event_time": 1_721_865_600,
            "event_level": "1",
        },
    }

    await ingress.receive_alarm(
        {
            "version": "20170714124155",
            "data": {"alarms": [alarm, dict(alarm)]},
        },
        peer_ip="172.20.0.3",
        token=None,
    )

    assert redis.eval_calls == 1
    assert len(redis.entries) == 1


@pytest.mark.asyncio
async def test_alarm_known_resource_refresh_cannot_delay_ack() -> None:
    redis = FakeRedis()
    started = asyncio.Event()
    release = asyncio.Event()

    class DriftMonitor:
        async def observe_unknown_resource(
            self,
            _resource_id: str,
        ) -> bool:
            return True

    async def slow_known_resources() -> KnownResources:
        started.set()
        await release.wait()
        return KnownResources(
            spaces=frozenset(),
            devices=frozenset(),
            points=frozenset(),
        )

    ingress = EmsPushIngress(
        redis=redis,
        policy_provider=policy,
        drift_monitor=DriftMonitor(),
        known_resources=slow_known_resources,
    )
    result = await asyncio.wait_for(
        ingress.receive_alarm(
            {
                "version": "20170714124155",
                "data": {
                    "alarms": [
                        {
                            "guid": "alarm-fast",
                            "resource_id": "point-1",
                                "msg_type": 0,
                                "event_alarm": {
                                    "event_time": 1_721_865_600,
                                    "event_level": "1",
                                },
                        }
                    ]
                },
            },
            peer_ip="172.20.0.3",
            token=None,
        ),
        timeout=0.1,
    )

    assert result["error_code"] == 0
    await asyncio.wait_for(started.wait(), timeout=0.1)
    release.set()
    await ingress.aclose()


@pytest.mark.asyncio
async def test_stalled_queue_is_cut_off_before_ack_budget() -> None:
    class StalledRedis(FakeRedis):
        async def eval(
            self,
            _script: str,
            _numkeys: int,
            *_values: str,
        ) -> list[int]:
            await asyncio.Event().wait()
            return []

    app = _collector_app(StalledRedis(), _loopback_policy)
    response = await asyncio.wait_for(
        AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://collector",
        ).post(
            "/north/online_data_push",
            json={
                "version": "20170714124155",
                "data": {
                    "period": 1_721_865_600,
                    "page_no": 1,
                    "page_size": 1,
                    "devices": [],
                },
            },
        ),
        timeout=1.0,
    )

    assert response.status_code == 200
    # The stage name separates a stalled queue from a slow upload (issue #56).
    assert response.json() == {
        "error_code": 1,
        "error_msg": "process timeout",
        "data": {"status": False},
    }


@pytest.mark.asyncio
async def test_timeouts_are_counted_per_stage() -> None:
    class StalledRedis(FakeRedis):
        async def eval(
            self,
            _script: str,
            _numkeys: int,
            *_values: str,
        ) -> list[int]:
            await asyncio.Event().wait()
            return []

    redis = StalledRedis()
    app = _collector_app(redis, _loopback_policy)
    await asyncio.wait_for(
        AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://collector",
        ).post(
            "/north/online_data_push",
            json={
                "version": "20170714124155",
                "data": {
                    "period": 1_721_865_600,
                    "page_no": 1,
                    "page_size": 1,
                    "devices": [],
                },
            },
        ),
        timeout=1.0,
    )

    assert redis.hashes["dcm:collector:push-timeouts"] == {"process": 1}


@pytest.mark.asyncio
async def test_stalled_authorization_is_reported_as_its_own_stage() -> None:
    async def stalled_policy() -> IngressPolicy:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    app = _collector_app(FakeRedis(), stalled_policy)
    response = await asyncio.wait_for(
        AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://collector",
        ).post(
            "/north/online_data_push",
            json={"version": "20170714124155"},
        ),
        timeout=1.0,
    )

    assert response.json()["error_msg"] == "authorize timeout"


@pytest.mark.asyncio
async def test_slow_upload_is_not_charged_to_the_processing_budget() -> None:
    async def slow_body() -> Any:
        # Longer than the old single 180 ms deadline covering the whole
        # request, but well inside the dedicated body-read budget.
        yield b'{"version":"20170714124155","data":{"period":'
        await asyncio.sleep(0.3)
        yield b'1721865600,"page_no":1,"page_size":1,"devices":[]}}'

    redis = FakeRedis()
    app = _collector_app(redis, _loopback_policy)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://collector",
    ) as client:
        response = await client.post(
            "/north/online_data_push",
            content=slow_body(),
        )

    assert response.json() == {
        "error_code": 0,
        "error_msg": "ok",
        "data": {"status": True},
    }
    assert len(redis.entries) == 1


@pytest.mark.asyncio
async def test_ingress_startup_failure_releases_dependencies() -> None:
    redis = FakeRedis()
    database = FakePolicyDatabase({})
    app = create_collector_app(
        settings=_settings(),
        manager=FakeManager(),
        database=database,
        redis_client=redis,
    )

    with pytest.raises(ValueError, match="version"):
        async with app.router.lifespan_context(app):
            pass

    assert redis.closed is True
    assert database.disposed is True


@pytest.mark.asyncio
async def test_incomplete_period_tracking_is_bounded() -> None:
    redis = FakeRedis()

    class DriftMonitor:
        def __init__(self) -> None:
            self.periods = 0

        async def observe_unknown_resource(
            self,
            _resource_id: str,
        ) -> bool:
            return False

        async def observe_device_period(
            self,
            _present: set[str],
            _known: set[str],
        ) -> set[str]:
            self.periods += 1
            return set()

    monitor = DriftMonitor()

    async def known_resources() -> KnownResources:
        return KnownResources(
            spaces=frozenset(),
            devices=frozenset({"device-1"}),
            points=frozenset(),
        )

    ingress = EmsPushIngress(
        redis=redis,
        policy_provider=policy,
        drift_monitor=monitor,
        known_resources=known_resources,
        max_pending_periods=2,
    )
    for period in (1, 2, 3):
        await ingress.receive_data(
            {
                "version": "20170714124155",
                "data": {
                    "period": period,
                    "page_no": 1,
                    "page_size": 2,
                    "devices": [
                        {
                            "resource_id": "device-1",
                            "status": 1,
                            "points": [],
                        }
                    ],
                },
            },
            peer_ip="172.20.0.3",
            token=None,
        )
        await asyncio.sleep(0)
    await ingress.receive_data(
        {
            "version": "20170714124155",
            "data": {
                "period": 1,
                "page_no": 2,
                "page_size": 2,
                "devices": [
                    {
                        "resource_id": "device-1",
                        "status": 1,
                        "points": [],
                    }
                ],
            },
        },
        peer_ip="172.20.0.3",
        token=None,
    )
    await asyncio.sleep(0)

    assert monitor.periods == 0
    await ingress.aclose()


async def _loopback_policy() -> IngressPolicy:
    return IngressPolicy(
        expected_version="20170714124155",
        allowed_sources=("127.0.0.1",),
    )


def _collector_app(
    redis: FakeRedis,
    policy_provider: Any,
) -> Any:
    return create_collector_app(
        settings=_settings(),
        manager=object(),
        ingress=EmsPushIngress(
            redis=redis,
            policy_provider=policy_provider,
        ),
    )


def _settings() -> Settings:
    return Settings(
        env="test",
        database_url=("postgresql+asyncpg://tester:testpass@database:5432/testdb"),
        redis_url="redis://cache:6379/3",
        secret_key=Fernet.generate_key().decode("ascii"),
        jwt_secret="test-jwt-secret",
        _env_file=None,
    )
