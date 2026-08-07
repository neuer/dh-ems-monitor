from __future__ import annotations

import asyncio
import io
import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import WebSocket
from starlette.websockets import WebSocketDisconnect

from app.api.application import create_app
from app.api.auth import AuthenticatedPrincipal, JwtCodec
from app.api.websocket import WebSocketGateway, _ClientConnection
from app.core.config import Settings


NOW = datetime(2026, 7, 24, tzinfo=UTC)


def codec() -> JwtCodec:
    return JwtCodec(
        secret="test-jwt-secret-with-enough-entropy",
        expire_hours=8,
        wall_clock=lambda: NOW,
    )


def token() -> str:
    return codec().issue(
        AuthenticatedPrincipal(
            username="viewer1",
            display_name="Viewer 1",
            role="viewer",
        )
    )


def ready_payload(*channels: str) -> str:
    return json.dumps(
        {
            "type": "ready",
            "sub": sorted(channels),
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def settings() -> Settings:
    return Settings(
        database_url=(
            "postgresql+asyncpg://tester:testpass@database:5432/testdb"
        ),
        redis_url="redis://cache:6379/3",
        secret_key="test-fernet-key",
        jwt_secret="test-jwt-secret-with-enough-entropy",
        mock_ad_users="viewer1:viewer:devpass",
        _env_file=None,
    )


@dataclass
class FakePubSub:
    messages: asyncio.Queue[dict[str, Any]] = field(
        default_factory=asyncio.Queue
    )
    subscriptions: list[str] = field(default_factory=list)
    closed: bool = False

    async def subscribe(self, channel: str) -> None:
        self.subscriptions.append(channel)
        await self.messages.put(
            {
                "type": "subscribe",
                "channel": channel,
                "data": 1,
            }
        )

    async def get_message(
        self,
        *,
        ignore_subscribe_messages: bool,
        timeout: float,
    ) -> dict[str, Any] | None:
        assert isinstance(ignore_subscribe_messages, bool)
        try:
            return await asyncio.wait_for(
                self.messages.get(),
                timeout=timeout,
            )
        except TimeoutError:
            return None

    async def aclose(self) -> None:
        self.closed = True


@dataclass
class FakeRedis:
    pubsub_value: FakePubSub = field(default_factory=FakePubSub)
    pubsub_calls: int = 0

    def pubsub(self) -> FakePubSub:
        self.pubsub_calls += 1
        return self.pubsub_value


@dataclass
class FakeWebSocket:
    incoming: asyncio.Queue[object] = field(
        default_factory=asyncio.Queue
    )
    accepted: bool = False
    sent: list[str] = field(default_factory=list)
    closed: list[int] = field(default_factory=list)
    send_gate: asyncio.Event | None = None
    send_gate_after: int = 0
    send_started: asyncio.Event = field(default_factory=asyncio.Event)
    close_gate: asyncio.Event | None = None
    close_started: asyncio.Event = field(default_factory=asyncio.Event)
    close_error: BaseException | None = None
    query_params: dict[str, str] = field(default_factory=dict)

    async def accept(self) -> None:
        self.accepted = True

    async def receive_text(self) -> str:
        item = await self.incoming.get()
        if isinstance(item, BaseException):
            raise item
        assert isinstance(item, str)
        return item

    async def send_text(self, payload: str) -> None:
        self.send_started.set()
        if (
            self.send_gate is not None
            and len(self.sent) >= self.send_gate_after
        ):
            await self.send_gate.wait()
        self.sent.append(payload)

    async def close(self, *, code: int) -> None:
        self.close_started.set()
        if self.close_error is not None:
            raise self.close_error
        if self.close_gate is not None:
            await self.close_gate.wait()
        self.closed.append(code)


async def wait_until(
    predicate: Any,
    *,
    attempts: int = 100,
) -> None:
    for _ in range(attempts):
        if predicate():
            return
        await asyncio.sleep(0)
    raise AssertionError("condition was not reached")


@pytest.mark.asyncio
async def test_gateway_authenticates_then_routes_only_subscribed_channel() -> None:
    redis = FakeRedis()
    websocket = FakeWebSocket()
    await websocket.incoming.put(json.dumps({"token": token()}))
    await websocket.incoming.put(
        json.dumps({"sub": ["device:device-1", "alarms"]})
    )
    gateway = WebSocketGateway(
        redis=redis,
        token_codec=codec(),
    )
    await gateway.start()
    serve = asyncio.create_task(gateway.serve(websocket))
    await wait_until(lambda: gateway.connection_count == 1)
    ready = ready_payload("device:device-1", "alarms")
    await wait_until(lambda: websocket.sent == [ready])

    await redis.pubsub_value.messages.put(
        {
            "type": "message",
            "data": (
                '{"ch":"device:device-2","type":"values",'
                '"data":{"status":1,"points":[]}}'
            ),
        }
    )
    expected = (
        '{"ch":"device:device-1","type":"values",'
        '"data":{"status":1,"points":[]}}'
    )
    await redis.pubsub_value.messages.put(
        {"type": "message", "data": expected}
    )
    await wait_until(
        lambda: websocket.sent
        == [
            ready_payload("device:device-1", "alarms"),
            expected,
        ]
    )

    await websocket.incoming.put(WebSocketDisconnect(1000))
    await serve
    await gateway.stop()

    assert websocket.accepted is True
    assert websocket.closed == []
    assert redis.pubsub_value.subscriptions == [
        "dcm:ws:events",
        "dcm:auth:revocations",
    ]
    assert gateway.connection_count == 0


@pytest.mark.asyncio
async def test_gateway_closes_connection_when_access_token_expires() -> None:
    delays: list[float] = []

    async def expire_now(delay: float) -> None:
        delays.append(delay)

    websocket = FakeWebSocket()
    await websocket.incoming.put(json.dumps({"token": token()}))
    await websocket.incoming.put(json.dumps({"sub": ["overview"]}))
    gateway = WebSocketGateway(
        redis=FakeRedis(),
        token_codec=codec(),
        expiry_sleep=expire_now,
    )
    await gateway.start()

    await gateway.serve(websocket)

    assert websocket.sent == [ready_payload("overview")]
    assert websocket.closed == [4401]
    assert delays == [8 * 60 * 60]
    assert gateway.connection_count == 0
    await gateway.stop()


@pytest.mark.asyncio
async def test_subscription_ready_waits_for_redis_subscription() -> None:
    class GatedPubSub(FakePubSub):
        subscribe_started = asyncio.Event()
        subscribe_gate = asyncio.Event()

        async def subscribe(self, channel: str) -> None:
            self.subscribe_started.set()
            await self.subscribe_gate.wait()
            await super().subscribe(channel)

    pubsub = GatedPubSub()
    websocket = FakeWebSocket()
    await websocket.incoming.put(json.dumps({"token": token()}))
    await websocket.incoming.put(
        json.dumps({"sub": ["overview", "alarms"]})
    )
    gateway = WebSocketGateway(
        redis=FakeRedis(pubsub_value=pubsub),
        token_codec=codec(),
        redis_operation_timeout=1,
    )
    serve = asyncio.create_task(gateway.serve(websocket))
    await pubsub.subscribe_started.wait()

    assert websocket.sent == []
    pubsub.subscribe_gate.set()
    await wait_until(lambda: bool(websocket.sent))

    assert json.loads(websocket.sent[0]) == {
        "type": "ready",
        "sub": ["alarms", "overview"],
    }
    await websocket.incoming.put(WebSocketDisconnect(1000))
    await serve
    await gateway.stop()


@pytest.mark.asyncio
async def test_subscription_ready_waits_for_redis_subscribe_ack() -> None:
    class AckGatedPubSub(FakePubSub):
        command_written = asyncio.Event()
        ack_gate = asyncio.Event()

        async def subscribe(self, channel: str) -> None:
            self.subscriptions.append(channel)
            self.command_written.set()

        async def get_message(
            self,
            *,
            ignore_subscribe_messages: bool,
            timeout: float,
        ) -> dict[str, Any] | None:
            if not ignore_subscribe_messages:
                await self.ack_gate.wait()
                return {
                    "type": "subscribe",
                    "channel": self.subscriptions[-1],
                    "data": 1,
                }
            return await super().get_message(
                ignore_subscribe_messages=True,
                timeout=timeout,
            )

    pubsub = AckGatedPubSub()
    websocket = FakeWebSocket()
    await websocket.incoming.put(json.dumps({"token": token()}))
    await websocket.incoming.put(json.dumps({"sub": ["overview"]}))
    gateway = WebSocketGateway(
        redis=FakeRedis(pubsub_value=pubsub),
        token_codec=codec(),
        redis_operation_timeout=1,
    )
    serve = asyncio.create_task(gateway.serve(websocket))
    await pubsub.command_written.wait()
    for _ in range(10):
        await asyncio.sleep(0)

    assert websocket.sent == []
    pubsub.ack_gate.set()
    await wait_until(
        lambda: websocket.sent == [ready_payload("overview")]
    )

    await websocket.incoming.put(WebSocketDisconnect(1000))
    await serve
    await gateway.stop()


@pytest.mark.asyncio
async def test_ready_budget_covers_subscribe_and_ack_operations() -> None:
    class TwoStepPubSub(FakePubSub):
        ack_finished = asyncio.Event()
        acked = 0

        async def subscribe(self, channel: str) -> None:
            self.subscriptions.append(channel)
            await asyncio.sleep(0.15)

        async def get_message(
            self,
            *,
            ignore_subscribe_messages: bool,
            timeout: float,
        ) -> dict[str, Any] | None:
            if not ignore_subscribe_messages:
                await asyncio.sleep(0.15)
                self.acked += 1
                if self.acked == 2:
                    self.ack_finished.set()
                return {
                    "type": "subscribe",
                    "channel": self.subscriptions[-1],
                    "data": 1,
                }
            return await super().get_message(
                ignore_subscribe_messages=True,
                timeout=timeout,
            )

    pubsub = TwoStepPubSub()
    websocket = FakeWebSocket()
    await websocket.incoming.put(json.dumps({"token": token()}))
    await websocket.incoming.put(json.dumps({"sub": ["overview"]}))
    gateway = WebSocketGateway(
        redis=FakeRedis(pubsub_value=pubsub),
        token_codec=codec(),
        redis_operation_timeout=0.2,
    )
    serve = asyncio.create_task(gateway.serve(websocket))

    await pubsub.ack_finished.wait()
    await wait_until(
        lambda: websocket.sent == [ready_payload("overview")]
        or bool(websocket.closed)
    )

    assert websocket.sent == [ready_payload("overview")]
    assert websocket.closed == []
    await websocket.incoming.put(WebSocketDisconnect(1000))
    await serve
    await gateway.stop()


@pytest.mark.asyncio
async def test_invalid_redis_subscribe_ack_closes_client() -> None:
    class InvalidAckPubSub(FakePubSub):
        async def subscribe(self, channel: str) -> None:
            self.subscriptions.append(channel)
            await self.messages.put(
                {
                    "type": "subscribe",
                    "channel": "wrong-channel",
                    "data": 1,
                }
            )

    async def blocked_sleep(_delay: float) -> None:
        await asyncio.Event().wait()

    websocket = FakeWebSocket()
    await websocket.incoming.put(json.dumps({"token": token()}))
    await websocket.incoming.put(json.dumps({"sub": ["overview"]}))
    gateway = WebSocketGateway(
        redis=FakeRedis(pubsub_value=InvalidAckPubSub()),
        token_codec=codec(),
        sleep=blocked_sleep,
    )
    serve = asyncio.create_task(gateway.serve(websocket))

    await wait_until(lambda: websocket.closed == [1012])
    assert websocket.sent == []
    await websocket.incoming.put(WebSocketDisconnect(1000))
    await serve
    await gateway.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("first_message", "close_code"),
    [
        ('{"token":"bad"}', 4401),
        (json.dumps({"token": token(), "extra": True}), 4401),
        ('{"sub":["overview"]}', 4401),
    ],
)
async def test_gateway_rejects_invalid_first_auth_message(
    first_message: str,
    close_code: int,
) -> None:
    websocket = FakeWebSocket()
    await websocket.incoming.put(first_message)
    gateway = WebSocketGateway(
        redis=FakeRedis(),
        token_codec=codec(),
    )

    await gateway.serve(websocket)

    assert websocket.accepted is True
    assert websocket.closed == [close_code]
    assert gateway.connection_count == 0


@pytest.mark.asyncio
async def test_gateway_rejects_duplicate_authentication_field() -> None:
    websocket = FakeWebSocket()
    valid = token()
    await websocket.incoming.put(
        '{"token":'
        + json.dumps(valid)
        + ',"token":'
        + json.dumps(valid)
        + "}"
    )
    gateway = WebSocketGateway(
        redis=FakeRedis(),
        token_codec=codec(),
        subscription_timeout=0.001,
    )

    await gateway.serve(websocket)

    assert websocket.closed == [4401]


@pytest.mark.asyncio
async def test_gateway_rejects_oversized_json_integer_as_protocol_error() -> None:
    websocket = FakeWebSocket()
    await websocket.incoming.put(
        '{"token":' + "9" * 5000 + "}"
    )
    gateway = WebSocketGateway(
        redis=FakeRedis(),
        token_codec=codec(),
    )

    await gateway.serve(websocket)

    assert websocket.closed == [4401]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "subscription",
    [
        {"sub": ["unknown"]},
        {"sub": ["device:"]},
        {"sub": ["overview", "overview"]},
        {"sub": "overview"},
        {"sub": ["overview"], "token": "must-not-repeat"},
    ],
)
async def test_gateway_rejects_invalid_subscription(
    subscription: object,
) -> None:
    websocket = FakeWebSocket()
    await websocket.incoming.put(json.dumps({"token": token()}))
    await websocket.incoming.put(json.dumps(subscription))
    gateway = WebSocketGateway(
        redis=FakeRedis(),
        token_codec=codec(),
    )

    await gateway.serve(websocket)

    assert websocket.closed == [4400]
    assert gateway.connection_count == 0


@pytest.mark.asyncio
async def test_gateway_authentication_timeout_is_bounded() -> None:
    websocket = FakeWebSocket()
    gateway = WebSocketGateway(
        redis=FakeRedis(),
        token_codec=codec(),
        authentication_timeout=0.001,
    )

    await gateway.serve(websocket)

    assert websocket.closed == [4401]


@pytest.mark.asyncio
async def test_gateway_rejects_query_string_token_even_with_valid_frame() -> None:
    websocket = FakeWebSocket(query_params={"token": "must-not-use"})
    await websocket.incoming.put(json.dumps({"token": token()}))
    await websocket.incoming.put(json.dumps({"sub": ["overview"]}))
    await websocket.incoming.put(WebSocketDisconnect(1000))
    gateway = WebSocketGateway(
        redis=FakeRedis(),
        token_codec=codec(),
    )

    await gateway.serve(websocket)

    assert websocket.closed == [4401]
    assert gateway.connection_count == 0


@pytest.mark.asyncio
async def test_gateway_evicts_slow_client_without_blocking_pubsub() -> None:
    send_gate = asyncio.Event()
    websocket = FakeWebSocket(
        send_gate=send_gate,
        send_gate_after=1,
    )
    await websocket.incoming.put(json.dumps({"token": token()}))
    await websocket.incoming.put(json.dumps({"sub": ["overview"]}))
    gateway = WebSocketGateway(
        redis=FakeRedis(),
        token_codec=codec(),
        outbound_queue_size=1,
    )
    await gateway.start()
    serve = asyncio.create_task(gateway.serve(websocket))
    await wait_until(lambda: gateway.connection_count == 1)
    await wait_until(
        lambda: websocket.sent == [ready_payload("overview")]
    )
    websocket.send_started.clear()
    payload = '{"ch":"overview","type":"stats","data":{"online":1}}'

    assert await gateway.dispatch_event(payload) == 1
    await websocket.send_started.wait()
    assert await gateway.dispatch_event(payload) == 1
    assert await gateway.dispatch_event(payload) == 0
    await wait_until(lambda: gateway.connection_count == 0)
    await wait_until(lambda: websocket.closed == [1013])

    send_gate.set()
    await websocket.incoming.put(WebSocketDisconnect(1000))
    await serve
    await gateway.stop()


@pytest.mark.asyncio
async def test_gateway_times_out_a_blocked_network_send() -> None:
    websocket = FakeWebSocket(
        send_gate=asyncio.Event(),
        send_gate_after=1,
    )
    await websocket.incoming.put(json.dumps({"token": token()}))
    await websocket.incoming.put(json.dumps({"sub": ["system"]}))
    gateway = WebSocketGateway(
        redis=FakeRedis(),
        token_codec=codec(),
        send_timeout=0.001,
    )
    serve = asyncio.create_task(gateway.serve(websocket))
    await wait_until(lambda: gateway.connection_count == 1)
    await wait_until(
        lambda: websocket.sent == [ready_payload("system")]
    )

    assert (
        await gateway.dispatch_event(
            '{"ch":"system","type":"health","data":{"ok":true}}'
        )
        == 1
    )
    await wait_until(lambda: gateway.connection_count == 0)
    await wait_until(lambda: websocket.closed == [1013])
    await websocket.incoming.put(WebSocketDisconnect(1000))
    await serve
    await gateway.stop()


@pytest.mark.asyncio
async def test_cancelling_connection_handler_cancels_both_child_loops() -> None:
    websocket = FakeWebSocket()
    await websocket.incoming.put(json.dumps({"token": token()}))
    await websocket.incoming.put(json.dumps({"sub": ["overview"]}))
    gateway = WebSocketGateway(
        redis=FakeRedis(),
        token_codec=codec(),
    )
    serve = asyncio.create_task(gateway.serve(websocket))
    await wait_until(lambda: gateway.connection_count == 1)

    serve.cancel()
    with pytest.raises(asyncio.CancelledError):
        await serve
    await asyncio.sleep(0)

    assert gateway.connection_count == 0
    assert not any(
        not task.done()
        and (
            "WebSocketGateway._send_loop"
            in task.get_coro().__qualname__
            or "WebSocketGateway._receive_loop"
            in task.get_coro().__qualname__
        )
        for task in asyncio.all_tasks()
    )
    await gateway.stop()


@pytest.mark.asyncio
async def test_cancelling_while_listener_lock_is_held_unregisters_client() -> None:
    websocket = FakeWebSocket()
    await websocket.incoming.put(json.dumps({"token": token()}))
    await websocket.incoming.put(json.dumps({"sub": ["overview"]}))
    gateway = WebSocketGateway(
        redis=FakeRedis(),
        token_codec=codec(),
    )
    await gateway._listener_lock.acquire()
    serve = asyncio.create_task(gateway.serve(websocket))
    await wait_until(lambda: gateway.connection_count == 1)

    serve.cancel()
    with pytest.raises(asyncio.CancelledError):
        await serve
    gateway._listener_lock.release()

    assert gateway.connection_count == 0
    await gateway.stop()


@pytest.mark.asyncio
async def test_gateway_subscription_update_atomically_replaces_channels() -> None:
    websocket = FakeWebSocket()
    await websocket.incoming.put(json.dumps({"token": token()}))
    await websocket.incoming.put(json.dumps({"sub": ["overview"]}))
    gateway = WebSocketGateway(
        redis=FakeRedis(),
        token_codec=codec(),
    )
    serve = asyncio.create_task(gateway.serve(websocket))
    await wait_until(lambda: gateway.connection_count == 1)
    await websocket.incoming.put(json.dumps({"sub": ["alarms"]}))
    alarm = '{"ch":"alarms","type":"update","data":{"guid":"a-1"}}'

    for _ in range(100):
        if await gateway.dispatch_event(alarm) == 1:
            break
        await asyncio.sleep(0)
    else:
        raise AssertionError("subscription update was not applied")
    assert (
        await gateway.dispatch_event(
            '{"ch":"overview","type":"stats","data":{"online":1}}'
        )
        == 0
    )
    await wait_until(
        lambda: websocket.sent
        == [
            ready_payload("overview"),
            ready_payload("alarms"),
            alarm,
        ]
    )

    await websocket.incoming.put(WebSocketDisconnect(1000))
    await serve
    await gateway.stop()


@pytest.mark.asyncio
async def test_subscription_ready_cannot_be_overtaken_by_old_channel_event() -> None:
    gateway = WebSocketGateway(
        redis=FakeRedis(),
        token_codec=codec(),
    )
    connections = {
        _ClientConnection(
            websocket=FakeWebSocket(),
            channels=frozenset({"overview"}),
            outbound=asyncio.Queue(maxsize=4),
        )
        for _ in range(2)
    }
    gateway._connections = connections
    slow, target = tuple(connections)
    slow.outbound = asyncio.Queue(maxsize=1)
    slow.outbound.put_nowait("already-full")
    target.outbound = asyncio.Queue(maxsize=4)
    evict_started = asyncio.Event()
    evict_release = asyncio.Event()
    original_evict = gateway._evict

    async def gated_evict(
        connection: _ClientConnection,
        *,
        code: int,
    ) -> None:
        if connection is slow:
            evict_started.set()
            await evict_release.wait()
        await original_evict(connection, code=code)

    gateway._evict = gated_evict  # type: ignore[method-assign]
    event = '{"ch":"overview","type":"stats","data":{"online":1}}'
    dispatch = asyncio.create_task(gateway.dispatch_event(event))
    await asyncio.sleep(0)

    if evict_started.is_set():
        async with gateway._lock:
            target.channels = frozenset({"alarms"})
            target.outbound.put_nowait(ready_payload("alarms"))
        evict_release.set()
        await dispatch
    else:
        await dispatch
        async with gateway._lock:
            target.channels = frozenset({"alarms"})
            target.outbound.put_nowait(ready_payload("alarms"))

    assert list(target.outbound._queue) == [
        event,
        ready_payload("alarms"),
    ]
    await gateway.stop()


@pytest.mark.asyncio
async def test_gateway_enforces_global_connection_limit() -> None:
    gateway = WebSocketGateway(
        redis=FakeRedis(),
        token_codec=codec(),
        max_connections=1,
    )
    first = FakeWebSocket()
    await first.incoming.put(json.dumps({"token": token()}))
    await first.incoming.put(json.dumps({"sub": ["overview"]}))
    first_task = asyncio.create_task(gateway.serve(first))
    await wait_until(lambda: gateway.connection_count == 1)
    second = FakeWebSocket()
    await second.incoming.put(json.dumps({"token": token()}))
    await second.incoming.put(json.dumps({"sub": ["overview"]}))

    await gateway.serve(second)

    assert second.closed == [1013]
    assert gateway.connection_count == 1
    await first.incoming.put(WebSocketDisconnect(1000))
    await first_task
    await gateway.stop()


@pytest.mark.asyncio
async def test_overlimit_connections_are_rejected_before_websocket_accept() -> None:
    gateway = WebSocketGateway(
        redis=FakeRedis(),
        token_codec=codec(),
        max_connections=1,
        send_timeout=0.001,
    )
    first = FakeWebSocket()
    await first.incoming.put(json.dumps({"token": token()}))
    await first.incoming.put(json.dumps({"sub": ["overview"]}))
    first_task = asyncio.create_task(gateway.serve(first))
    await wait_until(lambda: gateway.connection_count == 1)
    excess = [
        FakeWebSocket(close_gate=asyncio.Event())
        for _ in range(50)
    ]

    await asyncio.gather(
        *(gateway.serve(websocket) for websocket in excess)
    )

    assert all(not websocket.accepted for websocket in excess)
    assert gateway.connection_count == 1
    await first.incoming.put(WebSocketDisconnect(1000))
    await first_task
    await gateway.stop()


@pytest.mark.asyncio
async def test_slow_closing_client_still_consumes_connection_capacity() -> None:
    send_gate = asyncio.Event()
    close_gate = asyncio.Event()
    first = FakeWebSocket(
        send_gate=send_gate,
        send_gate_after=1,
        close_gate=close_gate,
    )
    await first.incoming.put(json.dumps({"token": token()}))
    await first.incoming.put(json.dumps({"sub": ["overview"]}))
    gateway = WebSocketGateway(
        redis=FakeRedis(),
        token_codec=codec(),
        max_connections=1,
        outbound_queue_size=1,
        send_timeout=1,
    )
    first_task = asyncio.create_task(gateway.serve(first))
    await wait_until(lambda: gateway.connection_count == 1)
    await wait_until(
        lambda: first.sent == [ready_payload("overview")]
    )
    first.send_started.clear()
    payload = '{"ch":"overview","type":"stats","data":{"online":1}}'
    assert await gateway.dispatch_event(payload) == 1
    await first.send_started.wait()
    assert await gateway.dispatch_event(payload) == 1
    assert await gateway.dispatch_event(payload) == 0
    await first.close_started.wait()
    second = FakeWebSocket()

    await gateway.serve(second)

    assert second.accepted is False
    assert second.closed == [1013]
    send_gate.set()
    close_gate.set()
    await first.incoming.put(WebSocketDisconnect(1000))
    await first_task
    await gateway.stop()


@pytest.mark.asyncio
async def test_redis_failure_closing_client_still_consumes_capacity() -> None:
    class FailingPubSub(FakePubSub):
        async def get_message(
            self,
            *,
            ignore_subscribe_messages: bool,
            timeout: float,
        ) -> dict[str, Any] | None:
            del ignore_subscribe_messages, timeout
            raise ConnectionError("redis unavailable")

    async def blocked_sleep(_delay: float) -> None:
        await asyncio.Event().wait()

    close_gate = asyncio.Event()
    first = FakeWebSocket(close_gate=close_gate)
    await first.incoming.put(json.dumps({"token": token()}))
    await first.incoming.put(json.dumps({"sub": ["system"]}))
    gateway = WebSocketGateway(
        redis=FakeRedis(pubsub_value=FailingPubSub()),
        token_codec=codec(),
        max_connections=1,
        send_timeout=1,
        sleep=blocked_sleep,
    )
    first_task = asyncio.create_task(gateway.serve(first))
    await first.close_started.wait()
    second = FakeWebSocket()

    await gateway.serve(second)

    assert second.accepted is False
    assert second.closed == [1013]
    close_gate.set()
    await first.incoming.put(WebSocketDisconnect(1000))
    await first_task
    await gateway.stop()


@pytest.mark.asyncio
async def test_gateway_connection_limit_includes_unauthenticated_clients() -> None:
    gateway = WebSocketGateway(
        redis=FakeRedis(),
        token_codec=codec(),
        max_connections=1,
    )
    pending = FakeWebSocket()
    pending_task = asyncio.create_task(gateway.serve(pending))
    await wait_until(lambda: pending.accepted)
    second = FakeWebSocket()

    await gateway.serve(second)

    assert second.closed == [1013]
    await pending.incoming.put(WebSocketDisconnect(1000))
    await pending_task
    await gateway.stop()


@pytest.mark.asyncio
async def test_invalid_handshake_cannot_bypass_connection_limit() -> None:
    close_gate = asyncio.Event()
    first = FakeWebSocket(
        query_params={"token": "invalid"},
        close_gate=close_gate,
    )
    gateway = WebSocketGateway(
        redis=FakeRedis(),
        token_codec=codec(),
        max_connections=1,
        send_timeout=1,
    )
    first_task = asyncio.create_task(gateway.serve(first))
    await first.close_started.wait()
    second = FakeWebSocket(query_params={"token": "invalid"})

    await gateway.serve(second)

    assert second.closed == [1013]
    close_gate.set()
    await first_task
    await gateway.stop()


@pytest.mark.asyncio
async def test_gateway_does_not_restart_implicitly_after_stop() -> None:
    redis = FakeRedis()
    gateway = WebSocketGateway(
        redis=redis,
        token_codec=codec(),
    )
    await gateway.start()
    await gateway.stop()
    websocket = FakeWebSocket()
    await websocket.incoming.put(json.dumps({"token": token()}))
    await websocket.incoming.put(json.dumps({"sub": ["overview"]}))
    await websocket.incoming.put(WebSocketDisconnect(1000))

    await gateway.serve(websocket)

    assert websocket.closed == [1012]
    assert redis.pubsub_calls == 0


@pytest.mark.asyncio
async def test_preaccept_client_disconnect_does_not_escape_close() -> None:
    gateway = WebSocketGateway(
        redis=FakeRedis(),
        token_codec=codec(),
    )
    await gateway.stop()
    websocket = FakeWebSocket(
        close_error=OSError("client disconnected"),
    )

    await gateway.serve(websocket)

    assert websocket.accepted is False


@pytest.mark.asyncio
async def test_gateway_ignores_malformed_or_oversized_redis_events() -> None:
    gateway = WebSocketGateway(
        redis=FakeRedis(),
        token_codec=codec(),
        event_max_bytes=128,
    )

    assert await gateway.dispatch_event("not-json") == 0
    assert (
        await gateway.dispatch_event(
            '{"ch":"unknown","type":"stats","data":{}}'
        )
        == 0
    )
    assert (
        await gateway.dispatch_event(
            '{"ch":"overview","type":"stats","data":[]}'
        )
        == 0
    )
    assert await gateway.dispatch_event("x" * 129) == 0


@pytest.mark.asyncio
async def test_gateway_drops_redis_event_with_oversized_json_integer() -> None:
    gateway = WebSocketGateway(
        redis=FakeRedis(),
        token_codec=codec(),
    )
    payload = (
        '{"ch":"overview","type":"stats","data":{"value":'
        + "9" * 5000
        + "}}"
    )

    assert await gateway.dispatch_event(payload) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "invalid_number",
    ["NaN", "Infinity", "-Infinity", "1e9999"],
)
async def test_gateway_rejects_nonfinite_numbers_from_redis(
    invalid_number: str,
) -> None:
    websocket = FakeWebSocket()
    await websocket.incoming.put(json.dumps({"token": token()}))
    await websocket.incoming.put(json.dumps({"sub": ["overview"]}))
    gateway = WebSocketGateway(
        redis=FakeRedis(),
        token_codec=codec(),
    )
    serve = asyncio.create_task(gateway.serve(websocket))
    await wait_until(lambda: gateway.connection_count == 1)

    delivered = await gateway.dispatch_event(
        '{"ch":"overview","type":"stats","data":{"value":'
        + invalid_number
        + "}}"
    )

    assert delivered == 0
    await wait_until(
        lambda: websocket.sent == [ready_payload("overview")]
    )
    await websocket.incoming.put(WebSocketDisconnect(1000))
    await serve
    await gateway.stop()


@pytest.mark.asyncio
async def test_gateway_drops_excessively_nested_redis_json() -> None:
    gateway = WebSocketGateway(
        redis=FakeRedis(),
        token_codec=codec(),
    )
    nested = (
        '{"ch":"overview","type":"stats","data":{"value":'
        + "[" * 10_000
        + "0"
        + "]" * 10_000
        + "}}"
    )

    assert await gateway.dispatch_event(nested) == 0


@pytest.mark.asyncio
async def test_gateway_closes_clients_when_redis_pubsub_fails() -> None:
    class FailingPubSub(FakePubSub):
        async def get_message(
            self,
            *,
            ignore_subscribe_messages: bool,
            timeout: float,
        ) -> dict[str, Any] | None:
            del ignore_subscribe_messages, timeout
            raise ConnectionError("redis unavailable")

    sleeps: list[float] = []

    async def record_sleep(delay: float) -> None:
        sleeps.append(delay)
        await asyncio.Event().wait()

    websocket = FakeWebSocket()
    await websocket.incoming.put(json.dumps({"token": token()}))
    await websocket.incoming.put(json.dumps({"sub": ["system"]}))
    gateway = WebSocketGateway(
        redis=FakeRedis(pubsub_value=FailingPubSub()),
        token_codec=codec(),
        sleep=record_sleep,
    )
    serve = asyncio.create_task(gateway.serve(websocket))

    await wait_until(lambda: websocket.closed == [1012])
    assert gateway.connection_count == 0
    assert sleeps == [1.0]
    await websocket.incoming.put(WebSocketDisconnect(1000))
    await serve
    await gateway.stop()


@pytest.mark.asyncio
async def test_new_client_during_backoff_is_rejected_without_retry() -> None:
    class FailingPubSub(FakePubSub):
        async def get_message(
            self,
            *,
            ignore_subscribe_messages: bool,
            timeout: float,
        ) -> dict[str, Any] | None:
            del ignore_subscribe_messages, timeout
            raise ConnectionError("redis unavailable")

    class SequenceRedis:
        def __init__(self) -> None:
            self.values = [FailingPubSub(), FakePubSub()]
            self.calls = 0

        def pubsub(self) -> FakePubSub:
            value = self.values[min(self.calls, 1)]
            self.calls += 1
            return value
    async def blocked_sleep(_delay: float) -> None:
        await asyncio.Event().wait()

    redis = SequenceRedis()
    gateway = WebSocketGateway(
        redis=redis,
        token_codec=codec(),
        sleep=blocked_sleep,
    )
    first = FakeWebSocket()
    await first.incoming.put(json.dumps({"token": token()}))
    await first.incoming.put(json.dumps({"sub": ["system"]}))
    first_task = asyncio.create_task(gateway.serve(first))
    await wait_until(lambda: first.closed == [1012])
    await first.incoming.put(WebSocketDisconnect(1000))
    await first_task
    second = FakeWebSocket()
    await second.incoming.put(json.dumps({"token": token()}))
    await second.incoming.put(json.dumps({"sub": ["system"]}))
    await second.incoming.put(WebSocketDisconnect(1000))
    await gateway.serve(second)

    assert second.closed == [1012]
    assert redis.calls == 1
    await gateway.stop()


@pytest.mark.asyncio
async def test_concurrent_clients_create_only_one_listener_during_retry() -> None:
    class FailingPubSub(FakePubSub):
        async def get_message(
            self,
            *,
            ignore_subscribe_messages: bool,
            timeout: float,
        ) -> dict[str, Any] | None:
            del ignore_subscribe_messages, timeout
            raise ConnectionError("redis unavailable")

    class SequenceRedis:
        def __init__(self) -> None:
            self.calls = 0

        def pubsub(self) -> FakePubSub:
            self.calls += 1
            return FailingPubSub() if self.calls == 1 else FakePubSub()

    async def blocked_sleep(_delay: float) -> None:
        await asyncio.Event().wait()

    redis = SequenceRedis()
    gateway = WebSocketGateway(
        redis=redis,
        token_codec=codec(),
        sleep=blocked_sleep,
    )
    first = FakeWebSocket()
    await first.incoming.put(json.dumps({"token": token()}))
    await first.incoming.put(json.dumps({"sub": ["system"]}))
    first_task = asyncio.create_task(gateway.serve(first))
    await wait_until(lambda: first.closed == [1012])
    await first.incoming.put(WebSocketDisconnect(1000))
    await first_task
    clients = [FakeWebSocket(), FakeWebSocket()]
    for websocket in clients:
        await websocket.incoming.put(json.dumps({"token": token()}))
        await websocket.incoming.put(json.dumps({"sub": ["system"]}))
        await websocket.incoming.put(WebSocketDisconnect(1000))
    tasks = [
        asyncio.create_task(gateway.serve(websocket))
        for websocket in clients
    ]
    await asyncio.gather(*tasks)

    listener_tasks = [
        task
        for task in asyncio.all_tasks()
        if (
            not task.done()
            and "WebSocketGateway._listen"
            in task.get_coro().__qualname__
        )
    ]
    assert redis.calls == 1
    assert len(listener_tasks) == 1
    assert [websocket.closed for websocket in clients] == [
        [1012],
        [1012],
    ]
    await gateway.stop()
    assert not any(
        not task.done()
        and "WebSocketGateway._listen"
        in task.get_coro().__qualname__
        for task in asyncio.all_tasks()
    )


@pytest.mark.asyncio
async def test_hung_initial_redis_subscribe_closes_client() -> None:
    class HangingPubSub(FakePubSub):
        async def subscribe(self, channel: str) -> None:
            self.subscriptions.append(channel)
            await asyncio.Event().wait()

    async def blocked_sleep(_delay: float) -> None:
        await asyncio.Event().wait()

    websocket = FakeWebSocket()
    await websocket.incoming.put(json.dumps({"token": token()}))
    await websocket.incoming.put(json.dumps({"sub": ["system"]}))
    gateway = WebSocketGateway(
        redis=FakeRedis(pubsub_value=HangingPubSub()),
        token_codec=codec(),
        redis_operation_timeout=0.001,
        sleep=blocked_sleep,
    )
    serve = asyncio.create_task(gateway.serve(websocket))

    await wait_until(
        lambda: websocket.closed == [1012],
        attempts=1000,
    )
    await websocket.incoming.put(WebSocketDisconnect(1000))
    await serve
    await gateway.stop()


@pytest.mark.asyncio
async def test_consecutive_redis_drops_use_exponential_backoff() -> None:
    class DroppingPubSub(FakePubSub):
        async def get_message(
            self,
            *,
            ignore_subscribe_messages: bool,
            timeout: float,
        ) -> dict[str, Any] | None:
            del ignore_subscribe_messages, timeout
            raise ConnectionError("redis dropped")

    class DroppingRedis:
        def pubsub(self) -> DroppingPubSub:
            return DroppingPubSub()

    delays: list[float] = []
    completed = asyncio.Event()

    async def record_sleep(delay: float) -> None:
        delays.append(delay)
        if len(delays) == 4:
            completed.set()
            await asyncio.Event().wait()

    websocket = FakeWebSocket()
    await websocket.incoming.put(json.dumps({"token": token()}))
    await websocket.incoming.put(json.dumps({"sub": ["system"]}))
    gateway = WebSocketGateway(
        redis=DroppingRedis(),
        token_codec=codec(),
        sleep=record_sleep,
    )
    serve = asyncio.create_task(gateway.serve(websocket))

    await completed.wait()
    assert delays == [1.0, 2.0, 4.0, 8.0]
    await websocket.incoming.put(WebSocketDisconnect(1000))
    await serve
    await gateway.stop()


@pytest.mark.asyncio
async def test_gateway_stop_bounds_hung_pubsub_close() -> None:
    class HangingClosePubSub(FakePubSub):
        async def aclose(self) -> None:
            await asyncio.Event().wait()

    websocket = FakeWebSocket()
    await websocket.incoming.put(json.dumps({"token": token()}))
    await websocket.incoming.put(json.dumps({"sub": ["system"]}))
    gateway = WebSocketGateway(
        redis=FakeRedis(pubsub_value=HangingClosePubSub()),
        token_codec=codec(),
        redis_operation_timeout=0.001,
    )
    serve = asyncio.create_task(gateway.serve(websocket))
    await wait_until(lambda: gateway.connection_count == 1)
    await websocket.incoming.put(WebSocketDisconnect(1000))
    await serve

    await asyncio.wait_for(gateway.stop(), timeout=0.1)


def test_api_entry_bounds_websocket_frames_and_keepalive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.entry.api as entry

    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        entry,
        "configure_logging",
        lambda _service: None,
    )
    monkeypatch.setattr(
        entry.uvicorn,
        "run",
        lambda *args, **kwargs: captured.update(kwargs),
    )

    entry.main()

    assert captured["ws_max_size"] == 8192
    assert captured["ws_max_queue"] == 32
    assert captured["ws_ping_interval"] == 20.0
    assert captured["ws_ping_timeout"] == 20.0


def test_uvicorn_websocket_log_redacts_entire_query_string() -> None:
    from app.core.logging import configure_logging

    sink = io.StringIO()
    configure_logging("api", sink=sink)

    logging.getLogger("uvicorn.error").info(
        '127.0.0.1 - "WebSocket /api/v1/ws?token=secret-jwt&x=1" '
        "[accepted]"
    )

    rendered = sink.getvalue()
    assert "secret-jwt" not in rendered
    assert "x=1" not in rendered
    assert "[REDACTED_QUERY]" in rendered


@pytest.mark.asyncio
async def test_application_wires_websocket_route_and_gateway_lifespan() -> None:
    class FakeGateway:
        events: list[str] = []

        async def start(self) -> None:
            self.events.append("start")

        async def stop(self) -> None:
            self.events.append("stop")

        async def serve(self, websocket: WebSocket) -> None:
            self.events.append("serve")
            await websocket.accept()
            await websocket.send_text('{"ok":true}')
            await websocket.close(code=1000)

    gateway = FakeGateway()
    app = create_app(
        settings=settings(),
        websocket_gateway=gateway,
    )

    route = next(
        route
        for route in app.routes
        if getattr(route, "path", None) == "/api/v1/ws"
    )
    websocket = FakeWebSocket()
    async with app.router.lifespan_context(app):
        await route.endpoint(websocket)

    assert gateway.events == ["start", "serve", "stop"]
    assert websocket.sent == ['{"ok":true}']
