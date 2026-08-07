from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr

from app.core.credentials import CredentialCipher
from app.worker.webhooks import (
    WebhookDeliveryPipeline,
    WebhookDeliveryScheduler,
    WebhookSendResult,
    webhook_failure_transition,
)


NOW = datetime(2026, 7, 26, 7, 0, tzinfo=UTC)
REPOSITORY_ROOT = Path(__file__).resolve().parents[3]


class FakeResult:
    def __init__(
        self,
        *,
        rows: list[Mapping[str, Any]] | None = None,
        scalar: Any = None,
        rowcount: int = 0,
    ) -> None:
        self.rows = list(rows or [])
        self.scalar = scalar
        self.rowcount = rowcount

    def mappings(self) -> FakeResult:
        return self

    def one_or_none(self) -> Mapping[str, Any] | None:
        if not self.rows:
            return None
        assert len(self.rows) == 1
        return self.rows[0]

    def all(self) -> list[Mapping[str, Any]]:
        return self.rows

    def scalar_one(self) -> Any:
        return self.scalar


@dataclass
class DeliverySession:
    row: Mapping[str, Any] | None
    failure_count: int = 1
    due_ids: list[Mapping[str, Any]] = field(default_factory=list)
    calls: list[tuple[str, Any]] = field(default_factory=list)
    committed: bool = False

    async def execute(
        self,
        statement: object,
        params: Any = None,
    ) -> FakeResult:
        sql = str(statement)
        self.calls.append((sql, params))
        if "pg_try_advisory_xact_lock" in sql:
            return FakeResult(scalar=True)
        if "FROM webhook_deliveries AS d" in sql:
            return FakeResult(rows=[] if self.row is None else [self.row])
        if "RETURNING fail_count" in sql:
            return FakeResult(rows=[{"fail_count": self.failure_count}])
        if "SELECT id" in sql and "webhook_deliveries" in sql:
            return FakeResult(rows=self.due_ids)
        return FakeResult(rowcount=1)

    async def commit(self) -> None:
        self.committed = True


class DeliveryDatabase:
    def __init__(self, sessions: list[DeliverySession]) -> None:
        # Claim-then-send opens a second session for the terminal update.
        self.sessions = list(sessions)
        self._primary = sessions[0] if sessions else None

    @asynccontextmanager
    async def session(self) -> AsyncIterator[DeliverySession]:
        if self.sessions:
            yield self.sessions.pop(0)
            return
        assert self._primary is not None
        yield self._primary


@dataclass
class FakeSender:
    result: WebhookSendResult
    calls: list[dict[str, Any]] = field(default_factory=list)

    async def send(self, **kwargs: Any) -> WebhookSendResult:
        self.calls.append(kwargs)
        return self.result


@dataclass
class FakeReporter:
    opened_calls: list[tuple[int, str, datetime]] = field(default_factory=list)

    async def opened(
        self,
        endpoint_id: int,
        name: str,
        now: datetime,
    ) -> None:
        self.opened_calls.append((endpoint_id, name, now))


def cipher() -> CredentialCipher:
    return CredentialCipher(
        SecretStr(Fernet.generate_key().decode("ascii"))
    )


DELIVERY_ID = "9f1d2c4e-5a6b-4c7d-8e9f-0a1b2c3d4e5f"


def delivery_row(
    credential_cipher: CredentialCipher,
    **overrides: Any,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": 19,
        "delivery_id": DELIVERY_ID,
        "endpoint_id": 7,
        "alarm_guid": "alarm-1",
        "event": "occur",
        "body": (
            '{"delivery_id":"' + DELIVERY_ID + '",'
            '"event":"occur","ts":"2026-07-26T07:00:00+00:00"}'
        ),
        "status": "pending",
        "attempt": 0,
        "next_attempt_at": NOW,
        "endpoint_name": "SOC",
        "url": "http://soc.internal:8080/events",
        "secret_enc": credential_cipher.encrypt(
            SecretStr("0123456789abcdef")
        ),
        "endpoint_enabled": True,
        "deleted_at": None,
        "network_policy": {
            "allowed_cidrs": ["10.0.0.0/8"],
            "allowed_ports": [8080],
        },
    }
    row.update(overrides)
    return row


def failed_result(detail: str = "timeout") -> WebhookSendResult:
    return WebhookSendResult(
        ok=False,
        detail=detail,
        http_code=None,
        cost_ms=10_000,
    )


@pytest.mark.parametrize(
    ("attempt", "status", "delay"),
    [
        (0, "retrying", timedelta(minutes=1)),
        (1, "retrying", timedelta(minutes=5)),
        (2, "retrying", timedelta(minutes=15)),
        (3, "failed", None),
    ],
)
def test_webhook_retry_contract(
    attempt: int,
    status: str,
    delay: timedelta | None,
) -> None:
    transition = webhook_failure_transition(
        attempt=attempt,
        failed_at=NOW,
    )

    assert transition.status == status
    assert transition.next_attempt_at == (
        None if delay is None else NOW + delay
    )


@pytest.mark.asyncio
async def test_delivery_signs_stored_body_and_resets_endpoint_failures() -> None:
    credential_cipher = cipher()
    session = DeliverySession(delivery_row(credential_cipher))
    sender = FakeSender(
        WebhookSendResult(
            ok=True,
            detail="accepted",
            http_code=204,
            cost_ms=31,
        )
    )
    pipeline = WebhookDeliveryPipeline(
        database=DeliveryDatabase([session]),
        cipher=credential_cipher,
        sender=sender,
    )

    delivery = await pipeline.deliver_one(19, now=NOW)

    assert delivery["status"] == "sent"
    assert delivery["attempt"] == 1
    assert delivery["http_code"] == 204
    assert session.committed is True
    assert len(sender.calls) == 1
    assert sender.calls[0]["body"] == (
        b'{"delivery_id":"' + DELIVERY_ID.encode() + b'",'
        b'"event":"occur","ts":"2026-07-26T07:00:00+00:00"}'
    )
    # Every retry of this row reuses the same external id (issue #58).
    assert sender.calls[0]["delivery_id"] == DELIVERY_ID
    assert sender.calls[0]["attempt"] == 1
    assert sender.calls[0]["timestamp"] == int(NOW.timestamp())
    assert (
        sender.calls[0]["secret"].get_secret_value()
        == "0123456789abcdef"
    )
    update_sql = "\n".join(sql for sql, _params in session.calls)
    assert "status = 'sent'" in update_sql
    assert "fail_count = 0" in update_sql


@pytest.mark.asyncio
async def test_failure_schedules_exact_retry_without_exposing_target() -> None:
    credential_cipher = cipher()
    session = DeliverySession(delivery_row(credential_cipher))
    pipeline = WebhookDeliveryPipeline(
        database=DeliveryDatabase([session]),
        cipher=credential_cipher,
        sender=FakeSender(failed_result()),
    )

    delivery = await pipeline.deliver_one(19, now=NOW)

    assert delivery == {
        "id": 19,
        "status": "retrying",
        "attempt": 1,
        "next_attempt_at": NOW + timedelta(minutes=1),
        "http_code": None,
        "cost_ms": 10_000,
        "error": "timeout",
    }
    update = next(
        params
        for sql, params in session.calls
        if "UPDATE webhook_deliveries" in sql
        and "error" in (params or {})
    )
    assert update["error"] == "timeout"
    assert "soc.internal" not in str(update)
    assert "0123456789abcdef" not in str(update)


@pytest.mark.asyncio
async def test_invalid_stored_body_is_failed_without_starving_queue() -> None:
    credential_cipher = cipher()
    session = DeliverySession(
        delivery_row(credential_cipher, body="not-json")
    )
    sender = FakeSender(
        WebhookSendResult(
            ok=True,
            detail="accepted",
            http_code=204,
            cost_ms=1,
        )
    )
    pipeline = WebhookDeliveryPipeline(
        database=DeliveryDatabase([session]),
        cipher=credential_cipher,
        sender=sender,
    )

    delivery = await pipeline.deliver_one(19, now=NOW)

    assert delivery == {
        "id": 19,
        "status": "failed",
        "attempt": 0,
        "next_attempt_at": None,
        "http_code": None,
        "cost_ms": None,
        "error": "invalid_delivery",
    }
    assert sender.calls == []
    update = next(
        sql for sql, _params in session.calls
        if "UPDATE webhook_deliveries" in sql
    )
    assert "error = 'invalid_delivery'" in update


@pytest.mark.asyncio
async def test_twentieth_failure_disables_endpoint_audits_and_reports() -> None:
    credential_cipher = cipher()
    session = DeliverySession(
        delivery_row(credential_cipher),
        failure_count=20,
    )
    reporter = FakeReporter()
    pipeline = WebhookDeliveryPipeline(
        database=DeliveryDatabase([session]),
        cipher=credential_cipher,
        sender=FakeSender(failed_result("http_5xx")),
        reporter=reporter,
    )

    delivery = await pipeline.deliver_one(19, now=NOW)

    assert delivery["status"] == "failed"
    assert delivery["attempt"] == 1
    assert delivery["next_attempt_at"] is None
    assert delivery["error"] == "endpoint_auto_disabled"
    assert reporter.opened_calls == [(7, "SOC", NOW)]
    sql = "\n".join(statement for statement, _params in session.calls)
    assert "enabled = false" in sql
    assert "UPDATE webhook_deliveries" in sql
    assert "INSERT INTO audit_logs" in sql
    audit = next(
        params
        for statement, params in session.calls
        if "INSERT INTO audit_logs" in statement
    )
    assert "secret" not in str(audit).lower()
    assert audit["object_id"] == "7"


@dataclass
class FakeSchedulerPipeline:
    failures: int = 1
    calls: list[datetime] = field(default_factory=list)
    purge_calls: list[datetime] = field(default_factory=list)

    async def purge_expired(self, now: datetime) -> int:
        self.purge_calls.append(now)
        return 0

    async def deliver_due(self, now: datetime) -> int:
        self.calls.append(now)
        if self.failures:
            self.failures -= 1
            raise RuntimeError("temporary")
        return 0


@pytest.mark.asyncio
async def test_scheduler_survives_iteration_failure() -> None:
    times = iter([NOW, NOW + timedelta(seconds=1)])
    sleeps: list[float] = []
    pipeline = FakeSchedulerPipeline()
    scheduler = WebhookDeliveryScheduler(
        pipeline=pipeline,
        wall_clock=lambda: next(times),
        sleep=lambda delay: _record_sleep(sleeps, delay),
        interval_s=1,
    )

    assert await scheduler.run_once() == 0
    assert await scheduler.run_once() == 0
    assert pipeline.calls == [NOW, NOW + timedelta(seconds=1)]
    assert pipeline.purge_calls == [NOW]
    assert sleeps == []


async def _record_sleep(sleeps: list[float], delay: float) -> None:
    sleeps.append(delay)


def test_schema_and_migration_persist_webhook_contract() -> None:
    schema = (REPOSITORY_ROOT / "schema.sql").read_text(
        encoding="utf-8"
    )
    migration = (
        REPOSITORY_ROOT
        / "deploy/migrations/009_webhooks.sql"
    ).read_text(encoding="utf-8")

    for sql in (schema, migration):
        assert "dedupe_key" in sql
        assert "body" in sql
        assert "deleted_at" in sql
        assert "created_by" in sql
        assert "updated_by" in sql
        assert "ux_webhook_deliveries_dedupe" in sql
        assert "ck_webhook_deliveries_event" in sql
        assert "ck_webhook_deliveries_status" in sql
        assert "ck_webhook_deliveries_attempt" in sql
        assert "ck_webhook_endpoint_name" in sql
        assert "ck_webhook_endpoint_url" in sql
        assert "ck_webhook_endpoint_fail_count" in sql
        assert "ck_webhook_endpoint_filters" in sql
        assert "allowed_cidrs" in sql
        assert "allowed_ports" in sql
    assert "ON DELETE CASCADE" not in schema[
        schema.index("CREATE TABLE webhook_deliveries") :
        schema.index("CREATE TABLE sync_jobs")
    ]
