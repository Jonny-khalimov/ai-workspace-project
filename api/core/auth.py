"""Verify Supabase access tokens (JWTs) and expose the current user."""

from functools import lru_cache
from typing import Annotated, Any
from uuid import UUID

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from app.config import Settings, get_settings
from core.observability.usage import bind_usage

# Asymmetric algorithms only. Never accept HS256 here: with a public JWKS,
# allowing HMAC would let an attacker sign tokens using the public key as the secret.
ALLOWED_ALGORITHMS = ["ES256", "RS256"]

bearer_scheme = HTTPBearer(auto_error=False)


class CurrentUser(BaseModel):
    user_id: UUID
    email: str | None
    # The verified token claims; passed to Postgres so RLS knows who is asking.
    claims: dict[str, Any]
    # The raw token, forwarded to Supabase Storage so Storage RLS also sees this user.
    # repr=False: never printed in logs or error messages.
    access_token: str = Field(default="", repr=False)


@lru_cache
def get_jwks_client() -> jwt.PyJWKClient:
    """One shared client; it caches Supabase's public keys for 5 minutes."""
    return jwt.PyJWKClient(get_settings().jwks_url, cache_jwk_set=True, lifespan=300)


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    jwks_client: Annotated[jwt.PyJWKClient, Depends(get_jwks_client)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> CurrentUser:
    """FastAPI dependency: returns the user, or raises 401.

    A plain `def` (not `async def`) on purpose: fetching the JWKS is blocking
    network I/O, so FastAPI runs this in a thread pool.
    """
    if credentials is None:
        raise _unauthorized("Missing bearer token")

    token = credentials.credentials
    try:
        # Picks the public key whose `kid` matches the token header.
        signing_key = jwks_client.get_signing_key_from_jwt(token)
        claims: dict[str, Any] = jwt.decode(
            token,
            signing_key,
            algorithms=ALLOWED_ALGORITHMS,
            audience=settings.jwt_audience,
            issuer=settings.jwt_issuer,
            options={"require": ["exp", "sub", "aud", "iss"]},
        )
        user_id = UUID(claims["sub"])
    except jwt.ExpiredSignatureError as exc:
        raise _unauthorized("Token expired") from exc
    except jwt.PyJWKClientConnectionError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Cannot reach the auth server to verify the token",
        ) from exc
    except (jwt.PyJWTError, ValueError) as exc:
        raise _unauthorized("Invalid token") from exc

    bind_usage(user_id=user_id)  # LLM calls of this request are attributed to this verified user
    return CurrentUser(user_id=user_id, email=claims.get("email"), claims=claims, access_token=token)


def get_optional_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    jwks_client: Annotated[jwt.PyJWKClient, Depends(get_jwks_client)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> CurrentUser | None:
    """For public endpoints that give logged-in users more: None without a token. A token that is
    sent must still be valid (a broken one is a 401, not silently "anonymous")."""
    return get_current_user(credentials, jwks_client, settings) if credentials else None
