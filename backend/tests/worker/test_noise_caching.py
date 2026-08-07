"""Issue #67: the storm path must not re-read unchanging facts per alarm."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest

from app.schemas.ems_alarm import AlarmMessage
from app.worker.noise import DatabaseNoiseReducer


NOW = datetime(2026, 8, 7, 12, 0, tzinfo=UTC)


class Result:
    def __init__(
        self,
        *,
        rows: list[Mapping[str, Any]] | None = None,
        scalar: Any = None,
    ) -> None:
        self.rows = list(rows or [])
        self._scalar = scalar

    def mappings(self) -> "Result":
        return self

    def all(self) -> list[Mapping[str, Any]]:
        return self.rows

    def one(self) -> Mapping[str, Any]:
        return self.rows[0]

    def one_or_none(self) -> Mapping[str, Any] | None:
        return self.rows[0] if self.rows else None

    def scalar_one_or_none(self) -> Any:
        return self._scalar


@dataclass
class CountingSession:
    settings_reads: int = 0
    topology_reads: int = 0
    calls: list[str] = field(default_factory=list)
    parent_id: str | None = "device-1"

    async def execute(
        self,
        statement: object,
        _params: Any = None,
    ) -> Result:
        sql = str(statement)
        self.calls.append(sql)
        if "FROM app_settings" in sql:
            self.settings_reads += 1
            return Result(
                rows=[
                    {"key": "debounce", "value": {"window_min": 5}},
                    {
                        "key": "storm",
                        "value": {
                            "global_per_min": 50,
                            "device_per_min": 10,
                            "summary_interval_min": 5,
                        },
                    },
                ]
            )
        if "FROM points" in sql:
            self.topology_reads += 1
            return Result(scalar=self.parent_id)
        if "SELECT occurred, dedup_parent_guid" in sql:
            return Result(rows=[])
        if "FROM alarms AS a\n" in sql and "SELECT a.guid" in sql:
            return Result(scalar=None)
        if "global_count" in sql:
            return Result(
                rows=[{"global_count": 0, "device_count": 0}]
            )
        return Result()

    async def commit(self) -> None:
        return None


def message(guid: str, *, resource_id: str = "point-1") -> AlarmMessage:
    return AlarmMessage(
        guid=guid,
        resource_id=resource_id,
        resource_kind="point",
        msg_type=0,
        level=1,
        event_type=1,
        content="温度过高",
        snapshot=None,
        event_location=None,
        event_source=None,
        masked=False,
        description=None,
        actor=None,
        lifecycle_time=NOW,
        raw_payload={},
        ingest_source="realtime",
    )


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


@pytest.mark.asyncio
async def test_settings_are_read_once_per_ttl_not_once_per_alarm() -> None:
    session = CountingSession()
    clock = Clock()
    reducer = DatabaseNoiseReducer(settings_ttl_s=30.0, clock=clock)

    for index in range(20):
        await reducer.decide(session, message(f"a-{index}"), silenced=False)

    assert session.settings_reads == 1


@pytest.mark.asyncio
async def test_settings_are_refreshed_after_the_ttl() -> None:
    session = CountingSession()
    clock = Clock()
    reducer = DatabaseNoiseReducer(settings_ttl_s=30.0, clock=clock)

    await reducer.decide(session, message("a-1"), silenced=False)
    clock.now += 31
    await reducer.decide(session, message("a-2"), silenced=False)

    assert session.settings_reads == 2


@pytest.mark.asyncio
async def test_topology_lookup_is_cached_per_point() -> None:
    session = CountingSession()
    reducer = DatabaseNoiseReducer(clock=Clock())

    for index in range(20):
        await reducer.decide(session, message(f"a-{index}"), silenced=False)

    assert session.topology_reads == 1


@pytest.mark.asyncio
async def test_a_point_without_a_parent_is_not_requeried() -> None:
    session = CountingSession(parent_id=None)
    reducer = DatabaseNoiseReducer(clock=Clock())

    await reducer.decide(session, message("a-1"), silenced=False)
    await reducer.decide(session, message("a-2"), silenced=False)

    # A cached "no parent" must not read as a cache miss.
    assert session.topology_reads == 1


@pytest.mark.asyncio
async def test_distinct_points_each_get_one_lookup() -> None:
    session = CountingSession()
    reducer = DatabaseNoiseReducer(clock=Clock())

    for index in range(5):
        await reducer.decide(
            session,
            message(f"a-{index}", resource_id=f"point-{index}"),
            silenced=False,
        )

    assert session.topology_reads == 5


@pytest.mark.asyncio
async def test_topology_cache_is_bounded() -> None:
    session = CountingSession()
    reducer = DatabaseNoiseReducer(
        topology_cache_size=2,
        clock=Clock(),
    )

    for resource in ("point-1", "point-2", "point-3", "point-1"):
        await reducer.decide(
            session,
            message(f"a-{resource}", resource_id=resource),
            silenced=False,
        )

    # point-1 was evicted by the third distinct point, so it is read twice.
    assert session.topology_reads == 4


@pytest.mark.asyncio
async def test_invalidate_forces_both_caches_to_reload() -> None:
    session = CountingSession()
    reducer = DatabaseNoiseReducer(clock=Clock())
    await reducer.decide(session, message("a-1"), silenced=False)

    reducer.invalidate()
    await reducer.decide(session, message("a-2"), silenced=False)

    assert session.settings_reads == 2
    assert session.topology_reads == 2


@pytest.mark.asyncio
async def test_steady_state_round_trips_per_alarm_are_bounded() -> None:
    session = CountingSession()
    reducer = DatabaseNoiseReducer(clock=Clock())
    await reducer.decide(session, message("warmup"), silenced=False)
    baseline = len(session.calls)

    await reducer.decide(session, message("a-1"), silenced=False)

    # Existing-state lookup, debounce parent, storm counts. Settings and
    # topology no longer contribute once warm (issue #67).
    assert len(session.calls) - baseline == 3


@pytest.mark.asyncio
async def test_a_silenced_alarm_costs_no_queries_at_all() -> None:
    session = CountingSession()
    reducer = DatabaseNoiseReducer(clock=Clock())

    await reducer.decide(session, message("a-1"), silenced=True)

    assert session.calls == []


def test_invalid_cache_bounds_are_rejected() -> None:
    for kwargs in ({"settings_ttl_s": 0}, {"topology_cache_size": 0}):
        with pytest.raises(ValueError, match="cache bounds"):
            DatabaseNoiseReducer(**kwargs)  # type: ignore[arg-type]
