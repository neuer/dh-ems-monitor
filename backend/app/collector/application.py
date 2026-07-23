from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Protocol

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from redis.asyncio import Redis

from app.collector.client import EmsNorthboundClient
from app.collector.config import DatabaseEmsConfigProvider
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


def create_collector_app(
    settings: Settings | None = None,
    *,
    manager: SessionManagerLifecycle | None = None,
    database: Database | None = None,
    redis_client: Any | None = None,
    ems_client: EmsNorthboundClient | None = None,
) -> FastAPI:
    resolved_settings = settings or get_settings()
    resolved_database = database or Database(resolved_settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        active_manager = manager
        redis = redis_client
        active_ems_client = ems_client
        if active_manager is None:
            if redis is None:
                redis = Redis.from_url(
                    resolved_settings.redis_url.get_secret_value(),
                    encoding="utf-8",
                    decode_responses=True,
                )
            if active_ems_client is None:
                active_ems_client = EmsNorthboundClient()
            active_manager = EmsSessionManager(
                config_provider=DatabaseEmsConfigProvider(
                    database=resolved_database,
                    settings=resolved_settings,
                ),
                client=active_ems_client,
                token_store=RedisTokenStore(redis),
                hooks=RedisSessionHooks(redis).as_hooks(),
            )
        app.state.session_manager = active_manager
        await active_manager.start()
        try:
            yield
        finally:
            try:
                await active_manager.stop()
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
        state = active_manager.state
        state_value = getattr(state, "value", str(state))
        if not active_manager.is_running:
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
