"""Issue #69: redaction must reach structures, not just query strings."""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from pydantic import BaseModel, SecretStr

from app.core.logging import (
    REDACTED,
    _redact_log_message,
    is_sensitive_key,
    normalize_key,
    redact,
    redact_url,
)


@dataclass
class SmtpSettings:
    host: str
    user: str
    password: str


class WecomSettings(BaseModel):
    mode: str
    webhook_url: str


def test_key_normalisation_collapses_spelling_variants() -> None:
    for spelling in ("app_secret", "AppSecret", "APP-SECRET", "app secret"):
        assert normalize_key(spelling) == "appsecret"
        assert is_sensitive_key(spelling) is True


def test_suffix_rules_catch_names_no_list_can_enumerate() -> None:
    for key in (
        "ems_password_enc",
        "wecom_webhook_url",
        "sms_app_secret",
        "database_dsn",
    ):
        assert is_sensitive_key(key) is True

    for key in ("device_id", "page_size", "level", "resource_id"):
        assert is_sensitive_key(key) is False


def test_nested_structures_are_redacted_at_every_level() -> None:
    payload = {
        "ems": {
            "base_url": "http://ems.internal:9000",
            "password_enc": "gAAAAAB-ciphertext",
            "sessions": [
                {"token": "session-token", "user": "admin"},
            ],
        },
        "smtp": {"password": "smtp-secret", "host": "smtp.internal"},
    }

    result = redact(payload)

    assert result["ems"]["password_enc"] == REDACTED
    assert result["ems"]["sessions"][0]["token"] == REDACTED
    assert result["ems"]["sessions"][0]["user"] == "admin"
    assert result["smtp"]["password"] == REDACTED
    assert result["smtp"]["host"] == "smtp.internal"
    assert "smtp-secret" not in repr(result)
    assert "session-token" not in repr(result)


def test_dataclasses_and_models_are_redacted_by_field_name() -> None:
    settings = SmtpSettings(
        host="smtp.internal",
        user="dcm",
        password="smtp-secret",
    )
    wecom = WecomSettings(
        mode="group_robot",
        webhook_url="https://qyapi.weixin.qq.com/send?key=wecom-secret",
    )

    assert redact(settings)["password"] == REDACTED
    assert "smtp-secret" not in repr(redact(settings))
    assert redact(wecom)["webhook_url"] == REDACTED
    assert "wecom-secret" not in repr(redact(wecom))


def test_secretstr_never_yields_its_plaintext() -> None:
    assert redact(SecretStr("top-secret")) == REDACTED
    assert redact({"anything": SecretStr("top-secret")}) == {
        "anything": REDACTED
    }
    assert "top-secret" not in repr(redact([SecretStr("top-secret")]))


def test_dsn_userinfo_and_query_are_dropped() -> None:
    dsn = "postgresql+asyncpg://dcm:hunter2@timescaledb:5432/dcm"

    assert redact_url(dsn) == (
        "postgresql+asyncpg://timescaledb:5432/dcm"
    )
    assert "hunter2" not in redact_url(dsn)

    webhook = "https://qyapi.weixin.qq.com/cgi-bin/send?key=wecom-secret"
    assert redact_url(webhook) == (
        f"https://qyapi.weixin.qq.com/cgi-bin/send?key={REDACTED}"
    )


def test_url_redaction_keeps_harmless_pagination() -> None:
    assert redact_url("https://api.internal/items?page=2&token=abc") == (
        f"https://api.internal/items?page=2&token={REDACTED}"
    )


def test_exceptions_are_reduced_to_a_safe_classification() -> None:
    error = ConnectionError(
        "could not connect to "
        "postgresql://dcm:hunter2@timescaledb:5432/dcm"
    )

    rendered = redact(error)

    assert rendered.startswith("ConnectionError:")
    assert "hunter2" not in rendered


def test_bytes_are_summarised_rather_than_rendered() -> None:
    assert redact(b"raw-credential-bytes") == "<20 bytes>"


def test_recursion_and_width_are_bounded() -> None:
    deep: dict[str, object] = {"level": 0}
    cursor = deep
    for index in range(1, 20):
        child: dict[str, object] = {"level": index}
        cursor["child"] = child
        cursor = child

    rendered = redact(deep)
    text = repr(rendered)

    assert "[TRUNCATED]" in text
    assert redact(list(range(500)))[-1] == "[TRUNCATED]"


@pytest.mark.parametrize(
    ("message", "leaked"),
    [
        (
            "connecting to postgresql://dcm:hunter2@db:5432/dcm",
            "hunter2",
        ),
        ("authorization: Bearer abc.def.ghi", "abc.def.ghi"),
        ("login failed password=hunter2 user=tong", "hunter2"),
        ("posting to https://hook/send?key=wecom-secret", "wecom-secret"),
        ("app_secret: sms-secret", "sms-secret"),
        ("token=session-token", "session-token"),
    ],
)
def test_preformatted_messages_are_scrubbed(
    message: str,
    leaked: str,
) -> None:
    # Third-party libraries hand us strings that already contain the value,
    # which structured redaction cannot reach.
    assert leaked not in _redact_log_message(message)


def test_websocket_query_redaction_still_applies() -> None:
    scrubbed = _redact_log_message(
        'WebSocket /api/v1/ws?token=abc "GET"'
    )

    assert "abc" not in scrubbed
    assert "[REDACTED_QUERY]" in scrubbed


def test_diagnostic_fields_survive_redaction() -> None:
    payload = {
        "guid": "alarm-1",
        "channel": "sms",
        "attempt": 3,
        "cost_ms": 120,
        "error": "timeout",
        "level": 1,
    }

    # Over-redaction makes logs useless, which is its own failure mode.
    assert redact(payload) == payload


def test_already_redacted_values_are_not_re_wrapped() -> None:
    once = _redact_log_message("password=hunter2")

    assert _redact_log_message(once) == once
