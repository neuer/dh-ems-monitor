from __future__ import annotations

import asyncio
import hashlib
import hmac
from dataclasses import dataclass

import httpx
import pytest
from pydantic import SecretStr

from app.services.webhook_security import (
    InvalidWebhookTargetError,
    WebhookNetworkPolicy,
    WebhookTargetValidator,
)
from app.worker.webhooks import (
    WebhookHttpSender,
    sign_webhook,
)


@dataclass
class StaticResolver:
    addresses: tuple[str, ...]
    calls: list[tuple[str, int]]

    async def __call__(self, host: str, port: int) -> tuple[str, ...]:
        self.calls.append((host, port))
        return self.addresses


@dataclass(frozen=True)
class NetworkStream:
    address: str
    port: int

    def get_extra_info(self, name: str) -> object:
        assert name == "server_addr"
        return (self.address, self.port)


@pytest.mark.asyncio
async def test_validator_requires_every_a_and_aaaa_inside_allowlist() -> None:
    resolver = StaticResolver(("10.1.2.3", "fd00::5"), [])
    validator = WebhookTargetValidator(resolver=resolver)
    policy = WebhookNetworkPolicy.from_setting(
        {
            "allowed_cidrs": ["10.0.0.0/8", "fd00::/8"],
            "allowed_ports": [8443],
        }
    )

    target = await validator.validate(
        "https://soc.internal:8443/events?source=dcm",
        policy,
    )

    assert resolver.calls == [("soc.internal", 8443)]
    assert target.addresses == ("10.1.2.3", "fd00::5")
    assert target.host == "soc.internal"
    assert target.port == 8443

    resolver.addresses = ("10.1.2.3", "8.8.8.8")
    with pytest.raises(InvalidWebhookTargetError):
        await validator.validate(
            "https://soc.internal:8443/events",
            policy,
        )


@pytest.mark.asyncio
async def test_validator_rejects_broad_special_address_allowance() -> None:
    resolver = StaticResolver(("127.0.0.1",), [])
    validator = WebhookTargetValidator(resolver=resolver)

    with pytest.raises(InvalidWebhookTargetError):
        await validator.validate(
            "http://receiver.internal/events",
            WebhookNetworkPolicy.from_setting(
                {
                    "allowed_cidrs": ["0.0.0.0/0"],
                    "allowed_ports": [80],
                }
            ),
        )

    target = await validator.validate(
        "http://receiver.internal/events",
        WebhookNetworkPolicy.from_setting(
            {
                "allowed_cidrs": ["127.0.0.0/8"],
                "allowed_ports": [80],
            }
        ),
    )
    assert target.addresses == ("127.0.0.1",)


@pytest.mark.asyncio
async def test_validator_bounds_dns_resolution_time() -> None:
    async def blocked(
        _host: str,
        _port: int,
    ) -> tuple[str, ...]:
        await asyncio.Future()
        return ()

    validator = WebhookTargetValidator(
        resolver=blocked,
        resolve_timeout_s=0.01,
    )

    with pytest.raises(InvalidWebhookTargetError):
        await validator.validate(
            "http://blocked.internal/events",
            WebhookNetworkPolicy.from_setting(
                {
                    "allowed_cidrs": ["10.0.0.0/8"],
                    "allowed_ports": [80],
                }
            ),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "ftp://10.0.0.1/events",
        "http://user:pass@10.0.0.1/events",
        "http://10.0.0.1:81/events",
        "http://10.0.0.1:0/events",
        "http://10.0.0.1/events#fragment",
        "http://[::]/events",
    ],
)
async def test_validator_rejects_unsafe_url_shapes(url: str) -> None:
    validator = WebhookTargetValidator(
        resolver=StaticResolver(("10.0.0.1",), [])
    )
    policy = WebhookNetworkPolicy.from_setting(
        {
            "allowed_cidrs": ["10.0.0.0/8"],
            "allowed_ports": [80],
        }
    )

    with pytest.raises(InvalidWebhookTargetError):
        await validator.validate(url, policy)


def test_signature_is_hex_hmac_over_timestamp_dot_raw_body() -> None:
    body = b'{"event":"occur","ts":"2026-07-26T06:00:00Z"}'
    expected = hmac.new(
        b"0123456789abcdef",
        b"1785045600." + body,
        hashlib.sha256,
    ).hexdigest()

    assert sign_webhook(
        SecretStr("0123456789abcdef"),
        1_785_045_600,
        body,
    ) == expected


@pytest.mark.asyncio
async def test_sender_connects_to_validated_ip_and_never_follows_redirects() -> (
    None
):
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            302,
            headers={"location": "http://169.254.169.254/latest"},
            extensions={
                "network_stream": NetworkStream("10.2.3.4", 8443)
            },
        )

    sender = WebhookHttpSender(
        validator=WebhookTargetValidator(
            resolver=StaticResolver(("10.2.3.4",), [])
        ),
        client=httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            follow_redirects=False,
            trust_env=False,
        ),
    )
    body = b'{"event":"test"}'

    result = await sender.send(
        url="https://soc.internal:8443/hook",
        secret=SecretStr("0123456789abcdef"),
        body=body,
        timestamp=1_785_045_600,
        policy=WebhookNetworkPolicy.from_setting(
            {
                "allowed_cidrs": ["10.0.0.0/8"],
                "allowed_ports": [8443],
            }
        ),
    )

    assert result.ok is False
    assert result.http_code == 302
    assert result.detail == "http_3xx"
    assert len(requests) == 1
    assert requests[0].url.host == "10.2.3.4"
    assert requests[0].headers["host"] == "soc.internal:8443"
    assert requests[0].headers["connection"] == "close"
    assert requests[0].headers["x-dcm-timestamp"] == "1785045600"
    assert requests[0].headers["x-dcm-signature"] == sign_webhook(
        SecretStr("0123456789abcdef"),
        1_785_045_600,
        body,
    )
    await sender.aclose()


@pytest.mark.asyncio
async def test_sender_reresolves_every_attempt_and_rejects_dns_rebinding() -> (
    None
):
    resolver = StaticResolver(("10.2.3.4",), [])
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            204,
            extensions={
                "network_stream": NetworkStream("10.2.3.4", 8443)
            },
        )

    sender = WebhookHttpSender(
        validator=WebhookTargetValidator(resolver=resolver),
        client=httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            follow_redirects=False,
            trust_env=False,
        ),
    )
    policy = WebhookNetworkPolicy.from_setting(
        {
            "allowed_cidrs": ["10.0.0.0/8"],
            "allowed_ports": [8443],
        }
    )

    accepted = await sender.send(
        url="http://soc.internal:8443/events",
        secret=SecretStr("0123456789abcdef"),
        body=b'{"event":"occur"}',
        timestamp=1_785_045_600,
        policy=policy,
    )
    resolver.addresses = ("169.254.169.254",)
    rebound = await sender.send(
        url="http://soc.internal:8443/events",
        secret=SecretStr("0123456789abcdef"),
        body=b'{"event":"occur"}',
        timestamp=1_785_045_601,
        policy=policy,
    )

    assert accepted.ok is True
    assert rebound.ok is False
    assert rebound.detail == "target_rejected"
    assert resolver.calls == [
        ("soc.internal", 8443),
        ("soc.internal", 8443),
    ]
    assert len(requests) == 1
    await sender.aclose()


@pytest.mark.asyncio
async def test_sender_rejects_actual_peer_outside_current_resolution() -> None:
    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            204,
            extensions={
                "network_stream": NetworkStream("10.9.9.9", 8443)
            },
        )

    sender = WebhookHttpSender(
        validator=WebhookTargetValidator(
            resolver=StaticResolver(("10.2.3.4",), [])
        ),
        client=httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            follow_redirects=False,
            trust_env=False,
        ),
    )

    result = await sender.send(
        url="http://soc.internal:8443/events",
        secret=SecretStr("0123456789abcdef"),
        body=b'{"event":"occur"}',
        timestamp=1_785_045_600,
        policy=WebhookNetworkPolicy.from_setting(
            {
                "allowed_cidrs": ["10.0.0.0/8"],
                "allowed_ports": [8443],
            }
        ),
    )

    assert result.ok is False
    assert result.detail == "peer_mismatch"
    await sender.aclose()


@pytest.mark.asyncio
async def test_sender_accepts_peer_from_real_httpx_network_stream() -> None:
    async def receive(
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        try:
            await reader.readuntil(b"\r\n\r\n")
            writer.write(
                b"HTTP/1.1 204 No Content\r\n"
                b"Connection: close\r\n\r\n"
            )
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(
        receive,
        host="127.0.0.1",
        port=0,
    )
    socket = server.sockets[0]
    port = socket.getsockname()[1]
    sender = WebhookHttpSender(
        validator=WebhookTargetValidator(),
    )
    try:
        async with server:
            result = await sender.send(
                url=f"http://127.0.0.1:{port}/events",
                secret=SecretStr("0123456789abcdef"),
                body=b'{"event":"test"}',
                timestamp=1_785_045_600,
                policy=WebhookNetworkPolicy.from_setting(
                    {
                        "allowed_cidrs": ["127.0.0.0/8"],
                        "allowed_ports": [port],
                    }
                ),
            )
    finally:
        server.close()
        await server.wait_closed()
        await sender.aclose()

    assert result.ok is True
    assert result.http_code == 204
    assert result.detail == "accepted"
