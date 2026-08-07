from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest
from httpx import ASGITransport, AsyncClient

from app.api.application import create_app
from app.api.auth import (
    AccountDisabledError,
    AuthConfigurationError,
    AuthenticatedPrincipal,
    AuthenticationService,
    AuthenticationUnavailableError,
    DatabaseUserRepository,
    InvalidCredentialsError,
    JwtCodec,
    LdapCredentialVerifier,
    MockCredentialVerifier,
    RedisLoginAttemptLimiter,
    TokenValidationError,
)
from app.collector.backfill import BackfillJob
from app.collector.config_sync import SyncJobResult
from app.core.config import Settings


def settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "database_url": (
            "postgresql+asyncpg://tester:testpass@database:5432/testdb"
        ),
        "redis_url": "redis://cache:6379/3",
        "secret_key": "test-fernet-key",
        "jwt_secret": "test-jwt-secret-with-enough-entropy",
        "jwt_expire_hours": 8,
        "mock_ad": True,
        "mock_ad_users": (
            "tong:admin:devpass,viewer1:viewer:viewpass"
        ),
    }
    values.update(overrides)
    return Settings(**values, _env_file=None)


def utc(hour: int = 0, minute: int = 0) -> datetime:
    return datetime(2026, 7, 24, hour, minute, tzinfo=UTC)


@dataclass
class FakeUserRepository:
    calls: list[tuple[AuthenticatedPrincipal, str]] = field(
        default_factory=list
    )
    disabled: bool = False

    async def record_login(
        self,
        principal: AuthenticatedPrincipal,
        *,
        client_ip: str,
    ) -> AuthenticatedPrincipal:
        self.calls.append((principal, client_ip))
        if self.disabled:
            raise AccountDisabledError
        return principal


@dataclass
class FakeLimiter:
    failures: int = 0
    cleared: list[str] = field(default_factory=list)
    pending: set[str] = field(default_factory=set)
    next_reservation: int = 0

    async def reserve_attempt(
        self,
        username: str,
        *,
        client_ip: str = "",
    ) -> str | None:
        if self.failures + len(self.pending) >= 5:
            return None
        self.next_reservation += 1
        reservation = f"reservation-{self.next_reservation}"
        self.pending.add(reservation)
        return reservation

    async def record_failure(
        self,
        username: str,
        reservation: str,
        *,
        client_ip: str = "",
    ) -> int:
        if reservation in self.pending:
            self.pending.remove(reservation)
            self.failures += 1
        return self.failures

    async def record_success(
        self,
        username: str,
        reservation: str,
        *,
        client_ip: str = "",
    ) -> None:
        self.pending.discard(reservation)
        self.failures = 0
        self.cleared.append(username)

    async def release_reservation(
        self,
        username: str,
        reservation: str,
        *,
        client_ip: str = "",
    ) -> None:
        self.pending.discard(reservation)


@dataclass
class FakeVerifier:
    principal: AuthenticatedPrincipal | None
    calls: list[tuple[str, str]] = field(default_factory=list)

    async def verify(
        self,
        username: str,
        password: str,
    ) -> AuthenticatedPrincipal | None:
        self.calls.append((username, password))
        return self.principal


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.ttls: dict[str, int] = {}
        self.sets: dict[str, set[str]] = {}

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    def _incr(self, key: str, ttl_s: int) -> int:
        count = int(self.values.get(key, "0")) + 1
        self.values[key] = str(count)
        if count == 1:
            self.ttls[key] = ttl_s
        return count

    async def eval(
        self,
        script: str,
        keys_count: int,
        *args: object,
    ) -> object:
        keys = [str(key) for key in args[:keys_count]]
        rest = args[keys_count:]
        if "SCARD" in script and "SADD" in script:
            (
                failure_key,
                pending_key,
                ip_key,
                user_key,
                pair_metric,
                ip_metric,
                user_metric,
            ) = keys
            max_failures = int(rest[0])
            reservation = str(rest[1])
            reservation_ttl_s = int(rest[2])
            max_ip_failures = int(rest[3])
            soft_threshold = int(rest[4])
            metrics_ttl_s = int(rest[5])
            failures = int(self.values.get(failure_key, "0"))
            pending = self.sets.setdefault(pending_key, set())
            if failures + len(pending) >= max_failures:
                self._incr(pair_metric, metrics_ttl_s)
                return [0, 0]
            if int(self.values.get(ip_key, "0")) >= max_ip_failures:
                self._incr(ip_metric, metrics_ttl_s)
                return [0, 0]
            pending.add(reservation)
            self.ttls[pending_key] = reservation_ttl_s
            over = max(
                0,
                int(self.values.get(user_key, "0")) - soft_threshold,
            )
            if over > 0:
                self._incr(user_metric, metrics_ttl_s)
            return [1, over]
        if "SREM" in script and "INCR" in script:
            failure_key, pending_key, ip_key, user_key = keys
            reservation = str(rest[0])
            window_s = int(rest[1])
            pending = self.sets.setdefault(pending_key, set())
            if reservation not in pending:
                return int(self.values.get(failure_key, "0"))
            pending.remove(reservation)
            count = self._incr(failure_key, window_s)
            self._incr(ip_key, window_s)
            self._incr(user_key, window_s)
            return count
        if "SREM" in script and "DEL" in script:
            failure_key, pending_key, user_key = keys
            reservation = str(rest[0])
            self.sets.setdefault(pending_key, set()).discard(
                reservation
            )
            for key in (failure_key, user_key):
                self.values.pop(key, None)
                self.ttls.pop(key, None)
            return 1
        if keys_count == 1 and "SREM" in script:
            reservation = str(rest[0])
            self.sets.setdefault(keys[0], set()).discard(reservation)
            return 1
        raise AssertionError("unexpected Redis script")

    async def delete(self, *keys: str) -> int:
        deleted = 0
        for key in keys:
            existed = key in self.values or key in self.sets
            self.values.pop(key, None)
            self.sets.pop(key, None)
            self.ttls.pop(key, None)
            deleted += int(existed)
        return deleted


def test_mock_credentials_are_case_insensitive_and_role_scoped() -> None:
    verifier = MockCredentialVerifier(
        "Tong:admin:devpass,viewer1:viewer:viewpass"
    )

    admin = verifier.verify_sync(" TONG ", "devpass")
    viewer = verifier.verify_sync("viewer1", "viewpass")

    assert admin == AuthenticatedPrincipal(
        username="tong",
        display_name="Tong",
        role="admin",
    )
    assert viewer == AuthenticatedPrincipal(
        username="viewer1",
        display_name="viewer1",
        role="viewer",
    )
    assert verifier.verify_sync("tong", "wrong") is None
    assert verifier.verify_sync("missing", "devpass") is None


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "tong:operator:devpass",
        "tong:admin:",
        "tong:admin:one,TONG:viewer:two",
        "missing-fields",
    ],
)
def test_invalid_mock_credentials_configuration_fails_closed(
    raw: str,
) -> None:
    with pytest.raises(AuthConfigurationError):
        MockCredentialVerifier(raw)


def test_jwt_is_hs256_scoped_and_expires_after_eight_hours() -> None:
    now = utc()
    secret = "s" * 64
    codec = JwtCodec(
        secret=secret,
        expire_hours=8,
        wall_clock=lambda: now,
    )
    principal = AuthenticatedPrincipal(
        username="tong",
        display_name="Tong",
        role="admin",
    )

    token = codec.issue(principal)

    assert codec.decode(token) == principal
    validated = codec.decode_with_expiry(token)
    assert validated.principal == principal
    assert validated.expires_at == now + timedelta(hours=8)
    assert validated.expires_in_s == 8 * 60 * 60
    assert "devpass" not in token

    expired_codec = JwtCodec(
        secret=secret,
        expire_hours=8,
        wall_clock=lambda: now + timedelta(hours=8),
    )
    with pytest.raises(TokenValidationError):
        expired_codec.decode(token)
    header, payload, signature = token.split(".")
    replacement = "A" if signature[0] != "A" else "B"
    tampered_token = (
        f"{header}.{payload}.{replacement}{signature[1:]}"
    )
    with pytest.raises(TokenValidationError):
        codec.decode(tampered_token)
    with pytest.raises(TokenValidationError):
        codec.decode("not-a-jwt")
    wrong_algorithm = jwt.encode(
        {
            "sub": "tong",
            "name": "Tong",
            "role": "admin",
            "iss": "dh-ems",
            "aud": "dh-ems-api",
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(hours=8)).timestamp()),
            "jti": "wrong-algorithm",
        },
        secret,
        algorithm="HS384",
    )
    with pytest.raises(TokenValidationError):
        codec.decode(wrong_algorithm)


def test_weak_jwt_secret_is_rejected() -> None:
    with pytest.raises(AuthConfigurationError):
        JwtCodec(secret="x", expire_hours=8)
    with pytest.raises(AuthConfigurationError):
        JwtCodec(secret="x" * 31, expire_hours=8)

    JwtCodec(secret="x" * 32, expire_hours=8)


def test_production_authentication_configuration_is_fail_closed() -> None:
    from cryptography.fernet import Fernet

    strong_secret = "Prod-JWT_2026!aB7#kL9$mN2%qR4&sT6"
    strong_fernet = Fernet.generate_key().decode("ascii")
    prod_dsn = (
        "postgresql+asyncpg://dcm_app:testpass@database:5432/testdb"
    )

    with pytest.raises(ValueError):
        settings(
            env="prod",
            mock_ad=False,
            notify_mode="fake",
            jwt_secret=strong_secret,
            secret_key=strong_fernet,
            database_url=prod_dsn,
        )
    with pytest.raises(ValueError):
        settings(
            env="prod",
            mock_ad=True,
            notify_mode="real",
            jwt_secret=strong_secret,
            secret_key=strong_fernet,
            database_url=prod_dsn,
        )
    with pytest.raises(ValueError):
        settings(
            env="prod",
            mock_ad=False,
            notify_mode="real",
            jwt_secret="weak",
            secret_key=strong_fernet,
            database_url=prod_dsn,
        )
    with pytest.raises(ValueError):
        settings(
            env="prod",
            mock_ad=False,
            notify_mode="real",
            jwt_secret=strong_secret,
            jwt_expire_hours=24,
            secret_key=strong_fernet,
            database_url=prod_dsn,
        )
    with pytest.raises(ValueError):
        settings(
            env="prod",
            mock_ad=False,
            notify_mode="real",
            jwt_secret="dev-jwt-secret-change-me-0123456789",
            secret_key=strong_fernet,
            database_url=prod_dsn,
        )
    with pytest.raises(ValueError):
        settings(
            env="prod",
            mock_ad=False,
            notify_mode="real",
            jwt_secret="please-change-this-JWT-secret-2026!AB",
            secret_key=strong_fernet,
            database_url=prod_dsn,
        )
    # Example / low-entropy SECRET_KEY must fail closed (issue #9).
    with pytest.raises(ValueError, match="SECRET_KEY"):
        settings(
            env="prod",
            mock_ad=False,
            notify_mode="real",
            jwt_secret=strong_secret,
            secret_key="ZGRkZGRkZGRkZGRkZGRkZGRkZGRkZGRkZGRkZGRkZGQ=",
            database_url=prod_dsn,
        )
    with pytest.raises(ValueError, match="SECRET_KEY"):
        settings(
            env="prod",
            mock_ad=False,
            notify_mode="real",
            jwt_secret=strong_secret,
            secret_key="not-a-fernet-key",
            database_url=prod_dsn,
        )
    with pytest.raises(ValueError, match="dcm_app"):
        settings(
            env="prod",
            mock_ad=False,
            notify_mode="real",
            jwt_secret=strong_secret,
            secret_key=strong_fernet,
            database_url=(
                "postgresql+asyncpg://dcm:testpass@database:5432/testdb"
            ),
        )

    production = settings(
        env="prod",
        mock_ad=False,
        notify_mode="real",
        jwt_secret=strong_secret,
        jwt_expire_hours=8,
        secret_key=strong_fernet,
        database_url=prod_dsn,
    )
    assert not production.mock_ad
    assert production.notify_mode == "real"


@pytest.mark.asyncio
async def test_redis_limiter_locks_fifth_failure_for_15_minutes() -> None:
    redis = FakeRedis()
    limiter = RedisLoginAttemptLimiter(redis)

    for expected in range(1, 6):
        reservation = await limiter.reserve_attempt(
            "Tong",
            client_ip="203.0.113.9",
        )
        assert reservation is not None
        assert (
            await limiter.record_failure(
                "Tong",
                reservation,
                client_ip="203.0.113.9",
            )
            == expected
        )

    assert await limiter.is_locked("tong", client_ip="203.0.113.9")
    assert (
        await limiter.reserve_attempt(
            "tong",
            client_ip="203.0.113.9",
        )
        is None
    )
    # Different source IP must not inherit the lock (issue #15).
    assert (
        await limiter.reserve_attempt(
            "tong",
            client_ip="198.51.100.10",
        )
        is not None
    )
    assert redis.ttls["dcm:auth:failures:tong|203.0.113.9"] == 900

    await limiter.clear("TONG", client_ip="203.0.113.9")

    assert not await limiter.is_locked("tong", client_ip="203.0.113.9")


async def _no_sleep(_delay: float) -> None:
    return None


async def _burn(
    limiter: RedisLoginAttemptLimiter,
    username: str,
    client_ip: str,
    times: int,
) -> None:
    for _ in range(times):
        reservation = await limiter.reserve_attempt(
            username,
            client_ip=client_ip,
        )
        assert reservation is not None
        await limiter.record_failure(
            username,
            reservation,
            client_ip=client_ip,
        )


@pytest.mark.asyncio
async def test_one_ip_spraying_many_usernames_trips_the_ip_bucket() -> None:
    redis = FakeRedis()
    limiter = RedisLoginAttemptLimiter(
        redis,
        max_ip_failures=12,
        sleep=_no_sleep,
    )

    # Four guesses each against three accounts stays under the per-pair
    # budget of five, but the source address exhausts its own budget.
    for index in range(3):
        await _burn(limiter, f"user{index}", "203.0.113.9", 4)

    assert (
        await limiter.reserve_attempt(
            "user9",
            client_ip="203.0.113.9",
        )
        is None
    )
    # An unrelated address is unaffected.
    assert (
        await limiter.reserve_attempt(
            "user9",
            client_ip="198.51.100.10",
        )
        is not None
    )
    assert (await limiter.metrics())["blocked_ip"] == 1


@pytest.mark.asyncio
async def test_many_ips_against_one_account_throttle_without_locking() -> None:
    redis = FakeRedis()
    delays: list[float] = []

    async def record_sleep(delay: float) -> None:
        delays.append(delay)

    limiter = RedisLoginAttemptLimiter(
        redis,
        username_soft_threshold=6,
        max_soft_delay_s=8.0,
        sleep=record_sleep,
    )

    for index in range(4):
        await _burn(limiter, "tong", f"203.0.113.{index}", 2)

    # The account is never hard-locked -- that would let an attacker deny
    # service to a named administrator (issue #54).
    reservation = await limiter.reserve_attempt(
        "tong",
        client_ip="198.51.100.77",
    )

    assert reservation is not None
    assert delays == [1.0, 2.0]
    assert (await limiter.metrics())["throttled_username"] == 2


@pytest.mark.asyncio
async def test_soft_delay_is_capped() -> None:
    redis = FakeRedis()
    delays: list[float] = []

    async def record_sleep(delay: float) -> None:
        delays.append(delay)

    limiter = RedisLoginAttemptLimiter(
        redis,
        max_ip_failures=1_000,
        username_soft_threshold=1,
        max_soft_delay_s=4.0,
        sleep=record_sleep,
    )

    for index in range(10):
        await _burn(limiter, "tong", f"203.0.113.{index}", 1)

    assert delays[-1] == 4.0
    assert max(delays) == 4.0


@pytest.mark.asyncio
async def test_success_clears_username_pressure_but_not_the_ip_budget() -> None:
    redis = FakeRedis()
    limiter = RedisLoginAttemptLimiter(redis, sleep=_no_sleep)

    await _burn(limiter, "tong", "203.0.113.9", 3)
    reservation = await limiter.reserve_attempt(
        "tong",
        client_ip="203.0.113.9",
    )
    assert reservation is not None
    await limiter.record_success(
        "tong",
        reservation,
        client_ip="203.0.113.9",
    )

    assert redis.values.get("dcm:auth:failures:user|tong") is None
    assert redis.values["dcm:auth:failures:ip|203.0.113.9"] == "3"


@pytest.mark.asyncio
async def test_limiter_rejects_a_malformed_reserve_reply() -> None:
    class BrokenRedis(FakeRedis):
        async def eval(
            self,
            script: str,
            keys_count: int,
            *args: object,
        ) -> object:
            if "SCARD" in script:
                return 1
            return await super().eval(script, keys_count, *args)

    limiter = RedisLoginAttemptLimiter(BrokenRedis(), sleep=_no_sleep)

    with pytest.raises(AuthenticationUnavailableError):
        await limiter.reserve_attempt("tong", client_ip="203.0.113.9")


@pytest.mark.asyncio
async def test_failures_are_padded_to_hide_whether_the_account_exists() -> None:
    elapsed: list[float] = []
    ticks = iter([100.0, 100.02, 100.0, 100.44])

    async def record_sleep(delay: float) -> None:
        elapsed.append(delay)

    def fake_monotonic() -> float:
        return next(ticks)

    def build(principal: AuthenticatedPrincipal | None) -> AuthenticationService:
        return AuthenticationService(
            verifier=FakeVerifier(principal=principal),
            limiter=FakeLimiter(),
            repository=FakeUserRepository(),
            token_codec=JwtCodec(
                secret="test-jwt-secret-with-enough-entropy",
                expire_hours=8,
                wall_clock=utc,
            ),
            min_failure_duration_s=0.5,
            sleep=record_sleep,
            monotonic=fake_monotonic,
        )

    # An unknown account returns fast; a known account with a bad password
    # returns slower. Both are padded up to the same floor.
    for principal in (None, None):
        with pytest.raises(InvalidCredentialsError):
            await build(principal).login(
                username="tong",
                password="wrong",
                client_ip="192.0.2.15",
            )

    assert [round(value, 2) for value in elapsed] == [0.48, 0.06]


@pytest.mark.asyncio
async def test_successful_login_is_not_padded() -> None:
    slept: list[float] = []

    async def record_sleep(delay: float) -> None:
        slept.append(delay)

    service = AuthenticationService(
        verifier=FakeVerifier(
            principal=AuthenticatedPrincipal(
                username="tong",
                display_name="Tong",
                role="admin",
            )
        ),
        limiter=FakeLimiter(),
        repository=FakeUserRepository(),
        token_codec=JwtCodec(
            secret="test-jwt-secret-with-enough-entropy",
            expire_hours=8,
            wall_clock=utc,
        ),
        sleep=record_sleep,
    )

    await service.login(
        username="tong",
        password="devpass",
        client_ip="192.0.2.15",
    )

    assert slept == []


@pytest.mark.asyncio
async def test_concurrent_failures_reserve_before_credential_verification() -> None:
    class BlockingVerifier:
        def __init__(self) -> None:
            self.calls = 0
            self.five_entered = asyncio.Event()
            self.release = asyncio.Event()

        async def verify(
            self,
            _username: str,
            _password: str,
        ) -> AuthenticatedPrincipal | None:
            self.calls += 1
            if self.calls >= 5:
                self.five_entered.set()
            await self.release.wait()
            return None

    verifier = BlockingVerifier()
    service = AuthenticationService(
        sleep=_no_sleep,
        verifier=verifier,
        limiter=RedisLoginAttemptLimiter(FakeRedis()),
        repository=FakeUserRepository(),
        token_codec=JwtCodec(
            secret="test-jwt-secret-with-enough-entropy",
            expire_hours=8,
            wall_clock=utc,
        ),
    )
    requests = [
        asyncio.create_task(
            service.login(
                username="tong",
                password=f"wrong-{index}",
                client_ip="192.0.2.10",
            )
        )
        for index in range(20)
    ]

    await asyncio.wait_for(verifier.five_entered.wait(), timeout=1)
    await asyncio.sleep(0.05)
    verifier.release.set()
    results = await asyncio.gather(
        *requests,
        return_exceptions=True,
    )

    assert verifier.calls == 5
    assert all(
        isinstance(result, InvalidCredentialsError)
        for result in results
    )


@pytest.mark.asyncio
async def test_authentication_service_stops_verification_when_locked() -> None:
    verifier = FakeVerifier(principal=None)
    limiter = FakeLimiter()
    repository = FakeUserRepository()
    codec = JwtCodec(
        secret="test-jwt-secret-with-enough-entropy",
        expire_hours=8,
        wall_clock=utc,
    )
    service = AuthenticationService(
        sleep=_no_sleep,
        verifier=verifier,
        limiter=limiter,
        repository=repository,
        token_codec=codec,
    )

    for _ in range(5):
        with pytest.raises(InvalidCredentialsError):
            await service.login(
                username="Tong",
                password="wrong",
                client_ip="192.0.2.10",
            )
    with pytest.raises(InvalidCredentialsError):
        await service.login(
            username="Tong",
            password="correct",
            client_ip="192.0.2.10",
        )

    assert verifier.calls == [("tong", "wrong")] * 5
    assert repository.calls == []


@pytest.mark.asyncio
async def test_successful_login_persists_user_audit_and_clears_failures() -> None:
    principal = AuthenticatedPrincipal(
        username="tong",
        display_name="Tong",
        role="admin",
    )
    repository = FakeUserRepository()
    limiter = FakeLimiter(failures=2)
    codec = JwtCodec(
        secret="test-jwt-secret-with-enough-entropy",
        expire_hours=8,
        wall_clock=utc,
    )
    service = AuthenticationService(
        sleep=_no_sleep,
        verifier=FakeVerifier(principal=principal),
        limiter=limiter,
        repository=repository,
        token_codec=codec,
    )

    result = await service.login(
        username=" TONG ",
        password="devpass",
        client_ip="192.0.2.15",
    )

    assert codec.decode(result.token) == principal
    assert result.user == principal
    assert repository.calls == [(principal, "192.0.2.15")]
    assert limiter.cleared == ["tong"]


@pytest.mark.asyncio
async def test_disabled_cached_user_is_denied_without_token() -> None:
    principal = AuthenticatedPrincipal(
        username="tong",
        display_name="Tong",
        role="admin",
    )
    service = AuthenticationService(
        sleep=_no_sleep,
        verifier=FakeVerifier(principal=principal),
        limiter=FakeLimiter(),
        repository=FakeUserRepository(disabled=True),
        token_codec=JwtCodec(
            secret="test-jwt-secret-with-enough-entropy",
            expire_hours=8,
            wall_clock=utc,
        ),
    )

    with pytest.raises(InvalidCredentialsError):
        await service.login(
            username="tong",
            password="devpass",
            client_ip="192.0.2.15",
        )


class FakeLdapAttribute:
    def __init__(self, value: object = None, values: list[str] | None = None):
        self.value = value
        self.values = values or []


class FakeLdapEntry:
    entry_dn = "CN=Alice,OU=People,DC=xtc,DC=com"
    sAMAccountName = FakeLdapAttribute("Alice")
    displayName = FakeLdapAttribute("Alice Zhang")
    memberOf = FakeLdapAttribute(
        values=["CN=GRP-DCM-Admin,OU=Groups,DC=xtc,DC=com"]
    )


class FakeLdapConnection:
    def __init__(
        self,
        *,
        bind_ok: bool,
        search_ok: bool = True,
        entries: list[object] | None = None,
        result: dict[str, object] | None = None,
    ) -> None:
        self.bind_ok = bind_ok
        self.search_ok = search_ok
        self.entries = entries or []
        self.result = result or {
            "result": 0 if bind_ok else 49,
            "description": (
                "success" if bind_ok else "invalidCredentials"
            ),
        }
        self.search_calls: list[tuple[str, str, tuple[str, ...]]] = []
        self.unbound = False

    def bind(self) -> bool:
        return self.bind_ok

    def search(
        self,
        base_dn: str,
        search_filter: str,
        *,
        attributes: tuple[str, ...],
        size_limit: int,
    ) -> bool:
        assert size_limit == 2
        self.search_calls.append((base_dn, search_filter, attributes))
        return self.search_ok

    def unbind(self) -> None:
        self.unbound = True


@pytest.mark.asyncio
async def test_ldap_uses_service_search_then_user_bind_and_maps_group() -> None:
    service_connection = FakeLdapConnection(
        bind_ok=True,
        entries=[FakeLdapEntry()],
    )
    user_connection = FakeLdapConnection(bind_ok=True)
    calls: list[tuple[str, str]] = []

    def factory(_server: object, user: str, password: str) -> Any:
        calls.append((user, password))
        if user == "svc-bind":
            return service_connection
        return user_connection

    verifier = LdapCredentialVerifier(
        url="ldaps://dc01.xtc.com",
        base_dn="DC=xtc,DC=com",
        bind_user="svc-bind",
        bind_password="svc-secret",
        admin_group="GRP-DCM-Admin",
        viewer_group="GRP-DCM-Viewer",
        connection_factory=factory,
    )

    result = await verifier.verify("Alice", "user-secret")

    assert result == AuthenticatedPrincipal(
        username="alice",
        display_name="Alice Zhang",
        role="admin",
    )
    assert calls == [
        ("svc-bind", "svc-secret"),
        ("CN=Alice,OU=People,DC=xtc,DC=com", "user-secret"),
    ]
    assert service_connection.search_calls[0][0] == "DC=xtc,DC=com"
    assert (
        "Alice)(objectClass=*"
        not in service_connection.search_calls[0][1]
    )
    assert service_connection.unbound
    assert user_connection.unbound


@pytest.mark.asyncio
async def test_ldap_escapes_search_filter_and_rejects_failed_user_bind() -> None:
    service_connection = FakeLdapConnection(
        bind_ok=True,
        entries=[FakeLdapEntry()],
    )
    user_connection = FakeLdapConnection(bind_ok=False)

    def factory(_server: object, user: str, _password: str) -> Any:
        return (
            service_connection
            if user == "svc-bind"
            else user_connection
        )

    verifier = LdapCredentialVerifier(
        url="ldaps://dc01.xtc.com",
        base_dn="DC=xtc,DC=com",
        bind_user="svc-bind",
        bind_password="svc-secret",
        admin_group="GRP-DCM-Admin",
        viewer_group="GRP-DCM-Viewer",
        connection_factory=factory,
    )

    assert (
        await verifier.verify(
            "Alice)(objectClass=*",
            "wrong-password",
        )
        is None
    )

    search_filter = service_connection.search_calls[0][1]
    assert "alice)(objectclass=*" not in search_filter.casefold()
    assert "\\29\\28" in search_filter


@pytest.mark.asyncio
async def test_ldap_user_bind_dependency_failure_is_unavailable() -> None:
    service_connection = FakeLdapConnection(
        bind_ok=True,
        entries=[FakeLdapEntry()],
    )
    user_connection = FakeLdapConnection(
        bind_ok=False,
        result={"result": 81, "description": "serverDown"},
    )

    def factory(_server: object, user: str, _password: str) -> Any:
        return (
            service_connection
            if user == "svc-bind"
            else user_connection
        )

    verifier = LdapCredentialVerifier(
        url="ldaps://dc01.xtc.com",
        base_dn="DC=xtc,DC=com",
        bind_user="svc-bind",
        bind_password="svc-secret",
        admin_group="GRP-DCM-Admin",
        viewer_group="GRP-DCM-Viewer",
        connection_factory=factory,
    )

    with pytest.raises(AuthenticationUnavailableError):
        await verifier.verify("Alice", "user-secret")


class FakeScalarResult:
    def __init__(self, value: object) -> None:
        self._value = value

    def mappings(self) -> FakeScalarResult:
        return self

    def one_or_none(self) -> object:
        return self._value


class FakeDatabaseSession:
    def __init__(self, existing: dict[str, object] | None) -> None:
        self.existing = existing
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.commits = 0

    async def execute(
        self,
        statement: object,
        params: dict[str, object],
    ) -> FakeScalarResult:
        sql = str(statement)
        self.calls.append((sql, params))
        if "SELECT display_name, role, enabled" in sql:
            return FakeScalarResult(self.existing)
        return FakeScalarResult(None)

    async def commit(self) -> None:
        self.commits += 1


class FakeSessionContext:
    def __init__(self, session: FakeDatabaseSession) -> None:
        self.session = session

    async def __aenter__(self) -> FakeDatabaseSession:
        return self.session

    async def __aexit__(self, *args: object) -> None:
        return None


class FakeDatabase:
    def __init__(self, session: FakeDatabaseSession) -> None:
        self._session = session

    def session(self) -> FakeSessionContext:
        return FakeSessionContext(self._session)


@pytest.mark.asyncio
async def test_database_login_refreshes_role_and_writes_audit_atomically() -> None:
    session = FakeDatabaseSession(
        {
            "display_name": "Old Name",
            "role": "viewer",
            "enabled": True,
            "auth_version": 4,
        }
    )
    repository = DatabaseUserRepository(FakeDatabase(session))
    principal = AuthenticatedPrincipal(
        username="tong",
        display_name="Tong",
        role="admin",
    )

    # viewer -> admin is a privilege change, so the epoch advances and every
    # token minted under the old role stops validating (issue #53).
    assert await repository.record_login(
        principal,
        client_ip="192.0.2.20",
    ) == AuthenticatedPrincipal(
        username="tong",
        display_name="Tong",
        role="admin",
        auth_version=5,
    )

    assert session.commits == 1
    assert any("INSERT INTO users" in sql for sql, _params in session.calls)
    audit = next(
        (sql, params)
        for sql, params in session.calls
        if "INSERT INTO audit_logs" in sql
    )
    assert audit[1]["username"] == "tong"
    assert audit[1]["client_ip"] == "192.0.2.20"
    assert audit[1]["before"] == (
        '{"display_name":"Old Name","role":"viewer"}'
    )
    assert audit[1]["after"] == (
        '{"display_name":"Tong","role":"admin"}'
    )
    assert "devpass" not in repr(session.calls)


@pytest.mark.asyncio
async def test_database_login_rejects_disabled_cached_user() -> None:
    session = FakeDatabaseSession(
        {
            "display_name": "Tong",
            "role": "admin",
            "enabled": False,
            "auth_version": 1,
        }
    )
    repository = DatabaseUserRepository(FakeDatabase(session))

    with pytest.raises(AccountDisabledError):
        await repository.record_login(
            AuthenticatedPrincipal(
                username="tong",
                display_name="Tong",
                role="admin",
            ),
            client_ip="192.0.2.20",
        )

    assert session.commits == 0
    assert all(
        "INSERT INTO audit_logs" not in sql
        for sql, _params in session.calls
    )


@dataclass
class FakeSyncDispatcher:
    calls: list[tuple[str, str]] = field(default_factory=list)

    async def dispatch(
        self,
        *,
        username: str,
        client_ip: str,
    ) -> SyncJobResult:
        self.calls.append((username, client_ip))
        return SyncJobResult(
            id=73,
            trigger="manual",
            status="running",
        )


@dataclass
class FakeBackfillDispatcher:
    async def dispatch_manual(
        self,
        **_kwargs: object,
    ) -> tuple[BackfillJob, ...]:
        return ()

    async def dispatch_initialize(
        self,
        **_kwargs: object,
    ) -> tuple[BackfillJob, ...]:
        return ()


def authentication_service(
    *,
    role: str = "admin",
) -> tuple[AuthenticationService, JwtCodec, FakeUserRepository]:
    principal = AuthenticatedPrincipal(
        username="tong" if role == "admin" else "viewer1",
        display_name="Tong" if role == "admin" else "Viewer 1",
        role=role,  # type: ignore[arg-type]
    )
    codec = JwtCodec(
        secret="test-jwt-secret-with-enough-entropy",
        expire_hours=8,
        wall_clock=utc,
    )
    repository = FakeUserRepository()
    service = AuthenticationService(
        sleep=_no_sleep,
        verifier=FakeVerifier(principal=principal),
        limiter=FakeLimiter(),
        repository=repository,
        token_codec=codec,
    )
    return service, codec, repository


@pytest.mark.asyncio
async def test_login_and_me_api_use_bearer_token_without_password_leak() -> None:
    service, codec, repository = authentication_service()
    app = create_app(
        settings=settings(),
        auth_service=service,
        token_codec=codec,
        sync_dispatcher=FakeSyncDispatcher(),
        backfill_dispatcher=FakeBackfillDispatcher(),
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(
                app=app,
                client=("192.0.2.30", 42000),
            ),
            base_url="http://test",
        ) as client:
            login = await client.post(
                "/api/v1/auth/login",
                json={"username": "Tong", "password": "devpass"},
            )
            me = await client.get(
                "/api/v1/auth/me",
                headers={
                    "Authorization": (
                        f"Bearer {login.json()['token']}"
                    )
                },
            )

    assert login.status_code == 200
    assert login.json()["user"] == {
        "username": "tong",
        "display_name": "Tong",
        "role": "admin",
    }
    assert "devpass" not in login.text
    assert me.status_code == 200
    assert me.json() == login.json()["user"]
    assert repository.calls[0][1] == "192.0.2.30"


@pytest.mark.asyncio
async def test_login_validation_error_never_echoes_password() -> None:
    service, codec, _repository = authentication_service()
    app = create_app(
        settings=settings(),
        auth_service=service,
        token_codec=codec,
        sync_dispatcher=FakeSyncDispatcher(),
        backfill_dispatcher=FakeBackfillDispatcher(),
    )
    marker = "NeverEchoThisPassword-" * 80

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            response = await client.post(
                "/api/v1/auth/login",
                json={"username": "tong", "password": marker},
            )

    assert response.status_code == 422
    assert marker not in response.text
    assert all(
        "input" not in error
        for error in response.json()["detail"]
    )


@pytest.mark.asyncio
async def test_invalid_or_missing_bearer_is_unauthorized() -> None:
    service, codec, _repository = authentication_service()
    app = create_app(
        settings=settings(),
        auth_service=service,
        token_codec=codec,
        sync_dispatcher=FakeSyncDispatcher(),
        backfill_dispatcher=FakeBackfillDispatcher(),
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            missing = await client.get("/api/v1/auth/me")
            malformed = await client.get(
                "/api/v1/auth/me",
                headers={"Authorization": "Bearer not-a-jwt"},
            )

    assert missing.status_code == 401
    assert malformed.status_code == 401
    assert missing.headers["www-authenticate"] == "Bearer"
    assert malformed.headers["www-authenticate"] == "Bearer"


@pytest.mark.asyncio
async def test_login_failure_and_lock_are_generic_and_password_safe() -> None:
    verifier = FakeVerifier(principal=None)
    codec = JwtCodec(
        secret="test-jwt-secret-with-enough-entropy",
        expire_hours=8,
        wall_clock=utc,
    )
    service = AuthenticationService(
        sleep=_no_sleep,
        verifier=verifier,
        limiter=FakeLimiter(),
        repository=FakeUserRepository(),
        token_codec=codec,
    )
    app = create_app(
        settings=settings(),
        auth_service=service,
        token_codec=codec,
        sync_dispatcher=FakeSyncDispatcher(),
        backfill_dispatcher=FakeBackfillDispatcher(),
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            responses = [
                await client.post(
                    "/api/v1/auth/login",
                    json={
                        "username": "missing",
                        "password": "never-log-me",
                    },
                )
                for _ in range(6)
            ]

    assert [response.status_code for response in responses] == [401] * 6
    assert all(
        response.json() == {
            "detail": "invalid username or password"
        }
        for response in responses
    )
    assert all("never-log-me" not in response.text for response in responses)
    assert len(verifier.calls) == 5


@pytest.mark.asyncio
async def test_auth_dependency_failure_is_generic_service_unavailable() -> None:
    class FailingVerifier:
        async def verify(
            self,
            _username: str,
            _password: str,
        ) -> AuthenticatedPrincipal | None:
            raise AuthenticationUnavailableError(
                "sensitive LDAP bind detail"
            )

    codec = JwtCodec(
        secret="test-jwt-secret-with-enough-entropy",
        expire_hours=8,
        wall_clock=utc,
    )
    limiter = FakeLimiter()
    service = AuthenticationService(
        sleep=_no_sleep,
        verifier=FailingVerifier(),
        limiter=limiter,
        repository=FakeUserRepository(),
        token_codec=codec,
    )
    app = create_app(
        settings=settings(),
        auth_service=service,
        token_codec=codec,
        sync_dispatcher=FakeSyncDispatcher(),
        backfill_dispatcher=FakeBackfillDispatcher(),
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            response = await client.post(
                "/api/v1/auth/login",
                json={
                    "username": "tong",
                    "password": "never-log-me",
                },
            )

    assert response.status_code == 503
    assert response.json() == {
        "detail": "authentication service unavailable"
    }
    assert "sensitive" not in response.text
    assert "never-log-me" not in response.text
    assert limiter.failures == 0
    assert limiter.pending == set()


@pytest.mark.asyncio
async def test_viewer_is_forbidden_and_admin_sync_gets_audit_identity() -> None:
    viewer_service, viewer_codec, _repository = (
        authentication_service(role="viewer")
    )
    viewer_dispatcher = FakeSyncDispatcher()
    viewer_app = create_app(
        settings=settings(),
        auth_service=viewer_service,
        token_codec=viewer_codec,
        sync_dispatcher=viewer_dispatcher,
        backfill_dispatcher=FakeBackfillDispatcher(),
    )
    admin_service, admin_codec, _repository = authentication_service()
    admin_dispatcher = FakeSyncDispatcher()
    admin_app = create_app(
        settings=settings(),
        auth_service=admin_service,
        token_codec=admin_codec,
        sync_dispatcher=admin_dispatcher,
        backfill_dispatcher=FakeBackfillDispatcher(),
    )

    async def login_and_sync(
        app: Any,
        username: str,
    ) -> Any:
        async with app.router.lifespan_context(app):
            async with AsyncClient(
                transport=ASGITransport(
                    app=app,
                    client=("192.0.2.31", 43000),
                ),
                base_url="http://test",
            ) as client:
                login = await client.post(
                    "/api/v1/auth/login",
                    json={"username": username, "password": "valid"},
                )
                return await client.post(
                    "/api/v1/system/sync",
                    headers={
                        "Authorization": (
                            f"Bearer {login.json()['token']}"
                        )
                    },
                )

    viewer = await login_and_sync(viewer_app, "viewer1")
    admin = await login_and_sync(admin_app, "tong")

    assert viewer.status_code == 403
    assert viewer_dispatcher.calls == []
    assert admin.status_code == 200
    assert admin_dispatcher.calls == [("tong", "192.0.2.31")]
