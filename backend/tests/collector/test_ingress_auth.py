"""Issue #55: a dropped EMS session must not downgrade push auth to source IP."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from app.collector.application import create_collector_app
from app.collector.ingress import (
    EmsPushIngress,
    IngressPolicy,
    IngressRejection,
    _parse_policy,
)
from app.core.config import Settings
from app.core.credentials import CredentialCipher


NOW = datetime(2026, 8, 7, 12, 0, tzinfo=UTC)
SECRET = "push-secret-with-at-least-32-bytes!!"

VALID_BODY = {
    "version": "20170714124155",
    "data": {
        "period": int(NOW.timestamp()),
        "page_no": 1,
        "page_size": 1,
        "devices": [],
    },
}


class FakeRedis:
    def __init__(self, session: dict[str, str] | None = None) -> None:
        self.values: dict[str, str] = {}
        self.hashes: dict[str, dict[str, Any]] = {
            "dcm:ems:session": {"generation": "1", **(session or {})}
        }

        self.entries: list[tuple[str, dict[str, str]]] = []
        self.dedup: set[str] = set()

    async def hgetall(self, key: str) -> dict[str, Any]:
        return dict(self.hashes.get(key, {}))

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def set(
        self,
        key: str,
        value: str,
        *,
        nx: bool = False,
        ex: int | None = None,
    ) -> bool | None:
        if nx and key in self.values:
            return None
        self.values[key] = value
        return True

    async def hset(self, key: str, *, mapping: dict[str, Any]) -> int:
        self.hashes.setdefault(key, {}).update(mapping)
        return len(mapping)

    async def hincrby(self, key: str, field: str, amount: int) -> int:
        target = self.hashes.setdefault(key, {})
        target[field] = int(target.get(field, 0)) + amount
        return target[field]

    async def eval(
        self,
        _script: str,
        numkeys: int,
        *values: str,
    ) -> list[int]:
        keys = values[:numkeys]
        added: list[int] = []
        for index, dedup_key in enumerate(keys[1:], start=1):
            if dedup_key in self.dedup:
                continue
            self.dedup.add(dedup_key)
            self.entries.append((keys[0], {}))
            added.append(index)
        return added


def settings() -> Settings:
    return Settings(
        env="test",
        database_url=(
            "postgresql+asyncpg://tester:testpass@database:5432/testdb"
        ),
        redis_url="redis://cache:6379/3",
        secret_key=Fernet.generate_key().decode("ascii"),
        jwt_secret="test-jwt-secret",
        _env_file=None,
    )


def make_policy(**overrides: Any) -> IngressPolicy:
    values: dict[str, Any] = {
        "expected_version": "20170714124155",
        "allowed_sources": ("127.0.0.1",),
    }
    values.update(overrides)
    return IngressPolicy(**values)


def build_app(
    redis: FakeRedis,
    policy: IngressPolicy,
    *,
    self_monitor: Any = None,
) -> Any:
    async def provider() -> IngressPolicy:
        return policy

    return create_collector_app(
        settings=settings(),
        manager=object(),
        ingress=EmsPushIngress(
            redis=redis,
            policy_provider=provider,
            self_monitor=self_monitor,
            wall_clock=lambda: NOW,
        ),
    )


def sign(
    body: bytes,
    *,
    secret: str = SECRET,
    timestamp: int | None = None,
    nonce: str = "nonce-1",
    path: str = "/north/online_data_push",
) -> dict[str, str]:
    issued_at = str(
        int(NOW.timestamp()) if timestamp is None else timestamp
    )
    signature = hmac.new(
        secret.encode("utf-8"),
        "\n".join(
            (
                issued_at,
                nonce,
                "POST",
                path,
                hashlib.sha256(body).hexdigest(),
            )
        ).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return {
        "x-dcm-timestamp": issued_at,
        "x-dcm-nonce": nonce,
        "x-dcm-signature": signature,
    }


async def post(
    app: Any,
    *,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
) -> dict[str, Any]:
    content = (
        json.dumps(VALID_BODY).encode("utf-8") if body is None else body
    )
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://collector",
    ) as client:
        response = await client.post(
            "/north/online_data_push",
            content=content,
            headers=headers,
        )
    return response.json()


@pytest.mark.asyncio
async def test_push_without_token_is_refused_when_no_session_ever_existed() -> None:
    redis = FakeRedis()
    result = await post(build_app(redis, make_policy()))

    assert result == {
        "error_code": 2,
        "error_msg": "token required",
        "data": {"status": False},
    }
    assert redis.entries == []


@pytest.mark.asyncio
async def test_push_without_token_is_accepted_inside_the_grace_window() -> None:
    redis = FakeRedis(
        {
            "last_healthy_at": (
                NOW - timedelta(seconds=120)
            ).isoformat()
        }
    )

    result = await post(build_app(redis, make_policy(push_grace_s=300)))

    assert result["error_code"] == 0
    assert len(redis.entries) == 1


@pytest.mark.asyncio
async def test_push_without_token_fails_closed_once_grace_expires() -> None:
    redis = FakeRedis(
        {
            "last_healthy_at": (
                NOW - timedelta(seconds=301)
            ).isoformat()
        }
    )
    alerts: list[tuple[int | None, str, int]] = []

    async def self_monitor(code: int | None, reason: str, level: int) -> None:
        alerts.append((code, reason, level))

    app = build_app(
        redis,
        make_policy(push_grace_s=300),
        self_monitor=self_monitor,
    )
    result = await post(app)

    assert result["error_msg"] == "token required"
    assert redis.entries == []
    assert len(alerts) == 1
    assert alerts[0][2] == 1


@pytest.mark.asyncio
async def test_entering_the_degraded_window_raises_one_alert() -> None:
    redis = FakeRedis(
        {
            "last_healthy_at": (
                NOW - timedelta(seconds=10)
            ).isoformat()
        }
    )
    alerts: list[str] = []

    async def self_monitor(_code: int | None, reason: str, _level: int) -> None:
        alerts.append(reason)

    app = build_app(redis, make_policy(), self_monitor=self_monitor)
    await post(app)
    await post(app)

    # Edge-triggered: a busy degraded window must not flood self-monitoring.
    assert len(alerts) == 1


@pytest.mark.asyncio
async def test_zero_grace_refuses_immediately() -> None:
    redis = FakeRedis(
        {"last_healthy_at": NOW.isoformat()}
    )

    result = await post(build_app(redis, make_policy(push_grace_s=0)))

    assert result["error_msg"] == "token required"


@pytest.mark.asyncio
async def test_signed_push_is_accepted_without_any_session_token() -> None:
    redis = FakeRedis()
    body = json.dumps(VALID_BODY).encode("utf-8")

    result = await post(
        build_app(redis, make_policy(push_hmac_secret=SECRET)),
        headers=sign(body),
        body=body,
    )

    assert result["error_code"] == 0
    assert len(redis.entries) == 1


@pytest.mark.asyncio
async def test_unsigned_push_is_refused_when_a_secret_is_configured() -> None:
    redis = FakeRedis(
        {"last_healthy_at": NOW.isoformat()}
    )

    result = await post(
        build_app(redis, make_policy(push_hmac_secret=SECRET))
    )

    assert result == {
        "error_code": 2,
        "error_msg": "signature required",
        "data": {"status": False},
    }
    assert redis.entries == []


@pytest.mark.asyncio
async def test_signature_over_a_different_body_is_refused() -> None:
    redis = FakeRedis()
    headers = sign(json.dumps(VALID_BODY).encode("utf-8"))
    tampered = json.dumps(
        {**VALID_BODY, "version": "20170714124156"}
    ).encode("utf-8")

    result = await post(
        build_app(redis, make_policy(push_hmac_secret=SECRET)),
        headers=headers,
        body=tampered,
    )

    assert result["error_msg"] == "signature invalid"
    assert redis.entries == []


@pytest.mark.asyncio
async def test_signature_from_the_wrong_key_is_refused() -> None:
    redis = FakeRedis()
    body = json.dumps(VALID_BODY).encode("utf-8")

    result = await post(
        build_app(redis, make_policy(push_hmac_secret=SECRET)),
        headers=sign(body, secret="another-secret-of-at-least-32-bytes!"),
        body=body,
    )

    assert result["error_msg"] == "signature invalid"


@pytest.mark.asyncio
async def test_stale_signature_timestamp_is_refused() -> None:
    redis = FakeRedis()
    body = json.dumps(VALID_BODY).encode("utf-8")

    result = await post(
        build_app(redis, make_policy(push_hmac_secret=SECRET)),
        headers=sign(
            body,
            timestamp=int(NOW.timestamp()) - 301,
        ),
        body=body,
    )

    assert result["error_msg"] == "signature expired"


@pytest.mark.asyncio
async def test_replayed_signature_is_refused() -> None:
    redis = FakeRedis()
    body = json.dumps(VALID_BODY).encode("utf-8")
    app = build_app(redis, make_policy(push_hmac_secret=SECRET))
    headers = sign(body)

    first = await post(app, headers=headers, body=body)
    second = await post(app, headers=headers, body=body)

    assert first["error_code"] == 0
    assert second == {
        "error_code": 2,
        "error_msg": "signature replayed",
        "data": {"status": False},
    }


@pytest.mark.asyncio
async def test_signature_for_another_path_is_refused() -> None:
    redis = FakeRedis()
    body = json.dumps(VALID_BODY).encode("utf-8")

    result = await post(
        build_app(redis, make_policy(push_hmac_secret=SECRET)),
        headers=sign(body, path="/north/online_alarm_push"),
        body=body,
    )

    assert result["error_msg"] == "signature invalid"


@pytest.mark.asyncio
async def test_active_session_token_still_takes_precedence() -> None:
    redis = FakeRedis({"token": "active-token"})

    refused = await post(
        build_app(redis, make_policy()),
        headers={"token": "wrong"},
    )
    accepted = await post(
        build_app(redis, make_policy()),
        headers={"token": "active-token"},
    )

    assert refused["error_msg"] == "token invalid"
    assert accepted["error_code"] == 0


@pytest.mark.asyncio
async def test_nonce_store_failure_is_not_reported_as_a_bad_signature() -> None:
    class BrokenRedis(FakeRedis):
        async def set(self, *args: Any, **kwargs: Any) -> bool | None:
            raise ConnectionError("redis is down")

    redis = BrokenRedis()
    body = json.dumps(VALID_BODY).encode("utf-8")

    result = await post(
        build_app(redis, make_policy(push_hmac_secret=SECRET)),
        headers=sign(body),
        body=body,
    )

    assert result == {
        "error_code": 1,
        "error_msg": "receiver unavailable",
        "data": {"status": False},
    }


def test_stored_push_secret_is_decrypted_and_length_checked() -> None:
    cipher = CredentialCipher(
        SecretStr(Fernet.generate_key().decode("ascii"))
    )

    parsed = _parse_policy(
        {
            "version": "20170714124155",
            "allowed_sources": ["127.0.0.1"],
            "push_hmac_secret_enc": cipher.encrypt(SecretStr(SECRET)),
        },
        cipher,
    )

    assert parsed.push_hmac_secret == SECRET
    assert parsed.push_grace_s == 300

    with pytest.raises(ValueError, match="too short"):
        _parse_policy(
            {
                "version": "20170714124155",
                "allowed_sources": ["127.0.0.1"],
                "push_hmac_secret_enc": cipher.encrypt(
                    SecretStr("too-short")
                ),
            },
            cipher,
        )


def test_invalid_grace_window_is_rejected() -> None:
    for value in (-1, 86_401, "300", True):
        with pytest.raises(ValueError, match="push_grace_s"):
            _parse_policy(
                {
                    "version": "20170714124155",
                    "allowed_sources": ["127.0.0.1"],
                    "push_grace_s": value,
                }
            )


@pytest.mark.asyncio
async def test_verify_signature_is_a_noop_without_a_configured_secret() -> None:
    async def provider() -> IngressPolicy:
        return make_policy()

    ingress = EmsPushIngress(
        redis=FakeRedis(),
        policy_provider=provider,
        wall_clock=lambda: NOW,
    )

    await ingress.verify_signature(
        policy=make_policy(),
        method="POST",
        path="/north/online_data_push",
        body=b"{}",
        headers={},
    )


@pytest.mark.asyncio
async def test_token_store_failure_still_reports_receiver_unavailable() -> None:
    class BrokenRedis(FakeRedis):
        async def hgetall(self, key: str) -> dict[str, Any]:
            raise ConnectionError("redis is down")

    async def provider() -> IngressPolicy:
        return make_policy()

    ingress = EmsPushIngress(
        redis=BrokenRedis(),
        policy_provider=provider,
        wall_clock=lambda: NOW,
    )

    with pytest.raises(IngressRejection) as rejection:
        await ingress.authorize(peer_ip="127.0.0.1", token=None)

    assert rejection.value.code == 1
