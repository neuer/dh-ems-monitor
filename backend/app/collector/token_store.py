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
        checkpoint_key: str = "dcm:ems:last_healthy_at",
    ) -> None:
        self._redis = redis
        self._key = key
        self._checkpoint_key = checkpoint_key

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
        await self._redis.set(self._key, token)

    async def clear(self) -> None:
        await self._redis.delete(self._key)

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
        await self._redis.set(
            self._checkpoint_key,
            value.astimezone(UTC).isoformat(),
        )
