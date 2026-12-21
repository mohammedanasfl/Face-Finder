"""Passwords and tokens.

Three kinds of credentials:
  * Password:      hashed with Argon2id (slow on purpose, so stolen hashes are hard
                   to crack). Only admins have one.
  * Access token:  a JWT valid for 15 minutes, sent as "Authorization: Bearer ...".
                   Checking it needs no database lookup of the token itself.
  * Refresh token: a long random string, valid for 14 days, used only to get new
                   tokens. We store just its SHA-256 hash (see auth/models.py).
  * Guest token:   a JWT for one attendee and one event, valid for 2 hours.

Why plain SHA-256 is enough for refresh tokens but not for passwords: a refresh
token is 256 random bits, so nobody can guess it from its hash. Passwords are
short and human-chosen, so they need a deliberately slow hash.
"""

import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.config import get_settings

TokenType = Literal["access", "guest"]
ALGORITHM = "HS256"
ISSUER = "facefind"

_hasher = PasswordHasher()  # Argon2id with the library's recommended settings
# Used to spend the same time on unknown emails as on real ones (see verify_password).
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    """True if the password matches.

    Pass None when the email doesn't exist: we still run a full hash check against
    a dummy, so the response time doesn't reveal which emails have accounts.
    """
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def password_needs_rehash(password_hash: str) -> bool:
    """True when the hash was made with older, weaker settings."""
    return _hasher.check_needs_rehash(password_hash)


def _encode(claims: dict[str, Any], ttl_s: int) -> str:
    now = datetime.now(UTC)
    payload = {**claims, "iss": ISSUER, "iat": now, "exp": now + timedelta(seconds=ttl_s)}
    secret = get_settings().jwt_secret_key.get_secret_value()
    return jwt.encode(payload, secret, algorithm=ALGORITHM)


def create_access_token(user_id: uuid.UUID, ttl_s: int | None = None) -> str:
    ttl = get_settings().access_token_ttl_s if ttl_s is None else ttl_s
    return _encode({"sub": str(user_id), "typ": "access"}, ttl)


def create_guest_token(guest_session_id: uuid.UUID, event_id: uuid.UUID, ttl_s: int) -> str:
    return _encode({"sub": str(guest_session_id), "typ": "guest", "event": str(event_id)}, ttl_s)


def decode_token(token: str, expected_type: TokenType) -> dict[str, Any]:
    """Check the signature, expiry and type of a JWT and return its claims.

    Raises jwt.PyJWTError if anything is wrong. The type check stops a guest token
    from being used as an admin token, even though both are signed with one key.
    """
    secret = get_settings().jwt_secret_key.get_secret_value()
    claims: dict[str, Any] = jwt.decode(
        token,
        secret,
        algorithms=[ALGORITHM],  # never let the token choose its own algorithm
        issuer=ISSUER,
        options={"require": ["exp", "iat", "sub", "typ"]},
    )
    if claims["typ"] != expected_type:
        raise jwt.InvalidTokenError(f"expected a {expected_type} token")
    return claims


def new_refresh_token() -> tuple[str, bytes]:
    """A new refresh token and the hash we store for it."""
    token = secrets.token_urlsafe(32)
    return token, hash_refresh_token(token)


def hash_refresh_token(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()
