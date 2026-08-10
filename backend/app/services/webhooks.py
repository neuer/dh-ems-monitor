from __future__ import annotations

import json
import secrets
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Callable, Literal, Protocol

from pydantic import SecretStr
from sqlalchemy import text

from app.services.pagination import bounded_offset

from app.core.credentials import CredentialCipher, CredentialError
from app.schemas.ems_alarm import AlarmMessage
from app.services.webhook_security import (
    InvalidWebhookTargetError,
    WebhookNetworkPolicy,
    WebhookTargetValidator,
)


WebhookEvent = Literal["occur", "recover", "ack", "test"]
_ALARM_TEXT_LIMIT = 4_096
_BODY_LIMIT = 65_536


class WebhookRoutingError(RuntimeError):
    """Stored alarm or endpoint state cannot form a safe Webhook event."""


class InvalidWebhookEndpointError(ValueError):
    """A Webhook endpoint mutation falls outside the product boundary."""


class WebhookEndpointNotFoundError(LookupError):
    """A visible Webhook endpoint does not exist."""


class WebhookEndpointDataError(RuntimeError):
    """Stored Webhook state violates the internal contract."""


class WebhookDeliveryExecutor(Protocol):
    async def deliver_one(
        self,
        delivery_id: int,
        *,
        now: datetime,
    ) -> dict[str, Any] | None: ...


class DatabaseWebhookRouter:
    """Persist lifecycle deliveries in the caller's alarm transaction."""

    async def route_lifecycle(
        self,
        session: Any,
        message: AlarmMessage,
        row: Mapping[str, Any],
    ) -> int:
        if message.ingest_source == "init" or message.msg_type not in {0, 1}:
            return 0
        alarm = _alarm_snapshot(row)
        if not alarm["occurred"]:
            return 0
        if message.msg_type == 0:
            events: list[WebhookEvent] = ["occur"]
            if alarm["recovered"]:
                events.append("recover")
        else:
            if not alarm["recovered"]:
                return 0
            events = ["recover"]
        return await self._queue(
            session,
            alarm=alarm,
            events=events,
        )

    async def route_ack(
        self,
        session: Any,
        rows: Sequence[Mapping[str, Any]],
    ) -> int:
        total = 0
        for row in rows:
            alarm = _alarm_snapshot(row)
            if not alarm["occurred"] or not alarm["acked"]:
                raise WebhookRoutingError(
                    "ack webhook requires an acknowledged alarm"
                )
            total += await self._queue(
                session,
                alarm=alarm,
                events=["ack"],
            )
        return total

    async def _queue(
        self,
        session: Any,
        *,
        alarm: dict[str, Any],
        events: list[WebhookEvent],
    ) -> int:
        level = alarm["level"]
        if (
            isinstance(level, bool)
            or not isinstance(level, int)
            or not 1 <= level <= 5
        ):
            raise WebhookRoutingError(
                "webhook alarm level is invalid"
            )
        endpoint_result = await session.execute(
            text(
                """
                SELECT id, level_filter, event_filter
                FROM webhook_endpoints
                WHERE enabled
                  AND deleted_at IS NULL
                  AND :level = ANY(level_filter)
                  AND event_filter && CAST(:events AS text[])
                ORDER BY id
                """
            ),
            {
                "level": level,
                "events": list(events),
            },
        )
        endpoints = endpoint_result.mappings().all()
        intents: list[dict[str, Any]] = []
        guid = alarm["guid"]
        for endpoint in endpoints:
            endpoint_id, endpoint_events = _endpoint_route(endpoint)
            for event in events:
                if event not in endpoint_events:
                    continue
                external_id = str(uuid.uuid4())
                intents.append(
                    {
                        "dedupe_key": (
                            f"webhook:{endpoint_id}:{guid}:{event}"
                        ),
                        "delivery_id": external_id,
                        "endpoint_id": endpoint_id,
                        "alarm_guid": guid,
                        "event": event,
                        "body": _event_body(event, alarm, external_id),
                    }
                )
        if not intents:
            return 0
        inserted = await session.execute(
            text(
                """
                INSERT INTO webhook_deliveries (
                  dedupe_key, delivery_id, endpoint_id, alarm_guid,
                  event, body
                )
                VALUES (
                  :dedupe_key, CAST(:delivery_id AS uuid), :endpoint_id,
                  :alarm_guid, :event, :body
                )
                ON CONFLICT (dedupe_key) DO NOTHING
                """
            ),
            intents,
        )
        rowcount = getattr(inserted, "rowcount", None)
        return (
            rowcount
            if isinstance(rowcount, int) and rowcount >= 0
            else len(intents)
        )


class DatabaseWebhookEndpointService:
    def __init__(
        self,
        *,
        database: Any,
        cipher: CredentialCipher,
        validator: WebhookTargetValidator,
        delivery_executor: WebhookDeliveryExecutor | None = None,
        wall_clock: Callable[[], datetime] = (
            lambda: datetime.now(UTC)
        ),
    ) -> None:
        self._database = database
        self._cipher = cipher
        self._validator = validator
        self._delivery_executor = delivery_executor
        self._wall_clock = wall_clock

    async def list(self) -> list[dict[str, Any]]:
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    SELECT
                      id, name, url, enabled, level_filter, event_filter,
                      fail_count, disabled_note, created_at, updated_at
                    FROM webhook_endpoints
                    WHERE deleted_at IS NULL
                    ORDER BY id
                    """
                )
            )
        return [
            _endpoint_response(row)
            for row in result.mappings().all()
        ]

    async def create(
        self,
        *,
        name: str,
        url: str,
        secret: SecretStr,
        enabled: bool,
        level_filter: Sequence[int],
        event_filter: Sequence[str],
        username: str,
        client_ip: str,
    ) -> dict[str, Any]:
        normalized = _endpoint_input(
            name=name,
            url=url,
            secret=secret,
            enabled=enabled,
            level_filter=level_filter,
            event_filter=event_filter,
            username=username,
            client_ip=client_ip,
            secret_required=True,
        )
        current = _aware_utc(self._wall_clock())
        async with self._database.session() as session:
            policy = await _load_network_policy(session)
            await _validate_target(
                self._validator,
                normalized["url"],
                policy,
            )
            try:
                secret_enc = self._cipher.encrypt(normalized["secret"])
            except CredentialError as exc:
                raise InvalidWebhookEndpointError(
                    "invalid webhook secret"
                ) from exc
            insert_result = await session.execute(
                text(
                    """
                    INSERT INTO webhook_endpoints (
                      name, url, secret_enc, enabled,
                      level_filter, event_filter,
                      created_by, updated_by, created_at, updated_at
                    )
                    VALUES (
                      :name, :url, :secret_enc, :enabled,
                      CAST(:level_filter AS smallint[]),
                      CAST(:event_filter AS text[]),
                      :username, :username, :now, :now
                    )
                    RETURNING
                      id, name, url, enabled, level_filter, event_filter,
                      fail_count, disabled_note, created_at, updated_at
                    """
                ),
                {
                    "name": normalized["name"],
                    "url": normalized["url"],
                    "secret_enc": secret_enc,
                    "enabled": normalized["enabled"],
                    "level_filter": normalized["level_filter"],
                    "event_filter": normalized["event_filter"],
                    "username": normalized["username"],
                    "now": current,
                },
            )
            raw = insert_result.mappings().one_or_none()
            if raw is None:
                raise WebhookEndpointDataError(
                    "webhook endpoint insert failed"
                )
            response = _endpoint_response(raw)
            await _audit_endpoint(
                session,
                endpoint_id=response["id"],
                before=None,
                after=response,
                username=normalized["username"],
                client_ip=normalized["client_ip"],
                now=current,
            )
            await session.commit()
        return response

    async def update(
        self,
        endpoint_id: int,
        *,
        name: str,
        url: str,
        secret: SecretStr | None,
        enabled: bool,
        level_filter: Sequence[int],
        event_filter: Sequence[str],
        username: str,
        client_ip: str,
    ) -> dict[str, Any]:
        normalized_id = _positive_endpoint_id(endpoint_id)
        normalized = _endpoint_input(
            name=name,
            url=url,
            secret=secret,
            enabled=enabled,
            level_filter=level_filter,
            event_filter=event_filter,
            username=username,
            client_ip=client_ip,
            secret_required=False,
        )
        current = _aware_utc(self._wall_clock())
        async with self._database.session() as session:
            existing_result = await session.execute(
                text(
                    """
                    SELECT
                      id, name, url, enabled, level_filter, event_filter,
                      fail_count, disabled_note, created_at, updated_at
                    FROM webhook_endpoints
                    WHERE id = :endpoint_id
                      AND deleted_at IS NULL
                    FOR UPDATE
                    """
                ),
                {"endpoint_id": normalized_id},
            )
            existing = existing_result.mappings().one_or_none()
            if existing is None:
                raise WebhookEndpointNotFoundError
            before = _endpoint_response(existing)
            policy = await _load_network_policy(session)
            await _validate_target(
                self._validator,
                normalized["url"],
                policy,
            )
            secret_value = normalized["secret"]
            try:
                secret_enc = (
                    None
                    if secret_value is None
                    else self._cipher.encrypt(secret_value)
                )
            except CredentialError as exc:
                raise InvalidWebhookEndpointError(
                    "invalid webhook secret"
                ) from exc
            update_result = await session.execute(
                text(
                    """
                    UPDATE webhook_endpoints
                    SET name = :name,
                        url = :url,
                        secret_enc = COALESCE(
                          :secret_enc,
                          secret_enc
                        ),
                        enabled = :enabled,
                        level_filter = CAST(
                          :level_filter AS smallint[]
                        ),
                        event_filter = CAST(
                          :event_filter AS text[]
                        ),
                        fail_count = 0,
                        disabled_note = NULL,
                        updated_by = :username,
                        updated_at = :now
                    WHERE id = :endpoint_id
                      AND deleted_at IS NULL
                    RETURNING
                      id, name, url, enabled, level_filter, event_filter,
                      fail_count, disabled_note, created_at, updated_at
                    """
                ),
                {
                    "endpoint_id": normalized_id,
                    "name": normalized["name"],
                    "url": normalized["url"],
                    "secret_enc": secret_enc,
                    "enabled": normalized["enabled"],
                    "level_filter": normalized["level_filter"],
                    "event_filter": normalized["event_filter"],
                    "username": normalized["username"],
                    "now": current,
                },
            )
            updated = update_result.mappings().one_or_none()
            if updated is None:
                raise WebhookEndpointDataError(
                    "webhook endpoint update failed"
                )
            response = _endpoint_response(updated)
            await _audit_endpoint(
                session,
                endpoint_id=normalized_id,
                before=before,
                after=response,
                username=normalized["username"],
                client_ip=normalized["client_ip"],
                now=current,
            )
            await session.commit()
        return response

    async def delete(
        self,
        endpoint_id: int,
        *,
        username: str,
        client_ip: str,
    ) -> dict[str, bool]:
        normalized_id = _positive_endpoint_id(endpoint_id)
        identity = _identity(username, field="username", maximum=128)
        peer = _identity(client_ip, field="client_ip", maximum=256)
        current = _aware_utc(self._wall_clock())
        async with self._database.session() as session:
            existing_result = await session.execute(
                text(
                    """
                    SELECT
                      id, name, url, enabled, level_filter, event_filter,
                      fail_count, disabled_note, created_at, updated_at
                    FROM webhook_endpoints
                    WHERE id = :endpoint_id
                      AND deleted_at IS NULL
                    FOR UPDATE
                    """
                ),
                {"endpoint_id": normalized_id},
            )
            existing = existing_result.mappings().one_or_none()
            if existing is None:
                raise WebhookEndpointNotFoundError
            before = _endpoint_response(existing)
            deleted = await session.execute(
                text(
                    """
                    UPDATE webhook_endpoints
                    SET enabled = false,
                        disabled_note = 'deleted_by_admin',
                        deleted_at = :now,
                        updated_by = :username,
                        updated_at = :now
                    WHERE id = :endpoint_id
                      AND deleted_at IS NULL
                    """
                ),
                {
                    "endpoint_id": normalized_id,
                    "username": identity,
                    "now": current,
                },
            )
            if getattr(deleted, "rowcount", 0) != 1:
                raise WebhookEndpointDataError(
                    "webhook endpoint delete failed"
                )
            after = {
                **before,
                "enabled": False,
                "disabled_note": "deleted_by_admin",
                "updated_at": current,
                "deleted": True,
            }
            await _audit_endpoint(
                session,
                endpoint_id=normalized_id,
                before=before,
                after=after,
                username=identity,
                client_ip=peer,
                now=current,
            )
            await session.execute(
                text(
                    """
                    UPDATE webhook_deliveries
                    SET status = 'failed',
                        next_attempt_at = NULL,
                        error = 'endpoint_deleted',
                        updated_at = :now
                    WHERE endpoint_id = :endpoint_id
                      AND status IN ('pending', 'retrying')
                    """
                ),
                {
                    "endpoint_id": normalized_id,
                    "now": current,
                },
            )
            await session.commit()
        return {"ok": True}

    async def test(
        self,
        endpoint_id: int,
        *,
        username: str,
        client_ip: str,
    ) -> dict[str, Any]:
        normalized_id = _positive_endpoint_id(endpoint_id)
        identity = _identity(username, field="username", maximum=128)
        peer = _identity(client_ip, field="client_ip", maximum=256)
        current = _aware_utc(self._wall_clock())
        async with self._database.session() as session:
            endpoint_result = await session.execute(
                text(
                    """
                    SELECT id, name, url
                    FROM webhook_endpoints
                    WHERE id = :endpoint_id
                      AND deleted_at IS NULL
                    FOR UPDATE
                    """
                ),
                {"endpoint_id": normalized_id},
            )
            endpoint = endpoint_result.mappings().one_or_none()
            if endpoint is None:
                raise WebhookEndpointNotFoundError
            policy = await _load_network_policy(session)
            await _validate_target(
                self._validator,
                _required_endpoint_text(
                    endpoint,
                    "url",
                    maximum=2_048,
                ),
                policy,
            )
            external_id = str(uuid.uuid4())
            body = json.dumps(
                {
                    "delivery_id": external_id,
                    "event": "test",
                    "ts": current.isoformat(),
                    "alarm": None,
                    "test": {
                        "endpoint_id": normalized_id,
                        "name": _required_endpoint_text(
                            endpoint,
                            "name",
                            maximum=128,
                        ),
                    },
                },
                ensure_ascii=False,
                separators=(",", ":"),
                allow_nan=False,
            )
            delivery_result = await session.execute(
                text(
                    """
                    INSERT INTO webhook_deliveries (
                      dedupe_key, delivery_id, endpoint_id, alarm_guid,
                      event, body,
                      next_attempt_at, created_at, updated_at
                    )
                    VALUES (
                      :dedupe_key, CAST(:external_id AS uuid),
                      :endpoint_id, NULL, 'test', :body,
                      :fallback_at, :now, :now
                    )
                    RETURNING id
                    """
                ),
                {
                    "dedupe_key": (
                        f"webhook:{normalized_id}:test:"
                        f"{secrets.token_urlsafe(18)}"
                    ),
                    "external_id": external_id,
                    "endpoint_id": normalized_id,
                    "body": body,
                    "fallback_at": current + timedelta(seconds=30),
                    "now": current,
                },
            )
            delivery = delivery_result.mappings().one_or_none()
            if delivery is None:
                raise WebhookEndpointDataError(
                    "webhook test insert failed"
                )
            delivery_id = _positive_endpoint_id(delivery.get("id"))
            await session.execute(
                text(
                    """
                    INSERT INTO audit_logs (
                      created_at, username, action, object_type, object_id,
                      before, after, client_ip
                    )
                    VALUES (
                      :now, :username, 'webhook_test',
                      'webhook_endpoint', :object_id,
                      NULL, CAST(:after AS jsonb), :client_ip
                    )
                    """
                ),
                {
                    "now": current,
                    "username": identity,
                    "object_id": str(normalized_id),
                    "after": json.dumps(
                        {"delivery_id": delivery_id},
                        separators=(",", ":"),
                    ),
                    "client_ip": peer,
                },
            )
            await session.commit()
        if self._delivery_executor is None:
            raise WebhookEndpointDataError(
                "webhook test executor is unavailable"
            )
        await self._delivery_executor.deliver_one(
            delivery_id,
            now=current,
        )
        return await self._get_delivery(delivery_id)

    async def deliveries(
        self,
        endpoint_id: int,
        *,
        page: int,
        page_size: int,
    ) -> dict[str, Any]:
        normalized_id = _positive_endpoint_id(endpoint_id)
        normalized_page = _bounded_int(
            page,
            field="page",
            minimum=1,
            maximum=1_000_000,
        )
        normalized_page_size = _bounded_int(
            page_size,
            field="page_size",
            minimum=1,
            maximum=200,
        )
        async with self._database.session() as session:
            endpoint_result = await session.execute(
                text(
                    """
                    SELECT id
                    FROM webhook_endpoints
                    WHERE id = :endpoint_id
                      AND deleted_at IS NULL
                    """
                ),
                {"endpoint_id": normalized_id},
            )
            if endpoint_result.mappings().one_or_none() is None:
                raise WebhookEndpointNotFoundError
            count_result = await session.execute(
                text(
                    """
                    SELECT count(*)
                    FROM webhook_deliveries
                    WHERE endpoint_id = :endpoint_id
                    """
                ),
                {"endpoint_id": normalized_id},
            )
            total = count_result.scalar_one()
            if (
                isinstance(total, bool)
                or not isinstance(total, int)
                or total < 0
            ):
                raise WebhookEndpointDataError(
                    "webhook delivery count is invalid"
                )
            page_result = await session.execute(
                text(
                    """
                    SELECT
                      id, endpoint_id, alarm_guid, event, status, attempt,
                      next_attempt_at, http_code, cost_ms, error,
                      created_at, updated_at
                    FROM webhook_deliveries
                    WHERE endpoint_id = :endpoint_id
                    ORDER BY created_at DESC, id DESC
                    LIMIT :limit OFFSET :offset
                    """
                ),
                {
                    "endpoint_id": normalized_id,
                    "limit": normalized_page_size,
                    "offset": bounded_offset(
                        normalized_page,
                        normalized_page_size,
                    ),
                },
            )
        return {
            "total": total,
            "page": normalized_page,
            "page_size": normalized_page_size,
            "items": [
                _delivery_log_response(row)
                for row in page_result.mappings().all()
            ],
        }

    async def _get_delivery(
        self,
        delivery_id: int,
    ) -> dict[str, Any]:
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    SELECT
                      id, endpoint_id, alarm_guid, event, status, attempt,
                      next_attempt_at, http_code, cost_ms, error,
                      created_at, updated_at
                    FROM webhook_deliveries
                    WHERE id = :delivery_id
                    """
                ),
                {"delivery_id": delivery_id},
            )
            row = result.mappings().one_or_none()
        if row is None:
            raise WebhookEndpointDataError(
                "webhook delivery is missing"
            )
        return _delivery_log_response(row)

def _event_body(
    event: WebhookEvent,
    alarm: Mapping[str, Any],
    delivery_id: str,
) -> str:
    timestamp_field = {
        "occur": "event_time",
        "recover": "recover_time",
        "ack": "ack_time",
        "test": "event_time",
    }[event]
    timestamp = alarm.get(timestamp_field)
    if not isinstance(timestamp, str):
        raise WebhookRoutingError(
            f"webhook {event} timestamp is invalid"
        )
    try:
        payload = json.dumps(
            {
                "delivery_id": delivery_id,
                "event": event,
                "ts": timestamp,
                "alarm": dict(alarm),
            },
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise WebhookRoutingError(
            "webhook payload is invalid"
        ) from exc
    if len(payload.encode("utf-8")) > _BODY_LIMIT:
        raise WebhookRoutingError(
            "webhook payload is too large"
        )
    return payload


def _endpoint_route(
    row: Mapping[str, Any],
) -> tuple[int, frozenset[WebhookEvent]]:
    endpoint_id = row.get("id")
    events = row.get("event_filter")
    if (
        isinstance(endpoint_id, bool)
        or not isinstance(endpoint_id, int)
        or endpoint_id <= 0
        or not isinstance(events, (list, tuple))
        or not events
        or any(
            event not in {"occur", "recover", "ack"}
            for event in events
        )
    ):
        raise WebhookRoutingError(
            "webhook endpoint route is invalid"
        )
    return endpoint_id, frozenset(events)


def _alarm_snapshot(row: Mapping[str, Any]) -> dict[str, Any]:
    guid = _required_text(row, "guid", maximum=256)
    resource_id = _required_text(
        row,
        "resource_id",
        maximum=256,
    )
    resource_kind = _required_text(
        row,
        "resource_kind",
        maximum=32,
    )
    level = _optional_integer(row, "level", minimum=1, maximum=5)
    event_type = _optional_integer(
        row,
        "event_type",
        minimum=-32_768,
        maximum=32_767,
    )
    occurred = _required_bool(row, "occurred")
    recovered = _required_bool(row, "recovered")
    acked = _required_bool(row, "acked")
    snapshot = {
        "guid": guid,
        "resource_id": resource_id,
        "resource_kind": resource_kind,
        "occurred": occurred,
        "level": level,
        "event_type": event_type,
        "content": _optional_text(
            row,
            "content",
            maximum=_ALARM_TEXT_LIMIT,
        ),
        "snapshot": _optional_text(
            row,
            "snapshot",
            maximum=_ALARM_TEXT_LIMIT,
        ),
        "event_time": _optional_time(row, "event_time"),
        "event_location": _optional_text(
            row,
            "event_location",
            maximum=_ALARM_TEXT_LIMIT,
        ),
        "event_source": _optional_text(
            row,
            "event_source",
            maximum=256,
        ),
        "masked": _required_bool(row, "masked"),
        "silenced": _required_bool(row, "silenced"),
        "storm_merged": _required_bool(row, "storm_merged"),
        "dedup_count": _required_integer(
            row,
            "dedup_count",
            minimum=0,
            maximum=2_147_483_647,
        ),
        "dedup_parent_guid": _optional_text(
            row,
            "dedup_parent_guid",
            maximum=256,
        ),
        "recovered": recovered,
        "recover_time": _optional_time(row, "recover_time"),
        "recover_source": _optional_text(
            row,
            "recover_source",
            maximum=32,
        ),
        "acked": acked,
        "ack_by": _optional_text(
            row,
            "ack_by",
            maximum=128,
        ),
        "ack_time": _optional_time(row, "ack_time"),
        "ack_note": _optional_text(
            row,
            "ack_note",
            maximum=_ALARM_TEXT_LIMIT,
        ),
    }
    if occurred and (
        level is None
        or event_type is None
        or snapshot["event_time"] is None
    ):
        raise WebhookRoutingError(
            "occurred webhook alarm is incomplete"
        )
    if recovered and snapshot["recover_time"] is None:
        raise WebhookRoutingError(
            "recovered webhook alarm is incomplete"
        )
    if acked and (
        snapshot["ack_time"] is None
        or snapshot["ack_by"] is None
    ):
        raise WebhookRoutingError(
            "acknowledged webhook alarm is incomplete"
        )
    return snapshot


def _required_text(
    row: Mapping[str, Any],
    key: str,
    *,
    maximum: int,
) -> str:
    value = row.get(key)
    if (
        not isinstance(value, str)
        or not value
        or len(value) > maximum
        or any(ord(character) < 32 for character in value)
    ):
        raise WebhookRoutingError(
            f"webhook alarm {key} is invalid"
        )
    return value


def _optional_text(
    row: Mapping[str, Any],
    key: str,
    *,
    maximum: int,
) -> str | None:
    value = row.get(key)
    if value is None:
        return None
    if (
        not isinstance(value, str)
        or len(value) > maximum
        or any(
            ord(character) < 32
            and character not in {"\n", "\r", "\t"}
            for character in value
        )
    ):
        raise WebhookRoutingError(
            f"webhook alarm {key} is invalid"
        )
    return value


def _required_bool(row: Mapping[str, Any], key: str) -> bool:
    value = row.get(key)
    if not isinstance(value, bool):
        raise WebhookRoutingError(
            f"webhook alarm {key} is invalid"
        )
    return value


def _required_integer(
    row: Mapping[str, Any],
    key: str,
    *,
    minimum: int,
    maximum: int,
) -> int:
    value = row.get(key)
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not minimum <= value <= maximum
    ):
        raise WebhookRoutingError(
            f"webhook alarm {key} is invalid"
        )
    return value


def _optional_integer(
    row: Mapping[str, Any],
    key: str,
    *,
    minimum: int,
    maximum: int,
) -> int | None:
    value = row.get(key)
    if value is None:
        return None
    return _required_integer(
        row,
        key,
        minimum=minimum,
        maximum=maximum,
    )


def _optional_time(
    row: Mapping[str, Any],
    key: str,
) -> str | None:
    value = row.get(key)
    if value is None:
        return None
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise WebhookRoutingError(
            f"webhook alarm {key} is invalid"
        )
    return value.astimezone(UTC).isoformat()


def _endpoint_input(
    *,
    name: object,
    url: object,
    secret: object,
    enabled: object,
    level_filter: object,
    event_filter: object,
    username: object,
    client_ip: object,
    secret_required: bool,
) -> dict[str, Any]:
    normalized_name = _input_text(
        name,
        field="name",
        maximum=128,
    )
    normalized_url = _input_text(
        url,
        field="url",
        maximum=2_048,
    )
    if not isinstance(enabled, bool):
        raise InvalidWebhookEndpointError(
            "invalid webhook enabled state"
        )
    levels = _filters(
        level_filter,
        field="level_filter",
        allowed={1, 2, 3, 4, 5},
        maximum=5,
    )
    events = _filters(
        event_filter,
        field="event_filter",
        allowed={"occur", "recover", "ack"},
        maximum=3,
    )
    normalized_secret: SecretStr | None
    if secret is None and not secret_required:
        normalized_secret = None
    elif not isinstance(secret, SecretStr):
        raise InvalidWebhookEndpointError(
            "invalid webhook secret"
        )
    else:
        plaintext = secret.get_secret_value()
        if (
            not 16 <= len(plaintext.encode("utf-8")) <= 1_024
            or not plaintext.strip()
            or any(ord(character) < 32 for character in plaintext)
        ):
            raise InvalidWebhookEndpointError(
                "invalid webhook secret"
            )
        normalized_secret = secret
    return {
        "name": normalized_name,
        "url": normalized_url,
        "secret": normalized_secret,
        "enabled": enabled,
        "level_filter": list(levels),
        "event_filter": list(events),
        "username": _identity(
            username,
            field="username",
            maximum=128,
        ),
        "client_ip": _identity(
            client_ip,
            field="client_ip",
            maximum=256,
        ),
    }


def _filters(
    value: object,
    *,
    field: str,
    allowed: set[Any],
    maximum: int,
) -> tuple[Any, ...]:
    if (
        not isinstance(value, Sequence)
        or isinstance(value, (str, bytes))
        or not value
        or len(value) > maximum
        or len(set(value)) != len(value)
        or any(
            isinstance(item, bool) or item not in allowed
            for item in value
        )
    ):
        raise InvalidWebhookEndpointError(
            f"invalid webhook {field}"
        )
    return tuple(value)


def _input_text(
    value: object,
    *,
    field: str,
    maximum: int,
) -> str:
    if not isinstance(value, str):
        raise InvalidWebhookEndpointError(
            f"invalid webhook {field}"
        )
    normalized = value.strip()
    if (
        not normalized
        or len(normalized) > maximum
        or any(ord(character) < 32 for character in normalized)
    ):
        raise InvalidWebhookEndpointError(
            f"invalid webhook {field}"
        )
    return normalized


def _identity(
    value: object,
    *,
    field: str,
    maximum: int,
) -> str:
    if not isinstance(value, str):
        raise InvalidWebhookEndpointError(
            f"invalid webhook {field}"
        )
    normalized = value.strip()
    if (
        not normalized
        or len(normalized) > maximum
        or any(ord(character) < 32 for character in normalized)
    ):
        raise InvalidWebhookEndpointError(
            f"invalid webhook {field}"
        )
    return normalized


async def _load_network_policy(
    session: Any,
) -> WebhookNetworkPolicy:
    result = await session.execute(
        text(
            """
            SELECT value
            FROM app_settings
            WHERE key = 'webhook'
            """
        )
    )
    rows = result.mappings().all()
    if len(rows) != 1:
        raise WebhookEndpointDataError(
            "webhook network policy is unavailable"
        )
    try:
        return WebhookNetworkPolicy.from_setting(
            rows[0].get("value")
        )
    except InvalidWebhookTargetError as exc:
        raise WebhookEndpointDataError(
            "webhook network policy is invalid"
        ) from exc


async def _validate_target(
    validator: WebhookTargetValidator,
    url: str,
    policy: WebhookNetworkPolicy,
) -> None:
    try:
        await validator.validate(url, policy)
    except InvalidWebhookTargetError as exc:
        raise InvalidWebhookEndpointError(
            "webhook target is not allowed"
        ) from exc


def _endpoint_response(
    row: Mapping[str, Any],
) -> dict[str, Any]:
    endpoint_id = _positive_endpoint_id(row.get("id"))
    name = _required_endpoint_text(row, "name", maximum=128)
    url = _required_endpoint_text(row, "url", maximum=2_048)
    enabled = row.get("enabled")
    fail_count = row.get("fail_count")
    disabled_note = row.get("disabled_note")
    levels = row.get("level_filter")
    events = row.get("event_filter")
    created_at = _endpoint_time(row, "created_at")
    updated_at = _endpoint_time(row, "updated_at")
    if (
        not isinstance(enabled, bool)
        or isinstance(fail_count, bool)
        or not isinstance(fail_count, int)
        or fail_count < 0
        or (
            disabled_note is not None
            and (
                not isinstance(disabled_note, str)
                or len(disabled_note) > 256
            )
        )
    ):
        raise WebhookEndpointDataError(
            "webhook endpoint state is invalid"
        )
    try:
        normalized_levels = _filters(
            levels,
            field="level_filter",
            allowed={1, 2, 3, 4, 5},
            maximum=5,
        )
        normalized_events = _filters(
            events,
            field="event_filter",
            allowed={"occur", "recover", "ack"},
            maximum=3,
        )
    except InvalidWebhookEndpointError as exc:
        raise WebhookEndpointDataError(
            "webhook endpoint filters are invalid"
        ) from exc
    return {
        "id": endpoint_id,
        "name": name,
        "url": url,
        "secret_configured": True,
        "enabled": enabled,
        "level_filter": list(normalized_levels),
        "event_filter": list(normalized_events),
        "fail_count": fail_count,
        "disabled_note": disabled_note,
        "created_at": created_at,
        "updated_at": updated_at,
    }


def _delivery_log_response(
    row: Mapping[str, Any],
) -> dict[str, Any]:
    delivery_id = _positive_endpoint_id(row.get("id"))
    endpoint_id = _positive_endpoint_id(row.get("endpoint_id"))
    event = row.get("event")
    status = row.get("status")
    alarm_guid = row.get("alarm_guid")
    attempt = row.get("attempt")
    next_attempt_at = _nullable_endpoint_time(
        row,
        "next_attempt_at",
    )
    created_at = _endpoint_time(row, "created_at")
    updated_at = _endpoint_time(row, "updated_at")
    http_code = row.get("http_code")
    cost_ms = row.get("cost_ms")
    error = row.get("error")
    if (
        event not in {"occur", "recover", "ack", "test"}
        or status not in {"pending", "retrying", "sent", "failed"}
        or (
            alarm_guid is not None
            and (
                not isinstance(alarm_guid, str)
                or not alarm_guid
                or len(alarm_guid) > 256
            )
        )
        or isinstance(attempt, bool)
        or not isinstance(attempt, int)
        or not 0 <= attempt <= 4
        or (
            http_code is not None
            and (
                isinstance(http_code, bool)
                or not isinstance(http_code, int)
                or not 100 <= http_code <= 599
            )
        )
        or (
            cost_ms is not None
            and (
                isinstance(cost_ms, bool)
                or not isinstance(cost_ms, int)
                or cost_ms < 0
            )
        )
        or (
            error is not None
            and (
                not isinstance(error, str)
                or len(error) > 128
            )
        )
    ):
        raise WebhookEndpointDataError(
            "webhook delivery state is invalid"
        )
    return {
        "id": delivery_id,
        "endpoint_id": endpoint_id,
        "alarm_guid": alarm_guid,
        "event": event,
        "status": status,
        "attempt": attempt,
        "next_attempt_at": next_attempt_at,
        "http_code": http_code,
        "cost_ms": cost_ms,
        "error": error,
        "created_at": created_at,
        "updated_at": updated_at,
    }


async def _audit_endpoint(
    session: Any,
    *,
    endpoint_id: int,
    before: Mapping[str, Any] | None,
    after: Mapping[str, Any],
    username: str,
    client_ip: str,
    now: datetime,
) -> None:
    await session.execute(
        text(
            """
            INSERT INTO audit_logs (
              created_at, username, action, object_type, object_id,
              before, after, client_ip
            )
            VALUES (
              :now, :username, 'config_change',
              'webhook_endpoint', :object_id,
              CAST(:before AS jsonb), CAST(:after AS jsonb), :client_ip
            )
            """
        ),
        {
            "now": now,
            "username": username,
            "object_id": str(endpoint_id),
            "before": (
                None
                if before is None
                else json.dumps(
                    _json_ready_endpoint(before),
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            ),
            "after": json.dumps(
                _json_ready_endpoint(after),
                ensure_ascii=False,
                separators=(",", ":"),
            ),
            "client_ip": client_ip,
        },
    )


def _json_ready_endpoint(
    value: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        key: (
            item.astimezone(UTC).isoformat()
            if isinstance(item, datetime) and item.tzinfo is not None
            else item
        )
        for key, item in value.items()
        if key != "secret_configured"
    }


def _required_endpoint_text(
    row: Mapping[str, Any],
    key: str,
    *,
    maximum: int,
) -> str:
    value = row.get(key)
    if (
        not isinstance(value, str)
        or not value
        or len(value) > maximum
        or any(ord(character) < 32 for character in value)
    ):
        raise WebhookEndpointDataError(
            f"webhook endpoint {key} is invalid"
        )
    return value


def _endpoint_time(
    row: Mapping[str, Any],
    key: str,
) -> datetime:
    value = row.get(key)
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise WebhookEndpointDataError(
            f"webhook endpoint {key} is invalid"
        )
    return value.astimezone(UTC)


def _nullable_endpoint_time(
    row: Mapping[str, Any],
    key: str,
) -> datetime | None:
    if row.get(key) is None:
        return None
    return _endpoint_time(row, key)


def _positive_endpoint_id(value: object) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value <= 0
    ):
        raise InvalidWebhookEndpointError(
            "invalid webhook endpoint id"
        )
    return value


def _bounded_int(
    value: object,
    *,
    field: str,
    minimum: int,
    maximum: int,
) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not minimum <= value <= maximum
    ):
        raise InvalidWebhookEndpointError(
            f"invalid webhook {field}"
        )
    return value


def _aware_utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise WebhookEndpointDataError(
            "webhook service clock is invalid"
        )
    return value.astimezone(UTC)
