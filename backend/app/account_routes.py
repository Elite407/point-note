"""Sign-up, sign-in, profile and account deletion routes."""

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.config import Settings
from app.db import get_connection
from app.models.schemas import (
    ChangePasswordRequest,
    DeleteAccountRequest,
    GoogleSignInRequest,
    LoginRequest,
    SignupRequest,
    UserProfile,
)
from app.services.accounts import (
    Account,
    AccountError,
    GoogleVerifier,
    create_account,
    delete_user,
    get_account,
    get_account_by_email,
    hash_password,
    merge_guest_rows,
    normalize_email,
    set_password,
    sign_in_with_google,
    verify_password,
)

logger = logging.getLogger(__name__)

_ACCOUNTS_OFF_DETAIL = (
    "Accounts are switched off on this server because it has no permanent storage yet. "
    "You can keep using PointNote as a guest."
)


@dataclass(frozen=True)
class AccountRouteDeps:
    """Pieces of the main application that account routes build on."""

    settings: Settings
    google_verifier: GoogleVerifier
    get_user_id: Callable[..., str]
    current_guest_id: Callable[[Request], str | None]
    enforce_rate_limit: Callable[[Request, str], Awaitable[None]]
    start_account_session: Callable[[Request, Response, Account], None]
    clear_session: Callable[[Request, Response], None]
    reassign_sessions: Callable[[str, str], Awaitable[None]]
    delete_sessions: Callable[[str], Awaitable[None]]


def new_user_id() -> str:
    return f"u_{uuid4().hex[:16]}"


def _http_error(exc: AccountError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=str(exc))


def _profile(
    user_id: str, account: Account | None, *, password_removed: bool = False
) -> UserProfile:
    if account is None:
        return UserProfile(user_id=user_id)
    return UserProfile(
        user_id=user_id,
        is_guest=False,
        email=account.email,
        display_name=account.display_name,
        has_password=account.password_hash is not None,
        has_google=account.google_sub is not None,
        created_at=account.created_at,
        password_removed=password_removed,
    )


def build_account_router(deps: AccountRouteDeps) -> APIRouter:
    """Create the ``/api/auth`` router for accounts."""
    cfg = deps.settings
    router = APIRouter(prefix="/api/auth")

    def _require_accounts() -> None:
        if not cfg.accounts_available:
            raise HTTPException(status_code=503, detail=_ACCOUNTS_OFF_DETAIL)

    def _load_account(user_id: str) -> Account | None:
        with get_connection(cfg.db_target) as conn:
            return get_account(conn, user_id)

    async def _adopt_guest(guest_id: str | None, account: Account) -> None:
        """Bring notes, usage and a saved key from the guest cookie into the account."""
        if guest_id is None or guest_id == account.user_id:
            return
        await deps.reassign_sessions(guest_id, account.user_id)

        def _merge() -> None:
            with get_connection(cfg.db_target) as conn:
                merge_guest_rows(conn, guest_id=guest_id, account_id=account.user_id)

        await asyncio.to_thread(_merge)

    @router.get("/me", response_model=UserProfile)
    def read_me(user_id: Annotated[str, Depends(deps.get_user_id)]) -> UserProfile:
        """Return the caller's profile; guests get ``is_guest: true``."""
        return _profile(user_id, _load_account(user_id))

    @router.post(
        "/signup",
        response_model=UserProfile,
        status_code=201,
        dependencies=[Depends(_require_accounts)],
    )
    async def sign_up(payload: SignupRequest, request: Request, response: Response) -> UserProfile:
        """Create an email account. A guest's id is upgraded, so their notes stay put."""
        await deps.enforce_rate_limit(request, "signup")
        guest_id = await asyncio.to_thread(deps.current_guest_id, request)

        def _create() -> Account:
            email = normalize_email(payload.email)
            password_hash = hash_password(payload.password)
            with get_connection(cfg.db_target) as conn:
                return create_account(
                    conn,
                    user_id=guest_id or new_user_id(),
                    email=email,
                    display_name=payload.display_name,
                    password_hash=password_hash,
                )

        try:
            account = await asyncio.to_thread(_create)
        except AccountError as exc:
            raise _http_error(exc) from exc
        deps.start_account_session(request, response, account)
        return _profile(account.user_id, account)

    @router.post("/login", response_model=UserProfile, dependencies=[Depends(_require_accounts)])
    async def log_in(payload: LoginRequest, request: Request, response: Response) -> UserProfile:
        """Sign in with email + password and bring along any guest notes."""
        email = payload.email.strip().lower()
        email_tag = hashlib.sha256(email.encode("utf-8")).hexdigest()[:12]
        await deps.enforce_rate_limit(request, f"login:{email_tag}")

        def _check() -> Account | None:
            with get_connection(cfg.db_target) as conn:
                account = get_account_by_email(conn, email)
            matches = verify_password(payload.password, account.password_hash if account else None)
            return account if matches else None

        account = await asyncio.to_thread(_check)
        if account is None:
            raise HTTPException(status_code=401, detail="Email or password is incorrect.")
        guest_id = await asyncio.to_thread(deps.current_guest_id, request)
        await _adopt_guest(guest_id, account)
        deps.start_account_session(request, response, account)
        return _profile(account.user_id, account)

    @router.post("/google", response_model=UserProfile, dependencies=[Depends(_require_accounts)])
    async def google_sign_in(
        payload: GoogleSignInRequest, request: Request, response: Response
    ) -> UserProfile:
        """Sign in or sign up with a Google Identity ID token."""
        if not cfg.google_client_id:
            raise HTTPException(status_code=503, detail="Google sign-in is not set up yet.")
        await deps.enforce_rate_limit(request, "google")
        try:
            claims = await asyncio.to_thread(
                deps.google_verifier, payload.credential, cfg.google_client_id
            )
        except Exception as exc:
            logger.warning("Google sign-in rejected: %s", type(exc).__name__)
            raise HTTPException(
                status_code=401, detail="Google could not confirm that sign-in. Try again."
            ) from exc

        guest_id = await asyncio.to_thread(deps.current_guest_id, request)

        def _sign_in() -> tuple[Account, bool]:
            with get_connection(cfg.db_target) as conn:
                return sign_in_with_google(
                    conn, claims=claims, new_user_id=guest_id or new_user_id()
                )

        try:
            account, password_removed = await asyncio.to_thread(_sign_in)
        except AccountError as exc:
            raise _http_error(exc) from exc
        await _adopt_guest(guest_id, account)
        deps.start_account_session(request, response, account)
        return _profile(account.user_id, account, password_removed=password_removed)

    @router.post("/logout")
    def log_out(request: Request, response: Response) -> dict[str, str]:
        """Clear the session cookie on this device."""
        deps.clear_session(request, response)
        return {"status": "logged_out"}

    @router.post("/password", response_model=UserProfile)
    async def change_password(
        payload: ChangePasswordRequest,
        request: Request,
        response: Response,
        user_id: Annotated[str, Depends(deps.get_user_id)],
    ) -> UserProfile:
        """Set a new password and sign out every other device."""
        await deps.enforce_rate_limit(request, f"password:{user_id}")

        def _change() -> Account:
            account = _load_account(user_id)
            if account is None:
                raise AccountError("Log in to change your password.", status_code=401)
            if account.password_hash is not None and not verify_password(
                payload.current_password, account.password_hash
            ):
                raise AccountError("Your current password is incorrect.", status_code=403)
            new_hash = hash_password(payload.new_password)
            with get_connection(cfg.db_target) as conn:
                return set_password(conn, user_id, new_hash)

        try:
            account = await asyncio.to_thread(_change)
        except AccountError as exc:
            raise _http_error(exc) from exc
        deps.start_account_session(request, response, account)
        return _profile(user_id, account)

    @router.post("/delete-account")
    async def delete_account(
        payload: DeleteAccountRequest,
        request: Request,
        response: Response,
        user_id: Annotated[str, Depends(deps.get_user_id)],
    ) -> dict[str, str]:
        """Permanently delete the account, its notes, usage rows and saved key."""
        await deps.enforce_rate_limit(request, f"delete:{user_id}")

        def _authorize() -> None:
            account = _load_account(user_id)
            if account is None:
                raise AccountError("Log in to delete your account.", status_code=401)
            if payload.confirm_email.strip().lower() != account.email:
                raise AccountError("That email does not match this account.", status_code=403)
            if account.password_hash is not None and not verify_password(
                payload.password, account.password_hash
            ):
                raise AccountError("Your password is incorrect.", status_code=403)

        def _delete() -> None:
            with get_connection(cfg.db_target) as conn:
                delete_user(conn, user_id)

        try:
            await asyncio.to_thread(_authorize)
        except AccountError as exc:
            raise _http_error(exc) from exc
        await deps.delete_sessions(user_id)
        await asyncio.to_thread(_delete)
        deps.clear_session(request, response)
        return {"status": "deleted"}

    return router
