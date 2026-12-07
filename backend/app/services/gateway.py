import math
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from google import genai
from google.genai import types
from pydantic import BaseModel

from app.config import Settings
from app.db import ensure_user, get_connection, init_db, record_usage
from app.models.schemas import KeyMode, TokenUsage


def mask_api_key(raw_key: str) -> str:
    """Return a non-sensitive masked display string for an API key."""
    cleaned = raw_key.strip()
    if len(cleaned) <= 8:
        return "****"
    return f"{cleaned[:4]}...{cleaned[-4:]}"


def _build_fernet(encryption_key: str) -> Fernet:
    if not encryption_key.strip():
        raise ValueError("BYOK_ENCRYPTION_KEY is not configured.")
    try:
        return Fernet(encryption_key.strip().encode("utf-8"))
    except Exception as exc:
        raise ValueError("BYOK_ENCRYPTION_KEY is invalid; expected a valid Fernet key.") from exc


def encrypt_byok_key(raw_key: str, encryption_key: str) -> str:
    """Encrypt a user-supplied API key using Fernet symmetric encryption."""
    cleaned = raw_key.strip()
    if not cleaned:
        raise ValueError("API key cannot be empty.")
    fernet = _build_fernet(encryption_key)
    return fernet.encrypt(cleaned.encode("utf-8")).decode("utf-8")


def decrypt_byok_key(encrypted_token: str, encryption_key: str) -> str:
    """Decrypt a stored BYOK key using Fernet symmetric encryption."""
    fernet = _build_fernet(encryption_key)
    try:
        return fernet.decrypt(encrypted_token.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("Stored BYOK key could not be decrypted.") from exc


def save_user_byok_key(
    conn: sqlite3.Connection,
    *,
    user_id: str,
    raw_key: str,
    encryption_key: str,
) -> str:
    """Encrypt and store a user's BYOK key, returning its masked hint."""
    ensure_user(conn, user_id)
    encrypted = encrypt_byok_key(raw_key, encryption_key)
    hint = mask_api_key(raw_key)
    now_iso = datetime.now(UTC).isoformat()
    conn.execute(
        """
        INSERT INTO byok_keys (user_id, encrypted_key, key_hint, updated_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            encrypted_key = excluded.encrypted_key,
            key_hint = excluded.key_hint,
            updated_at = excluded.updated_at
        """,
        (user_id, encrypted, hint, now_iso),
    )
    return hint


def get_saved_byok_hint(conn: sqlite3.Connection, user_id: str) -> str | None:
    """Return the masked key hint for a user if a BYOK key is saved."""
    row = conn.execute("SELECT key_hint FROM byok_keys WHERE user_id = ?", (user_id,)).fetchone()
    return str(row["key_hint"]) if row is not None else None


def delete_user_byok_key(conn: sqlite3.Connection, user_id: str) -> None:
    """Remove any saved BYOK key for a user."""
    conn.execute("DELETE FROM byok_keys WHERE user_id = ?", (user_id,))


def calculate_credits(
    *,
    prompt_tokens: int,
    candidates_tokens: int,
    cached_tokens: int,
    key_mode: KeyMode,
) -> int:
    """Convert raw token counts into platform AI credits (0 when BYOK is active)."""
    if key_mode == "byok":
        return 0
    non_cached_prompt = max(0, prompt_tokens - cached_tokens)
    weighted = non_cached_prompt + (3.0 * candidates_tokens) + (0.25 * cached_tokens)
    if weighted <= 0:
        return 0
    return max(1, math.ceil(weighted / 1000.0))


class LLMGateway:
    """Single gateway for all Gemini API calls handling BYOK resolution and credit logging."""

    def __init__(
        self,
        settings: Settings,
        db_path: Path | None = None,
        client_factory: Callable[[str], Any] | None = None,
    ) -> None:
        self.settings = settings
        self.db_path = db_path or settings.db_path
        self._client_factory = client_factory or (lambda api_key: genai.Client(api_key=api_key))
        init_db(self.db_path)

    def resolve_api_key(
        self,
        *,
        user_id: str,
        header_byok_key: str | None = None,
    ) -> tuple[str, KeyMode]:
        """Resolve which Gemini key to use: header BYOK > saved encrypted BYOK > platform key."""
        if header_byok_key and header_byok_key.strip():
            return header_byok_key.strip(), "byok"

        with get_connection(self.db_path) as conn:
            row = conn.execute(
                "SELECT encrypted_key FROM byok_keys WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            if row is not None:
                decrypted = decrypt_byok_key(
                    str(row["encrypted_key"]),
                    self.settings.byok_encryption_key,
                )
                return decrypted, "byok"

        if self.settings.gemini_api_key.strip():
            return self.settings.gemini_api_key.strip(), "platform"

        raise RuntimeError(
            "No Gemini API key available. Provide X-User-Gemini-Key (BYOK) or configure GEMINI_API_KEY."
        )

    def generate(
        self,
        *,
        user_id: str,
        stage: str,
        contents: Any,
        session_id: str | None = None,
        header_byok_key: str | None = None,
        system_instruction: str | None = None,
        response_schema: type[BaseModel] | None = None,
        model: str | None = None,
        temperature: float = 0.2,
    ) -> tuple[Any, TokenUsage, KeyMode]:
        """Execute a Gemini generation call, log usage, and return parsed output + usage."""
        api_key, key_mode = self.resolve_api_key(
            user_id=user_id,
            header_byok_key=header_byok_key,
        )
        target_model = model or self.settings.gemini_model
        client = self._client_factory(api_key)

        config_kwargs: dict[str, Any] = {"temperature": temperature}
        if system_instruction:
            config_kwargs["system_instruction"] = system_instruction
        if response_schema is not None:
            config_kwargs["response_mime_type"] = "application/json"
            config_kwargs["response_schema"] = response_schema

        response = client.models.generate_content(
            model=target_model,
            contents=contents,
            config=types.GenerateContentConfig(**config_kwargs),
        )

        usage_meta = getattr(response, "usage_metadata", None)
        prompt_tokens = int(getattr(usage_meta, "prompt_token_count", 0) or 0)
        candidates_tokens = int(getattr(usage_meta, "candidates_token_count", 0) or 0)
        cached_tokens = int(getattr(usage_meta, "cached_content_token_count", 0) or 0)
        total_tokens = int(
            getattr(usage_meta, "total_token_count", 0) or (prompt_tokens + candidates_tokens)
        )

        credits_charged = calculate_credits(
            prompt_tokens=prompt_tokens,
            candidates_tokens=candidates_tokens,
            cached_tokens=cached_tokens,
            key_mode=key_mode,
        )

        with get_connection(self.db_path) as conn:
            record_usage(
                conn,
                user_id=user_id,
                session_id=session_id,
                stage=stage,
                key_mode=key_mode,
                model=target_model,
                prompt_tokens=prompt_tokens,
                candidates_tokens=candidates_tokens,
                cached_tokens=cached_tokens,
                credits_charged=credits_charged,
            )

        usage = TokenUsage(
            prompt_tokens=prompt_tokens,
            candidates_tokens=candidates_tokens,
            cached_tokens=cached_tokens,
            total_tokens=total_tokens,
            credits_charged=credits_charged,
        )

        parsed = getattr(response, "parsed", None)
        if response_schema is not None and parsed is not None:
            return parsed, usage, key_mode
        if response_schema is not None and getattr(response, "text", None):
            return response_schema.model_validate_json(response.text), usage, key_mode
        return getattr(response, "text", ""), usage, key_mode
