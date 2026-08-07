from __future__ import annotations

import asyncio
import json
import logging
import re
import smtplib
import ssl
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import parseaddr
from typing import Any, Literal, Protocol, cast
from urllib.parse import parse_qsl, urlsplit

import httpx
from pydantic import SecretStr
from sqlalchemy import text

from app.core.credentials import CredentialCipher, CredentialError


LOGGER = logging.getLogger(__name__)

Channel = Literal["voice", "sms", "wecom", "email"]
NotificationKind = Literal[
    "alarm",
    "remind",
    "recover",
    "storm_summary",
    "selfmon",
    "test",
]
NotifyMode = Literal["fake", "real"]

_CHANNELS = frozenset({"voice", "sms", "wecom", "email"})
_KINDS = frozenset(
    {
        "alarm",
        "remind",
        "recover",
        "storm_summary",
        "selfmon",
        "test",
    }
)
_LINK = re.compile(r"(?i)(?:https?://|www\.)")
_PHONE = re.compile(r"^\+?[0-9]{6,32}$")
_WECOM_ACCOUNT = re.compile(r"^[A-Za-z0-9_.@-]{1,64}$")
_MAX_RECEIVERS = 100
_MAX_TEXT_LENGTH = 4096
_MAX_RESPONSE_BYTES = 64 * 1024


class NotificationInputError(ValueError):
    """An outbound notification is unsafe or incomplete."""


class AdapterConfigError(RuntimeError):
    """A notification adapter cannot be constructed safely."""


class _TransportError(RuntimeError):
    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


@dataclass(frozen=True, slots=True)
class Receiver:
    name: str
    phone: str | None = field(default=None, repr=False)
    email: str | None = field(default=None, repr=False)
    wecom_account: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not _clean_text(self.name, maximum=128):
            raise NotificationInputError("receiver name is invalid")
        if self.phone is not None and not _PHONE.fullmatch(self.phone):
            raise NotificationInputError("receiver phone is invalid")
        if self.email is not None and not _is_email(self.email):
            raise NotificationInputError("receiver email is invalid")
        if (
            self.wecom_account is not None
            and not _WECOM_ACCOUNT.fullmatch(self.wecom_account)
        ):
            raise NotificationInputError(
                "receiver wecom account is invalid"
            )

    def contact_for(self, channel: Channel) -> str | None:
        if channel in {"voice", "sms"}:
            return self.phone
        if channel == "email":
            return self.email
        return self.wecom_account


@dataclass(frozen=True, slots=True)
class SendResult:
    ok: bool
    detail: str
    cost_ms: int


class NotificationAdapter(Protocol):
    async def send(
        self,
        kind: str,
        receivers: list[Receiver],
        text: str,
        delivery_id: str = "",
    ) -> SendResult: ...

    @property
    def idempotent(self) -> bool:
        """True when the provider deduplicates on the delivery id.

        Only an idempotent channel may be retried after an indeterminate
        outcome; anything else risks a second SMS or a second phone call
        (issue #57).
        """
        ...


class JsonTransport(Protocol):
    async def post(
        self,
        url: SecretStr | str,
        payload: Mapping[str, Any],
    ) -> HttpReply: ...


@dataclass(frozen=True, slots=True)
class HttpReply:
    status_code: int
    payload: Mapping[str, Any]


class HttpxJsonTransport:
    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        timeout_s: float = 10.0,
    ) -> None:
        if not 0 < timeout_s <= 30:
            raise ValueError("timeout_s must be between 0 and 30")
        self._owned = client is None
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_s),
            follow_redirects=False,
            trust_env=False,
        )

    async def post(
        self,
        url: SecretStr | str,
        payload: Mapping[str, Any],
    ) -> HttpReply:
        raw_url = (
            url.get_secret_value()
            if isinstance(url, SecretStr)
            else url
        )
        try:
            async with self._client.stream(
                "POST",
                raw_url,
                json=dict(payload),
            ) as response:
                content = bytearray()
                async for chunk in response.aiter_bytes():
                    content.extend(chunk)
                    if len(content) > _MAX_RESPONSE_BYTES:
                        raise _TransportError("response_too_large")
        except _TransportError:
            raise
        except httpx.HTTPError as exc:
            raise _TransportError("network_error") from exc

        try:
            decoded = _strict_json_loads(bytes(content))
        except (
            RecursionError,
            TypeError,
            ValueError,
            UnicodeDecodeError,
        ) as exc:
            raise _TransportError("invalid_response") from exc
        if not isinstance(decoded, dict):
            raise _TransportError("invalid_response")
        return HttpReply(
            status_code=response.status_code,
            payload=cast(dict[str, Any], decoded),
        )

    async def aclose(self) -> None:
        if self._owned:
            await self._client.aclose()


@dataclass(frozen=True, slots=True)
class WecomConfig:
    webhook_url: SecretStr

    def __post_init__(self) -> None:
        raw = self.webhook_url.get_secret_value()
        try:
            parsed = urlsplit(raw)
            query = parse_qsl(
                parsed.query,
                keep_blank_values=True,
                strict_parsing=True,
            )
            port = parsed.port
        except ValueError as exc:
            raise AdapterConfigError(
                "wecom webhook_url is invalid"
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
            or not _clean_text(query[0][1], maximum=256)
        ):
            raise AdapterConfigError("wecom webhook_url is invalid")


@dataclass(frozen=True, slots=True)
class SmsConfig:
    base_url: str
    app_key: str
    app_secret: SecretStr

    def __post_init__(self) -> None:
        _validate_base_url(self.base_url, name="sms base_url")
        if not _clean_text(self.app_key, maximum=256):
            raise AdapterConfigError("sms app_key is invalid")
        if not _clean_text(
            self.app_secret.get_secret_value(),
            maximum=4096,
        ):
            raise AdapterConfigError("sms app_secret is invalid")


@dataclass(frozen=True, slots=True)
class SmtpConfig:
    host: str
    port: int
    user: str
    password: SecretStr
    from_address: str

    def __post_init__(self) -> None:
        if not _clean_text(self.host, maximum=253) or any(
            character in self.host for character in "/:@"
        ):
            raise AdapterConfigError("smtp host is invalid")
        if (
            isinstance(self.port, bool)
            or not isinstance(self.port, int)
            or not 1 <= self.port <= 65535
        ):
            raise AdapterConfigError("smtp port is invalid")
        if not _clean_text(self.user, maximum=256):
            raise AdapterConfigError("smtp user is invalid")
        if not _clean_text(
            self.password.get_secret_value(),
            maximum=4096,
        ):
            raise AdapterConfigError("smtp password is invalid")
        if not _is_email(self.from_address):
            raise AdapterConfigError("smtp from address is invalid")
        # Issue #13: block metadata / loopback SMTP targets.
        _reject_sensitive_hostname(self.host, name="smtp host")


@dataclass(frozen=True, slots=True)
class VoiceConfig:
    provider: str
    fallback: str

    def __post_init__(self) -> None:
        if self.provider != "none" or self.fallback != "sms":
            raise AdapterConfigError(
                "voice provider is unsupported"
            )


class FakeChannelAdapter:
    def __init__(self, *, channel: Channel, redis: Any) -> None:
        if channel not in _CHANNELS:
            raise ValueError("unsupported notification channel")
        self.channel = channel
        self._redis = redis

    @property
    def idempotent(self) -> bool:
        # The dev outbox is keyed by delivery id, so a resend collapses.
        return True

    async def send(
        self,
        kind: str,
        receivers: list[Receiver],
        text: str,
        delivery_id: str = "",
    ) -> SendResult:
        started = time.monotonic_ns()
        contacts = _validate_notification(
            channel=self.channel,
            kind=kind,
            receivers=receivers,
            text=text,
        )
        try:
            for contact in contacts:
                payload = json.dumps(
                    {
                        "channel": self.channel,
                        "receiver": contact,
                        "text": text,
                        "kind": kind,
                        "delivery_id": delivery_id,
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                await self._redis.lpush("fake_outbox", payload)
        except Exception:
            LOGGER.warning(
                "fake notification enqueue failed channel=%s kind=%s "
                "receiver_count=%d",
                self.channel,
                kind,
                len(contacts),
            )
            return _result(
                started,
                ok=False,
                detail="fake_outbox_unavailable",
            )
        LOGGER.info(
            "fake notification queued channel=%s kind=%s "
            "receiver_count=%d",
            self.channel,
            kind,
            len(contacts),
        )
        return _result(started, ok=True, detail="fake")


class WecomAdapter:
    def __init__(
        self,
        *,
        config: WecomConfig,
        transport: JsonTransport,
    ) -> None:
        self._config = config
        self._transport = transport

    @property
    def idempotent(self) -> bool:
        # The group-robot webhook has no idempotency key: a resend is a second
        # message in the chat.
        return False

    async def send(
        self,
        kind: str,
        receivers: list[Receiver],
        text: str,
        delivery_id: str = "",
    ) -> SendResult:
        started = time.monotonic_ns()
        contacts = _validate_notification(
            channel="wecom",
            kind=kind,
            receivers=receivers,
            text=text,
        )
        try:
            reply = await self._transport.post(
                self._config.webhook_url,
                {
                    "msgtype": "text",
                    "text": {
                        "content": text,
                        "mentioned_list": contacts,
                    },
                },
            )
        except _TransportError as exc:
            return _result(started, ok=False, detail=exc.detail)
        if not 200 <= reply.status_code < 300:
            return _result(started, ok=False, detail="http_error")
        error_code = reply.payload.get("errcode")
        if (
            isinstance(error_code, bool)
            or not isinstance(error_code, int)
        ):
            return _result(
                started,
                ok=False,
                detail="invalid_response",
            )
        if error_code != 0:
            return _result(started, ok=False, detail="rejected")
        return _result(started, ok=True, detail="accepted")


class SmsAdapter:
    def __init__(
        self,
        *,
        config: SmsConfig,
        transport: JsonTransport,
    ) -> None:
        self._config = config
        self._transport = transport

    @property
    def idempotent(self) -> bool:
        # seq_no is sent so the wiring is ready, but the placeholder provider
        # contract (DEC-041) is unconfirmed until M0. Claiming idempotence we
        # have not verified would license duplicate texts.
        return False

    async def send(
        self,
        kind: str,
        receivers: list[Receiver],
        text: str,
        delivery_id: str = "",
    ) -> SendResult:
        started = time.monotonic_ns()
        contacts = _validate_notification(
            channel="sms",
            kind=kind,
            receivers=receivers,
            text=text,
        )
        try:
            reply = await self._transport.post(
                f"{self._config.base_url.rstrip('/')}/api/send",
                {
                    "phones": contacts,
                    "content": text,
                    "app_key": self._config.app_key,
                    "sign": self._config.app_secret.get_secret_value(),
                    # Provider-side idempotency key; a resend of the same
                    # delivery must not become a second SMS (issue #57).
                    "seq_no": delivery_id,
                },
            )
        except _TransportError as exc:
            return _result(started, ok=False, detail=exc.detail)
        if not 200 <= reply.status_code < 300:
            return _result(started, ok=False, detail="http_error")
        code = reply.payload.get("code")
        message_id = reply.payload.get("msg_id")
        if (
            isinstance(code, bool)
            or not isinstance(code, int)
            or not isinstance(message_id, str)
        ):
            return _result(
                started,
                ok=False,
                detail="invalid_response",
            )
        if code != 0 or not _clean_text(message_id, maximum=512):
            return _result(started, ok=False, detail="rejected")
        return _result(started, ok=True, detail="accepted")


class SmtpSender(Protocol):
    async def send(
        self,
        config: SmtpConfig,
        messages: list[EmailMessage],
    ) -> None: ...


class SmtpSslSender:
    async def send(
        self,
        config: SmtpConfig,
        messages: list[EmailMessage],
    ) -> None:
        await asyncio.to_thread(self._send_sync, config, messages)

    @staticmethod
    def _send_sync(
        config: SmtpConfig,
        messages: list[EmailMessage],
    ) -> None:
        context = ssl.create_default_context()
        with smtplib.SMTP_SSL(
            config.host,
            config.port,
            timeout=10,
            context=context,
        ) as client:
            client.login(
                config.user,
                config.password.get_secret_value(),
            )
            for message in messages:
                client.send_message(message)


class SmtpAdapter:
    def __init__(
        self,
        *,
        config: SmtpConfig,
        sender: SmtpSender | None = None,
    ) -> None:
        self._config = config
        self._sender = sender or SmtpSslSender()

    @property
    def idempotent(self) -> bool:
        # SMTP has no delivery-level deduplication.
        return False

    async def send(
        self,
        kind: str,
        receivers: list[Receiver],
        text: str,
        delivery_id: str = "",
    ) -> SendResult:
        started = time.monotonic_ns()
        contacts = _validate_notification(
            channel="email",
            kind=kind,
            receivers=receivers,
            text=text,
        )
        messages: list[EmailMessage] = []
        for contact in contacts:
            message = EmailMessage()
            message["Subject"] = "[动环监控] 通知"
            message["From"] = self._config.from_address
            message["To"] = contact
            message.set_content(text, subtype="plain", charset="utf-8")
            messages.append(message)
        try:
            await self._sender.send(self._config, messages)
        except Exception:
            LOGGER.warning(
                "smtp notification failed kind=%s receiver_count=%d",
                kind,
                len(contacts),
            )
            return _result(
                started,
                ok=False,
                detail="smtp_unavailable",
            )
        return _result(started, ok=True, detail="accepted")


class VoiceAdapter:
    def __init__(
        self,
        *,
        config: VoiceConfig,
        sms: NotificationAdapter,
    ) -> None:
        self._config = config
        self._sms = sms

    @property
    def idempotent(self) -> bool:
        # A duplicate voice call is the most disruptive repeat of all.
        return False

    async def send(
        self,
        kind: str,
        receivers: list[Receiver],
        text: str,
        delivery_id: str = "",
    ) -> SendResult:
        result = await self._sms.send(
            kind,
            receivers,
            text,
            delivery_id,
        )
        return SendResult(
            ok=result.ok,
            detail=f"fallback:sms;{result.detail}",
            cost_ms=result.cost_ms,
        )


class NotificationAdapters(Mapping[str, NotificationAdapter]):
    def __init__(
        self,
        adapters: Mapping[str, NotificationAdapter],
        *,
        owned_transport: HttpxJsonTransport | None = None,
    ) -> None:
        if set(adapters) != _CHANNELS:
            raise ValueError("all notification channels are required")
        self._adapters = dict(adapters)
        self._owned_transport = owned_transport

    def __getitem__(self, key: str) -> NotificationAdapter:
        return self._adapters[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._adapters)

    def __len__(self) -> int:
        return len(self._adapters)

    def __repr__(self) -> str:
        channels = ",".join(sorted(self._adapters))
        return f"NotificationAdapters(channels={channels})"

    async def aclose(self) -> None:
        if self._owned_transport is not None:
            await self._owned_transport.aclose()


class NotificationAdapterFactory:
    def __init__(
        self,
        *,
        mode: NotifyMode,
        redis: Any,
        database: Any,
        cipher: CredentialCipher | None,
        http_transport: JsonTransport | None = None,
        smtp_sender: SmtpSender | None = None,
    ) -> None:
        if mode not in {"fake", "real"}:
            raise ValueError("unsupported notification mode")
        self._mode = mode
        self._redis = redis
        self._database = database
        self._cipher = cipher
        self._http_transport = http_transport
        self._smtp_sender = smtp_sender

    async def load(self) -> NotificationAdapters:
        if self._mode == "fake":
            sms = FakeChannelAdapter(channel="sms", redis=self._redis)
            return NotificationAdapters(
                {
                    "voice": VoiceAdapter(
                        config=VoiceConfig(
                            provider="none",
                            fallback="sms",
                        ),
                        sms=sms,
                    ),
                    "sms": sms,
                    "wecom": FakeChannelAdapter(
                        channel="wecom",
                        redis=self._redis,
                    ),
                    "email": FakeChannelAdapter(
                        channel="email",
                        redis=self._redis,
                    ),
                }
            )

        if self._cipher is None:
            raise AdapterConfigError(
                "credential cipher is required in real mode"
            )
        stored = await self._load_real_settings()
        try:
            wecom_config = _parse_wecom(
                stored["wecom"],
                self._cipher,
            )
            sms_config = _parse_sms(stored["sms"], self._cipher)
            smtp_config = _parse_smtp(stored["smtp"], self._cipher)
            voice_config = _parse_voice(stored["voice"])
        except (
            AdapterConfigError,
            CredentialError,
            KeyError,
            TypeError,
            ValueError,
        ) as exc:
            raise AdapterConfigError(
                "notification adapter configuration is invalid"
            ) from exc

        owned_transport: HttpxJsonTransport | None = None
        transport = self._http_transport
        if transport is None:
            owned_transport = HttpxJsonTransport()
            transport = owned_transport
        sms = SmsAdapter(config=sms_config, transport=transport)
        return NotificationAdapters(
            {
                "voice": VoiceAdapter(
                    config=voice_config,
                    sms=sms,
                ),
                "sms": sms,
                "wecom": WecomAdapter(
                    config=wecom_config,
                    transport=transport,
                ),
                "email": SmtpAdapter(
                    config=smtp_config,
                    sender=self._smtp_sender,
                ),
            },
            owned_transport=owned_transport,
        )

    async def _load_real_settings(
        self,
    ) -> dict[str, Mapping[str, Any]]:
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    SELECT key, value
                    FROM app_settings
                    WHERE key IN ('wecom', 'smtp', 'sms', 'voice')
                    ORDER BY key
                    """
                )
            )
            rows = result.mappings().all()
        stored: dict[str, Mapping[str, Any]] = {}
        for row in rows:
            key = row.get("key")
            value = row.get("value")
            if (
                not isinstance(key, str)
                or key not in {"wecom", "smtp", "sms", "voice"}
                or key in stored
                or not isinstance(value, dict)
            ):
                raise AdapterConfigError(
                    "notification settings are incomplete"
                )
            stored[key] = value
        if set(stored) != {"wecom", "smtp", "sms", "voice"}:
            raise AdapterConfigError(
                "notification settings are incomplete"
            )
        return stored


def _validate_notification(
    *,
    channel: Channel,
    kind: str,
    receivers: Sequence[Receiver],
    text: str,
) -> list[str]:
    if kind not in _KINDS:
        raise NotificationInputError("notification kind is invalid")
    if (
        not isinstance(text, str)
        or not text.strip()
        or len(text) > _MAX_TEXT_LENGTH
        or "\x00" in text
    ):
        raise NotificationInputError("notification text is invalid")
    if _LINK.search(text):
        raise NotificationInputError(
            "notification text must not contain links"
        )
    if (
        isinstance(receivers, (str, bytes))
        or not 1 <= len(receivers) <= _MAX_RECEIVERS
        or any(not isinstance(item, Receiver) for item in receivers)
    ):
        raise NotificationInputError("notification receivers are invalid")
    contacts: list[str] = []
    seen: set[str] = set()
    for receiver in receivers:
        contact = receiver.contact_for(channel)
        if contact is None:
            raise NotificationInputError(
                f"receiver {channel} contact is missing"
            )
        if contact in seen:
            continue
        seen.add(contact)
        contacts.append(contact)
    return contacts


def _result(
    started_ns: int,
    *,
    ok: bool,
    detail: str,
) -> SendResult:
    elapsed = max(0, (time.monotonic_ns() - started_ns) // 1_000_000)
    return SendResult(ok=ok, detail=detail, cost_ms=elapsed)


def _clean_text(value: object, *, maximum: int) -> bool:
    return (
        isinstance(value, str)
        and bool(value.strip())
        and value == value.strip()
        and "\x00" not in value
        and "\r" not in value
        and "\n" not in value
        and len(value) <= maximum
    )


def _is_email(value: str) -> bool:
    if not _clean_text(value, maximum=320):
        return False
    display_name, address = parseaddr(value)
    return (
        not display_name
        and address == value
        and address.count("@") == 1
        and all(address.split("@"))
    )


def _validate_base_url(value: str, *, name: str) -> None:
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except (TypeError, ValueError) as exc:
        raise AdapterConfigError(f"{name} is invalid") from exc
    if (
        not _clean_text(value, maximum=2048)
        or parsed.scheme not in {"http", "https"}
        or parsed.hostname is None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or port is not None
        and not 1 <= port <= 65535
    ):
        raise AdapterConfigError(f"{name} is invalid")
    # Issue #13: reject metadata / loopback / link-local SMS targets.
    _reject_sensitive_hostname(parsed.hostname, name=name)


def _reject_sensitive_hostname(hostname: str, *, name: str) -> None:
    import ipaddress
    import socket

    try:
        ipaddress.ip_address(hostname)
        candidates = [hostname]
    except ValueError:
        try:
            infos = socket.getaddrinfo(hostname, None)
        except OSError as exc:
            raise AdapterConfigError(f"{name} is invalid") from exc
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
            raise AdapterConfigError(f"{name} is invalid") from exc
        if any(address in network for network in sensitive):
            raise AdapterConfigError(f"{name} targets a blocked network")


def _strict_json_loads(value: bytes) -> Any:
    def reject_constant(_value: str) -> None:
        raise ValueError("non-finite JSON number")

    def object_hook(
        pairs: list[tuple[str, Any]],
    ) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, item in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = item
        return result

    return json.loads(
        value,
        parse_constant=reject_constant,
        object_pairs_hook=object_hook,
    )


def _require_keys(
    value: Mapping[str, Any],
    expected: set[str],
    *,
    name: str,
) -> None:
    if set(value) != expected:
        raise AdapterConfigError(f"{name} is invalid")


def _parse_wecom(
    value: Mapping[str, Any],
    cipher: CredentialCipher,
) -> WecomConfig:
    _require_keys(
        value,
        {"mode", "webhook_url"},
        name="wecom settings",
    )
    if value["mode"] != "group_robot":
        raise AdapterConfigError("wecom mode is unsupported")
    encrypted = value["webhook_url"]
    if not isinstance(encrypted, str):
        raise AdapterConfigError("wecom webhook is invalid")
    return WecomConfig(webhook_url=cipher.decrypt(encrypted))


def _parse_sms(
    value: Mapping[str, Any],
    cipher: CredentialCipher,
) -> SmsConfig:
    _require_keys(
        value,
        {"base_url", "app_key", "app_secret_enc"},
        name="sms settings",
    )
    base_url = value["base_url"]
    app_key = value["app_key"]
    encrypted = value["app_secret_enc"]
    if not all(
        isinstance(item, str)
        for item in (base_url, app_key, encrypted)
    ):
        raise AdapterConfigError("sms settings are invalid")
    return SmsConfig(
        base_url=base_url,
        app_key=app_key,
        app_secret=cipher.decrypt(encrypted),
    )


def _parse_smtp(
    value: Mapping[str, Any],
    cipher: CredentialCipher,
) -> SmtpConfig:
    _require_keys(
        value,
        {"host", "port", "user", "password_enc", "from"},
        name="smtp settings",
    )
    host = value["host"]
    port = value["port"]
    user = value["user"]
    encrypted = value["password_enc"]
    from_address = value["from"]
    if not all(
        isinstance(item, str)
        for item in (host, user, encrypted, from_address)
    ):
        raise AdapterConfigError("smtp settings are invalid")
    return SmtpConfig(
        host=host,
        port=port,
        user=user,
        password=cipher.decrypt(encrypted),
        from_address=from_address,
    )


def _parse_voice(value: Mapping[str, Any]) -> VoiceConfig:
    _require_keys(
        value,
        {"provider", "fallback"},
        name="voice settings",
    )
    provider = value["provider"]
    fallback = value["fallback"]
    if not isinstance(provider, str) or not isinstance(fallback, str):
        raise AdapterConfigError("voice settings are invalid")
    return VoiceConfig(provider=provider, fallback=fallback)
