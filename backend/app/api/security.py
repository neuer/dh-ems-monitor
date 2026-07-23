from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from fastapi import HTTPException, Request, status


@dataclass(frozen=True, slots=True)
class AuthenticatedPrincipal:
    username: str
    role: Literal["admin", "viewer"]


async def require_admin(
    request: Request,
) -> AuthenticatedPrincipal:
    """Fail closed until T3 authentication attaches a principal."""
    principal = getattr(request.state, "principal", None)
    if not isinstance(principal, AuthenticatedPrincipal):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="authentication required",
        )
    if principal.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="administrator role required",
        )
    return principal
