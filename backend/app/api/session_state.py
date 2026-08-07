"""Shared session-invalidation state for HTTP and WebSocket authentication.

Issue #53: a JWT carries a snapshot of the principal taken at login. Without a
server-side epoch, a disable, an AD role downgrade or an administrative logout
only takes effect when the token expires naturally (8 hours in production).

The authoritative epoch lives in ``users.auth_version``. This module mirrors it
into Redis under a single key so that one read yields a consistent snapshot of
version, disabled flag and current role -- reading them from separate keys
could observe a half-applied revocation.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal

_STATE_PREFIX = "dcm:auth:state:"
_REVOKED_PREFIX = "dcm:auth:revoked:"

REVOCATION_CHANNEL = "dcm:auth:revocations"

# The mirror must outlive every token that could still be presented, otherwise a
# missing key would be indistinguishable from "never revoked" while a stale
# token is still valid. Callers pass jwt_expire_hours plus this margin.
STATE_TTL_MARGIN_S = 3600


class SessionStateError(RuntimeError):
    """Redis holds a session state document this build cannot interpret."""


@dataclass(frozen=True, slots=True)
class SessionState:
    auth_version: int
    disabled: bool
    role: Literal["admin", "viewer"] | None


def state_key(username: str) -> str:
    return f"{_STATE_PREFIX}{username}"


def revoked_key(jti: str) -> str:
    return f"{_REVOKED_PREFIX}{jti}"


def default_ttl_s(jwt_expire_hours: int) -> int:
    return max(1, int(jwt_expire_hours) * 3600 + STATE_TTL_MARGIN_S)


def encode_state(state: SessionState) -> str:
    document: dict[str, Any] = {
        "v": state.auth_version,
        "d": state.disabled,
    }
    if state.role is not None:
        document["r"] = state.role
    return json.dumps(
        document,
        ensure_ascii=False,
        separators=(",", ":"),
    )


def decode_state(raw: object) -> SessionState:
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise SessionStateError("invalid session state") from exc
    if not isinstance(raw, str):
        raise SessionStateError("invalid session state")
    try:
        document = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SessionStateError("invalid session state") from exc
    if not isinstance(document, dict):
        raise SessionStateError("invalid session state")
    version = document.get("v")
    disabled = document.get("d")
    role = document.get("r")
    if (
        isinstance(version, bool)
        or not isinstance(version, int)
        or version < 1
        or not isinstance(disabled, bool)
        or (role is not None and role not in {"admin", "viewer"})
    ):
        raise SessionStateError("invalid session state")
    return SessionState(
        auth_version=version,
        disabled=disabled,
        role=role,
    )


async def load_session_state(
    redis: Any,
    username: str,
) -> SessionState | None:
    raw = await redis.get(state_key(username))
    if raw is None:
        return None
    return decode_state(raw)


async def store_session_state(
    redis: Any,
    username: str,
    state: SessionState,
    *,
    ttl_s: int,
) -> None:
    await redis.set(
        state_key(username),
        encode_state(state),
        ex=max(1, ttl_s),
    )


async def is_jti_revoked(redis: Any, jti: str) -> bool:
    return await redis.get(revoked_key(jti)) is not None


def user_revocation_message(username: str, auth_version: int) -> str:
    return json.dumps(
        {"kind": "user", "sub": username, "v": auth_version},
        ensure_ascii=False,
        separators=(",", ":"),
    )


def jti_revocation_message(jti: str) -> str:
    return json.dumps(
        {"kind": "jti", "jti": jti},
        ensure_ascii=False,
        separators=(",", ":"),
    )


@dataclass(frozen=True, slots=True)
class Revocation:
    """A parsed revocation notice; ``auth_version`` is unset for jti notices."""

    kind: Literal["user", "jti"]
    username: str = ""
    auth_version: int = 0
    jti: str = ""


def parse_revocation(raw: object) -> Revocation | None:
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError:
            return None
    if not isinstance(raw, str) or len(raw) > 4096:
        return None
    try:
        document = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(document, dict):
        return None
    kind = document.get("kind")
    if kind == "user":
        username = document.get("sub")
        version = document.get("v")
        if (
            not isinstance(username, str)
            or not username
            or len(username) > 128
            or isinstance(version, bool)
            or not isinstance(version, int)
            or version < 1
        ):
            return None
        return Revocation(
            kind="user",
            username=username,
            auth_version=version,
        )
    if kind == "jti":
        jti = document.get("jti")
        if not isinstance(jti, str) or not jti or len(jti) > 128:
            return None
        return Revocation(kind="jti", jti=jti)
    return None
