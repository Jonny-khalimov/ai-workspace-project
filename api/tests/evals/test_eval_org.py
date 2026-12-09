"""Offline: the eval user's random password always meets the local Supabase Auth policy
(at least one letter and one digit), so the smoke eval cannot fail by bad luck."""

import re

from evals.eval_org import random_password


def test_random_password_always_has_a_letter_and_a_digit() -> None:
    for _ in range(2000):  # token_urlsafe alone misses a digit ~0.4% of the time: ~8 misses here
        password = random_password()
        assert re.search(r"[A-Za-z]", password) and re.search(r"[0-9]", password), password
        assert len(password) >= 8


def test_random_passwords_differ() -> None:
    assert len({random_password() for _ in range(100)}) == 100
