import contextvars
import hashlib
import logging
import math
import random
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from cryptography.fernet import Fernet, InvalidToken
from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel

from app.config import Settings
from app.db import ensure_user, get_connection, init_db, record_usage
from app.models.schemas import KeyMode, TokenUsage

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class GatewayExecutionScope:
    """Scoped execution metadata propagated across async tasks and asyncio.to_thread."""

    request_id: str | None = None
    forced_key_mode: KeyMode | None = None
    forced_api_key: str | None = None
    on_credits_charged: Callable[[int], None] | None = None
    budget_check: Callable[[], None] | None = None


_EXECUTION_SCOPE: contextvars.ContextVar[GatewayExecutionScope | None] = contextvars.ContextVar(
    "pointnote_gateway_execution_scope",
    default=None,
)


@contextmanager
def gateway_execution_scope(scope: GatewayExecutionScope) -> Iterator[None]:
    """Bind request-scoped BYOK/budget/trace hooks for nested async/thread LLM calls."""
    token = _EXECUTION_SCOPE.set(scope)
    try:
        yield
    finally:
        _EXECUTION_SCOPE.reset(token)

_NON_RETRYABLE_STATUS_CODES = {400, 401, 403, 404, 422}
_TRANSIENT_STATUS_CODES = {408, 429, 500, 502, 503, 504}


class UpstreamUnavailableError(RuntimeError):
    """Raised when the upstream Gemini API trips the circuit breaker or stays unavailable."""


@dataclass
class _BreakerState:
    consecutive_failures: int = 0
    open_until: float = 0.0
    half_open_in_flight: bool = False


def _uses_thinking_levels(model: str) -> bool:
    """Gemini 3 and later take a thinking level and no longer accept sampling settings."""
    return not model.removeprefix("models/").startswith(("gemini-1", "gemini-2"))


def _thinking_level(budget: int) -> types.ThinkingLevel:
    """Map a token budget from settings onto the closest thinking level."""
    if budget <= 512:
        return types.ThinkingLevel.LOW
    if budget <= 4096:
        return types.ThinkingLevel.MEDIUM
    return types.ThinkingLevel.HIGH


def _is_missing_model_error(exc: Exception) -> bool:
    return isinstance(exc, genai_errors.ClientError) and exc.code == 404


def _is_transient_error(exc: Exception) -> bool:
    """Detect transient upstream/network errors eligible for retry."""
    status_code = getattr(exc, "status_code", None)
    if status_code is None:
        status_code = getattr(exc, "code", None)
    if isinstance(status_code, int):
        if status_code in _NON_RETRYABLE_STATUS_CODES:
            return False
        if status_code in _TRANSIENT_STATUS_CODES:
            return True

    if isinstance(
        exc,
        (
            TimeoutError,
            ConnectionError,
            httpx.TimeoutException,
            httpx.TransportError,
        ),
    ):
        return True

    msg = str(exc).lower()
    if any(code in msg for code in ("401 unauthorized", "403 forbidden", "api key not valid")):
        return False
    return any(
        token in msg
        for token in (
            "429",
            "500",
            "502",
            "503",
            "504",
            "rate limit",
            "resource exhausted",
            "resource_exhausted",
            "temporarily unavailable",
            "timed out",
            "timeout",
            "service unavailable",
        )
    )


def mask_api_key(raw_key: str) -> str:
    """Return a non-sensitive masked display string for an API key."""
    cleaned = raw_key.strip()
    if len(cleaned) < 16:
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
    conn: Any,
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


def get_saved_byok_hint(conn: Any, user_id: str) -> str | None:
    """Return the masked key hint for a user if a BYOK key is saved."""
    row = conn.execute("SELECT key_hint FROM byok_keys WHERE user_id = ?", (user_id,)).fetchone()
    return str(row["key_hint"]) if row is not None else None


def delete_user_byok_key(conn: Any, user_id: str) -> None:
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
    """Single gateway for Gemini calls handling BYOK resolution, scoped breakers, and credits."""

    def __init__(
        self,
        settings: Settings,
        db_path: Path | None = None,
        client_factory: Callable[[str], Any] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        self.settings = settings
        self.db_path = db_path or settings.db_target
        self._client_factory = client_factory or (lambda api_key: genai.Client(api_key=api_key))
        self._sleep = sleep_fn or time.sleep
        self._cb_lock = threading.Lock()
        self._breakers: OrderedDict[str, _BreakerState] = OrderedDict()
        self._client_lock = threading.Lock()
        self._clients: OrderedDict[str, Any] = OrderedDict()
        init_db(self.db_path)

    @staticmethod
    def _breaker_bucket(api_key: str, key_mode: KeyMode) -> str:
        if key_mode == "platform":
            return "platform"
        digest = hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16]
        return f"byok:{digest}"

    def _get_breaker(self, bucket: str) -> _BreakerState:
        state = self._breakers.get(bucket)
        if state is None:
            if len(self._breakers) >= 256:
                self._breakers.popitem(last=False)
            state = _BreakerState()
            self._breakers[bucket] = state
        else:
            self._breakers.move_to_end(bucket)
        return state

    def _acquire_breaker_slot(self, bucket: str) -> bool:
        """Check breaker state; returns True if caller holds the single half-open probe."""
        with self._cb_lock:
            state = self._get_breaker(bucket)
            now = time.monotonic()
            if state.open_until > 0.0:
                if now < state.open_until:
                    remaining = max(1, math.ceil(state.open_until - now))
                    raise UpstreamUnavailableError(
                        f"Gemini upstream circuit breaker open; retry in {remaining}s."
                    )
                if state.half_open_in_flight:
                    raise UpstreamUnavailableError(
                        "Gemini upstream half-open probe in flight; retry shortly."
                    )
                state.half_open_in_flight = True
                return True
            return False

    def _check_breaker_not_open(self, bucket: str) -> None:
        with self._cb_lock:
            state = self._get_breaker(bucket)
            now = time.monotonic()
            if state.open_until > now:
                remaining = max(1, math.ceil(state.open_until - now))
                raise UpstreamUnavailableError(
                    f"Gemini upstream circuit breaker open; retry in {remaining}s."
                )

    def _record_success(self, bucket: str) -> None:
        with self._cb_lock:
            state = self._get_breaker(bucket)
            state.consecutive_failures = 0
            state.open_until = 0.0
            state.half_open_in_flight = False

    def _record_transient_failure(self, bucket: str, *, is_probe: bool) -> None:
        with self._cb_lock:
            state = self._get_breaker(bucket)
            state.half_open_in_flight = False
            state.consecutive_failures += 1
            if is_probe or state.consecutive_failures >= max(
                1, self.settings.circuit_breaker_failures
            ):
                state.open_until = (
                    time.monotonic() + max(1, self.settings.circuit_breaker_cooldown_seconds)
                )

    def _release_probe_on_non_transient(self, bucket: str) -> None:
        with self._cb_lock:
            state = self._get_breaker(bucket)
            state.half_open_in_flight = False

    def _get_client(self, api_key: str) -> Any:
        key_digest = hashlib.sha256(api_key.encode("utf-8")).hexdigest()
        with self._client_lock:
            cached = self._clients.get(key_digest)
            if cached is not None:
                self._clients.move_to_end(key_digest)
                return cached
        client = self._client_factory(api_key)
        with self._client_lock:
            if len(self._clients) >= 64:
                self._clients.popitem(last=False)
            self._clients[key_digest] = client
        return client

    def validate_api_key(self, raw_key: str, *, model: str | None = None) -> bool:
        """Probe a user-supplied Gemini API key without logging or saving it."""
        cleaned = raw_key.strip()
        if not cleaned:
            return False
        target_model = model or self.settings.gemini_model
        client = self._get_client(cleaned)
        try:
            client.models.generate_content(
                model=target_model,
                contents="OK",
                config=types.GenerateContentConfig(max_output_tokens=4),
            )
            return True
        except Exception:
            return False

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
            "No Gemini API key available. Provide X-User-Gemini-Key (BYOK) "
            "or configure GEMINI_API_KEY."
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
        media_resolution: str | None = None,
        thinking_budget: int | None = None,
        request_id: str | None = None,
        forced_key_mode: KeyMode | None = None,
        forced_api_key: str | None = None,
        on_credits_charged: Callable[[int], None] | None = None,
    ) -> tuple[Any, TokenUsage, KeyMode]:
        """Execute a Gemini generation call, log usage, and return parsed output + usage."""
        scope = _EXECUTION_SCOPE.get()
        eff_request_id = request_id or (scope.request_id if scope else None)
        eff_forced_mode = forced_key_mode or (scope.forced_key_mode if scope else None)
        eff_forced_key = forced_api_key or (scope.forced_api_key if scope else None)
        eff_on_charged = on_credits_charged or (scope.on_credits_charged if scope else None)

        if eff_forced_key is not None and eff_forced_mode is not None:
            api_key, key_mode = eff_forced_key, eff_forced_mode
        else:
            api_key, key_mode = self.resolve_api_key(
                user_id=user_id,
                header_byok_key=header_byok_key,
            )
            if eff_forced_mode == "byok" and key_mode != "byok":
                raise RuntimeError(
                    "BYOK key is no longer available; refusing fallback to platform key."
                )

        if key_mode == "platform" and scope is not None and scope.budget_check is not None:
            scope.budget_check()

        bucket = self._breaker_bucket(api_key, key_mode)
        is_probe = self._acquire_breaker_slot(bucket)

        target_model = model or self.settings.gemini_model
        client = self._get_client(api_key)

        uses_levels = _uses_thinking_levels(target_model)
        config_kwargs: dict[str, Any] = {} if uses_levels else {"temperature": temperature}
        if system_instruction:
            config_kwargs["system_instruction"] = system_instruction
        if response_schema is not None:
            config_kwargs["response_mime_type"] = "application/json"
            config_kwargs["response_schema"] = response_schema
        if media_resolution and hasattr(types, "MediaResolution"):
            resolved_res = (
                getattr(types.MediaResolution, media_resolution, None)
                if isinstance(media_resolution, str)
                else media_resolution
            )
            if resolved_res is not None:
                config_kwargs["media_resolution"] = resolved_res
        if thinking_budget is not None and thinking_budget > 0 and hasattr(types, "ThinkingConfig"):
            config_kwargs["thinking_config"] = (
                types.ThinkingConfig(thinking_level=_thinking_level(thinking_budget))
                if uses_levels
                else types.ThinkingConfig(thinking_budget=thinking_budget)
            )

        max_retries = max(0, self.settings.llm_max_retries)
        response: Any = None
        for attempt in range(max_retries + 1):
            if attempt > 0:
                self._check_breaker_not_open(bucket)
            try:
                response = client.models.generate_content(
                    model=target_model,
                    contents=contents,
                    config=types.GenerateContentConfig(**config_kwargs),
                )
                self._record_success(bucket)
                break
            except Exception as exc:
                if not _is_transient_error(exc):
                    if is_probe:
                        self._release_probe_on_non_transient(bucket)
                    if _is_missing_model_error(exc):
                        logger.error("Gemini model %s is not available: %s", target_model, exc)
                        raise UpstreamUnavailableError(
                            "The AI model this site uses isn't available right now. "
                            "Please try again later."
                        ) from exc
                    raise
                self._record_transient_failure(bucket, is_probe=is_probe)
                is_probe = False
                if attempt >= max_retries:
                    raise UpstreamUnavailableError(
                        f"Gemini API temporarily unavailable after {attempt + 1} attempts."
                    ) from exc
                base_delay = 0.5 * (2**attempt)
                jitter = random.uniform(0.0, 0.25 * base_delay)
                self._sleep(base_delay + jitter)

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
                request_id=eff_request_id,
                stage=stage,
                key_mode=key_mode,
                model=target_model,
                prompt_tokens=prompt_tokens,
                candidates_tokens=candidates_tokens,
                cached_tokens=cached_tokens,
                credits_charged=credits_charged,
            )

        if eff_on_charged is not None and credits_charged > 0:
            eff_on_charged(credits_charged)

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
