"""HMAC-signed session tokens for guests and accounts.

Guest token:   ``<user_id>.<mac>``
Account token: ``a1.<user_id>.<token_version>.<expires_at>.<mac>``

Account tokens expire and carry a version, so changing a password revokes older ones.
"""

import hashlib
import hmac
import re
import time
from dataclasses import dataclass

VALID_USER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_ACCOUNT_PREFIX = "a1"


@dataclass(frozen=True)
class TokenIdentity:
    """Signature-checked token contents. Account state must still be checked against the DB."""

    user_id: str
    is_account: bool
    token_version: int = 0


def _mac(message: str, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()


def sign_guest_token(user_id: str, secret: str) -> str:
    return f"{user_id}.{_mac(user_id, secret)}"


def sign_account_token(
    user_id: str,
    token_version: int,
    secret: str,
    *,
    ttl_seconds: int,
    now: float | None = None,
) -> str:
    expires_at = int(now if now is not None else time.time()) + ttl_seconds
    body = f"{_ACCOUNT_PREFIX}.{user_id}.{token_version}.{expires_at}"
    return f"{body}.{_mac(body, secret)}"


def read_token(token: str, secret: str, *, now: float | None = None) -> TokenIdentity | None:
    """Return the identity in a correctly signed, unexpired token, otherwise None."""
    body, sep, provided = token.rpartition(".")
    if not sep or not hmac.compare_digest(
        provided.encode("utf-8"), _mac(body, secret).encode("utf-8")
    ):
        return None

    if VALID_USER_ID_RE.fullmatch(body):
        return TokenIdentity(user_id=body, is_account=False)

    parts = body.split(".")
    if len(parts) != 4 or parts[0] != _ACCOUNT_PREFIX:
        return None
    _, user_id, version, expires_at = parts
    if not VALID_USER_ID_RE.fullmatch(user_id) or not (version.isdigit() and expires_at.isdigit()):
        return None
    if int(expires_at) <= (now if now is not None else time.time()):
        return None
    return TokenIdentity(user_id=user_id, is_account=True, token_version=int(version))
