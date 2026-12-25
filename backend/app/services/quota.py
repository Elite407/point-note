import asyncio
import hashlib
import threading
import time
from collections import OrderedDict, defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from app.config import Settings
from app.db import (
    get_connection,
    get_credit_usage,
    get_user_plan_readonly,
    init_db,
)
from app.models.schemas import (
    KeyMode,
    LanguageType,
    PlanTier,
    QuotaStatus,
    QuotaWindow,
    ToneType,
)
from app.services.gateway import decrypt_byok_key, get_saved_byok_hint


@dataclass(frozen=True)
class PlanRules:
    """Entitlements and credit caps for a single plan tier."""

    daily_credits: int | None
    weekly_credits: int | None
    session_credits: int | None
    max_pages_per_session: int
    allowed_tones: tuple[ToneType, ...]
    allowed_languages: tuple[LanguageType, ...]


@dataclass
class QuotaReservation:
    """In-flight atomic credit reservation token reconciling committed sub-call spends."""

    reservation_id: str
    user_id: str
    session_id: str | None
    credits_reserved: int
    key_mode: KeyMode
    pinned_api_key: str | None = None
    credits_committed: int = 0

    @property
    def remaining_reserved(self) -> int:
        return max(0, self.credits_reserved - self.credits_committed)


class PlanEntitlementError(PermissionError):
    """Raised when a user requests a tone, language, or page count outside their plan."""


class InvalidByokKeyError(PermissionError):
    """Raised when a caller supplies an invalid X-User-Gemini-Key header."""


class QuotaExceededError(RuntimeError):
    """Raised when session, daily, or weekly managed credit caps are exhausted."""

    def __init__(self, *, window: str, message: str, status: QuotaStatus) -> None:
        super().__init__(message)
        self.window = window
        self.status = status


class QuotaGuard:
    """Enforces 3-window credit quotas (session/daily/weekly) and plan rules atomically."""

    def __init__(
        self,
        settings: Settings,
        db_path: Path | None = None,
        byok_validator: Callable[[str], bool] | None = None,
        byok_cache_ttl_seconds: int = 600,
    ) -> None:
        self.settings = settings
        self.db_path = db_path or settings.db_target
        self._byok_validator = byok_validator
        self._byok_cache_ttl = byok_cache_ttl_seconds
        self._validated_byok_keys: OrderedDict[str, float] = OrderedDict()
        init_db(self.db_path)
        self._lock = asyncio.Lock()
        self._counter_lock = threading.Lock()
        self._user_inflight: dict[str, int] = defaultdict(int)
        self._session_inflight: dict[tuple[str, str], int] = defaultdict(int)
        self._active_reservations: dict[str, QuotaReservation] = {}

    def rules_for(self, plan: PlanTier, key_mode: KeyMode) -> PlanRules:
        """Return effective PlanRules for a user's plan and active key mode."""
        if key_mode == "byok":
            return PlanRules(
                daily_credits=None,
                weekly_credits=None,
                session_credits=None,
                max_pages_per_session=self.settings.max_pages_per_session,
                allowed_tones=("friend", "prof", "exam_cram"),
                allowed_languages=("english", "hinglish"),
            )
        if plan == "pro":
            return PlanRules(
                daily_credits=self.settings.pro_daily_credits,
                weekly_credits=self.settings.pro_weekly_credits,
                session_credits=self.settings.pro_session_credits,
                max_pages_per_session=self.settings.max_pages_per_session,
                allowed_tones=("friend", "prof", "exam_cram"),
                allowed_languages=("english", "hinglish"),
            )
        return PlanRules(
            daily_credits=self.settings.free_daily_credits,
            weekly_credits=self.settings.free_weekly_credits,
            session_credits=self.settings.free_session_credits,
            max_pages_per_session=self.settings.free_max_pages,
            allowed_tones=("friend",),
            allowed_languages=("english",),
        )

    def _is_byok_verified(self, raw_key: str) -> bool:
        if self._byok_validator is None:
            return True
        digest = hashlib.sha256(raw_key.strip().encode("utf-8")).hexdigest()
        now = time.monotonic()
        exp = self._validated_byok_keys.get(digest)
        if exp is not None and exp > now:
            self._validated_byok_keys.move_to_end(digest)
            return True
        if exp is not None:
            self._validated_byok_keys.pop(digest, None)
        if self._byok_validator(raw_key.strip()):
            if len(self._validated_byok_keys) >= 512:
                self._validated_byok_keys.popitem(last=False)
            self._validated_byok_keys[digest] = now + self._byok_cache_ttl
            return True
        return False

    def _read_db_snapshot(
        self,
        *,
        user_id: str,
        session_id: str | None,
        now: datetime | None,
    ) -> tuple[PlanTier, str | None, str | None, int, int, int]:
        with get_connection(self.db_path) as conn:
            raw_plan = get_user_plan_readonly(conn, user_id)
            saved_hint = get_saved_byok_hint(conn, user_id)
            saved_encrypted = None
            if saved_hint is not None:
                row = conn.execute(
                    "SELECT encrypted_key FROM byok_keys WHERE user_id = ?",
                    (user_id,),
                ).fetchone()
                if row is not None:
                    saved_encrypted = str(row["encrypted_key"])
            session_used, daily_used, weekly_used = get_credit_usage(
                conn, user_id, session_id=session_id, now=now
            )
        plan: PlanTier = (
            raw_plan if raw_plan in ("free", "pro", "byok") else "free"  # type: ignore[assignment]
        )
        return plan, saved_hint, saved_encrypted, session_used, daily_used, weekly_used

    def _build_window(self, used: int, limit: int | None) -> QuotaWindow:
        if limit is None:
            return QuotaWindow(used=used, limit=None, remaining=None)
        return QuotaWindow(used=used, limit=limit, remaining=max(0, limit - used))

    async def _compute_status_locked(
        self,
        *,
        user_id: str,
        session_id: str | None = None,
        header_byok_key: str | None = None,
        now: datetime | None = None,
        verify_header_byok: bool = False,
    ) -> tuple[QuotaStatus, str | None]:
        plan, saved_hint, saved_encrypted, session_used, daily_used, weekly_used = (
            await asyncio.to_thread(
                self._read_db_snapshot,
                user_id=user_id,
                session_id=session_id,
                now=now,
            )
        )

        pinned_key: str | None = None
        key_mode: KeyMode = "platform"
        if header_byok_key and header_byok_key.strip():
            cleaned_header = header_byok_key.strip()
            if verify_header_byok:
                valid = await asyncio.to_thread(self._is_byok_verified, cleaned_header)
                if not valid:
                    raise InvalidByokKeyError("Provided X-User-Gemini-Key is invalid.")
            key_mode = "byok"
            pinned_key = cleaned_header
        elif saved_hint is not None and saved_encrypted is not None:
            key_mode = "byok"
            try:
                pinned_key = decrypt_byok_key(saved_encrypted, self.settings.byok_encryption_key)
            except ValueError:
                pinned_key = None

        rules = self.rules_for(plan, key_mode)
        with self._counter_lock:
            inflight_user = self._user_inflight.get(user_id, 0)
            inflight_sess = (
                self._session_inflight.get((user_id, session_id), 0) if session_id else 0
            )

        status = QuotaStatus(
            user_id=user_id,
            plan=plan,
            key_mode=key_mode,
            session=self._build_window(session_used + inflight_sess, rules.session_credits),
            daily=self._build_window(daily_used + inflight_user, rules.daily_credits),
            weekly=self._build_window(weekly_used + inflight_user, rules.weekly_credits),
            saved_byok_hint=saved_hint,
            max_pages_per_session=rules.max_pages_per_session,
            allowed_tones=list(rules.allowed_tones),
            allowed_languages=list(rules.allowed_languages),
        )
        return status, pinned_key

    async def get_status(
        self,
        *,
        user_id: str,
        session_id: str | None = None,
        header_byok_key: str | None = None,
        now: datetime | None = None,
    ) -> QuotaStatus:
        """Return current QuotaStatus across session, daily, and weekly windows."""
        async with self._lock:
            status, _ = await self._compute_status_locked(
                user_id=user_id,
                session_id=session_id,
                header_byok_key=header_byok_key,
                now=now,
                verify_header_byok=False,
            )
            return status

    async def check_and_reserve(
        self,
        *,
        user_id: str,
        session_id: str | None = None,
        estimated_credits: int = 1,
        header_byok_key: str | None = None,
        page_count: int | None = None,
        tone: ToneType | None = None,
        language: LanguageType | None = None,
        now: datetime | None = None,
    ) -> QuotaReservation:
        """Verify BYOK/plan rules and atomically reserve credits across all 3 windows."""
        async with self._lock:
            status, pinned_key = await self._compute_status_locked(
                user_id=user_id,
                session_id=session_id,
                header_byok_key=header_byok_key,
                now=now,
                verify_header_byok=True,
            )
            rules = self.rules_for(status.plan, status.key_mode)

            if page_count is not None and page_count > rules.max_pages_per_session:
                raise PlanEntitlementError(
                    f"Session has {page_count} pages, exceeding your {status.plan} limit of "
                    f"{rules.max_pages_per_session} pages (switch to Student Pro or BYOK)."
                )
            if tone is not None and tone not in rules.allowed_tones:
                raise PlanEntitlementError(
                    f"Tone '{tone}' requires Student Pro or BYOK mode."
                )
            if language is not None and language not in rules.allowed_languages:
                raise PlanEntitlementError(
                    f"Language '{language}' requires Student Pro or BYOK mode."
                )

            if status.key_mode == "byok" or estimated_credits <= 0:
                return QuotaReservation(
                    reservation_id=uuid4().hex,
                    user_id=user_id,
                    session_id=session_id,
                    credits_reserved=0,
                    key_mode=status.key_mode,
                    pinned_api_key=pinned_key,
                )

            if (
                status.session.remaining is not None
                and status.session.remaining < estimated_credits
            ):
                raise QuotaExceededError(
                    window="session",
                    message=(
                        "Per-session managed credit limit reached — switch to BYOK for unlimited "
                        "study or start a new session."
                    ),
                    status=status,
                )
            if status.daily.remaining is not None and status.daily.remaining < estimated_credits:
                raise QuotaExceededError(
                    window="daily",
                    message=(
                        "Daily managed credits used — switch to BYOK for unlimited study or "
                        "upgrade to Student Pro."
                    ),
                    status=status,
                )
            if status.weekly.remaining is not None and status.weekly.remaining < estimated_credits:
                raise QuotaExceededError(
                    window="weekly",
                    message=(
                        "Weekly managed credits used — switch to BYOK for unlimited study or "
                        "upgrade to Student Pro."
                    ),
                    status=status,
                )

            with self._counter_lock:
                self._user_inflight[user_id] += estimated_credits
                if session_id:
                    self._session_inflight[(user_id, session_id)] += estimated_credits

                reservation = QuotaReservation(
                    reservation_id=uuid4().hex,
                    user_id=user_id,
                    session_id=session_id,
                    credits_reserved=estimated_credits,
                    key_mode="platform",
                    pinned_api_key=None,
                )
                self._active_reservations[reservation.reservation_id] = reservation
            return reservation

    def record_spend_sync(self, reservation: QuotaReservation, credits_charged: int) -> None:
        """Thread-safe reconciliation when a sub-call commits credits to usage_ledger."""
        if reservation.credits_reserved <= 0 or credits_charged <= 0:
            return
        with self._counter_lock:
            prev_remaining = reservation.remaining_reserved
            reservation.credits_committed += credits_charged
            new_remaining = reservation.remaining_reserved
            delta = prev_remaining - new_remaining
            if delta <= 0:
                return
            self._decrement_inflight(reservation.user_id, reservation.session_id, delta)

    async def record_spend(self, reservation: QuotaReservation, credits_charged: int) -> None:
        """Reconcile committed sub-call spend so it is never double-counted."""
        self.record_spend_sync(reservation, credits_charged)

    def _decrement_inflight(
        self,
        user_id: str,
        session_id: str | None,
        amount: int,
    ) -> None:
        if amount <= 0:
            return
        updated_user = max(0, self._user_inflight.get(user_id, 0) - amount)
        if updated_user == 0:
            self._user_inflight.pop(user_id, None)
        else:
            self._user_inflight[user_id] = updated_user

        if session_id:
            key = (user_id, session_id)
            updated_sess = max(0, self._session_inflight.get(key, 0) - amount)
            if updated_sess == 0:
                self._session_inflight.pop(key, None)
            else:
                self._session_inflight[key] = updated_sess

    async def release(self, reservation: QuotaReservation) -> None:
        """Release any remaining unspent reservation credits after operation ends."""
        if reservation.credits_reserved <= 0:
            return
        with self._counter_lock:
            self._active_reservations.pop(reservation.reservation_id, None)
            unspent = reservation.remaining_reserved
            self._decrement_inflight(reservation.user_id, reservation.session_id, unspent)

    def ensure_subcall_budget_sync(
        self,
        *,
        user_id: str,
        session_id: str | None,
        now: datetime | None = None,
    ) -> None:
        """Verify remaining platform balance >= 1 before running another sub-call."""
        plan, _, _, session_used, daily_used, weekly_used = self._read_db_snapshot(
            user_id=user_id,
            session_id=session_id,
            now=now,
        )
        rules = self.rules_for(plan, "platform")
        status = QuotaStatus(
            user_id=user_id,
            plan=plan,
            key_mode="platform",
            session=self._build_window(session_used, rules.session_credits),
            daily=self._build_window(daily_used, rules.daily_credits),
            weekly=self._build_window(weekly_used, rules.weekly_credits),
            max_pages_per_session=rules.max_pages_per_session,
            allowed_tones=list(rules.allowed_tones),
            allowed_languages=list(rules.allowed_languages),
        )
        if status.session.remaining is not None and status.session.remaining < 1:
            raise QuotaExceededError(
                window="session",
                message="Per-session managed credit limit reached mid-pipeline.",
                status=status,
            )
        if status.daily.remaining is not None and status.daily.remaining < 1:
            raise QuotaExceededError(
                window="daily",
                message="Daily managed credit limit reached mid-pipeline.",
                status=status,
            )
        if status.weekly.remaining is not None and status.weekly.remaining < 1:
            raise QuotaExceededError(
                window="weekly",
                message="Weekly managed credit limit reached mid-pipeline.",
                status=status,
            )
