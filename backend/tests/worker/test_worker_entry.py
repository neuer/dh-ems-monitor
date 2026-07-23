from __future__ import annotations

import asyncio

import pytest

from app.entry.worker import WorkerConsumerGroup, run_worker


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


@pytest.mark.asyncio
async def test_worker_group_starts_and_stops_all_consumers() -> None:
    first = FakeConsumer()
    second = FakeConsumer()
    group = WorkerConsumerGroup((first, second))

    await group.start()
    await group.stop()

    assert first.events == ["start", "stop"]
    assert second.events == ["start", "stop"]


@pytest.mark.asyncio
async def test_worker_group_rolls_back_started_consumers_on_start_failure() -> None:
    class StartFailureConsumer(FakeConsumer):
        async def start(self) -> None:
            self.events.append("start")
            raise RuntimeError("alarm lease held")

    first = FakeConsumer()
    second = StartFailureConsumer()
    group = WorkerConsumerGroup((first, second))

    with pytest.raises(RuntimeError, match="alarm lease"):
        await group.start()

    assert first.events == ["start", "stop"]
    assert second.events == ["start"]


@pytest.mark.asyncio
async def test_worker_group_propagates_a_consumer_failure() -> None:
    class FailingConsumer(FakeConsumer):
        async def wait(self) -> None:
            raise RuntimeError("alarm consumer stopped")

    first = FakeConsumer()
    second = FailingConsumer()
    group = WorkerConsumerGroup((first, second))
    await group.start()

    try:
        with pytest.raises(RuntimeError, match="alarm consumer"):
            await group.wait()
    finally:
        await group.stop()
