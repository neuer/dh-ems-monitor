from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Protocol

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from redis.asyncio import Redis

from app.collector.client import EmsNorthboundClient
from app.collector.config import DatabaseEmsConfigProvider
from app.collector.config_sync import (
    ConfigurationDriftMonitor,
    ConfigSyncCommandConsumer,
    ConfigSyncRuntime,
    ConfigSyncService,
    DatabaseConfigSyncRepository,
    build_configuration_drift_monitor,
)
from app.collector.hooks import RedisSessionHooks
from app.collector.session import EmsSessionManager
from app.collector.token_store import RedisTokenStore
from app.core.config import Settings, get_settings
from app.core.database import Database


class SessionManagerLifecycle(Protocol):
    @property
    def is_running(self) -> bool: ...

    @property
    def state(self) -> object: ...

    async def start(self) -> None: ...

    async def stop(self) -> None: ...


class ConfigSyncLifecycle(Protocol):
    @property
    def is_running(self) -> bool: ...

    async def start(self) -> None: ...

    async def stop(self) -> None: ...


def create_collector_app(
    settings: Settings | None = None,
    *,
    manager: SessionManagerLifecycle | None = None,
    database: Database | None = None,
    redis_client: Any | None = None,
    ems_client: EmsNorthboundClient | None = None,
    config_sync_runtime: ConfigSyncLifecycle | None = None,
    configuration_drift_monitor: (
        ConfigurationDriftMonitor | None
    ) = None,
) -> FastAPI:
    resolved_settings = settings or get_settings()
    resolved_database = database or Database(resolved_settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        active_manager = manager
        redis = redis_client
        active_ems_client = ems_client
        active_config_sync_runtime = config_sync_runtime
        active_drift_monitor = configuration_drift_monitor
        if active_manager is None:
            if redis is None:
                redis = Redis.from_url(
                    resolved_settings.redis_url.get_secret_value(),
                    encoding="utf-8",
                    decode_responses=True,
                )
            if active_ems_client is None:
                active_ems_client = EmsNorthboundClient()
            session_hooks = RedisSessionHooks(redis)
            active_manager = EmsSessionManager(
                config_provider=DatabaseEmsConfigProvider(
                    database=resolved_database,
                    settings=resolved_settings,
                ),
                client=active_ems_client,
                token_store=RedisTokenStore(redis),
                hooks=session_hooks.as_hooks(),
            )
            sync_repository = DatabaseConfigSyncRepository(
                resolved_database
            )
            sync_service = ConfigSyncService(
                session_manager=active_manager,
                client=active_ems_client,
                repository=sync_repository,
                self_monitor=session_hooks.self_monitor,
            )
            active_config_sync_runtime = ConfigSyncRuntime(
                service=sync_service,
                consumer=ConfigSyncCommandConsumer(
                    redis=redis,
                    service=sync_service,
                ),
            )
            if active_drift_monitor is None:
                active_drift_monitor = (
                    await build_configuration_drift_monitor(
                        redis=redis,
                        trigger_compare=(
                            session_hooks.config_compare
                        ),
                    )
                )
        app.state.session_manager = active_manager
        app.state.config_sync_runtime = active_config_sync_runtime
        app.state.configuration_drift_monitor = (
            active_drift_monitor
        )
        if active_config_sync_runtime is not None:
            await active_config_sync_runtime.start()
        try:
            await active_manager.start()
        except Exception:
            if active_config_sync_runtime is not None:
                await active_config_sync_runtime.stop()
            raise
        try:
            yield
        finally:
            try:
                await active_manager.stop()
            finally:
                try:
                    if active_config_sync_runtime is not None:
                        await active_config_sync_runtime.stop()
                finally:
                    try:
                        if active_ems_client is not None:
                            await active_ems_client.aclose()
                    finally:
                        try:
                            if redis is not None:
                                await redis.aclose()
                        finally:
                            await resolved_database.dispose()

    app = FastAPI(
        title="动环监控平台采集服务",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.settings = resolved_settings
    app.state.database = resolved_database

    @app.get(
        "/healthz",
        include_in_schema=False,
        response_model=None,
    )
    async def healthz() -> dict[str, str] | JSONResponse:
        active_manager = app.state.session_manager
        sync_runtime = app.state.config_sync_runtime
        state = active_manager.state
        state_value = getattr(state, "value", str(state))
        if not active_manager.is_running or (
            sync_runtime is not None
            and not sync_runtime.is_running
        ):
            return JSONResponse(
                status_code=503,
                content={
                    "status": "error",
                    "service": "collector",
                    "session": state_value,
                },
            )
        return {"status": "ok", "service": "collector"}

    return app
