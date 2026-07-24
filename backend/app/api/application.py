from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime
from typing import Any, Literal, Protocol

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)
from redis.asyncio import Redis
from starlette.responses import JSONResponse

from app.api.auth import (
    AuthenticatedPrincipal,
    AuthenticationResult,
    AuthenticationUnavailableError,
    InvalidCredentialsError,
    JwtCodec,
    build_authentication_service,
)
from app.api.security import require_admin, require_authenticated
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
    async def dispatch(
        self,
        *,
        username: str,
        client_ip: str,
    ) -> SyncJobResult: ...


class AuthenticationServiceProtocol(Protocol):
    async def login(
        self,
        *,
        username: str,
        password: str,
        client_ip: str,
    ) -> AuthenticationResult: ...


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


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=1024)

    @field_validator("username")
    @classmethod
    def normalize_username_input(cls, value: str) -> str:
        normalized = value.strip()
        if (
            not normalized
            or any(ord(character) < 32 for character in normalized)
        ):
            raise ValueError("invalid username")
        return normalized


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
    auth_service: AuthenticationServiceProtocol | None = None,
    token_codec: JwtCodec | None = None,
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
    resolved_auth_service = auth_service
    resolved_token_codec = token_codec or JwtCodec(
        secret=resolved_settings.jwt_secret.get_secret_value(),
        expire_hours=resolved_settings.jwt_expire_hours,
    )
    if (
        resolved_dispatcher is None
        or resolved_backfill_dispatcher is None
        or resolved_auth_service is None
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
    if resolved_auth_service is None:
        resolved_auth_service = build_authentication_service(
            settings=resolved_settings,
            redis=active_redis,
            database=resolved_database,
            token_codec=resolved_token_codec,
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
    app.state.auth_service = resolved_auth_service
    app.state.token_codec = resolved_token_codec

    @app.exception_handler(RequestValidationError)
    async def safe_validation_error(
        _request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        errors = [
            {
                key: error[key]
                for key in ("type", "loc", "msg")
                if key in error
            }
            for error in exc.errors()
        ]
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": errors},
        )

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "service": service_name}

    @app.post("/api/v1/auth/login")
    async def login(
        payload: LoginRequest,
        request: Request,
    ) -> dict[str, Any]:
        try:
            result = await app.state.auth_service.login(
                username=payload.username,
                password=payload.password,
                client_ip=_client_ip(request),
            )
        except InvalidCredentialsError:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="invalid username or password",
            ) from None
        except AuthenticationUnavailableError:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="authentication service unavailable",
            ) from None
        return {
            "token": result.token,
            "user": _user_payload(result.user),
        }

    @app.get("/api/v1/auth/me")
    async def current_user(
        principal: AuthenticatedPrincipal = Depends(
            require_authenticated
        ),
    ) -> dict[str, str]:
        return _user_payload(principal)

    @app.post("/api/v1/system/sync")
    async def manual_config_sync(
        request: Request,
        principal: AuthenticatedPrincipal = Depends(require_admin),
    ) -> dict[str, Any]:
        try:
            result = await app.state.sync_dispatcher.dispatch(
                username=principal.username,
                client_ip=_client_ip(request),
            )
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


def _user_payload(
    principal: AuthenticatedPrincipal,
) -> dict[str, str]:
    return {
        "username": principal.username,
        "display_name": (
            principal.display_name or principal.username
        ),
        "role": principal.role,
    }


def _client_ip(request: Request) -> str:
    client = request.client
    return "" if client is None else client.host
