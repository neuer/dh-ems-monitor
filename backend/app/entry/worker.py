from __future__ import annotations

import asyncio
import signal

from loguru import logger

from app.core.config import get_settings
from app.core.database import Database
from app.core.logging import configure_logging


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


async def run_worker() -> None:
    database = Database(get_settings())
    shutdown_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    registered_signals = install_shutdown_handlers(loop, shutdown_event)
    logger.info("worker started")
    try:
        await shutdown_event.wait()
    finally:
        for sig in registered_signals:
            loop.remove_signal_handler(sig)
        await database.dispose()
        logger.info("worker stopped")


def main() -> None:
    configure_logging("worker")
    asyncio.run(run_worker())


if __name__ == "__main__":
    main()
