from __future__ import annotations

import asyncio
import ipaddress
import re
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime
from enum import IntEnum
from typing import Annotated, Any, Literal, Protocol
from urllib.parse import quote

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
    RootModel,
    SecretStr,
    field_validator,
    model_validator,
)
from redis.asyncio import Redis
from starlette.responses import JSONResponse, StreamingResponse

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
    parse_csv_integers,
)
from app.api.alarm_stats import (
    AlarmStatsService,
    DatabaseAlarmStatsRepository,
    InvalidAlarmStatsQueryError,
)
from app.api.overview import (
    DatabaseOverviewRepository,
    OverviewQueryService,
)
from app.api.bigscreen import (
    BigscreenQueryService,
    DatabaseBigscreenRepository,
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
from app.services.notification_config import (
    DatabaseNotificationConfigService,
    InvalidNotificationConfigError,
    NotificationConfigConflictError,
    NotificationConfigNotFoundError,
)
from app.services.exports import (
    DatabaseExportJobRepository,
    ExportJobService,
    ExportNotFoundError,
    ExportNotReadyError,
    InvalidExportRequestError,
    RedisExportNotifier,
)
from app.services.system_console import (
    DatabaseSystemConsoleRepository,
    InvalidSystemRequestError,
    SystemConsoleService,
    SystemDataError,
)
from app.services.webhook_security import WebhookTargetValidator
from app.services.pagination import MAX_PAGE, OffsetTooDeepError
from app.services.ws_outbox import WsOutboxPublisher, WsOutboxScheduler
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
from app.worker.notification_pipeline import (
    DatabaseNotificationPipeline,
    PlatformChannelHealthReporter,
)
from app.worker.notifications import (
    NotificationAdapterFactory,
    NotificationAdapters,
    NotificationInputError,
    Receiver,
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


class BigscreenServiceProtocol(Protocol):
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


class AlarmStatsServiceProtocol(Protocol):
    async def stats(self, **kwargs: Any) -> dict[str, Any]: ...


class ExportServiceProtocol(Protocol):
    async def create(self, **kwargs: Any) -> dict[str, Any]: ...

    async def list_for_user(
        self,
        username: str,
    ) -> list[dict[str, Any]]: ...

    async def prepare_download(
        self,
        job_id: int,
        username: str,
    ) -> Any: ...


class SystemServiceProtocol(Protocol):
    async def health(self) -> dict[str, Any]: ...

    async def jobs(self, *, kind: str) -> dict[str, Any]: ...

    async def settings(self) -> dict[str, Any]: ...

    async def update_settings(self, **kwargs: Any) -> dict[str, Any]: ...

    async def audit(self, **kwargs: Any) -> dict[str, Any]: ...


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


class NotificationServiceProtocol(Protocol):
    async def matrix(self) -> list[dict[str, Any]]: ...

    async def update_matrix(
        self,
        rows: list[dict[str, Any]],
        **kwargs: Any,
    ) -> list[dict[str, Any]]: ...

    async def groups(self) -> list[dict[str, Any]]: ...

    async def create_group(self, **kwargs: Any) -> dict[str, Any]: ...

    async def update_group(
        self,
        group_id: int,
        **kwargs: Any,
    ) -> dict[str, Any]: ...

    async def delete_group(
        self,
        group_id: int,
        **kwargs: Any,
    ) -> dict[str, bool]: ...

    async def logs(self, **kwargs: Any) -> dict[str, Any]: ...

    async def template_preview(
        self,
        *,
        level: int,
    ) -> dict[str, Any]: ...

    async def test(self, **kwargs: Any) -> dict[str, Any]: ...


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


class ExportJobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["point_data", "alarm_list"]
    params: dict[str, Any]


class EmsSettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_url: str | None = Field(default=None, min_length=1, max_length=2_048)
    username: str | None = Field(default=None, min_length=1, max_length=128)
    password: SecretStr | None = Field(
        default=None,
        min_length=1,
        max_length=1_024,
    )
    version: str | None = Field(default=None, min_length=1, max_length=128)
    recv_host: str | None = Field(default=None, min_length=1, max_length=253)
    recv_port: int | None = Field(default=None, ge=1, le=65_535)
    allowed_sources: list[str] | None = Field(
        default=None,
        max_length=64,
    )
    trusted_proxies: list[str] | None = Field(
        default=None,
        max_length=64,
    )


class HeartbeatSettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    interval_s: int | None = Field(default=None, ge=1, le=3_600)
    fail_threshold: int | None = Field(default=None, ge=1, le=100)


class DebounceSettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    window_min: float | None = Field(default=None, gt=0, le=1_440)


class StormSettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    global_per_min: int | None = Field(
        default=None,
        ge=1,
        le=100_000,
    )
    device_per_min: int | None = Field(
        default=None,
        ge=1,
        le=100_000,
    )
    summary_interval_min: float | None = Field(
        default=None,
        gt=0,
        le=1_440,
    )


class RemindSettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    levels: list[int] | None = Field(default=None, min_length=1, max_length=2)
    interval_min: float | None = Field(default=None, gt=0, le=1_440)


class RecoverNoticeSettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    levels: list[int] | None = Field(default=None, min_length=1, max_length=3)
    channels: list[str] | None = Field(
        default=None,
        min_length=1,
        max_length=1,
    )


class FreshnessSettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    data_stall_alarm_s: int | None = Field(default=None, ge=60, le=3_600)


class BackfillSettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    batch_points: int | None = Field(default=None, ge=1, le=100)
    batch_gap_s: float | None = Field(default=None, ge=2, le=60)
    init_data_days: int | None = Field(default=None, ge=0, le=7)
    init_alarm_days: int | None = Field(default=None, ge=1, le=30)


class ReconcileSettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    daily_at: str | None = Field(
        default=None,
        pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$",
    )


class VoiceSettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str | None = Field(default=None, min_length=1, max_length=32)
    fallback: str | None = Field(default=None, min_length=1, max_length=32)


class WebhookSettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allowed_cidrs: list[str] | None = Field(
        default=None,
        min_length=1,
        max_length=64,
    )
    allowed_ports: list[int] | None = Field(
        default=None,
        min_length=1,
        max_length=64,
    )


class WecomSettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["group_robot"] | None = None
    webhook_url: SecretStr | None = Field(
        default=None,
        min_length=1,
        max_length=2_048,
    )


class SmtpSettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host: str | None = Field(default=None, min_length=1, max_length=253)
    port: int | None = Field(default=None, ge=1, le=65_535)
    user: str | None = Field(default=None, min_length=1, max_length=256)
    password: SecretStr | None = Field(
        default=None,
        min_length=1,
        max_length=4_096,
    )
    from_address: str | None = Field(
        default=None,
        alias="from",
        min_length=3,
        max_length=320,
    )


class SmsSettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_url: str | None = Field(default=None, min_length=1, max_length=2_048)
    app_key: str | None = Field(default=None, min_length=1, max_length=256)
    app_secret: SecretStr | None = Field(
        default=None,
        min_length=1,
        max_length=4_096,
    )


class SystemSettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ems: EmsSettingsPatch | None = None
    heartbeat: HeartbeatSettingsPatch | None = None
    debounce: DebounceSettingsPatch | None = None
    storm: StormSettingsPatch | None = None
    remind: RemindSettingsPatch | None = None
    recover_notice: RecoverNoticeSettingsPatch | None = None
    freshness: FreshnessSettingsPatch | None = None
    backfill: BackfillSettingsPatch | None = None
    reconcile: ReconcileSettingsPatch | None = None
    voice: VoiceSettingsPatch | None = None
    webhook: WebhookSettingsPatch | None = None
    wecom: WecomSettingsPatch | None = None
    smtp: SmtpSettingsPatch | None = None
    sms: SmsSettingsPatch | None = None

    @model_validator(mode="after")
    def require_patch(self) -> SystemSettingsPatch:
        selected = self.model_dump(exclude_unset=True, by_alias=True)
        if not selected or any(not value for value in selected.values()):
            raise ValueError("settings patch must not be empty")
        return self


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


class NotifyMatrixRowRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    level: int = Field(ge=1, le=5)
    voice: bool
    sms: bool
    wecom: bool
    email: bool
    group_id: int = Field(ge=1)


class NotifyMatrixRequest(RootModel[list[NotifyMatrixRowRequest]]):
    @model_validator(mode="after")
    def validate_matrix(self) -> NotifyMatrixRequest:
        if (
            len(self.root) != 5
            or sorted(row.level for row in self.root)
            != [1, 2, 3, 4, 5]
        ):
            raise ValueError("notification matrix must contain levels 1-5")
        return self


class NotifyMemberRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    phone: str | None = Field(default=None, max_length=32)
    email: str | None = Field(default=None, max_length=320)
    wecom: str | None = Field(default=None, max_length=64)
    enabled: bool = True

    @field_validator("name")
    @classmethod
    def normalize_member_name(cls, value: str) -> str:
        normalized = value.strip()
        if (
            not normalized
            or any(ord(character) < 32 for character in normalized)
        ):
            raise ValueError("invalid notification member name")
        return normalized

    @field_validator("phone", "email", "wecom")
    @classmethod
    def normalize_member_contact(
        cls,
        value: str | None,
    ) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            return None
        if any(ord(character) < 32 for character in normalized):
            raise ValueError("invalid notification member contact")
        return normalized

    @model_validator(mode="after")
    def validate_member(self) -> NotifyMemberRequest:
        if self.phone is None and self.email is None and self.wecom is None:
            raise ValueError("notification member requires a contact")
        try:
            Receiver(
                name=self.name,
                phone=self.phone,
                email=self.email,
                wecom_account=self.wecom,
            )
        except NotificationInputError as exc:
            raise ValueError(
                "invalid notification member contact"
            ) from exc
        return self


class NotifyGroupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    members: list[NotifyMemberRequest] = Field(
        default_factory=list,
        max_length=100,
    )

    @field_validator("name")
    @classmethod
    def normalize_group_name(cls, value: str) -> str:
        normalized = value.strip()
        if (
            not normalized
            or any(ord(character) < 32 for character in normalized)
        ):
            raise ValueError("invalid notification group name")
        return normalized

    @model_validator(mode="after")
    def validate_members(self) -> NotifyGroupRequest:
        names = [member.name.casefold() for member in self.members]
        if len(set(names)) != len(names):
            raise ValueError("duplicate notification member")
        return self


class NotifyTestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    channel: Literal["voice", "sms", "wecom", "email"]
    member_id: int = Field(ge=1)
    text: str = Field(min_length=1, max_length=500)

    @field_validator("text")
    @classmethod
    def normalize_test_text(cls, value: str) -> str:
        normalized = value.strip()
        if (
            not normalized
            or re.search(r"(?i)(?:https?://|www\.)", normalized)
            or any(
                ord(character) < 32
                and character not in {"\n", "\t"}
                for character in normalized
            )
        ):
            raise ValueError("invalid notification test text")
        return normalized




LOGGER = logging.getLogger("api.application")

async def _noop() -> None:
    return None


async def _close_optional(resource: Any) -> None:
    if resource is not None:
        await resource.aclose()


async def _shutdown_all(
    *steps: Callable[[], Awaitable[None]],
) -> None:
    """Run every shutdown step; re-raise the first failure once all have run."""
    first: BaseException | None = None
    for step in steps:
        try:
            await step()
        except Exception as exc:
            LOGGER.warning(
                "API shutdown step failed error_type=%s",
                type(exc).__name__,
            )
            if first is None:
                first = exc
    if first is not None:
        raise first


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
    bigscreen_service: BigscreenServiceProtocol | None = None,
    alarm_service: AlarmServiceProtocol | None = None,
    alarm_stats_service: AlarmStatsServiceProtocol | None = None,
    export_service: ExportServiceProtocol | None = None,
    system_service: SystemServiceProtocol | None = None,
    silence_service: SilenceServiceProtocol | None = None,
    webhook_service: WebhookServiceProtocol | None = None,
    notification_service: NotificationServiceProtocol | None = None,
    websocket_gateway: WebSocketGatewayProtocol | None = None,
) -> FastAPI:
    resolved_settings = settings or get_settings()
    resolved_database = database or Database(
        resolved_settings,
        profile="api",
    )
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
    resolved_bigscreen_service = bigscreen_service
    resolved_alarm_service = alarm_service
    resolved_alarm_stats_service = alarm_stats_service
    resolved_export_service = export_service
    resolved_system_service = system_service
    resolved_silence_service = silence_service
    resolved_webhook_service = webhook_service
    resolved_notification_service = notification_service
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
        or resolved_bigscreen_service is None
        or resolved_alarm_service is None
        or resolved_export_service is None
        or resolved_system_service is None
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
    if resolved_bigscreen_service is None:
        resolved_bigscreen_service = BigscreenQueryService(
            repository=DatabaseBigscreenRepository(
                resolved_database
            ),
            redis=active_redis,
        )
    outbox_publisher: WsOutboxPublisher | None = None

    def ws_outbox_publisher() -> WsOutboxPublisher:
        nonlocal outbox_publisher
        if outbox_publisher is None:
            outbox_publisher = WsOutboxPublisher(
                database=resolved_database,
                redis=active_redis,
            )
        return outbox_publisher

    if resolved_alarm_service is None:
        resolved_alarm_service = AlarmQueryService(
            repository=DatabaseAlarmRepository(
                resolved_database,
                webhook_router=DatabaseWebhookRouter(),
            ),
            publisher=ws_outbox_publisher(),
        )
    if resolved_alarm_stats_service is None:
        resolved_alarm_stats_service = AlarmStatsService(
            repository=DatabaseAlarmStatsRepository(
                resolved_database
            )
        )
    if resolved_export_service is None:
        resolved_export_service = ExportJobService(
            repository=DatabaseExportJobRepository(
                resolved_database
            ),
            notifier=RedisExportNotifier(active_redis),
            export_dir=resolved_settings.export_dir,
        )
    if resolved_system_service is None:
        resolved_system_service = SystemConsoleService(
            repository=DatabaseSystemConsoleRepository(
                resolved_database
            ),
            redis=active_redis,
            secret_key=resolved_settings.secret_key,
            disk_path=resolved_settings.export_dir,
            pool_status=getattr(
                resolved_database,
                "pool_status",
                None,
            ),
        )
    if resolved_silence_service is None:
        resolved_silence_service = SilenceRuleService(
            repository=DatabaseSilenceRepository(resolved_database),
            publisher=ws_outbox_publisher(),
        )
    if resolved_websocket_gateway is None:
        resolved_websocket_gateway = WebSocketGateway(
            redis=active_redis,
            token_codec=resolved_token_codec,
        )
        resolved_websocket_gateway._auth_env = resolved_settings.env

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if runtime_bootstrap is not None:
            await runtime_bootstrap(
                resolved_database,
                resolved_settings,
            )
        await resolved_websocket_gateway.start()
        outbox_scheduler = (
            None
            if outbox_publisher is None
            else WsOutboxScheduler(publisher=outbox_publisher)
        )
        if outbox_scheduler is not None:
            # Replays anything a previous process committed but could not
            # publish, before serving new mutations (issue #62).
            await outbox_scheduler.start()
        try:
            yield
        finally:
            # Sequential rather than nested: every shutdown step must run even
            # if an earlier one raises, and a pyramid of try/finally made that
            # hard to see and easy to break.
            await _shutdown_all(
                lambda: (
                    outbox_scheduler.stop()
                    if outbox_scheduler is not None
                    else _noop()
                ),
                resolved_websocket_gateway.stop,
                lambda: _close_optional(app.state.webhook_sender),
                lambda: _close_optional(app.state.notification_adapters),
                lambda: (
                    active_redis.aclose() if owns_redis else _noop()
                ),
                resolved_database.dispose,
            )

    docs_kwargs: dict[str, Any] = {}
    if resolved_settings.env == "prod":
        # Issue #29: do not expose interactive OpenAPI in production.
        docs_kwargs = {
            "docs_url": None,
            "redoc_url": None,
            "openapi_url": None,
        }
    app = FastAPI(
        title="动环监控平台",
        version="0.1.0",
        lifespan=lifespan,
        **docs_kwargs,
    )
    app.state.settings = resolved_settings
    app.state.api_trusted_proxy_networks = _proxy_networks(
        resolved_settings.api_trusted_proxies
    )
    app.state.database = resolved_database
    app.state.sync_dispatcher = resolved_dispatcher
    app.state.backfill_dispatcher = resolved_backfill_dispatcher
    app.state.auth_service = resolved_auth_service
    app.state.token_codec = resolved_token_codec
    app.state.asset_service = resolved_asset_service
    app.state.overview_service = resolved_overview_service
    app.state.bigscreen_service = resolved_bigscreen_service
    app.state.alarm_service = resolved_alarm_service
    app.state.alarm_stats_service = resolved_alarm_stats_service
    app.state.export_service = resolved_export_service
    app.state.system_service = resolved_system_service
    app.state.silence_service = resolved_silence_service
    app.state.webhook_service = resolved_webhook_service
    app.state.webhook_sender = None
    app.state.notification_service = resolved_notification_service
    app.state.notification_adapters = None
    app.state.notification_service_lock = asyncio.Lock()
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

    @app.exception_handler(OffsetTooDeepError)
    async def deep_pagination_rejected(
        _request: Request,
        exc: OffsetTooDeepError,
    ) -> JSONResponse:
        # A defence in depth behind the query bound: any service reached by
        # another path still refuses to scan its way to a deep page (#64).
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": str(exc)},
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

    @app.post("/api/v1/auth/logout")
    async def logout(
        request: Request,
        principal: AuthenticatedPrincipal = Depends(
            require_authenticated
        ),
    ) -> dict[str, bool]:
        access = getattr(request.state, "access_token", None)
        redis = app.state.redis
        if access is not None and redis is not None:
            try:
                await app.state.auth_service.revoke_token(
                    jti=access.jti,
                    expires_at=access.expires_at,
                    redis=redis,
                )
            except Exception as exc:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="authentication service unavailable",
                ) from exc
        return {"ok": True}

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

    @app.get("/api/v1/bigscreen")
    async def bigscreen(
        _principal: AuthenticatedPrincipal = Depends(
            require_authenticated
        ),
    ) -> dict[str, Any]:
        try:
            return await app.state.bigscreen_service.snapshot()
        except Exception:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="bigscreen query unavailable",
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
        page: int = Query(default=1, ge=1, le=MAX_PAGE),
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
        page: int = Query(default=1, ge=1, le=MAX_PAGE),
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
        page: int = Query(default=1, ge=1, le=MAX_PAGE),
        page_size: int = Query(default=20, ge=1, le=200),
        sort: Literal["level", "time"] = Query(default="time"),
        order: Literal["asc", "desc"] = Query(default="desc"),
        cursor: str | None = Query(default=None, max_length=512),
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
                cursor=cursor,
            )
        )

    @app.get("/api/v1/alarms/stats")
    async def alarm_statistics(
        begin: datetime = Query(alias="from"),
        end: datetime = Query(alias="to"),
        include_silenced: bool = Query(default=False),
        _principal: AuthenticatedPrincipal = Depends(require_authenticated),
    ) -> dict[str, Any]:
        return await _alarm_stats_response(
            app.state.alarm_stats_service.stats(
                begin=begin,
                end=end,
                include_silenced=include_silenced,
            )
        )

    @app.get("/api/v1/alarms/{guid}")
    async def alarm_detail(
        guid: str = Path(min_length=1, max_length=256),
        _principal: AuthenticatedPrincipal = Depends(require_authenticated),
    ) -> dict[str, Any]:
        return await _alarm_response(app.state.alarm_service.detail(guid))

    @app.post(
        "/api/v1/exports",
        status_code=status.HTTP_202_ACCEPTED,
    )
    async def create_export(
        payload: ExportJobRequest,
        request: Request,
        principal: AuthenticatedPrincipal = Depends(
            require_authenticated
        ),
    ) -> dict[str, Any]:
        return await _export_response(
            app.state.export_service.create(
                kind=payload.kind,
                params=payload.params,
                username=principal.username,
                client_ip=_client_ip(request),
            )
        )

    @app.get("/api/v1/exports")
    async def list_exports(
        principal: AuthenticatedPrincipal = Depends(
            require_authenticated
        ),
    ) -> list[dict[str, Any]]:
        return await _export_response(
            app.state.export_service.list_for_user(
                principal.username
            )
        )

    @app.get("/api/v1/exports/{id}/download")
    async def download_export(
        job_id: int = Path(alias="id", ge=1),
        principal: AuthenticatedPrincipal = Depends(
            require_authenticated
        ),
    ) -> StreamingResponse:
        download = await _export_response(
            app.state.export_service.prepare_download(
                job_id,
                principal.username,
            )
        )
        try:
            file_handle = download.path.open("rb")
        except OSError:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="export file not found",
            ) from None

        def chunks() -> Any:
            try:
                while block := file_handle.read(64 * 1_024):
                    yield block
            finally:
                file_handle.close()

        encoded = quote(download.filename, safe="")
        return StreamingResponse(
            chunks(),
            media_type=(
                "application/vnd.openxmlformats-officedocument."
                "spreadsheetml.sheet"
            ),
            headers={
                "Content-Disposition": (
                    f'attachment; filename="export-{job_id}.xlsx"; '
                    f"filename*=UTF-8''{encoded}"
                ),
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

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

    @app.get("/api/v1/notify/matrix")
    async def notification_matrix(
        _principal: AuthenticatedPrincipal = Depends(require_admin),
    ) -> list[dict[str, Any]]:
        service = await _notification_service(app)
        return await _notification_response(service.matrix())

    @app.put("/api/v1/notify/matrix")
    async def update_notification_matrix(
        payload: NotifyMatrixRequest,
        request: Request,
        principal: AuthenticatedPrincipal = Depends(require_admin),
    ) -> list[dict[str, Any]]:
        service = await _notification_service(app)
        return await _notification_response(
            service.update_matrix(
                [
                    row.model_dump()
                    for row in payload.root
                ],
                username=principal.username,
                client_ip=_client_ip(request),
            )
        )

    @app.get("/api/v1/notify/groups")
    async def notification_groups(
        _principal: AuthenticatedPrincipal = Depends(require_admin),
    ) -> list[dict[str, Any]]:
        service = await _notification_service(app)
        return await _notification_response(service.groups())

    @app.post(
        "/api/v1/notify/groups",
        status_code=status.HTTP_201_CREATED,
    )
    async def create_notification_group(
        payload: NotifyGroupRequest,
        request: Request,
        principal: AuthenticatedPrincipal = Depends(require_admin),
    ) -> dict[str, Any]:
        service = await _notification_service(app)
        return await _notification_response(
            service.create_group(
                name=payload.name,
                members=[
                    member.model_dump()
                    for member in payload.members
                ],
                username=principal.username,
                client_ip=_client_ip(request),
            )
        )

    @app.put("/api/v1/notify/groups/{group_id}")
    async def update_notification_group(
        payload: NotifyGroupRequest,
        request: Request,
        group_id: int = Path(ge=1),
        principal: AuthenticatedPrincipal = Depends(require_admin),
    ) -> dict[str, Any]:
        service = await _notification_service(app)
        return await _notification_response(
            service.update_group(
                group_id,
                name=payload.name,
                members=[
                    member.model_dump()
                    for member in payload.members
                ],
                username=principal.username,
                client_ip=_client_ip(request),
            )
        )

    @app.delete("/api/v1/notify/groups/{group_id}")
    async def delete_notification_group(
        request: Request,
        group_id: int = Path(ge=1),
        principal: AuthenticatedPrincipal = Depends(require_admin),
    ) -> dict[str, bool]:
        service = await _notification_service(app)
        return await _notification_response(
            service.delete_group(
                group_id,
                username=principal.username,
                client_ip=_client_ip(request),
            )
        )

    @app.get("/api/v1/notify/logs")
    async def notification_logs(
        channel: Literal["voice", "sms", "wecom", "email"] | None = Query(
            default=None
        ),
        status_filter: Literal[
            "pending",
            "retrying",
            "sent",
            "failed",
            "cancelled",
            "unknown",
        ]
        | None = Query(default=None, alias="status"),
        kind: Literal[
            "alarm",
            "remind",
            "recover",
            "storm_summary",
            "selfmon",
            "test",
        ]
        | None = Query(default=None),
        q: str = Query(default="", max_length=128),
        page: int = Query(default=1, ge=1, le=MAX_PAGE),
        page_size: int = Query(default=20, ge=1, le=200),
        _principal: AuthenticatedPrincipal = Depends(
            require_authenticated
        ),
    ) -> dict[str, Any]:
        service = await _notification_service(app)
        return await _notification_response(
            service.logs(
                channel=channel,
                status=status_filter,
                kind=kind,
                q=q,
                page=page,
                page_size=page_size,
            )
        )

    @app.get("/api/v1/notify/template-preview")
    async def notification_template_preview(
        level: int = Query(default=1, ge=1, le=5),
        _principal: AuthenticatedPrincipal = Depends(require_admin),
    ) -> dict[str, Any]:
        service = await _notification_service(app)
        return await _notification_response(
            service.template_preview(level=level)
        )

    @app.post("/api/v1/notify/test")
    async def test_notification_channel(
        payload: NotifyTestRequest,
        request: Request,
        principal: AuthenticatedPrincipal = Depends(require_admin),
    ) -> dict[str, Any]:
        # Issue #50: reload channel adapters so tests use latest secrets.
        await _reload_notification_adapters(app)
        service = await _notification_service(app)
        return await _notification_response(
            service.test(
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
        page: int = Query(default=1, ge=1, le=MAX_PAGE),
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

    @app.get("/api/v1/system/health")
    async def system_health(
        _principal: AuthenticatedPrincipal = Depends(
            require_authenticated
        ),
    ) -> dict[str, Any]:
        return await _system_response(
            app.state.system_service.health(),
            unavailable="system health unavailable",
        )

    @app.get("/api/v1/system/jobs")
    async def system_jobs(
        kind: Literal["sync", "backfill", "all"] = Query(
            default="all"
        ),
        _principal: AuthenticatedPrincipal = Depends(
            require_authenticated
        ),
    ) -> dict[str, Any]:
        return await _system_response(
            app.state.system_service.jobs(kind=kind),
            unavailable="system jobs unavailable",
        )

    @app.get("/api/v1/settings")
    async def system_settings(
        _principal: AuthenticatedPrincipal = Depends(require_admin),
    ) -> dict[str, Any]:
        return await _system_response(
            app.state.system_service.settings(),
            unavailable="system settings unavailable",
        )

    @app.put("/api/v1/settings")
    async def update_system_settings(
        payload: SystemSettingsPatch,
        request: Request,
        principal: AuthenticatedPrincipal = Depends(require_admin),
    ) -> dict[str, Any]:
        return await _system_response(
            app.state.system_service.update_settings(
                patch=payload.model_dump(
                    exclude_unset=True,
                    by_alias=True,
                ),
                username=principal.username,
                client_ip=_client_ip(request),
            ),
            invalid="invalid system settings",
            unavailable="system settings unavailable",
        )

    @app.get("/api/v1/audit")
    async def audit_logs(
        username: str | None = Query(default=None, max_length=256),
        action: str | None = Query(default=None, max_length=64),
        begin: datetime | None = Query(default=None),
        end: datetime | None = Query(default=None),
        page: int = Query(default=1, ge=1, le=MAX_PAGE),
        page_size: int = Query(default=20, ge=1, le=100),
        _principal: AuthenticatedPrincipal = Depends(require_admin),
    ) -> dict[str, Any]:
        return await _system_response(
            app.state.system_service.audit(
                username=username,
                action=action,
                begin=begin,
                end=end,
                page=page,
                page_size=page_size,
            ),
            invalid="invalid audit query",
            unavailable="audit query unavailable",
        )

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
    if client is None:
        return ""
    try:
        peer = ipaddress.ip_address(client.host)
    except ValueError:
        return ""
    trusted = getattr(
        request.app.state,
        "api_trusted_proxy_networks",
        (),
    )
    if not _address_is_trusted(peer, trusted):
        return str(peer)
    forwarded = request.headers.get("x-forwarded-for")
    if not forwarded:
        return str(peer)
    try:
        chain = [
            ipaddress.ip_address(item.strip())
            for item in forwarded.split(",")
            if item.strip()
        ]
    except ValueError:
        return str(peer)
    if not chain or len(chain) > 32:
        return str(peer)
    for address in reversed(chain):
        if not _address_is_trusted(address, trusted):
            return str(address)
    return str(peer)


def _proxy_networks(
    raw: str,
) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    if not raw:
        return ()
    return tuple(
        ipaddress.ip_network(item, strict=False)
        for item in raw.split(",")
    )


def _address_is_trusted(
    address: ipaddress.IPv4Address | ipaddress.IPv6Address,
    networks: tuple[
        ipaddress.IPv4Network | ipaddress.IPv6Network,
        ...,
    ],
) -> bool:
    return any(
        address.version == network.version and address in network
        for network in networks
    )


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


async def _alarm_stats_response(operation: Awaitable[Any]) -> Any:
    try:
        return await operation
    except InvalidAlarmStatsQueryError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="invalid alarm statistics query",
        ) from None
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="alarm statistics unavailable",
        ) from None


async def _export_response(operation: Awaitable[Any]) -> Any:
    try:
        return await operation
    except InvalidExportRequestError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="invalid export request",
        ) from None
    except ExportNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="export file not found",
        ) from None
    except ExportNotReadyError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="export file is not ready",
        ) from None
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="export service unavailable",
        ) from None


async def _system_response(
    operation: Awaitable[Any],
    *,
    unavailable: str,
    invalid: str = "invalid system request",
) -> Any:
    try:
        return await operation
    except InvalidSystemRequestError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=invalid,
        ) from None
    except SystemDataError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=unavailable,
        ) from None
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=unavailable,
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


async def _reload_notification_adapters(app: FastAPI) -> None:
    """Refresh real-mode adapters after settings change (issue #50)."""
    async with app.state.notification_service_lock:
        service = app.state.notification_service
        if service is None:
            return
        settings = app.state.settings
        previous = app.state.notification_adapters
        adapters = await NotificationAdapterFactory(
            mode=settings.notify_mode,
            redis=app.state.redis,
            database=app.state.database,
            cipher=(
                CredentialCipher(settings.secret_key)
                if settings.notify_mode == "real"
                else None
            ),
        ).load()
        executor = getattr(service, "_delivery_executor", None)
        if executor is not None and hasattr(executor, "replace_adapters"):
            executor.replace_adapters(adapters)
        app.state.notification_adapters = adapters
        if previous is not None and previous is not adapters:
            try:
                await previous.aclose()
            except Exception:
                pass


async def _notification_service(
    app: FastAPI,
) -> NotificationServiceProtocol:
    service = app.state.notification_service
    if service is not None:
        return service
    async with app.state.notification_service_lock:
        service = app.state.notification_service
        if service is not None:
            return service
        adapters: NotificationAdapters | None = None
        try:
            settings = app.state.settings
            adapters = await NotificationAdapterFactory(
                mode=settings.notify_mode,
                redis=app.state.redis,
                database=app.state.database,
                cipher=(
                    CredentialCipher(settings.secret_key)
                    if settings.notify_mode == "real"
                    else None
                ),
            ).load()
            pipeline = DatabaseNotificationPipeline(
                database=app.state.database,
                adapters=adapters,
                reporter=(
                    None
                    if app.state.redis is None
                    else PlatformChannelHealthReporter(
                        PlatformAlarmPublisher(redis=app.state.redis)
                    )
                ),
            )
            service = DatabaseNotificationConfigService(
                database=app.state.database,
                delivery_executor=pipeline,
            )
        except Exception:
            if adapters is not None:
                try:
                    await adapters.aclose()
                except Exception:
                    pass
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="notification service unavailable",
            ) from None
        app.state.notification_adapters = adapters
        app.state.notification_service = service
        return service


async def _notification_response(operation: Awaitable[Any]) -> Any:
    try:
        return await operation
    except NotificationConfigNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="notification group or member not found",
        ) from None
    except NotificationConfigConflictError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="notification configuration conflict",
        ) from None
    except InvalidNotificationConfigError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="invalid notification configuration",
        ) from None
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="notification operation unavailable",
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
