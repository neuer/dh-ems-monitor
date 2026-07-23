from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

from pydantic import SecretStr
from sqlalchemy import text

from app.collector.session import (
    EmsConfigurationError,
    EmsConnectionConfig,
)
from app.core.config import Settings
from app.core.credentials import CredentialCipher, CredentialError
from app.core.database import Database


DEV_EMS_DEFAULTS: dict[str, Any] = {
    "base_url": "http://mock-ems:9000",
    "username": "admin",
    "version": "20170714124155",
    "recv_host": "collector",
    "recv_port": 8800,
}


class EmsConfigError(EmsConfigurationError):
    """An incomplete or invalid app_settings.ems value."""


async def ensure_dev_ems_setting(
    database: Database,
    settings: Settings,
) -> None:
    if settings.env != "dev":
        return
    cipher = CredentialCipher(settings.secret_key)
    async with database.session() as session:
        result = await session.execute(
            text("SELECT value FROM app_settings WHERE key = 'ems'")
        )
        stored = result.scalar_one_or_none()
        if not isinstance(stored, dict):
            raise EmsConfigError("app_settings.ems is missing")
        updated = merge_dev_ems_setting(stored, cipher)
        if updated == stored:
            return
        await session.execute(
            text(
                "UPDATE app_settings "
                "SET value = CAST(:value AS jsonb), updated_at = now() "
                "WHERE key = 'ems'"
            ),
            {"value": json.dumps(updated, ensure_ascii=False)},
        )
        await session.commit()


class DatabaseEmsConfigProvider:
    def __init__(
        self,
        *,
        database: Database,
        settings: Settings,
    ) -> None:
        self._database = database
        self._settings = settings
        self._cipher = CredentialCipher(settings.secret_key)

    async def __call__(self) -> EmsConnectionConfig:
        await ensure_dev_ems_setting(self._database, self._settings)
        async with self._database.session() as session:
            result = await session.execute(
                text("SELECT value FROM app_settings WHERE key = 'ems'")
            )
            stored = result.scalar_one_or_none()
        if not isinstance(stored, dict):
            raise EmsConfigError("app_settings.ems is missing")
        return parse_ems_setting(stored, self._cipher)


def merge_dev_ems_setting(
    stored: dict[str, Any],
    cipher: CredentialCipher,
) -> dict[str, Any]:
    updated = deepcopy(stored)
    base_url = updated.get("base_url")
    if (
        not isinstance(base_url, str)
        or not base_url
        or "EMS_IP" in base_url
    ):
        updated["base_url"] = DEV_EMS_DEFAULTS["base_url"]
    for key in ("username", "version", "recv_host"):
        if not isinstance(updated.get(key), str) or not updated[key]:
            updated[key] = DEV_EMS_DEFAULTS[key]
    recv_port = updated.get("recv_port")
    if (
        isinstance(recv_port, bool)
        or not isinstance(recv_port, int)
        or not 1 <= recv_port <= 65_535
    ):
        updated["recv_port"] = DEV_EMS_DEFAULTS["recv_port"]
    if (
        not isinstance(updated.get("password_enc"), str)
        or not updated["password_enc"]
    ):
        updated["password_enc"] = cipher.encrypt(SecretStr("mockpass"))
    return updated


def parse_ems_setting(
    stored: dict[str, Any],
    cipher: CredentialCipher,
) -> EmsConnectionConfig:
    try:
        password_enc = stored["password_enc"]
        if not isinstance(password_enc, str) or not password_enc:
            raise EmsConfigError("EMS credential is not configured")
        return EmsConnectionConfig(
            base_url=_required_text(stored, "base_url"),
            username=_required_text(stored, "username"),
            password=cipher.decrypt(password_enc),
            version=_required_text(stored, "version"),
            recv_host=_required_text(stored, "recv_host"),
            recv_port=_required_port(stored),
        )
    except (CredentialError, KeyError, TypeError, ValueError) as exc:
        raise EmsConfigError("app_settings.ems is invalid") from exc


def _required_text(value: dict[str, Any], key: str) -> str:
    item = value[key]
    if not isinstance(item, str) or not item:
        raise EmsConfigError(f"app_settings.ems.{key} is missing")
    return item


def _required_port(value: dict[str, Any]) -> int:
    item = value["recv_port"]
    if (
        isinstance(item, bool)
        or not isinstance(item, int)
        or not 1 <= item <= 65_535
    ):
        raise EmsConfigError("app_settings.ems.recv_port is invalid")
    return item
