from __future__ import annotations

import base64
import binascii
import ipaddress
from functools import lru_cache
from pathlib import Path
from typing import Literal

from cryptography.fernet import Fernet
from pydantic import (
    PostgresDsn,
    RedisDsn,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

# Public example / all-identical material must never boot in production.
_FORBIDDEN_SECRET_KEYS = frozenset(
    {
        # .env.example Fernet key (32 × 0x64)
        "ZGRkZGRkZGRkZGRkZGRkZGRkZGRkZGRkZGRkZGRkZGQ=",
    }
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
    )

    env: Literal["dev", "test", "prod"] = "dev"
    database_url: SecretStr
    database_url_file: Path | None = None
    redis_url: SecretStr
    redis_url_file: Path | None = None
    secret_key: SecretStr
    secret_key_file: Path | None = None
    jwt_secret: SecretStr
    jwt_secret_file: Path | None = None
    jwt_expire_hours: int = 8
    mock_ad: bool = True
    mock_ad_users: SecretStr = SecretStr("")
    ad_url: str = "ldaps://dc01.xtc.com"
    ad_base_dn: str = ""
    ad_bind_user: str = ""
    ad_bind_password: SecretStr = SecretStr("")
    ad_bind_password_file: Path | None = None
    ad_group_admin: str = "GRP-DCM-Admin"
    ad_group_viewer: str = "GRP-DCM-Viewer"
    notify_mode: Literal["fake", "real"] = "fake"
    tz_display: str = "Asia/Shanghai"
    export_dir: Path = Path("/var/lib/dcm/exports")
    api_trusted_proxies: str = ""

    @model_validator(mode="before")
    @classmethod
    def load_secret_files(cls, raw: object) -> object:
        if not isinstance(raw, dict):
            return raw
        values = dict(raw)
        for field in (
            "database_url",
            "redis_url",
            "secret_key",
            "jwt_secret",
            "ad_bind_password",
        ):
            path_value = values.get(f"{field}_file")
            direct_value = values.get(field)
            if path_value is None or path_value == "":
                continue
            if direct_value is not None and direct_value != "":
                raise ValueError(
                    f"{field.upper()} and {field.upper()}_FILE "
                    "cannot both be set"
                )
            try:
                path = Path(str(path_value))
                if not path.is_absolute() or not path.is_file():
                    raise ValueError
                if path.stat().st_size > 16_384:
                    raise ValueError
                content = path.read_text(encoding="utf-8").rstrip("\r\n")
            except (OSError, UnicodeError, ValueError) as exc:
                raise ValueError(
                    f"{field.upper()}_FILE is unavailable"
                ) from exc
            if (
                not content
                or "\r" in content
                or "\n" in content
                or "\x00" in content
            ):
                raise ValueError(
                    f"{field.upper()}_FILE is invalid"
                )
            values[field] = content
        return values

    @field_validator("jwt_expire_hours")
    @classmethod
    def validate_jwt_expiry(cls, value: int) -> int:
        if not 1 <= value <= 24:
            raise ValueError("JWT_EXPIRE_HOURS must be between 1 and 24")
        return value

    @field_validator("export_dir", mode="before")
    @classmethod
    def validate_export_dir(cls, value: object) -> Path:
        path = value if isinstance(value, Path) else Path(str(value))
        if not path.is_absolute() or path == Path("/"):
            raise ValueError(
                "EXPORT_DIR must be an absolute subdirectory"
            )
        return path

    @field_validator("api_trusted_proxies")
    @classmethod
    def validate_api_trusted_proxies(cls, value: str) -> str:
        if not isinstance(value, str):
            raise ValueError("API_TRUSTED_PROXIES must be a CSV string")
        entries = [
            item.strip()
            for item in value.split(",")
            if item.strip()
        ]
        if len(entries) > 16:
            raise ValueError("API_TRUSTED_PROXIES has too many entries")
        normalized: list[str] = []
        for item in entries:
            try:
                network = str(ipaddress.ip_network(item, strict=False))
            except ValueError as exc:
                raise ValueError(
                    "API_TRUSTED_PROXIES contains an invalid network"
                ) from exc
            if network in normalized:
                raise ValueError(
                    "API_TRUSTED_PROXIES contains duplicates"
                )
            normalized.append(network)
        return ",".join(normalized)

    @model_validator(mode="after")
    def validate_production_authentication(self) -> Settings:
        if self.env != "prod":
            return self
        jwt_secret = self.jwt_secret.get_secret_value()
        normalized_secret = jwt_secret.casefold()
        if self.mock_ad:
            raise ValueError("MOCK_AD must be disabled in production")
        if self.notify_mode != "real":
            raise ValueError("NOTIFY_MODE must be real in production")
        if self.jwt_expire_hours != 8:
            raise ValueError(
                "JWT_EXPIRE_HOURS must be 8 in production"
            )
        if (
            len(jwt_secret.encode("utf-8")) < 32
            or len(set(jwt_secret)) < 12
            or any(
                marker in normalized_secret
                for marker in (
                    "dev",
                    "test",
                    "change",
                    "default",
                    "example",
                    "placeholder",
                )
            )
        ):
            raise ValueError(
                "JWT_SECRET is not production-safe"
            )
        secret_key = self.secret_key.get_secret_value()
        if not _is_production_safe_secret_key(secret_key):
            raise ValueError(
                "SECRET_KEY is not production-safe"
            )
        # Issue #21: runtime role separation requires dcm_app DSN in prod.
        database_user = _asyncpg_username(
            self.database_url.get_secret_value()
        )
        if database_user != "dcm_app":
            raise ValueError(
                "DATABASE_URL must use dcm_app role in production"
            )
        return self

    @field_validator("database_url", mode="before")
    @classmethod
    def validate_database_url(cls, value: object) -> SecretStr:
        raw_value = value.get_secret_value() if isinstance(value, SecretStr) else value
        dsn = PostgresDsn(raw_value)
        if dsn.scheme != "postgresql+asyncpg":
            raise ValueError("DATABASE_URL must use postgresql+asyncpg")
        return SecretStr(str(dsn))

    @field_validator("redis_url", mode="before")
    @classmethod
    def validate_redis_url(cls, value: object) -> SecretStr:
        raw_value = value.get_secret_value() if isinstance(value, SecretStr) else value
        return SecretStr(str(RedisDsn(raw_value)))


def _asyncpg_username(dsn: str) -> str:
    try:
        parsed = PostgresDsn(dsn)
        hosts = parsed.hosts()
    except Exception:
        return ""
    if not hosts:
        return ""
    username = hosts[0].get("username")
    return username if isinstance(username, str) else ""


def _is_production_safe_secret_key(value: str) -> bool:
    if not value or value in _FORBIDDEN_SECRET_KEYS:
        return False
    try:
        Fernet(value.encode("ascii"))
        raw = base64.urlsafe_b64decode(value.encode("ascii"))
    except (UnicodeEncodeError, ValueError, binascii.Error):
        return False
    if len(raw) != 32:
        return False
    # Reject low-entropy material (e.g. all-identical bytes).
    if len(set(raw)) < 12:
        return False
    normalized = value.casefold()
    if any(
        marker in normalized
        for marker in (
            "dev",
            "test",
            "change",
            "default",
            "example",
            "placeholder",
        )
    ):
        return False
    return True


@lru_cache
def get_settings() -> Settings:
    return Settings()
