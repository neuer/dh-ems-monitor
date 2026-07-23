from __future__ import annotations

import asyncio
import signal
from typing import Any, Protocol

from loguru import logger
from redis.asyncio import Redis

from app.core.config import Settings, get_settings
from app.core.database import Database
from app.core.logging import configure_logging
from app.worker.data_consumer import (
    DataStreamConsumer,
    DatabaseRealtimeRepository,
)


class ConsumerLifecycle(Protocol):
    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    async def wait(self) -> None: ...


async def wait_for_worker_exit(
    *,
    consumer: ConsumerLifecycle,
    shutdown_event: asyncio.Event,
) -> None:
    consumer_task = asyncio.create_task(
        consumer.wait(),
        name="worker-consumer-wait",
    )
    shutdown_task = asyncio.create_task(
        shutdown_event.wait(),
        name="worker-shutdown-wait",
    )
    tasks = {consumer_task, shutdown_task}
    try:
        done, pending = await asyncio.wait(
            tasks,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if consumer_task in done:
            await consumer_task
            raise RuntimeError("worker consumer stopped unexpectedly")
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def install_shutdown_handlers(
    loop: asyncio.AbstractEventLoop,
    shutdown_event: asyncio.Event,
) -> tuple[signal.Signals, ...]:
    registered: list[signal.Signals] = []
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, shutdown_event.set)
        except NotImplementedError:
            continue
        registered.append(sig)
    return tuple(registered)


async def run_worker(
    *,
    settings: Settings | None = None,
    database: Any | None = None,
    redis_client: Any | None = None,
    consumer: ConsumerLifecycle | None = None,
    shutdown_event: asyncio.Event | None = None,
) -> None:
    resolved_settings = settings or get_settings()
    active_database = database or Database(resolved_settings)
    redis = redis_client
    if redis is None:
        redis = Redis.from_url(
            resolved_settings.redis_url.get_secret_value(),
            encoding="utf-8",
            decode_responses=True,
        )
    active_consumer = consumer or DataStreamConsumer(
        redis=redis,
        repository=DatabaseRealtimeRepository(
            database=active_database,
        ),
    )
    active_shutdown = shutdown_event or asyncio.Event()
    loop = asyncio.get_running_loop()
    registered_signals = install_shutdown_handlers(
        loop,
        active_shutdown,
    )
    consumer_started = False
    logger.info("worker started")
    try:
        await active_consumer.start()
        consumer_started = True
        await wait_for_worker_exit(
            consumer=active_consumer,
            shutdown_event=active_shutdown,
        )
    finally:
        for sig in registered_signals:
            loop.remove_signal_handler(sig)
        try:
            if consumer_started:
                await active_consumer.stop()
        finally:
            try:
                await redis.aclose()
            finally:
                await active_database.dispose()
        logger.info("worker stopped")


def main() -> None:
    configure_logging("worker")
    asyncio.run(run_worker())


if __name__ == "__main__":
    main()
