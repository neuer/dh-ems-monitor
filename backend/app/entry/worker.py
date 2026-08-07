from __future__ import annotations

import asyncio
import signal
from typing import Any, Protocol

from loguru import logger
from redis.asyncio import Redis

from app.core.config import Settings, get_settings
from app.core.credentials import CredentialCipher
from app.core.database import Database
from app.core.logging import configure_logging
from app.collector.monitoring import PlatformAlarmPublisher
from app.services.silences import DatabaseSilenceMatcher
from app.services.webhook_security import WebhookTargetValidator
from app.services.webhooks import DatabaseWebhookRouter
from app.worker.alarm_consumer import (
    AlarmStreamConsumer,
    DatabaseAlarmRepository,
)
from app.worker.data_consumer import (
    DataStreamConsumer,
    DatabaseRealtimeRepository,
)
from app.worker.noise import (
    DatabaseNoiseReducer,
    DatabaseStormSummaryRepository,
    StormSummaryScheduler,
)
from app.worker.notification_pipeline import (
    DatabaseNotificationPipeline,
    NotificationPipelineScheduler,
    PlatformChannelHealthReporter,
)
from app.worker.notifications import (
    NotificationAdapterFactory,
    NotificationAdapters,
)
from app.worker.webhooks import (
    PlatformWebhookHealthReporter,
    WebhookDeliveryPipeline,
    WebhookDeliveryScheduler,
    WebhookHttpSender,
)
from app.worker.exports import (
    DatabaseExportRepository,
    ExportProcessor,
    ExportScheduler,
)
from app.worker.system_monitoring import DiskUsageMonitor


class ConsumerLifecycle(Protocol):
    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    async def wait(self) -> None: ...


class WorkerConsumerGroup:
    def __init__(
        self,
        consumers: tuple[ConsumerLifecycle, ...],
    ) -> None:
        if not consumers:
            raise ValueError("worker consumer group cannot be empty")
        self._consumers = consumers
        self._started: list[ConsumerLifecycle] = []

    async def start(self) -> None:
        if self._started:
            raise RuntimeError("worker consumer group is already running")
        try:
            for consumer in self._consumers:
                await consumer.start()
                self._started.append(consumer)
        except BaseException:
            await self.stop()
            raise

    async def stop(self) -> None:
        started = tuple(reversed(self._started))
        self._started.clear()
        for consumer in started:
            try:
                await consumer.stop()
            except Exception as exc:
                logger.warning(
                    "worker consumer stop failed: {}",
                    type(exc).__name__,
                )

    async def wait(self) -> None:
        if len(self._started) != len(self._consumers):
            raise RuntimeError("worker consumer group is not running")
        tasks = {
            asyncio.create_task(
                consumer.wait(),
                name=f"worker-group-wait-{index}",
            )
            for index, consumer in enumerate(self._consumers)
        }
        try:
            done, pending = await asyncio.wait(
                tasks,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                await task
            raise RuntimeError("worker consumer stopped unexpectedly")
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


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
    active_database = database or Database(
        resolved_settings,
        profile="worker",
    )
    redis = redis_client
    if redis is None:
        redis = Redis.from_url(
            resolved_settings.redis_url.get_secret_value(),
            encoding="utf-8",
            decode_responses=True,
        )
    active_consumer = consumer
    batch_database: Database | None = None
    owns_batch_database = False
    notification_adapters: NotificationAdapters | None = None
    webhook_sender: WebhookHttpSender | None = None
    active_shutdown = shutdown_event or asyncio.Event()
    loop = asyncio.get_running_loop()
    registered_signals = install_shutdown_handlers(
        loop,
        active_shutdown,
    )
    consumer_started = False
    try:
        if active_consumer is None:
            platform_alarm_publisher = PlatformAlarmPublisher(redis=redis)
            notification_adapters = await NotificationAdapterFactory(
                mode=resolved_settings.notify_mode,
                redis=redis,
                database=active_database,
                cipher=(
                    CredentialCipher(resolved_settings.secret_key)
                    if resolved_settings.notify_mode == "real"
                    else None
                ),
            ).load()
            notification_pipeline = DatabaseNotificationPipeline(
                database=active_database,
                adapters=notification_adapters,
                reporter=PlatformChannelHealthReporter(
                    platform_alarm_publisher
                ),
            )
            adapter_factory = NotificationAdapterFactory(
                mode=resolved_settings.notify_mode,
                redis=redis,
                database=active_database,
                cipher=(
                    CredentialCipher(resolved_settings.secret_key)
                    if resolved_settings.notify_mode == "real"
                    else None
                ),
            )

            async def _reload_notification_adapters() -> None:
                nonlocal notification_adapters
                reloaded = await adapter_factory.load()
                previous = notification_adapters
                notification_adapters = reloaded
                notification_pipeline.replace_adapters(reloaded)
                if previous is not None and previous is not reloaded:
                    await previous.aclose()
            webhook_router = DatabaseWebhookRouter()
            webhook_sender = WebhookHttpSender(
                validator=WebhookTargetValidator()
            )
            webhook_pipeline = WebhookDeliveryPipeline(
                database=active_database,
                cipher=CredentialCipher(
                    resolved_settings.secret_key
                ),
                sender=webhook_sender,
                reporter=PlatformWebhookHealthReporter(
                    platform_alarm_publisher
                ),
            )
            # Exports stream hundreds of thousands of rows; giving them
            # their own small budget keeps a long download from starving the
            # alarm and notification path (issue #63).
            batch_database = Database(
                resolved_settings,
                profile="batch",
            )
            owns_batch_database = True
            export_repository = DatabaseExportRepository(
                batch_database
            )
            active_consumer = WorkerConsumerGroup(
                (
                    DataStreamConsumer(
                        redis=redis,
                        repository=DatabaseRealtimeRepository(
                            database=active_database,
                        ),
                    ),
                    AlarmStreamConsumer(
                        redis=redis,
                        repository=DatabaseAlarmRepository(
                            database=active_database,
                            silence_matcher=DatabaseSilenceMatcher(),
                            noise_reducer=DatabaseNoiseReducer(),
                            notification_router=(
                                notification_pipeline
                            ),
                            webhook_router=webhook_router,
                        ),
                    ),
                    StormSummaryScheduler(
                        repository=DatabaseStormSummaryRepository(
                            database=active_database,
                        )
                    ),
                    NotificationPipelineScheduler(
                        pipeline=notification_pipeline,
                        adapter_reloader=_reload_notification_adapters,
                    ),
                    WebhookDeliveryScheduler(
                        pipeline=webhook_pipeline,
                    ),
                    DiskUsageMonitor(
                        publisher=platform_alarm_publisher,
                        disk_path=resolved_settings.export_dir,
                    ),
                    ExportScheduler(
                        processor=ExportProcessor(
                            repository=export_repository,
                            export_dir=resolved_settings.export_dir,
                        ),
                        repository=export_repository,
                        redis=redis,
                    ),
                )
            )
        logger.info("worker started")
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
                if notification_adapters is not None:
                    await notification_adapters.aclose()
            finally:
                try:
                    await redis.aclose()
                finally:
                    try:
                        if webhook_sender is not None:
                            await webhook_sender.aclose()
                    finally:
                        try:
                            if (
                                owns_batch_database
                                and batch_database is not None
                            ):
                                await batch_database.dispose()
                        finally:
                            await active_database.dispose()
        logger.info("worker stopped")


def main() -> None:
    configure_logging("worker")
    asyncio.run(run_worker())


if __name__ == "__main__":
    main()
