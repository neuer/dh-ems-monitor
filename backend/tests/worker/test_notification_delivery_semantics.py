"""Issue #57: a crash after provider accept must not resend blindly."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest

from app.worker.notification_pipeline import (
    DatabaseNotificationPipeline,
    NotificationPipelineConfigError,
    _stored_delivery_id,
)
from app.worker.notifications import SendResult
from tests.worker.test_notification_pipeline import (
    DELIVERY_ID,
    NOW,
    DeliveryDatabase,
    DeliverySession,
    FakeAdapter,
    delivery_row,
)


def statement_params(
    session: DeliverySession,
    needle: str,
) -> dict[str, object]:
    for sql, params in session.calls:
        if needle in sql:
            assert isinstance(params, dict)
            return params
    raise AssertionError(f"no statement containing {needle!r}")


@pytest.mark.asyncio
async def test_the_delivery_id_reaches_the_adapter() -> None:
    adapter = FakeAdapter(SendResult(True, "fake", 7))
    pipeline = DatabaseNotificationPipeline(
        database=DeliveryDatabase(DeliverySession([delivery_row()])),
        adapters={"sms": adapter},
    )

    await pipeline.deliver_due(now=NOW)

    assert adapter.delivery_ids == [DELIVERY_ID]


@pytest.mark.asyncio
async def test_a_retry_presents_the_same_delivery_id() -> None:
    adapter = FakeAdapter(SendResult(False, "timeout", 10_000))
    for attempt in (0, 1, 2):
        pipeline = DatabaseNotificationPipeline(
            database=DeliveryDatabase(
                DeliverySession([delivery_row(attempt=attempt)])
            ),
            adapters={"sms": adapter},
        )
        await pipeline.deliver_due(now=NOW)

    assert adapter.delivery_ids == [DELIVERY_ID] * 3


@pytest.mark.asyncio
async def test_non_idempotent_channels_are_reclaimed_as_unknown() -> None:
    session = DeliverySession([delivery_row()])
    pipeline = DatabaseNotificationPipeline(
        database=DeliveryDatabase(session),
        adapters={
            "sms": FakeAdapter(SendResult(True, "ok", 1), idempotent=False),
        },
    )

    await pipeline.deliver_due(now=NOW)

    unknown = statement_params(session, "status = 'unknown'")
    assert unknown["idempotent"] == []
    # A channel that cannot deduplicate must not be auto-retried.
    retrying = statement_params(session, "detail = 'sending_reclaimed'")
    assert retrying["idempotent"] == []


@pytest.mark.asyncio
async def test_idempotent_channels_are_still_reclaimed_for_retry() -> None:
    session = DeliverySession([delivery_row()])
    pipeline = DatabaseNotificationPipeline(
        database=DeliveryDatabase(session),
        adapters={
            "sms": FakeAdapter(SendResult(True, "ok", 1), idempotent=True),
        },
    )

    await pipeline.deliver_due(now=NOW)

    retrying = statement_params(session, "detail = 'sending_reclaimed'")
    assert retrying["idempotent"] == ["sms"]
    unknown = statement_params(session, "status = 'unknown'")
    assert unknown["idempotent"] == ["sms"]


@pytest.mark.asyncio
async def test_unknown_rows_are_never_left_due() -> None:
    session = DeliverySession([delivery_row()])
    pipeline = DatabaseNotificationPipeline(
        database=DeliveryDatabase(session),
        adapters={"sms": FakeAdapter(SendResult(True, "ok", 1))},
    )

    await pipeline.deliver_due(now=NOW)

    unknown_sql = next(
        sql for sql, _ in session.calls if "status = 'unknown'" in sql
    )
    # Matches ck_notifications_unknown_not_due: an unknown row carries no due
    # time, so no scheduler can pick it up again without a person acting.
    assert "next_attempt_at = NULL" in unknown_sql


@pytest.mark.asyncio
async def test_reclaim_only_touches_claims_older_than_the_window() -> None:
    session = DeliverySession([delivery_row()])
    pipeline = DatabaseNotificationPipeline(
        database=DeliveryDatabase(session),
        adapters={"sms": FakeAdapter(SendResult(True, "ok", 1))},
    )

    await pipeline.deliver_due(now=NOW)

    # A claim younger than the window belongs to a live sender, not a crash.
    for needle in ("detail = 'sending_reclaimed'", "status = 'unknown'"):
        params = statement_params(session, needle)
        assert params["stale_before"] == NOW - timedelta(minutes=5)


def test_stored_delivery_id_accepts_uuid_and_rejects_junk() -> None:
    external_id = uuid.uuid4()

    assert _stored_delivery_id(external_id) == str(external_id)
    assert _stored_delivery_id(DELIVERY_ID) == DELIVERY_ID

    for bad in (None, "", 7, "x" * 65, "line\nbreak"):
        with pytest.raises(NotificationPipelineConfigError):
            _stored_delivery_id(bad)
