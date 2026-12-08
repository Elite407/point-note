import asyncio
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from app.config import Settings
from app.db import ensure_user, get_connection, get_credit_usage, init_db
from app.models.schemas import (
    KeyMode,
    LanguageType,
    PlanTier,
    QuotaStatus,
    QuotaWindow,
    ToneType,
)
from app.services.gateway import get_saved_byok_hint


@dataclass(frozen=True)
class PlanRules:
    """Entitlements and credit caps for a single plan tier."""

    daily_credits: int | None
    weekly_credits: int | None
    session_credits: int | None
    max_pages_per_session: int
    allowed_tones: tuple[ToneType, ...]
    allowed_languages: tuple[LanguageType, ...]


@dataclass(frozen=True)
class QuotaReservation:
    """In-flight atomic credit reservation token released after LLM execution."""

    reservation_id: str
    user_id: str
    session_id: str | None
    credits_reserved: int
    key_mode: KeyMode


class PlanEntitlementError(PermissionError):
    """Raised when a user requests a tone, language, or page count outside their plan."""


class QuotaExceededError(RuntimeError):
    """Raised when session, daily, or weekly managed credit caps are exhausted."""

    def __init__(self, *, window: str, message: str, status: QuotaStatus) -> None:
        super().__init__(message)
        self.window = window
        self.status = status


class QuotaGuard:
    """Enforces 3-window credit quotas (session/daily/weekly) and plan rules atomically."""

    def __init__(self, settings: Settings, db_path: Path | None = None) -> None:
        self.settings = settings
        self.db_path = db_path or settings.db_path
        init_db(self.db_path)
        self._lock = asyncio.Lock()
        self._user_inflight: dict[str, int] = defaultdict(int)
        self._session_inflight: dict[tuple[str, str], int] = defaultdict(int)

    def rules_for(self, plan: PlanTier, key_mode: KeyMode) -> PlanRules:
        """Return effective PlanRules for a user's plan and active key mode."""
        if key_mode == "byok" or plan == "byok":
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

    def _resolve_plan_and_mode(
        self,
        *,
        user_id: str,
        header_byok_key: str | None = None,
    ) -> tuple[PlanTier, KeyMode, str | None]:
        with get_connection(self.db_path) as conn:
            raw_plan = ensure_user(conn, user_id)
            saved_hint = get_saved_byok_hint(conn, user_id)
        plan: PlanTier = (
            raw_plan if raw_plan in ("free", "pro", "byok") else "free"  # type: ignore[assignment]
        )
        byok_active = bool(header_byok_key and header_byok_key.strip()) or saved_hint is not None
        key_mode: KeyMode = "byok" if byok_active else "platform"
        return plan, key_mode, saved_hint

    def _build_window(self, used: int, limit: int | None) -> QuotaWindow:
        if limit is None:
            return QuotaWindow(used=used, limit=None, remaining=None)
        return QuotaWindow(used=used, limit=limit, remaining=max(0, limit - used))

    def _read_status_sync(
        self,
        *,
        user_id: str,
        session_id: str | None = None,
        header_byok_key: str | None = None,
        now: datetime | None = None,
    ) -> QuotaStatus:
        plan, key_mode, saved_hint = self._resolve_plan_and_mode(
            user_id=user_id,
            header_byok_key=header_byok_key,
        )
        rules = self.rules_for(plan, key_mode)
        with get_connection(self.db_path) as conn:
            session_used, daily_used, weekly_used = get_credit_usage(
                conn, user_id, session_id=session_id, now=now
            )

        inflight_user = self._user_inflight.get(user_id, 0)
        inflight_sess = (
            self._session_inflight.get((user_id, session_id), 0) if session_id else 0
        )

        return QuotaStatus(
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
            return self._read_status_sync(
                user_id=user_id,
                session_id=session_id,
                header_byok_key=header_byok_key,
                now=now,
            )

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
        """Verify plan rules and atomically reserve credits across all 3 windows."""
        async with self._lock:
            status = self._read_status_sync(
                user_id=user_id,
                session_id=session_id,
                header_byok_key=header_byok_key,
                now=now,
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

            self._user_inflight[user_id] += estimated_credits
            if session_id:
                self._session_inflight[(user_id, session_id)] += estimated_credits

            return QuotaReservation(
                reservation_id=uuid4().hex,
                user_id=user_id,
                session_id=session_id,
                credits_reserved=estimated_credits,
                key_mode="platform",
            )

    async def release(self, reservation: QuotaReservation) -> None:
        """Release an in-flight reservation after SQLite ledger reconciliation completes."""
        if reservation.credits_reserved <= 0:
            return
        async with self._lock:
            current_user = self._user_inflight.get(reservation.user_id, 0)
            updated_user = max(0, current_user - reservation.credits_reserved)
            if updated_user == 0:
                self._user_inflight.pop(reservation.user_id, None)
            else:
                self._user_inflight[reservation.user_id] = updated_user

            if reservation.session_id:
                key = (reservation.user_id, reservation.session_id)
                current_sess = self._session_inflight.get(key, 0)
                updated_sess = max(0, current_sess - reservation.credits_reserved)
                if updated_sess == 0:
                    self._session_inflight.pop(key, None)
                else:
                    self._session_inflight[key] = updated_sess
