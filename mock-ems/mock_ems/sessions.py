"""In-memory V2.23 login and heartbeat state."""

from __future__ import annotations

import secrets
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass

from mock_ems.protocol import ProtocolError


MAX_EXPIRED_TOMBSTONES = 1_024


@dataclass(slots=True)
class Session:
    token: str
    username: str
    receiver_host: str
    receiver_port: int
    last_heartbeat: float
    data_subscribed: bool = False
    alarm_subscribed: bool = False


class SessionStore:
    """One active session per username, matching EMS kickout behavior."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        token_factory: Callable[[], str] | None = None,
        heartbeat_timeout_s: int = 30,
    ) -> None:
        self._clock = clock
        self._token_factory = token_factory or (
            lambda: secrets.token_urlsafe(24)
        )
        self._heartbeat_timeout_s = heartbeat_timeout_s
        self._sessions: dict[str, Session] = {}
        self._active_by_username: dict[str, str] = {}
        self._expired_tokens: OrderedDict[str, bool] = OrderedDict()

    def login(
        self,
        *,
        username: str,
        receiver_host: str,
        receiver_port: int,
    ) -> Session:
        old_token = self._active_by_username.get(username)
        if old_token is not None:
            self._sessions.pop(old_token, None)

        token = self._token_factory()
        self._expired_tokens.pop(token, None)
        session = Session(
            token=token,
            username=username,
            receiver_host=receiver_host,
            receiver_port=receiver_port,
            last_heartbeat=self._clock(),
        )
        self._sessions[token] = session
        self._active_by_username[username] = token
        return session

    def get(self, token: str) -> Session | None:
        return self._sessions.get(token)

    def authenticate(
        self,
        token: str | None,
    ) -> Session:
        if not token:
            raise ProtocolError(2)
        session = self._sessions.get(token)
        if session is None:
            if self._expired_tokens.pop(token, None) is None:
                raise ProtocolError(2)
            raise ProtocolError(106)
        if self._clock() - session.last_heartbeat >= self._heartbeat_timeout_s:
            self._remove(session)
            raise ProtocolError(106)
        return session

    def heartbeat(self, session: Session) -> None:
        if self._sessions.get(session.token) is not session:
            raise ProtocolError(2)
        session.last_heartbeat = self._clock()

    def is_active(self, session: Session) -> bool:
        if self._sessions.get(session.token) is not session:
            return False
        if self._clock() - session.last_heartbeat >= self._heartbeat_timeout_s:
            self._remove(session)
            self._remember_expired(session.token)
            return False
        return True

    def logout(self, session: Session) -> None:
        self._remove(session)

    def invalidate_all(self) -> None:
        """Invalidate active tokens as authentication failures (code 2)."""

        self._sessions.clear()
        self._active_by_username.clear()

    def active(self) -> tuple[Session, ...]:
        self.expire_stale()
        return tuple(self._sessions.values())

    def expire_stale(self) -> None:
        for session in tuple(self._sessions.values()):
            if (
                self._clock() - session.last_heartbeat
                >= self._heartbeat_timeout_s
            ):
                self._remove(session)
                self._remember_expired(session.token)

    def _remove(self, session: Session) -> None:
        self._sessions.pop(session.token, None)
        if self._active_by_username.get(session.username) == session.token:
            self._active_by_username.pop(session.username, None)

    def _remember_expired(self, token: str) -> None:
        self._expired_tokens[token] = True
        self._expired_tokens.move_to_end(token)
        while len(self._expired_tokens) > MAX_EXPIRED_TOMBSTONES:
            self._expired_tokens.popitem(last=False)
