"""Offline: invite tokens. The database hash function must give the same hash as Python
(checked against Postgres in the integration tests)."""

import hashlib

from app.invites import new_token, token_hash


def test_tokens_are_long_random_and_url_safe() -> None:
    tokens = {new_token() for _ in range(100)}
    assert len(tokens) == 100
    assert all(len(t) >= 43 and all(c.isalnum() or c in "-_" for c in t) for t in tokens)


def test_only_the_sha256_hash_is_stored() -> None:
    assert token_hash("abc") == hashlib.sha256(b"abc").hexdigest()
    assert len(token_hash(new_token())) == 64
