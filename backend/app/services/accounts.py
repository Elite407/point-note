"""Account storage, password hashing, and guest-to-account migration."""

import base64
import hashlib
import hmac
import re
import secrets
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.db import ensure_user

_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s.]+(?:\.[^@\s.]+)+$")
_SCRYPT_N = 2**15
_SCRYPT_R = 8
_SCRYPT_P = 3
_SCRYPT_MAXMEM = 128 * 1024 * 1024

GoogleVerifier = Callable[[str, str], dict[str, Any]]


class AccountError(ValueError):
    """A sign-up or sign-in problem that is safe to show to the user."""

    def __init__(self, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class Account:
    user_id: str
    email: str
    display_name: str
    password_hash: str | None
    google_sub: str | None
    token_version: int
    created_at: str


def normalize_email(raw: str) -> str:
    email = raw.strip().lower()
    if len(email) > 254 or not _EMAIL_RE.fullmatch(email):
        raise AccountError("Enter a valid email address.")
    return email


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=n, r=r, p=p, maxmem=_SCRYPT_MAXMEM, dklen=32
    )


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = _scrypt(password, salt, _SCRYPT_N, _SCRYPT_R, _SCRYPT_P)
    encoded = [base64.b64encode(part).decode("ascii") for part in (salt, digest)]
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${encoded[0]}${encoded[1]}"


# Checked when no account matches, so a missing account takes as long as a wrong password.
_DUMMY_HASH = hash_password(secrets.token_hex(16))


def verify_password(password: str, stored: str | None) -> bool:
    _, n, r, p, salt, digest = (stored or _DUMMY_HASH).split("$")
    candidate = _scrypt(password, base64.b64decode(salt), int(n), int(r), int(p))
    matches = hmac.compare_digest(candidate, base64.b64decode(digest))
    return matches and stored is not None


def verify_google_credential(credential: str, client_id: str) -> dict[str, Any]:
    """Check a Google Identity ID token's signature, issuer, audience and expiry."""
    from google.auth.transport import requests as google_requests
    from google.oauth2 import id_token

    return id_token.verify_oauth2_token(credential, google_requests.Request(), client_id)


def _to_account(row: Any) -> Account | None:
    if row is None:
        return None
    return Account(
        user_id=str(row["user_id"]),
        email=str(row["email"]),
        display_name=str(row["display_name"] or ""),
        password_hash=row["password_hash"],
        google_sub=row["google_sub"],
        token_version=int(row["token_version"]),
        created_at=str(row["created_at"]),
    )


def get_account(conn: sqlite3.Connection, user_id: str) -> Account | None:
    return _to_account(
        conn.execute("SELECT * FROM accounts WHERE user_id = ?", (user_id,)).fetchone()
    )


def get_account_by_email(conn: sqlite3.Connection, email: str) -> Account | None:
    return _to_account(conn.execute("SELECT * FROM accounts WHERE email = ?", (email,)).fetchone())


def get_account_by_google_sub(conn: sqlite3.Connection, google_sub: str) -> Account | None:
    return _to_account(
        conn.execute("SELECT * FROM accounts WHERE google_sub = ?", (google_sub,)).fetchone()
    )


def create_account(
    conn: sqlite3.Connection,
    *,
    user_id: str,
    email: str,
    display_name: str = "",
    password_hash: str | None = None,
    google_sub: str | None = None,
) -> Account:
    """Attach an account to ``user_id``; a guest keeps its id and therefore its notes."""
    ensure_user(conn, user_id)
    inserted = conn.execute(
        """
        INSERT INTO accounts (
            user_id, email, display_name, password_hash, google_sub, token_version, created_at
        )
        VALUES (?, ?, ?, ?, ?, 1, ?)
        ON CONFLICT DO NOTHING
        """,
        (
            user_id,
            email,
            display_name.strip()[:80],
            password_hash,
            google_sub,
            datetime.now(UTC).isoformat(),
        ),
    ).rowcount
    account = get_account(conn, user_id)
    if not inserted or account is None:
        raise AccountError(
            "An account with this email already exists. Log in instead.", status_code=409
        )
    return account


def set_password(conn: sqlite3.Connection, user_id: str, password_hash: str) -> Account:
    """Replace the password and revoke every token issued before now."""
    conn.execute(
        "UPDATE accounts SET password_hash = ?, token_version = token_version + 1 "
        "WHERE user_id = ?",
        (password_hash, user_id),
    )
    account = get_account(conn, user_id)
    if account is None:
        raise AccountError("Account not found.", status_code=404)
    return account


def sign_in_with_google(
    conn: sqlite3.Connection, *, claims: dict[str, Any], new_user_id: str
) -> tuple[Account, bool]:
    """Find, link, or create the account for verified Google claims.

    Returns the account and whether an existing password was removed. Email sign-ups are not
    verified, so whoever set that password may not own the address. Google has just proved who
    does, so linking drops the password and signs out other devices.
    """
    google_sub = str(claims.get("sub") or "")
    if not google_sub or claims.get("email_verified") is not True:
        raise AccountError("Your Google account needs a verified email address.", status_code=401)
    email = normalize_email(str(claims.get("email") or ""))

    account = get_account_by_google_sub(conn, google_sub)
    if account is not None:
        return account, False

    account = get_account_by_email(conn, email)
    if account is None:
        created = create_account(
            conn,
            user_id=new_user_id,
            email=email,
            display_name=str(claims.get("name") or ""),
            google_sub=google_sub,
        )
        return created, False
    if account.google_sub is not None:
        raise AccountError(
            "This email is already linked to a different Google account.", status_code=409
        )
    conn.execute(
        "UPDATE accounts SET google_sub = ?, password_hash = NULL, "
        "token_version = token_version + 1 WHERE user_id = ?",
        (google_sub, account.user_id),
    )
    linked = get_account(conn, account.user_id)
    assert linked is not None
    return linked, account.password_hash is not None


def merge_guest_rows(conn: sqlite3.Connection, *, guest_id: str, account_id: str) -> None:
    """Move a guest's usage and saved key into an account, then remove the guest."""
    ensure_user(conn, account_id)
    conn.execute(
        "UPDATE usage_ledger SET user_id = ? WHERE user_id = ?", (account_id, guest_id)
    )
    has_key = conn.execute(
        "SELECT 1 AS present FROM byok_keys WHERE user_id = ?", (account_id,)
    ).fetchone()
    if has_key is None:
        conn.execute(
            "UPDATE byok_keys SET user_id = ? WHERE user_id = ?", (account_id, guest_id)
        )
    conn.execute("DELETE FROM users WHERE id = ?", (guest_id,))


def delete_user(conn: sqlite3.Connection, user_id: str) -> None:
    """Delete a user; accounts, keys and usage rows cascade."""
    conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
