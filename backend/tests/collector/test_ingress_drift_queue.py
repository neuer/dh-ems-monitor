"""Issue #66: a drift observation must not be dropped with only a log line."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import pytest

from app.collector.ingress import (
    EmsPushIngress,
    IngressPolicy,
    KnownResources,
    _AlarmDriftObservation,
    _DataDriftObservation,
)


NOW = datetime(2026, 8, 7, 12, 0, tzinfo=UTC)


class FakeRedis:
    def __init__(self) -> None:
        self.hashes: dict[str, dict[str, Any]] = {
            "dcm:ems:session": {
                "generation": "1",
                "last_healthy_at": NOW.isoformat(),
            }
        }
        self.entries: list[str] = []
        self.dedup: set[str] = set()

    async def hgetall(self, key: str) -> dict[str, Any]:
        return dict(self.hashes.get(key, {}))

    async def hset(self, key: str, *, mapping: dict[str, Any]) -> int:
        self.hashes.setdefault(key, {}).update(mapping)
        return len(mapping)

    async def eval(
        self,
        _script: str,
        numkeys: int,
        *values: str,
    ) -> list[int]:
        keys = values[:numkeys]
        added: list[int] = []
        for index, dedup_key in enumerate(keys[1:], start=1):
            if dedup_key in self.dedup:
                continue
            self.dedup.add(dedup_key)
            self.entries.append(dedup_key)
            added.append(index)
        return added


async def policy() -> IngressPolicy:
    return IngressPolicy(
        expected_version="20170714124155",
        allowed_sources=("127.0.0.1",),
    )


async def known() -> KnownResources:
    return KnownResources(
        spaces=frozenset(),
        devices=frozenset({"device-1"}),
        points=frozenset({"point-1"}),
    )


class BlockedMonitor:
    """Never finishes, so the queue fills the way a slow database makes it."""

    def __init__(self) -> None:
        self.gate = asyncio.Event()
        self.observed: list[Any] = []

    async def observe_unknown_resource(self, resource_id: str) -> None:
        self.observed.append(resource_id)
        await self.gate.wait()

    async def observe_device_period(
        self,
        _period: Any,
        _known: Any,
    ) -> None:
        await self.gate.wait()


def build(
    *,
    monitor: Any,
    self_monitor: Any = None,
    max_drift_queue: int = 2,
) -> EmsPushIngress:
    return EmsPushIngress(
        redis=FakeRedis(),
        policy_provider=policy,
        drift_monitor=monitor,
        known_resources=known,
        self_monitor=self_monitor,
        max_drift_queue=max_drift_queue,
        wall_clock=lambda: NOW,
    )


def data_observation(page_no: int) -> _DataDriftObservation:
    return _DataDriftObservation(
        period=1_721_865_600,
        page_no=page_no,
        page_size=1,
        devices=frozenset({f"device-{page_no}"}),
        points=frozenset(),
    )


@pytest.mark.asyncio
async def test_repeated_pages_collapse_instead_of_consuming_capacity() -> None:
    ingress = build(monitor=BlockedMonitor(), max_drift_queue=2)

    for _ in range(50):
        ingress._schedule_drift(data_observation(1))

    # Fifty sightings of the same page are one pending observation, so the
    # queue never reaches the point of dropping anything.
    assert ingress.pending_drift_observations == 1
    assert ingress.dropped_drift_observations == 0
    await ingress.aclose()


@pytest.mark.asyncio
async def test_alarm_observations_merge_their_resource_ids() -> None:
    ingress = build(monitor=BlockedMonitor(), max_drift_queue=2)

    ingress._schedule_drift(_AlarmDriftObservation(("point-1", "point-2")))
    ingress._schedule_drift(_AlarmDriftObservation(("point-2", "point-3")))

    assert ingress.pending_drift_observations == 1
    merged = next(iter(ingress._pending_drift.values()))
    assert isinstance(merged, _AlarmDriftObservation)
    # No sighting is lost to the merge.
    assert set(merged.resource_ids) == {"point-1", "point-2", "point-3"}
    await ingress.aclose()


@pytest.mark.asyncio
async def test_distinct_pages_beyond_capacity_are_counted_not_silent() -> None:
    alerts: list[tuple[int | None, str, int]] = []

    async def self_monitor(code: int | None, reason: str, level: int) -> None:
        alerts.append((code, reason, level))

    ingress = build(
        monitor=BlockedMonitor(),
        self_monitor=self_monitor,
        max_drift_queue=2,
    )

    for page in range(1, 6):
        ingress._schedule_drift(data_observation(page))
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    # Three refusals are counted rather than logged and forgotten; the queue
    # itself stays at or below its bound (one entry is already in flight).
    assert ingress.pending_drift_observations <= 2
    assert ingress.dropped_drift_observations == 3
    assert len(alerts) == 1
    assert alerts[0][2] == 1
    await ingress.aclose()


@pytest.mark.asyncio
async def test_the_newest_observation_is_kept_when_capacity_is_reached() -> None:
    ingress = build(monitor=BlockedMonitor(), max_drift_queue=2)

    ingress._schedule_drift(data_observation(1))
    ingress._schedule_drift(data_observation(2))
    ingress._schedule_drift(data_observation(3))

    # Page 3 is refused rather than evicting page 1: the first sighting of a
    # resource is the interesting one, and dropping it is what #66 forbids.
    pending = {key[2] for key in ingress._pending_drift}
    assert pending == {1, 2}
    assert ingress.dropped_drift_observations == 1
    await ingress.aclose()


@pytest.mark.asyncio
async def test_saturation_alert_is_edge_triggered() -> None:
    alerts: list[str] = []

    async def self_monitor(_code: int | None, reason: str, _level: int) -> None:
        alerts.append(reason)

    ingress = build(
        monitor=BlockedMonitor(),
        self_monitor=self_monitor,
        max_drift_queue=1,
    )

    for page in range(1, 11):
        ingress._schedule_drift(data_observation(page))
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    assert len(alerts) == 1
    await ingress.aclose()


@pytest.mark.asyncio
async def test_the_worker_drains_the_pending_map() -> None:
    class RecordingMonitor:
        def __init__(self) -> None:
            self.calls: list[Any] = []

        async def observe_unknown_resource(self, resource_id: str) -> None:
            self.calls.append(resource_id)

        async def observe_device_period(
            self,
            _period: Any,
            _known: Any,
        ) -> None:
            return None

    monitor = RecordingMonitor()
    ingress = build(monitor=monitor, max_drift_queue=4)

    ingress._schedule_drift(data_observation(1))
    ingress._schedule_drift(data_observation(2))
    for _ in range(50):
        if ingress.pending_drift_observations == 0:
            break
        await asyncio.sleep(0)

    assert ingress.pending_drift_observations == 0
    await ingress.aclose()


@pytest.mark.asyncio
async def test_a_failing_observation_does_not_stall_the_worker() -> None:
    class FailingMonitor:
        def __init__(self) -> None:
            self.calls = 0

        async def observe_unknown_resource(self, _resource_id: str) -> None:
            self.calls += 1
            raise RuntimeError("database is down")

        async def observe_device_period(
            self,
            _period: Any,
            _known: Any,
        ) -> None:
            return None

    monitor = FailingMonitor()
    ingress = build(monitor=monitor, max_drift_queue=4)

    ingress._schedule_drift(data_observation(1))
    ingress._schedule_drift(data_observation(2))
    for _ in range(50):
        if ingress.pending_drift_observations == 0:
            break
        await asyncio.sleep(0)

    assert ingress.pending_drift_observations == 0
    await ingress.aclose()
