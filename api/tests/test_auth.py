"""Unit tests for get_current_user. No running server needed:
we create our own key pair and sign test tokens with it."""

import time
from typing import Annotated, Any
from uuid import uuid4

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.config import get_settings
from core.auth import CurrentUser, get_current_user, get_jwks_client

settings = get_settings()

PRIVATE_KEY = ec.generate_private_key(ec.SECP256R1())
OTHER_PRIVATE_KEY = ec.generate_private_key(ec.SECP256R1())


class FakeJWKSClient:
    """Stands in for PyJWKClient: always returns our test public key."""

    def get_signing_key_from_jwt(self, token: str) -> jwt.PyJWK:
        jwk: dict[str, Any] = jwt.algorithms.ECAlgorithm.to_jwk(PRIVATE_KEY.public_key(), as_dict=True)
        return jwt.PyJWK({**jwk, "alg": "ES256", "kid": "test-key"})


def make_token(
    key: ec.EllipticCurvePrivateKey = PRIVATE_KEY,
    expires_in: int = 3600,
    audience: str = settings.jwt_audience,
) -> tuple[str, str]:
    user_id = str(uuid4())
    now = int(time.time())
    payload = {
        "sub": user_id,
        "email": "test@example.com",
        "aud": audience,
        "iss": settings.jwt_issuer,
        "role": "authenticated",
        "iat": now,
        "exp": now + expires_in,
    }
    token = jwt.encode(payload, key, algorithm="ES256", headers={"kid": "test-key"})
    return token, user_id


# A tiny app with one protected route, so we test only the dependency.
test_app = FastAPI()


@test_app.get("/whoami")
def whoami(user: Annotated[CurrentUser, Depends(get_current_user)]) -> dict[str, str | None]:
    return {"user_id": str(user.user_id), "email": user.email}


test_app.dependency_overrides[get_jwks_client] = FakeJWKSClient
client = TestClient(test_app)


def test_valid_token_returns_user() -> None:
    token, user_id = make_token()

    response = client.get("/whoami", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    assert response.json() == {"user_id": user_id, "email": "test@example.com"}


def test_expired_token_is_rejected() -> None:
    token, _ = make_token(expires_in=-60)

    response = client.get("/whoami", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401
    assert response.json()["detail"] == "Token expired"


def test_wrong_signature_is_rejected() -> None:
    token, _ = make_token(key=OTHER_PRIVATE_KEY)

    response = client.get("/whoami", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid token"


def test_wrong_audience_is_rejected() -> None:
    token, _ = make_token(audience="anon")

    response = client.get("/whoami", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Basic abc"}, {"Authorization": "Bearer"}])
def test_missing_bearer_token_is_rejected(headers: dict[str, str]) -> None:
    response = client.get("/whoami", headers=headers)

    assert response.status_code == 401
