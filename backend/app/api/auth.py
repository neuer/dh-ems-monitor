from __future__ import annotations

import asyncio
import hmac
import json
import ssl
import uuid
import warnings
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

import jwt
from sqlalchemy import text

with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    from ldap3 import Connection, Server, Tls
    from ldap3.utils.conv import escape_filter_chars

from app.api.session_state import (
    REVOCATION_CHANNEL,
    SessionState,
    default_ttl_s as default_state_ttl_s,
    jti_revocation_message,
    revoked_key,
    store_session_state,
    user_revocation_message,
)
from app.core.config import Settings


class InvalidCredentialsError(RuntimeError):
    """Credentials are invalid or the account is locked."""


class AccountDisabledError(RuntimeError):
    """A locally disabled account cannot receive a new token."""


class AuthenticationUnavailableError(RuntimeError):
    """An authentication dependency is unavailable."""


class AuthConfigurationError(RuntimeError):
    """Authentication configuration is invalid."""


class TokenValidationError(ValueError):
    """A bearer token is missing required trusted claims."""


@dataclass(frozen=True, slots=True)
class AuthenticatedPrincipal:
    username: str
    role: Literal["admin", "viewer"]
    display_name: str = ""
    # Epoch from users.auth_version; credential verifiers cannot know it, so
    # only DatabaseUserRepository.record_login fills in the real value.
    auth_version: int = 1


@dataclass(frozen=True, slots=True)
class AuthenticationResult:
    token: str
    user: AuthenticatedPrincipal


class CredentialVerifier(Protocol):
    async def verify(
        self,
        username: str,
        password: str,
    ) -> AuthenticatedPrincipal | None: ...


class LoginAttemptLimiter(Protocol):
    async def reserve_attempt(
        self,
        username: str,
        *,
        client_ip: str = "",
    ) -> str | None: ...

    async def record_failure(
        self,
        username: str,
        reservation: str,
        *,
        client_ip: str = "",
    ) -> int: ...

    async def record_success(
        self,
        username: str,
        reservation: str,
        *,
        client_ip: str = "",
    ) -> None: ...

    async def release_reservation(
        self,
        username: str,
        reservation: str,
        *,
        client_ip: str = "",
    ) -> None: ...


class UserRepository(Protocol):
    async def record_login(
        self,
        principal: AuthenticatedPrincipal,
        *,
        client_ip: str,
    ) -> AuthenticatedPrincipal: ...


class DatabaseProvider(Protocol):
    def session(self) -> Any: ...


@dataclass(frozen=True, slots=True)
class ValidatedAccessToken:
    principal: AuthenticatedPrincipal
    expires_at: datetime
    expires_in_s: float
    jti: str

    @property
    def auth_version(self) -> int:
        return self.principal.auth_version


class JwtCodec:
    """Issue and validate the platform's scoped HS256 access token."""

    def __init__(
        self,
        *,
        secret: str,
        expire_hours: int,
        wall_clock: Callable[[], datetime] = (
            lambda: datetime.now(UTC)
        ),
        issuer: str = "dh-ems",
        audience: str = "dh-ems-api",
    ) -> None:
        if (
            not isinstance(secret, str)
            or len(secret.encode("utf-8")) < 32
            or not 1 <= expire_hours <= 24
        ):
            raise AuthConfigurationError("invalid JWT configuration")
        self._secret = secret
        self._expire_hours = expire_hours
        self._wall_clock = wall_clock
        self._issuer = issuer
        self._audience = audience

    def issue(self, principal: AuthenticatedPrincipal) -> str:
        now = _aware_utc(self._wall_clock(), "JWT clock")
        try:
            username = _normalize_username(principal.username)
        except ValueError as exc:
            raise AuthConfigurationError(
                "invalid JWT principal"
            ) from exc
        if principal.role not in {"admin", "viewer"}:
            raise AuthConfigurationError("invalid JWT principal")
        if (
            isinstance(principal.auth_version, bool)
            or not isinstance(principal.auth_version, int)
            or principal.auth_version < 1
        ):
            raise AuthConfigurationError("invalid JWT principal")
        claims = {
            "sub": username,
            "name": principal.display_name or username,
            "role": principal.role,
            "ver": principal.auth_version,
            "iss": self._issuer,
            "aud": self._audience,
            "iat": int(now.timestamp()),
            "exp": int(
                (
                    now + timedelta(hours=self._expire_hours)
                ).timestamp()
            ),
            "jti": str(uuid.uuid4()),
        }
        token = jwt.encode(
            claims,
            self._secret,
            algorithm="HS256",
        )
        if not isinstance(token, str):
            raise AuthConfigurationError("invalid JWT encoder")
        return token

    def decode(self, token: str) -> AuthenticatedPrincipal:
        return self.decode_with_expiry(token).principal

    def decode_with_expiry(
        self,
        token: str,
    ) -> ValidatedAccessToken:
        if not isinstance(token, str) or not token or len(token) > 4096:
            raise TokenValidationError("invalid bearer token")
        try:
            claims = jwt.decode(
                token,
                self._secret,
                algorithms=["HS256"],
                issuer=self._issuer,
                audience=self._audience,
                options={
                    "require": [
                        "sub",
                        "role",
                        "iss",
                        "aud",
                        "iat",
                        "exp",
                        "jti",
                    ],
                    "verify_exp": False,
                    "verify_iat": False,
                },
            )
        except jwt.PyJWTError as exc:
            raise TokenValidationError("invalid bearer token") from exc
        now_value = _aware_utc(self._wall_clock(), "JWT clock")
        now = int(now_value.timestamp())
        issued_at = claims.get("iat")
        expires_at = claims.get("exp")
        username = claims.get("sub")
        display_name = claims.get("name")
        role = claims.get("role")
        token_id = claims.get("jti")
        # Tokens minted before issue #53 carry no "ver"; treat them as the
        # initial epoch so any later bump still invalidates them.
        auth_version = claims.get("ver", 1)
        if (
            isinstance(issued_at, bool)
            or not isinstance(issued_at, int)
            or isinstance(expires_at, bool)
            or not isinstance(expires_at, int)
            or expires_at <= now
            or issued_at > now + 60
            or not isinstance(username, str)
            or not username
            or role not in {"admin", "viewer"}
            or not isinstance(token_id, str)
            or not token_id
            or isinstance(auth_version, bool)
            or not isinstance(auth_version, int)
            or auth_version < 1
            or (
                display_name is not None
                and not isinstance(display_name, str)
            )
        ):
            raise TokenValidationError("invalid bearer token")
        try:
            normalized = _normalize_username(username)
        except ValueError as exc:
            raise TokenValidationError(
                "invalid bearer token"
            ) from exc
        principal = AuthenticatedPrincipal(
            username=normalized,
            display_name=display_name or normalized,
            role=role,
            auth_version=auth_version,
        )
        expiry = datetime.fromtimestamp(expires_at, tz=UTC)
        return ValidatedAccessToken(
            principal=principal,
            expires_at=expiry,
            expires_in_s=(expiry - now_value).total_seconds(),
            jti=token_id,
        )


class RedisLoginAttemptLimiter:
    """Share the five-attempt/15-minute lock across API processes."""

    _RESERVE_SCRIPT = """
local failures = tonumber(redis.call('GET', KEYS[1]) or '0')
local pending = redis.call('SCARD', KEYS[2])
if failures + pending >= tonumber(ARGV[1]) then
  return 0
end
redis.call('SADD', KEYS[2], ARGV[2])
redis.call('EXPIRE', KEYS[2], ARGV[3])
return 1
"""
    _FAILURE_SCRIPT = """
if redis.call('SREM', KEYS[2], ARGV[1]) == 0 then
  return tonumber(redis.call('GET', KEYS[1]) or '0')
end
local count = redis.call('INCR', KEYS[1])
if count == 1 then
  redis.call('EXPIRE', KEYS[1], ARGV[2])
end
return count
"""
    _SUCCESS_SCRIPT = """
redis.call('SREM', KEYS[2], ARGV[1])
redis.call('DEL', KEYS[1])
return 1
"""
    _RELEASE_SCRIPT = """
redis.call('SREM', KEYS[1], ARGV[1])
return 1
"""

    def __init__(
        self,
        redis: Any,
        *,
        max_failures: int = 5,
        window_s: int = 900,
        reservation_ttl_s: int = 30,
        key_prefix: str = "dcm:auth:failures:",
        pending_prefix: str = "dcm:auth:pending:",
    ) -> None:
        if (
            max_failures < 1
            or window_s < 1
            or reservation_ttl_s < 1
        ):
            raise ValueError("invalid login limiter configuration")
        self._redis = redis
        self._max_failures = max_failures
        self._window_s = window_s
        self._reservation_ttl_s = reservation_ttl_s
        self._key_prefix = key_prefix
        self._pending_prefix = pending_prefix

    async def reserve_attempt(
        self,
        username: str,
        *,
        client_ip: str = "",
    ) -> str | None:
        reservation = str(uuid.uuid4())
        identity = self._identity(username, client_ip)
        raw = await self._redis.eval(
            self._RESERVE_SCRIPT,
            2,
            self._key(identity),
            self._pending_key(identity),
            self._max_failures,
            reservation,
            self._reservation_ttl_s,
        )
        if raw == 0:
            return None
        if raw != 1:
            raise AuthenticationUnavailableError(
                "authentication state is invalid"
            )
        return reservation

    async def is_locked(
        self,
        username: str,
        *,
        client_ip: str = "",
    ) -> bool:
        raw = await self._redis.get(
            self._key(self._identity(username, client_ip))
        )
        if raw is None:
            return False
        try:
            count = int(_redis_text(raw))
        except ValueError as exc:
            raise AuthenticationUnavailableError(
                "authentication state is invalid"
            ) from exc
        return count >= self._max_failures

    async def record_failure(
        self,
        username: str,
        reservation: str,
        *,
        client_ip: str = "",
    ) -> int:
        identity = self._identity(username, client_ip)
        raw = await self._redis.eval(
            self._FAILURE_SCRIPT,
            2,
            self._key(identity),
            self._pending_key(identity),
            reservation,
            self._window_s,
        )
        if isinstance(raw, bool):
            raise AuthenticationUnavailableError(
                "authentication state is invalid"
            )
        try:
            return int(raw)
        except (TypeError, ValueError) as exc:
            raise AuthenticationUnavailableError(
                "authentication state is invalid"
            ) from exc

    async def record_success(
        self,
        username: str,
        reservation: str,
        *,
        client_ip: str = "",
    ) -> None:
        identity = self._identity(username, client_ip)
        raw = await self._redis.eval(
            self._SUCCESS_SCRIPT,
            2,
            self._key(identity),
            self._pending_key(identity),
            reservation,
        )
        if raw != 1:
            raise AuthenticationUnavailableError(
                "authentication state is invalid"
            )

    async def release_reservation(
        self,
        username: str,
        reservation: str,
        *,
        client_ip: str = "",
    ) -> None:
        identity = self._identity(username, client_ip)
        raw = await self._redis.eval(
            self._RELEASE_SCRIPT,
            1,
            self._pending_key(identity),
            reservation,
        )
        if raw != 1:
            raise AuthenticationUnavailableError(
                "authentication state is invalid"
            )

    async def clear(
        self,
        username: str,
        *,
        client_ip: str = "",
    ) -> None:
        identity = self._identity(username, client_ip)
        await self._redis.delete(
            self._key(identity),
            self._pending_key(identity),
        )

    def _identity(self, username: str, client_ip: str) -> str:
        # Scope lockouts to username+source IP so one client cannot lock
        # an account for the whole network (issue #15).
        ip = (client_ip or "unknown").strip() or "unknown"
        if len(ip) > 64 or any(ch in ip for ch in ("\n", "\r", "\0")):
            ip = "unknown"
        return f"{_normalize_username(username)}|{ip}"

    def _key(self, identity: str) -> str:
        return f"{self._key_prefix}{identity}"

    def _pending_key(self, identity: str) -> str:
        return f"{self._pending_prefix}{identity}"


@dataclass(frozen=True, slots=True)
class _MockAccount:
    username: str
    display_name: str
    role: Literal["admin", "viewer"]
    password: str


class MockCredentialVerifier:
    """Verify dev-only accounts without persisting their passwords."""

    def __init__(self, raw_users: str) -> None:
        accounts: dict[str, _MockAccount] = {}
        if not isinstance(raw_users, str) or not raw_users.strip():
            raise AuthConfigurationError(
                "MOCK_AD_USERS must not be empty"
            )
        for raw_account in raw_users.split(","):
            parts = raw_account.split(":", 2)
            if len(parts) != 3:
                raise AuthConfigurationError(
                    "invalid MOCK_AD_USERS entry"
                )
            raw_username, raw_role, password = parts
            display_name = raw_username.strip()
            username = _normalize_username(display_name)
            if (
                not username
                or raw_role not in {"admin", "viewer"}
                or not password
                or username in accounts
            ):
                raise AuthConfigurationError(
                    "invalid MOCK_AD_USERS entry"
                )
            accounts[username] = _MockAccount(
                username=username,
                display_name=display_name,
                role=raw_role,
                password=password,
            )
        self._accounts = accounts

    async def verify(
        self,
        username: str,
        password: str,
    ) -> AuthenticatedPrincipal | None:
        return self.verify_sync(username, password)

    def verify_sync(
        self,
        username: str,
        password: str,
    ) -> AuthenticatedPrincipal | None:
        account = self._accounts.get(_normalize_username(username))
        stored = "" if account is None else account.password
        matched = hmac.compare_digest(
            stored.encode("utf-8"),
            password.encode("utf-8"),
        )
        if account is None or not matched:
            return None
        return AuthenticatedPrincipal(
            username=account.username,
            display_name=account.display_name,
            role=account.role,
        )


class LdapCredentialVerifier:
    """Use a service bind for discovery, then bind as the user."""

    _ATTRIBUTES = ("sAMAccountName", "displayName", "memberOf")

    def __init__(
        self,
        *,
        url: str,
        base_dn: str,
        bind_user: str,
        bind_password: str,
        admin_group: str,
        viewer_group: str,
        connection_factory: Callable[
            [object, str, str],
            Any,
        ]
        | None = None,
    ) -> None:
        parsed = urlsplit(url)
        if (
            parsed.scheme.lower() != "ldaps"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or parsed.path not in {"", "/"}
            or not base_dn
            or not bind_user
            or not bind_password
            or not admin_group
            or not viewer_group
        ):
            raise AuthConfigurationError("invalid LDAP configuration")
        tls = Tls(validate=ssl.CERT_REQUIRED)
        self._server = Server(
            parsed.hostname,
            port=parsed.port or 636,
            use_ssl=True,
            tls=tls,
            connect_timeout=5,
        )
        self._base_dn = base_dn
        self._bind_user = bind_user
        self._bind_password = bind_password
        self._admin_group = admin_group
        self._viewer_group = viewer_group
        self._connection_factory = (
            connection_factory or _ldap_connection
        )

    async def verify(
        self,
        username: str,
        password: str,
    ) -> AuthenticatedPrincipal | None:
        try:
            return await asyncio.to_thread(
                self._verify_sync,
                _normalize_username(username),
                password,
            )
        except AuthenticationUnavailableError:
            raise
        except Exception as exc:
            raise AuthenticationUnavailableError(
                "LDAP authentication failed"
            ) from exc

    def _verify_sync(
        self,
        username: str,
        password: str,
    ) -> AuthenticatedPrincipal | None:
        service = self._connection_factory(
            self._server,
            self._bind_user,
            self._bind_password,
        )
        try:
            if not service.bind():
                raise AuthenticationUnavailableError(
                    "LDAP service bind failed"
                )
            search_filter = (
                "(&(objectClass=user)(sAMAccountName="
                f"{escape_filter_chars(username)}))"
            )
            if not service.search(
                self._base_dn,
                search_filter,
                attributes=self._ATTRIBUTES,
                size_limit=2,
            ):
                raise AuthenticationUnavailableError(
                    "LDAP search failed"
                )
            entries = list(service.entries)
            if len(entries) != 1:
                return None
            entry = entries[0]
            entry_dn = getattr(entry, "entry_dn", "")
            account_name = _ldap_attribute(entry, "sAMAccountName")
            display_name = (
                _ldap_attribute(entry, "displayName")
                or account_name
            )
            groups = _ldap_attribute_values(entry, "memberOf")
            role = self._map_role(groups)
            if (
                not entry_dn
                or not account_name
                or role is None
            ):
                return None
        finally:
            service.unbind()

        user_connection = self._connection_factory(
            self._server,
            entry_dn,
            password,
        )
        try:
            if not user_connection.bind():
                if _ldap_result_code(user_connection) == 49:
                    return None
                raise AuthenticationUnavailableError(
                    "LDAP user bind failed"
                )
        finally:
            user_connection.unbind()
        return AuthenticatedPrincipal(
            username=_normalize_username(account_name),
            display_name=display_name,
            role=role,
        )

    def _map_role(
        self,
        groups: tuple[str, ...],
    ) -> Literal["admin", "viewer"] | None:
        if any(
            _ldap_group_matches(self._admin_group, group)
            for group in groups
        ):
            return "admin"
        if any(
            _ldap_group_matches(self._viewer_group, group)
            for group in groups
        ):
            return "viewer"
        return None


class DatabaseUserRepository:
    """Refresh the cached role and write login audit in one transaction."""

    def __init__(self, database: DatabaseProvider) -> None:
        self._database = database

    async def record_login(
        self,
        principal: AuthenticatedPrincipal,
        *,
        client_ip: str,
    ) -> AuthenticatedPrincipal:
        async with self._database.session() as session:
            result = await session.execute(
                text(
                    """
                    SELECT display_name, role, enabled, auth_version
                    FROM users
                    WHERE username = :username
                    FOR UPDATE
                    """
                ),
                {"username": principal.username},
            )
            existing = result.mappings().one_or_none()
            if (
                existing is not None
                and not bool(existing["enabled"])
            ):
                raise AccountDisabledError
            before = (
                None
                if existing is None
                else {
                    "display_name": existing["display_name"],
                    "role": existing["role"],
                }
            )
            # An AD group change is a privilege change: burn the epoch so the
            # tokens minted under the previous role stop being accepted
            # (issue #53).
            previous_version = (
                1
                if existing is None
                else _positive_int(existing["auth_version"])
            )
            role_changed = (
                existing is not None
                and existing["role"] != principal.role
            )
            auth_version = previous_version + 1 if role_changed else (
                previous_version
            )
            after = {
                "display_name": (
                    principal.display_name or principal.username
                ),
                "role": principal.role,
            }
            await session.execute(
                text(
                    """
                    INSERT INTO users (
                      username, display_name, role, last_login,
                      auth_version
                    )
                    VALUES (
                      :username, :display_name, :role, now(),
                      :auth_version
                    )
                    ON CONFLICT (username) DO UPDATE SET
                      display_name = EXCLUDED.display_name,
                      role = EXCLUDED.role,
                      last_login = EXCLUDED.last_login,
                      auth_version = EXCLUDED.auth_version
                    """
                ),
                {
                    "username": principal.username,
                    "display_name": after["display_name"],
                    "role": principal.role,
                    "auth_version": auth_version,
                },
            )
            await session.execute(
                text(
                    """
                    INSERT INTO audit_logs (
                      username, action, object_type, object_id,
                      before, after, client_ip
                    )
                    VALUES (
                      :username, 'login', 'user', :username,
                      CAST(:before AS jsonb), CAST(:after AS jsonb),
                      :client_ip
                    )
                    """
                ),
                {
                    "username": principal.username,
                    "before": json.dumps(
                        before,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                    "after": json.dumps(
                        after,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                    "client_ip": client_ip,
                },
            )
            await session.commit()
        return AuthenticatedPrincipal(
            username=principal.username,
            display_name=str(after["display_name"]),
            role=principal.role,
            auth_version=auth_version,
        )


async def publish_session_state(
    redis: Any,
    principal: AuthenticatedPrincipal,
    *,
    ttl_s: int,
    disabled: bool = False,
) -> None:
    """Mirror the authoritative epoch so every API process can enforce it."""
    username = _normalize_username(principal.username)
    await store_session_state(
        redis,
        username,
        SessionState(
            auth_version=principal.auth_version,
            disabled=disabled,
            role=principal.role,
        ),
        ttl_s=ttl_s,
    )


async def revoke_user_sessions(
    redis: Any,
    *,
    username: str,
    auth_version: int,
    role: Literal["admin", "viewer"] | None = None,
    disabled: bool = False,
    ttl_s: int,
) -> None:
    """Invalidate every live token for a user and unseat their WebSockets."""
    normalized = _normalize_username(username)
    await store_session_state(
        redis,
        normalized,
        SessionState(
            auth_version=auth_version,
            disabled=disabled,
            role=role,
        ),
        ttl_s=ttl_s,
    )
    await redis.publish(
        REVOCATION_CHANNEL,
        user_revocation_message(normalized, auth_version),
    )


def _positive_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return 1
    return value


class AuthenticationService:
    def __init__(
        self,
        *,
        verifier: CredentialVerifier,
        limiter: LoginAttemptLimiter,
        repository: UserRepository,
        token_codec: JwtCodec,
        redis: Any | None = None,
        state_ttl_s: int = default_state_ttl_s(8),
    ) -> None:
        self._verifier = verifier
        self._limiter = limiter
        self._repository = repository
        self._token_codec = token_codec
        self._redis = redis
        self._state_ttl_s = state_ttl_s

    async def login(
        self,
        *,
        username: str,
        password: str,
        client_ip: str,
    ) -> AuthenticationResult:
        reservation: str | None = None
        try:
            normalized = _normalize_username(username)
            reservation = await self._limiter.reserve_attempt(
                normalized,
                client_ip=client_ip,
            )
            if reservation is None:
                raise InvalidCredentialsError
            principal = await self._verifier.verify(
                normalized,
                password,
            )
            if (
                principal is None
                or principal.username != normalized
            ):
                await self._limiter.record_failure(
                    normalized,
                    reservation,
                    client_ip=client_ip,
                )
                reservation = None
                raise InvalidCredentialsError
            try:
                persisted = await self._repository.record_login(
                    principal,
                    client_ip=client_ip,
                )
            except AccountDisabledError:
                await self._limiter.record_failure(
                    normalized,
                    reservation,
                    client_ip=client_ip,
                )
                reservation = None
                raise InvalidCredentialsError from None
            await self._limiter.record_success(
                normalized,
                reservation,
                client_ip=client_ip,
            )
            reservation = None
        except ValueError:
            if reservation is not None:
                await self._release_reservation(
                    normalized,
                    reservation,
                    client_ip=client_ip,
                )
            raise InvalidCredentialsError from None
        except (InvalidCredentialsError, AuthenticationUnavailableError):
            if reservation is not None:
                await self._release_reservation(
                    normalized,
                    reservation,
                    client_ip=client_ip,
                )
            raise
        except Exception as exc:
            if reservation is not None:
                await self._release_reservation(
                    normalized,
                    reservation,
                    client_ip=client_ip,
                )
            raise AuthenticationUnavailableError(
                "authentication dependency failed"
            ) from exc
        if self._redis is not None:
            # Mirror the epoch before handing out the token, otherwise a bump
            # that landed during login could be overwritten by a stale value.
            try:
                await publish_session_state(
                    self._redis,
                    persisted,
                    ttl_s=self._state_ttl_s,
                )
            except Exception as exc:
                raise AuthenticationUnavailableError(
                    "authentication dependency failed"
                ) from exc
        return AuthenticationResult(
            token=self._token_codec.issue(persisted),
            user=persisted,
        )

    async def revoke_token(
        self,
        *,
        jti: str,
        expires_at: datetime,
        redis: Any,
    ) -> None:
        """Put jti on a denylist until natural JWT expiry (issue #14)."""
        if not jti or not isinstance(jti, str) or len(jti) > 128:
            raise TokenValidationError("invalid bearer token")
        now = datetime.now(UTC)
        ttl = max(1, int((expires_at - now).total_seconds()))
        await redis.set(
            revoked_key(jti),
            "1",
            ex=ttl,
        )
        # Denylisting only stops the next request; established WebSockets need
        # an explicit notice to drop now rather than at token expiry (#53).
        await redis.publish(
            REVOCATION_CHANNEL,
            jti_revocation_message(jti),
        )

    async def _release_reservation(
        self,
        username: str,
        reservation: str,
        *,
        client_ip: str = "",
    ) -> None:
        try:
            await self._limiter.release_reservation(
                username,
                reservation,
                client_ip=client_ip,
            )
        except Exception:
            # The short reservation TTL is the fail-safe when Redis is down.
            return


def build_authentication_service(
    *,
    settings: Settings,
    redis: Any,
    database: DatabaseProvider,
    token_codec: JwtCodec,
) -> AuthenticationService:
    verifier: CredentialVerifier
    if settings.mock_ad:
        verifier = MockCredentialVerifier(
            settings.mock_ad_users.get_secret_value()
        )
    else:
        verifier = LdapCredentialVerifier(
            url=settings.ad_url,
            base_dn=settings.ad_base_dn,
            bind_user=settings.ad_bind_user,
            bind_password=(
                settings.ad_bind_password.get_secret_value()
            ),
            admin_group=settings.ad_group_admin,
            viewer_group=settings.ad_group_viewer,
        )
    return AuthenticationService(
        verifier=verifier,
        limiter=RedisLoginAttemptLimiter(redis),
        repository=DatabaseUserRepository(database),
        token_codec=token_codec,
        redis=redis,
        state_ttl_s=default_state_ttl_s(settings.jwt_expire_hours),
    )


def _ldap_connection(
    server: object,
    user: str,
    password: str,
) -> Connection:
    return Connection(
        server,
        user=user,
        password=password,
        auto_bind=False,
        auto_referrals=False,
        raise_exceptions=False,
        receive_timeout=5,
    )


def _ldap_attribute(entry: object, name: str) -> str:
    attribute = getattr(entry, name, None)
    value = getattr(attribute, "value", None)
    return value if isinstance(value, str) else ""


def _ldap_attribute_values(
    entry: object,
    name: str,
) -> tuple[str, ...]:
    attribute = getattr(entry, name, None)
    values = getattr(attribute, "values", ())
    if not isinstance(values, (list, tuple)):
        return ()
    return tuple(value for value in values if isinstance(value, str))


def _ldap_result_code(connection: object) -> int | None:
    result = getattr(connection, "result", None)
    if not isinstance(result, dict):
        return None
    code = result.get("result")
    if isinstance(code, bool):
        return None
    try:
        return int(code)
    except (TypeError, ValueError):
        return None


def _ldap_group_matches(expected: str, actual_dn: str) -> bool:
    expected_folded = expected.strip().casefold()
    actual_folded = actual_dn.strip().casefold()
    if "=" in expected_folded:
        return hmac.compare_digest(expected_folded, actual_folded)
    return actual_folded.startswith(f"cn={expected_folded},") or (
        actual_folded == f"cn={expected_folded}"
    )


def _normalize_username(username: str) -> str:
    if not isinstance(username, str):
        raise ValueError("invalid username")
    normalized = username.strip().casefold()
    if (
        not normalized
        or len(normalized) > 128
        or any(ord(character) < 32 for character in normalized)
    ):
        raise ValueError("invalid username")
    return normalized


def _aware_utc(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError(f"invalid {name}")
    return value.astimezone(UTC)


def _redis_text(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8")
    return str(value)
