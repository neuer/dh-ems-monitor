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
        principal = codec.decode(token)
    except TokenValidationError:
        raise _unauthorized() from None
    request.state.principal = principal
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
