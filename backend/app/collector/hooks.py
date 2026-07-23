from __future__ import annotations

from datetime import datetime
from typing import Any

from app.collector.session import SessionHooks


class RedisSessionHooks:
    """Publish ordered recovery work for later collector stages."""

    def __init__(
        self,
        redis: Any,
        *,
        stream: str = "dcm:collector:jobs",
    ) -> None:
        self._redis = redis
        self._stream = stream

    def as_hooks(self) -> SessionHooks:
        return SessionHooks(
            backfill=self.backfill,
            config_compare=self.config_compare,
            self_monitor=self.self_monitor,
        )

    async def backfill(self, start: datetime, end: datetime) -> None:
        await self._redis.xadd(
            self._stream,
            {
                "type": "backfill",
                "trigger": "reconnect",
                "window_start": start.isoformat(),
                "window_end": end.isoformat(),
            },
        )

    async def config_compare(self, trigger: str) -> None:
        await self._redis.xadd(
            self._stream,
            {
                "type": "config_compare",
                "trigger": trigger,
            },
        )

    async def self_monitor(
        self,
        code: int | None,
        reason: str,
        level: int,
    ) -> None:
        await self._redis.xadd(
            self._stream,
            {
                "type": "self_monitor",
                "code": "" if code is None else str(code),
                "reason": reason,
                "level": str(level),
            },
        )
