from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime
from typing import Any, Literal, Protocol

from fastapi import Depends, FastAPI, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, model_validator
from redis.asyncio import Redis

from app.api.security import AuthenticatedPrincipal, require_admin
from app.collector.backfill import (
    ActiveInitializationError,
    BackfillDispatcher,
    BackfillJob,
    DatabaseBackfillRepository,
)
from app.collector.config import ensure_dev_ems_setting
from app.collector.config_sync import (
    DatabaseConfigSyncRepository,
    ManualConfigSyncDispatcher,
    SyncJobResult,
)
from app.collector.hooks import RedisSessionHooks
from app.core.config import Settings, get_settings
from app.core.database import Database


class SyncDispatcher(Protocol):
    async def dispatch(self) -> SyncJobResult: ...


class BackfillDispatcherProtocol(Protocol):
    async def dispatch_manual(
        self,
        *,
        username: str,
        kind: str,
        window_start: datetime,
        window_end: datetime,
        point_ids: list[str] | None,
    ) -> tuple[BackfillJob, ...]: ...

    async def dispatch_initialize(
        self,
        *,
        username: str,
        alarm_days: int,
        data_days: int,
    ) -> tuple[BackfillJob, ...]: ...


class ManualBackfillRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["data", "alarm", "both"]
    window_start: datetime
    window_end: datetime
    point_ids: list[str] | None = Field(default=None, max_length=100)

    @model_validator(mode="after")
    def validate_request(self) -> ManualBackfillRequest:
        if (
            self.window_start.tzinfo is None
            or self.window_end.tzinfo is None
            or self.window_end <= self.window_start
        ):
            raise ValueError("invalid backfill window")
        if self.point_ids is not None and any(
            not point_id for point_id in self.point_ids
        ):
            raise ValueError("invalid point_ids")
        return self


class InitializeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    alarm_days: int = Field(default=30, ge=1, le=30)
    data_days: int = Field(default=7, ge=0, le=7)


def create_app(
    settings: Settings | None = None,
    *,
    service_name: str = "api",
    database: Database | None = None,
    bootstrap: Callable[
        [Database, Settings],
        Awaitable[None],
    ]
    | None = None,
    sync_dispatcher: SyncDispatcher | None = None,
    backfill_dispatcher: BackfillDispatcherProtocol | None = None,
    redis_client: Any | None = None,
) -> FastAPI:
    resolved_settings = settings or get_settings()
    resolved_database = database or Database(resolved_settings)
    runtime_bootstrap = bootstrap
    if runtime_bootstrap is None and settings is None:
        runtime_bootstrap = ensure_dev_ems_setting
    active_redis = redis_client
    owns_redis = False
    resolved_dispatcher = sync_dispatcher
    resolved_backfill_dispatcher = backfill_dispatcher
    if (
        resolved_dispatcher is None
        or resolved_backfill_dispatcher is None
    ):
        if active_redis is None:
            active_redis = Redis.from_url(
                resolved_settings.redis_url.get_secret_value(),
                encoding="utf-8",
                decode_responses=True,
            )
            owns_redis = True
    if resolved_dispatcher is None:
        resolved_dispatcher = ManualConfigSyncDispatcher(
            repository=DatabaseConfigSyncRepository(
                resolved_database
            ),
            redis=active_redis,
            self_monitor=RedisSessionHooks(
                active_redis
            ).self_monitor,
        )
    if resolved_backfill_dispatcher is None:
        resolved_backfill_dispatcher = BackfillDispatcher(
            repository=DatabaseBackfillRepository(
                resolved_database
            ),
            redis=active_redis,
        )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if runtime_bootstrap is not None:
            await runtime_bootstrap(
                resolved_database,
                resolved_settings,
            )
        try:
            yield
        finally:
            try:
                if owns_redis:
                    await active_redis.aclose()
            finally:
                await resolved_database.dispose()

    app = FastAPI(
        title="动环监控平台",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.settings = resolved_settings
    app.state.database = resolved_database
    app.state.sync_dispatcher = resolved_dispatcher
    app.state.backfill_dispatcher = resolved_backfill_dispatcher

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "service": service_name}

    @app.post("/api/v1/system/sync")
    async def manual_config_sync(
        _principal: AuthenticatedPrincipal = Depends(require_admin),
    ) -> dict[str, Any]:
        try:
            result = await app.state.sync_dispatcher.dispatch()
        except RuntimeError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="configuration sync dispatch failed",
            ) from exc
        return asdict(result)

    @app.post(
        "/api/v1/system/backfill",
        status_code=status.HTTP_202_ACCEPTED,
    )
    async def manual_backfill(
        request: ManualBackfillRequest,
        principal: AuthenticatedPrincipal = Depends(require_admin),
    ) -> list[dict[str, Any]]:
        try:
            jobs = (
                await app.state.backfill_dispatcher.dispatch_manual(
                    username=principal.username,
                    kind=request.kind,
                    window_start=request.window_start,
                    window_end=request.window_end,
                    point_ids=request.point_ids,
                )
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="invalid backfill request",
            ) from exc
        except RuntimeError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="backfill dispatch failed",
            ) from exc
        return [asdict(job) for job in jobs]

    @app.post(
        "/api/v1/system/initialize",
        status_code=status.HTTP_202_ACCEPTED,
    )
    async def initialize_history(
        request: InitializeRequest,
        principal: AuthenticatedPrincipal = Depends(require_admin),
    ) -> list[dict[str, Any]]:
        try:
            jobs = (
                await app.state.backfill_dispatcher.dispatch_initialize(
                    username=principal.username,
                    alarm_days=request.alarm_days,
                    data_days=request.data_days,
                )
            )
        except ActiveInitializationError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="initialization plan is already active",
            ) from exc
        except RuntimeError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="initialization dispatch failed",
            ) from exc
        return [asdict(job) for job in jobs]

    return app
