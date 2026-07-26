from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime
from enum import IntEnum
from typing import Annotated, Any, Literal, Protocol

from fastapi import (
    Depends,
    FastAPI,
    HTTPException,
    Path,
    Query,
    Request,
    WebSocket,
    status,
)
from fastapi.exceptions import RequestValidationError
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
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
from app.api.assets import (
    AssetQueryService,
    DatabaseAssetRepository,
    InvalidAssetQueryError,
    ResourceNotFoundError,
)
from app.api.alarms import (
    AlarmNotFoundError,
    AlarmQueryService,
    AlarmStateConflictError,
    DatabaseAlarmRepository,
    InvalidAlarmOperationError,
    InvalidAlarmQueryError,
    RedisAlarmEventPublisher,
    parse_csv_integers,
)
from app.api.overview import (
    DatabaseOverviewRepository,
    OverviewQueryService,
)
from app.api.security import require_admin, require_authenticated
from app.api.websocket import WebSocketGateway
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
from app.collector.monitoring import PlatformAlarmPublisher
from app.core.config import Settings, get_settings
from app.core.credentials import CredentialCipher, CredentialError
from app.core.database import Database
from app.services.silences import (
    DatabaseSilenceRepository,
    InvalidSilenceRuleError,
    SilenceRuleNotFoundError,
    SilenceRuleService,
    SilenceScopeNotFoundError,
)
from app.services.webhook_security import WebhookTargetValidator
from app.services.webhooks import (
    DatabaseWebhookEndpointService,
    DatabaseWebhookRouter,
    InvalidWebhookEndpointError,
    WebhookEndpointNotFoundError,
)
from app.worker.webhooks import (
    PlatformWebhookHealthReporter,
    WebhookDeliveryPipeline,
    WebhookHttpSender,
)


class SyncDispatcher(Protocol):
    async def dispatch(
        self,
        *,
        username: str,
        client_ip: str,
    ) -> SyncJobResult: ...


class CommunicationStatus(IntEnum):
    OFFLINE = 0
    ONLINE = 1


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


class AssetServiceProtocol(Protocol):
    async def spaces_tree(self) -> list[dict[str, Any]]: ...

    async def devices(
        self,
        *,
        q: str | None,
        space_id: str | None,
        device_type: str | None,
        comm_status: int | None,
        page: int,
        page_size: int,
    ) -> dict[str, Any]: ...

    async def device(self, resource_id: str) -> dict[str, Any]: ...

    async def device_points(
        self,
        resource_id: str,
    ) -> list[dict[str, Any]]: ...

    async def point_values(
        self,
        resource_id: str,
        *,
        start: datetime,
        end: datetime,
        granularity: str,
    ) -> dict[str, Any]: ...


class OverviewServiceProtocol(Protocol):
    async def snapshot(self) -> dict[str, Any]: ...


class AlarmServiceProtocol(Protocol):
    async def active(self, **kwargs: Any) -> dict[str, Any]: ...

    async def history(self, **kwargs: Any) -> dict[str, Any]: ...

    async def detail(self, guid: str) -> dict[str, Any]: ...

    async def acknowledge(
        self,
        guids: list[str],
        *,
        username: str,
        note: str | None,
        client_ip: str,
    ) -> dict[str, Any]: ...

    async def close(
        self,
        guid: str,
        *,
        username: str,
        note: str,
        client_ip: str,
    ) -> dict[str, Any]: ...


class SilenceServiceProtocol(Protocol):
    async def list(self, *, state: str) -> list[dict[str, Any]]: ...

    async def create(self, **kwargs: Any) -> dict[str, Any]: ...

    async def update(
        self,
        rule_id: int,
        **kwargs: Any,
    ) -> dict[str, Any]: ...

    async def delete(
        self,
        rule_id: int,
        *,
        username: str,
        client_ip: str,
    ) -> dict[str, bool]: ...

    async def quick(self, **kwargs: Any) -> dict[str, Any]: ...

    async def scope_options(
        self,
        *,
        scope_type: str,
        q: str,
        limit: int,
    ) -> list[dict[str, str]]: ...


class WebhookServiceProtocol(Protocol):
    async def list(self) -> list[dict[str, Any]]: ...

    async def create(self, **kwargs: Any) -> dict[str, Any]: ...

    async def update(
        self,
        endpoint_id: int,
        **kwargs: Any,
    ) -> dict[str, Any]: ...

    async def delete(
        self,
        endpoint_id: int,
        **kwargs: Any,
    ) -> dict[str, bool]: ...

    async def test(
        self,
        endpoint_id: int,
        **kwargs: Any,
    ) -> dict[str, Any]: ...

    async def deliveries(
        self,
        endpoint_id: int,
        *,
        page: int,
        page_size: int,
    ) -> dict[str, Any]: ...


class WebSocketGatewayProtocol(Protocol):
    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    async def serve(self, websocket: WebSocket) -> None: ...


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


AlarmGuid = Annotated[str, Field(min_length=1, max_length=256)]


class AckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    guids: list[AlarmGuid] = Field(min_length=1, max_length=100)
    note: str | None = Field(default=None, max_length=4_096)

    @field_validator("guids")
    @classmethod
    def normalize_guids(cls, values: list[str]) -> list[str]:
        normalized: list[str] = []
        seen: set[str] = set()
        for value in values:
            guid = value.strip()
            if not guid or any(ord(character) < 32 for character in guid):
                raise ValueError("invalid alarm guid")
            if guid not in seen:
                seen.add(guid)
                normalized.append(guid)
        return normalized

    @field_validator("note")
    @classmethod
    def normalize_optional_note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            return None
        if any(ord(character) < 32 for character in normalized):
            raise ValueError("invalid alarm note")
        return normalized


class CloseAlarmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str = Field(min_length=2, max_length=4_096)

    @field_validator("note")
    @classmethod
    def normalize_note(cls, value: str) -> str:
        normalized = value.strip()
        if (
            len(normalized) < 2
            or any(ord(character) < 32 for character in normalized)
        ):
            raise ValueError("invalid alarm note")
        return normalized


class SilenceRuleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope_type: Literal["space", "device", "point"]
    scope_id: str = Field(min_length=1, max_length=256)
    include_children: bool = True
    window_type: Literal["once", "daily", "weekly"]
    once_start: datetime | None = None
    once_end: datetime | None = None
    daily_start: str | None = Field(
        default=None,
        pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$",
    )
    daily_end: str | None = Field(
        default=None,
        pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$",
    )
    weekdays: list[int] | None = Field(default=None, max_length=7)
    levels: list[int] = Field(default_factory=list, max_length=5)
    reason: str = Field(min_length=2, max_length=512)
    enabled: bool = True

    @field_validator("scope_id", "reason")
    @classmethod
    def normalize_text(cls, value: str) -> str:
        normalized = value.strip()
        if (
            not normalized
            or any(ord(character) < 32 for character in normalized)
        ):
            raise ValueError("invalid silence text")
        return normalized


class QuickSilenceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    point_id: str = Field(min_length=1, max_length=256)
    duration_min: Literal[30, 120, 480, 1440]
    reason: str = Field(min_length=2, max_length=512)

    @field_validator("point_id", "reason")
    @classmethod
    def normalize_text(cls, value: str) -> str:
        normalized = value.strip()
        if (
            not normalized
            or any(ord(character) < 32 for character in normalized)
        ):
            raise ValueError("invalid quick silence text")
        return normalized


class WebhookEndpointCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    url: str = Field(min_length=1, max_length=2_048)
    secret: SecretStr
    enabled: bool = True
    level_filter: list[int] = Field(
        default_factory=lambda: [1, 2, 3, 4, 5],
        min_length=1,
        max_length=5,
    )
    event_filter: list[
        Literal["occur", "recover", "ack"]
    ] = Field(
        default_factory=lambda: ["occur", "recover", "ack"],
        min_length=1,
        max_length=3,
    )

    @field_validator("name", "url")
    @classmethod
    def normalize_webhook_text(cls, value: str) -> str:
        normalized = value.strip()
        if (
            not normalized
            or any(ord(character) < 32 for character in normalized)
        ):
            raise ValueError("invalid webhook text")
        return normalized

    @field_validator("secret")
    @classmethod
    def validate_webhook_secret(
        cls,
        value: SecretStr,
    ) -> SecretStr:
        plaintext = value.get_secret_value()
        if (
            not 16 <= len(plaintext.encode("utf-8")) <= 1_024
            or not plaintext.strip()
            or any(ord(character) < 32 for character in plaintext)
        ):
            raise ValueError("invalid webhook secret")
        return value

    @model_validator(mode="after")
    def validate_webhook_filters(
        self,
    ) -> WebhookEndpointCreateRequest:
        if (
            len(set(self.level_filter)) != len(self.level_filter)
            or any(
                isinstance(level, bool) or not 1 <= level <= 5
                for level in self.level_filter
            )
            or len(set(self.event_filter)) != len(self.event_filter)
        ):
            raise ValueError("invalid webhook filters")
        return self


class WebhookEndpointUpdateRequest(WebhookEndpointCreateRequest):
    secret: SecretStr | None = None

    @field_validator("secret")
    @classmethod
    def validate_optional_webhook_secret(
        cls,
        value: SecretStr | None,
    ) -> SecretStr | None:
        if value is None:
            return None
        return WebhookEndpointCreateRequest.validate_webhook_secret(
            value
        )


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
    asset_service: AssetServiceProtocol | None = None,
    overview_service: OverviewServiceProtocol | None = None,
    alarm_service: AlarmServiceProtocol | None = None,
    silence_service: SilenceServiceProtocol | None = None,
    webhook_service: WebhookServiceProtocol | None = None,
    websocket_gateway: WebSocketGatewayProtocol | None = None,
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
    resolved_asset_service = asset_service
    resolved_overview_service = overview_service
    resolved_alarm_service = alarm_service
    resolved_silence_service = silence_service
    resolved_webhook_service = webhook_service
    resolved_websocket_gateway = websocket_gateway
    resolved_token_codec = token_codec or JwtCodec(
        secret=resolved_settings.jwt_secret.get_secret_value(),
        expire_hours=resolved_settings.jwt_expire_hours,
    )
    if (
        resolved_dispatcher is None
        or resolved_backfill_dispatcher is None
        or resolved_auth_service is None
        or resolved_asset_service is None
        or resolved_overview_service is None
        or resolved_alarm_service is None
        or resolved_silence_service is None
        or resolved_websocket_gateway is None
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
    if resolved_asset_service is None:
        resolved_asset_service = AssetQueryService(
            repository=DatabaseAssetRepository(
                resolved_database
            ),
            redis=active_redis,
        )
    if resolved_overview_service is None:
        resolved_overview_service = OverviewQueryService(
            repository=DatabaseOverviewRepository(
                resolved_database
            ),
            redis=active_redis,
        )
    if resolved_alarm_service is None:
        resolved_alarm_service = AlarmQueryService(
            repository=DatabaseAlarmRepository(
                resolved_database,
                webhook_router=DatabaseWebhookRouter(),
            ),
            publisher=RedisAlarmEventPublisher(active_redis),
        )
    if resolved_silence_service is None:
        resolved_silence_service = SilenceRuleService(
            repository=DatabaseSilenceRepository(resolved_database),
            publisher=RedisAlarmEventPublisher(active_redis),
        )
    if resolved_websocket_gateway is None:
        resolved_websocket_gateway = WebSocketGateway(
            redis=active_redis,
            token_codec=resolved_token_codec,
        )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if runtime_bootstrap is not None:
            await runtime_bootstrap(
                resolved_database,
                resolved_settings,
            )
        await resolved_websocket_gateway.start()
        try:
            yield
        finally:
            try:
                await resolved_websocket_gateway.stop()
            finally:
                try:
                    sender = app.state.webhook_sender
                    if sender is not None:
                        await sender.aclose()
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
    app.state.asset_service = resolved_asset_service
    app.state.overview_service = resolved_overview_service
    app.state.alarm_service = resolved_alarm_service
    app.state.silence_service = resolved_silence_service
    app.state.webhook_service = resolved_webhook_service
    app.state.webhook_sender = None
    app.state.redis = active_redis
    app.state.websocket_gateway = resolved_websocket_gateway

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

    @app.websocket("/api/v1/ws")
    async def websocket_endpoint(websocket: WebSocket) -> None:
        await app.state.websocket_gateway.serve(websocket)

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

    @app.get("/api/v1/overview")
    async def overview(
        _principal: AuthenticatedPrincipal = Depends(
            require_authenticated
        ),
    ) -> dict[str, Any]:
        try:
            return await app.state.overview_service.snapshot()
        except Exception:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="overview query unavailable",
            ) from None

    @app.get("/api/v1/spaces/tree")
    async def spaces_tree(
        _principal: AuthenticatedPrincipal = Depends(
            require_authenticated
        ),
    ) -> list[dict[str, Any]]:
        return await _asset_response(
            app.state.asset_service.spaces_tree()
        )

    @app.get("/api/v1/devices")
    async def devices(
        q: str | None = Query(default=None, max_length=128),
        space_id: str | None = Query(default=None, max_length=256),
        device_type: str | None = Query(
            default=None,
            max_length=128,
        ),
        comm_status: CommunicationStatus | None = Query(default=None),
        page: int = Query(default=1, ge=1, le=1_000_000),
        page_size: int = Query(default=20, ge=1, le=200),
        _principal: AuthenticatedPrincipal = Depends(
            require_authenticated
        ),
    ) -> dict[str, Any]:
        return await _asset_response(
            app.state.asset_service.devices(
                q=q,
                space_id=space_id,
                device_type=device_type,
                comm_status=(
                    None
                    if comm_status is None
                    else int(comm_status)
                ),
                page=page,
                page_size=page_size,
            )
        )

    @app.get("/api/v1/devices/{resource_id}")
    async def device(
        resource_id: str = Path(min_length=1, max_length=256),
        _principal: AuthenticatedPrincipal = Depends(
            require_authenticated
        ),
    ) -> dict[str, Any]:
        return await _asset_response(
            app.state.asset_service.device(resource_id)
        )

    @app.get("/api/v1/devices/{resource_id}/points")
    async def device_points(
        resource_id: str = Path(min_length=1, max_length=256),
        _principal: AuthenticatedPrincipal = Depends(
            require_authenticated
        ),
    ) -> list[dict[str, Any]]:
        return await _asset_response(
            app.state.asset_service.device_points(resource_id)
        )

    @app.get("/api/v1/points/{resource_id}/values")
    async def point_values(
        resource_id: str = Path(min_length=1, max_length=256),
        start: datetime = Query(),
        end: datetime = Query(),
        granularity: Literal[
            "auto",
            "raw",
            "5m",
            "1h",
        ] = Query(default="auto"),
        _principal: AuthenticatedPrincipal = Depends(
            require_authenticated
        ),
    ) -> dict[str, Any]:
        return await _asset_response(
            app.state.asset_service.point_values(
                resource_id,
                start=start,
                end=end,
                granularity=granularity,
            )
        )

    @app.get("/api/v1/alarms/active")
    async def active_alarms(
        levels: str | None = Query(default=None, max_length=64),
        acked: bool | None = Query(default=None),
        q: str | None = Query(default=None, max_length=256),
        page: int = Query(default=1, ge=1, le=1_000_000),
        page_size: int = Query(default=20, ge=1, le=200),
        sort: Literal["level", "time", "status"] = Query(default="level"),
        order: Literal["asc", "desc"] = Query(default="asc"),
        _principal: AuthenticatedPrincipal = Depends(require_authenticated),
    ) -> dict[str, Any]:
        parsed_levels = _alarm_csv(
            levels,
            field="levels",
            minimum=1,
            maximum=5,
        )
        return await _alarm_response(
            app.state.alarm_service.active(
                levels=parsed_levels,
                acked=acked,
                q=q,
                page=page,
                page_size=page_size,
                sort=sort,
                order=order,
            )
        )

    @app.get("/api/v1/alarms")
    async def alarm_history(
        begin: datetime = Query(),
        end: datetime = Query(),
        levels: str | None = Query(default=None, max_length=64),
        types: str | None = Query(default=None, max_length=128),
        recovered: bool | None = Query(default=None),
        acked: bool | None = Query(default=None),
        include_silenced: bool = Query(default=True),
        q: str | None = Query(default=None, max_length=256),
        page: int = Query(default=1, ge=1, le=1_000_000),
        page_size: int = Query(default=20, ge=1, le=200),
        sort: Literal["level", "time"] = Query(default="time"),
        order: Literal["asc", "desc"] = Query(default="desc"),
        _principal: AuthenticatedPrincipal = Depends(require_authenticated),
    ) -> dict[str, Any]:
        parsed_levels = _alarm_csv(
            levels,
            field="levels",
            minimum=1,
            maximum=5,
        )
        parsed_types = _alarm_csv(
            types,
            field="types",
            minimum=-32_768,
            maximum=32_767,
        )
        return await _alarm_response(
            app.state.alarm_service.history(
                begin=begin,
                end=end,
                levels=parsed_levels,
                types=parsed_types,
                recovered=recovered,
                acked=acked,
                include_silenced=include_silenced,
                q=q,
                page=page,
                page_size=page_size,
                sort=sort,
                order=order,
            )
        )

    @app.get("/api/v1/alarms/{guid}")
    async def alarm_detail(
        guid: str = Path(min_length=1, max_length=256),
        _principal: AuthenticatedPrincipal = Depends(require_authenticated),
    ) -> dict[str, Any]:
        return await _alarm_response(app.state.alarm_service.detail(guid))

    @app.post("/api/v1/alarms/ack")
    async def acknowledge_alarms(
        payload: AckRequest,
        request: Request,
        principal: AuthenticatedPrincipal = Depends(require_admin),
    ) -> dict[str, Any]:
        return await _alarm_operation_response(
            app.state.alarm_service.acknowledge(
                payload.guids,
                username=principal.username,
                note=payload.note,
                client_ip=_client_ip(request),
            )
        )

    @app.post("/api/v1/alarms/{guid}/close")
    async def close_alarm(
        payload: CloseAlarmRequest,
        request: Request,
        guid: str = Path(min_length=1, max_length=256),
        principal: AuthenticatedPrincipal = Depends(require_admin),
    ) -> dict[str, Any]:
        return await _alarm_operation_response(
            app.state.alarm_service.close(
                guid,
                username=principal.username,
                note=payload.note,
                client_ip=_client_ip(request),
            )
        )

    @app.get("/api/v1/silences")
    async def silence_rules(
        state: Literal["active", "expired", "all"] = Query(
            default="active"
        ),
        _principal: AuthenticatedPrincipal = Depends(
            require_authenticated
        ),
    ) -> list[dict[str, Any]]:
        return await _silence_response(
            app.state.silence_service.list(state=state)
        )

    @app.get("/api/v1/silences/scope-options")
    async def silence_scope_options(
        scope_type: Literal["space", "device", "point"] = Query(),
        q: str = Query(default="", max_length=128),
        limit: int = Query(default=20, ge=1, le=50),
        _principal: AuthenticatedPrincipal = Depends(
            require_authenticated
        ),
    ) -> list[dict[str, str]]:
        return await _silence_response(
            app.state.silence_service.scope_options(
                scope_type=scope_type,
                q=q,
                limit=limit,
            )
        )

    @app.post(
        "/api/v1/silences",
        status_code=status.HTTP_201_CREATED,
    )
    async def create_silence_rule(
        payload: SilenceRuleRequest,
        request: Request,
        principal: AuthenticatedPrincipal = Depends(require_admin),
    ) -> dict[str, Any]:
        return await _silence_response(
            app.state.silence_service.create(
                **payload.model_dump(),
                username=principal.username,
                client_ip=_client_ip(request),
            )
        )

    @app.put("/api/v1/silences/{rule_id}")
    async def update_silence_rule(
        payload: SilenceRuleRequest,
        request: Request,
        rule_id: int = Path(ge=1),
        principal: AuthenticatedPrincipal = Depends(require_admin),
    ) -> dict[str, Any]:
        return await _silence_response(
            app.state.silence_service.update(
                rule_id,
                **payload.model_dump(),
                username=principal.username,
                client_ip=_client_ip(request),
            )
        )

    @app.delete("/api/v1/silences/{rule_id}")
    async def delete_silence_rule(
        request: Request,
        rule_id: int = Path(ge=1),
        principal: AuthenticatedPrincipal = Depends(require_admin),
    ) -> dict[str, bool]:
        return await _silence_response(
            app.state.silence_service.delete(
                rule_id,
                username=principal.username,
                client_ip=_client_ip(request),
            )
        )

    @app.post(
        "/api/v1/silences/quick",
        status_code=status.HTTP_201_CREATED,
    )
    async def quick_silence(
        payload: QuickSilenceRequest,
        request: Request,
        principal: AuthenticatedPrincipal = Depends(require_admin),
    ) -> dict[str, Any]:
        return await _silence_response(
            app.state.silence_service.quick(
                **payload.model_dump(),
                username=principal.username,
                client_ip=_client_ip(request),
            )
        )

    @app.get("/api/v1/webhooks")
    async def webhook_endpoints(
        _principal: AuthenticatedPrincipal = Depends(require_admin),
    ) -> list[dict[str, Any]]:
        return await _webhook_response(
            _webhook_service(app).list()
        )

    @app.post(
        "/api/v1/webhooks",
        status_code=status.HTTP_201_CREATED,
    )
    async def create_webhook_endpoint(
        payload: WebhookEndpointCreateRequest,
        request: Request,
        principal: AuthenticatedPrincipal = Depends(require_admin),
    ) -> dict[str, Any]:
        return await _webhook_response(
            _webhook_service(app).create(
                **payload.model_dump(),
                username=principal.username,
                client_ip=_client_ip(request),
            )
        )

    @app.put("/api/v1/webhooks/{endpoint_id}")
    async def update_webhook_endpoint(
        payload: WebhookEndpointUpdateRequest,
        request: Request,
        endpoint_id: int = Path(ge=1),
        principal: AuthenticatedPrincipal = Depends(require_admin),
    ) -> dict[str, Any]:
        return await _webhook_response(
            _webhook_service(app).update(
                endpoint_id,
                **payload.model_dump(),
                username=principal.username,
                client_ip=_client_ip(request),
            )
        )

    @app.delete("/api/v1/webhooks/{endpoint_id}")
    async def delete_webhook_endpoint(
        request: Request,
        endpoint_id: int = Path(ge=1),
        principal: AuthenticatedPrincipal = Depends(require_admin),
    ) -> dict[str, bool]:
        return await _webhook_response(
            _webhook_service(app).delete(
                endpoint_id,
                username=principal.username,
                client_ip=_client_ip(request),
            )
        )

    @app.post("/api/v1/webhooks/{endpoint_id}/test")
    async def test_webhook_endpoint(
        request: Request,
        endpoint_id: int = Path(ge=1),
        principal: AuthenticatedPrincipal = Depends(require_admin),
    ) -> dict[str, Any]:
        return await _webhook_response(
            _webhook_service(app).test(
                endpoint_id,
                username=principal.username,
                client_ip=_client_ip(request),
            )
        )

    @app.get("/api/v1/webhooks/{endpoint_id}/deliveries")
    async def webhook_deliveries(
        endpoint_id: int = Path(ge=1),
        page: int = Query(default=1, ge=1, le=1_000_000),
        page_size: int = Query(default=20, ge=1, le=200),
        _principal: AuthenticatedPrincipal = Depends(require_admin),
    ) -> dict[str, Any]:
        return await _webhook_response(
            _webhook_service(app).deliveries(
                endpoint_id,
                page=page,
                page_size=page_size,
            )
        )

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


async def _asset_response(operation: Awaitable[Any]) -> Any:
    try:
        return await operation
    except ResourceNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="resource not found",
        ) from None
    except InvalidAssetQueryError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="invalid asset query",
        ) from None
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="asset query unavailable",
        ) from None


def _alarm_csv(
    value: str | None,
    *,
    field: str,
    minimum: int,
    maximum: int,
) -> tuple[int, ...] | None:
    try:
        return parse_csv_integers(
            value,
            field=field,
            minimum=minimum,
            maximum=maximum,
        )
    except InvalidAlarmQueryError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="invalid alarm query",
        ) from None


async def _alarm_response(operation: Awaitable[Any]) -> Any:
    try:
        return await operation
    except AlarmNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="alarm not found",
        ) from None
    except InvalidAlarmQueryError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="invalid alarm query",
        ) from None
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="alarm query unavailable",
        ) from None


async def _alarm_operation_response(operation: Awaitable[Any]) -> Any:
    try:
        return await operation
    except AlarmNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="alarm not found",
        ) from None
    except AlarmStateConflictError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="alarm state conflict",
        ) from None
    except InvalidAlarmOperationError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="invalid alarm operation",
        ) from None
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="alarm operation unavailable",
        ) from None


async def _silence_response(operation: Awaitable[Any]) -> Any:
    try:
        return await operation
    except (SilenceRuleNotFoundError, SilenceScopeNotFoundError):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="silence rule or scope not found",
        ) from None
    except InvalidSilenceRuleError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="invalid silence rule",
        ) from None
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="silence operation unavailable",
        ) from None


def _webhook_service(app: FastAPI) -> WebhookServiceProtocol:
    service = app.state.webhook_service
    if service is not None:
        return service
    try:
        validator = WebhookTargetValidator()
        sender = WebhookHttpSender(validator=validator)
        redis = app.state.redis
        pipeline = WebhookDeliveryPipeline(
            database=app.state.database,
            cipher=CredentialCipher(app.state.settings.secret_key),
            sender=sender,
            reporter=(
                None
                if redis is None
                else PlatformWebhookHealthReporter(
                    PlatformAlarmPublisher(redis=redis)
                )
            ),
        )
        service = DatabaseWebhookEndpointService(
            database=app.state.database,
            cipher=CredentialCipher(app.state.settings.secret_key),
            validator=validator,
            delivery_executor=pipeline,
        )
    except (CredentialError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="webhook service unavailable",
        ) from None
    app.state.webhook_sender = sender
    app.state.webhook_service = service
    return service


async def _webhook_response(operation: Awaitable[Any]) -> Any:
    try:
        return await operation
    except WebhookEndpointNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="webhook endpoint not found",
        ) from None
    except InvalidWebhookEndpointError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="invalid webhook endpoint",
        ) from None
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="webhook operation unavailable",
        ) from None
