from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import (
    PostgresDsn,
    RedisDsn,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict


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
    redis_url: SecretStr
    secret_key: SecretStr
    jwt_secret: SecretStr
    jwt_expire_hours: int = 8
    mock_ad: bool = True
    mock_ad_users: SecretStr = SecretStr("")
    ad_url: str = "ldaps://dc01.xtc.com"
    ad_base_dn: str = ""
    ad_bind_user: str = ""
    ad_bind_password: SecretStr = SecretStr("")
    ad_group_admin: str = "GRP-DCM-Admin"
    ad_group_viewer: str = "GRP-DCM-Viewer"
    notify_mode: Literal["fake", "real"] = "fake"
    tz_display: str = "Asia/Shanghai"
    export_dir: Path = Path("/var/lib/dcm/exports")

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


@lru_cache
def get_settings() -> Settings:
    return Settings()
