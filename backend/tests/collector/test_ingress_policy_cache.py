"""Issue #60: a cached authorization policy must not be servable forever."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Any

import pytest

from app.collector.ingress import (
    DatabaseIngressPolicyProvider,
    IngressRejection,
)


class FakeResult:
    def __init__(self, value: object) -> None:
        self._value = value

    def scalar_one_or_none(self) -> object:
        return self._value


class FakeSession:
    def __init__(self, database: "FakeDatabase") -> None:
        self._database = database

    async def execute(
        self,
        _statement: object,
        _parameters: dict[str, Any] | None = None,
    ) -> FakeResult:
        self._database.reads += 1
        if self._database.failing:
            raise ConnectionError("database is down")
        return FakeResult(self._database.value)

    async def commit(self) -> None:
        return None


class FakeDatabase:
    def __init__(self, value: dict[str, Any]) -> None:
        self.value = value
        self.reads = 0
        self.failing = False

    @asynccontextmanager
    async def session(self) -> Any:
        yield FakeSession(self)


def policy_value(sources: list[str] | None = None) -> dict[str, Any]:
    return {
        "version": "20170714124155",
        "allowed_sources": sources or ["10.0.0.0/8"],
    }


async def _resolve_to_loopback(_host: str) -> tuple[str, ...]:
    return ("10.0.0.0/8",)


class Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


async def settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


def build(
    database: FakeDatabase,
    clock: Clock,
    *,
    env: str = "prod",
    self_monitor: Any = None,
    max_stale_s: float = 300,
) -> DatabaseIngressPolicyProvider:
    return DatabaseIngressPolicyProvider(
        database=database,
        env=env,
        cache_ttl_s=30,
        max_stale_s=max_stale_s,
        clock=clock,
        self_monitor=self_monitor,
    )


@pytest.mark.asyncio
async def test_short_outage_keeps_serving_the_cached_policy() -> None:
    database = FakeDatabase(policy_value())
    clock = Clock()
    provider = build(database, clock)
    await provider()

    database.failing = True
    clock.advance(60)
    policy = await provider()
    await settle()

    assert policy.allowed_sources == ("10.0.0.0/8",)
    assert provider.status["refresh_failures"] >= 1
    assert provider.status["fail_closed"] is False
    await provider.aclose()


@pytest.mark.asyncio
async def test_production_fails_closed_past_the_max_stale_age() -> None:
    database = FakeDatabase(policy_value())
    clock = Clock()
    alerts: list[tuple[int | None, str, int]] = []

    async def self_monitor(code: int | None, reason: str, level: int) -> None:
        alerts.append((code, reason, level))

    provider = build(database, clock, self_monitor=self_monitor)
    await provider()

    database.failing = True
    clock.advance(301)

    with pytest.raises(IngressRejection) as rejection:
        await provider()
    await settle()

    assert rejection.value.code == 1
    assert "stale" in rejection.value.message
    assert provider.status["fail_closed"] is True
    assert len(alerts) == 1
    assert alerts[0][2] == 1
    await provider.aclose()


@pytest.mark.asyncio
async def test_stale_alert_is_edge_triggered() -> None:
    database = FakeDatabase(policy_value())
    clock = Clock()
    alerts: list[str] = []

    async def self_monitor(_code: int | None, reason: str, _level: int) -> None:
        alerts.append(reason)

    provider = build(database, clock, self_monitor=self_monitor)
    await provider()
    database.failing = True
    clock.advance(301)

    for _ in range(3):
        with pytest.raises(IngressRejection):
            await provider()
    await settle()

    assert len(alerts) == 1
    await provider.aclose()


@pytest.mark.asyncio
async def test_recovery_clears_fail_closed_and_rearms_the_alert() -> None:
    database = FakeDatabase(policy_value())
    clock = Clock()
    provider = build(database, clock)
    await provider()
    database.failing = True
    clock.advance(301)
    with pytest.raises(IngressRejection):
        await provider()
    await settle()

    database.failing = False
    database.value = policy_value(["192.0.2.0/24"])
    clock.advance(1)
    # The background refresh scheduled by the failing call repopulates the
    # cache, after which the revoked CIDR is gone.
    with pytest.raises(IngressRejection):
        await provider()
    await settle()
    policy = await provider()

    assert policy.allowed_sources == ("192.0.2.0/24",)
    assert provider.status["fail_closed"] is False
    assert provider.status["refresh_failures"] == 0
    await provider.aclose()


@pytest.mark.asyncio
async def test_dev_keeps_serving_rather_than_blocking_local_work() -> None:
    # dev resolves allowed_sources from base_url on every load.
    database = FakeDatabase(
        {**policy_value(), "base_url": "http://mock-ems:9000"}
    )
    clock = Clock()
    provider = DatabaseIngressPolicyProvider(
        database=database,
        env="dev",
        cache_ttl_s=30,
        max_stale_s=300,
        clock=clock,
        resolver=_resolve_to_loopback,
    )
    await provider()

    database.failing = True
    clock.advance(10_000)
    policy = await provider()
    await settle()

    assert policy.allowed_sources == ("10.0.0.0/8",)
    assert provider.status["fail_closed"] is False
    await provider.aclose()


@pytest.mark.asyncio
async def test_invalidate_reloads_without_waiting_out_the_ttl() -> None:
    database = FakeDatabase(policy_value())
    clock = Clock()
    provider = build(database, clock)
    await provider()
    reads_after_first = database.reads

    database.value = policy_value(["192.0.2.0/24"])
    provider.invalidate()
    policy = await provider()

    assert policy.allowed_sources == ("192.0.2.0/24",)
    assert database.reads == reads_after_first + 1
    await provider.aclose()


@pytest.mark.asyncio
async def test_only_one_refresh_runs_at_a_time() -> None:
    database = FakeDatabase(policy_value())
    clock = Clock()
    provider = build(database, clock)
    await provider()
    reads_after_first = database.reads

    clock.advance(31)
    await asyncio.gather(*(provider() for _ in range(5)))
    await settle()

    assert database.reads == reads_after_first + 1
    await provider.aclose()


def test_max_stale_below_the_ttl_is_rejected() -> None:
    with pytest.raises(ValueError, match="max_stale_s"):
        DatabaseIngressPolicyProvider(
            database=FakeDatabase(policy_value()),
            env="prod",
            cache_ttl_s=30,
            max_stale_s=10,
        )


@pytest.mark.asyncio
async def test_status_reports_age_without_exposing_sources() -> None:
    database = FakeDatabase(policy_value())
    clock = Clock()
    provider = build(database, clock)

    assert provider.status["loaded"] is False
    await provider()
    clock.advance(5)
    status = provider.status

    assert status["loaded"] is True
    assert status["age_s"] == 5
    assert status["max_stale_s"] == 300
    assert "10.0.0.0/8" not in repr(status)
    await provider.aclose()
