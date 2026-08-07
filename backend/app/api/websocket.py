from __future__ import annotations

import asyncio
import inspect
import json
import logging
import math
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Any

from starlette.websockets import WebSocket, WebSocketDisconnect

from fastapi import HTTPException

from app.api.auth import JwtCodec, TokenValidationError
from app.api.security import validate_access_token
from app.api.session_state import (
    REVOCATION_CHANNEL,
    SessionState,
    SessionStateError,
    is_jti_revoked,
    load_session_state,
    parse_revocation,
)


class _StateOutcome(Enum):
    """Distinguishes "Redis is down" from "Redis returned garbage"."""

    UNAVAILABLE = "unavailable"
    UNREADABLE = "unreadable"


LOGGER = logging.getLogger("api.websocket")
_REDIS_CHANNEL = "dcm:ws:events"
_SUBSCRIBED_CHANNELS = (_REDIS_CHANNEL, REVOCATION_CHANNEL)
_STATIC_CHANNELS = frozenset({"overview", "alarms", "system"})


class WebSocketProtocolError(ValueError):
    """A client or Redis message violates the bounded WS contract."""


@dataclass(eq=False, slots=True)
class _ClientConnection:
    websocket: WebSocket
    channels: frozenset[str]
    outbound: asyncio.Queue[str]
    closing: bool = False
    # Session identity, so a revocation can unseat this connection without
    # waiting for the token to expire (issue #53).
    username: str = ""
    jti: str = ""
    auth_version: int = 1


class WebSocketGateway:
    """Authenticate clients and fan one Redis subscription out safely."""

    def __init__(
        self,
        *,
        redis: Any,
        token_codec: JwtCodec,
        authentication_timeout: float = 5.0,
        subscription_timeout: float = 5.0,
        send_timeout: float = 2.0,
        redis_operation_timeout: float = 2.0,
        redis_stable_reset: float = 60.0,
        client_message_max_bytes: int = 8192,
        event_max_bytes: int = 1_048_576,
        max_connections: int = 500,
        max_channels: int = 100,
        outbound_queue_size: int = 32,
        revalidation_interval_s: float = 30.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        expiry_sleep: Callable[
            [float], Awaitable[None]
        ] = asyncio.sleep,
        revalidation_sleep: Callable[
            [float], Awaitable[None]
        ] = asyncio.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if (
            authentication_timeout <= 0
            or subscription_timeout <= 0
            or send_timeout <= 0
            or redis_operation_timeout <= 0
            or redis_stable_reset <= 0
            or client_message_max_bytes <= 0
            or event_max_bytes <= 0
            or max_connections <= 0
            or max_channels <= 0
            or outbound_queue_size <= 0
            or revalidation_interval_s <= 0
        ):
            raise ValueError("invalid WebSocket gateway bounds")
        self._redis = redis
        self._token_codec = token_codec
        self._auth_env = "dev"  # overridden from Settings.env by create_app
        self._authentication_timeout = authentication_timeout
        self._subscription_timeout = subscription_timeout
        self._send_timeout = send_timeout
        self._redis_operation_timeout = redis_operation_timeout
        self._redis_stable_reset = redis_stable_reset
        self._client_message_max_bytes = client_message_max_bytes
        self._event_max_bytes = event_max_bytes
        self._max_connections = max_connections
        self._max_channels = max_channels
        self._outbound_queue_size = outbound_queue_size
        self._revalidation_interval_s = revalidation_interval_s
        self._sleep = sleep
        self._expiry_sleep = expiry_sleep
        self._revalidation_sleep = revalidation_sleep
        self._monotonic = monotonic
        self._revalidation_task: asyncio.Task[None] | None = None
        self._connections: set[_ClientConnection] = set()
        self._pending: dict[int, WebSocket] = {}
        self._closing: dict[int, WebSocket] = {}
        self._lock = asyncio.Lock()
        self._listener_lock = asyncio.Lock()
        self._listener_task: asyncio.Task[None] | None = None
        self._listener_retrying = False
        self._listener_ready = asyncio.Event()
        self._listener_transition = asyncio.Event()
        self._retry_delay = 1.0
        self._background_tasks: set[asyncio.Task[None]] = set()
        self._started = True

    @property
    def connection_count(self) -> int:
        return len(self._connections)

    async def start(self) -> None:
        async with self._listener_lock:
            self._started = True
            if (
                self._revalidation_task is None
                or self._revalidation_task.done()
            ):
                self._revalidation_task = asyncio.create_task(
                    self._revalidate_loop(),
                    name="dcm-ws-session-revalidation",
                )

    async def stop(self) -> None:
        async with self._listener_lock:
            self._started = False
            self._listener_ready.clear()
            self._listener_transition.set()
            listener = self._listener_task
            self._listener_task = None
            self._listener_retrying = False
            revalidation = self._revalidation_task
            self._revalidation_task = None
        if listener is not None:
            listener.cancel()
            await asyncio.gather(listener, return_exceptions=True)
        if revalidation is not None:
            revalidation.cancel()
            await asyncio.gather(revalidation, return_exceptions=True)
        async with self._lock:
            connections = tuple(self._connections)
            pending_websockets = tuple(self._pending.values())
            self._connections.clear()
            self._pending.clear()
            for connection in connections:
                connection.closing = True
        if connections or pending_websockets:
            await asyncio.gather(
                *(
                    self._safe_close(
                        connection.websocket,
                        code=1012,
                    )
                    for connection in connections
                ),
                *(
                    self._safe_close(websocket, code=1012)
                    for websocket in pending_websockets
                ),
                return_exceptions=True,
            )
        tasks = tuple(self._background_tasks)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def serve(self, websocket: WebSocket) -> None:
        reservation = await self._reserve(websocket)
        if reservation != "ok":
            await self._safe_close(
                websocket,
                code=1012 if reservation == "stopped" else 1013,
            )
            return
        pending = True
        active_connection: _ClientConnection | None = None
        try:
            await websocket.accept()
            if _has_handshake_credentials(websocket):
                await self._safe_close(websocket, code=4401)
                return
            try:
                auth_message = await asyncio.wait_for(
                    self._receive_object(websocket),
                    timeout=self._authentication_timeout,
                )
                token = self._authentication_token(auth_message)
                # Issue #35: honor jti/disabled denylist like HTTP Bearer auth.
                access = await validate_access_token(
                    codec=self._token_codec,
                    token=token,
                    redis=self._redis,
                    env=self._auth_env,
                )
            except (
                TimeoutError,
                TokenValidationError,
                WebSocketProtocolError,
                HTTPException,
            ):
                await self._safe_close(websocket, code=4401)
                return
            except WebSocketDisconnect:
                return

            try:
                subscription = await asyncio.wait_for(
                    self._receive_object(websocket),
                    timeout=self._subscription_timeout,
                )
                channels = self._subscription_channels(subscription)
            except (TimeoutError, WebSocketProtocolError):
                await self._safe_close(websocket, code=4400)
                return
            except WebSocketDisconnect:
                return

            connection = _ClientConnection(
                websocket=websocket,
                channels=channels,
                outbound=asyncio.Queue(
                    maxsize=self._outbound_queue_size
                ),
                username=access.principal.username,
                jti=access.jti,
                auth_version=access.principal.auth_version,
            )
            if not await self._activate(connection):
                await self._safe_close(websocket, code=1012)
                return
            active_connection = connection
            pending = False
            if not await self._ensure_listener():
                await self._close_active(connection, code=1012)
                return
            if not await self._send_payload(
                websocket,
                _ready_payload(channels),
            ):
                await self._close_active(connection, code=1013)
                return

            sender = asyncio.create_task(
                self._send_loop(connection),
                name=f"dcm-ws-client-send-{id(connection)}",
            )
            receiver = asyncio.create_task(
                self._receive_loop(connection),
                name=f"dcm-ws-client-receive-{id(connection)}",
            )
            expiry = asyncio.create_task(
                self._expire_connection(
                    connection,
                    access.expires_in_s,
                ),
                name=f"dcm-ws-client-expiry-{id(connection)}",
            )
            tasks = (sender, receiver, expiry)
            try:
                _, unfinished = await asyncio.wait(
                    tasks,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in unfinished:
                    task.cancel()
                if unfinished:
                    await asyncio.gather(
                        *unfinished,
                        return_exceptions=True,
                    )
            finally:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(
                    *tasks,
                    return_exceptions=True,
                )
        finally:
            if active_connection is not None:
                await self._unregister(active_connection)
            if pending:
                await self._release_pending(websocket)

    async def dispatch_event(self, raw_event: object) -> int:
        parsed = self._valid_event(raw_event)
        if parsed is None:
            return 0
        channel, serialized = parsed
        evicted: list[_ClientConnection] = []
        delivered = 0
        async with self._lock:
            for connection in tuple(self._connections):
                if (
                    connection.closing
                    or channel not in connection.channels
                ):
                    continue
                try:
                    connection.outbound.put_nowait(serialized)
                except asyncio.QueueFull:
                    connection.closing = True
                    self._connections.discard(connection)
                    self._closing[id(connection.websocket)] = (
                        connection.websocket
                    )
                    evicted.append(connection)
                else:
                    delivered += 1
        for connection in evicted:
            self._spawn_close(connection.websocket, code=1013)
        return delivered

    async def apply_revocation(self, raw_notice: object) -> int:
        """Drop connections named by a revocation notice with WS code 4401."""
        notice = parse_revocation(raw_notice)
        if notice is None:
            return 0
        if notice.kind == "jti":
            def matches(connection: _ClientConnection) -> bool:
                return connection.jti == notice.jti
        else:
            def matches(connection: _ClientConnection) -> bool:
                return (
                    connection.username == notice.username
                    and connection.auth_version < notice.auth_version
                )
        return await self._evict_matching(matches)

    async def _evict_matching(
        self,
        predicate: Callable[[_ClientConnection], bool],
    ) -> int:
        async with self._lock:
            doomed = tuple(
                connection
                for connection in self._connections
                if not connection.closing and predicate(connection)
            )
            for connection in doomed:
                connection.closing = True
                self._connections.discard(connection)
                self._closing[id(connection.websocket)] = (
                    connection.websocket
                )
        for connection in doomed:
            self._spawn_close(connection.websocket, code=4401)
        return len(doomed)

    async def _revalidate_loop(self) -> None:
        """Catch revocations whose Pub/Sub notice never arrived (issue #53)."""
        while True:
            await self._revalidation_sleep(self._revalidation_interval_s)
            if not self._started:
                return
            try:
                await self.revalidate_sessions()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOGGER.warning(
                    "WebSocket session revalidation failed error_type=%s",
                    type(exc).__name__,
                )

    async def revalidate_sessions(self) -> int:
        """Re-read session state for every live connection and evict stale."""
        async with self._lock:
            connections = tuple(
                connection
                for connection in self._connections
                if not connection.closing
            )
        if not connections:
            return 0
        # A transient Redis failure must not drop every client, so an
        # unreadable state leaves that connection alone until the next sweep.
        states: dict[str, SessionState | _StateOutcome | None] = {}
        stale: set[int] = set()
        for connection in connections:
            username = connection.username
            if username not in states:
                states[username] = await self._session_state(username)
            if await self._session_is_stale(
                connection,
                states[username],
            ):
                stale.add(id(connection))
        return await self._evict_matching(
            lambda connection: id(connection) in stale
        )

    async def _session_state(
        self,
        username: str,
    ) -> SessionState | _StateOutcome | None:
        try:
            return await load_session_state(self._redis, username)
        except SessionStateError:
            return _StateOutcome.UNREADABLE
        except Exception:
            return _StateOutcome.UNAVAILABLE

    async def _session_is_stale(
        self,
        connection: _ClientConnection,
        state: SessionState | _StateOutcome | None,
    ) -> bool:
        if state is _StateOutcome.UNAVAILABLE:
            return False
        if state is _StateOutcome.UNREADABLE:
            return True
        if isinstance(state, SessionState) and (
            state.disabled
            or connection.auth_version < state.auth_version
        ):
            return True
        try:
            return await is_jti_revoked(self._redis, connection.jti)
        except Exception:
            return False

    async def _reserve(self, websocket: WebSocket) -> str:
        async with self._lock:
            if not self._started:
                return "stopped"
            if (
                len(self._connections)
                + len(self._pending)
                + len(self._closing)
                >= self._max_connections
            ):
                return "full"
            self._pending[id(websocket)] = websocket
            return "ok"

    async def _activate(
        self,
        connection: _ClientConnection,
    ) -> bool:
        async with self._lock:
            if self._pending.pop(id(connection.websocket), None) is None:
                return False
            self._connections.add(connection)
            return True

    async def _release_pending(self, websocket: WebSocket) -> None:
        async with self._lock:
            self._pending.pop(id(websocket), None)

    async def _unregister(
        self,
        connection: _ClientConnection,
    ) -> None:
        async with self._lock:
            connection.closing = True
            self._connections.discard(connection)

    async def _evict(
        self,
        connection: _ClientConnection,
        *,
        code: int,
    ) -> None:
        async with self._lock:
            if connection.closing:
                return
            connection.closing = True
            self._connections.discard(connection)
            self._closing[id(connection.websocket)] = (
                connection.websocket
            )
        self._spawn_close(connection.websocket, code=code)

    async def _close_active(
        self,
        connection: _ClientConnection,
        *,
        code: int,
    ) -> None:
        async with self._lock:
            if connection.closing:
                return
            connection.closing = True
            self._connections.discard(connection)
            self._closing[id(connection.websocket)] = (
                connection.websocket
            )
        await self._close_and_release(
            connection.websocket,
            code=code,
        )

    async def _disconnect_active(self, *, code: int) -> None:
        async with self._lock:
            connections = tuple(self._connections)
            self._connections.clear()
            for connection in connections:
                connection.closing = True
                self._closing[id(connection.websocket)] = (
                    connection.websocket
                )
        for connection in connections:
            self._spawn_close(connection.websocket, code=code)

    def _spawn_close(
        self,
        websocket: WebSocket,
        *,
        code: int,
    ) -> None:
        task = asyncio.create_task(
            self._close_and_release(websocket, code=code)
        )
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def _close_and_release(
        self,
        websocket: WebSocket,
        *,
        code: int,
    ) -> None:
        try:
            await self._safe_close(websocket, code=code)
        finally:
            async with self._lock:
                self._closing.pop(id(websocket), None)

    async def _send_loop(
        self,
        connection: _ClientConnection,
    ) -> None:
        try:
            while not connection.closing:
                payload = await connection.outbound.get()
                await asyncio.wait_for(
                    connection.websocket.send_text(payload),
                    timeout=self._send_timeout,
                )
        except TimeoutError:
            await self._evict(connection, code=1013)
        except (OSError, RuntimeError, WebSocketDisconnect):
            return

    async def _expire_connection(
        self,
        connection: _ClientConnection,
        delay_s: float,
    ) -> None:
        await self._expiry_sleep(max(0, delay_s))
        await self._close_active(connection, code=4401)

    async def _receive_loop(
        self,
        connection: _ClientConnection,
    ) -> None:
        while not connection.closing:
            try:
                message = await self._receive_object(
                    connection.websocket
                )
                channels = self._subscription_channels(message)
            except WebSocketDisconnect:
                return
            except WebSocketProtocolError:
                await self._safe_close(
                    connection.websocket,
                    code=4400,
                )
                return
            async with self._lock:
                if connection.closing:
                    return
                connection.channels = channels
                try:
                    connection.outbound.put_nowait(
                        _ready_payload(channels)
                    )
                except asyncio.QueueFull:
                    pass
                else:
                    continue
            await self._evict(connection, code=1013)

    async def _ensure_listener(self) -> bool:
        async with self._listener_lock:
            if not self._started or self._listener_retrying:
                return False
            task = self._listener_task
            if (
                task is not None
                and not task.done()
                and self._listener_ready.is_set()
            ):
                return True
            if task is None or task.done():
                self._listener_ready.clear()
                self._listener_transition.clear()
                self._listener_task = asyncio.create_task(
                    self._listen(),
                    name="dcm-ws-redis-listener",
                )
                task = self._listener_task
        try:
            await asyncio.wait_for(
                self._listener_transition.wait(),
                timeout=(
                    len(_SUBSCRIBED_CHANNELS)
                    * ((2 * self._redis_operation_timeout) + 0.05)
                )
                + 0.1,
            )
        except TimeoutError:
            return False
        async with self._listener_lock:
            return (
                self._started
                and self._listener_task is task
                and not task.done()
                and self._listener_ready.is_set()
            )

    async def _listen(self) -> None:
        while self._started:
            self._listener_retrying = False
            self._listener_ready.clear()
            self._listener_transition.clear()
            pubsub: Any | None = None
            try:
                pubsub = self._redis.pubsub()
                for channel in _SUBSCRIBED_CHANNELS:
                    await asyncio.wait_for(
                        pubsub.subscribe(channel),
                        timeout=self._redis_operation_timeout,
                    )
                    confirmation = await asyncio.wait_for(
                        pubsub.get_message(
                            ignore_subscribe_messages=False,
                            timeout=self._redis_operation_timeout,
                        ),
                        timeout=self._redis_operation_timeout + 0.05,
                    )
                    if not _valid_subscription_confirmation(
                        confirmation,
                        channel,
                    ):
                        raise WebSocketProtocolError(
                            "invalid Redis subscription confirmation"
                        )
                self._listener_ready.set()
                self._listener_transition.set()
                connected_at = self._monotonic()
                while self._started:
                    message = await asyncio.wait_for(
                        pubsub.get_message(
                            ignore_subscribe_messages=True,
                            timeout=1.0,
                        ),
                        timeout=max(
                            self._redis_operation_timeout,
                            1.1,
                        ),
                    )
                    if (
                        self._monotonic() - connected_at
                        >= self._redis_stable_reset
                    ):
                        self._retry_delay = 1.0
                    if (
                        isinstance(message, Mapping)
                        and message.get("type") == "message"
                    ):
                        if _is_revocation_channel(
                            message.get("channel")
                        ):
                            await self.apply_revocation(
                                message.get("data")
                            )
                        else:
                            await self.dispatch_event(
                                message.get("data")
                            )
            except asyncio.CancelledError:
                self._listener_ready.clear()
                self._listener_transition.set()
                raise
            except Exception as exc:
                LOGGER.warning(
                    "WebSocket Redis listener retrying error_type=%s",
                    type(exc).__name__,
                )
                self._listener_ready.clear()
                self._listener_retrying = True
                await self._disconnect_active(code=1012)
                self._listener_transition.set()
                delay = self._retry_delay
                self._retry_delay = min(delay * 2, 60.0)
                await self._sleep(delay)
            finally:
                if pubsub is not None:
                    await _close_pubsub(
                        pubsub,
                        timeout=self._redis_operation_timeout,
                    )

    async def _send_payload(
        self,
        websocket: WebSocket,
        payload: str,
    ) -> bool:
        try:
            await asyncio.wait_for(
                websocket.send_text(payload),
                timeout=self._send_timeout,
            )
        except (
            TimeoutError,
            OSError,
            RuntimeError,
            WebSocketDisconnect,
        ):
            return False
        return True

    async def _receive_object(
        self,
        websocket: WebSocket,
    ) -> Mapping[str, Any]:
        try:
            raw = await websocket.receive_text()
        except WebSocketDisconnect:
            raise
        except Exception as exc:
            raise WebSocketProtocolError(
                "invalid WebSocket frame"
            ) from exc
        try:
            encoded_length = len(raw.encode("utf-8"))
        except (AttributeError, UnicodeEncodeError) as exc:
            raise WebSocketProtocolError(
                "invalid WebSocket message"
            ) from exc
        if encoded_length > self._client_message_max_bytes:
            raise WebSocketProtocolError("invalid WebSocket message")
        message = _strict_json_loads(raw)
        if not isinstance(message, Mapping):
            raise WebSocketProtocolError("invalid WebSocket object")
        return message

    @staticmethod
    def _authentication_token(
        message: Mapping[str, Any],
    ) -> str:
        if set(message) != {"token"}:
            raise WebSocketProtocolError("invalid authentication message")
        token = message.get("token")
        if not isinstance(token, str):
            raise WebSocketProtocolError("invalid authentication message")
        return token

    def _subscription_channels(
        self,
        message: Mapping[str, Any],
    ) -> frozenset[str]:
        if set(message) != {"sub"}:
            raise WebSocketProtocolError("invalid subscription message")
        raw_channels = message.get("sub")
        if (
            not isinstance(raw_channels, list)
            or not raw_channels
            or len(raw_channels) > self._max_channels
            or any(
                not isinstance(channel, str)
                for channel in raw_channels
            )
        ):
            raise WebSocketProtocolError("invalid subscription message")
        channels = frozenset(raw_channels)
        if (
            len(channels) != len(raw_channels)
            or any(
                not _valid_channel(channel)
                for channel in channels
            )
        ):
            raise WebSocketProtocolError("invalid subscription channel")
        return channels

    def _valid_event(
        self,
        raw_event: object,
    ) -> tuple[str, str] | None:
        try:
            if isinstance(raw_event, bytes):
                serialized = raw_event.decode("utf-8")
            elif isinstance(raw_event, str):
                serialized = raw_event
            else:
                return None
            if len(serialized.encode("utf-8")) > self._event_max_bytes:
                return None
            event = _strict_json_loads(serialized)
            if (
                not isinstance(event, Mapping)
                or set(event) != {"ch", "type", "data"}
                or not isinstance(event.get("ch"), str)
                or not _valid_channel(event["ch"])
                or not isinstance(event.get("type"), str)
                or not 1 <= len(event["type"]) <= 64
                or any(ord(char) < 32 for char in event["type"])
                or not isinstance(event.get("data"), Mapping)
            ):
                return None
            return event["ch"], serialized
        except (
            json.JSONDecodeError,
            UnicodeDecodeError,
            UnicodeEncodeError,
            WebSocketProtocolError,
        ):
            return None

    async def _safe_close(
        self,
        websocket: WebSocket,
        *,
        code: int,
    ) -> None:
        try:
            await asyncio.wait_for(
                websocket.close(code=code),
                timeout=self._send_timeout,
            )
        except (
            TimeoutError,
            OSError,
            RuntimeError,
            WebSocketDisconnect,
        ):
            pass


def _valid_channel(channel: str) -> bool:
    if channel in _STATIC_CHANNELS:
        return True
    prefix = "device:"
    if not channel.startswith(prefix):
        return False
    resource_id = channel[len(prefix) :]
    return (
        bool(resource_id)
        and resource_id == resource_id.strip()
        and len(resource_id) <= 256
        and all(ord(character) >= 32 for character in resource_id)
    )


def _ready_payload(channels: frozenset[str]) -> str:
    return json.dumps(
        {
            "type": "ready",
            "sub": sorted(channels),
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _valid_subscription_confirmation(
    message: object,
    expected_channel: str,
) -> bool:
    if not isinstance(message, Mapping):
        return False
    message_type = message.get("type")
    channel = message.get("channel")
    subscription_count = message.get("data")
    return (
        message_type in {"subscribe", b"subscribe"}
        and channel in {expected_channel, expected_channel.encode()}
        and isinstance(subscription_count, int)
        and not isinstance(subscription_count, bool)
        and subscription_count >= 1
    )


def _is_revocation_channel(channel: object) -> bool:
    if isinstance(channel, bytes):
        try:
            channel = channel.decode("utf-8")
        except UnicodeDecodeError:
            return False
    return channel == REVOCATION_CHANNEL


def _has_handshake_credentials(websocket: WebSocket) -> bool:
    forbidden = {"token", "access_token", "jwt"}
    try:
        query_params = getattr(websocket, "query_params", {})
        cookies = getattr(websocket, "cookies", {})
        headers = getattr(websocket, "headers", {})
        if any(str(key).casefold() in forbidden for key in query_params):
            return True
        if any(str(key).casefold() in forbidden for key in cookies):
            return True
        authorization = headers.get("authorization")
    except (AttributeError, TypeError):
        return True
    return authorization is not None


def _strict_json_loads(serialized: str) -> Any:
    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise WebSocketProtocolError("duplicate JSON key")
            result[key] = value
        return result

    def reject_constant(_value: str) -> None:
        raise WebSocketProtocolError("invalid JSON constant")

    def finite_float(value: str) -> float:
        result = float(value)
        if not math.isfinite(result):
            raise WebSocketProtocolError("invalid JSON number")
        return result

    if not _json_nesting_within(serialized, maximum=64):
        raise WebSocketProtocolError("JSON nesting is too deep")
    try:
        return json.loads(
            serialized,
            object_pairs_hook=unique_object,
            parse_constant=reject_constant,
            parse_float=finite_float,
        )
    except WebSocketProtocolError:
        raise
    except (json.JSONDecodeError, RecursionError, ValueError) as exc:
        raise WebSocketProtocolError("invalid WebSocket JSON") from exc


def _json_nesting_within(serialized: str, *, maximum: int) -> bool:
    depth = 0
    in_string = False
    escaped = False
    for character in serialized:
        if in_string:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                in_string = False
            continue
        if character == '"':
            in_string = True
        elif character in "[{":
            depth += 1
            if depth > maximum:
                return False
        elif character in "]}":
            depth -= 1
            if depth < 0:
                return False
    return True


async def _close_pubsub(pubsub: Any, *, timeout: float) -> None:
    close = getattr(pubsub, "aclose", None)
    if close is None:
        close = getattr(pubsub, "close", None)
    if close is None:
        return
    try:
        result = close()
        if inspect.isawaitable(result):
            await asyncio.wait_for(result, timeout=timeout)
    except (TimeoutError, Exception):
        pass
