"""Issue #53: an established session must react to revocation, not expiry."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import HTTPException

from app.api.auth import (
    AuthenticatedPrincipal,
    AuthenticationService,
    AuthenticationUnavailableError,
    JwtCodec,
    TokenValidationError,
)
from app.api.security import validate_access_token
from app.api.session_state import (
    REVOCATION_CHANNEL,
    SessionState,
    SessionStateError,
    decode_state,
    encode_state,
    jti_revocation_message,
    parse_revocation,
    state_key,
    user_revocation_message,
)
from app.api.websocket import WebSocketGateway, _ClientConnection


NOW = datetime(2026, 8, 7, tzinfo=UTC)


def codec() -> JwtCodec:
    return JwtCodec(
        secret="test-jwt-secret-with-enough-entropy",
        expire_hours=8,
        wall_clock=lambda: NOW,
    )


def principal(
    *,
    role: str = "admin",
    auth_version: int = 3,
) -> AuthenticatedPrincipal:
    return AuthenticatedPrincipal(
        username="tong",
        display_name="Tong",
        role=role,  # type: ignore[arg-type]
        auth_version=auth_version,
    )


@dataclass
class FakeRedis:
    values: dict[str, str] = field(default_factory=dict)
    published: list[tuple[str, str]] = field(default_factory=list)
    fail_on_get: bool = False

    async def get(self, key: str) -> str | None:
        if self.fail_on_get:
            raise ConnectionError("redis is down")
        return self.values.get(key)

    async def set(self, key: str, value: str, *, ex: int) -> None:
        assert ex > 0
        self.values[key] = value

    async def publish(self, channel: str, payload: str) -> None:
        self.published.append((channel, payload))


@dataclass
class FakeWebSocket:
    closed: list[int] = field(default_factory=list)

    async def close(self, code: int) -> None:
        self.closed.append(code)


class FakeVerifier:
    async def verify(
        self,
        username: str,
        password: str,
    ) -> AuthenticatedPrincipal:
        return principal(auth_version=1)


class FakeLimiter:
    async def reserve_attempt(
        self,
        username: str,
        *,
        client_ip: str = "",
    ) -> str:
        return "reservation"

    async def record_failure(
        self,
        username: str,
        reservation: str,
        *,
        client_ip: str = "",
    ) -> int:
        return 1

    async def record_success(
        self,
        username: str,
        reservation: str,
        *,
        client_ip: str = "",
    ) -> None:
        return None

    async def release_reservation(
        self,
        username: str,
        reservation: str,
        *,
        client_ip: str = "",
    ) -> None:
        return None


class FakeRepository:
    """Stands in for the row whose auth_version the login transaction reads."""

    async def record_login(
        self,
        incoming: AuthenticatedPrincipal,
        *,
        client_ip: str,
    ) -> AuthenticatedPrincipal:
        return principal(auth_version=6)


def connection(
    *,
    username: str = "tong",
    jti: str = "jti-1",
    auth_version: int = 3,
) -> _ClientConnection:
    return _ClientConnection(
        websocket=FakeWebSocket(),  # type: ignore[arg-type]
        channels=frozenset({"overview"}),
        outbound=asyncio.Queue(maxsize=4),
        username=username,
        jti=jti,
        auth_version=auth_version,
    )


async def settle() -> None:
    for _ in range(50):
        await asyncio.sleep(0)


def test_session_state_round_trips_and_rejects_malformed_documents() -> None:
    state = SessionState(auth_version=7, disabled=True, role="viewer")

    assert decode_state(encode_state(state)) == state
    assert decode_state('{"v":1,"d":false}') == SessionState(
        auth_version=1,
        disabled=False,
        role=None,
    )
    for malformed in (
        "not json",
        "[]",
        '{"v":0,"d":false}',
        '{"v":true,"d":false}',
        '{"v":1,"d":"no"}',
        '{"v":1,"d":false,"r":"root"}',
    ):
        with pytest.raises(SessionStateError):
            decode_state(malformed)


def test_parse_revocation_rejects_untrusted_shapes() -> None:
    assert parse_revocation(
        user_revocation_message("tong", 5)
    ) == parse_revocation('{"kind":"user","sub":"tong","v":5}')
    notice = parse_revocation(jti_revocation_message("abc"))
    assert notice is not None and notice.jti == "abc"

    for malformed in (
        "not json",
        "[]",
        '{"kind":"user","sub":"tong"}',
        '{"kind":"user","sub":"","v":1}',
        '{"kind":"user","sub":"tong","v":0}',
        '{"kind":"jti"}',
        '{"kind":"other"}',
        b"\xff",
        123,
    ):
        assert parse_revocation(malformed) is None


@pytest.mark.asyncio
async def test_http_rejects_token_minted_before_the_epoch_bump() -> None:
    redis = FakeRedis()
    token = codec().issue(principal(auth_version=3))
    redis.values[state_key("tong")] = encode_state(
        SessionState(auth_version=4, disabled=False, role="admin")
    )

    with pytest.raises(TokenValidationError):
        await validate_access_token(
            codec=codec(),
            token=token,
            redis=redis,
        )


@pytest.mark.asyncio
async def test_http_rejects_disabled_user_immediately() -> None:
    redis = FakeRedis()
    token = codec().issue(principal(auth_version=3))
    redis.values[state_key("tong")] = encode_state(
        SessionState(auth_version=3, disabled=True, role="admin")
    )

    with pytest.raises(TokenValidationError):
        await validate_access_token(
            codec=codec(),
            token=token,
            redis=redis,
        )


@pytest.mark.asyncio
async def test_http_downgrades_role_from_server_state_not_jwt_claim() -> None:
    redis = FakeRedis()
    token = codec().issue(principal(role="admin", auth_version=3))
    redis.values[state_key("tong")] = encode_state(
        SessionState(auth_version=3, disabled=False, role="viewer")
    )

    access = await validate_access_token(
        codec=codec(),
        token=token,
        redis=redis,
    )

    assert access.principal.role == "viewer"


@pytest.mark.asyncio
async def test_http_accepts_when_no_revocation_landed_in_the_window() -> None:
    redis = FakeRedis()
    token = codec().issue(principal(auth_version=3))

    access = await validate_access_token(
        codec=codec(),
        token=token,
        redis=redis,
    )

    assert access.principal.role == "admin"
    assert access.auth_version == 3


@pytest.mark.asyncio
async def test_unreadable_state_never_reads_as_no_revocation() -> None:
    redis = FakeRedis()
    token = codec().issue(principal(auth_version=3))
    redis.values[state_key("tong")] = "{corrupt"

    with pytest.raises(TokenValidationError):
        await validate_access_token(
            codec=codec(),
            token=token,
            redis=redis,
            env="dev",
        )
    with pytest.raises(HTTPException) as unavailable:
        await validate_access_token(
            codec=codec(),
            token=token,
            redis=redis,
            env="prod",
        )
    assert unavailable.value.status_code == 503


@pytest.mark.asyncio
async def test_user_revocation_drops_only_stale_connections() -> None:
    gateway = WebSocketGateway(redis=FakeRedis(), token_codec=codec())
    stale = connection(jti="jti-old", auth_version=3)
    refreshed = connection(jti="jti-new", auth_version=4)
    other_user = connection(username="viewer1", jti="jti-v", auth_version=1)
    gateway._connections = {stale, refreshed, other_user}

    dropped = await gateway.apply_revocation(
        user_revocation_message("tong", 4)
    )
    await settle()

    assert dropped == 1
    assert stale.websocket.closed == [4401]
    assert refreshed.websocket.closed == []
    assert other_user.websocket.closed == []
    assert gateway.connection_count == 2


@pytest.mark.asyncio
async def test_logout_revocation_drops_only_that_token() -> None:
    gateway = WebSocketGateway(redis=FakeRedis(), token_codec=codec())
    signed_out = connection(jti="jti-1")
    sibling = connection(jti="jti-2")
    gateway._connections = {signed_out, sibling}

    dropped = await gateway.apply_revocation(
        jti_revocation_message("jti-1")
    )
    await settle()

    assert dropped == 1
    assert signed_out.websocket.closed == [4401]
    assert sibling.websocket.closed == []


@pytest.mark.asyncio
async def test_malformed_revocation_notice_drops_nobody() -> None:
    gateway = WebSocketGateway(redis=FakeRedis(), token_codec=codec())
    live = connection()
    gateway._connections = {live}

    assert await gateway.apply_revocation('{"kind":"bogus"}') == 0
    assert await gateway.apply_revocation(None) == 0
    assert live.websocket.closed == []


@pytest.mark.asyncio
async def test_periodic_sweep_closes_sessions_when_notice_was_lost() -> None:
    redis = FakeRedis()
    redis.values[state_key("tong")] = encode_state(
        SessionState(auth_version=9, disabled=False, role="admin")
    )
    gateway = WebSocketGateway(redis=redis, token_codec=codec())
    stale = connection(auth_version=3)
    gateway._connections = {stale}

    dropped = await gateway.revalidate_sessions()
    await settle()

    assert dropped == 1
    assert stale.websocket.closed == [4401]


@pytest.mark.asyncio
async def test_periodic_sweep_closes_revoked_jti_without_epoch_bump() -> None:
    redis = FakeRedis()
    redis.values["dcm:auth:revoked:jti-1"] = "1"
    gateway = WebSocketGateway(redis=redis, token_codec=codec())
    signed_out = connection(jti="jti-1")
    live = connection(jti="jti-2")
    gateway._connections = {signed_out, live}

    dropped = await gateway.revalidate_sessions()
    await settle()

    assert dropped == 1
    assert signed_out.websocket.closed == [4401]
    assert live.websocket.closed == []


@pytest.mark.asyncio
async def test_sweep_keeps_connections_when_redis_is_unreachable() -> None:
    redis = FakeRedis(fail_on_get=True)
    gateway = WebSocketGateway(redis=redis, token_codec=codec())
    live = connection()
    gateway._connections = {live}

    assert await gateway.revalidate_sessions() == 0
    assert live.websocket.closed == []


@pytest.mark.asyncio
async def test_sweep_reads_state_once_per_user() -> None:
    redis = FakeRedis()
    reads: list[str] = []
    original_get = redis.get

    async def counting_get(key: str) -> str | None:
        reads.append(key)
        return await original_get(key)

    redis.get = counting_get  # type: ignore[method-assign]
    gateway = WebSocketGateway(redis=redis, token_codec=codec())
    gateway._connections = {
        connection(jti="jti-1"),
        connection(jti="jti-2"),
        connection(jti="jti-3"),
    }

    await gateway.revalidate_sessions()

    assert reads.count(state_key("tong")) == 1


@pytest.mark.asyncio
async def test_revalidation_loop_survives_a_failing_sweep() -> None:
    redis = FakeRedis()
    gateway = WebSocketGateway(
        redis=redis,
        token_codec=codec(),
        revalidation_interval_s=0.001,
    )
    sweeps = 0

    async def flaky_sweep() -> int:
        nonlocal sweeps
        sweeps += 1
        if sweeps == 1:
            raise RuntimeError("transient")
        return 0

    gateway.revalidate_sessions = flaky_sweep  # type: ignore[method-assign]
    await gateway.start()
    for _ in range(200):
        if sweeps >= 2:
            break
        await asyncio.sleep(0.001)
    await gateway.stop()

    assert sweeps >= 2


@pytest.mark.asyncio
async def test_gateway_routes_revocations_from_the_dedicated_channel() -> None:
    class RoutingPubSub:
        def __init__(self) -> None:
            self.messages: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
            self.subscriptions: list[str] = []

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
            try:
                return await asyncio.wait_for(
                    self.messages.get(),
                    timeout=timeout,
                )
            except TimeoutError:
                return None

        async def aclose(self) -> None:
            return None

    pubsub = RoutingPubSub()

    class PubSubRedis(FakeRedis):
        def pubsub(self) -> RoutingPubSub:
            return pubsub

    gateway = WebSocketGateway(
        redis=PubSubRedis(),
        token_codec=codec(),
    )
    stale = connection(auth_version=1)
    gateway._connections = {stale}
    assert await gateway._ensure_listener() is True

    await pubsub.messages.put(
        {
            "type": "message",
            "channel": REVOCATION_CHANNEL,
            "data": user_revocation_message("tong", 2),
        }
    )
    for _ in range(200):
        if stale.websocket.closed:
            break
        await asyncio.sleep(0.001)
    await gateway.stop()

    assert pubsub.subscriptions == ["dcm:ws:events", REVOCATION_CHANNEL]
    assert stale.websocket.closed == [4401]


@pytest.mark.asyncio
async def test_logout_denylists_and_announces_the_token() -> None:
    redis = FakeRedis()
    service = AuthenticationService(
        verifier=FakeVerifier(),
        limiter=FakeLimiter(),
        repository=FakeRepository(),
        token_codec=codec(),
    )

    await service.revoke_token(
        jti="jti-1",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        redis=redis,
    )

    assert redis.values["dcm:auth:revoked:jti-1"] == "1"
    assert redis.published == [
        (REVOCATION_CHANNEL, jti_revocation_message("jti-1"))
    ]


@pytest.mark.asyncio
async def test_login_mirrors_the_epoch_before_handing_out_a_token() -> None:
    redis = FakeRedis()
    service = AuthenticationService(
        verifier=FakeVerifier(),
        limiter=FakeLimiter(),
        repository=FakeRepository(),
        token_codec=codec(),
        redis=redis,
        state_ttl_s=3600,
    )

    result = await service.login(
        username="tong",
        password="devpass",
        client_ip="192.0.2.15",
    )

    assert decode_state(redis.values[state_key("tong")]) == SessionState(
        auth_version=6,
        disabled=False,
        role="admin",
    )
    assert codec().decode_with_expiry(result.token).auth_version == 6


@pytest.mark.asyncio
async def test_login_fails_closed_when_the_epoch_cannot_be_mirrored() -> None:
    class BrokenRedis(FakeRedis):
        async def set(self, key: str, value: str, *, ex: int) -> None:
            raise ConnectionError("redis is down")

    service = AuthenticationService(
        verifier=FakeVerifier(),
        limiter=FakeLimiter(),
        repository=FakeRepository(),
        token_codec=codec(),
        redis=BrokenRedis(),
        state_ttl_s=3600,
    )

    with pytest.raises(AuthenticationUnavailableError):
        await service.login(
            username="tong",
            password="devpass",
            client_ip="192.0.2.15",
        )


@pytest.mark.asyncio
async def test_event_channel_payloads_are_not_treated_as_revocations() -> None:
    gateway = WebSocketGateway(redis=FakeRedis(), token_codec=codec())
    live = connection()
    gateway._connections = {live}

    delivered = await gateway.dispatch_event(
        json.dumps(
            {
                "ch": "overview",
                "type": "stats",
                "data": {"online": 1},
            }
        )
    )

    assert delivered == 1
    assert live.websocket.closed == []
