"""PasswordHasher: argon2id hashing, verification and rehash detection."""

from __future__ import annotations

import pytest
from argon2 import Parameters, Type

from pressline.auth.passwords import FAST_INSECURE_PARAMETERS, PasswordHasher

FAST = PasswordHasher(FAST_INSECURE_PARAMETERS)
OTHER_PARAMETERS = Parameters(
    type=Type.ID, version=19, salt_len=8, hash_len=8, time_cost=1, memory_cost=16, parallelism=1
)


def test_hash_is_argon2id_and_salted() -> None:
    first, second = FAST.hash("correct horse"), FAST.hash("correct horse")
    assert first.startswith("$argon2id$")
    assert first != second


def test_verify_accepts_the_password_and_rejects_others() -> None:
    encoded = FAST.hash("correct horse")
    assert FAST.verify(encoded, "correct horse")
    assert not FAST.verify(encoded, "correct horse ")
    assert not FAST.verify(encoded, "")


@pytest.mark.parametrize("garbage", ["", "plain-text", "$argon2id$v=19$broken"])
def test_malformed_hash_never_verifies_and_needs_rehash(garbage: str) -> None:
    assert not FAST.verify(garbage, "anything")
    assert FAST.needs_rehash(garbage)


def test_hash_from_other_parameters_verifies_but_needs_rehash() -> None:
    old = PasswordHasher(OTHER_PARAMETERS).hash("correct horse")
    assert FAST.verify(old, "correct horse")
    assert FAST.needs_rehash(old)
    assert not FAST.needs_rehash(FAST.hash("correct horse"))


def test_default_parameters_are_production_strength() -> None:
    encoded = PasswordHasher().hash("correct horse")
    assert "m=65536,t=3,p=4" in encoded
