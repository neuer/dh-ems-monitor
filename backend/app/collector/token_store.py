from __future__ import annotations

from datetime import UTC, datetime
from typing import Any


class RedisTokenStore:
    """Persist the active EMS token for receiver-side validation."""

    def __init__(
        self,
        redis: Any,
        *,
        key: str = "dcm:ems:active_token",
        connected_key: str = "dcm:ems:connected_since",
        checkpoint_key: str = "dcm:ems:last_healthy_at",
        streak_key: str = "dcm:ems:heartbeat-streak",
    ) -> None:
        self._redis = redis
        self._key = key
        self._connected_key = connected_key
        self._checkpoint_key = checkpoint_key
        self._streak_key = streak_key

    async def get(self) -> str | None:
        value = await self._redis.get(self._key)
        if value is None:
            return None
        if isinstance(value, bytes):
            return value.decode("utf-8")
        if isinstance(value, str):
            return value
        raise TypeError("Redis EMS token must be bytes or text")

    async def set(self, token: str) -> None:
        try:
            await self._redis.delete(self._connected_key)
            await self._redis.delete(self._streak_key)
            await self._redis.set(self._key, token)
        except Exception:
            await self._delete_session_keys()
            raise

    async def clear(self) -> None:
        await self._delete_session_keys()

    async def _delete_session_keys(self) -> None:
        await self._redis.delete(self._key)
        await self._redis.delete(self._connected_key)
        await self._redis.delete(self._streak_key)

    async def get_checkpoint(self) -> datetime | None:
        value = await self._redis.get(self._checkpoint_key)
        if value is None:
            return None
        if isinstance(value, bytes):
            value = value.decode("utf-8")
        if not isinstance(value, str):
            raise TypeError("Redis EMS checkpoint must be bytes or text")
        try:
            checkpoint = datetime.fromisoformat(value)
        except ValueError as exc:
            raise ValueError("Redis EMS checkpoint is malformed") from exc
        if checkpoint.tzinfo is None:
            raise ValueError("Redis EMS checkpoint must be timezone-aware")
        return checkpoint.astimezone(UTC)

    async def set_checkpoint(self, value: datetime) -> None:
        if value.tzinfo is None:
            raise ValueError("EMS checkpoint must be timezone-aware")
        normalized = value.astimezone(UTC).isoformat()
        connected_since = await self._redis.get(
            self._connected_key
        )
        if connected_since is None:
            await self._redis.set(
                self._connected_key,
                normalized,
            )
            await self._redis.set(self._streak_key, "1")
        else:
            increment = getattr(self._redis, "incr", None)
            if increment is not None:
                await increment(self._streak_key)
            else:
                current = await self._redis.get(self._streak_key)
                try:
                    value = 0 if current is None else int(current)
                except (TypeError, ValueError) as exc:
                    raise ValueError(
                        "EMS heartbeat streak is malformed"
                    ) from exc
                await self._redis.set(self._streak_key, str(value + 1))
        await self._redis.set(
            self._checkpoint_key,
            normalized,
        )
