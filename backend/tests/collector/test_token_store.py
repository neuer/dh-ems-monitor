"""Issue #61: EMS session state must never be readable half-written."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.collector.token_store import (
    LEGACY_KEYS,
    SESSION_KEY,
    RedisTokenStore,
    SessionStateError,
    decode_snapshot,
)
from tests.collector.session_redis import FakeSessionRedis


NOW = datetime(2026, 8, 7, tzinfo=UTC)


@pytest.mark.asyncio
async def test_session_round_trips_through_a_single_hash() -> None:
    redis = FakeSessionRedis()
    store = RedisTokenStore(redis)

    assert await store.get() is None
    assert await store.get_checkpoint() is None

    await store.set("opaque-token")
    snapshot = await store.snapshot()
    assert snapshot.token == "opaque-token"
    assert snapshot.connected_since is None
    assert snapshot.generation == 1

    await store.set_checkpoint(NOW - timedelta(seconds=15))
    await store.set_checkpoint(NOW)
    snapshot = await store.snapshot()

    assert snapshot.connected_since == NOW - timedelta(seconds=15)
    assert snapshot.last_healthy_at == NOW
    assert snapshot.heartbeat_streak == 2
    assert snapshot.online is True
    assert "opaque-token" not in repr(store)


@pytest.mark.asyncio
async def test_clear_drops_the_token_but_keeps_the_checkpoint() -> None:
    redis = FakeSessionRedis()
    store = RedisTokenStore(redis)
    await store.set("opaque-token")
    await store.set_checkpoint(NOW)

    await store.clear()
    snapshot = await store.snapshot()

    # The checkpoint outlives the session: it is what bounds the ingress
    # grace window after a disconnect (issue #55).
    assert snapshot.token is None
    assert snapshot.online is False
    assert snapshot.connected_since is None
    assert snapshot.heartbeat_streak == 0
    assert snapshot.last_healthy_at == NOW


@pytest.mark.asyncio
async def test_a_superseded_collector_cannot_clear_the_new_session() -> None:
    redis = FakeSessionRedis()
    old = RedisTokenStore(redis)
    new = RedisTokenStore(redis)

    await old.set("old-token")
    await new.set("new-token")
    await old.clear()

    snapshot = await new.snapshot()
    assert snapshot.token == "new-token"
    assert snapshot.generation == 2


@pytest.mark.asyncio
async def test_a_superseded_collector_cannot_checkpoint_the_new_session() -> None:
    redis = FakeSessionRedis()
    old = RedisTokenStore(redis)
    new = RedisTokenStore(redis)
    await old.set("old-token")
    await new.set("new-token")

    await old.set_checkpoint(NOW)
    snapshot = await new.snapshot()

    assert snapshot.last_healthy_at is None
    assert snapshot.heartbeat_streak == 0


@pytest.mark.asyncio
async def test_a_failed_clear_is_remembered_and_retried() -> None:
    redis = FakeSessionRedis()
    store = RedisTokenStore(redis)
    await store.set("opaque-token")

    redis.fail_next_eval = True
    with pytest.raises(ConnectionError):
        await store.clear()

    assert store.degraded is True
    assert (await store.snapshot()).token == "opaque-token"

    assert await store.retry_pending_clear() is True
    assert store.degraded is False
    assert (await store.snapshot()).token is None


@pytest.mark.asyncio
async def test_retry_reports_failure_without_raising() -> None:
    redis = FakeSessionRedis()
    store = RedisTokenStore(redis)
    await store.set("opaque-token")
    redis.fail_next_eval = True
    with pytest.raises(ConnectionError):
        await store.clear()

    redis.fail_next_eval = True
    assert await store.retry_pending_clear() is False
    assert store.degraded is True


@pytest.mark.asyncio
async def test_retry_is_a_noop_when_nothing_is_pending() -> None:
    redis = FakeSessionRedis()
    store = RedisTokenStore(redis)

    assert await store.retry_pending_clear() is True
    assert redis.eval_calls == 0


@pytest.mark.asyncio
async def test_every_write_refreshes_the_expiry() -> None:
    redis = FakeSessionRedis()
    store = RedisTokenStore(redis, ttl_s=1_234)

    await store.set("opaque-token")
    assert redis.expires[SESSION_KEY] == 1_234
    redis.expires.clear()

    await store.set_checkpoint(NOW)
    assert redis.expires[SESSION_KEY] == 1_234


@pytest.mark.asyncio
async def test_legacy_keys_are_dropped_at_startup() -> None:
    redis = FakeSessionRedis()
    for key in LEGACY_KEYS:
        redis.values[key] = "stale"

    await RedisTokenStore(redis).migrate_legacy()

    assert not any(key in redis.values for key in LEGACY_KEYS)


@pytest.mark.asyncio
async def test_legacy_cleanup_failure_does_not_block_startup() -> None:
    class BrokenRedis(FakeSessionRedis):
        async def delete(self, *keys: str) -> int:
            raise ConnectionError("redis is down")

    await RedisTokenStore(BrokenRedis()).migrate_legacy()


@pytest.mark.asyncio
async def test_an_empty_token_is_refused() -> None:
    store = RedisTokenStore(FakeSessionRedis())

    with pytest.raises(ValueError, match="non-empty"):
        await store.set("")


@pytest.mark.asyncio
async def test_a_naive_checkpoint_is_refused() -> None:
    store = RedisTokenStore(FakeSessionRedis())

    with pytest.raises(ValueError, match="timezone-aware"):
        await store.set_checkpoint(datetime(2026, 8, 7))


def test_snapshot_decoding_accepts_bytes_and_rejects_garbage() -> None:
    decoded = decode_snapshot(
        {
            b"token": b"opaque",
            b"streak": b"3",
            b"generation": b"9",
            b"last_healthy_at": NOW.isoformat().encode(),
        }
    )

    assert decoded.token == "opaque"
    assert decoded.heartbeat_streak == 3
    assert decoded.generation == 9
    assert decoded.last_healthy_at == NOW
    assert decode_snapshot(None).online is False
    assert decode_snapshot({}).generation == 0

    for malformed in (
        {"last_healthy_at": "not-a-date"},
        {"last_healthy_at": "2026-08-07T00:00:00"},
        {"streak": "many"},
    ):
        with pytest.raises(SessionStateError):
            decode_snapshot(malformed)

    with pytest.raises(SessionStateError):
        decode_snapshot(["not", "a", "hash"])
