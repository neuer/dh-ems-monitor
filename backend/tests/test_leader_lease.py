"""Issue #68: only one instance may drive the EMS session or the streams."""

from __future__ import annotations

import asyncio

import pytest

from app.core.leader import (
    LeaderLease,
    LeaderState,
    LeaseLostError,
    LeaseUnavailableError,
)


class FakeRedis:
    """Models SET NX EX, INCR and GET well enough to run the lease scripts."""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.expires: dict[str, int] = {}
        self.fail_next = False

    async def eval(
        self,
        script: str,
        numkeys: int,
        *args: object,
    ) -> int:
        if self.fail_next:
            self.fail_next = False
            raise ConnectionError("redis is down")
        keys = [str(key) for key in args[:numkeys]]
        rest = args[numkeys:]
        if "'NX', 'EX'" in script:
            lease_key, generation_key = keys
            token, ttl_s = str(rest[0]), int(rest[1])
            if lease_key in self.values:
                return 0
            self.values[lease_key] = token
            self.expires[lease_key] = ttl_s
            generation = int(self.values.get(generation_key, "0")) + 1
            self.values[generation_key] = str(generation)
            return generation
        if "EXPIRE" in script:
            lease_key = keys[0]
            token, ttl_s = str(rest[0]), int(rest[1])
            if self.values.get(lease_key) != token:
                return 0
            self.expires[lease_key] = ttl_s
            return 1
        if "DEL" in script:
            lease_key = keys[0]
            if self.values.get(lease_key) != str(rest[0]):
                return 0
            self.values.pop(lease_key, None)
            return 1
        if "tonumber(redis.call('GET', KEYS[2])" in script:
            lease_key, generation_key = keys
            token, generation = str(rest[0]), int(rest[1])
            if self.values.get(lease_key) != token:
                return 0
            if int(self.values.get(generation_key, "0")) != generation:
                return 0
            return 1
        raise AssertionError("unexpected script")

    def expire_lease(self, role: str) -> None:
        self.values.pop(f"dcm:leader:{role}", None)


def lease(redis: FakeRedis, **kwargs: object) -> LeaderLease:
    defaults: dict[str, object] = {
        "role": "collector",
        "ttl_s": 30,
        "renew_interval_s": 10.0,
    }
    defaults.update(kwargs)
    return LeaderLease(redis, **defaults)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_the_first_instance_becomes_leader() -> None:
    redis = FakeRedis()
    first = lease(redis)

    generation = await first.acquire()

    assert generation == 1
    assert first.is_leader is True
    assert first.status.state is LeaderState.LEADER


@pytest.mark.asyncio
async def test_a_second_instance_fails_fast_instead_of_competing() -> None:
    redis = FakeRedis()
    await lease(redis).acquire()
    second = lease(redis)

    with pytest.raises(LeaseUnavailableError, match="already held"):
        await second.acquire()

    # A collector that quietly proceeded would log into the same EMS account
    # and knock the incumbent offline (issue #68).
    assert second.is_leader is False
    assert second.status.state is LeaderState.STANDBY


@pytest.mark.asyncio
async def test_takeover_advances_the_generation() -> None:
    redis = FakeRedis()
    first = lease(redis)
    await first.acquire()
    redis.expire_lease("collector")

    second = lease(redis)
    generation = await second.acquire()

    assert generation == 2
    assert second.generation > first.generation


@pytest.mark.asyncio
async def test_a_superseded_leader_cannot_fence_a_write() -> None:
    redis = FakeRedis()
    first = lease(redis)
    await first.acquire()
    assert await first.fenced() is True

    redis.expire_lease("collector")
    await lease(redis).acquire()

    # Even though the old instance still believes it leads, its token and
    # generation are both stale.
    assert await first.fenced() is False
    assert first.status.state is LeaderState.LOST


@pytest.mark.asyncio
async def test_a_standby_never_fences() -> None:
    redis = FakeRedis()
    await lease(redis).acquire()
    standby = lease(redis)

    with pytest.raises(LeaseUnavailableError):
        await standby.acquire()

    assert await standby.fenced() is False


@pytest.mark.asyncio
async def test_a_redis_failure_during_fencing_denies_the_write() -> None:
    redis = FakeRedis()
    holder = lease(redis)
    await holder.acquire()

    redis.fail_next = True

    # Unable to prove we still lead, so we must not act.
    assert await holder.fenced() is False


@pytest.mark.asyncio
async def test_losing_the_lease_stops_the_instance() -> None:
    redis = FakeRedis()
    lost: list[str] = []

    async def on_lost() -> None:
        lost.append("stopped")

    async def immediate(_delay: float) -> None:
        await asyncio.sleep(0)

    holder = lease(
        redis,
        renew_interval_s=0.001,
        on_lost=on_lost,
        sleep=immediate,
    )
    await holder.acquire()
    redis.expire_lease("collector")
    await holder.start_renewing()

    with pytest.raises(LeaseLostError):
        await holder._renewer  # type: ignore[arg-type]

    assert lost == ["stopped"]
    assert holder.status.state is LeaderState.LOST


@pytest.mark.asyncio
async def test_a_transient_renew_error_does_not_abdicate() -> None:
    redis = FakeRedis()
    ticks = 0

    async def counting_sleep(_delay: float) -> None:
        nonlocal ticks
        ticks += 1
        if ticks > 3:
            raise asyncio.CancelledError
        await asyncio.sleep(0)

    holder = lease(
        redis,
        renew_interval_s=0.001,
        sleep=counting_sleep,
    )
    await holder.acquire()
    redis.fail_next = True
    await holder.start_renewing()
    await asyncio.gather(holder._renewer, return_exceptions=True)

    # A blip is retried; only an actual loss of the key abdicates.
    assert holder.status.state is LeaderState.LEADER


@pytest.mark.asyncio
async def test_release_frees_the_lease_for_a_standby() -> None:
    redis = FakeRedis()
    first = lease(redis)
    await first.acquire()

    await first.release()
    second = lease(redis)

    assert await second.acquire() == 2
    assert first.status.state is LeaderState.STANDBY


@pytest.mark.asyncio
async def test_release_survives_a_redis_failure() -> None:
    redis = FakeRedis()
    holder = lease(redis)
    await holder.acquire()

    redis.fail_next = True
    await holder.release()

    # The TTL is the fail-safe; a standby simply waits it out.
    assert holder.status.state is LeaderState.STANDBY


def test_a_renew_interval_at_or_above_the_ttl_is_rejected() -> None:
    redis = FakeRedis()

    for interval in (30.0, 45.0, 0.0):
        with pytest.raises(ValueError, match="renew_interval_s"):
            LeaderLease(
                redis,
                role="collector",
                ttl_s=30,
                renew_interval_s=interval,
            )


def test_roles_do_not_share_a_lease() -> None:
    redis = FakeRedis()

    collector = LeaderLease(redis, role="collector")
    worker = LeaderLease(redis, role="worker")

    assert collector._lease_key != worker._lease_key
