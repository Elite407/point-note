import asyncio
import hashlib
import logging
import os
import re
import secrets
import shutil
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any
from uuid import uuid4

from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

from app.account_routes import AccountRouteDeps, build_account_router, new_user_id
from app.config import Settings, get_settings
from app.db import get_connection, init_db, void_request_charges
from app.models.schemas import (
    AskRequest,
    AskResponse,
    AuthSessionResponse,
    ByokValidateRequest,
    ByokValidateResponse,
    JobAcceptedResponse,
    LanguageType,
    PageInfo,
    PipelineTrace,
    PublicConfig,
    QuotaStatus,
    RenameSessionRequest,
    SessionInfo,
    StageTraceEvent,
    TokenUsage,
    ToneType,
    WalkthroughVariant,
)
from app.services.accounts import Account, GoogleVerifier, get_account, verify_google_credential
from app.services.auth_tokens import (
    VALID_USER_ID_RE,
    TokenIdentity,
    read_token,
    sign_account_token,
    sign_guest_token,
)
from app.services.cache import (
    CacheBackend,
    SingleflightInProgressError,
    ask_cache_key,
    compute_uploads_sha256,
    create_cache_backend,
    doc_hash_cache_key,
    session_cache_key,
    singleflight_guard,
    singleflight_lock_key,
    walkthrough_cache_key,
)
from app.services.gates import GateValidationError
from app.services.gateway import (
    GatewayExecutionScope,
    LLMGateway,
    UpstreamUnavailableError,
    delete_user_byok_key,
    gateway_execution_scope,
    mask_api_key,
    save_user_byok_key,
)
from app.services.jobs import JobManager
from app.services.normalizer import (
    SLIDE_EXTENSIONS,
    SUPPORTED_EXTENSIONS,
    RawUpload,
    SlideConversionError,
    find_soffice_executable,
    normalize_uploads,
)
from app.services.planner import plan_session
from app.services.quota import (
    InvalidByokKeyError,
    PlanEntitlementError,
    QuotaExceededError,
    QuotaGuard,
    QuotaReservation,
)
from app.services.rate_limiter import (
    RateLimitDecision,
    SlidingWindowRateLimiter,
    create_rate_limiter,
)
from app.services.segmenter import segment_session
from app.services.session_library import create_session_library
from app.services.session_store import (
    append_trace_events,
    load_session,
    load_trace,
    sanitize_session_for_client,
    save_session,
    session_dir_for,
)
from app.services.synthesizer import (
    answer_circle_question,
    synthesize_walkthrough,
    walkthrough_variant_key,
)
from app.services.transcriber import transcribe_session

logger = logging.getLogger(__name__)

_SAFE_IMAGE_FILENAME_RE = re.compile(r"^page_\d{3}_(display|ink_mask)\.png$")
_AUTH_COOKIE_NAME = "pn_session"
_VERCEL_MAX_BODY_BYTES = 4_500_000
_MISSING_KEY_DETAIL = (
    "No Gemini API key configured. Included credits are off on this server right now, "
    "so add your own Gemini key in Settings."
)


def _is_missing_api_key_error(exc: Exception) -> bool:
    return isinstance(exc, RuntimeError) and "No Gemini API key available" in str(exc)


def _sum_usages(usages: list[TokenUsage]) -> TokenUsage:
    return TokenUsage(
        prompt_tokens=sum(u.prompt_tokens for u in usages),
        candidates_tokens=sum(u.candidates_tokens for u in usages),
        cached_tokens=sum(u.cached_tokens for u in usages),
        total_tokens=sum(u.total_tokens for u in usages),
        credits_charged=sum(u.credits_charged for u in usages),
    )


def _client_ip(request: Request, trusted_proxies: list[str]) -> str:
    peer = request.client.host if request.client and request.client.host else "unknown"
    if peer in trusted_proxies:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return peer


def _rate_limit_key(bucket: str, user_id: str, client_ip: str) -> str:
    ip_hash = hashlib.sha256(client_ip.encode("utf-8")).hexdigest()[:12]
    return f"{bucket}:{user_id}:{ip_hash}"


def _raise_rate_limit(decision: RateLimitDecision) -> None:
    raise HTTPException(
        status_code=429,
        detail={
            "error": "rate_limit_exceeded",
            "message": f"Too many requests. Retry in {decision.retry_after}s.",
            "retry_after": decision.retry_after,
        },
        headers={
            "Retry-After": str(decision.retry_after),
            "X-RateLimit-Remaining": str(decision.remaining),
        },
    )


def _layout_fingerprint(session: SessionInfo) -> str:
    payload = {
        "pages": [
            (p.page_number, [(b.block_id, b.box) for b in p.blocks]) for p in session.pages
        ],
        "beats": [
            (bt.beat_number, bt.primary_block_ids, bt.dependency_block_ids)
            for bt in session.beats
        ],
    }
    raw = repr(payload).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def create_app(
    custom_settings: Settings | None = None,
    *,
    gateway: LLMGateway | None = None,
    quota_guard: QuotaGuard | None = None,
    cache_backend: CacheBackend | None = None,
    rate_limiter: SlidingWindowRateLimiter | None = None,
    google_verifier: GoogleVerifier | None = None,
) -> FastAPI:
    """Create and configure the PointNote FastAPI application."""
    cfg = custom_settings or get_settings()
    cfg.ensure_directories()
    auth_secret = cfg.auth_secret.strip() or secrets.token_urlsafe(32)

    resolved_gateway = gateway or LLMGateway(cfg)
    resolved_quota = quota_guard or QuotaGuard(
        cfg,
        byok_validator=resolved_gateway.validate_api_key,
    )
    resolved_cache = cache_backend or create_cache_backend(cfg)
    resolved_limiter = rate_limiter or create_rate_limiter(cfg)
    library = create_session_library(cfg)
    job_manager = JobManager(ttl_seconds=cfg.job_ttl_seconds)
    soffice_semaphore = asyncio.Semaphore(max(1, cfg.max_soffice_concurrent))
    llm_semaphore = asyncio.Semaphore(max(1, cfg.max_llm_concurrent))

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI):
        cfg.ensure_directories()
        init_db(cfg.db_target)
        yield
        tasks = list(app_instance.state.background_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await app_instance.state.cache.close()
        await app_instance.state.rate_limiter.close()

    application = FastAPI(
        title=cfg.app_name,
        version="0.1.0",
        description="Visual Spatial Note Tutor API",
        lifespan=lifespan,
    )
    application.state.settings = cfg
    application.state.gateway = resolved_gateway
    application.state.quota_guard = resolved_quota
    application.state.cache = resolved_cache
    application.state.rate_limiter = resolved_limiter
    application.state.job_manager = job_manager
    application.state.soffice_semaphore = soffice_semaphore
    application.state.llm_semaphore = llm_semaphore
    application.state.background_tasks: set[asyncio.Task[Any]] = set()

    application.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Content-Type",
            "Authorization",
            "X-User-Id",
            "X-User-Gemini-Key",
        ],
        expose_headers=["Retry-After", "X-RateLimit-Remaining", "X-Job-Id"],
    )

    def _load_account(user_id: str) -> Account | None:
        with get_connection(cfg.db_target) as conn:
            return get_account(conn, user_id)

    def _identify(token: str | None) -> tuple[TokenIdentity, Account | None] | None:
        """Check a token's signature, then check it against the current account state."""
        identity = read_token(token, auth_secret) if token else None
        if identity is None:
            return None
        account = _load_account(identity.user_id)
        if identity.is_account:
            if account is None or account.token_version != identity.token_version:
                return None
        elif account is not None:
            # The guest signed up; tokens from before that no longer open the account.
            return None
        return identity, account

    def _current_guest_id(request: Request) -> str | None:
        found = _identify(request.cookies.get(_AUTH_COOKIE_NAME))
        return found[0].user_id if found and not found[0].is_account else None

    def _is_https(request: Request) -> bool:
        forwarded = request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
        return request.url.scheme == "https" or forwarded == "https"

    def _set_session_cookie(request: Request, response: Response, token: str) -> None:
        response.set_cookie(
            key=_AUTH_COOKIE_NAME,
            value=token,
            httponly=True,
            samesite="lax",
            secure=_is_https(request),
            max_age=60 * 60 * 24 * 30,
        )

    def _account_token(account: Account) -> str:
        return sign_account_token(
            account.user_id,
            account.token_version,
            auth_secret,
            ttl_seconds=cfg.account_token_ttl_seconds,
        )

    def _start_account_session(request: Request, response: Response, account: Account) -> None:
        _set_session_cookie(request, response, _account_token(account))

    def _clear_session(request: Request, response: Response) -> None:
        response.delete_cookie(
            _AUTH_COOKIE_NAME, httponly=True, samesite="lax", secure=_is_https(request)
        )

    def _get_user_id(
        request: Request,
        x_user_id: Annotated[str | None, Header()] = None,
        authorization: Annotated[str | None, Header()] = None,
    ) -> str:
        if authorization and authorization.lower().startswith("bearer "):
            bearer_token = authorization[7:].strip()
            found = _identify(bearer_token)
            if found is not None:
                return found[0].user_id
            raise HTTPException(status_code=401, detail="Invalid authentication token.")

        found = _identify(request.cookies.get(_AUTH_COOKIE_NAME))
        if found is not None:
            return found[0].user_id

        if cfg.allow_dev_user_header:
            cleaned = (x_user_id or "").strip()
            if not cleaned:
                return "local-dev"
            if not VALID_USER_ID_RE.fullmatch(cleaned):
                raise HTTPException(status_code=400, detail="Invalid X-User-Id format.")
            if _load_account(cleaned) is not None:
                raise HTTPException(status_code=401, detail="Log in to use this account.")
            return cleaned

        raise HTTPException(
            status_code=401,
            detail="Authentication required. Call POST /api/auth/session first.",
        )

    def _get_byok_key(x_user_gemini_key: Annotated[str | None, Header()] = None) -> str | None:
        if x_user_gemini_key and x_user_gemini_key.strip():
            return x_user_gemini_key.strip()
        return None

    def _assert_owner(session: SessionInfo, user_id: str) -> None:
        if session.owner_user_id and session.owner_user_id != user_id:
            raise HTTPException(status_code=403, detail="Access denied for this study session.")

    def _make_execution_scope(
        *,
        request_id: str,
        user_id: str,
        session_id: str,
        reservation: QuotaReservation,
    ) -> GatewayExecutionScope:
        def _on_charged(credits: int) -> None:
            resolved_quota.record_spend_sync(reservation, credits)

        def _budget_check() -> None:
            if reservation.key_mode == "platform":
                resolved_quota.ensure_subcall_budget_sync(
                    user_id=user_id,
                    session_id=session_id,
                )

        return GatewayExecutionScope(
            request_id=request_id,
            forced_key_mode=reservation.key_mode,
            forced_api_key=reservation.pinned_api_key,
            on_credits_charged=_on_charged,
            budget_check=_budget_check,
        )

    async def _load_session_cached(session_id: str, *, user_id: str) -> SessionInfo:
        try:
            session_dir_for(cfg.sessions_dir, session_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if await asyncio.to_thread(library.pull, session_id):
            await resolved_cache.delete(session_cache_key(session_id))
        cached = await application.state.cache.get_json(session_cache_key(session_id))
        if cached is not None:
            session = SessionInfo.model_validate(cached)
            _assert_owner(session, user_id)
            return session

        try:
            session = await asyncio.to_thread(load_session, cfg.sessions_dir, session_id)
        except FileNotFoundError as exc:
            raise HTTPException(
                status_code=404, detail=f"Session '{session_id}' not found."
            ) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        _assert_owner(session, user_id)
        await application.state.cache.set_json(
            session_cache_key(session_id),
            session.model_dump(mode="json"),
            ttl_seconds=cfg.cache_ttl_seconds,
        )
        return session

    async def _save_and_cache_session(session: SessionInfo) -> None:
        await asyncio.to_thread(save_session, cfg.sessions_dir, session)
        await application.state.cache.set_json(
            session_cache_key(session.session_id),
            session.model_dump(mode="json"),
            ttl_seconds=cfg.cache_ttl_seconds,
        )

    async def _ingest_pipeline(
        *,
        job_id: str,
        session_id: str,
        uploads: list[RawUpload],
        title: str,
        user_id: str,
        header_byok_key: str | None,
    ) -> SessionInfo:
        # Gate 0: verify BYOK validity, plan limits, and positive credit balance BEFORE Stage 1.
        pre_res = await resolved_quota.check_and_reserve(
            user_id=user_id,
            session_id=session_id,
            estimated_credits=1,
            header_byok_key=header_byok_key,
        )
        try:
            quota_status = await resolved_quota.get_status(
                user_id=user_id,
                session_id=session_id,
                header_byok_key=header_byok_key,
            )
        finally:
            await resolved_quota.release(pre_res)

        max_pages = quota_status.max_pages_per_session
        trace_events: list[StageTraceEvent] = []
        await job_manager.emit(
            job_id,
            event_type="stage1_started",
            message="Preparing your pages and checking they are sharp...",
            status="processing",
        )

        has_slides = any(Path(u.filename).suffix.lower() in SLIDE_EXTENSIONS for u in uploads)
        t1 = time.perf_counter()
        try:
            if has_slides:
                try:
                    await asyncio.wait_for(
                        soffice_semaphore.acquire(),
                        timeout=max(0.01, cfg.soffice_queue_timeout_seconds),
                    )
                except TimeoutError as exc:
                    raise SlideConversionError(
                        "Slide converter is busy handling other decks right now. "
                        "Retry shortly or export your deck as PDF and upload it instead.",
                        reason="timeout",
                    ) from exc
                try:
                    pages = await asyncio.to_thread(
                        normalize_uploads,
                        uploads,
                        session_id=session_id,
                        settings=cfg,
                        max_pages=max_pages,
                    )
                finally:
                    soffice_semaphore.release()
            else:
                pages = await asyncio.to_thread(
                    normalize_uploads,
                    uploads,
                    session_id=session_id,
                    settings=cfg,
                    max_pages=max_pages,
                )
        except Exception:
            shutil.rmtree(session_dir_for(cfg.sessions_dir, session_id), ignore_errors=True)
            raise

        source_hash = compute_uploads_sha256(uploads)
        stage1_ms = round((time.perf_counter() - t1) * 1000.0, 2)
        blurry_pages = [p.page_number for p in pages if p.is_blurry]
        trace_events.append(
            StageTraceEvent(
                stage="stage1_normalize",
                status="passed",
                duration_ms=stage1_ms,
                details={
                    "page_count": len(pages),
                    "blurry_pages": blurry_pages,
                    "source_hash": source_hash,
                },
            )
        )
        await job_manager.emit(
            job_id,
            event_type="stage1_done",
            message=f"Normalized {len(pages)} page(s).",
            data={"page_count": len(pages), "blurry_pages": blurry_pages},
        )

        # L2 SHA-256 content-addressable dedup protected by Singleflight lock.
        async with singleflight_guard(
            resolved_cache,
            singleflight_lock_key("doc_hash", source_hash),
            ttl_seconds=cfg.singleflight_ttl_seconds,
            wait_seconds=cfg.singleflight_wait_seconds,
        ):
            cached_doc = await resolved_cache.get_json(doc_hash_cache_key(source_hash))
            if cached_doc and len(cached_doc.get("pages", [])) == len(pages):
                cached_pages = [PageInfo.model_validate(p) for p in cached_doc["pages"]]
                cloned_pages = [
                    local_page.model_copy(
                        update={
                            "ink_coverage": cached_page.ink_coverage,
                            "blocks": cached_page.blocks,
                        }
                    )
                    for local_page, cached_page in zip(pages, cached_pages, strict=True)
                ]
                session = SessionInfo(
                    session_id=session_id,
                    owner_user_id=user_id,
                    title=title,
                    source_hash=source_hash,
                    pages=cloned_pages,
                    created_at=datetime.now(UTC).isoformat(),
                )
                await _save_and_cache_session(session)
                trace_events.extend(
                    [
                        StageTraceEvent(
                            stage="stage2_segment",
                            status="passed",
                            cache_hit=True,
                            details={"dedup_source_hash": source_hash},
                        ),
                        StageTraceEvent(
                            stage="stage2_5_transcribe",
                            status="skipped",
                            cache_hit=True,
                            details={"reason": "sha256_dedup_hit"},
                        ),
                    ]
                )
                await asyncio.to_thread(
                    append_trace_events, cfg.sessions_dir, session.session_id, trace_events
                )
                await asyncio.to_thread(library.push, session.session_id, include_pages=True)
                await job_manager.emit(
                    job_id,
                    event_type="completed",
                    message="You uploaded this before, so reading it again is free.",
                    status="completed",
                    data={"session_id": session.session_id, "cache_hit": True},
                )
                return session

            estimated_credits = max(1, len(pages) * 2)
            try:
                reservation = await resolved_quota.check_and_reserve(
                    user_id=user_id,
                    session_id=session_id,
                    estimated_credits=estimated_credits,
                    header_byok_key=header_byok_key,
                    page_count=len(pages),
                )
            except Exception:
                shutil.rmtree(session_dir_for(cfg.sessions_dir, session_id), ignore_errors=True)
                raise

            session = SessionInfo(
                session_id=session_id,
                owner_user_id=user_id,
                title=title,
                source_hash=source_hash,
                pages=pages,
                created_at=datetime.now(UTC).isoformat(),
            )
            try:
                scope = _make_execution_scope(
                    request_id=job_id,
                    user_id=user_id,
                    session_id=session_id,
                    reservation=reservation,
                )
                with gateway_execution_scope(scope):
                    await job_manager.emit(
                        job_id,
                        event_type="stage2_started",
                        message=(
                            "Segmenting pages into semantic blocks and verifying ink coverage..."
                        ),
                    )
                    t2 = time.perf_counter()
                    session, seg_usages = await segment_session(
                        session,
                        user_id=user_id,
                        gateway=resolved_gateway,
                        settings=cfg,
                        header_byok_key=header_byok_key,
                        max_concurrency=cfg.max_llm_concurrent,
                    )
                    stage2_ms = round((time.perf_counter() - t2) * 1000.0, 2)
                    low_coverage = any(p.ink_coverage < cfg.min_ink_coverage for p in session.pages)
                    seg_status = (
                        "failed"
                        if low_coverage
                        else ("repaired" if len(seg_usages) > len(session.pages) else "passed")
                    )
                    trace_events.append(
                        StageTraceEvent(
                            stage="stage2_segment",
                            status=seg_status,
                            duration_ms=stage2_ms,
                            tokens=_sum_usages(seg_usages),
                            details={
                                "ink_coverage_by_page": {
                                    str(p.page_number): p.ink_coverage for p in session.pages
                                },
                                "block_counts_by_page": {
                                    str(p.page_number): len(p.blocks) for p in session.pages
                                },
                            },
                        )
                    )
                    await job_manager.emit(
                        job_id,
                        event_type="stage2_done",
                        message="Found everything on your pages.",
                        data={
                            "ink_coverage": {p.page_number: p.ink_coverage for p in session.pages},
                        },
                    )

                    await job_manager.emit(
                        job_id,
                        event_type="stage2_5_started",
                        message="Reading maths and tables up close...",
                    )
                    t25 = time.perf_counter()
                    session, trans_usages = await transcribe_session(
                        session,
                        user_id=user_id,
                        gateway=resolved_gateway,
                        settings=cfg,
                        header_byok_key=header_byok_key,
                        max_concurrency=cfg.max_llm_concurrent,
                    )
                    stage25_ms = round((time.perf_counter() - t25) * 1000.0, 2)
                    trace_events.append(
                        StageTraceEvent(
                            stage="stage2_5_transcribe",
                            status="passed" if trans_usages else "skipped",
                            duration_ms=stage25_ms,
                            tokens=_sum_usages(trans_usages),
                            details={"transcribed_blocks": len(trans_usages)},
                        )
                    )
                    await job_manager.emit(
                        job_id,
                        event_type="stage2_5_done",
                        message=f"Transcribed {len(trans_usages)} math/table block(s).",
                        data={"transcribed_blocks": len(trans_usages)},
                    )
            except Exception:
                await resolved_cache.delete(session_cache_key(session_id))
                def _void_charges() -> None:
                    with get_connection(cfg.db_target) as conn:
                        void_request_charges(conn, job_id)
                await asyncio.to_thread(_void_charges)
                shutil.rmtree(session_dir_for(cfg.sessions_dir, session_id), ignore_errors=True)
                raise
            finally:
                await resolved_quota.release(reservation)

            await _save_and_cache_session(session)
            await resolved_cache.set_json(
                doc_hash_cache_key(source_hash),
                {"pages": [p.model_dump(mode="json") for p in session.pages]},
                ttl_seconds=cfg.cache_ttl_seconds,
            )
            await asyncio.to_thread(
                append_trace_events, cfg.sessions_dir, session_id, trace_events
            )
            await asyncio.to_thread(library.push, session_id, include_pages=True)
            await job_manager.emit(
                job_id,
                event_type="completed",
                message="Your notes are ready.",
                status="completed",
                data={"session_id": session_id, "cache_hit": False},
            )
            return session

    @application.post("/api/auth/session", response_model=AuthSessionResponse)
    def establish_auth_session(request: Request, response: Response) -> AuthSessionResponse:
        """Issue or refresh an HMAC-signed HttpOnly session cookie for the caller."""
        found = _identify(request.cookies.get(_AUTH_COOKIE_NAME))
        if found is not None and found[1] is not None:
            user_id = found[1].user_id
            token = _account_token(found[1])
        else:
            user_id = found[0].user_id if found is not None else new_user_id()
            token = sign_guest_token(user_id, auth_secret)
        _set_session_cookie(request, response, token)
        return AuthSessionResponse(user_id=user_id, authenticated=True, token=token)

    async def _enforce_auth_rate_limit(request: Request, bucket: str) -> None:
        ip = _client_ip(request, cfg.trusted_proxies)
        decision = await resolved_limiter.check(
            _rate_limit_key("auth", bucket, ip), limit=cfg.auth_rate_limit_per_min
        )
        if not decision.allowed:
            _raise_rate_limit(decision)

    async def _owned_session_ids(user_id: str) -> list[str]:
        owned = await asyncio.to_thread(library.list, user_id)
        return [s.session_id for s in owned]

    async def _reassign_sessions(from_user: str, to_user: str) -> None:
        for sid in await _owned_session_ids(from_user):
            await asyncio.to_thread(library.update, sid, owner_user_id=to_user)
            await resolved_cache.delete(session_cache_key(sid))

    async def _delete_user_sessions(user_id: str) -> None:
        for sid in await _owned_session_ids(user_id):
            await asyncio.to_thread(library.delete, sid)
            await resolved_cache.delete(session_cache_key(sid))

    application.include_router(
        build_account_router(
            AccountRouteDeps(
                settings=cfg,
                google_verifier=google_verifier or verify_google_credential,
                get_user_id=_get_user_id,
                current_guest_id=_current_guest_id,
                enforce_rate_limit=_enforce_auth_rate_limit,
                start_account_session=_start_account_session,
                clear_session=_clear_session,
                reassign_sessions=_reassign_sessions,
                delete_sessions=_delete_user_sessions,
            )
        )
    )

    on_vercel = bool(os.environ.get("VERCEL"))
    slides_supported = find_soffice_executable() is not None

    @application.get("/api/config", response_model=PublicConfig)
    def public_config() -> PublicConfig:
        """Return the public settings the website needs before anyone signs in."""
        return PublicConfig(
            accounts_available=cfg.accounts_available,
            google_client_id=cfg.google_client_id,
            platform_ai_available=bool(cfg.gemini_api_key),
            slides_supported=slides_supported,
            max_upload_bytes=_VERCEL_MAX_BODY_BYTES if on_vercel else cfg.max_total_upload_bytes,
            free_plan={
                "daily_credits": cfg.free_daily_credits,
                "weekly_credits": cfg.free_weekly_credits,
                "session_credits": cfg.free_session_credits,
                "max_pages": cfg.free_max_pages,
            },
            byok_max_pages=cfg.max_pages_per_session,
        )

    @application.get("/health")
    def health_check() -> dict[str, str]:
        """Basic readiness probe confirming configuration and directories are active."""
        return {
            "status": "ok",
            "app": cfg.app_name,
            "gemini_configured": "yes" if bool(cfg.gemini_api_key) else "no",
            "async_jobs_supported": "no" if os.environ.get("VERCEL") else "yes",
        }

    @application.get("/static/sessions/{session_id}/{filename}")
    async def serve_session_image(
        session_id: str,
        filename: str,
        request: Request,
        user_id: Annotated[str, Depends(_get_user_id)],
    ) -> Response:
        """Serve private page PNGs with owner verification, private Cache-Control, and ETag."""
        if not _SAFE_IMAGE_FILENAME_RE.match(filename):
            raise HTTPException(status_code=404, detail="Image asset not found.")
        await _load_session_cached(session_id, user_id=user_id)
        s_dir = session_dir_for(cfg.sessions_dir, session_id)
        target = s_dir / filename
        if not target.is_file():
            raise HTTPException(status_code=404, detail="Image asset not found.")

        stat = target.stat()
        etag_seed = f"{session_id}:{filename}:{stat.st_mtime_ns}:{stat.st_size}".encode()
        etag = f'"{hashlib.sha256(etag_seed).hexdigest()[:16]}"'
        headers = {
            "Cache-Control": "private, max-age=86400, immutable",
            "ETag": etag,
        }
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=headers)
        return FileResponse(target, media_type="image/png", headers=headers)

    @application.post("/api/sessions", status_code=201)
    async def create_session(
        request: Request,
        files: Annotated[list[UploadFile], File(...)],
        user_id: Annotated[str, Depends(_get_user_id)],
        header_byok_key: Annotated[str | None, Depends(_get_byok_key)],
        title: Annotated[str, Form()] = "",
        async_mode: Annotated[bool, Query()] = False,
    ) -> Response:
        """Upload notes (JPG/PNG/PDF/PPTX) and execute Stages 1 -> 2 -> 2.5."""
        ip = _client_ip(request, cfg.trusted_proxies)
        decision = await resolved_limiter.check(
            _rate_limit_key("upload", user_id, ip),
            limit=cfg.upload_rate_limit_per_min,
        )
        if not decision.allowed:
            _raise_rate_limit(decision)

        if not files:
            raise HTTPException(status_code=400, detail="At least one file must be uploaded.")
        if len(files) > cfg.max_upload_files:
            raise HTTPException(
                status_code=413,
                detail=f"Too many files (max {cfg.max_upload_files} per upload).",
            )

        uploads: list[RawUpload] = []
        total_bytes = 0
        for upload_file in files:
            filename = upload_file.filename or "upload.png"
            ext = Path(filename).suffix.lower()
            if ext not in SUPPORTED_EXTENSIONS:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Unsupported file format '{ext}'. "
                        f"Supported: {sorted(SUPPORTED_EXTENSIONS)}"
                    ),
                )

            chunks: list[bytes] = []
            file_bytes = 0
            while chunk := await upload_file.read(65_536):
                file_bytes += len(chunk)
                total_bytes += len(chunk)
                if file_bytes > cfg.max_file_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=(
                            f"File '{filename}' exceeds max size of "
                            f"{cfg.max_file_bytes // (1024 * 1024)} MB."
                        ),
                    )
                if total_bytes > cfg.max_total_upload_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=(
                            f"Total upload exceeds max size of "
                            f"{cfg.max_total_upload_bytes // (1024 * 1024)} MB."
                        ),
                    )
                chunks.append(chunk)

            content = b"".join(chunks)
            if not content:
                raise HTTPException(status_code=400, detail=f"Uploaded file '{filename}' is empty.")
            uploads.append(RawUpload(filename=filename, content=content))

        resolved_title = title.strip() or Path(uploads[0].filename).stem or "Untitled Notes"
        session_id = uuid4().hex[:12]
        job_id = uuid4().hex[:12]
        job_manager.create_job(job_id, session_id, owner_user_id=user_id)

        if async_mode:
            async def _background_job() -> None:
                try:
                    await _ingest_pipeline(
                        job_id=job_id,
                        session_id=session_id,
                        uploads=uploads,
                        title=resolved_title,
                        user_id=user_id,
                        header_byok_key=header_byok_key,
                    )
                except asyncio.CancelledError:
                    await job_manager.emit(
                        job_id,
                        event_type="failed",
                        message="Reading your notes was cancelled.",
                        status="failed",
                        data={"error": "cancelled"},
                    )
                    raise
                except Exception as exc:
                    logger.exception("Async ingestion job %s failed", job_id)
                    safe_msg = (
                        _MISSING_KEY_DETAIL
                        if _is_missing_api_key_error(exc)
                        else str(exc)
                        if isinstance(
                            exc,
                            (
                                ValueError,
                                QuotaExceededError,
                                PlanEntitlementError,
                                InvalidByokKeyError,
                                SlideConversionError,
                                UpstreamUnavailableError,
                            ),
                        )
                        else "Session ingestion failed."
                    )
                    await job_manager.emit(
                        job_id,
                        event_type="failed",
                        message=safe_msg,
                        status="failed",
                        data={"error": safe_msg},
                    )

            task = asyncio.create_task(_background_job())
            application.state.background_tasks.add(task)
            task.add_done_callback(application.state.background_tasks.discard)
            payload = JobAcceptedResponse(job_id=job_id, session_id=session_id, status="queued")
            return JSONResponse(
                status_code=202,
                content=payload.model_dump(mode="json"),
                headers={"X-RateLimit-Remaining": str(decision.remaining)},
            )

        try:
            session = await _ingest_pipeline(
                job_id=job_id,
                session_id=session_id,
                uploads=uploads,
                title=resolved_title,
                user_id=user_id,
                header_byok_key=header_byok_key,
            )
        except InvalidByokKeyError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        except QuotaExceededError as exc:
            raise HTTPException(
                status_code=402,
                detail={
                    "error": "quota_exceeded",
                    "window": exc.window,
                    "message": str(exc),
                    "quota": exc.status.model_dump(mode="json"),
                },
            ) from exc
        except PlanEntitlementError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except SlideConversionError as exc:
            status_map = {
                "unavailable": 503,
                "timeout": 504,
                "failed": 422,
            }
            error_code = f"slide_conversion_{exc.reason}"
            raise HTTPException(
                status_code=status_map.get(exc.reason, 422),
                detail={"error": error_code, "message": str(exc)},
            ) from exc
        except UpstreamUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except SingleflightInProgressError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            if _is_missing_api_key_error(exc):
                raise HTTPException(status_code=503, detail=_MISSING_KEY_DETAIL) from exc
            logger.exception("Ingestion failed for session %s", session_id)
            raise HTTPException(status_code=500, detail="Session ingestion failed.") from exc

        return JSONResponse(
            status_code=201,
            content=sanitize_session_for_client(session).model_dump(mode="json"),
            headers={
                "X-Job-Id": job_id,
                "X-RateLimit-Remaining": str(decision.remaining),
            },
        )

    @application.get("/api/jobs/{job_id}/events")
    async def stream_job_events(
        job_id: str,
        user_id: Annotated[str, Depends(_get_user_id)],
    ) -> StreamingResponse:
        """Stream live Server-Sent Events (SSE) for an async session upload job."""
        record = job_manager.get_job(job_id)
        if record is None:
            raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found.")
        if record.owner_user_id and record.owner_user_id != user_id:
            raise HTTPException(status_code=403, detail="Access denied for this job.")
        return StreamingResponse(
            job_manager.stream_events(job_id),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @application.get("/api/sessions", response_model=list[SessionInfo])
    def get_sessions(user_id: Annotated[str, Depends(_get_user_id)]) -> list[SessionInfo]:
        """List saved study sessions owned by the current caller."""
        return [sanitize_session_for_client(s) for s in library.list(user_id)]

    @application.get("/api/sessions/{session_id}", response_model=SessionInfo)
    async def get_session(
        session_id: str,
        user_id: Annotated[str, Depends(_get_user_id)],
    ) -> SessionInfo:
        """Retrieve a single session owned by the caller (from L2 cache or disk)."""
        session = await _load_session_cached(session_id, user_id=user_id)
        return sanitize_session_for_client(session)

    @application.patch("/api/sessions/{session_id}", response_model=SessionInfo)
    async def rename_session(
        session_id: str,
        payload: RenameSessionRequest,
        user_id: Annotated[str, Depends(_get_user_id)],
    ) -> SessionInfo:
        """Rename a session owned by the caller."""
        title = payload.title.strip()
        if not title:
            raise HTTPException(status_code=400, detail="Enter a title.")
        await _load_session_cached(session_id, user_id=user_id)
        try:
            updated = await asyncio.to_thread(library.update, session_id, title=title)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        await resolved_cache.delete(session_cache_key(session_id))
        return sanitize_session_for_client(updated)

    @application.delete("/api/sessions/{session_id}")
    async def remove_session(
        session_id: str,
        user_id: Annotated[str, Depends(_get_user_id)],
    ) -> dict[str, str]:
        """Permanently delete a session's pages, walkthroughs and trace."""
        await _load_session_cached(session_id, user_id=user_id)
        await asyncio.to_thread(library.delete, session_id)
        await resolved_cache.delete(session_cache_key(session_id))
        return {"status": "deleted"}

    @application.get("/api/sessions/{session_id}/trace", response_model=PipelineTrace)
    async def get_session_trace(
        session_id: str,
        user_id: Annotated[str, Depends(_get_user_id)],
    ) -> PipelineTrace:
        """Return pipeline_trace.json containing per-stage timings, tokens, and gate proofs."""
        await _load_session_cached(session_id, user_id=user_id)
        try:
            return await asyncio.to_thread(load_trace, cfg.sessions_dir, session_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @application.post(
        "/api/sessions/{session_id}/walkthrough",
        response_model=WalkthroughVariant,
    )
    async def generate_walkthrough(
        session_id: str,
        request: Request,
        response: Response,
        user_id: Annotated[str, Depends(_get_user_id)],
        header_byok_key: Annotated[str | None, Depends(_get_byok_key)],
        tone: Annotated[ToneType, Query()] = "friend",
        language: Annotated[LanguageType, Query()] = "english",
    ) -> WalkthroughVariant:
        """Run Stages 3 & 4 (or cached Stage 4 variant) to produce grounded walkthrough steps."""
        ip = _client_ip(request, cfg.trusted_proxies)
        decision = await resolved_limiter.check(
            _rate_limit_key("walkthrough", user_id, ip),
            limit=cfg.walkthrough_rate_limit_per_min,
        )
        if not decision.allowed:
            _raise_rate_limit(decision)
        response.headers["X-RateLimit-Remaining"] = str(decision.remaining)

        session = await _load_session_cached(session_id, user_id=user_id)

        try:
            # Verify plan entitlements & BYOK validity BEFORE serving cached Pro/Hinglish variants.
            entitlement_probe = await resolved_quota.check_and_reserve(
                user_id=user_id,
                session_id=session_id,
                estimated_credits=0,
                header_byok_key=header_byok_key,
                tone=tone,
                language=language,
            )
            await resolved_quota.release(entitlement_probe)
        except InvalidByokKeyError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        except PlanEntitlementError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

        wk_key = walkthrough_cache_key(session_id, tone, language)
        cached_wk = await resolved_cache.get_json(wk_key)
        if cached_wk is not None:
            return WalkthroughVariant.model_validate(cached_wk)

        variant_key = walkthrough_variant_key(tone, language)
        existing = session.walkthroughs.get(variant_key)
        if existing is not None and existing.steps:
            await resolved_cache.set_json(
                wk_key,
                existing.model_dump(mode="json"),
                ttl_seconds=cfg.cache_ttl_seconds,
            )
            return existing

        lock_key = singleflight_lock_key("walkthrough", session_id, tone, language)
        request_id = uuid4().hex[:12]
        try:
            async with singleflight_guard(
                resolved_cache,
                lock_key,
                ttl_seconds=cfg.singleflight_ttl_seconds,
                wait_seconds=cfg.singleflight_wait_seconds,
            ) as acquired:
                if not acquired:
                    rechecked = await resolved_cache.get_json(wk_key)
                    if rechecked is not None:
                        return WalkthroughVariant.model_validate(rechecked)
                    session = await _load_session_cached(session_id, user_id=user_id)
                    existing_after_wait = session.walkthroughs.get(variant_key)
                    if existing_after_wait is not None and existing_after_wait.steps:
                        return existing_after_wait

                estimated = 3 if not session.beats else 1
                reservation = await resolved_quota.check_and_reserve(
                    user_id=user_id,
                    session_id=session_id,
                    estimated_credits=estimated,
                    header_byok_key=header_byok_key,
                    tone=tone,
                    language=language,
                )
                trace_events: list[StageTraceEvent] = []
                try:
                    scope = _make_execution_scope(
                        request_id=request_id,
                        user_id=user_id,
                        session_id=session_id,
                        reservation=reservation,
                    )
                    with gateway_execution_scope(scope):
                        if not session.beats:
                            async with singleflight_guard(
                                resolved_cache,
                                singleflight_lock_key("plan", session_id),
                                ttl_seconds=cfg.singleflight_ttl_seconds,
                                wait_seconds=cfg.singleflight_wait_seconds,
                            ):
                                session = await _load_session_cached(session_id, user_id=user_id)
                                if not session.beats:
                                    t3 = time.perf_counter()
                                    session, plan_usages, gate3 = await asyncio.to_thread(
                                        plan_session,
                                        session,
                                        user_id=user_id,
                                        gateway=resolved_gateway,
                                        settings=cfg,
                                        header_byok_key=header_byok_key,
                                    )
                                    trace_events.append(
                                        StageTraceEvent(
                                            stage="stage3_planner",
                                            status=(
                                                "repaired" if len(plan_usages) > 1 else "passed"
                                            ),
                                            duration_ms=round(
                                                (time.perf_counter() - t3) * 1000.0, 2
                                            ),
                                            tokens=_sum_usages(plan_usages),
                                            details={
                                                "beat_count": len(session.beats),
                                                "gate3_passed": gate3.passed,
                                            },
                                        )
                                    )

                        t4 = time.perf_counter()
                        session, variant, synth_usages, gate4_reports = (
                            await synthesize_walkthrough(
                                session,
                                tone=tone,
                                language=language,
                                user_id=user_id,
                                gateway=resolved_gateway,
                                settings=cfg,
                                header_byok_key=header_byok_key,
                                max_concurrency=cfg.max_llm_concurrent,
                            )
                        )
                        any_failed = any(not r.passed for r in gate4_reports)
                        stage4_status = (
                            "failed"
                            if any_failed
                            else (
                                "repaired" if len(synth_usages) > len(variant.steps) else "passed"
                            )
                        )
                        trace_events.append(
                            StageTraceEvent(
                                stage="stage4_synth",
                                status=stage4_status,
                                duration_ms=round((time.perf_counter() - t4) * 1000.0, 2),
                                tokens=_sum_usages(synth_usages),
                                details={
                                    "tone": tone,
                                    "language": language,
                                    "step_count": len(variant.steps),
                                    "ungrounded_warnings": [
                                        r.ungrounded_numbers
                                        for r in gate4_reports
                                        if r.ungrounded_numbers
                                    ],
                                },
                            )
                        )
                finally:
                    await resolved_quota.release(reservation)

                await resolved_cache.set_json(
                    session_cache_key(session_id),
                    session.model_dump(mode="json"),
                    ttl_seconds=cfg.cache_ttl_seconds,
                )
                await resolved_cache.set_json(
                    wk_key,
                    variant.model_dump(mode="json"),
                    ttl_seconds=cfg.cache_ttl_seconds,
                )
                await asyncio.to_thread(
                    append_trace_events, cfg.sessions_dir, session_id, trace_events
                )
                await asyncio.to_thread(library.push, session_id)
                return variant
        except SingleflightInProgressError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except InvalidByokKeyError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        except QuotaExceededError as exc:
            raise HTTPException(
                status_code=402,
                detail={
                    "error": "quota_exceeded",
                    "window": exc.window,
                    "message": str(exc),
                    "quota": exc.status.model_dump(mode="json"),
                },
            ) from exc
        except PlanEntitlementError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except GateValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except UpstreamUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            if _is_missing_api_key_error(exc):
                raise HTTPException(status_code=503, detail=_MISSING_KEY_DETAIL) from exc
            raise

    @application.post("/api/sessions/{session_id}/ask", response_model=AskResponse)
    async def circle_and_ask(
        session_id: str,
        payload: AskRequest,
        request: Request,
        response: Response,
        user_id: Annotated[str, Depends(_get_user_id)],
        header_byok_key: Annotated[str | None, Depends(_get_byok_key)],
    ) -> AskResponse:
        """Run Stage 5 Circle & Ask with L2 quantized-box cache and rate limiting."""
        ip = _client_ip(request, cfg.trusted_proxies)
        decision = await resolved_limiter.check(
            _rate_limit_key("ask", user_id, ip),
            limit=cfg.ask_rate_limit_per_min,
        )
        if not decision.allowed:
            _raise_rate_limit(decision)
        response.headers["X-RateLimit-Remaining"] = str(decision.remaining)

        session = await _load_session_cached(session_id, user_id=user_id)
        if not any(p.page_number == payload.page_number for p in session.pages):
            raise HTTPException(
                status_code=400,
                detail=f"Page {payload.page_number} does not exist in session '{session_id}'.",
            )

        try:
            entitlement_probe = await resolved_quota.check_and_reserve(
                user_id=user_id,
                session_id=session_id,
                estimated_credits=0,
                header_byok_key=header_byok_key,
                tone=payload.tone,
                language=payload.language,
            )
            await resolved_quota.release(entitlement_probe)
        except InvalidByokKeyError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        except PlanEntitlementError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

        c_key = ask_cache_key(
            user_id=user_id,
            session_id=session_id,
            layout_hash=_layout_fingerprint(session),
            page_number=payload.page_number,
            selected_box=payload.selected_box,
            question=payload.question,
            tone=payload.tone,
            language=payload.language,
            conversation_history=[(m.role, m.content) for m in payload.conversation_history],
        )
        cached_ask = await resolved_cache.get_json(c_key)
        if cached_ask is not None:
            return AskResponse.model_validate(cached_ask)

        request_id = uuid4().hex[:12]
        try:
            async with singleflight_guard(
                resolved_cache,
                singleflight_lock_key("ask", c_key),
                ttl_seconds=cfg.singleflight_ttl_seconds,
                wait_seconds=cfg.singleflight_wait_seconds,
            ) as acquired:
                if not acquired:
                    rechecked = await resolved_cache.get_json(c_key)
                    if rechecked is not None:
                        return AskResponse.model_validate(rechecked)

                reservation = await resolved_quota.check_and_reserve(
                    user_id=user_id,
                    session_id=session_id,
                    estimated_credits=1,
                    header_byok_key=header_byok_key,
                    tone=payload.tone,
                    language=payload.language,
                )
                try:
                    scope = _make_execution_scope(
                        request_id=request_id,
                        user_id=user_id,
                        session_id=session_id,
                        reservation=reservation,
                    )
                    with gateway_execution_scope(scope):
                        t5 = time.perf_counter()
                        async with llm_semaphore:
                            ask_res, ask_usages = await asyncio.to_thread(
                                answer_circle_question,
                                session,
                                payload,
                                user_id=user_id,
                                gateway=resolved_gateway,
                                settings=cfg,
                                header_byok_key=header_byok_key,
                            )
                        await asyncio.to_thread(
                            append_trace_events,
                            cfg.sessions_dir,
                            session_id,
                            [
                                StageTraceEvent(
                                    stage="stage5_ask",
                                    status="passed",
                                    duration_ms=round((time.perf_counter() - t5) * 1000.0, 2),
                                    tokens=_sum_usages(ask_usages),
                                    details={
                                        "page_number": payload.page_number,
                                        "reference_block_ids": ask_res.reference_block_ids,
                                        "history_turns": len(payload.conversation_history),
                                    },
                                )
                            ],
                        )
                finally:
                    await resolved_quota.release(reservation)

                await asyncio.to_thread(library.push, session_id)
                await resolved_cache.set_json(
                    c_key,
                    ask_res.model_dump(mode="json"),
                    ttl_seconds=cfg.cache_ttl_seconds,
                )
                return ask_res
        except SingleflightInProgressError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except InvalidByokKeyError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        except QuotaExceededError as exc:
            raise HTTPException(
                status_code=402,
                detail={
                    "error": "quota_exceeded",
                    "window": exc.window,
                    "message": str(exc),
                    "quota": exc.status.model_dump(mode="json"),
                },
            ) from exc
        except PlanEntitlementError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except SlideConversionError as exc:
            status_map = {
                "unavailable": 503,
                "timeout": 504,
                "failed": 422,
            }
            error_code = f"slide_conversion_{exc.reason}"
            raise HTTPException(
                status_code=status_map.get(exc.reason, 422),
                detail={"error": error_code, "message": str(exc)},
            ) from exc
        except UpstreamUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            if _is_missing_api_key_error(exc):
                raise HTTPException(status_code=503, detail=_MISSING_KEY_DETAIL) from exc
            raise

    @application.get("/api/quota", response_model=QuotaStatus)
    async def get_quota(
        user_id: Annotated[str, Depends(_get_user_id)],
        header_byok_key: Annotated[str | None, Depends(_get_byok_key)],
        session_id: Annotated[str | None, Query()] = None,
    ) -> QuotaStatus:
        """Return current user credit usage across session, daily, and weekly windows."""
        return await resolved_quota.get_status(
            user_id=user_id,
            session_id=session_id,
            header_byok_key=header_byok_key,
        )

    @application.post("/api/byok/validate", response_model=ByokValidateResponse)
    async def validate_byok(
        payload: ByokValidateRequest,
        request: Request,
        user_id: Annotated[str, Depends(_get_user_id)],
    ) -> ByokValidateResponse:
        """Test a user's Gemini API key cleanly; only encrypt & save if save=True."""
        ip = _client_ip(request, cfg.trusted_proxies)
        decision = await resolved_limiter.check(
            _rate_limit_key("byok_validate", user_id, ip),
            limit=cfg.validate_rate_limit_per_min,
        )
        if not decision.allowed:
            _raise_rate_limit(decision)

        hint = mask_api_key(payload.api_key)
        is_valid = await asyncio.to_thread(resolved_gateway.validate_api_key, payload.api_key)
        if not is_valid:
            return ByokValidateResponse(
                valid=False,
                key_hint=hint,
                saved=False,
                message="Invalid Gemini API key or unreachable upstream.",
            )

        saved = False
        if payload.save:
            def _persist_key() -> str:
                with get_connection(cfg.db_target) as conn:
                    return save_user_byok_key(
                        conn,
                        user_id=user_id,
                        raw_key=payload.api_key,
                        encryption_key=cfg.byok_encryption_key,
                    )

            try:
                hint = await asyncio.to_thread(_persist_key)
                saved = True
            except ValueError as exc:
                logger.exception("Failed to save BYOK key due to server configuration")
                raise HTTPException(
                    status_code=500,
                    detail=(
                        "This server can't save keys right now. "
                        "Use the key without saving it instead."
                    ),
                ) from exc

        return ByokValidateResponse(
            valid=True,
            key_hint=hint,
            saved=saved,
            message="Gemini API key verified." + (" Saved encrypted." if saved else ""),
        )

    @application.delete("/api/byok")
    async def remove_byok(user_id: Annotated[str, Depends(_get_user_id)]) -> dict[str, str]:
        """Remove a user's saved encrypted BYOK key."""
        def _delete_key() -> None:
            with get_connection(cfg.db_target) as conn:
                delete_user_byok_key(conn, user_id)

        await asyncio.to_thread(_delete_key)
        return {"status": "deleted"}

    return application


app = create_app()
