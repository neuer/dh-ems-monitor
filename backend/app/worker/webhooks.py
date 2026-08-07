from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol

import httpx
from pydantic import SecretStr
from sqlalchemy import text

from app.core.credentials import CredentialCipher, CredentialError
from app.services.webhook_security import (
    InvalidWebhookTargetError,
    WebhookNetworkPolicy,
    WebhookTargetValidator,
)

LOGGER = logging.getLogger(__name__)
_RETRY_DELAYS = (
    timedelta(minutes=1),
    timedelta(minutes=5),
    timedelta(minutes=15),
)
_FAILURE_THRESHOLD = 20
_RETENTION = timedelta(days=90)
_PURGE_INTERVAL = timedelta(hours=1)


@dataclass(frozen=True, slots=True)
class WebhookSendResult:
    ok: bool
    detail: str
    http_code: int | None
    cost_ms: int


@dataclass(frozen=True, slots=True)
class WebhookFailureTransition:
    status: Literal["retrying", "failed"]
    next_attempt_at: datetime | None


class WebhookHealthReporter(Protocol):
    async def opened(
        self,
        endpoint_id: int,
        name: str,
        now: datetime,
    ) -> None: ...


class PlatformWebhookHealthReporter:
    def __init__(self, publisher: Any) -> None:
        self._publisher = publisher

    async def opened(
        self,
        endpoint_id: int,
        name: str,
        now: datetime,
    ) -> None:
        await self._publisher.occur(
            f"webhook_endpoint_{endpoint_id}",
            reason=f"Webhook 端点 {name} 连续失败，已停用",
            level=1,
            event_time=now,
        )


def webhook_failure_transition(
    *,
    attempt: int,
    failed_at: datetime,
) -> WebhookFailureTransition:
    if (
        isinstance(attempt, bool)
        or not isinstance(attempt, int)
        or not 0 <= attempt <= 32_767
        or not isinstance(failed_at, datetime)
        or failed_at.tzinfo is None
    ):
        raise ValueError("invalid webhook failure transition")
    failed_at = failed_at.astimezone(UTC)
    if attempt >= len(_RETRY_DELAYS):
        return WebhookFailureTransition(
            status="failed",
            next_attempt_at=None,
        )
    return WebhookFailureTransition(
        status="retrying",
        next_attempt_at=failed_at + _RETRY_DELAYS[attempt],
    )


def sign_webhook(
    secret: SecretStr,
    timestamp: int,
    body: bytes,
    delivery_id: str = "",
) -> str:
    """Sign timestamp, delivery id and body together (issues #43, #58).

    Covering the delivery id stops a header from being swapped independently of
    the payload it is supposed to identify.
    """
    if (
        not isinstance(secret, SecretStr)
        or isinstance(timestamp, bool)
        or not isinstance(timestamp, int)
        or timestamp < 0
        or not isinstance(body, bytes)
        or not body
        or not isinstance(delivery_id, str)
        or len(delivery_id) > 64
        or any(ord(char) < 32 for char in delivery_id)
    ):
        raise ValueError("invalid webhook signature input")
    key = secret.get_secret_value().encode("utf-8")
    if not key:
        raise ValueError("invalid webhook signature input")
    signed = str(timestamp).encode("ascii") + b"."
    if delivery_id:
        signed += delivery_id.encode("ascii") + b"."
    signed += body
    return hmac.new(key, signed, hashlib.sha256).hexdigest()


class WebhookHttpSender:
    def __init__(
        self,
        *,
        validator: WebhookTargetValidator,
        client: httpx.AsyncClient | None = None,
        timeout_s: float = 10.0,
        response_limit: int = 65_536,
    ) -> None:
        if (
            isinstance(timeout_s, bool)
            or not isinstance(timeout_s, (int, float))
            or timeout_s <= 0
            or isinstance(response_limit, bool)
            or not isinstance(response_limit, int)
            or not 1 <= response_limit <= 1_048_576
        ):
            raise ValueError("invalid webhook HTTP boundary")
        self._validator = validator
        self._timeout_s = float(timeout_s)
        self._response_limit = response_limit
        self._client = client or httpx.AsyncClient(
            timeout=self._timeout_s,
            follow_redirects=False,
            trust_env=False,
        )

    async def send(
        self,
        *,
        url: str,
        secret: SecretStr,
        body: bytes,
        timestamp: int,
        policy: WebhookNetworkPolicy,
        delivery_id: str = "",
        attempt: int = 0,
    ) -> WebhookSendResult:
        started = time.monotonic()
        if (
            not isinstance(body, bytes)
            or not body
            or len(body) > 65_536
        ):
            return self._result(
                started,
                ok=False,
                detail="invalid_body",
            )
        try:
            target = await self._validator.validate(url, policy)
            address = target.addresses[0]
            request = self._client.build_request(
                "POST",
                target.connection_url(address),
                headers={
                    "connection": "close",
                    "content-type": "application/json",
                    "host": target.host_header,
                    "x-dcm-timestamp": str(timestamp),
                    "x-dcm-delivery-id": delivery_id,
                    # Diagnostic only: receivers must deduplicate on the
                    # delivery id, never on the attempt counter (issue #58).
                    "x-dcm-attempt": str(attempt),
                    "x-dcm-signature": sign_webhook(
                        secret,
                        timestamp,
                        body,
                        delivery_id,
                    ),
                },
                content=body,
                timeout=self._timeout_s,
            )
            if target.scheme == "https":
                request.extensions["sni_hostname"] = target.host
            response = await self._client.send(
                request,
                stream=True,
                follow_redirects=False,
            )
            try:
                if not _peer_matches(response, target.addresses):
                    return self._result(
                        started,
                        ok=False,
                        detail="peer_mismatch",
                        http_code=response.status_code,
                    )
                size = 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > self._response_limit:
                        return self._result(
                            started,
                            ok=False,
                            detail="response_too_large",
                            http_code=response.status_code,
                        )
                status = response.status_code
                if 200 <= status < 300:
                    return self._result(
                        started,
                        ok=True,
                        detail="accepted",
                        http_code=status,
                    )
                if 300 <= status < 400:
                    detail = "http_3xx"
                elif 400 <= status < 500:
                    detail = "http_4xx"
                elif 500 <= status < 600:
                    detail = "http_5xx"
                else:
                    detail = "http_unexpected"
                return self._result(
                    started,
                    ok=False,
                    detail=detail,
                    http_code=status,
                )
            finally:
                await response.aclose()
        except InvalidWebhookTargetError:
            return self._result(
                started,
                ok=False,
                detail="target_rejected",
            )
        except httpx.TimeoutException:
            return self._result(
                started,
                ok=False,
                detail="timeout",
            )
        except httpx.HTTPError:
            return self._result(
                started,
                ok=False,
                detail="transport_error",
            )
        except (UnicodeError, ValueError):
            return self._result(
                started,
                ok=False,
                detail="invalid_request",
            )

    async def aclose(self) -> None:
        await self._client.aclose()

    @staticmethod
    def _result(
        started: float,
        *,
        ok: bool,
        detail: str,
        http_code: int | None = None,
    ) -> WebhookSendResult:
        elapsed = max(0.0, time.monotonic() - started)
        return WebhookSendResult(
            ok=ok,
            detail=detail,
            http_code=http_code,
            cost_ms=min(round(elapsed * 1000), 2_147_483_647),
        )


def _peer_matches(
    response: httpx.Response,
    addresses: tuple[str, ...],
) -> bool:
    stream = response.extensions.get("network_stream")
    if stream is None:
        return False
    try:
        peer = stream.get_extra_info("server_addr")
    except (AttributeError, OSError):
        return False
    if peer is None:
        return False
    peer_host = peer[0] if isinstance(peer, tuple) and peer else peer
    if not isinstance(peer_host, str):
        return False
    try:
        normalized = ipaddress.ip_address(peer_host).compressed
    except ValueError:
        return False
    return normalized in addresses


class WebhookDeliveryPipeline:
    def __init__(
        self,
        *,
        database: Any,
        cipher: CredentialCipher,
        sender: WebhookHttpSender,
        reporter: WebhookHealthReporter | None = None,
    ) -> None:
        self._database = database
        self._cipher = cipher
        self._sender = sender
        self._reporter = reporter

    async def deliver_due(
        self,
        now: datetime,
        *,
        limit: int = 50,
    ) -> int:
        current = _aware_utc(now)
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or not 1 <= limit <= 200
        ):
            raise ValueError("invalid webhook delivery limit")
        async with self._database.session() as session:
            await session.execute(
                text(
                    """
                    UPDATE webhook_deliveries
                    SET status = 'retrying',
                        attempt = GREATEST(attempt - 1, 0),
                        next_attempt_at = :now,
                        error = 'sending_reclaimed',
                        updated_at = :now
                    WHERE status = 'sending'
                      AND updated_at < :stale_before
                    """
                ),
                {
                    "now": current,
                    "stale_before": current - timedelta(minutes=5),
                },
            )
            result = await session.execute(
                text(
                    """
                    SELECT id
                    FROM webhook_deliveries
                    WHERE status IN ('pending', 'retrying')
                      AND next_attempt_at <= :now
                    ORDER BY next_attempt_at, id
                    LIMIT :limit
                    """
                ),
                {"now": current, "limit": limit},
            )
            ids = [
                _positive_id(row.get("id"), field="delivery id")
                for row in result.mappings().all()
            ]
            await session.commit()
        delivered = 0
        for delivery_id in ids:
            try:
                result = await self.deliver_one(
                    delivery_id,
                    now=current,
                )
            except Exception as exc:
                LOGGER.warning(
                    "webhook delivery failed unexpectedly: %s",
                    type(exc).__name__,
                )
                continue
            if result is not None:
                delivered += 1
        return delivered

    async def purge_expired(
        self,
        now: datetime,
        *,
        limit: int = 1_000,
    ) -> int:
        current = _aware_utc(now)
        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or not 1 <= limit <= 10_000
        ):
            raise ValueError("invalid webhook purge limit")
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    DELETE FROM webhook_deliveries
                    WHERE id IN (
                      SELECT id
                      FROM webhook_deliveries
                      WHERE status IN ('sent', 'failed')
                        AND created_at < :expires_before
                      ORDER BY created_at, id
                      LIMIT :limit
                    )
                    """
                ),
                {
                    "expires_before": current - _RETENTION,
                    "limit": limit,
                },
            )
            await session.commit()
        rowcount = getattr(result, "rowcount", None)
        if not isinstance(rowcount, int) or rowcount < 0:
            raise RuntimeError(
                "webhook purge result is invalid"
            )
        return rowcount

    async def deliver_one(
        self,
        delivery_id: int,
        *,
        now: datetime,
    ) -> dict[str, Any] | None:
        normalized_id = _positive_id(
            delivery_id,
            field="delivery id",
        )
        current = _aware_utc(now)
        report: tuple[int, str] | None = None
        async with self._database.session() as session:
            lock_result = await session.execute(
                text(
                    """
                    SELECT pg_try_advisory_xact_lock(
                      hashtext(
                        'webhook-delivery:'
                        || CAST(:delivery_id AS text)
                      )
                    )
                    """
                ),
                {"delivery_id": str(normalized_id)},
            )
            if lock_result.scalar_one() is not True:
                return None
            row_result = await session.execute(
                text(
                    """
                    SELECT
                      d.id, d.delivery_id, d.endpoint_id, d.alarm_guid,
                      d.event, d.body,
                      d.status, d.attempt, d.next_attempt_at,
                      d.http_code, d.cost_ms, d.error, d.created_at,
                      e.name AS endpoint_name, e.url, e.secret_enc,
                      e.enabled AS endpoint_enabled, e.deleted_at,
                      s.value AS network_policy
                    FROM webhook_deliveries AS d
                    JOIN webhook_endpoints AS e ON e.id = d.endpoint_id
                    LEFT JOIN app_settings AS s ON s.key = 'webhook'
                    WHERE d.id = :delivery_id
                    FOR UPDATE OF d, e
                    """
                ),
                {"delivery_id": normalized_id},
            )
            raw_row = row_result.mappings().one_or_none()
            if raw_row is None:
                return None
            try:
                row = _delivery_row(raw_row)
            except RuntimeError:
                raw_attempt = raw_row.get("attempt")
                attempt = (
                    raw_attempt
                    if (
                        isinstance(raw_attempt, int)
                        and not isinstance(raw_attempt, bool)
                        and 0 <= raw_attempt <= 4
                    )
                    else 0
                )
                await session.execute(
                    text(
                        """
                        UPDATE webhook_deliveries
                        SET status = 'failed',
                            attempt = :attempt,
                            next_attempt_at = NULL,
                            http_code = NULL,
                            cost_ms = NULL,
                            error = 'invalid_delivery',
                            updated_at = :now
                        WHERE id = :delivery_id
                        """
                    ),
                    {
                        "delivery_id": normalized_id,
                        "attempt": attempt,
                        "now": current,
                    },
                )
                await session.commit()
                return {
                    "id": normalized_id,
                    "status": "failed",
                    "attempt": attempt,
                    "next_attempt_at": None,
                    "http_code": None,
                    "cost_ms": None,
                    "error": "invalid_delivery",
                }
            if row["status"] not in {"pending", "retrying"}:
                return _delivery_response(row)
            if (
                (
                    not row["endpoint_enabled"]
                    and row["event"] != "test"
                )
                or row["deleted_at"] is not None
            ):
                response = await self._fail_unavailable(
                    session,
                    row,
                    current,
                )
                await session.commit()
                return response
            try:
                policy = WebhookNetworkPolicy.from_setting(
                    row["network_policy"]
                )
                secret = self._cipher.decrypt(row["secret_enc"])
            except (
                CredentialError,
                InvalidWebhookTargetError,
                TypeError,
                ValueError,
            ) as exc:
                detail = (
                    "secret_invalid"
                    if isinstance(exc, CredentialError)
                    else "target_policy_invalid"
                )
                send_result = WebhookSendResult(
                    ok=False,
                    detail=detail,
                    http_code=None,
                    cost_ms=0,
                )
                attempt = row["attempt"] + 1
                # Config errors stay in the same transaction (no external I/O).
                await session.execute(
                    text(
                        """
                        UPDATE webhook_deliveries
                        SET status = 'failed',
                            attempt = :attempt,
                            next_attempt_at = NULL,
                            http_code = NULL,
                            cost_ms = 0,
                            error = :error,
                            updated_at = :now
                        WHERE id = :delivery_id
                        """
                    ),
                    {
                        "delivery_id": normalized_id,
                        "attempt": attempt,
                        "error": detail,
                        "now": current,
                    },
                )
                await session.commit()
                return {
                    "id": normalized_id,
                    "status": "failed",
                    "attempt": attempt,
                    "next_attempt_at": None,
                    "http_code": None,
                    "cost_ms": 0,
                    "error": detail,
                }
            # Issue #43: claim then release locks before HTTP send.
            attempt = row["attempt"] + 1
            await session.execute(
                text(
                    """
                    UPDATE webhook_deliveries
                    SET status = 'sending',
                        attempt = :attempt,
                        next_attempt_at = NULL,
                        updated_at = :now
                    WHERE id = :delivery_id
                      AND status IN ('pending', 'retrying')
                    """
                ),
                {
                    "delivery_id": normalized_id,
                    "attempt": attempt,
                    "now": current,
                },
            )
            await session.commit()

        send_result = await self._sender.send(
            url=row["url"],
            secret=secret,
            body=row["body"].encode("utf-8"),
            timestamp=int(current.timestamp()),
            policy=policy,
            delivery_id=row["external_id"],
            attempt=row["attempt"] + 1,
        )
        async with self._database.session() as session:
            if send_result.ok:
                await session.execute(
                    text(
                        """
                        UPDATE webhook_deliveries
                        SET status = 'sent',
                            attempt = :attempt,
                            next_attempt_at = NULL,
                            http_code = :http_code,
                            cost_ms = :cost_ms,
                            error = NULL,
                            updated_at = :now
                        WHERE id = :delivery_id
                          AND status = 'sending'
                        """
                    ),
                    {
                        "delivery_id": normalized_id,
                        "attempt": attempt,
                        "http_code": send_result.http_code,
                        "cost_ms": send_result.cost_ms,
                        "now": current,
                    },
                )
                await session.execute(
                    text(
                        """
                        UPDATE webhook_endpoints
                        SET fail_count = 0,
                            updated_at = :now
                        WHERE id = :endpoint_id
                          AND fail_count <> 0
                        """
                    ),
                    {
                        "endpoint_id": row["endpoint_id"],
                        "now": current,
                    },
                )
                response = {
                    "id": normalized_id,
                    "status": "sent",
                    "attempt": attempt,
                    "next_attempt_at": None,
                    "http_code": send_result.http_code,
                    "cost_ms": send_result.cost_ms,
                    "error": None,
                }
            else:
                transition = webhook_failure_transition(
                    attempt=row["attempt"],
                    failed_at=current,
                )
                await session.execute(
                    text(
                        """
                        UPDATE webhook_deliveries
                        SET status = :status,
                            attempt = :attempt,
                            next_attempt_at = :next_attempt_at,
                            http_code = :http_code,
                            cost_ms = :cost_ms,
                            error = :error,
                            updated_at = :now
                        WHERE id = :delivery_id
                          AND status = 'sending'
                        """
                    ),
                    {
                        "delivery_id": normalized_id,
                        "status": transition.status,
                        "attempt": attempt,
                        "next_attempt_at": (
                            transition.next_attempt_at
                        ),
                        "http_code": send_result.http_code,
                        "cost_ms": send_result.cost_ms,
                        "error": _safe_detail(send_result.detail),
                        "now": current,
                    },
                )
                count_result = await session.execute(
                    text(
                        """
                        UPDATE webhook_endpoints
                        SET fail_count = fail_count + 1,
                            updated_at = :now
                        WHERE id = :endpoint_id
                        RETURNING fail_count
                        """
                    ),
                    {
                        "endpoint_id": row["endpoint_id"],
                        "now": current,
                    },
                )
                count_row = count_result.mappings().one_or_none()
                fail_count = (
                    None
                    if count_row is None
                    else count_row.get("fail_count")
                )
                if (
                    isinstance(fail_count, bool)
                    or not isinstance(fail_count, int)
                    or fail_count <= 0
                ):
                    raise RuntimeError(
                        "webhook endpoint failure state is invalid"
                    )
                if fail_count >= _FAILURE_THRESHOLD:
                    disabled = await self._disable_endpoint(
                        session,
                        row=row,
                        now=current,
                    )
                    if disabled:
                        report = (
                            row["endpoint_id"],
                            row["endpoint_name"],
                        )
                response = (
                    {
                        "id": normalized_id,
                        "status": "failed",
                        "attempt": attempt,
                        "next_attempt_at": None,
                        "http_code": send_result.http_code,
                        "cost_ms": send_result.cost_ms,
                        "error": "endpoint_auto_disabled",
                    }
                    if report is not None
                    else {
                        "id": normalized_id,
                        "status": transition.status,
                        "attempt": attempt,
                        "next_attempt_at": (
                            transition.next_attempt_at
                        ),
                        "http_code": send_result.http_code,
                        "cost_ms": send_result.cost_ms,
                        "error": _safe_detail(
                            send_result.detail
                        ),
                    }
                )
            await session.commit()
        if report is not None and self._reporter is not None:
            try:
                await self._reporter.opened(
                    report[0],
                    report[1],
                    current,
                )
            except Exception as exc:
                LOGGER.warning(
                    "webhook self-monitor publish failed: %s",
                    type(exc).__name__,
                )
        return response

    async def _fail_unavailable(
        self,
        session: Any,
        row: Mapping[str, Any],
        now: datetime,
    ) -> dict[str, Any]:
        attempt = row["attempt"]
        await session.execute(
            text(
                """
                UPDATE webhook_deliveries
                SET status = 'failed',
                    next_attempt_at = NULL,
                    error = 'endpoint_unavailable',
                    updated_at = :now
                WHERE id = :delivery_id
                """
            ),
            {
                "delivery_id": row["id"],
                "now": now,
            },
        )
        return {
            "id": row["id"],
            "status": "failed",
            "attempt": attempt,
            "next_attempt_at": None,
            "http_code": row["http_code"],
            "cost_ms": row["cost_ms"],
            "error": "endpoint_unavailable",
        }

    async def _disable_endpoint(
        self,
        session: Any,
        *,
        row: Mapping[str, Any],
        now: datetime,
    ) -> bool:
        note = "consecutive_failures_20"
        disabled = await session.execute(
            text(
                """
                UPDATE webhook_endpoints
                SET enabled = false,
                    disabled_note = :disabled_note,
                    updated_at = :now
                WHERE id = :endpoint_id
                  AND enabled
                """
            ),
            {
                "endpoint_id": row["endpoint_id"],
                "disabled_note": note,
                "now": now,
            },
        )
        if getattr(disabled, "rowcount", 0) != 1:
            return False
        await session.execute(
            text(
                """
                UPDATE webhook_deliveries
                SET status = 'failed',
                    next_attempt_at = NULL,
                    error = 'endpoint_auto_disabled',
                    updated_at = :now
                WHERE endpoint_id = :endpoint_id
                  AND status IN ('pending', 'retrying')
                """
            ),
            {
                "endpoint_id": row["endpoint_id"],
                "now": now,
            },
        )
        await session.execute(
            text(
                """
                INSERT INTO audit_logs (
                  created_at, username, action, object_type, object_id,
                  before, after, client_ip
                )
                VALUES (
                  :now, 'system', 'config_change',
                  'webhook_endpoint', :object_id,
                  CAST(:before AS jsonb), CAST(:after AS jsonb), ''
                )
                """
            ),
            {
                "now": now,
                "object_id": str(row["endpoint_id"]),
                "before": json.dumps(
                    {
                        "enabled": True,
                        "disabled_note": None,
                    },
                    separators=(",", ":"),
                ),
                "after": json.dumps(
                    {
                        "enabled": False,
                        "disabled_note": note,
                    },
                    separators=(",", ":"),
                ),
            },
        )
        return True


class WebhookDeliveryScheduler:
    def __init__(
        self,
        *,
        pipeline: WebhookDeliveryPipeline,
        interval_s: float = 1.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        wall_clock: Callable[[], datetime] = (
            lambda: datetime.now(UTC)
        ),
    ) -> None:
        if (
            isinstance(interval_s, bool)
            or not isinstance(interval_s, (int, float))
            or interval_s <= 0
        ):
            raise ValueError("invalid webhook scheduler interval")
        self._pipeline = pipeline
        self._interval_s = float(interval_s)
        self._sleep = sleep
        self._wall_clock = wall_clock
        self._task: asyncio.Task[None] | None = None
        self._last_purge_at: datetime | None = None

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        if self.is_running:
            raise RuntimeError(
                "webhook delivery scheduler is already running"
            )
        self._task = asyncio.create_task(
            self._run(),
            name="webhook-delivery-scheduler",
        )

    async def stop(self) -> None:
        task = self._task
        self._task = None
        if task is None:
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def wait(self) -> None:
        if self._task is None:
            raise RuntimeError(
                "webhook delivery scheduler is not running"
            )
        await self._task

    async def run_once(self) -> int:
        current = _aware_utc(self._wall_clock())
        if (
            self._last_purge_at is None
            or current - self._last_purge_at >= _PURGE_INTERVAL
        ):
            try:
                await self._pipeline.purge_expired(current)
            except Exception as exc:
                LOGGER.warning(
                    "webhook retention purge failed: %s",
                    type(exc).__name__,
                )
            else:
                self._last_purge_at = current
        try:
            return await self._pipeline.deliver_due(
                current
            )
        except Exception as exc:
            LOGGER.warning(
                "webhook delivery iteration failed: %s",
                type(exc).__name__,
            )
            return 0

    async def _run(self) -> None:
        while True:
            await self.run_once()
            await self._sleep(self._interval_s)


def _aware_utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("webhook time must be timezone-aware")
    return value.astimezone(UTC)


def _positive_id(value: object, *, field: str) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value <= 0
    ):
        raise RuntimeError(f"invalid {field}")
    return value


def _delivery_row(row: Mapping[str, Any]) -> dict[str, Any]:
    delivery_id = _positive_id(row.get("id"), field="delivery id")
    endpoint_id = _positive_id(
        row.get("endpoint_id"),
        field="endpoint id",
    )
    external_id = _external_delivery_id(row.get("delivery_id"))
    status = row.get("status")
    event = row.get("event")
    attempt = row.get("attempt")
    body = row.get("body")
    url = row.get("url")
    secret_enc = row.get("secret_enc")
    endpoint_name = row.get("endpoint_name")
    endpoint_enabled = row.get("endpoint_enabled")
    deleted_at = row.get("deleted_at")
    if (
        status not in {"pending", "retrying", "sent", "failed"}
        or event not in {"occur", "recover", "ack", "test"}
        or isinstance(attempt, bool)
        or not isinstance(attempt, int)
        or not 0 <= attempt <= 4
        or not isinstance(body, str)
        or not body
        or len(body.encode("utf-8")) > 65_536
        or not isinstance(url, str)
        or not url
        or not isinstance(secret_enc, str)
        or not secret_enc
        or not isinstance(endpoint_name, str)
        or not endpoint_name
        or not isinstance(endpoint_enabled, bool)
        or (
            deleted_at is not None
            and (
                not isinstance(deleted_at, datetime)
                or deleted_at.tzinfo is None
            )
        )
    ):
        raise RuntimeError("invalid webhook delivery state")
    try:
        decoded = json.loads(body)
    except json.JSONDecodeError as exc:
        raise RuntimeError("invalid webhook delivery body") from exc
    if not isinstance(decoded, dict):
        raise RuntimeError("invalid webhook delivery body")
    if decoded.get("delivery_id") != external_id:
        # Header and payload must name the same delivery, or a receiver
        # deduplicating on one of them is deduplicating on a lie.
        raise RuntimeError("webhook delivery id mismatch")
    return {
        **dict(row),
        "id": delivery_id,
        "external_id": external_id,
        "endpoint_id": endpoint_id,
        "status": status,
        "event": event,
        "attempt": attempt,
        "body": body,
        "url": url,
        "secret_enc": secret_enc,
        "endpoint_name": endpoint_name,
        "endpoint_enabled": endpoint_enabled,
        "deleted_at": deleted_at,
    }


def _external_delivery_id(value: object) -> str:
    if isinstance(value, uuid.UUID):
        return str(value)
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 64
        or any(ord(char) < 32 for char in value)
    ):
        raise RuntimeError("invalid webhook delivery id")
    return value


def _delivery_response(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "status": row["status"],
        "attempt": row["attempt"],
        "next_attempt_at": row.get("next_attempt_at"),
        "http_code": row.get("http_code"),
        "cost_ms": row.get("cost_ms"),
        "error": row.get("error"),
    }


def _safe_detail(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 64
        or any(
            not (
                character.isascii()
                and (
                    character.islower()
                    or character.isdigit()
                    or character in {"_", "-"}
                )
            )
            for character in value
        )
    ):
        return "delivery_failed"
    return value
