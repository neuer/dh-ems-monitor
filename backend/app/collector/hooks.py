from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Callable

from app.collector.session import SessionHooks


class RedisSessionHooks:
    """Publish ordered recovery work for later collector stages."""

    def __init__(
        self,
        redis: Any,
        *,
        stream: str = "dcm:collector:jobs",
        wall_clock: Callable[[], datetime] = (
            lambda: datetime.now(UTC)
        ),
    ) -> None:
        self._redis = redis
        self._stream = stream
        self._wall_clock = wall_clock

    def as_hooks(self) -> SessionHooks:
        return SessionHooks(
            backfill=self.backfill,
            config_compare=self.config_compare,
            self_monitor=self.self_monitor,
            self_monitor_recover=self.self_monitor_recover,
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
                "event_time": self._wall_clock().isoformat(),
            },
        )

    async def self_monitor_recover(
        self,
        alarm_type: str,
        reason: str,
    ) -> None:
        await self._redis.xadd(
            self._stream,
            {
                "type": "self_monitor_recover",
                "alarm_type": alarm_type,
                "reason": reason,
                "event_time": self._wall_clock().isoformat(),
            },
        )
