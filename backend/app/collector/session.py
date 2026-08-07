from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
import logging
from typing import Protocol
from urllib.parse import urlsplit

from pydantic import SecretStr

from app.collector.client import EmsProtocolError, EmsTransportError


LOGGER = logging.getLogger("collector.session")


@dataclass(frozen=True, slots=True)
class EmsConnectionConfig:
    base_url: str
    username: str
    password: SecretStr
    version: str
    recv_host: str
    recv_port: int

    def __post_init__(self) -> None:
        parsed = urlsplit(self.base_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("invalid EMS base_url")
        if not self.username or not self.version or not self.recv_host:
            raise ValueError("incomplete EMS connection config")
        if not 1 <= self.recv_port <= 65_535:
            raise ValueError("invalid EMS receiver port")
        if not self.password.get_secret_value():
            raise ValueError("empty EMS password")


@dataclass(frozen=True, slots=True)
class EmsSessionSnapshot:
    config: EmsConnectionConfig
    token: str


class SessionState(str, Enum):
    STOPPED = "stopped"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    DISCONNECTED = "disconnected"
    FATAL = "fatal"


class HeartbeatAction(str, Enum):
    CONTINUE = "continue"
    RECONNECT = "reconnect"
    RELOGIN = "relogin"
    STOP = "stop"


class EmsConfigurationError(RuntimeError):
    """A non-retryable local EMS connection configuration failure."""


class EmsClient(Protocol):
    async def login(self, config: EmsConnectionConfig) -> str: ...

    async def heartbeat(
        self,
        config: EmsConnectionConfig,
        token: str,
    ) -> None: ...

    async def subscribe_data(
        self,
        config: EmsConnectionConfig,
        token: str,
    ) -> None: ...

    async def subscribe_alarm(
        self,
        config: EmsConnectionConfig,
        token: str,
    ) -> None: ...

    async def logout(
        self,
        config: EmsConnectionConfig,
        token: str,
    ) -> None: ...


class TokenStore(Protocol):
    async def get(self) -> str | None: ...

    async def set(self, token: str) -> None: ...

    async def clear(self) -> None: ...

    async def get_checkpoint(self) -> datetime | None: ...

    async def set_checkpoint(self, value: datetime) -> None: ...


async def _noop_backfill(_: datetime, __: datetime) -> None:
    return None


async def _noop_compare(_: str) -> None:
    return None


async def _noop_self_monitor(
    _: int | None,
    __: str,
    ___: int,
) -> None:
    return None


async def _noop_self_monitor_recover(
    _: str,
    __: str,
) -> None:
    return None


@dataclass(frozen=True, slots=True)
class SessionHooks:
    backfill: Callable[[datetime, datetime], Awaitable[None]] = (
        _noop_backfill
    )
    config_compare: Callable[[str], Awaitable[None]] = _noop_compare
    self_monitor: Callable[
        [int | None, str, int],
        Awaitable[None],
    ] = _noop_self_monitor
    self_monitor_recover: Callable[
        [str, str],
        Awaitable[None],
    ] = _noop_self_monitor_recover


class EmsSessionManager:
    """Own the single EMS login, heartbeat, and recovery state machine."""

    def __init__(
        self,
        *,
        config_provider: Callable[
            [],
            Awaitable[EmsConnectionConfig],
        ],
        client: EmsClient,
        token_store: TokenStore,
        hooks: SessionHooks | None = None,
        heartbeat_interval_s: float = 15,
        heartbeat_fail_threshold: int = 2,
        wall_clock: Callable[[], datetime] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if heartbeat_interval_s <= 0:
            raise ValueError("heartbeat_interval_s must be positive")
        if heartbeat_fail_threshold <= 0:
            raise ValueError("heartbeat_fail_threshold must be positive")
        self._config_provider = config_provider
        self._client = client
        self._token_store = token_store
        self._hooks = hooks or SessionHooks()
        self._heartbeat_interval_s = heartbeat_interval_s
        self._heartbeat_fail_threshold = heartbeat_fail_threshold
        self._wall_clock = wall_clock or (lambda: datetime.now(UTC))
        self._sleep = sleep
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._config: EmsConnectionConfig | None = None
        self._token: str | None = None
        self.state = SessionState.STOPPED
        self.consecutive_heartbeat_failures = 0
        self.disconnected_since: datetime | None = None
        self.last_healthy_at: datetime | None = None
        self.next_reconnect_delay = 0

    @property
    def token(self) -> str | None:
        return self._token

    def session_snapshot(self) -> EmsSessionSnapshot | None:
        config = self._config
        token = self._token
        if (
            self.state
            not in {SessionState.CONNECTING, SessionState.CONNECTED}
            or config is None
            or token is None
        ):
            return None
        return EmsSessionSnapshot(config=config, token=token)

    @property
    def is_running(self) -> bool:
        return (
            self._task is not None
            and not self._task.done()
            and self.state is not SessionState.FATAL
        )

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            raise RuntimeError("EMS session manager is already running")
        self._stop_event.clear()
        self._task = asyncio.create_task(
            self.run(),
            name="ems-session-manager",
        )

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is None:
            return
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        finally:
            self._task = None

    async def run(self) -> None:
        try:
            try:
                await self._restore_persisted_session()
            except asyncio.CancelledError:
                raise
            except EmsConfigurationError as exc:
                await self._enter_fatal(100, str(exc))
                return
            except EmsProtocolError as exc:
                if exc.code in {3, 100}:
                    await self._enter_fatal(exc.code, str(exc))
                    return
                await self._connection_failed(
                    code=exc.code,
                    reason=str(exc),
                )
            except (EmsTransportError, OSError) as exc:
                await self._connection_failed(
                    code=None,
                    reason=str(exc),
                )
            except Exception as exc:
                await self._unexpected_failure(exc)
            while not self._stop_event.is_set():
                if self.state is SessionState.FATAL:
                    break
                if self._token is None:
                    if self.next_reconnect_delay > 0:
                        await self._sleep(self.next_reconnect_delay)
                    if self._stop_event.is_set():
                        break
                    try:
                        await self.establish_session(
                            recovering_since=self.disconnected_since,
                        )
                    except asyncio.CancelledError:
                        raise
                    except EmsConfigurationError as exc:
                        await self._enter_fatal(100, str(exc))
                        break
                    except EmsProtocolError as exc:
                        if exc.code in {3, 100}:
                            await self._enter_fatal(exc.code, str(exc))
                            break
                        await self._connection_failed(
                            code=exc.code,
                            reason=str(exc),
                        )
                        continue
                    except (EmsTransportError, OSError) as exc:
                        await self._connection_failed(
                            code=None,
                            reason=str(exc),
                        )
                        continue
                    except Exception as exc:
                        await self._unexpected_failure(exc)
                        continue
                await self._sleep(self._heartbeat_interval_s)
                if self._stop_event.is_set():
                    break
                action = await self.heartbeat_once()
                if action is HeartbeatAction.STOP:
                    break
        finally:
            await self._logout_safely()
            self.state = (
                SessionState.FATAL
                if self.state is SessionState.FATAL
                else SessionState.STOPPED
            )

    async def establish_session(
        self,
        *,
        recovering_since: datetime | None,
    ) -> None:
        self.state = SessionState.CONNECTING
        config = await self._config_provider()
        token = await self._client.login(config)
        self._config = config
        self._token = token
        try:
            await self._token_store.set(token)
            await self._client.subscribe_data(config, token)
            await self._client.subscribe_alarm(config, token)
            reconnected_at = self._wall_clock()
            if recovering_since is not None:
                await self._hooks.backfill(
                    recovering_since,
                    reconnected_at,
                )
                trigger = "reconnect"
            else:
                trigger = "startup"
            await self._hooks.config_compare(trigger)
            await self._record_healthy(reconnected_at)
            if recovering_since is not None:
                await self._emit_self_monitor_recovery()
        except asyncio.CancelledError:
            self.state = SessionState.DISCONNECTED
            raise
        except Exception:
            # Issue #51: best-effort EMS logout so the northbound session
            # does not linger after a failed establish.
            if config is not None and token is not None:
                try:
                    await self._client.logout(config, token)
                except Exception:
                    LOGGER.warning(
                        "EMS logout after failed establish failed",
                        exc_info=False,
                    )
            await self._clear_token()
            self.state = SessionState.DISCONNECTED
            raise
        self.state = SessionState.CONNECTED
        self.consecutive_heartbeat_failures = 0
        self.disconnected_since = None
        self.next_reconnect_delay = 1

    async def heartbeat_once(
        self,
        *,
        commit_checkpoint: bool = True,
    ) -> HeartbeatAction:
        config = self._config
        token = self._token
        if config is None or token is None:
            await self._mark_disconnected(immediate=False)
            return HeartbeatAction.RECONNECT
        try:
            await self._client.heartbeat(config, token)
            if commit_checkpoint:
                await self._record_healthy(self._wall_clock())
        except EmsProtocolError as exc:
            if exc.code in {2, 106}:
                await self._mark_disconnected(immediate=True)
                return HeartbeatAction.RELOGIN
            if exc.code in {3, 100}:
                await self._enter_fatal(exc.code, str(exc))
                return HeartbeatAction.STOP
            await self._emit_self_monitor(exc.code, str(exc))
            return await self._record_heartbeat_failure()
        except (EmsTransportError, OSError):
            return await self._record_heartbeat_failure()
        except Exception as exc:
            LOGGER.warning(
                "EMS heartbeat dependency failed: %s",
                type(exc).__name__,
            )
            return await self._record_heartbeat_failure()
        self.consecutive_heartbeat_failures = 0
        if commit_checkpoint:
            self.disconnected_since = None
        self.state = SessionState.CONNECTED
        return HeartbeatAction.CONTINUE

    async def _restore_persisted_session(self) -> None:
        migrate = getattr(self._token_store, "migrate_legacy", None)
        if migrate is not None:
            await migrate()
        token = await self._token_store.get()
        checkpoint = await self._token_store.get_checkpoint()
        self.last_healthy_at = checkpoint
        if token is None:
            self.disconnected_since = checkpoint
            return
        restore_started_at = checkpoint or self._wall_clock()
        self._config = await self._config_provider()
        self._token = token
        await self._token_store.set(token)
        action = await self.heartbeat_once(commit_checkpoint=False)
        if action is not HeartbeatAction.CONTINUE:
            return
        assert self._config is not None
        await self._client.subscribe_data(self._config, token)
        await self._client.subscribe_alarm(self._config, token)
        restored_at = self._wall_clock()
        if restore_started_at < restored_at:
            await self._hooks.backfill(
                restore_started_at,
                restored_at,
            )
        await self._hooks.config_compare("reconnect")
        await self._record_healthy(restored_at)
        await self._emit_self_monitor_recovery()
        self.disconnected_since = None

    async def _record_heartbeat_failure(self) -> HeartbeatAction:
        if self.consecutive_heartbeat_failures == 0:
            self.disconnected_since = (
                self.last_healthy_at or self._wall_clock()
            )
        self.consecutive_heartbeat_failures += 1
        if (
            self.consecutive_heartbeat_failures
            < self._heartbeat_fail_threshold
        ):
            return HeartbeatAction.CONTINUE
        await self._mark_disconnected(immediate=False)
        return HeartbeatAction.RECONNECT

    async def _connection_failed(
        self,
        *,
        code: int | None,
        reason: str,
    ) -> None:
        already_disconnected = (
            self.state is SessionState.DISCONNECTED
        )
        await self._clear_token()
        if self.disconnected_since is None:
            self.disconnected_since = (
                self.last_healthy_at or self._wall_clock()
            )
        self.state = SessionState.DISCONNECTED
        if not already_disconnected:
            await self._emit_self_monitor(code, reason)
        if code in {2, 106}:
            self.next_reconnect_delay = 0
        elif self.next_reconnect_delay <= 0:
            self.next_reconnect_delay = 1
        else:
            self.next_reconnect_delay = min(
                self.next_reconnect_delay * 2,
                60,
            )

    async def _mark_disconnected(self, *, immediate: bool) -> None:
        already_disconnected = (
            self.state is SessionState.DISCONNECTED
        )
        await self._clear_token()
        if self.disconnected_since is None:
            self.disconnected_since = (
                self.last_healthy_at or self._wall_clock()
            )
        self.state = SessionState.DISCONNECTED
        self.next_reconnect_delay = 0 if immediate else 1
        if not already_disconnected:
            await self._emit_self_monitor(
                None,
                "EMS session disconnected",
            )

    async def _enter_fatal(self, code: int, reason: str) -> None:
        await self._clear_token()
        self.state = SessionState.FATAL
        self.next_reconnect_delay = 0
        await self._emit_self_monitor(code, reason)

    async def _record_healthy(self, value: datetime) -> None:
        if value.tzinfo is None:
            raise ValueError("session checkpoint must be timezone-aware")
        await self._converge_pending_clear()
        await self._token_store.set_checkpoint(value)
        self.last_healthy_at = value

    async def _unexpected_failure(self, exc: Exception) -> None:
        LOGGER.warning(
            "EMS session dependency failed; retrying: %s",
            type(exc).__name__,
        )
        await self._connection_failed(
            code=None,
            reason="collector runtime dependency unavailable",
        )

    async def _emit_self_monitor(
        self,
        code: int | None,
        reason: str,
    ) -> None:
        try:
            await self._hooks.self_monitor(code, reason, 1)
        except Exception as exc:
            LOGGER.warning(
                "EMS self-monitor hook failed: %s",
                type(exc).__name__,
            )

    async def _emit_self_monitor_recovery(self) -> None:
        try:
            await self._hooks.self_monitor_recover(
                "ems_session",
                "EMS session restored",
            )
        except Exception as exc:
            LOGGER.warning(
                "EMS self-monitor recovery hook failed: %s",
                type(exc).__name__,
            )

    async def _clear_token(self) -> None:
        self._token = None
        try:
            await self._token_store.clear()
        except Exception as exc:
            # A stale token left readable would keep the push ingress
            # demanding a token nobody holds; the store remembers the failure
            # so the next heartbeat converges it (issue #61).
            LOGGER.warning(
                "EMS Redis token clear failed: %s",
                type(exc).__name__,
            )

    async def _converge_pending_clear(self) -> None:
        retry = getattr(self._token_store, "retry_pending_clear", None)
        if retry is not None:
            await retry()

    async def _logout_safely(self) -> None:
        config = self._config
        token = self._token
        if config is not None and token is not None:
            try:
                await self._client.logout(config, token)
            except Exception as exc:
                LOGGER.warning(
                    "EMS logout failed: %s",
                    type(exc).__name__,
                )
        await self._clear_token()
