"""Password (and API key) hashing with argon2id.

``PasswordHasher`` wraps ``argon2-cffi`` behind three methods so the rest of
the code never touches the library directly. The cost parameters are chosen
per instance: production uses the RFC 9106 "low memory" profile, tests pass
``FAST_INSECURE_PARAMETERS`` to the constructor so that hashing costs
microseconds instead of tens of milliseconds. There is no global switch.
"""

from __future__ import annotations

from argon2 import Parameters
from argon2 import PasswordHasher as _Argon2Hasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from argon2.profiles import CHEAPEST, RFC_9106_LOW_MEMORY

DEFAULT_PARAMETERS: Parameters = RFC_9106_LOW_MEMORY
"""argon2id, time cost 3, 64 MiB memory, parallelism 4 (RFC 9106 second recommendation)."""

FAST_INSECURE_PARAMETERS: Parameters = CHEAPEST
"""The cheapest valid argon2id parameters. For tests only, never for real credentials."""


class PasswordHasher:
    """Hash and verify secrets with argon2id.

    The encoded hash carries its own parameters and salt, so verification
    works for hashes produced with other parameters; ``needs_rehash`` tells
    whether a stored hash should be upgraded to this instance's parameters.
    """

    def __init__(self, parameters: Parameters = DEFAULT_PARAMETERS) -> None:
        self._hasher = _Argon2Hasher.from_parameters(parameters)

    def hash(self, secret: str) -> str:
        """Return the encoded argon2id hash of ``secret`` (with a fresh random salt)."""
        return self._hasher.hash(secret)

    def verify(self, encoded_hash: str, secret: str) -> bool:
        """Return whether ``secret`` matches ``encoded_hash``.

        A malformed hash counts as a mismatch instead of raising: the caller
        reacts the same way (credentials rejected) and the stored value is
        clearly not a usable password hash.
        """
        try:
            return self._hasher.verify(encoded_hash, secret)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False

    def needs_rehash(self, encoded_hash: str) -> bool:
        """Return whether ``encoded_hash`` was made with parameters other than this instance's."""
        try:
            return self._hasher.check_needs_rehash(encoded_hash)
        except InvalidHashError:
            return True
