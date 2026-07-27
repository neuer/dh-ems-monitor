from __future__ import annotations

from fastapi import Depends, HTTPException, Request, status

from app.api.auth import (
    AuthenticatedPrincipal,
    JwtCodec,
    TokenValidationError,
)


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="authentication required",
        headers={"WWW-Authenticate": "Bearer"},
    )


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
    try:
        access = codec.decode_with_expiry(token)
    except TokenValidationError:
        raise _unauthorized() from None

    # jti denylist (logout / forced revoke) — issue #14
    redis = getattr(request.app.state, "redis", None)
    principal = access.principal
    if redis is not None:
        try:
            revoked = await redis.get(f"dcm:auth:revoked:{access.jti}")
            disabled = await redis.get(
                f"dcm:auth:disabled:{principal.username}"
            )
        except Exception:
            settings = getattr(request.app.state, "settings", None)
            # Prod fail-closed when the denylist backend is unreachable.
            if settings is not None and settings.env == "prod":
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="authentication service unavailable",
                ) from None
            revoked = None
            disabled = None
        if revoked is not None or disabled is not None:
            raise _unauthorized()

    request.state.principal = principal
    request.state.access_token = access
    return principal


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
