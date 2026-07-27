from __future__ import annotations

from typing import Any

from fastapi import Depends, HTTPException, Request, status

from app.api.auth import (
    AuthenticatedPrincipal,
    JwtCodec,
    TokenValidationError,
    ValidatedAccessToken,
)


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="authentication required",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def validate_access_token(
    *,
    codec: JwtCodec,
    token: str,
    redis: Any | None,
    env: str = "dev",
) -> ValidatedAccessToken:
    """Decode JWT and enforce jti / disabled denylist (HTTP + WebSocket)."""
    access = codec.decode_with_expiry(token)
    if redis is None:
        return access
    try:
        revoked = await redis.get(f"dcm:auth:revoked:{access.jti}")
        disabled = await redis.get(
            f"dcm:auth:disabled:{access.principal.username}"
        )
    except Exception:
        if env == "prod":
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="authentication service unavailable",
            ) from None
        return access
    if revoked is not None or disabled is not None:
        raise TokenValidationError("token revoked")
    return access


async def require_authenticated(
    request: Request,
) -> AuthenticatedPrincipal:
    authorization = request.headers.get("authorization")
    if not isinstance(authorization, str):
        raise _unauthorized()
    scheme, separator, token = authorization.partition(" ")
    if (
        not separator
        or scheme.casefold() != "bearer"
        or not token
        or " " in token
    ):
        raise _unauthorized()
    codec = getattr(request.app.state, "token_codec", None)
    if not isinstance(codec, JwtCodec):
        raise _unauthorized()
    settings = getattr(request.app.state, "settings", None)
    env = getattr(settings, "env", "dev") if settings is not None else "dev"
    redis = getattr(request.app.state, "redis", None)
    try:
        access = await validate_access_token(
            codec=codec,
            token=token,
            redis=redis,
            env=env,
        )
    except TokenValidationError:
        raise _unauthorized() from None
    except HTTPException:
        raise

    request.state.principal = access.principal
    request.state.access_token = access
    return access.principal


async def require_admin(
    principal: AuthenticatedPrincipal = Depends(
        require_authenticated
    ),
) -> AuthenticatedPrincipal:
    if principal.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="administrator role required",
        )
    return principal
