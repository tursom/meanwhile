"""Password and opaque credential primitives, independent of the account schema."""

import secrets
from contextlib import contextmanager
from hashlib import sha256
from threading import BoundedSemaphore

from argon2 import PasswordHasher, Type
from argon2.exceptions import (
    HashingError,
    InvalidHashError,
    VerificationError,
    VerifyMismatchError,
)


class AccountError(Exception):
    def __init__(self, status: int, detail: str):
        self.status = status
        self.detail = detail
        super().__init__(detail)


_hasher = PasswordHasher(type=Type.ID, time_cost=3, memory_cost=65536, parallelism=1)
_slots = BoundedSemaphore(2)


def valid_password(password):
    return (isinstance(password, str) and 12 <= len(password) <= 256 and password.strip() != ''
            and '\0' not in password and not any(0xd800 <= ord(c) <= 0xdfff for c in password))


@contextmanager
def _hash_slot():
    if not _slots.acquire(blocking=False):
        raise AccountError(429, 'password_service_busy')
    try:
        yield
    except (HashingError, InvalidHashError, VerificationError):
        raise AccountError(503, 'password_service_unavailable') from None
    finally:
        _slots.release()


def encode_password(password):
    if not valid_password(password):
        raise AccountError(400, 'invalid_password')
    with _hash_slot():
        return _hasher.hash(password)


def matches(encoded, password):
    valid = valid_password(password)
    with _hash_slot():
        if not encoded or not valid:
            # Unknown accounts and malformed inputs pay the same bounded cost.
            _hasher.hash(password if valid else 'invalid password')
            return False
        try:
            return _hasher.verify(encoded, password)
        except VerifyMismatchError:
            return False


def secret():
    return secrets.token_urlsafe(32)


def digest(value):
    if not isinstance(value, str) or len(value) != 43 or not value.isascii():
        return None
    return sha256(value.encode('ascii')).hexdigest()
