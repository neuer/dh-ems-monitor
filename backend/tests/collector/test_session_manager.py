from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from app.collector.application import create_collector_app
from app.collector.client import (
    EmsNorthboundClient,
    EmsProtocolError,
    EmsTransportError,
)
from app.collector.hooks import RedisSessionHooks
from app.collector.session import (
    EmsConnectionConfig,
    EmsSessionManager,
    HeartbeatAction,
    SessionHooks,
    SessionState,
)
from app.collector.token_store import RedisTokenStore
from app.core.config import Settings


@dataclass
class FakeTokenStore:
    value: str | None = None
    checkpoint: datetime | None = None
    events: list[str] = field(default_factory=list)

    async def get(self) -> str | None:
        self.events.append("token:get")
        return self.value

    async def set(self, token: str) -> None:
        self.events.append("token:set")
        self.value = token

    async def clear(self) -> None:
        self.events.append("token:clear")
        self.value = None

    async def get_checkpoint(self) -> datetime | None:
        return self.checkpoint

    async def set_checkpoint(self, value: datetime) -> None:
        self.checkpoint = value


@dataclass
class FakeEmsClient:
    events: list[str]
    login_results: list[str | Exception] = field(
        default_factory=lambda: ["token-1"]
    )
    heartbeat_results: list[None | Exception] = field(default_factory=list)

    async def login(self, config: EmsConnectionConfig) -> str:
        self.events.append(
            f"login:{config.recv_host}:{config.recv_port}"
        )
        result = self.login_results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    async def heartbeat(
        self,
        config: EmsConnectionConfig,
        token: str,
    ) -> None:
        self.events.append("heart")
        result = self.heartbeat_results.pop(0)
        if isinstance(result, Exception):
            raise result

    async def subscribe_data(
        self,
        config: EmsConnectionConfig,
        token: str,
    ) -> None:
        self.events.append("subscribe:data")

    async def subscribe_alarm(
        self,
        config: EmsConnectionConfig,
        token: str,
    ) -> None:
        self.events.append("subscribe:alarm")

    async def logout(
        self,
        config: EmsConnectionConfig,
        token: str,
    ) -> None:
        self.events.append("logout")


def connection_config() -> EmsConnectionConfig:
    return EmsConnectionConfig(
        base_url="http://mock-ems:9000",
        username="admin",
        password=SecretStr("mockpass"),
        version="20170714124155",
        recv_host="collector",
        recv_port=8800,
    )


def make_hooks(events: list[str]) -> SessionHooks:
    async def backfill(start: datetime, end: datetime) -> None:
        assert start < end
        events.append("hook:backfill")

    async def compare(trigger: str) -> None:
        events.append(f"hook:compare:{trigger}")

    async def self_monitor(code: int | None, reason: str, level: int) -> None:
        assert reason
        events.append(f"hook:selfmon:{code}:{level}")

    async def self_monitor_recover(
        alarm_type: str,
        reason: str,
    ) -> None:
        assert alarm_type == "ems_session"
        assert reason
        events.append("hook:selfmon:recover")

    return SessionHooks(
        backfill=backfill,
        config_compare=compare,
        self_monitor=self_monitor,
        self_monitor_recover=self_monitor_recover,
    )


@pytest.mark.asyncio
async def test_login_stores_token_and_subscribes_before_startup_compare() -> None:
    events: list[str] = []
    token_store = FakeTokenStore(events=events)
    client = FakeEmsClient(events=events)

    async def provide_config() -> EmsConnectionConfig:
        return connection_config()

    manager = EmsSessionManager(
        config_provider=provide_config,
        client=client,
        token_store=token_store,
        hooks=make_hooks(events),
    )

    await manager.establish_session(recovering_since=None)

    assert events == [
        "login:collector:8800",
        "token:set",
        "subscribe:data",
        "subscribe:alarm",
        "hook:compare:startup",
    ]
    assert manager.state is SessionState.CONNECTED
    assert manager.token == "token-1"
    assert token_store.value == "token-1"


@pytest.mark.asyncio
async def test_config_compare_hook_can_snapshot_new_session() -> None:
    token_store = FakeTokenStore()
    events: list[str] = []
    snapshots: list[object] = []

    async def provide_config() -> EmsConnectionConfig:
        return connection_config()

    async def compare(_trigger: str) -> None:
        snapshots.append(manager.session_snapshot())

    manager = EmsSessionManager(
        config_provider=provide_config,
        client=FakeEmsClient(events=events),
        token_store=token_store,
        hooks=SessionHooks(config_compare=compare),
    )

    await manager.establish_session(recovering_since=None)

    assert len(snapshots) == 1
    snapshot = snapshots[0]
    assert snapshot is not None
    assert snapshot.token == "token-1"


@pytest.mark.asyncio
async def test_reconnect_orders_subscriptions_backfill_then_compare() -> None:
    events: list[str] = []
    reconnect_time = datetime(2026, 7, 24, 0, 0, tzinfo=UTC)
    disconnected_at = reconnect_time - timedelta(minutes=3)
    token_store = FakeTokenStore(events=events)

    async def provide_config() -> EmsConnectionConfig:
        return connection_config()

    manager = EmsSessionManager(
        config_provider=provide_config,
        client=FakeEmsClient(events=events),
        token_store=token_store,
        hooks=make_hooks(events),
        wall_clock=lambda: reconnect_time,
    )

    await manager.establish_session(recovering_since=disconnected_at)

    assert events == [
        "login:collector:8800",
        "token:set",
        "subscribe:data",
        "subscribe:alarm",
        "hook:backfill",
        "hook:compare:reconnect",
        "hook:selfmon:recover",
    ]


@pytest.mark.asyncio
async def test_two_consecutive_heartbeat_failures_disconnect_and_clear() -> None:
    events: list[str] = []
    token_store = FakeTokenStore(events=events)
    client = FakeEmsClient(
        events=events,
        heartbeat_results=[
            EmsTransportError("unreachable"),
            EmsTransportError("unreachable"),
        ],
    )

    async def provide_config() -> EmsConnectionConfig:
        return connection_config()

    manager = EmsSessionManager(
        config_provider=provide_config,
        client=client,
        token_store=token_store,
        hooks=make_hooks(events),
        heartbeat_fail_threshold=2,
    )
    await manager.establish_session(recovering_since=None)
    last_healthy_at = manager.last_healthy_at
    assert last_healthy_at is not None

    assert await manager.heartbeat_once() is HeartbeatAction.CONTINUE
    assert manager.consecutive_heartbeat_failures == 1
    assert manager.state is SessionState.CONNECTED
    assert manager.disconnected_since == last_healthy_at

    assert await manager.heartbeat_once() is HeartbeatAction.RECONNECT
    assert manager.consecutive_heartbeat_failures == 2
    assert manager.state is SessionState.DISCONNECTED
    assert manager.token is None
    assert token_store.value is None
    assert manager.disconnected_since is not None
    assert "hook:selfmon:None:1" in events


@pytest.mark.asyncio
async def test_dependency_failure_retries_instead_of_killing_session_task() -> None:
    events: list[str] = []
    delays: list[float] = []

    class FlakyTokenStore(FakeTokenStore):
        async def get(self) -> str | None:
            raise RuntimeError("redis unavailable")

    async def provide_config() -> EmsConnectionConfig:
        return connection_config()

    async def stop_after_backoff(delay: float) -> None:
        delays.append(delay)
        raise asyncio.CancelledError

    manager = EmsSessionManager(
        config_provider=provide_config,
        client=FakeEmsClient(events=events),
        token_store=FlakyTokenStore(events=events),
        hooks=make_hooks(events),
        sleep=stop_after_backoff,
    )

    with pytest.raises(asyncio.CancelledError):
        await manager.run()

    assert delays == [1]
    assert manager.state is SessionState.STOPPED


@pytest.mark.asyncio
async def test_run_retries_login_with_one_to_sixty_second_backoff() -> None:
    events: list[str] = []
    delays: list[float] = []
    client = FakeEmsClient(
        events=events,
        login_results=[
            EmsTransportError("offline"),
            EmsTransportError("offline"),
            "token-3",
        ],
        heartbeat_results=[None],
    )

    async def provide_config() -> EmsConnectionConfig:
        return connection_config()

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)
        if delay == 15:
            raise asyncio.CancelledError

    manager = EmsSessionManager(
        config_provider=provide_config,
        client=client,
        token_store=FakeTokenStore(events=events),
        hooks=make_hooks(events),
        sleep=fake_sleep,
    )

    with pytest.raises(asyncio.CancelledError):
        await manager.run()

    assert delays == [1, 2, 15]
    assert events.count("login:collector:8800") == 3
    assert "logout" in events


@pytest.mark.asyncio
async def test_production_backoff_path_caps_at_sixty_seconds() -> None:
    events: list[str] = []
    delays: list[float] = []
    client = FakeEmsClient(
        events=events,
        login_results=[
            EmsTransportError("offline")
            for _ in range(10)
        ],
    )

    async def provide_config() -> EmsConnectionConfig:
        return connection_config()

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)
        if delays == [1, 2, 4, 8, 16, 32, 60, 60, 60]:
            raise asyncio.CancelledError

    manager = EmsSessionManager(
        config_provider=provide_config,
        client=client,
        token_store=FakeTokenStore(events=events),
        hooks=make_hooks(events),
        sleep=fake_sleep,
    )

    with pytest.raises(asyncio.CancelledError):
        await manager.run()

    assert delays == [1, 2, 4, 8, 16, 32, 60, 60, 60]


@pytest.mark.asyncio
async def test_run_restores_redis_token_and_resubscribes_without_login() -> None:
    events: list[str] = []
    checkpoint = datetime(2026, 7, 24, 0, 0, tzinfo=UTC)
    token_store = FakeTokenStore(
        value="persisted-token",
        checkpoint=checkpoint,
        events=events,
    )
    client = FakeEmsClient(
        events=events,
        heartbeat_results=[None],
    )

    async def provide_config() -> EmsConnectionConfig:
        return connection_config()

    async def stop_at_heartbeat(delay: float) -> None:
        assert delay == 15
        raise asyncio.CancelledError

    manager = EmsSessionManager(
        config_provider=provide_config,
        client=client,
        token_store=token_store,
        hooks=make_hooks(events),
        wall_clock=lambda: checkpoint + timedelta(minutes=2),
        sleep=stop_at_heartbeat,
    )

    with pytest.raises(asyncio.CancelledError):
        await manager.run()

    assert "login:collector:8800" not in events
    assert events[:6] == [
        "token:get",
        "token:set",
        "heart",
        "subscribe:data",
        "subscribe:alarm",
        "hook:backfill",
    ]
    assert "hook:compare:reconnect" in events
    assert "logout" in events


@pytest.mark.asyncio
async def test_restore_failure_does_not_advance_backfill_checkpoint() -> None:
    events: list[str] = []
    delays: list[float] = []
    original_checkpoint = datetime(2026, 7, 24, 0, 0, tzinfo=UTC)
    current_time = original_checkpoint + timedelta(minutes=2)
    backfill_starts: list[datetime] = []

    class SubscribeOnceFailsClient(FakeEmsClient):
        failed = False

        async def subscribe_data(
            self,
            config: EmsConnectionConfig,
            token: str,
        ) -> None:
            self.events.append("subscribe:data")
            if not self.failed:
                self.failed = True
                raise EmsTransportError("subscribe interrupted")

    async def provide_config() -> EmsConnectionConfig:
        return connection_config()

    async def backfill(start: datetime, end: datetime) -> None:
        assert start < end
        backfill_starts.append(start)

    async def compare(trigger: str) -> None:
        events.append(f"hook:compare:{trigger}")

    async def fake_sleep(delay: float) -> None:
        nonlocal current_time
        delays.append(delay)
        if delay == 1:
            current_time += timedelta(minutes=1)
            return
        raise asyncio.CancelledError

    manager = EmsSessionManager(
        config_provider=provide_config,
        client=SubscribeOnceFailsClient(
            events=events,
            login_results=["replacement-token"],
            heartbeat_results=[None],
        ),
        token_store=FakeTokenStore(
            value="persisted-token",
            checkpoint=original_checkpoint,
            events=events,
        ),
        hooks=SessionHooks(
            backfill=backfill,
            config_compare=compare,
        ),
        wall_clock=lambda: current_time,
        sleep=fake_sleep,
    )

    with pytest.raises(asyncio.CancelledError):
        await manager.run()

    assert delays == [1, 15]
    assert backfill_starts == [original_checkpoint]


@pytest.mark.asyncio
async def test_restart_without_token_backfills_from_last_checkpoint() -> None:
    events: list[str] = []
    checkpoint = datetime(2026, 7, 24, 0, 0, tzinfo=UTC)
    token_store = FakeTokenStore(
        checkpoint=checkpoint,
        events=events,
    )

    async def provide_config() -> EmsConnectionConfig:
        return connection_config()

    async def stop_at_heartbeat(delay: float) -> None:
        assert delay == 15
        raise asyncio.CancelledError

    manager = EmsSessionManager(
        config_provider=provide_config,
        client=FakeEmsClient(events=events),
        token_store=token_store,
        hooks=make_hooks(events),
        wall_clock=lambda: checkpoint + timedelta(minutes=2),
        sleep=stop_at_heartbeat,
    )

    with pytest.raises(asyncio.CancelledError):
        await manager.run()

    assert events[:6] == [
        "token:get",
        "login:collector:8800",
        "token:set",
        "subscribe:data",
        "subscribe:alarm",
        "hook:backfill",
    ]
    assert "hook:compare:reconnect" in events


@pytest.mark.asyncio
async def test_subscribe_code_two_relogs_in_without_backoff() -> None:
    events: list[str] = []
    delays: list[float] = []

    class SubscribeOnceFailsClient(FakeEmsClient):
        failed = False

        async def subscribe_data(
            self,
            config: EmsConnectionConfig,
            token: str,
        ) -> None:
            self.events.append("subscribe:data")
            if not self.failed:
                self.failed = True
                raise EmsProtocolError(2, "session invalid")

    client = SubscribeOnceFailsClient(
        events=events,
        login_results=["token-1", "token-2"],
    )

    async def provide_config() -> EmsConnectionConfig:
        return connection_config()

    async def stop_at_heartbeat(delay: float) -> None:
        delays.append(delay)
        if delay == 15:
            raise asyncio.CancelledError

    manager = EmsSessionManager(
        config_provider=provide_config,
        client=client,
        token_store=FakeTokenStore(events=events),
        hooks=make_hooks(events),
        sleep=stop_at_heartbeat,
    )

    with pytest.raises(asyncio.CancelledError):
        await manager.run()

    assert events.count("login:collector:8800") == 2
    assert delays == [15]


@pytest.mark.asyncio
async def test_cancellation_after_login_still_logs_out() -> None:
    events: list[str] = []
    subscribed = asyncio.Event()

    class BlockingSubscribeClient(FakeEmsClient):
        async def subscribe_data(
            self,
            config: EmsConnectionConfig,
            token: str,
        ) -> None:
            self.events.append("subscribe:data")
            subscribed.set()
            await asyncio.Event().wait()

    async def provide_config() -> EmsConnectionConfig:
        return connection_config()

    manager = EmsSessionManager(
        config_provider=provide_config,
        client=BlockingSubscribeClient(events=events),
        token_store=FakeTokenStore(events=events),
        hooks=make_hooks(events),
    )

    await manager.start()
    await asyncio.wait_for(subscribed.wait(), timeout=1)
    await manager.stop()

    assert "logout" in events


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [2, 106])
async def test_token_and_timeout_codes_request_immediate_relogin(
    code: int,
) -> None:
    events: list[str] = []
    client = FakeEmsClient(
        events=events,
        heartbeat_results=[EmsProtocolError(code, "session invalid")],
    )

    async def provide_config() -> EmsConnectionConfig:
        return connection_config()

    manager = EmsSessionManager(
        config_provider=provide_config,
        client=client,
        token_store=FakeTokenStore(events=events),
        hooks=make_hooks(events),
    )
    await manager.establish_session(recovering_since=None)

    assert await manager.heartbeat_once() is HeartbeatAction.RELOGIN
    assert manager.next_reconnect_delay == 0
    assert manager.state is SessionState.DISCONNECTED
    assert manager.token is None


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [3, 100])
async def test_fatal_codes_stop_retries_and_emit_level_one_alarm(
    code: int,
) -> None:
    events: list[str] = []
    client = FakeEmsClient(
        events=events,
        heartbeat_results=[EmsProtocolError(code, "fatal")],
    )

    async def provide_config() -> EmsConnectionConfig:
        return connection_config()

    manager = EmsSessionManager(
        config_provider=provide_config,
        client=client,
        token_store=FakeTokenStore(events=events),
        hooks=make_hooks(events),
    )
    await manager.establish_session(recovering_since=None)

    assert await manager.heartbeat_once() is HeartbeatAction.STOP
    assert manager.state is SessionState.FATAL
    assert f"hook:selfmon:{code}:1" in events


@pytest.mark.asyncio
async def test_northbound_client_uses_v223_envelope_and_token_header() -> None:
    requests: list[httpx.Request] = []
    responses = iter(
        [
            {
                "error_code": 0,
                "error_msg": "ok",
                "data": {"token": "opaque-token"},
            },
            {"error_code": 0, "error_msg": "ok", "data": {}},
            {"error_code": 0, "error_msg": "ok", "data": {}},
            {"error_code": 0, "error_msg": "ok", "data": {}},
            {"error_code": 0, "error_msg": "ok", "data": {}},
        ]
    )

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=next(responses))

    transport = httpx.MockTransport(handler)
    client = EmsNorthboundClient(
        http_client=httpx.AsyncClient(transport=transport),
    )
    config = connection_config()

    token = await client.login(config)
    await client.heartbeat(config, token)
    await client.subscribe_data(config, token)
    await client.subscribe_alarm(config, token)
    await client.logout(config, token)
    await client.aclose()

    assert token == "opaque-token"
    assert [request.url.path for request in requests] == [
        "/north/login",
        "/north/heart",
        "/north/online_data_subscribe",
        "/north/online_alarm_subscribe",
        "/north/logout",
    ]
    login_body = json.loads(requests[0].content)
    assert login_body == {
        "version": config.version,
        "data": {
            "ip": "collector",
            "port": "8800",
            "username": "admin",
            "password": "mockpass",
        },
    }
    assert "token" not in requests[0].headers
    assert requests[1].headers["token"] == "opaque-token"
    assert json.loads(requests[1].content) == {
        "version": config.version,
        "data": {},
    }
    assert all(
        request.headers["token"] == "opaque-token"
        for request in requests[1:]
    )


@pytest.mark.asyncio
async def test_spot_list_retries_and_caches_singular_request_key() -> None:
    requests: list[httpx.Request] = []
    responses = iter(
        [
            {
                "error_code": 1,
                "error_msg": "params error",
                "data": {},
            },
            {
                "error_code": 0,
                "error_msg": "ok",
                "data": {
                    "resource_count": 0,
                    "devices": [],
                },
            },
            {
                "error_code": 0,
                "error_msg": "ok",
                "data": {
                    "resource_count": 0,
                    "devices": [],
                },
            },
        ]
    )

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=next(responses))

    client = EmsNorthboundClient(
        http_client=httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        )
    )

    await client.get_spot_list(
        connection_config(),
        "opaque",
        ["device-1"],
    )
    await client.get_spot_list(
        connection_config(),
        "opaque",
        ["device-2"],
    )
    await client.aclose()

    bodies = [json.loads(request.content)["data"] for request in requests]
    assert bodies == [
        {"resource_ids": ["device-1"]},
        {"resource_id": ["device-1"]},
        {"resource_id": ["device-2"]},
    ]


@pytest.mark.asyncio
async def test_protocol_errors_do_not_expose_token_or_password() -> None:
    secret_token = "never-log-this-token"

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "error_code": 100,
                "error_msg": "user name or password is wrong",
                "data": {},
            },
        )

    client = EmsNorthboundClient(
        http_client=httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        )
    )

    with pytest.raises(EmsProtocolError) as captured:
        await client.heartbeat(connection_config(), secret_token)
    await client.aclose()

    assert captured.value.code == 100
    assert secret_token not in repr(captured.value)
    assert "mockpass" not in repr(captured.value)


@pytest.mark.asyncio
async def test_redis_token_store_round_trips_without_logging_value() -> None:
    class FakeRedis:
        def __init__(self) -> None:
            self.values: dict[str, bytes] = {}

        async def get(self, key: str) -> bytes | None:
            return self.values.get(key)

        async def set(self, key: str, value: str) -> None:
            self.values[key] = value.encode()

        async def delete(self, *keys: str) -> None:
            for key in keys:
                self.values.pop(key, None)

    redis = FakeRedis()
    store = RedisTokenStore(redis)

    assert await store.get() is None
    assert await store.get_checkpoint() is None
    await store.set("opaque-token")
    assert "dcm:ems:connected_since" not in redis.values
    checkpoint = datetime(2026, 7, 24, 0, 0, tzinfo=UTC)
    await store.set_checkpoint(checkpoint)
    assert redis.values["dcm:ems:connected_since"] == (
        checkpoint.isoformat().encode()
    )
    assert await store.get() == "opaque-token"
    assert await store.get_checkpoint() == checkpoint
    await store.clear()
    assert await store.get() is None
    assert "dcm:ems:connected_since" not in redis.values
    assert await store.get_checkpoint() == checkpoint
    assert "opaque-token" not in repr(store)


@pytest.mark.asyncio
async def test_redis_hooks_publish_recovery_work_in_call_order() -> None:
    class FakeRedis:
        def __init__(self) -> None:
            self.entries: list[tuple[str, dict[str, str]]] = []

        async def xadd(
            self,
            stream: str,
            fields: dict[str, str],
        ) -> None:
            self.entries.append((stream, fields))

    redis = FakeRedis()
    hooks = RedisSessionHooks(redis)
    start = datetime(2026, 7, 24, 0, 0, tzinfo=UTC)
    end = start + timedelta(minutes=2)

    await hooks.backfill(start, end)
    await hooks.config_compare("reconnect")
    await hooks.self_monitor(100, "credential rejected", 1)
    await hooks.self_monitor_recover(
        "ems_session",
        "EMS session restored",
    )

    assert [fields["type"] for _, fields in redis.entries] == [
        "backfill",
        "config_compare",
        "self_monitor",
        "self_monitor_recover",
    ]
    assert all(
        stream == "dcm:collector:jobs"
        for stream, _ in redis.entries
    )
    assert redis.entries[0][1]["window_start"] == start.isoformat()
    assert redis.entries[1][1]["trigger"] == "reconnect"
    assert redis.entries[2][1]["level"] == "1"
    assert redis.entries[3][1]["alarm_type"] == "ems_session"


@pytest.mark.asyncio
async def test_collector_lifespan_starts_and_stops_session_manager() -> None:
    class FakeManager:
        def __init__(self) -> None:
            self.events: list[str] = []
            self.is_running = True
            self.state = SessionState.CONNECTED

        async def start(self) -> None:
            self.events.append("start")

        async def stop(self) -> None:
            self.events.append("stop")

    manager = FakeManager()
    settings = Settings(
        database_url=(
            "postgresql+asyncpg://tester:testpass@database:5432/testdb"
        ),
        redis_url="redis://cache:6379/3",
        secret_key="test-fernet-key",
        jwt_secret="test-jwt-secret",
        _env_file=None,
    )
    app = create_collector_app(settings=settings, manager=manager)

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            response = await client.get("/healthz")
            assert manager.events == ["start"]

    assert response.json() == {"status": "ok", "service": "collector"}
    assert manager.events == ["start", "stop"]


@pytest.mark.asyncio
async def test_collector_health_fails_when_session_task_is_not_running() -> None:
    class DeadManager:
        is_running = False
        state = SessionState.DISCONNECTED

        async def start(self) -> None:
            return None

        async def stop(self) -> None:
            return None

    settings = Settings(
        database_url=(
            "postgresql+asyncpg://tester:testpass@database:5432/testdb"
        ),
        redis_url="redis://cache:6379/3",
        secret_key="test-fernet-key",
        jwt_secret="test-jwt-secret",
        _env_file=None,
    )
    app = create_collector_app(settings=settings, manager=DeadManager())

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            response = await client.get("/healthz")

    assert response.status_code == 503
    assert response.json() == {
        "status": "error",
        "service": "collector",
        "session": "disconnected",
    }


@pytest.mark.asyncio
async def test_collector_shutdown_disposes_database_when_stop_fails() -> None:
    events: list[str] = []

    class FailingManager:
        is_running = True
        state = SessionState.CONNECTED

        async def start(self) -> None:
            events.append("start")

        async def stop(self) -> None:
            events.append("stop")
            raise RuntimeError("stop failed")

    class FakeDatabase:
        async def dispose(self) -> None:
            events.append("dispose")

    settings = Settings(
        database_url=(
            "postgresql+asyncpg://tester:testpass@database:5432/testdb"
        ),
        redis_url="redis://cache:6379/3",
        secret_key="test-fernet-key",
        jwt_secret="test-jwt-secret",
        _env_file=None,
    )
    app = create_collector_app(
        settings=settings,
        manager=FailingManager(),
        database=FakeDatabase(),
    )

    with pytest.raises(RuntimeError, match="stop failed"):
        async with app.router.lifespan_context(app):
            assert events == ["start"]

    assert events == ["start", "stop", "dispose"]
