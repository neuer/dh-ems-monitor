from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr

from app.core.credentials import CredentialCipher
from app.worker.notifications import (
    AdapterConfigError,
    FakeChannelAdapter,
    HttpxJsonTransport,
    NotificationAdapterFactory,
    NotificationInputError,
    Receiver,
    SendResult,
    SmsAdapter,
    SmsConfig,
    SmtpAdapter,
    SmtpConfig,
    SmtpSslSender,
    VoiceAdapter,
    VoiceConfig,
    WecomAdapter,
    WecomConfig,
)

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]


class FakeRedis:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.values: list[tuple[str, str]] = []

    async def lpush(self, key: str, value: str) -> int:
        if self.fail:
            raise RuntimeError("redis unavailable with secret payload")
        self.values.insert(0, (key, value))
        return len(self.values)


@pytest.mark.asyncio
async def test_fake_adapter_pushes_one_exact_record_per_receiver() -> None:
    redis = FakeRedis()
    adapter = FakeChannelAdapter(channel="sms", redis=redis)

    result = await adapter.send(
        "alarm",
        [
            Receiver(name="A", phone="13800000001"),
            Receiver(name="B", phone="13800000002"),
        ],
        "一级告警\nA区温度过高",
        "delivery-3",
    )

    assert isinstance(result, SendResult)
    assert result.ok is True
    assert result.detail == "fake"
    assert result.cost_ms >= 0
    assert sorted(
        (
            json.loads(value)
            for key, value in redis.values
            if key == "fake_outbox"
        ),
        key=lambda item: item["receiver"],
    ) == [
        {
            "channel": "sms",
            "receiver": "13800000001",
            "text": "一级告警\nA区温度过高",
            "kind": "alarm",
            "delivery_id": "delivery-3",
        },
        {
            "channel": "sms",
            "receiver": "13800000002",
            "text": "一级告警\nA区温度过高",
            "kind": "alarm",
            "delivery_id": "delivery-3",
        },
    ]
    assert all(
        value == json.dumps(
            json.loads(value),
            ensure_ascii=False,
            separators=(",", ":"),
        )
        for _, value in redis.values
    )


@pytest.mark.asyncio
async def test_fake_adapter_rejects_links_and_missing_channel_contact() -> None:
    adapter = FakeChannelAdapter(channel="email", redis=FakeRedis())

    with pytest.raises(NotificationInputError):
        await adapter.send(
            "alarm",
            [Receiver(name="A", email="ops@example.com")],
            "打开 https://example.com 处置",
        )
    with pytest.raises(NotificationInputError):
        await adapter.send(
            "alarm",
            [Receiver(name="A", phone="13800000001")],
            "无邮箱",
        )
    with pytest.raises(NotificationInputError):
        await adapter.send(
            "unknown",
            [Receiver(name="A", email="ops@example.com")],
            "消息",
        )


@pytest.mark.asyncio
async def test_fake_adapter_returns_redacted_failure_detail() -> None:
    adapter = FakeChannelAdapter(channel="sms", redis=FakeRedis(fail=True))

    result = await adapter.send(
        "alarm",
        [Receiver(name="A", phone="13800000001")],
        "secret body",
    )

    assert result.ok is False
    assert result.detail == "fake_outbox_unavailable"
    assert "secret" not in repr(result)
    assert "13800000001" not in repr(result)


@pytest.mark.asyncio
async def test_wecom_group_robot_payload_and_strict_success_contract() -> None:
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"errcode": 0, "errmsg": "ok"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    transport = HttpxJsonTransport(client=client)
    adapter = WecomAdapter(
        config=WecomConfig(
            webhook_url=SecretStr(
                "https://qyapi.weixin.qq.com/cgi-bin/webhook/send"
                "?key=wecom-secret"
            )
        ),
        transport=transport,
    )

    result = await adapter.send(
        "alarm",
        [
            Receiver(name="A", wecom_account="tong"),
            Receiver(name="B", wecom_account="viewer1"),
        ],
        "一级告警",
    )

    await client.aclose()
    assert result.ok is True
    assert result.detail == "accepted"
    assert len(requests) == 1
    assert str(requests[0].url).endswith("key=wecom-secret")
    assert json.loads(requests[0].content) == {
        "msgtype": "text",
        "text": {
            "content": "一级告警",
            "mentioned_list": ["tong", "viewer1"],
        },
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (httpx.Response(200, json={"errcode": 93000}), "rejected"),
        (httpx.Response(502, json={"errcode": 0}), "http_error"),
        (httpx.Response(200, content=b"not-json"), "invalid_response"),
        (
            httpx.Response(
                200,
                content=b'{"errcode":0,"errcode":1}',
            ),
            "invalid_response",
        ),
        (
            httpx.Response(
                200,
                content=b"[" * 1_200 + b"]" * 1_200,
            ),
            "invalid_response",
        ),
    ],
)
async def test_wecom_failures_never_expose_response_or_webhook(
    response: httpx.Response,
    expected: str,
) -> None:
    async def handler(_request: httpx.Request) -> httpx.Response:
        return response

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = WecomAdapter(
        config=WecomConfig(
            webhook_url=SecretStr(
                "https://qyapi.weixin.qq.com/cgi-bin/webhook/send"
                "?key=never-expose"
            )
        ),
        transport=HttpxJsonTransport(client=client),
    )

    result = await adapter.send(
        "alarm",
        [Receiver(name="A", wecom_account="tong")],
        "secret body",
    )

    await client.aclose()
    assert result == SendResult(
        ok=False,
        detail=expected,
        cost_ms=result.cost_ms,
    )
    assert "never-expose" not in repr(result)
    assert "secret body" not in repr(result)


@pytest.mark.asyncio
async def test_sms_posts_placeholder_contract_to_exact_endpoint() -> None:
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"code": 0, "msg_id": "msg-7"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    adapter = SmsAdapter(
        config=SmsConfig(
            base_url="http://sms.internal:8080",
            app_key="dcm-app",
            app_secret=SecretStr("sms-secret"),
        ),
        transport=HttpxJsonTransport(client=client),
    )

    result = await adapter.send(
        "test",
        [
            Receiver(name="A", phone="13800000001"),
            Receiver(name="B", phone="13800000002"),
        ],
        "测试通知",
        "delivery-7",
    )

    await client.aclose()
    assert result.ok is True
    assert result.detail == "accepted"
    assert str(requests[0].url) == "http://sms.internal:8080/api/send"
    assert json.loads(requests[0].content) == {
        "phones": ["13800000001", "13800000002"],
        "content": "测试通知",
        "app_key": "dcm-app",
        "sign": "sms-secret",
        # Provider idempotency key; the flag stays False until M0 confirms
        # the real contract honours it (issue #57).
        "seq_no": "delivery-7",
    }
    assert adapter.idempotent is False


@dataclass
class CapturingSmtpSender:
    messages: list[EmailMessage] = field(default_factory=list)
    configs: list[SmtpConfig] = field(default_factory=list)
    fail: bool = False

    async def send(
        self,
        config: SmtpConfig,
        messages: list[EmailMessage],
    ) -> None:
        self.configs.append(config)
        self.messages.extend(messages)
        if self.fail:
            raise RuntimeError(
                "smtp://ops:mail-secret@smtp.internal recipient secret"
            )


@pytest.mark.asyncio
async def test_smtp_builds_plaintext_message_per_receiver() -> None:
    sender = CapturingSmtpSender()
    config = SmtpConfig(
        host="smtp.internal",
        port=465,
        user="ops",
        password=SecretStr("mail-secret"),
        from_address="dcm@example.com",
    )
    adapter = SmtpAdapter(config=config, sender=sender)

    result = await adapter.send(
        "recover",
        [
            Receiver(name="A", email="a@example.com"),
            Receiver(name="B", email="b@example.com"),
        ],
        "告警已恢复",
    )

    assert result.ok is True
    assert len(sender.messages) == 2
    assert [message["To"] for message in sender.messages] == [
        "a@example.com",
        "b@example.com",
    ]
    assert {message.get_content().strip() for message in sender.messages} == {
        "告警已恢复"
    }
    assert all(
        message.get_content_type() == "text/plain"
        for message in sender.messages
    )
    assert "mail-secret" not in repr(sender.configs)


@pytest.mark.asyncio
async def test_smtp_failure_is_classified_without_exception_content() -> None:
    adapter = SmtpAdapter(
        config=SmtpConfig(
            host="smtp.internal",
            port=465,
            user="ops",
            password=SecretStr("mail-secret"),
            from_address="dcm@example.com",
        ),
        sender=CapturingSmtpSender(fail=True),
    )

    result = await adapter.send(
        "alarm",
        [Receiver(name="A", email="a@example.com")],
        "secret body",
    )

    assert result.ok is False
    assert result.detail == "smtp_unavailable"
    assert "mail-secret" not in repr(result)
    assert "a@example.com" not in repr(result)


@pytest.mark.asyncio
async def test_default_smtp_sender_uses_implicit_tls_and_authentication(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, Any]] = []

    class FakeSmtpSsl:
        def __init__(
            self,
            host: str,
            port: int,
            *,
            timeout: int,
            context: Any,
        ) -> None:
            calls.append(
                (
                    "connect",
                    {
                        "host": host,
                        "port": port,
                        "timeout": timeout,
                        "context": context,
                    },
                )
            )

        def __enter__(self) -> FakeSmtpSsl:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def login(self, user: str, password: str) -> None:
            calls.append(("login", (user, password)))

        def send_message(self, message: EmailMessage) -> None:
            calls.append(("message", message))

    monkeypatch.setattr(
        "app.worker.notifications.smtplib.SMTP_SSL",
        FakeSmtpSsl,
    )
    config = SmtpConfig(
        host="smtp.internal",
        port=465,
        user="ops",
        password=SecretStr("mail-secret"),
        from_address="dcm@example.com",
    )
    message = EmailMessage()
    message["To"] = "ops@example.com"
    message.set_content("probe")

    await SmtpSslSender().send(config, [message])

    assert calls[0][0] == "connect"
    connect = calls[0][1]
    assert connect["host"] == "smtp.internal"
    assert connect["port"] == 465
    assert connect["timeout"] == 10
    assert connect["context"].verify_mode.name == "CERT_REQUIRED"
    assert connect["context"].check_hostname is True
    assert calls[1] == ("login", ("ops", "mail-secret"))
    assert calls[2] == ("message", message)


@pytest.mark.asyncio
async def test_voice_none_degrades_to_sms_and_marks_detail() -> None:
    redis = FakeRedis()
    voice = VoiceAdapter(
        config=VoiceConfig(provider="none", fallback="sms"),
        sms=FakeChannelAdapter(channel="sms", redis=redis),
    )

    result = await voice.send(
        "alarm",
        [Receiver(name="A", phone="13800000001")],
        "一级告警",
    )

    assert result.ok is True
    assert result.detail == "fallback:sms;fake"
    assert json.loads(redis.values[0][1])["channel"] == "sms"


class FakeResult:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def mappings(self) -> FakeResult:
        return self

    def all(self) -> list[dict[str, Any]]:
        return self._rows


class FakeSession:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.statements: list[str] = []

    async def execute(self, statement: object) -> FakeResult:
        self.statements.append(str(statement))
        return FakeResult(self.rows)


class FakeDatabase:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.session_instance = FakeSession(rows)

    @asynccontextmanager
    async def session(self) -> AsyncIterator[FakeSession]:
        yield self.session_instance


def encrypted_settings_rows(
    cipher: CredentialCipher,
) -> list[dict[str, Any]]:
    return [
        {
            "key": "wecom",
            "value": {
                "mode": "group_robot",
                "webhook_url": cipher.encrypt(
                    SecretStr(
                        "https://qyapi.weixin.qq.com/cgi-bin/webhook/send"
                        "?key=wecom-secret"
                    )
                ),
            },
        },
        {
            "key": "smtp",
            "value": {
                "host": "smtp.internal",
                "port": 465,
                "user": "ops",
                "password_enc": cipher.encrypt(
                    SecretStr("mail-secret")
                ),
                "from": "dcm@example.com",
            },
        },
        {
            "key": "sms",
            "value": {
                "base_url": "http://sms.internal:8080",
                "app_key": "dcm-app",
                "app_secret_enc": cipher.encrypt(
                    SecretStr("sms-secret")
                ),
            },
        },
        {
            "key": "voice",
            "value": {"provider": "none", "fallback": "sms"},
        },
    ]


@pytest.mark.asyncio
async def test_real_factory_loads_exact_encrypted_settings() -> None:
    cipher = CredentialCipher(
        SecretStr(Fernet.generate_key().decode("ascii"))
    )
    database = FakeDatabase(encrypted_settings_rows(cipher))
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                200, json={"errcode": 0, "code": 0, "msg_id": "1"}
            )
        )
    )

    adapters = await NotificationAdapterFactory(
        mode="real",
        redis=FakeRedis(),
        database=database,
        cipher=cipher,
        http_transport=HttpxJsonTransport(client=client),
        smtp_sender=CapturingSmtpSender(),
    ).load()

    await client.aclose()
    assert isinstance(adapters["wecom"], WecomAdapter)
    assert isinstance(adapters["sms"], SmsAdapter)
    assert isinstance(adapters["email"], SmtpAdapter)
    assert isinstance(adapters["voice"], VoiceAdapter)
    assert len(database.session_instance.statements) == 1
    assert "FROM app_settings" in database.session_instance.statements[0]
    assert "wecom-secret" not in repr(adapters)
    assert "sms-secret" not in repr(adapters)
    assert "mail-secret" not in repr(adapters)


@pytest.mark.asyncio
async def test_fake_factory_never_reads_or_decrypts_real_configuration() -> None:
    class NoDatabase:
        def session(self) -> None:
            raise AssertionError("fake mode must not read app_settings")

    adapters = await NotificationAdapterFactory(
        mode="fake",
        redis=FakeRedis(),
        database=NoDatabase(),
        cipher=None,
    ).load()

    assert isinstance(adapters["wecom"], FakeChannelAdapter)
    assert isinstance(adapters["sms"], FakeChannelAdapter)
    assert isinstance(adapters["email"], FakeChannelAdapter)
    assert isinstance(adapters["voice"], VoiceAdapter)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mutate",
    [
        lambda rows: rows[:-1],
        lambda rows: [*rows, rows[0]],
        lambda rows: [
            {"key": "wecom", "value": {"mode": "application"}},
            *rows[1:],
        ],
        lambda rows: [
            {
                "key": "wecom",
                "value": {
                    "mode": "group_robot",
                    "webhook_url": "not-encrypted",
                },
            },
            *rows[1:],
        ],
        lambda rows: [
            *rows[:3],
            {
                "key": "voice",
                "value": {"provider": "none", "fallback": "email"},
            },
        ],
    ],
)
async def test_real_factory_fails_closed_on_invalid_settings(
    mutate: Any,
) -> None:
    cipher = CredentialCipher(
        SecretStr(Fernet.generate_key().decode("ascii"))
    )

    with pytest.raises(AdapterConfigError) as captured:
        await NotificationAdapterFactory(
            mode="real",
            redis=FakeRedis(),
            database=FakeDatabase(
                mutate(encrypted_settings_rows(cipher))
            ),
            cipher=cipher,
        ).load()

    assert "not-encrypted" not in str(captured.value)
    assert "wecom-secret" not in str(captured.value)


def test_wecom_and_sms_urls_are_restricted_and_secrets_are_hidden() -> None:
    config = WecomConfig(
        webhook_url=SecretStr(
            "https://qyapi.weixin.qq.com/cgi-bin/webhook/send"
            "?key=never-in-repr"
        )
    )
    assert "never-in-repr" not in repr(config)

    for value in (
        "http://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=x",
        "https://evil.example/cgi-bin/webhook/send?key=x",
        "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=x&next=y",
    ):
        with pytest.raises(AdapterConfigError):
            WecomConfig(webhook_url=SecretStr(value))

    for value in (
        "ftp://sms.internal",
        "http://user:pass@sms.internal",
        "http://sms.internal?secret=x",
    ):
        with pytest.raises(AdapterConfigError):
            SmsConfig(
                base_url=value,
                app_key="app",
                app_secret=SecretStr("secret"),
            )


def test_notification_flow_can_persist_adapter_detail() -> None:
    schema = (REPOSITORY_ROOT / "schema.sql").read_text(
        encoding="utf-8"
    )
    migration = (
        REPOSITORY_ROOT
        / "deploy/migrations/007_notification_adapter_detail.sql"
    ).read_text(encoding="utf-8")

    assert "detail     text" in schema
    assert "ADD COLUMN IF NOT EXISTS detail text" in migration
