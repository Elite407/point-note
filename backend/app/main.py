import asyncio
import hashlib
import re
import shutil
import time
from contextlib import asynccontextmanager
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

from app.config import Settings, get_settings
from app.db import get_connection, init_db
from app.models.schemas import (
    AskRequest,
    AskResponse,
    ByokValidateRequest,
    ByokValidateResponse,
    JobAcceptedResponse,
    LanguageType,
    PageInfo,
    PipelineTrace,
    QuotaStatus,
    SessionInfo,
    StageTraceEvent,
    TokenUsage,
    ToneType,
    WalkthroughVariant,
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
    LLMGateway,
    UpstreamUnavailableError,
    delete_user_byok_key,
    mask_api_key,
    save_user_byok_key,
)
from app.services.jobs import JobManager
from app.services.normalizer import (
    SLIDE_EXTENSIONS,
    SUPPORTED_EXTENSIONS,
    RawUpload,
    create_normalized_session,
)
from app.services.planner import plan_session
from app.services.quota import PlanEntitlementError, QuotaExceededError, QuotaGuard
from app.services.rate_limiter import (
    RateLimitDecision,
    SlidingWindowRateLimiter,
    create_rate_limiter,
)
from app.services.segmenter import segment_session
from app.services.session_store import (
    append_trace_events,
    list_sessions,
    load_session,
    load_trace,
    save_session,
    session_dir_for,
)
from app.services.synthesizer import (
    answer_circle_question,
    synthesize_walkthrough,
    walkthrough_variant_key,
)
from app.services.transcriber import transcribe_session

_SAFE_IMAGE_FILENAME_RE = re.compile(r"^page_\d{3}_(display|hires|ink_mask)\.png$")


def _sum_usages(usages: list[TokenUsage]) -> TokenUsage:
    return TokenUsage(
        prompt_tokens=sum(u.prompt_tokens for u in usages),
        candidates_tokens=sum(u.candidates_tokens for u in usages),
        cached_tokens=sum(u.cached_tokens for u in usages),
        total_tokens=sum(u.total_tokens for u in usages),
        credits_charged=sum(u.credits_charged for u in usages),
    )


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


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


def create_app(
    custom_settings: Settings | None = None,
    *,
    gateway: LLMGateway | None = None,
    quota_guard: QuotaGuard | None = None,
    cache_backend: CacheBackend | None = None,
    rate_limiter: SlidingWindowRateLimiter | None = None,
) -> FastAPI:
    """Create and configure the PointNote FastAPI application."""
    cfg = custom_settings or get_settings()
    cfg.ensure_directories()

    resolved_gateway = gateway or LLMGateway(cfg)
    resolved_quota = quota_guard or QuotaGuard(cfg, db_path=cfg.db_path)
    resolved_cache = cache_backend or create_cache_backend(cfg)
    resolved_limiter = rate_limiter or create_rate_limiter(cfg)
    job_manager = JobManager()
    soffice_semaphore = asyncio.Semaphore(max(1, cfg.max_soffice_concurrent))
    llm_semaphore = asyncio.Semaphore(max(1, cfg.max_llm_concurrent))

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI):
        cfg.ensure_directories()
        init_db(cfg.db_path)
        yield
        await app_instance.state.cache.close()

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
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def _get_user_id(x_user_id: Annotated[str | None, Header()] = None) -> str:
        cleaned = (x_user_id or "").strip()
        return cleaned or "local-dev"

    def _get_byok_key(x_user_gemini_key: Annotated[str | None, Header()] = None) -> str | None:
        if x_user_gemini_key and x_user_gemini_key.strip():
            return x_user_gemini_key.strip()
        return None

    async def _load_session_cached(session_id: str) -> SessionInfo:
        cached = await application.state.cache.get_json(session_cache_key(session_id))
        if cached is not None:
            return SessionInfo.model_validate(cached)
        try:
            session = load_session(cfg.sessions_dir, session_id)
        except FileNotFoundError as exc:
            raise HTTPException(
                status_code=404, detail=f"Session '{session_id}' not found."
            ) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await application.state.cache.set_json(
            session_cache_key(session_id),
            session.model_dump(mode="json"),
            ttl_seconds=cfg.cache_ttl_seconds,
        )
        return session

    async def _save_and_cache_session(session: SessionInfo) -> None:
        save_session(cfg.sessions_dir, session)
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
        trace_events: list[StageTraceEvent] = []
        await job_manager.emit(
            job_id,
            event_type="stage1_started",
            message="Normalizing files, checking sharpness, and extracting ink masks...",
            status="processing",
        )
        quota_status = await resolved_quota.get_status(
            user_id=user_id,
            session_id=session_id,
            header_byok_key=header_byok_key,
        )
        max_pages = quota_status.max_pages_per_session

        has_slides = any(Path(u.filename).suffix.lower() in SLIDE_EXTENSIONS for u in uploads)
        t1 = time.perf_counter()
        if has_slides:
            async with soffice_semaphore:
                session = await asyncio.to_thread(
                    create_normalized_session,
                    uploads,
                    title=title,
                    settings=cfg,
                    session_id=session_id,
                    max_pages=max_pages,
                )
        else:
            session = await asyncio.to_thread(
                create_normalized_session,
                uploads,
                title=title,
                settings=cfg,
                session_id=session_id,
                max_pages=max_pages,
            )

        source_hash = compute_uploads_sha256(uploads)
        session = session.model_copy(update={"source_hash": source_hash})
        await _save_and_cache_session(session)

        stage1_ms = round((time.perf_counter() - t1) * 1000.0, 2)
        blurry_pages = [p.page_number for p in session.pages if p.is_blurry]
        trace_events.append(
            StageTraceEvent(
                stage="stage1_normalize",
                status="passed",
                duration_ms=stage1_ms,
                details={
                    "page_count": len(session.pages),
                    "blurry_pages": blurry_pages,
                    "source_hash": source_hash,
                },
            )
        )
        await job_manager.emit(
            job_id,
            event_type="stage1_done",
            message=f"Normalized {len(session.pages)} page(s).",
            data={"page_count": len(session.pages), "blurry_pages": blurry_pages},
        )

        # L2 SHA-256 content-addressable dedup check
        cached_doc = await resolved_cache.get_json(doc_hash_cache_key(source_hash))
        if cached_doc and len(cached_doc.get("pages", [])) == len(session.pages):
            cached_pages = [PageInfo.model_validate(p) for p in cached_doc["pages"]]
            cloned_pages = [
                local_page.model_copy(
                    update={
                        "ink_coverage": cached_page.ink_coverage,
                        "blocks": cached_page.blocks,
                    }
                )
                for local_page, cached_page in zip(session.pages, cached_pages, strict=True)
            ]
            session = session.model_copy(update={"pages": cloned_pages})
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
            append_trace_events(cfg.sessions_dir, session.session_id, trace_events)
            await job_manager.emit(
                job_id,
                event_type="completed",
                message="Matched verified layout cache (0 indexing credits).",
                status="completed",
                data={"session_id": session.session_id, "cache_hit": True},
            )
            return session

        estimated_credits = max(1, len(session.pages) * 2)
        try:
            reservation = await resolved_quota.check_and_reserve(
                user_id=user_id,
                session_id=session.session_id,
                estimated_credits=estimated_credits,
                header_byok_key=header_byok_key,
                page_count=len(session.pages),
            )
        except Exception:
            await resolved_cache.delete(session_cache_key(session.session_id))
            shutil.rmtree(session_dir_for(cfg.sessions_dir, session.session_id), ignore_errors=True)
            raise
        try:
            await job_manager.emit(
                job_id,
                event_type="stage2_started",
                message="Segmenting pages into semantic blocks and verifying ink coverage...",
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
            trace_events.append(
                StageTraceEvent(
                    stage="stage2_segment",
                    status="passed",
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
                message="Layout segmentation and Gate 2 ink coverage verified.",
                data={
                    "ink_coverage": {p.page_number: p.ink_coverage for p in session.pages},
                },
            )

            await job_manager.emit(
                job_id,
                event_type="stage2_5_started",
                message="Transcribing high-resolution math, matrices, and tables...",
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
            await resolved_cache.delete(session_cache_key(session.session_id))
            shutil.rmtree(session_dir_for(cfg.sessions_dir, session.session_id), ignore_errors=True)
            raise
        finally:
            await resolved_quota.release(reservation)

        await _save_and_cache_session(session)
        await resolved_cache.set_json(
            doc_hash_cache_key(source_hash),
            {"pages": [p.model_dump(mode="json") for p in session.pages]},
            ttl_seconds=cfg.cache_ttl_seconds,
        )
        append_trace_events(cfg.sessions_dir, session.session_id, trace_events)
        await job_manager.emit(
            job_id,
            event_type="completed",
            message="Session ready for walkthrough and Circle & Ask.",
            status="completed",
            data={"session_id": session.session_id, "cache_hit": False},
        )
        return session

    @application.get("/health")
    def health_check() -> dict[str, str]:
        """Basic readiness probe confirming configuration and directories are active."""
        return {
            "status": "ok",
            "app": cfg.app_name,
            "gemini_configured": "yes" if bool(cfg.gemini_api_key) else "no",
        }

    @application.get("/static/sessions/{session_id}/{filename}")
    def serve_session_image(
        session_id: str,
        filename: str,
        request: Request,
    ) -> Response:
        """Serve immutable page PNGs with L1 browser Cache-Control and ETag support."""
        if not _SAFE_IMAGE_FILENAME_RE.match(filename):
            raise HTTPException(status_code=404, detail="Image asset not found.")
        try:
            s_dir = session_dir_for(cfg.sessions_dir, session_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        target = s_dir / filename
        if not target.is_file():
            raise HTTPException(status_code=404, detail="Image asset not found.")

        stat = target.stat()
        etag_seed = f"{session_id}:{filename}:{stat.st_mtime_ns}:{stat.st_size}".encode()
        etag = f'"{hashlib.sha256(etag_seed).hexdigest()[:16]}"'
        headers = {
            "Cache-Control": "public, max-age=86400, immutable",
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
        decision = await resolved_limiter.check(
            f"upload:{user_id}:{_client_ip(request)}",
            limit=cfg.upload_rate_limit_per_min,
        )
        if not decision.allowed:
            _raise_rate_limit(decision)

        if not files:
            raise HTTPException(status_code=400, detail="At least one file must be uploaded.")

        uploads: list[RawUpload] = []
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
            content = await upload_file.read()
            if not content:
                raise HTTPException(status_code=400, detail=f"Uploaded file '{filename}' is empty.")
            uploads.append(RawUpload(filename=filename, content=content))

        resolved_title = title.strip() or Path(uploads[0].filename).stem or "Untitled Notes"
        session_id = uuid4().hex[:12]
        job_id = uuid4().hex[:12]
        job_manager.create_job(job_id, session_id)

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
                except Exception as exc:
                    await job_manager.emit(
                        job_id,
                        event_type="failed",
                        message=str(exc),
                        status="failed",
                        data={"error": str(exc)},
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
        except UpstreamUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

        return JSONResponse(
            status_code=201,
            content=session.model_dump(mode="json"),
            headers={
                "X-Job-Id": job_id,
                "X-RateLimit-Remaining": str(decision.remaining),
            },
        )

    @application.get("/api/jobs/{job_id}/events")
    async def stream_job_events(job_id: str) -> StreamingResponse:
        """Stream live Server-Sent Events (SSE) for an async session upload job."""
        record = job_manager.get_job(job_id)
        if record is None:
            raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found.")
        return StreamingResponse(
            job_manager.stream_events(job_id),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @application.get("/api/sessions", response_model=list[SessionInfo])
    def get_sessions() -> list[SessionInfo]:
        """List saved study sessions sorted newest-first."""
        return list_sessions(cfg.sessions_dir)

    @application.get("/api/sessions/{session_id}", response_model=SessionInfo)
    async def get_session(session_id: str) -> SessionInfo:
        """Retrieve a single session (from L2 cache or disk)."""
        return await _load_session_cached(session_id)

    @application.get("/api/sessions/{session_id}/trace", response_model=PipelineTrace)
    def get_session_trace(session_id: str) -> PipelineTrace:
        """Return pipeline_trace.json containing per-stage timings, tokens, and gate proofs."""
        try:
            return load_trace(cfg.sessions_dir, session_id)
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
        user_id: Annotated[str, Depends(_get_user_id)],
        header_byok_key: Annotated[str | None, Depends(_get_byok_key)],
        tone: Annotated[ToneType, Query()] = "friend",
        language: Annotated[LanguageType, Query()] = "english",
    ) -> WalkthroughVariant:
        """Run Stages 3 & 4 (or cached Stage 4 variant) to produce grounded walkthrough steps."""
        session = await _load_session_cached(session_id)

        # Enforce plan tone/language rules even on first check.
        status = await resolved_quota.get_status(
            user_id=user_id,
            session_id=session_id,
            header_byok_key=header_byok_key,
        )
        if tone not in status.allowed_tones:
            raise HTTPException(
                status_code=403,
                detail=f"Tone '{tone}' requires Student Pro or BYOK mode.",
            )
        if language not in status.allowed_languages:
            raise HTTPException(
                status_code=403,
                detail=f"Language '{language}' requires Student Pro or BYOK mode.",
            )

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
        try:
            async with singleflight_guard(
                resolved_cache,
                lock_key,
                ttl_seconds=cfg.singleflight_ttl_seconds,
                wait_seconds=5.0,
            ) as acquired:
                if not acquired:
                    rechecked = await resolved_cache.get_json(wk_key)
                    if rechecked is not None:
                        return WalkthroughVariant.model_validate(rechecked)
                    session = await _load_session_cached(session_id)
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
                                status="repaired" if len(plan_usages) > 1 else "passed",
                                duration_ms=round((time.perf_counter() - t3) * 1000.0, 2),
                                tokens=_sum_usages(plan_usages),
                                details={
                                    "beat_count": len(session.beats),
                                    "gate3_passed": gate3.passed,
                                },
                            )
                        )

                    t4 = time.perf_counter()
                    session, variant, synth_usages, gate4_reports = await synthesize_walkthrough(
                        session,
                        tone=tone,
                        language=language,
                        user_id=user_id,
                        gateway=resolved_gateway,
                        settings=cfg,
                        header_byok_key=header_byok_key,
                        max_concurrency=cfg.max_llm_concurrent,
                    )
                    trace_events.append(
                        StageTraceEvent(
                            stage="stage4_synth",
                            status=(
                                "repaired" if len(synth_usages) > len(variant.steps) else "passed"
                            ),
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

                await _save_and_cache_session(session)
                await resolved_cache.set_json(
                    wk_key,
                    variant.model_dump(mode="json"),
                    ttl_seconds=cfg.cache_ttl_seconds,
                )
                append_trace_events(cfg.sessions_dir, session_id, trace_events)
                return variant
        except SingleflightInProgressError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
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
        decision = await resolved_limiter.check(
            f"ask:{user_id}:{_client_ip(request)}",
            limit=cfg.ask_rate_limit_per_min,
        )
        if not decision.allowed:
            _raise_rate_limit(decision)
        response.headers["X-RateLimit-Remaining"] = str(decision.remaining)

        session = await _load_session_cached(session_id)
        if not any(p.page_number == payload.page_number for p in session.pages):
            raise HTTPException(
                status_code=400,
                detail=f"Page {payload.page_number} does not exist in session '{session_id}'.",
            )

        status = await resolved_quota.get_status(
            user_id=user_id,
            session_id=session_id,
            header_byok_key=header_byok_key,
        )
        if payload.tone not in status.allowed_tones:
            raise HTTPException(
                status_code=403,
                detail=f"Tone '{payload.tone}' requires Student Pro or BYOK mode.",
            )
        if payload.language not in status.allowed_languages:
            raise HTTPException(
                status_code=403,
                detail=f"Language '{payload.language}' requires Student Pro or BYOK mode.",
            )

        c_key = ask_cache_key(
            doc_key=session.source_hash or session.session_id,
            page_number=payload.page_number,
            selected_box=payload.selected_box,
            question=payload.question,
            tone=payload.tone,
            language=payload.language,
        )
        cached_ask = await resolved_cache.get_json(c_key)
        if cached_ask is not None:
            return AskResponse.model_validate(cached_ask)

        try:
            reservation = await resolved_quota.check_and_reserve(
                user_id=user_id,
                session_id=session_id,
                estimated_credits=1,
                header_byok_key=header_byok_key,
                tone=payload.tone,
                language=payload.language,
            )
            try:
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
                append_trace_events(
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
                            },
                        )
                    ],
                )
            finally:
                await resolved_quota.release(reservation)

            await resolved_cache.set_json(
                c_key,
                ask_res.model_dump(mode="json"),
                ttl_seconds=cfg.cache_ttl_seconds,
            )
            return ask_res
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
        except UpstreamUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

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
        user_id: Annotated[str, Depends(_get_user_id)],
    ) -> ByokValidateResponse:
        """Test a user's Gemini API key cleanly; only encrypt & save if save=True."""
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
            try:
                with get_connection(cfg.db_path) as conn:
                    hint = save_user_byok_key(
                        conn,
                        user_id=user_id,
                        raw_key=payload.api_key,
                        encryption_key=cfg.byok_encryption_key,
                    )
                saved = True
            except ValueError as exc:
                raise HTTPException(status_code=500, detail=str(exc)) from exc

        return ByokValidateResponse(
            valid=True,
            key_hint=hint,
            saved=saved,
            message="Gemini API key verified." + (" Saved encrypted." if saved else ""),
        )

    @application.delete("/api/byok")
    def remove_byok(user_id: Annotated[str, Depends(_get_user_id)]) -> dict[str, str]:
        """Remove a user's saved encrypted BYOK key."""
        with get_connection(cfg.db_path) as conn:
            delete_user_byok_key(conn, user_id)
        return {"status": "deleted"}

    return application


app = create_app()
