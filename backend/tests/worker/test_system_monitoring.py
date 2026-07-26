from __future__ import annotations

import asyncio
from collections import namedtuple
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from app.worker.system_monitoring import DiskUsageMonitor


DiskUsage = namedtuple("DiskUsage", "total used free")


class FakePublisher:
    def __init__(self) -> None:
        self.occurred: list[tuple[str, dict[str, Any]]] = []
        self.recovered: list[tuple[str, dict[str, Any]]] = []

    async def occur(
        self,
        alarm_type: str,
        **kwargs: Any,
    ) -> str:
        self.occurred.append((alarm_type, kwargs))
        return "disk-guid"

    async def recover(
        self,
        alarm_type: str,
        **kwargs: Any,
    ) -> str:
        self.recovered.append((alarm_type, kwargs))
        return "disk-guid"


@pytest.mark.asyncio
async def test_disk_usage_alarm_uses_strict_threshold_and_recovers() -> None:
    now = datetime(2026, 7, 26, 10, 0, tzinfo=UTC)
    publisher = FakePublisher()
    samples = iter(
        (
            DiskUsage(total=1000, used=850, free=150),
            DiskUsage(total=1000, used=851, free=149),
            DiskUsage(total=1000, used=840, free=160),
        )
    )
    monitor = DiskUsageMonitor(
        publisher=publisher,
        disk_path=Path("/var/lib/dcm/exports"),
        disk_usage=lambda _path: next(samples),
        wall_clock=lambda: now,
    )

    assert await monitor.check_once() == 85.0
    assert publisher.occurred == []
    assert publisher.recovered == [
        (
            "disk_usage",
            {
                "event_time": now,
                "description": "导出卷磁盘使用率已恢复至 85% 或以下",
            },
        )
    ]

    assert await monitor.check_once() == 85.1
    assert publisher.occurred == [
        (
            "disk_usage",
            {
                "reason": "导出卷磁盘使用率超过 85%",
                "level": 1,
                "event_time": now,
            },
        )
    ]

    assert await monitor.check_once() == 84.0
    assert publisher.recovered[-1] == (
        "disk_usage",
        {
            "event_time": now,
            "description": "导出卷磁盘使用率已恢复至 85% 或以下",
        },
    )


@pytest.mark.asyncio
async def test_disk_usage_monitor_survives_probe_failure() -> None:
    attempts = 0
    sleep_started = asyncio.Event()

    def failing_probe(_path: Path) -> DiskUsage:
        nonlocal attempts
        attempts += 1
        raise OSError("sensitive mount detail")

    async def controlled_sleep(_seconds: float) -> None:
        sleep_started.set()
        await asyncio.Event().wait()

    monitor = DiskUsageMonitor(
        publisher=FakePublisher(),
        disk_path=Path("/var/lib/dcm/exports"),
        disk_usage=failing_probe,
        sleep=controlled_sleep,
    )

    await monitor.start()
    await asyncio.wait_for(sleep_started.wait(), timeout=1)
    assert attempts == 1
    assert monitor.is_running is True
    await monitor.stop()
    assert monitor.is_running is False


@pytest.mark.parametrize(
    ("kwargs", "message"),
    (
        ({"disk_path": Path("relative")}, "absolute"),
        ({"threshold_pct": 0}, "threshold"),
        ({"threshold_pct": 100}, "threshold"),
        ({"check_interval_s": 0}, "interval"),
    ),
)
def test_disk_usage_monitor_rejects_invalid_configuration(
    kwargs: dict[str, Any],
    message: str,
) -> None:
    arguments: dict[str, Any] = {
        "publisher": FakePublisher(),
        "disk_path": Path("/var/lib/dcm/exports"),
    }
    arguments.update(kwargs)

    with pytest.raises(ValueError, match=message):
        DiskUsageMonitor(**arguments)
