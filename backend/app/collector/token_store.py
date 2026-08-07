from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any


LOGGER = logging.getLogger(__name__)

SESSION_KEY = "dcm:ems:session"

# Legacy per-field keys replaced by SESSION_KEY (issue #61). Cleared on start
# so a half-written old-format state cannot be read as a live session.
LEGACY_KEYS = (
    "dcm:ems:active_token",
    "dcm:ems:connected_since",
    "dcm:ems:last_healthy_at",
    "dcm:ems:heartbeat-streak",
)

# Abandoned state expires rather than lingering forever; every write refreshes
# it, so a running collector always keeps its own session alive.
SESSION_TTL_S = 86_400


class SessionStateError(RuntimeError):
    """Redis holds an EMS session document this build cannot interpret."""


@dataclass(frozen=True, slots=True)
class SessionSnapshot:
    """One consistent read of the whole session, never a mix of two."""

    token: str | None
    connected_since: datetime | None
    last_healthy_at: datetime | None
    heartbeat_streak: int
    generation: int

    @property
    def online(self) -> bool:
        return self.token is not None


# A new session claims the next generation; every later write must present the
# generation it owns, so a resurrected old collector cannot overwrite state
# that a newer one has already established.
_SET_SCRIPT = """
local generation = tonumber(redis.call('HGET', KEYS[1], 'generation') or '0') + 1
redis.call('DEL', KEYS[1])
redis.call('HSET', KEYS[1], 'token', ARGV[1], 'generation', generation)
redis.call('EXPIRE', KEYS[1], ARGV[2])
return generation
"""

_CLEAR_SCRIPT = """
local current = tonumber(redis.call('HGET', KEYS[1], 'generation') or '0')
if current > tonumber(ARGV[1]) then
  return 0
end
local healthy = redis.call('HGET', KEYS[1], 'last_healthy_at')
redis.call('DEL', KEYS[1])
redis.call('HSET', KEYS[1], 'generation', current)
if healthy then
  redis.call('HSET', KEYS[1], 'last_healthy_at', healthy)
end
redis.call('EXPIRE', KEYS[1], ARGV[2])
return 1
"""

_CHECKPOINT_SCRIPT = """
local current = tonumber(redis.call('HGET', KEYS[1], 'generation') or '0')
if current ~= tonumber(ARGV[2]) then
  return 0
end
if redis.call('HEXISTS', KEYS[1], 'connected_since') == 0 then
  redis.call('HSET', KEYS[1], 'connected_since', ARGV[1], 'streak', 1)
else
  redis.call('HINCRBY', KEYS[1], 'streak', 1)
end
redis.call('HSET', KEYS[1], 'last_healthy_at', ARGV[1])
redis.call('EXPIRE', KEYS[1], ARGV[3])
return 1
"""


class RedisTokenStore:
    """Persist the EMS session as one atomically updated Redis hash.

    Issue #61: the token, connection time, checkpoint and heartbeat streak used
    to live in four keys written by separate commands. A failure between them
    could leave a token without its metadata, or metadata describing a session
    whose token had already been dropped -- and readers could observe a mix of
    the two.
    """

    def __init__(
        self,
        redis: Any,
        *,
        key: str = SESSION_KEY,
        ttl_s: int = SESSION_TTL_S,
    ) -> None:
        self._redis = redis
        self._key = key
        self._ttl_s = ttl_s
        self._generation = 0
        self._pending_clear = False

    @property
    def degraded(self) -> bool:
        """True while a failed clear still needs to converge."""
        return self._pending_clear

    async def migrate_legacy(self) -> None:
        """Drop pre-hash keys at startup so they cannot be read as live."""
        try:
            await self._redis.delete(*LEGACY_KEYS)
        except Exception as exc:
            LOGGER.warning(
                "EMS legacy session cleanup failed: %s",
                type(exc).__name__,
            )

    async def snapshot(self) -> SessionSnapshot:
        raw = await self._redis.hgetall(self._key)
        return decode_snapshot(raw)

    async def get(self) -> str | None:
        return (await self.snapshot()).token

    async def set(self, token: str) -> None:
        if not isinstance(token, str) or not token:
            raise ValueError("EMS token must be a non-empty string")
        generation = await self._redis.eval(
            _SET_SCRIPT,
            1,
            self._key,
            token,
            self._ttl_s,
        )
        self._generation = _positive_int(generation, "generation")
        self._pending_clear = False

    async def clear(self) -> None:
        try:
            await self._redis.eval(
                _CLEAR_SCRIPT,
                1,
                self._key,
                self._generation,
                self._ttl_s,
            )
        except Exception:
            # A stale token left readable would keep the ingress demanding a
            # token nobody holds, so remember to retry instead of only logging.
            self._pending_clear = True
            raise
        self._pending_clear = False

    async def retry_pending_clear(self) -> bool:
        """Converge a clear that failed earlier; safe to call repeatedly."""
        if not self._pending_clear:
            return True
        try:
            await self.clear()
        except Exception as exc:
            LOGGER.warning(
                "EMS session clear retry failed: %s",
                type(exc).__name__,
            )
            return False
        return True

    async def get_checkpoint(self) -> datetime | None:
        return (await self.snapshot()).last_healthy_at

    async def set_checkpoint(self, value: datetime) -> None:
        if value.tzinfo is None:
            raise ValueError("EMS checkpoint must be timezone-aware")
        await self._redis.eval(
            _CHECKPOINT_SCRIPT,
            1,
            self._key,
            value.astimezone(UTC).isoformat(),
            self._generation,
            self._ttl_s,
        )


def decode_snapshot(raw: object) -> SessionSnapshot:
    fields = _text_mapping(raw)
    token = fields.get("token") or None
    return SessionSnapshot(
        token=token,
        connected_since=_optional_timestamp(
            fields.get("connected_since")
        ),
        last_healthy_at=_optional_timestamp(
            fields.get("last_healthy_at")
        ),
        heartbeat_streak=_optional_int(fields.get("streak")),
        generation=_optional_int(fields.get("generation")),
    )


def _text_mapping(raw: object) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise SessionStateError("EMS session state is malformed")
    fields: dict[str, str] = {}
    for key, value in raw.items():
        fields[_redis_text(key)] = _redis_text(value)
    return fields


def _redis_text(value: object) -> str:
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise SessionStateError(
                "EMS session state is malformed"
            ) from exc
    if isinstance(value, str):
        return value
    raise SessionStateError("EMS session state must be bytes or text")


def _optional_timestamp(value: str | None) -> datetime | None:
    if value is None or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise SessionStateError("EMS session timestamp is malformed") from exc
    if parsed.tzinfo is None:
        raise SessionStateError(
            "EMS session timestamp must be timezone-aware"
        )
    return parsed.astimezone(UTC)


def _optional_int(value: str | None) -> int:
    if value is None or not value:
        return 0
    try:
        parsed = int(value)
    except ValueError as exc:
        raise SessionStateError("EMS session counter is malformed") from exc
    return max(0, parsed)


def _positive_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise SessionStateError(f"EMS session {name} is invalid")
    return value
