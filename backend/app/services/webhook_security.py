from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import SplitResult, urlsplit, urlunsplit


class InvalidWebhookTargetError(ValueError):
    """A Webhook target falls outside the configured network boundary."""


Address = ipaddress.IPv4Address | ipaddress.IPv6Address
Network = ipaddress.IPv4Network | ipaddress.IPv6Network
Resolver = Callable[[str, int], Awaitable[Sequence[str]]]

_SENSITIVE_NETWORKS: tuple[Network, ...] = (
    ipaddress.ip_network("169.254.169.254/32"),
    ipaddress.ip_network("100.100.100.200/32"),
    ipaddress.ip_network("fd00:ec2::254/128"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("ff00::/8"),
    ipaddress.ip_network("0.0.0.0/32"),
    ipaddress.ip_network("::/128"),
)


@dataclass(frozen=True, slots=True)
class WebhookNetworkPolicy:
    allowed_cidrs: tuple[Network, ...]
    allowed_ports: tuple[int, ...]

    @classmethod
    def from_setting(
        cls,
        value: Mapping[str, Any],
    ) -> WebhookNetworkPolicy:
        if (
            not isinstance(value, Mapping)
            or set(value) != {"allowed_cidrs", "allowed_ports"}
        ):
            raise InvalidWebhookTargetError(
                "webhook network policy is invalid"
            )
        raw_cidrs = value.get("allowed_cidrs")
        raw_ports = value.get("allowed_ports")
        if (
            not isinstance(raw_cidrs, list)
            or not raw_cidrs
            or any(
                not isinstance(item, str) or not item or len(item) > 64
                for item in raw_cidrs
            )
            or len(set(raw_cidrs)) != len(raw_cidrs)
        ):
            raise InvalidWebhookTargetError(
                "webhook allowed_cidrs is invalid"
            )
        try:
            networks = tuple(
                ipaddress.ip_network(item, strict=True)
                for item in raw_cidrs
            )
        except ValueError as exc:
            raise InvalidWebhookTargetError(
                "webhook allowed_cidrs is invalid"
            ) from exc
        if (
            not isinstance(raw_ports, list)
            or not raw_ports
            or any(
                isinstance(item, bool)
                or not isinstance(item, int)
                or not 1 <= item <= 65_535
                for item in raw_ports
            )
            or len(set(raw_ports)) != len(raw_ports)
        ):
            raise InvalidWebhookTargetError(
                "webhook allowed_ports is invalid"
            )
        return cls(
            allowed_cidrs=networks,
            allowed_ports=tuple(raw_ports),
        )


@dataclass(frozen=True, slots=True)
class ValidatedWebhookTarget:
    url: str
    scheme: str
    host: str
    port: int
    path: str
    query: str
    addresses: tuple[str, ...]

    @property
    def host_header(self) -> str:
        host = (
            f"[{self.host}]"
            if _ip_version(self.host) == 6
            else self.host
        )
        default_port = 443 if self.scheme == "https" else 80
        return host if self.port == default_port else f"{host}:{self.port}"

    def connection_url(self, address: str) -> str:
        parsed_address = _address(address)
        host = (
            f"[{parsed_address.compressed}]"
            if parsed_address.version == 6
            else parsed_address.compressed
        )
        default_port = 443 if self.scheme == "https" else 80
        netloc = host if self.port == default_port else f"{host}:{self.port}"
        return urlunsplit(
            (
                self.scheme,
                netloc,
                self.path,
                self.query,
                "",
            )
        )


class WebhookTargetValidator:
    def __init__(
        self,
        *,
        resolver: Resolver | None = None,
        resolve_timeout_s: float = 5.0,
    ) -> None:
        if (
            isinstance(resolve_timeout_s, bool)
            or not isinstance(resolve_timeout_s, (int, float))
            or not 0 < resolve_timeout_s <= 30
        ):
            raise ValueError("invalid webhook resolver timeout")
        self._resolver = resolver or resolve_all_addresses
        self._resolve_timeout_s = float(resolve_timeout_s)

    async def validate(
        self,
        url: str,
        policy: WebhookNetworkPolicy,
    ) -> ValidatedWebhookTarget:
        parsed, host, port = _parse_url(url)
        if port not in policy.allowed_ports:
            raise InvalidWebhookTargetError(
                "webhook target port is not allowed"
            )
        literal = _try_address(host)
        if literal is None:
            try:
                raw_addresses = await asyncio.wait_for(
                    self._resolver(host, port),
                    timeout=self._resolve_timeout_s,
                )
            except (
                TimeoutError,
                OSError,
                UnicodeError,
                ValueError,
            ) as exc:
                raise InvalidWebhookTargetError(
                    "webhook target cannot be resolved"
                ) from exc
        else:
            raw_addresses = (literal.compressed,)
        addresses = _validated_addresses(
            raw_addresses,
            policy.allowed_cidrs,
        )
        return ValidatedWebhookTarget(
            url=url,
            scheme=parsed.scheme,
            host=host,
            port=port,
            path=parsed.path or "/",
            query=parsed.query,
            addresses=tuple(item.compressed for item in addresses),
        )


async def resolve_all_addresses(
    host: str,
    port: int,
) -> tuple[str, ...]:
    loop = asyncio.get_running_loop()
    records = await loop.getaddrinfo(
        host,
        port,
        family=socket.AF_UNSPEC,
        type=socket.SOCK_STREAM,
        proto=socket.IPPROTO_TCP,
    )
    return tuple(
        str(record[4][0])
        for record in records
        if record[0] in {socket.AF_INET, socket.AF_INET6}
    )


def _parse_url(url: object) -> tuple[SplitResult, str, int]:
    if (
        not isinstance(url, str)
        or not url
        or len(url) > 2_048
        or any(ord(character) < 32 for character in url)
    ):
        raise InvalidWebhookTargetError("webhook target URL is invalid")
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise InvalidWebhookTargetError(
            "webhook target URL is invalid"
        ) from exc
    if (
        parsed.scheme not in {"http", "https"}
        or not host
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        raise InvalidWebhookTargetError("webhook target URL is invalid")
    try:
        normalized_host = host.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise InvalidWebhookTargetError(
            "webhook target hostname is invalid"
        ) from exc
    if (
        not normalized_host
        or len(normalized_host) > 253
        or normalized_host.endswith(".")
    ):
        raise InvalidWebhookTargetError(
            "webhook target hostname is invalid"
        )
    resolved_port = (
        443
        if port is None and parsed.scheme == "https"
        else (80 if port is None else port)
    )
    return parsed, normalized_host, resolved_port


def _validated_addresses(
    raw_addresses: Sequence[str],
    allowed_cidrs: tuple[Network, ...],
) -> tuple[Address, ...]:
    if (
        not isinstance(raw_addresses, Sequence)
        or isinstance(raw_addresses, (str, bytes))
        or not raw_addresses
        or len(raw_addresses) > 64
    ):
        raise InvalidWebhookTargetError(
            "webhook target has no bounded address set"
        )
    parsed: set[Address] = set()
    for raw in raw_addresses:
        if not isinstance(raw, str):
            raise InvalidWebhookTargetError(
                "webhook target address is invalid"
            )
        address = _address(raw)
        if not _allowed(address, allowed_cidrs):
            raise InvalidWebhookTargetError(
                "webhook target address is not allowed"
            )
        parsed.add(address)
    if not parsed:
        raise InvalidWebhookTargetError(
            "webhook target has no usable address"
        )
    return tuple(
        sorted(parsed, key=lambda item: (item.version, int(item)))
    )


def _allowed(
    address: Address,
    allowed_cidrs: tuple[Network, ...],
) -> bool:
    matching = tuple(
        network
        for network in allowed_cidrs
        if network.version == address.version and address in network
    )
    if not matching:
        return False
    sensitive = next(
        (
            network
            for network in _SENSITIVE_NETWORKS
            if network.version == address.version and address in network
        ),
        None,
    )
    if sensitive is None:
        return True
    return any(
        network.subnet_of(sensitive)
        for network in matching
    )


def _address(value: str) -> Address:
    try:
        return ipaddress.ip_address(value)
    except ValueError as exc:
        raise InvalidWebhookTargetError(
            "webhook target address is invalid"
        ) from exc


def _try_address(value: str) -> Address | None:
    try:
        return ipaddress.ip_address(value)
    except ValueError:
        return None


def _ip_version(value: str) -> int | None:
    address = _try_address(value)
    return None if address is None else address.version
