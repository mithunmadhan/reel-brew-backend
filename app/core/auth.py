import base64
import hashlib
import hmac
import json
import os
import time
import uuid

from app.config import get_settings

PBKDF2_ITERATIONS = 200_000
SESSION_TTL_SECONDS = 30 * 24 * 60 * 60  # 30 days


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iterations, salt_hex, hash_hex = stored.split("$")
    except ValueError:
        return False
    if algo != "pbkdf2_sha256":
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), int(iterations))
    return hmac.compare_digest(digest.hex(), hash_hex)


def _signing_key() -> bytes:
    # Derived from the existing encryption key rather than a separate secret, so this
    # doesn't need a new environment variable set in production.
    return hashlib.sha256(get_settings().encryption_key.encode()).digest()


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def create_session_token(user_id: uuid.UUID) -> str:
    payload = json.dumps({"uid": str(user_id), "exp": int(time.time()) + SESSION_TTL_SECONDS}).encode()
    payload_b64 = _b64url_encode(payload)
    signature = hmac.new(_signing_key(), payload_b64.encode(), hashlib.sha256).digest()
    return f"{payload_b64}.{_b64url_encode(signature)}"


def verify_session_token(token: str) -> uuid.UUID | None:
    try:
        payload_b64, sig_b64 = token.split(".")
    except ValueError:
        return None

    expected_sig = hmac.new(_signing_key(), payload_b64.encode(), hashlib.sha256).digest()
    if not hmac.compare_digest(_b64url_encode(expected_sig), sig_b64):
        return None

    try:
        payload = json.loads(_b64url_decode(payload_b64))
    except (ValueError, UnicodeDecodeError):
        return None

    if payload.get("exp", 0) < time.time():
        return None

    try:
        return uuid.UUID(payload["uid"])
    except (KeyError, ValueError, TypeError):
        return None
