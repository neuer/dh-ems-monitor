from __future__ import annotations

import asyncio
import logging
import math
import shutil
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol


LOGGER = logging.getLogger(__name__)


class PlatformAlarmReporter(Protocol):
    async def occur(
        self,
        alarm_type: str,
        *,
        reason: str,
        level: int,
        event_time: datetime,
    ) -> str: ...

    async def recover(
        self,
        alarm_type: str,
        *,
        event_time: datetime,
        description: str,
    ) -> str | None: ...


class DiskUsageMonitor:
    """Report export-volume pressure through the platform alarm pipeline."""

    def __init__(
        self,
        *,
        publisher: PlatformAlarmReporter,
        disk_path: Path,
        threshold_pct: float = 85,
        check_interval_s: float = 60,
        disk_usage: Callable[[Path], Any] = shutil.disk_usage,
        wall_clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if not disk_path.is_absolute():
            raise ValueError("disk path must be absolute")
        if (
            isinstance(threshold_pct, bool)
            or not isinstance(threshold_pct, (int, float))
            or not math.isfinite(float(threshold_pct))
            or not 0 < float(threshold_pct) < 100
        ):
            raise ValueError("disk threshold must be between 0 and 100")
        if (
            isinstance(check_interval_s, bool)
            or not isinstance(check_interval_s, (int, float))
            or not math.isfinite(float(check_interval_s))
            or check_interval_s <= 0
        ):
            raise ValueError("disk check interval must be positive")
        self._publisher = publisher
        self._disk_path = disk_path
        self._threshold_pct = float(threshold_pct)
        self._check_interval_s = float(check_interval_s)
        self._disk_usage = disk_usage
        self._wall_clock = wall_clock
        self._sleep = sleep
        self._task: asyncio.Task[None] | None = None

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        if self.is_running:
            raise RuntimeError("disk usage monitor is already running")
        self._task = asyncio.create_task(
            self.run(),
            name="worker-disk-usage-monitor",
        )

    async def stop(self) -> None:
        task = self._task
        self._task = None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    async def wait(self) -> None:
        if self._task is None:
            raise RuntimeError("disk usage monitor is not running")
        await asyncio.shield(self._task)

    async def run(self) -> None:
        while True:
            try:
                await self.check_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                LOGGER.warning(
                    "disk usage check failed: %s",
                    type(exc).__name__,
                )
            await self._sleep(self._check_interval_s)

    async def check_once(self) -> float:
        usage = self._disk_usage(self._disk_path)
        total = _finite_nonnegative_number(usage.total, "disk total")
        used = _finite_nonnegative_number(usage.used, "disk used")
        if total <= 0 or used > total:
            raise ValueError("invalid disk usage")
        used_pct = used / total * 100
        now = _aware_utc(self._wall_clock())
        threshold_label = _format_percent(self._threshold_pct)
        if used_pct > self._threshold_pct:
            await self._publisher.occur(
                "disk_usage",
                reason=(
                    "导出卷磁盘使用率超过 "
                    f"{threshold_label}%"
                ),
                level=1,
                event_time=now,
            )
        else:
            await self._publisher.recover(
                "disk_usage",
                event_time=now,
                description=(
                    "导出卷磁盘使用率已恢复至 "
                    f"{threshold_label}% 或以下"
                ),
            )
        return round(used_pct, 1)


def _aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("disk monitor clock must include timezone")
    return value.astimezone(UTC)


def _finite_nonnegative_number(value: object, label: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
        or value < 0
    ):
        raise ValueError(f"invalid {label}")
    return float(value)


def _format_percent(value: float) -> str:
    return str(int(value)) if value.is_integer() else f"{value:g}"
