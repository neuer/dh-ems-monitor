"""Request models for the platform API (issue #71).

Validation lives here rather than beside the routes: these are the shape of
the contract, and mixing them into the handler file made both harder to read
and every schema change look like a routing change.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    RootModel,
    SecretStr,
    field_validator,
    model_validator,
)

from app.worker.notifications import NotificationInputError, Receiver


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
