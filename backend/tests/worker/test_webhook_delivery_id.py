"""Issue #58: receivers need a stable id to deduplicate a resent delivery."""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid

import pytest
from pydantic import SecretStr

from app.services.webhooks import _event_body
from app.worker.webhooks import (
    WebhookDeliveryPipeline,
    WebhookSendResult,
    _delivery_row,
    sign_webhook,
)
from tests.worker.test_webhook_delivery import (
    DELIVERY_ID,
    NOW,
    DeliveryDatabase,
    DeliverySession,
    FakeSender,
    cipher,
    delivery_row,
    failed_result,
)


def expected_signature(
    secret: str,
    timestamp: int,
    body: bytes,
    delivery_id: str,
) -> str:
    return hmac.new(
        secret.encode("utf-8"),
        f"{timestamp}.{delivery_id}.".encode("ascii") + body,
        hashlib.sha256,
    ).hexdigest()


def test_signature_covers_the_delivery_id() -> None:
    secret = SecretStr("0123456789abcdef")
    body = b'{"delivery_id":"a","event":"occur"}'

    signed = sign_webhook(secret, 1_700_000_000, body, "a")

    assert signed == expected_signature(
        "0123456789abcdef",
        1_700_000_000,
        body,
        "a",
    )
    # Swapping only the header must not keep verifying.
    assert signed != sign_webhook(secret, 1_700_000_000, body, "b")


def test_signature_rejects_an_unusable_delivery_id() -> None:
    secret = SecretStr("0123456789abcdef")

    for bad in ("x" * 65, "line\nbreak"):
        with pytest.raises(ValueError, match="signature input"):
            sign_webhook(secret, 1, b"{}", bad)


def test_event_body_carries_the_delivery_id_first() -> None:
    external_id = str(uuid.uuid4())

    body = _event_body(
        "occur",
        {"guid": "alarm-1", "event_time": "2026-08-07T00:00:00+00:00"},
        external_id,
    )

    assert json.loads(body)["delivery_id"] == external_id


def test_row_parsing_rejects_a_header_body_mismatch() -> None:
    credential_cipher = cipher()
    row = delivery_row(
        credential_cipher,
        body=json.dumps(
            {
                "delivery_id": str(uuid.uuid4()),
                "event": "occur",
                "ts": "2026-07-26T07:00:00+00:00",
            }
        ),
    )

    with pytest.raises(RuntimeError, match="delivery id mismatch"):
        _delivery_row(row)


def test_row_parsing_accepts_a_uuid_object() -> None:
    credential_cipher = cipher()
    external_id = uuid.UUID(DELIVERY_ID)
    row = delivery_row(credential_cipher, delivery_id=external_id)

    parsed = _delivery_row(row)

    assert parsed["external_id"] == DELIVERY_ID


@pytest.mark.asyncio
async def test_a_retry_reuses_the_same_external_id() -> None:
    credential_cipher = cipher()
    first = DeliverySession(delivery_row(credential_cipher))
    retry = DeliverySession(
        delivery_row(
            credential_cipher,
            status="retrying",
            attempt=1,
        )
    )
    sender = FakeSender(failed_result())
    pipeline = WebhookDeliveryPipeline(
        database=DeliveryDatabase([first]),
        cipher=credential_cipher,
        sender=sender,
    )
    await pipeline.deliver_one(19, now=NOW)

    pipeline = WebhookDeliveryPipeline(
        database=DeliveryDatabase([retry]),
        cipher=credential_cipher,
        sender=sender,
    )
    await pipeline.deliver_one(19, now=NOW)

    assert [call["delivery_id"] for call in sender.calls] == [
        DELIVERY_ID,
        DELIVERY_ID,
    ]
    # The attempt counter advances but is only diagnostic.
    assert [call["attempt"] for call in sender.calls] == [1, 2]


@pytest.mark.asyncio
async def test_a_receiver_can_verify_the_signature_it_is_sent() -> None:
    credential_cipher = cipher()
    session = DeliverySession(delivery_row(credential_cipher))
    captured: dict[str, str] = {}

    class RecordingSender:
        async def send(self, **kwargs: object) -> WebhookSendResult:
            captured["signature"] = sign_webhook(
                kwargs["secret"],  # type: ignore[arg-type]
                kwargs["timestamp"],  # type: ignore[arg-type]
                kwargs["body"],  # type: ignore[arg-type]
                kwargs["delivery_id"],  # type: ignore[arg-type]
            )
            captured["body"] = kwargs["body"].decode()  # type: ignore[union-attr]
            captured["delivery_id"] = kwargs["delivery_id"]  # type: ignore[assignment]
            return WebhookSendResult(
                ok=True,
                detail="accepted",
                http_code=204,
                cost_ms=5,
            )

    pipeline = WebhookDeliveryPipeline(
        database=DeliveryDatabase([session]),
        cipher=credential_cipher,
        sender=RecordingSender(),
    )

    await pipeline.deliver_one(19, now=NOW)

    assert captured["signature"] == expected_signature(
        "0123456789abcdef",
        int(NOW.timestamp()),
        captured["body"].encode(),
        DELIVERY_ID,
    )
    assert json.loads(captured["body"])["delivery_id"] == DELIVERY_ID
