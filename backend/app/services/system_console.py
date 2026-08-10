from __future__ import annotations

import asyncio
import copy
import ipaddress
import json
import math
import re
import shutil
import socket
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from email.utils import parseaddr
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import parse_qsl, urlsplit
from zoneinfo import ZoneInfo

from pydantic import SecretStr
from sqlalchemy import text

from app.collector.token_store import SESSION_KEY, decode_snapshot
from app.services.pagination import bounded_offset

from app.core.credentials import CredentialCipher, CredentialError


_DISPLAY_ZONE = ZoneInfo("Asia/Shanghai")
_QUEUE_PEAK_SCRIPT = """
local current = tonumber(redis.call('GET', KEYS[1]) or '0')
local candidate = tonumber(ARGV[1])
if candidate > current then
  redis.call('SET', KEYS[1], candidate, 'EX', ARGV[2])
  return candidate
end
if current > 0 and redis.call('TTL', KEYS[1]) < 0 then
  redis.call('EXPIRE', KEYS[1], ARGV[2])
end
return current
"""
_SETTING_KEYS = (
    "ems",
    "heartbeat",
    "debounce",
    "storm",
    "remind",
    "recover_notice",
    "freshness",
    "backfill",
    "reconcile",
    "voice",
    "webhook",
    "wecom",
    "smtp",
    "sms",
)
_SETTING_KEY_SET = frozenset(_SETTING_KEYS)
_HOSTNAME = re.compile(
    r"^(?=.{1,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}"
    r"[A-Za-z0-9])?)(?:\.(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}"
    r"[A-Za-z0-9])?))*$"
)
_TIME_OF_DAY = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
_SENSITIVE_KEY = re.compile(
    r"(?:password|secret|token|authorization|credential|"
    r"webhook_url|app_key)",
    re.IGNORECASE,
)
_MAX_AUDIT_JSON_BYTES = 65_536


class InvalidSystemRequestError(ValueError):
    """A system-console request violates the locked runtime contract."""


class SystemDataError(RuntimeError):
    """Stored or runtime system-console data is unsafe or malformed."""


class SystemRepository(Protocol):
    async def health_facts(
        self,
        *,
        day_start: datetime,
        now: datetime,
    ) -> dict[str, Any]: ...

    async def jobs(
        self,
        *,
        kind: str,
    ) -> dict[str, list[dict[str, Any]]]: ...

    async def load_settings(self) -> dict[str, dict[str, Any]]: ...

    async def update_settings(
        self,
        *,
        patch: dict[str, Any],
        username: str,
        client_ip: str,
        cipher: CredentialCipher,
    ) -> dict[str, dict[str, Any]]: ...

    async def audit(self, **kwargs: Any) -> dict[str, Any]: ...


class DatabaseSystemConsoleRepository:
    def __init__(self, database: Any) -> None:
        self._database = database

    async def health_facts(
        self,
        *,
        day_start: datetime,
        now: datetime,
    ) -> dict[str, Any]:
        minute_start = now - timedelta(seconds=60)
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    SELECT
                      (
                        SELECT count(*)::bigint
                        FROM point_values
                        WHERE time >= :day_start AND time < :now
                      ) AS rows_today,
                      (
                        SELECT count(*)::bigint
                        FROM alarm_msg_log
                        WHERE received_at >= :day_start
                          AND received_at < :now
                          AND msg_type = 0
                      ) AS today_occur,
                      (
                        SELECT count(*)::bigint
                        FROM alarm_msg_log
                        WHERE received_at >= :day_start
                          AND received_at < :now
                          AND msg_type = 1
                      ) AS today_recover,
                      (
                        SELECT count(*)::double precision / 60.0
                        FROM point_values
                        WHERE time >= :minute_start AND time < :now
                      ) AS rate_per_s,
                      EXISTS (
                        SELECT 1
                        FROM alarms
                        WHERE occurred
                          AND storm_merged
                          AND COALESCE(last_occur_at, event_time)
                              >= :minute_start
                      ) AS storm_active,
                      NOT EXISTS (
                        SELECT 1
                        FROM alarms
                        WHERE occurred
                          AND NOT recovered
                          AND NOT manual_closed
                          AND resource_kind = 'platform'
                          AND resource_id IN (
                            'platform:ems_session',
                            'platform:ems_ingress_configuration'
                          )
                      ) AS credentials_ok,
                      NOT EXISTS (
                        SELECT 1
                        FROM notification_channel_state
                        WHERE consecutive_failures >= 10
                           OR circuit_open_until > :now
                      ) AS channels_ok,
                      NOT EXISTS (
                        SELECT 1
                        FROM webhook_endpoints
                        WHERE deleted_at IS NULL
                          AND fail_count >= 20
                      ) AS webhooks_ok,
                      (
                        SELECT value
                        FROM app_settings
                        WHERE key = 'heartbeat'
                      ) AS heartbeat
                    """
                ),
                {
                    "day_start": day_start,
                    "minute_start": minute_start,
                    "now": now,
                },
            )
            row = result.mappings().one()
        return dict(row)

    async def jobs(
        self,
        *,
        kind: str,
    ) -> dict[str, list[dict[str, Any]]]:
        if kind not in {"sync", "backfill", "all"}:
            raise InvalidSystemRequestError("invalid job kind")
        sync_rows: list[dict[str, Any]] = []
        backfill_rows: list[dict[str, Any]] = []
        async with self._database.session() as session:
            if kind in {"sync", "all"}:
                result = await session.execute(
                    text(
                        """
                        SELECT id, trigger, started_at, ended_at,
                               status, stats, error
                        FROM sync_jobs
                        ORDER BY id DESC
                        LIMIT 100
                        """
                    )
                )
                sync_rows = [
                    dict(row) for row in result.mappings().all()
                ]
            if kind in {"backfill", "all"}:
                result = await session.execute(
                    text(
                        """
                        SELECT id, kind, window_start, window_end,
                               status, batches_total, batches_done,
                               trigger, error, created_at, ended_at
                        FROM backfill_jobs
                        ORDER BY id DESC
                        LIMIT 100
                        """
                    )
                )
                backfill_rows = [
                    dict(row) for row in result.mappings().all()
                ]
        return {"sync": sync_rows, "backfill": backfill_rows}

    async def load_settings(self) -> dict[str, dict[str, Any]]:
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    SELECT key, value
                    FROM app_settings
                    WHERE key = ANY(CAST(:keys AS text[]))
                    """
                ),
                {"keys": list(_SETTING_KEYS)},
            )
            return _settings_rows(result.mappings().all())

    async def update_settings(
        self,
        *,
        patch: dict[str, Any],
        username: str,
        client_ip: str,
        cipher: CredentialCipher,
    ) -> dict[str, dict[str, Any]]:
        normalized_username = _plain_text(
            username,
            "username",
            maximum=256,
        )
        normalized_client_ip = _plain_text(
            client_ip,
            "client_ip",
            maximum=256,
            allow_empty=True,
        )
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    SELECT key, value
                    FROM app_settings
                    WHERE key = ANY(CAST(:keys AS text[]))
                    FOR UPDATE
                    """
                ),
                {"keys": list(_SETTING_KEYS)},
            )
            current = _settings_rows(result.mappings().all())
            updated = merge_system_settings(current, patch, cipher)
            for key in patch:
                before = public_system_settings(current)[key]
                after = public_system_settings(updated)[key]
                secret_changed = _secret_changed(key, patch)
                audit_before = copy.deepcopy(before)
                audit_after = copy.deepcopy(after)
                if secret_changed is not None:
                    audit_before[f"{secret_changed}_changed"] = False
                    audit_after[f"{secret_changed}_changed"] = True
                await session.execute(
                    text(
                        """
                        UPDATE app_settings
                        SET value = CAST(:value AS jsonb),
                            updated_at = :updated_at,
                            updated_by = :updated_by
                        WHERE key = :key
                        """
                    ),
                    {
                        "key": key,
                        "value": _compact_json(updated[key]),
                        "updated_at": datetime.now(UTC),
                        "updated_by": normalized_username,
                    },
                )
                await session.execute(
                    text(
                        """
                        INSERT INTO audit_logs (
                          username, action, object_type, object_id,
                          before, after, client_ip
                        ) VALUES (
                          :username, 'config_change',
                          'app_settings', :object_id,
                          CAST(:before AS jsonb),
                          CAST(:after AS jsonb),
                          :client_ip
                        )
                        """
                    ),
                    {
                        "username": normalized_username,
                        "object_id": key,
                        "before": _compact_json(audit_before),
                        "after": _compact_json(audit_after),
                        "client_ip": normalized_client_ip,
                    },
                )
            await session.commit()
        return updated

    def _pool_status(self) -> dict[str, int]:
        """Never let a pool probe fail the health page it is reported on."""
        empty = {"size": 0, "checked_out": 0, "checked_in": 0, "limit": 0}
        if self._pool_status_reader is None:
            return empty
        try:
            status = self._pool_status_reader()
        except Exception:
            return empty
        return {
            key: value
            for key, value in status.items()
            if isinstance(value, int) and not isinstance(value, bool)
        }

    async def audit(
        self,
        *,
        username: str | None,
        action: str | None,
        begin: datetime,
        end: datetime,
        page: int,
        page_size: int,
    ) -> dict[str, Any]:
        where = [
            "created_at >= :begin",
            "created_at < :end",
        ]
        params: dict[str, Any] = {
            "begin": begin,
            "end": end,
            "limit": page_size,
            "offset": bounded_offset(page, page_size),
        }
        if username is not None:
            where.append("lower(username) = lower(:username)")
            params["username"] = username
        if action is not None:
            where.append("action = :action")
            params["action"] = action
        predicate = " AND ".join(where)
        async with self._database.session() as session:
            count_result = await session.execute(
                text(
                    f"SELECT count(*) FROM audit_logs WHERE {predicate}"
                ),
                params,
            )
            total = _nonnegative_int(
                count_result.scalar_one(),
                "audit total",
            )
            rows_result = await session.execute(
                text(
                    f"""
                    SELECT id, created_at, username, action,
                           object_type, object_id, before, after,
                           client_ip
                    FROM audit_logs
                    WHERE {predicate}
                    ORDER BY created_at DESC, id DESC
                    LIMIT :limit OFFSET :offset
                    """
                ),
                params,
            )
            rows = [
                dict(row) for row in rows_result.mappings().all()
            ]
        return {
            "page": page,
            "page_size": page_size,
            "total": total,
            "items": rows,
        }


class SystemConsoleService:
    def __init__(
        self,
        *,
        repository: SystemRepository,
        redis: Any,
        disk_path: Path,
        cipher: CredentialCipher | None = None,
        secret_key: SecretStr | None = None,
        disk_usage: Callable[[Path], Any] = shutil.disk_usage,
        pool_status: Callable[[], Mapping[str, int]] | None = None,
        wall_clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._repository = repository
        self._pool_status_reader = pool_status
        self._redis = redis
        self._cipher = cipher
        self._secret_key = secret_key
        if (cipher is None) == (secret_key is None):
            raise ValueError("exactly one credential source is required")
        self._disk_path = disk_path
        self._disk_usage = disk_usage
        self._wall_clock = wall_clock

    async def health(self) -> dict[str, Any]:
        now = _aware(self._wall_clock(), "health clock")
        local_now = now.astimezone(_DISPLAY_ZONE)
        day_start = local_now.replace(
            hour=0,
            minute=0,
            second=0,
            microsecond=0,
        ).astimezone(UTC)
        try:
            (
                facts,
                session_raw,
                data_push,
                alarm_push,
                reconcile,
                data_backlog,
                alarm_backlog,
                freshness_state,
                backup_at,
                stored_peak,
            ) = await asyncio.gather(
                self._repository.health_facts(
                    day_start=day_start,
                    now=now,
                ),
                self._redis.hgetall(SESSION_KEY),
                self._redis.hgetall("dcm:collector:data-push"),
                self._redis.hgetall("dcm:collector:alarm-push"),
                self._redis.hgetall(
                    "dcm:collector:reconcile-status"
                ),
                self._redis.xlen("dcm:ingress:data"),
                self._redis.xlen("dcm:ingress:alarm"),
                self._redis.get("dcm:collector:freshness-state"),
                self._redis.get("dcm:backup:last-success-at"),
                self._redis.get(
                    f"dcm:system:queue-peak:{local_now.date().isoformat()}"
                ),
            )
            disk = self._disk_usage(self._disk_path)
            # One hash read, so the health page cannot show a token from one
            # session next to a checkpoint from another (issue #61).
            session = decode_snapshot(session_raw)
            payload = _health_payload(
                facts=facts,
                now=now,
                session=session,
                db_pool=self._pool_status(),
                data_push=data_push,
                alarm_push=alarm_push,
                reconcile=reconcile,
                data_backlog=data_backlog,
                alarm_backlog=alarm_backlog,
                freshness_state=freshness_state,
                backup_at=backup_at,
                stored_peak=stored_peak,
                disk=disk,
            )
            await self._record_queue_peak(
                key=(
                    "dcm:system:queue-peak:"
                    f"{local_now.date().isoformat()}"
                ),
                backlog=payload["queue"]["backlog"],
                local_now=local_now,
                payload=payload,
            )
            return payload
        except SystemDataError:
            raise
        except Exception as exc:
            raise SystemDataError("system health is unavailable") from exc

    async def _record_queue_peak(
        self,
        *,
        key: str,
        backlog: int,
        local_now: datetime,
        payload: dict[str, Any],
    ) -> None:
        next_day = (local_now + timedelta(days=1)).replace(
            hour=0,
            minute=0,
            second=0,
            microsecond=0,
        )
        ttl = max(1, math.ceil((next_day - local_now).total_seconds()))
        try:
            observed = await self._redis.eval(
                _QUEUE_PEAK_SCRIPT,
                1,
                key,
                backlog,
                ttl,
            )
            payload["queue"]["peak_today"] = max(
                payload["queue"]["peak_today"],
                _nonnegative_int(observed, "queue peak"),
            )
        except Exception:
            return

    async def jobs(self, *, kind: str) -> dict[str, list[dict[str, Any]]]:
        if kind not in {"sync", "backfill", "all"}:
            raise InvalidSystemRequestError("invalid job kind")
        try:
            payload = await self._repository.jobs(kind=kind)
            return _jobs_payload(payload)
        except (InvalidSystemRequestError, SystemDataError):
            raise
        except Exception as exc:
            raise SystemDataError("system jobs are unavailable") from exc

    async def settings(self) -> dict[str, dict[str, Any]]:
        try:
            return public_system_settings(
                await self._repository.load_settings()
            )
        except (InvalidSystemRequestError, SystemDataError):
            raise
        except Exception as exc:
            raise SystemDataError("system settings are unavailable") from exc

    async def update_settings(
        self,
        *,
        patch: dict[str, Any],
        username: str,
        client_ip: str,
    ) -> dict[str, dict[str, Any]]:
        if not patch:
            raise InvalidSystemRequestError("settings patch is empty")
        try:
            stored = await self._repository.update_settings(
                patch=patch,
                username=username,
                client_ip=client_ip,
                cipher=self._credential_cipher(),
            )
            return public_system_settings(stored)
        except InvalidSystemRequestError:
            raise
        except (CredentialError, SystemDataError) as exc:
            raise SystemDataError("system settings are unavailable") from exc
        except Exception as exc:
            raise SystemDataError("system settings are unavailable") from exc

    def _credential_cipher(self) -> CredentialCipher:
        if self._cipher is not None:
            return self._cipher
        secret_key = self._secret_key
        if secret_key is None:
            raise SystemDataError("credential source is unavailable")
        try:
            return CredentialCipher(secret_key)
        except CredentialError as exc:
            raise SystemDataError("credential source is unavailable") from exc

    def _pool_status(self) -> dict[str, int]:
        """Never let a pool probe fail the health page it is reported on."""
        empty = {"size": 0, "checked_out": 0, "checked_in": 0, "limit": 0}
        if self._pool_status_reader is None:
            return empty
        try:
            status = self._pool_status_reader()
        except Exception:
            return empty
        return {
            key: value
            for key, value in status.items()
            if isinstance(value, int) and not isinstance(value, bool)
        }

    async def audit(
        self,
        *,
        username: str | None,
        action: str | None,
        begin: datetime | None,
        end: datetime | None,
        page: int,
        page_size: int,
    ) -> dict[str, Any]:
        try:
            now = _aware(self._wall_clock(), "audit clock")
            normalized_end = now if end is None else _aware(end, "audit end")
            normalized_begin = (
                normalized_end - timedelta(days=30)
                if begin is None
                else _aware(begin, "audit begin")
            )
        except SystemDataError as exc:
            raise InvalidSystemRequestError("invalid audit window") from exc
        if (
            normalized_end <= normalized_begin
            or normalized_end - normalized_begin > timedelta(days=365)
        ):
            raise InvalidSystemRequestError("invalid audit window")
        normalized_username = _optional_filter(
            username,
            "audit username",
            maximum=256,
        )
        normalized_action = _optional_filter(
            action,
            "audit action",
            maximum=64,
        )
        if not 1 <= page <= 1_000_000 or not 1 <= page_size <= 100:
            raise InvalidSystemRequestError("invalid audit pagination")
        try:
            payload = await self._repository.audit(
                username=normalized_username,
                action=normalized_action,
                begin=normalized_begin,
                end=normalized_end,
                page=page,
                page_size=page_size,
            )
            return _audit_payload(payload)
        except (InvalidSystemRequestError, SystemDataError):
            raise
        except Exception as exc:
            raise SystemDataError("audit query is unavailable") from exc


def merge_system_settings(
    stored: Mapping[str, Any],
    patch: Mapping[str, Any],
    cipher: CredentialCipher,
) -> dict[str, dict[str, Any]]:
    current = _validated_settings(stored)
    if not isinstance(patch, Mapping) or not patch:
        raise InvalidSystemRequestError("settings patch is empty")
    unknown = set(patch) - _SETTING_KEY_SET
    if unknown:
        raise InvalidSystemRequestError("unknown system setting")
    merged = copy.deepcopy(current)
    for key, raw_patch in patch.items():
        if not isinstance(raw_patch, Mapping) or not raw_patch:
            raise InvalidSystemRequestError("invalid settings patch")
        allowed = _allowed_setting_fields(key)
        if set(raw_patch) - allowed:
            raise InvalidSystemRequestError("unknown system setting field")
        selected = copy.deepcopy(dict(raw_patch))
        secret_spec = {
            "ems": ("password", "password_enc", "EMS password", 1_024),
            "wecom": (
                "webhook_url",
                "webhook_url",
                "WeCom webhook",
                2_048,
            ),
            "smtp": ("password", "password_enc", "SMTP password", 4_096),
            "sms": (
                "app_secret",
                "app_secret_enc",
                "SMS app secret",
                4_096,
            ),
        }.get(key)
        if secret_spec is not None and secret_spec[0] in selected:
            public_name, stored_name, label, maximum = secret_spec
            secret = _secret_value(
                selected.pop(public_name),
                label,
                maximum=maximum,
            )
            if key == "wecom":
                _validate_wecom_webhook(secret.get_secret_value())
            try:
                selected[stored_name] = cipher.encrypt(secret)
            except CredentialError as exc:
                raise SystemDataError("credential encryption failed") from exc
        merged[key].update(selected)
    try:
        return _validated_settings(merged)
    except SystemDataError as exc:
        raise InvalidSystemRequestError("invalid system settings") from exc


def public_system_settings(
    stored: Mapping[str, Any],
) -> dict[str, dict[str, Any]]:
    settings = _validated_settings(stored)
    public = copy.deepcopy(settings)
    ems = public["ems"]
    configured = bool(ems.pop("password_enc"))
    ems["password_configured"] = configured
    wecom = public["wecom"]
    wecom["webhook_configured"] = bool(wecom.pop("webhook_url"))
    smtp = public["smtp"]
    smtp["password_configured"] = bool(smtp.pop("password_enc"))
    sms = public["sms"]
    sms["app_secret_configured"] = bool(sms.pop("app_secret_enc"))
    return public


def _validated_settings(
    raw: Mapping[str, Any],
) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, Mapping) or set(raw) != _SETTING_KEY_SET:
        raise SystemDataError("system settings are incomplete")
    try:
        ems_raw = _mapping(raw["ems"], "ems")
        password_enc = _plain_text(
            ems_raw.get("password_enc"),
            "ems.password_enc",
            maximum=4_096,
            allow_empty=True,
        )
        ems = {
            "base_url": _base_url(ems_raw.get("base_url")),
            "username": _plain_text(
                ems_raw.get("username"),
                "ems.username",
                maximum=128,
                allow_empty=True,
            ),
            "password_enc": password_enc,
            "version": _plain_text(
                ems_raw.get("version"),
                "ems.version",
                maximum=128,
            ),
            "recv_host": _host(
                ems_raw.get("recv_host"),
                "ems.recv_host",
            ),
            "recv_port": _integer(
                ems_raw.get("recv_port"),
                "ems.recv_port",
                1,
                65_535,
            ),
            "allowed_sources": _networks(
                ems_raw.get("allowed_sources"),
                "ems.allowed_sources",
                min_prefixlen=9,
            ),
            "trusted_proxies": _networks(
                ems_raw.get("trusted_proxies"),
                "ems.trusted_proxies",
                min_prefixlen=9,
            ),
        }
        _exact_keys(
            ems_raw,
            {
                "base_url",
                "username",
                "password_enc",
                "version",
                "recv_host",
                "recv_port",
                "allowed_sources",
                "trusted_proxies",
            },
            "ems",
        )

        heartbeat_raw = _mapping(raw["heartbeat"], "heartbeat")
        _exact_keys(
            heartbeat_raw,
            {"interval_s", "fail_threshold"},
            "heartbeat",
        )
        heartbeat = {
            "interval_s": _locked_integer(
                heartbeat_raw.get("interval_s"),
                "heartbeat.interval_s",
                15,
            ),
            "fail_threshold": _locked_integer(
                heartbeat_raw.get("fail_threshold"),
                "heartbeat.fail_threshold",
                2,
            ),
        }

        debounce_raw = _mapping(raw["debounce"], "debounce")
        _exact_keys(debounce_raw, {"window_min"}, "debounce")
        debounce = {
            "window_min": _finite_number(
                debounce_raw.get("window_min"),
                "debounce.window_min",
                0.01,
                1_440,
            )
        }

        storm_raw = _mapping(raw["storm"], "storm")
        _exact_keys(
            storm_raw,
            {
                "global_per_min",
                "device_per_min",
                "summary_interval_min",
            },
            "storm",
        )
        storm = {
            "global_per_min": _integer(
                storm_raw.get("global_per_min"),
                "storm.global_per_min",
                1,
                100_000,
            ),
            "device_per_min": _integer(
                storm_raw.get("device_per_min"),
                "storm.device_per_min",
                1,
                100_000,
            ),
            "summary_interval_min": _finite_number(
                storm_raw.get("summary_interval_min"),
                "storm.summary_interval_min",
                0.01,
                1_440,
            ),
        }
        if storm["device_per_min"] > storm["global_per_min"]:
            raise SystemDataError("storm thresholds are invalid")

        remind_raw = _mapping(raw["remind"], "remind")
        _exact_keys(remind_raw, {"levels", "interval_min"}, "remind")
        remind_levels = _levels(remind_raw.get("levels"), "remind.levels")
        if remind_levels != [1, 2]:
            raise SystemDataError("remind levels are locked")
        remind = {
            "levels": remind_levels,
            "interval_min": _finite_number(
                remind_raw.get("interval_min"),
                "remind.interval_min",
                0.01,
                1_440,
            ),
        }

        recover_raw = _mapping(
            raw["recover_notice"],
            "recover_notice",
        )
        _exact_keys(
            recover_raw,
            {"enabled", "levels", "channels"},
            "recover_notice",
        )
        recover_levels = _levels(
            recover_raw.get("levels"),
            "recover_notice.levels",
        )
        channels = recover_raw.get("channels")
        if recover_levels != [1, 2, 3] or channels != ["wecom"]:
            raise SystemDataError("recover notice routing is locked")
        recover = {
            "enabled": _boolean(
                recover_raw.get("enabled"),
                "recover_notice.enabled",
            ),
            "levels": recover_levels,
            "channels": ["wecom"],
        }

        freshness_raw = _mapping(raw["freshness"], "freshness")
        _exact_keys(
            freshness_raw,
            {"data_stall_alarm_s"},
            "freshness",
        )
        freshness = {
            "data_stall_alarm_s": _integer(
                freshness_raw.get("data_stall_alarm_s"),
                "freshness.data_stall_alarm_s",
                60,
                3_600,
            )
        }

        backfill_raw = _mapping(raw["backfill"], "backfill")
        _exact_keys(
            backfill_raw,
            {
                "batch_points",
                "batch_gap_s",
                "init_data_days",
                "init_alarm_days",
            },
            "backfill",
        )
        backfill = {
            "batch_points": _locked_integer(
                backfill_raw.get("batch_points"),
                "backfill.batch_points",
                100,
            ),
            "batch_gap_s": _finite_number(
                backfill_raw.get("batch_gap_s"),
                "backfill.batch_gap_s",
                2,
                60,
            ),
            "init_data_days": _integer(
                backfill_raw.get("init_data_days"),
                "backfill.init_data_days",
                0,
                7,
            ),
            "init_alarm_days": _integer(
                backfill_raw.get("init_alarm_days"),
                "backfill.init_alarm_days",
                1,
                30,
            ),
        }

        reconcile_raw = _mapping(raw["reconcile"], "reconcile")
        _exact_keys(reconcile_raw, {"daily_at"}, "reconcile")
        daily_at = _plain_text(
            reconcile_raw.get("daily_at"),
            "reconcile.daily_at",
            maximum=5,
        )
        if _TIME_OF_DAY.fullmatch(daily_at) is None:
            raise SystemDataError("reconcile time is invalid")
        reconcile = {"daily_at": daily_at}

        voice_raw = _mapping(raw["voice"], "voice")
        _exact_keys(voice_raw, {"provider", "fallback"}, "voice")
        if voice_raw != {"provider": "none", "fallback": "sms"}:
            raise SystemDataError("voice fallback is locked")
        voice = {"provider": "none", "fallback": "sms"}

        webhook_raw = _mapping(raw["webhook"], "webhook")
        _exact_keys(
            webhook_raw,
            {"allowed_cidrs", "allowed_ports"},
            "webhook",
        )
        ports_raw = webhook_raw.get("allowed_ports")
        if not isinstance(ports_raw, list) or not 1 <= len(ports_raw) <= 64:
            raise SystemDataError("webhook ports are invalid")
        ports = sorted(
            {
                _integer(port, "webhook port", 1, 65_535)
                for port in ports_raw
            }
        )
        if len(ports) != len(ports_raw):
            raise SystemDataError("webhook ports must be unique")
        webhook = {
            "allowed_cidrs": _networks(
                webhook_raw.get("allowed_cidrs"),
                "webhook.allowed_cidrs",
            ),
            "allowed_ports": ports,
        }

        wecom_raw = _mapping(raw["wecom"], "wecom")
        _exact_keys(wecom_raw, {"mode", "webhook_url"}, "wecom")
        if wecom_raw.get("mode") != "group_robot":
            raise SystemDataError("wecom mode is unsupported")
        wecom = {
            "mode": "group_robot",
            "webhook_url": _plain_text(
                wecom_raw.get("webhook_url"),
                "wecom.webhook_url",
                maximum=4_096,
                allow_empty=True,
            ),
        }

        smtp_raw = _mapping(raw["smtp"], "smtp")
        _exact_keys(
            smtp_raw,
            {"host", "port", "user", "password_enc", "from"},
            "smtp",
        )
        smtp = {
            "host": _host(smtp_raw.get("host"), "smtp.host"),
            "port": _integer(
                smtp_raw.get("port"),
                "smtp.port",
                1,
                65_535,
            ),
            "user": _plain_text(
                smtp_raw.get("user"),
                "smtp.user",
                maximum=256,
                allow_empty=True,
            ),
            "password_enc": _plain_text(
                smtp_raw.get("password_enc"),
                "smtp.password_enc",
                maximum=8_192,
                allow_empty=True,
            ),
            "from": _email_address(
                smtp_raw.get("from"),
                "smtp.from",
                allow_empty=True,
            ),
        }

        sms_raw = _mapping(raw["sms"], "sms")
        _exact_keys(
            sms_raw,
            {"base_url", "app_key", "app_secret_enc"},
            "sms",
        )
        sms = {
            "base_url": _http_url(
                sms_raw.get("base_url"),
                "sms.base_url",
                allow_empty=True,
            ),
            "app_key": _plain_text(
                sms_raw.get("app_key"),
                "sms.app_key",
                maximum=256,
                allow_empty=True,
            ),
            "app_secret_enc": _plain_text(
                sms_raw.get("app_secret_enc"),
                "sms.app_secret_enc",
                maximum=8_192,
                allow_empty=True,
            ),
        }
    except InvalidSystemRequestError:
        raise
    except SystemDataError:
        raise
    except Exception as exc:
        raise SystemDataError("system settings are invalid") from exc
    return {
        "ems": ems,
        "heartbeat": heartbeat,
        "debounce": debounce,
        "storm": storm,
        "remind": remind,
        "recover_notice": recover,
        "freshness": freshness,
        "backfill": backfill,
        "reconcile": reconcile,
        "voice": voice,
        "webhook": webhook,
        "wecom": wecom,
        "smtp": smtp,
        "sms": sms,
    }


def _allowed_setting_fields(key: str) -> frozenset[str]:
    fields = {
        "ems": frozenset(
            {
                "base_url",
                "username",
                "password",
                "version",
                "recv_host",
                "recv_port",
                "allowed_sources",
                "trusted_proxies",
            }
        ),
        "heartbeat": frozenset({"interval_s", "fail_threshold"}),
        "debounce": frozenset({"window_min"}),
        "storm": frozenset(
            {
                "global_per_min",
                "device_per_min",
                "summary_interval_min",
            }
        ),
        "remind": frozenset({"levels", "interval_min"}),
        "recover_notice": frozenset(
            {"enabled", "levels", "channels"}
        ),
        "freshness": frozenset({"data_stall_alarm_s"}),
        "backfill": frozenset(
            {
                "batch_points",
                "batch_gap_s",
                "init_data_days",
                "init_alarm_days",
            }
        ),
        "reconcile": frozenset({"daily_at"}),
        "voice": frozenset({"provider", "fallback"}),
        "webhook": frozenset({"allowed_cidrs", "allowed_ports"}),
        "wecom": frozenset({"mode", "webhook_url"}),
        "smtp": frozenset({"host", "port", "user", "password", "from"}),
        "sms": frozenset({"base_url", "app_key", "app_secret"}),
    }
    return fields[key]


def _secret_changed(
    key: str,
    patch: Mapping[str, Any],
) -> str | None:
    value = patch.get(key)
    if not isinstance(value, Mapping):
        return None
    fields = {
        "ems": "password",
        "wecom": "webhook_url",
        "smtp": "password",
        "sms": "app_secret",
    }
    field = fields.get(key)
    return field if field is not None and field in value else None


def _secret_value(
    raw: Any,
    field: str,
    *,
    maximum: int,
) -> SecretStr:
    if isinstance(raw, SecretStr):
        secret = raw
    elif isinstance(raw, str):
        secret = SecretStr(raw)
    else:
        raise InvalidSystemRequestError(f"invalid {field}")
    plaintext = secret.get_secret_value()
    if (
        not 1 <= len(plaintext) <= maximum
        or plaintext != plaintext.strip()
        or any(ord(character) < 32 for character in plaintext)
    ):
        raise InvalidSystemRequestError(f"invalid {field}")
    return secret


def _health_payload(**values: Any) -> dict[str, Any]:
    facts = values["facts"]
    if not isinstance(facts, Mapping):
        raise SystemDataError("health facts are invalid")
    now = values["now"]
    session = values["session"]
    connected = session.connected_since
    healthy = session.last_healthy_at
    streak = session.heartbeat_streak
    online = (
        session.online
        and connected is not None
        and healthy is not None
        and -5 <= (now - healthy).total_seconds() <= 60
    )
    if not online:
        streak = 0
    data_push = _string_mapping(values["data_push"], "data push")
    alarm_push = _string_mapping(values["alarm_push"], "alarm push")
    reconcile_raw = _string_mapping(
        values["reconcile"],
        "reconcile",
    )
    data_last = _optional_datetime(data_push.get("last_at"), "data last")
    alarm_last = _optional_datetime(
        alarm_push.get("last_at"),
        "alarm last",
    )
    period = _optional_nonnegative_int(
        data_push.get("period"),
        "data period",
    )
    pages = _optional_nonnegative_int(
        data_push.get("pages"),
        "data pages",
    )
    latency_ms = None
    if data_last is not None and period is not None:
        source = datetime.fromtimestamp(period, tz=UTC)
        latency_ms = max(
            0,
            round((data_last - source).total_seconds() * 1_000),
        )
    freshness = values["freshness_state"]
    if freshness is not None and freshness not in {
        "healthy",
        "stale",
        b"healthy",
        b"stale",
    }:
        raise SystemDataError("freshness state is invalid")
    stalled = (
        data_last is None
        or (now - data_last).total_seconds() > 60
        or freshness in {"stale", b"stale"}
    )
    data_backlog = _nonnegative_int(
        values["data_backlog"],
        "data backlog",
    )
    alarm_backlog = _nonnegative_int(
        values["alarm_backlog"],
        "alarm backlog",
    )
    backlog = data_backlog + alarm_backlog
    stored_peak = _optional_nonnegative_int(
        values["stored_peak"],
        "queue peak",
    )
    peak = max(backlog, stored_peak or 0)
    reconcile = _reconcile_payload(reconcile_raw)
    backup_at = _optional_datetime(values["backup_at"], "backup time")
    disk = values["disk"]
    total = _positive_int(getattr(disk, "total", None), "disk total")
    used = _nonnegative_int(getattr(disk, "used", None), "disk used")
    if used > total:
        raise SystemDataError("disk usage is invalid")
    return {
        "ems_session": {
            "online": online,
            "connected_since": _iso(connected if online else None),
            "last_heartbeat_at": _iso(healthy),
            "heartbeat_streak": streak or 0,
            "token_refreshed_at": _iso(connected if online else None),
        },
        "data_push": {
            "last_at": _iso(data_last),
            "period": period,
            "pages": pages,
            "latency_ms": latency_ms,
            "rows_today": _nonnegative_int(
                facts.get("rows_today"),
                "rows today",
            ),
            "stalled": stalled,
        },
        "alarm_push": {
            "last_at": _iso(alarm_last),
            "today_occur": _nonnegative_int(
                facts.get("today_occur"),
                "today occur",
            ),
            "today_recover": _nonnegative_int(
                facts.get("today_recover"),
                "today recover",
            ),
        },
        "reconcile": reconcile,
        "queue": {
            "backlog": backlog,
            "peak_today": peak,
            "rate_per_s": _finite_number(
                facts.get("rate_per_s"),
                "queue rate",
                0,
                1_000_000,
                data_error=True,
            ),
        },
        "storm_active": _stored_bool(
            facts.get("storm_active"),
            "storm active",
        ),
        "selfmon": {
            "credentials_ok": _stored_bool(
                facts.get("credentials_ok"),
                "credentials health",
            ),
            "channels_ok": _stored_bool(
                facts.get("channels_ok"),
                "channel health",
            ),
            "webhooks_ok": _stored_bool(
                facts.get("webhooks_ok"),
                "webhook health",
            ),
            "disk_used_pct": round(used / total * 100, 1),
            "last_backup_at": _iso(backup_at),
            # Pool exhaustion shows up here rather than only as timeouts
            # further down the call stack (issue #63).
            "db_pool": values["db_pool"],
        },
    }


def _reconcile_payload(raw: Mapping[str, str]) -> dict[str, Any]:
    if not raw:
        return {
            "status": "never",
            "last_at": None,
            "fixed": 0,
            "trigger": None,
        }
    status = raw.get("status")
    trigger = raw.get("trigger")
    if status not in {"running", "success", "failed"}:
        raise SystemDataError("reconcile status is invalid")
    if trigger not in {"schedule", "backfill", "manual", "reconnect"}:
        raise SystemDataError("reconcile trigger is invalid")
    return {
        "status": status,
        "last_at": _iso(
            _optional_datetime(raw.get("last_at"), "reconcile time")
        ),
        "fixed": _nonnegative_int(
            raw.get("fixed"),
            "reconcile fixed",
        ),
        "trigger": trigger,
    }


def _jobs_payload(raw: Any) -> dict[str, list[dict[str, Any]]]:
    if not isinstance(raw, Mapping) or set(raw) != {"sync", "backfill"}:
        raise SystemDataError("system jobs payload is invalid")
    sync = raw["sync"]
    backfill = raw["backfill"]
    if not isinstance(sync, list) or not isinstance(backfill, list):
        raise SystemDataError("system jobs payload is invalid")
    if len(sync) > 100 or len(backfill) > 100:
        raise SystemDataError("system jobs payload is unbounded")
    return {
        "sync": [_sync_job(dict(row)) for row in sync],
        "backfill": [_backfill_job(dict(row)) for row in backfill],
    }


def _sync_job(row: Mapping[str, Any]) -> dict[str, Any]:
    _exact_keys(
        row,
        {
            "id",
            "trigger",
            "started_at",
            "ended_at",
            "status",
            "stats",
            "error",
        },
        "sync job",
        data_error=True,
    )
    trigger = row["trigger"]
    status = row["status"]
    if trigger not in {"startup", "schedule", "manual"}:
        raise SystemDataError("sync job trigger is invalid")
    if status not in {"running", "success", "failed"}:
        raise SystemDataError("sync job status is invalid")
    started = _aware(row["started_at"], "sync started")
    ended = _optional_stored_datetime(row["ended_at"], "sync ended")
    if ended is not None and ended < started:
        raise SystemDataError("sync job time is invalid")
    stats = row["stats"]
    if stats is not None and not isinstance(stats, Mapping):
        raise SystemDataError("sync job stats are invalid")
    return {
        "id": _positive_int(row["id"], "sync job id"),
        "trigger": trigger,
        "started_at": started.isoformat(),
        "ended_at": _iso(ended),
        "status": status,
        "stats": (
            None
            if stats is None
            else _bounded_json_object(stats, "sync stats")
        ),
        "error": _safe_error(row["error"]),
    }


def _backfill_job(row: Mapping[str, Any]) -> dict[str, Any]:
    _exact_keys(
        row,
        {
            "id",
            "kind",
            "window_start",
            "window_end",
            "status",
            "batches_total",
            "batches_done",
            "trigger",
            "error",
            "created_at",
            "ended_at",
        },
        "backfill job",
        data_error=True,
    )
    kind = row["kind"]
    status = row["status"]
    trigger = row["trigger"]
    if kind not in {"data", "alarm", "init_data", "init_alarm"}:
        raise SystemDataError("backfill job kind is invalid")
    if status not in {"queued", "running", "success", "failed"}:
        raise SystemDataError("backfill job status is invalid")
    if trigger not in {"reconnect", "manual", "deploy"}:
        raise SystemDataError("backfill job trigger is invalid")
    window_start = _aware(row["window_start"], "backfill start")
    window_end = _aware(row["window_end"], "backfill end")
    created_at = _aware(row["created_at"], "backfill created")
    ended_at = _optional_stored_datetime(
        row["ended_at"],
        "backfill ended",
    )
    if window_end <= window_start or (
        ended_at is not None and ended_at < created_at
    ):
        raise SystemDataError("backfill job time is invalid")
    total = _optional_nonnegative_int(
        row["batches_total"],
        "batches total",
    )
    done = _nonnegative_int(row["batches_done"], "batches done")
    if total is not None and done > total:
        raise SystemDataError("backfill progress is invalid")
    return {
        "id": _positive_int(row["id"], "backfill job id"),
        "kind": kind,
        "window_start": window_start.isoformat(),
        "window_end": window_end.isoformat(),
        "status": status,
        "batches_total": total,
        "batches_done": done,
        "trigger": trigger,
        "error": _safe_error(row["error"]),
        "created_at": created_at.isoformat(),
        "ended_at": _iso(ended_at),
    }


def _audit_payload(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping) or set(raw) != {
        "page",
        "page_size",
        "total",
        "items",
    }:
        raise SystemDataError("audit payload is invalid")
    items = raw["items"]
    if not isinstance(items, list) or len(items) > 100:
        raise SystemDataError("audit payload is unbounded")
    return {
        "page": _positive_int(raw["page"], "audit page"),
        "page_size": _positive_int(
            raw["page_size"],
            "audit page size",
        ),
        "total": _nonnegative_int(raw["total"], "audit total"),
        "items": [_audit_row(item) for item in items],
    }


def _audit_row(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise SystemDataError("audit row is invalid")
    _exact_keys(
        raw,
        {
            "id",
            "created_at",
            "username",
            "action",
            "object_type",
            "object_id",
            "before",
            "after",
            "client_ip",
        },
        "audit row",
        data_error=True,
    )
    object_type = _optional_stored_text(
        raw["object_type"],
        "audit object type",
        128,
    )
    redact_url = object_type == "webhook_endpoint"
    return {
        "id": _positive_int(raw["id"], "audit id"),
        "created_at": _aware(
            raw["created_at"],
            "audit created",
        ).isoformat(),
        "username": _stored_text(raw["username"], "audit username", 256),
        "action": _stored_text(raw["action"], "audit action", 64),
        "object_type": object_type,
        "object_id": _optional_stored_text(
            raw["object_id"],
            "audit object id",
            512,
        ),
        "before": _safe_audit_json(
            raw["before"],
            redact_url=redact_url,
        ),
        "after": _safe_audit_json(
            raw["after"],
            redact_url=redact_url,
        ),
        "client_ip": _optional_stored_text(
            raw["client_ip"],
            "audit client ip",
            256,
        ),
    }


def _safe_audit_json(
    raw: Any,
    *,
    redact_url: bool = False,
) -> dict[str, Any] | None:
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise SystemDataError("audit JSON is invalid")
    if len(_compact_json(raw).encode("utf-8")) > _MAX_AUDIT_JSON_BYTES:
        raise SystemDataError("audit JSON is too large")

    def sanitize(value: Any, *, depth: int, key: str | None = None) -> Any:
        if depth > 8:
            raise SystemDataError("audit JSON is too deep")
        if key is not None and (
            _SENSITIVE_KEY.search(key)
            or (redact_url and key.casefold() == "url")
        ):
            return "[REDACTED]"
        if isinstance(value, Mapping):
            if len(value) > 256:
                raise SystemDataError("audit JSON is too large")
            return {
                _stored_text(item_key, "audit JSON key", 256): sanitize(
                    item_value,
                    depth=depth + 1,
                    key=str(item_key),
                )
                for item_key, item_value in value.items()
            }
        if isinstance(value, list):
            if len(value) > 512:
                raise SystemDataError("audit JSON is too large")
            return [
                sanitize(item, depth=depth + 1)
                for item in value
            ]
        if value is None or isinstance(value, (str, int, float, bool)):
            if isinstance(value, str) and len(value) > 8_192:
                return value[:8_192]
            if isinstance(value, float) and not math.isfinite(value):
                raise SystemDataError("audit JSON number is invalid")
            return value
        raise SystemDataError("audit JSON value is invalid")

    sanitized = sanitize(raw, depth=0)
    if not isinstance(sanitized, dict):
        raise SystemDataError("audit JSON is invalid")
    return sanitized


def _settings_rows(rows: Any) -> dict[str, dict[str, Any]]:
    selected: dict[str, dict[str, Any]] = {}
    for row in rows:
        key = row["key"]
        value = row["value"]
        if key in selected or key not in _SETTING_KEY_SET:
            raise SystemDataError("system settings rows are invalid")
        if not isinstance(value, Mapping):
            raise SystemDataError("system setting value is invalid")
        selected[str(key)] = dict(value)
    if set(selected) != _SETTING_KEY_SET:
        raise SystemDataError("system settings are incomplete")
    return selected


def _base_url(raw: Any) -> str:
    value = _plain_text(
        raw,
        "ems.base_url",
        maximum=2_048,
        allow_empty=True,
    )
    if not value:
        return ""
    try:
        parsed = urlsplit(value)
        _ = parsed.port
    except ValueError as exc:
        raise SystemDataError("EMS base URL is invalid") from exc
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path not in {"", "/"}
    ):
        raise SystemDataError("EMS base URL is invalid")
    # Issue #42: block metadata / loopback / link-local EMS targets.
    _reject_sensitive_hostname(parsed.hostname, field="ems.base_url")
    return value.rstrip("/")


def _reject_sensitive_hostname(hostname: str, *, field: str) -> None:
    try:
        ipaddress.ip_address(hostname)
        candidates = [hostname]
    except ValueError:
        try:
            infos = socket.getaddrinfo(hostname, None)
        except OSError as exc:
            raise SystemDataError(f"{field} is invalid") from exc
        candidates = [item[4][0] for item in infos]
    sensitive = (
        ipaddress.ip_network("169.254.169.254/32"),
        ipaddress.ip_network("100.100.100.200/32"),
        ipaddress.ip_network("127.0.0.0/8"),
        ipaddress.ip_network("::1/128"),
        ipaddress.ip_network("169.254.0.0/16"),
        ipaddress.ip_network("fe80::/10"),
        ipaddress.ip_network("0.0.0.0/32"),
        ipaddress.ip_network("::/128"),
    )
    for raw in candidates:
        try:
            address = ipaddress.ip_address(raw)
        except ValueError as exc:
            raise SystemDataError(f"{field} is invalid") from exc
        if any(address in network for network in sensitive):
            raise SystemDataError(f"{field} targets a blocked network")


def _http_url(
    raw: Any,
    field: str,
    *,
    allow_empty: bool = False,
) -> str:
    value = _plain_text(
        raw,
        field,
        maximum=2_048,
        allow_empty=allow_empty,
    )
    if not value:
        return ""
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise SystemDataError(f"{field} is invalid") from exc
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or port is not None
        and not 1 <= port <= 65_535
    ):
        raise SystemDataError(f"{field} is invalid")
    return value


def _validate_wecom_webhook(value: str) -> None:
    try:
        parsed = urlsplit(value)
        query = parse_qsl(
            parsed.query,
            keep_blank_values=True,
            strict_parsing=True,
        )
        port = parsed.port
    except ValueError as exc:
        raise InvalidSystemRequestError(
            "invalid WeCom webhook"
        ) from exc
    if (
        parsed.scheme != "https"
        or parsed.hostname != "qyapi.weixin.qq.com"
        or port not in {None, 443}
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path != "/cgi-bin/webhook/send"
        or parsed.fragment
        or len(query) != 1
        or query[0][0] != "key"
        or not query[0][1]
        or len(query[0][1]) > 256
    ):
        raise InvalidSystemRequestError("invalid WeCom webhook")


def _email_address(
    raw: Any,
    field: str,
    *,
    allow_empty: bool = False,
) -> str:
    value = _plain_text(
        raw,
        field,
        maximum=320,
        allow_empty=allow_empty,
    )
    if not value:
        return ""
    display_name, address = parseaddr(value)
    if (
        display_name
        or address != value
        or address.count("@") != 1
        or not all(address.split("@"))
    ):
        raise SystemDataError(f"{field} is invalid")
    return value


def _host(raw: Any, field: str) -> str:
    value = _plain_text(
        raw,
        field,
        maximum=253,
        allow_empty=True,
    )
    if not value:
        return ""
    try:
        ipaddress.ip_address(value)
    except ValueError:
        if _HOSTNAME.fullmatch(value) is None:
            raise SystemDataError(f"{field} is invalid") from None
    return value


def _networks(
    raw: Any,
    field: str,
    *,
    min_prefixlen: int | None = None,
) -> list[str]:
    if not isinstance(raw, list) or len(raw) > 64:
        raise SystemDataError(f"{field} is invalid")
    result: list[str] = []
    for item in raw:
        value = _plain_text(item, field, maximum=64)
        try:
            if "/" in value:
                network = ipaddress.ip_network(value, strict=False)
                # Reject internet-wide prefixes for EMS push trust (#12).
                if (
                    min_prefixlen is not None
                    and network.prefixlen < min_prefixlen
                ):
                    raise SystemDataError(
                        f"{field} network is too broad"
                    )
                normalized = str(network)
            else:
                normalized = str(ipaddress.ip_address(value))
        except ValueError as exc:
            raise SystemDataError(f"{field} is invalid") from exc
        if normalized in result:
            raise SystemDataError(f"{field} contains duplicates")
        result.append(normalized)
    return result


def _levels(raw: Any, field: str) -> list[int]:
    if not isinstance(raw, list) or not raw:
        raise SystemDataError(f"{field} is invalid")
    values = [_integer(value, field, 1, 5) for value in raw]
    if values != sorted(set(values)):
        raise SystemDataError(f"{field} is invalid")
    return values


def _mapping(raw: Any, field: str) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise SystemDataError(f"{field} is invalid")
    return dict(raw)


def _exact_keys(
    raw: Mapping[str, Any],
    expected: set[str],
    field: str,
    *,
    data_error: bool = False,
) -> None:
    if set(raw) != expected:
        error = SystemDataError if data_error else SystemDataError
        raise error(f"{field} fields are invalid")


def _plain_text(
    raw: Any,
    field: str,
    *,
    maximum: int,
    allow_empty: bool = False,
) -> str:
    if not isinstance(raw, str):
        raise SystemDataError(f"{field} is invalid")
    value = raw.strip()
    if (
        (not value and not allow_empty)
        or len(value) > maximum
        or any(ord(character) < 32 for character in value)
    ):
        raise SystemDataError(f"{field} is invalid")
    return value


def _stored_text(raw: Any, field: str, maximum: int) -> str:
    return _plain_text(raw, field, maximum=maximum)


def _optional_stored_text(
    raw: Any,
    field: str,
    maximum: int,
) -> str | None:
    if raw is None:
        return None
    return _stored_text(raw, field, maximum)


def _optional_filter(
    raw: str | None,
    field: str,
    *,
    maximum: int,
) -> str | None:
    if raw is None:
        return None
    try:
        value = _plain_text(raw, field, maximum=maximum, allow_empty=True)
    except SystemDataError as exc:
        raise InvalidSystemRequestError(str(exc)) from exc
    return value or None


def _integer(
    raw: Any,
    field: str,
    minimum: int,
    maximum: int,
) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise SystemDataError(f"{field} is invalid")
    if not minimum <= raw <= maximum:
        raise SystemDataError(f"{field} is invalid")
    return raw


def _locked_integer(raw: Any, field: str, expected: int) -> int:
    value = _integer(raw, field, expected, expected)
    return value


def _positive_int(raw: Any, field: str) -> int:
    return _integer(raw, field, 1, 2**63 - 1)


def _nonnegative_int(raw: Any, field: str) -> int:
    if isinstance(raw, bool):
        raise SystemDataError(f"{field} is invalid")
    try:
        value = int(raw)
    except (TypeError, ValueError, OverflowError) as exc:
        raise SystemDataError(f"{field} is invalid") from exc
    if value < 0:
        raise SystemDataError(f"{field} is invalid")
    return value


def _optional_nonnegative_int(raw: Any, field: str) -> int | None:
    if raw is None:
        return None
    return _nonnegative_int(raw, field)


def _finite_number(
    raw: Any,
    field: str,
    minimum: float,
    maximum: float,
    *,
    data_error: bool = False,
) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        error = SystemDataError if data_error else SystemDataError
        raise error(f"{field} is invalid")
    value = float(raw)
    if not math.isfinite(value) or not minimum <= value <= maximum:
        error = SystemDataError if data_error else SystemDataError
        raise error(f"{field} is invalid")
    return value


def _boolean(raw: Any, field: str) -> bool:
    if not isinstance(raw, bool):
        raise SystemDataError(f"{field} is invalid")
    return raw


def _stored_bool(raw: Any, field: str) -> bool:
    return _boolean(raw, field)


def _aware(raw: Any, field: str) -> datetime:
    if not isinstance(raw, datetime) or raw.tzinfo is None:
        raise SystemDataError(f"{field} is invalid")
    return raw.astimezone(UTC)


def _optional_stored_datetime(raw: Any, field: str) -> datetime | None:
    if raw is None:
        return None
    return _aware(raw, field)


def _optional_datetime(raw: Any, field: str) -> datetime | None:
    if raw is None:
        return None
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise SystemDataError(f"{field} is invalid") from exc
    if isinstance(raw, datetime):
        return _aware(raw, field)
    if not isinstance(raw, str):
        raise SystemDataError(f"{field} is invalid")
    try:
        value = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise SystemDataError(f"{field} is invalid") from exc
    return _aware(value, field)


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def _string_mapping(raw: Any, field: str) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise SystemDataError(f"{field} is invalid")
    result: dict[str, str] = {}
    for key, value in raw.items():
        if isinstance(key, bytes):
            key = key.decode("utf-8")
        if isinstance(value, bytes):
            value = value.decode("utf-8")
        if not isinstance(key, str) or not isinstance(value, str):
            raise SystemDataError(f"{field} is invalid")
        result[key] = value
    return result


def _safe_error(raw: Any) -> str | None:
    if raw is None:
        return None
    value = _stored_text(raw, "job error", 256)
    if _SENSITIVE_KEY.search(value) or "://" in value:
        return "operation_failed"
    return value


def _bounded_json_object(raw: Mapping[str, Any], field: str) -> dict[str, Any]:
    value = _safe_audit_json(raw)
    if value is None:
        raise SystemDataError(f"{field} is invalid")
    return value


def _compact_json(raw: Any) -> str:
    try:
        return json.dumps(
            raw,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise SystemDataError("JSON value is invalid") from exc
