"""Password hashing and HS256 JSON Web Tokens, standard library only."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import secrets
import time

PBKDF2_ITERATIONS = 260_000
PBKDF2_ALGORITHM = "pbkdf2_sha256"
JWT_ALGORITHM = "HS256"


class TokenError(Exception):
    """Raised when a token is missing, malformed, forged or expired."""


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def hash_password(password: str, *, iterations: int = PBKDF2_ITERATIONS) -> str:
    """Return a salted PBKDF2-SHA256 hash in ``algorithm$iterations$salt$hash`` form."""
    if not password:
        raise ValueError("password must not be empty")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"{PBKDF2_ALGORITHM}${iterations}${_b64encode(salt)}${_b64encode(digest)}"


def verify_password(password: str, stored: str) -> bool:
    """Check a password against a stored hash in constant time."""
    if not password or not stored:
        return False
    try:
        algorithm, iterations_raw, salt_raw, digest_raw = stored.split("$")
        iterations = int(iterations_raw)
        salt = _b64decode(salt_raw)
        expected = _b64decode(digest_raw)
    except (ValueError, binascii.Error):
        return False
    if algorithm != PBKDF2_ALGORITHM:
        return False
    candidate = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(candidate, expected)


def create_access_token(
    *,
    subject: str,
    secret: str,
    ttl_seconds: int,
    now: int | None = None,
) -> str:
    """Build a signed HS256 JWT for ``subject``."""
    issued_at = int(now if now is not None else time.time())
    header = {"alg": JWT_ALGORITHM, "typ": "JWT"}
    payload = {"sub": str(subject), "iat": issued_at, "exp": issued_at + int(ttl_seconds)}
    segments = [
        _b64encode(json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8")),
        _b64encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")),
    ]
    signing_input = ".".join(segments).encode("ascii")
    signature = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return ".".join(segments + [_b64encode(signature)])


def decode_access_token(token: str, *, secret: str, now: int | None = None) -> dict:
    """Verify a token's signature and expiry and return its claims."""
    if not token or token.count(".") != 2:
        raise TokenError("malformed token")
    header_segment, payload_segment, signature_segment = token.split(".")
    try:
        header = json.loads(_b64decode(header_segment))
        payload = json.loads(_b64decode(payload_segment))
        signature = _b64decode(signature_segment)
    except (ValueError, binascii.Error):
        raise TokenError("malformed token") from None
    if not isinstance(header, dict) or header.get("alg") != JWT_ALGORITHM:
        raise TokenError("unsupported token algorithm")
    expected = hmac.new(
        secret.encode("utf-8"),
        f"{header_segment}.{payload_segment}".encode("ascii"),
        hashlib.sha256,
    ).digest()
    if not hmac.compare_digest(signature, expected):
        raise TokenError("invalid token signature")
    if not isinstance(payload, dict):
        raise TokenError("malformed token payload")
    subject = payload.get("sub")
    expires_at = payload.get("exp")
    if not isinstance(subject, str) or not subject:
        raise TokenError("token has no subject")
    if not isinstance(expires_at, int):
        raise TokenError("token has no expiry")
    current = int(now if now is not None else time.time())
    if expires_at <= current:
        raise TokenError("token expired")
    return payload
