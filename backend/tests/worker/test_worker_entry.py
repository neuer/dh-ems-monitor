from __future__ import annotations

import asyncio

import pytest

from app.entry.worker import run_worker


class FakeConsumer:
    def __init__(self) -> None:
        self.events: list[str] = []
        self.finished = asyncio.Event()

    async def start(self) -> None:
        self.events.append("start")

    async def stop(self) -> None:
        self.events.append("stop")

    async def wait(self) -> None:
        await self.finished.wait()


class FakeRedis:
    def __init__(self) -> None:
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True


class FakeDatabase:
    def __init__(self) -> None:
        self.disposed = False

    async def dispose(self) -> None:
        self.disposed = True


@pytest.mark.asyncio
async def test_worker_owns_data_consumer_and_dependencies() -> None:
    shutdown = asyncio.Event()
    shutdown.set()
    consumer = FakeConsumer()
    redis = FakeRedis()
    database = FakeDatabase()

    await run_worker(
        database=database,
        redis_client=redis,
        consumer=consumer,
        shutdown_event=shutdown,
    )

    assert consumer.events == ["start", "stop"]
    assert redis.closed is True
    assert database.disposed is True


@pytest.mark.asyncio
async def test_worker_exits_and_cleans_up_when_consumer_lease_fails() -> None:
    class FailingConsumer(FakeConsumer):
        async def wait(self) -> None:
            raise RuntimeError("worker data singleton lease was lost")

    consumer = FailingConsumer()
    redis = FakeRedis()
    database = FakeDatabase()

    with pytest.raises(RuntimeError, match="singleton lease"):
        await run_worker(
            database=database,
            redis_client=redis,
            consumer=consumer,
            shutdown_event=asyncio.Event(),
        )

    assert consumer.events == ["start", "stop"]
    assert redis.closed is True
    assert database.disposed is True
