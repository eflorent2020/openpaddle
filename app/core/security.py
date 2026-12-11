"""API-key cryptography (PROMPT §4): generation, HMAC hashing, constant-time verification.

Key format: `{API_KEY_PREFIX}{public_id}_{secret}` — public_id is 8 hex chars (no `_`,
so the lookup prefix is unambiguous), secret is 43 url-safe chars. Only `key_prefix`
(public) and `key_hash` (HMAC-SHA256 with the server pepper) are stored; the plaintext
is shown exactly once.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets

PUBLIC_ID_HEX_LEN = 8
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def generate_key(prefix: str) -> tuple[str, str]:
    """Return (full_key_plaintext, key_prefix_for_lookup)."""
    public_id = secrets.token_hex(PUBLIC_ID_HEX_LEN // 2)
    secret = secrets.token_urlsafe(32)
    key_prefix = f"{prefix}{public_id}"
    return f"{key_prefix}_{secret}", key_prefix


def hash_key(pepper: str, full_key: str) -> str:
    return hmac.new(pepper.encode("utf-8"), full_key.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_key(pepper: str, full_key: str, expected_hash: str) -> bool:
    return hmac.compare_digest(hash_key(pepper, full_key), expected_hash)


def extract_prefix(full_key: str, configured_prefix: str) -> str | None:
    """Lookup prefix from a presented key; None when the shape is wrong."""
    if not full_key.startswith(configured_prefix):
        return None
    rest = full_key[len(configured_prefix) :]
    public_id, sep, _secret = rest.partition("_")
    if not sep or len(public_id) != PUBLIC_ID_HEX_LEN:
        return None
    if not all(c in "0123456789abcdef" for c in public_id):
        return None
    return configured_prefix + public_id


def parse_bearer(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, _, value = authorization.partition(" ")
    if scheme.lower() != "bearer":
        return None
    value = value.strip()
    return value or None


def normalize_email(email: str) -> str:
    return email.strip().lower()


def is_valid_email(email: str) -> bool:
    return bool(_EMAIL_RE.match(email)) and len(email) <= 320
