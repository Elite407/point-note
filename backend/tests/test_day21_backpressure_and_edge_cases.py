import asyncio
import secrets
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pymupdf
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services.gateway import LLMGateway, UpstreamUnavailableError
from app.services.planner import PlanDraft
from app.services.quota import QuotaGuard
from app.services.segmenter import PageLayoutDraft, RawDetectedBlock
from app.services.synthesizer import StepDraft
from app.services.transcriber import TranscriptionDraft


class _FakeApiError(RuntimeError):
    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


def _make_settings(
    tmp_path: Path,
    *,
    max_soffice_concurrent: int = 2,
    soffice_queue_timeout_seconds: float = 5.0,
    soffice_timeout_seconds: int = 10,
    upload_rate_limit_per_min: int = 20,
    walkthrough_rate_limit_per_min: int = 20,
    llm_max_retries: int = 2,
    circuit_breaker_failures: int = 3,
    circuit_breaker_cooldown_seconds: int = 30,
) -> Settings:
    data_dir = tmp_path / "data"
    settings = Settings(
        data_dir=data_dir,
        sessions_dir=data_dir / "sessions",
        db_path=data_dir / "app.db",
        auth_secret=secrets.token_urlsafe(32),
        allow_dev_user_header=True,
        gemini_api_key="dummy-platform-key-9999",
        byok_encryption_key=Fernet.generate_key().decode("utf-8"),
        max_pages_per_session=20,
        free_max_pages=5,
        max_soffice_concurrent=max_soffice_concurrent,
        soffice_queue_timeout_seconds=soffice_queue_timeout_seconds,
        soffice_timeout_seconds=soffice_timeout_seconds,
        upload_rate_limit_per_min=upload_rate_limit_per_min,
        walkthrough_rate_limit_per_min=walkthrough_rate_limit_per_min,
        llm_max_retries=llm_max_retries,
        circuit_breaker_failures=circuit_breaker_failures,
        circuit_breaker_cooldown_seconds=circuit_breaker_cooldown_seconds,
        singleflight_wait_seconds=5.0,
    )
    settings.ensure_directories()
    return settings


def _make_pdf_bytes(page_count: int = 1, *, password: str | None = None) -> bytes:
    doc = pymupdf.open()
    for idx in range(1, page_count + 1):
        page = doc.new_page(width=400, height=500)
        page.draw_rect(pymupdf.Rect(40, 40, 360, 220), color=(0, 0, 0), width=3)
        page.insert_text((70, 120), f"Note Page {idx}", fontsize=20)
    if password:
        raw = doc.tobytes(
            encryption=pymupdf.PDF_ENCRYPT_AES_256,
            user_pw=password,
            owner_pw=password,
        )
    else:
        raw = doc.tobytes()
    doc.close()
    return raw


def _usage() -> SimpleNamespace:
    return SimpleNamespace(
        prompt_token_count=150,
        candidates_token_count=40,
        cached_content_token_count=0,
        total_token_count=190,
    )


def _mock_gateway(
    settings: Settings,
    calls: list[str],
    *,
    block_type: str = "problem_statement",
    needs_hires_read: bool = False,
    plan_delay_seconds: float = 0.0,
) -> LLMGateway:
    def fake_factory(_: str) -> object:
        class _FakeModels:
            @staticmethod
            def generate_content(**kwargs: object) -> object:
                schema = kwargs["config"].response_schema
                calls.append(schema.__name__)
                if schema is PageLayoutDraft:
                    return SimpleNamespace(
                        parsed=PageLayoutDraft(
                            blocks=[
                                RawDetectedBlock(
                                    type=block_type,
                                    box=[40, 40, 500, 920],
                                    brief_content="Plain conceptual note paragraph.",
                                    needs_hires_read=needs_hires_read,
                                )
                            ]
                        ),
                        text=None,
                        usage_metadata=_usage(),
                    )
                if schema is TranscriptionDraft:
                    return SimpleNamespace(
                        parsed=TranscriptionDraft(exact_content="verbatim"),
                        text=None,
                        usage_metadata=_usage(),
                    )
                if schema is PlanDraft:
                    if plan_delay_seconds > 0:
                        time.sleep(plan_delay_seconds)
                    return SimpleNamespace(
                        parsed=PlanDraft(
                            topic_summary="Concept overview",
                            beats=[
                                {
                                    "beat_number": 1,
                                    "title": "Read core idea",
                                    "primary_block_ids": ["P1_B1"],
                                    "dependency_block_ids": [],
                                    "pedagogical_goal": "Understand the concept.",
                                    "relation_to_next": "Done.",
                                }
                            ],
                        ),
                        text=None,
                        usage_metadata=_usage(),
                    )
                return SimpleNamespace(
                    parsed=StepDraft(
                        visual_callout="Focus on the top note paragraph.",
                        explanation="This paragraph introduces the main idea clearly.",
                        why_this_matters="Sets up the rest of the lecture.",
                    ),
                    text=None,
                    usage_metadata=_usage(),
                )

        return SimpleNamespace(models=_FakeModels())

    return LLMGateway(settings, client_factory=fake_factory)


def test_invalid_files_and_over_20_page_pdf_rejected(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    quota = QuotaGuard(settings, byok_validator=lambda _: True)
    app = create_app(
        custom_settings=settings,
        gateway=_mock_gateway(settings, []),
        quota_guard=quota,
    )

    with TestClient(app) as client:
        # Unsupported extension
        r_ext = client.post(
            "/api/sessions",
            files=[("files", ("notes.txt", b"hello", "text/plain"))],
        )
        assert r_ext.status_code == 400

        # Empty file
        r_empty = client.post(
            "/api/sessions",
            files=[("files", ("empty.png", b"", "image/png"))],
        )
        assert r_empty.status_code == 400

        # Corrupted PNG & PDF
        r_bad_png = client.post(
            "/api/sessions",
            files=[("files", ("corrupt.png", b"not-a-png", "image/png"))],
        )
        assert r_bad_png.status_code == 400

        r_bad_pdf = client.post(
            "/api/sessions",
            files=[("files", ("corrupt.pdf", b"%PDF-broken", "application/pdf"))],
        )
        assert r_bad_pdf.status_code == 400

        # Password-protected PDF
        locked_pdf = _make_pdf_bytes(1, password="secret")
        r_locked = client.post(
            "/api/sessions",
            files=[("files", ("locked.pdf", locked_pdf, "application/pdf"))],
        )
        assert r_locked.status_code == 400
        assert "password" in r_locked.json()["detail"].lower()

        # >20-page PDF (using BYOK so free tier's 5-page limit doesn't mask the 20-page cap)
        big_pdf = _make_pdf_bytes(21)
        r_over = client.post(
            "/api/sessions",
            files=[("files", ("deck21.pdf", big_pdf, "application/pdf"))],
            headers={"X-User-Gemini-Key": secrets.token_urlsafe(18)},
        )
        assert r_over.status_code == 400
        detail = r_over.json()["detail"]
        assert "21 pages" in detail
        assert "20 pages" in detail

    assert list(settings.sessions_dir.iterdir()) == []


def test_libreoffice_bulkhead_limits_concurrency_to_two(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, max_soffice_concurrent=2, soffice_queue_timeout_seconds=5.0)
    app = create_app(custom_settings=settings, gateway=_mock_gateway(settings, []))
    pdf_bytes = _make_pdf_bytes(1)

    lock = threading.Lock()
    active = 0
    peak = 0

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            time.sleep(0.08)
            outdir = Path(cmd[cmd.index("--outdir") + 1])
            (outdir / "input.pdf").write_bytes(pdf_bytes)
            return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")
        finally:
            with lock:
                active -= 1

    async def _run_burst() -> list[httpx.Response]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            return await asyncio.gather(
                *[
                    ac.post(
                        "/api/sessions",
                        files=[
                            (
                                "files",
                                (
                                    f"deck_{i}.pptx",
                                    f"deck-{i}".encode(),
                                    "application/vnd.ms-powerpoint",
                                ),
                            )
                        ],
                    )
                    for i in range(4)
                ]
            )

    with (
        patch("app.services.normalizer.find_soffice_executable", return_value="soffice"),
        patch("app.services.normalizer.subprocess.run", side_effect=fake_run),
    ):
        responses = asyncio.run(_run_burst())

    assert all(r.status_code == 201 for r in responses)
    assert peak == 2


def test_libreoffice_queue_timeout_and_conversion_fallbacks(tmp_path: Path) -> None:
    settings = _make_settings(
        tmp_path,
        max_soffice_concurrent=2,
        soffice_queue_timeout_seconds=0.05,
        soffice_timeout_seconds=2,
    )
    app = create_app(custom_settings=settings, gateway=_mock_gateway(settings, []))

    with TestClient(app) as client:
        # 1. Missing LibreOffice -> 503 slide_conversion_unavailable with PDF export hint
        with patch("app.services.normalizer.find_soffice_executable", return_value=None):
            r_missing = client.post(
                "/api/sessions",
                files=[("files", ("slides.pptx", b"pptx-1", "application/octet-stream"))],
            )
        assert r_missing.status_code == 503
        d_missing = r_missing.json()["detail"]
        assert d_missing["error"] == "slide_conversion_unavailable"
        assert "PDF" in d_missing["message"]

        # 2. Subprocess timeout -> 504 slide_conversion_timeout with PDF export hint
        with (
            patch("app.services.normalizer.find_soffice_executable", return_value="soffice"),
            patch(
                "app.services.normalizer.subprocess.run",
                side_effect=subprocess.TimeoutExpired(cmd="soffice", timeout=2),
            ),
        ):
            r_timeout = client.post(
                "/api/sessions",
                files=[("files", ("slides.pptx", b"pptx-2", "application/octet-stream"))],
            )
        assert r_timeout.status_code == 504
        d_timeout = r_timeout.json()["detail"]
        assert d_timeout["error"] == "slide_conversion_timeout"
        assert "PDF" in d_timeout["message"]

        # 3. Non-zero exit -> 422 slide_conversion_failed with PDF export hint
        with (
            patch("app.services.normalizer.find_soffice_executable", return_value="soffice"),
            patch(
                "app.services.normalizer.subprocess.run",
                side_effect=subprocess.CalledProcessError(1, "soffice", stderr="bad file"),
            ),
        ):
            r_fail = client.post(
                "/api/sessions",
                files=[("files", ("slides.pptx", b"pptx-3", "application/octet-stream"))],
            )
        assert r_fail.status_code == 422
        d_fail = r_fail.json()["detail"]
        assert d_fail["error"] == "slide_conversion_failed"
        assert "PDF" in d_fail["message"]

    # 4. Saturated bulkhead queue wait timeout -> 504 slide_conversion_timeout
    async def _run_queue_timeout() -> httpx.Response:
        sem = app.state.soffice_semaphore
        await sem.acquire()
        await sem.acquire()
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
                return await ac.post(
                    "/api/sessions",
                    files=[("files", ("queued.pptx", b"pptx-4", "application/octet-stream"))],
                )
        finally:
            sem.release()
            sem.release()

    r_queue = asyncio.run(_run_queue_timeout())
    assert r_queue.status_code == 504
    assert r_queue.json()["detail"]["error"] == "slide_conversion_timeout"
    assert "PDF" in r_queue.json()["detail"]["message"]


def test_gemini_429_503_exponential_backoff_jitter_and_circuit_breaker(tmp_path: Path) -> None:
    settings = _make_settings(
        tmp_path,
        llm_max_retries=2,
        circuit_breaker_failures=3,
        circuit_breaker_cooldown_seconds=30,
    )
    sleeps: list[float] = []
    attempts = 0
    outcomes: list[object] = [
        _FakeApiError(429, "429 resource exhausted"),
        _FakeApiError(503, "503 service unavailable"),
        SimpleNamespace(text="recovered", parsed=None, usage_metadata=_usage()),
    ]

    def fake_factory(_: str) -> object:
        class _FakeModels:
            @staticmethod
            def generate_content(**kwargs: object) -> object:
                nonlocal attempts
                idx = attempts
                attempts += 1
                item = outcomes[idx] if idx < len(outcomes) else _FakeApiError(503, "503 down")
                if isinstance(item, Exception):
                    raise item
                return item

        return SimpleNamespace(models=_FakeModels())

    gw = LLMGateway(settings, client_factory=fake_factory, sleep_fn=sleeps.append)
    text, _, _ = gw.generate(user_id="u1", stage="stage4_synth", contents="hi")
    assert text == "recovered"
    assert len(sleeps) == 2
    assert 0.5 <= sleeps[0] <= 0.625
    assert 1.0 <= sleeps[1] <= 1.25

    # Now sustain 503s to trip the circuit breaker (3 consecutive transient failures).
    outcomes.extend([_FakeApiError(503, "503 down")] * 3)
    try:
        gw.generate(user_id="u1", stage="stage4_synth", contents="hi")
        raise AssertionError("Expected UpstreamUnavailableError")
    except UpstreamUnavailableError:
        pass

    attempts_when_open = attempts
    try:
        gw.generate(user_id="u1", stage="stage4_synth", contents="hi")
        raise AssertionError("Expected fail-fast circuit breaker error")
    except UpstreamUnavailableError as exc:
        assert "circuit breaker open" in str(exc).lower()
    assert attempts == attempts_when_open


def test_singleflight_coalesces_concurrent_walkthrough_requests(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    calls: list[str] = []
    app = create_app(
        custom_settings=settings,
        gateway=_mock_gateway(settings, calls, plan_delay_seconds=0.12),
    )
    pdf_bytes = _make_pdf_bytes(1)

    with TestClient(app) as client:
        sess = client.post(
            "/api/sessions",
            files=[("files", ("notes.pdf", pdf_bytes, "application/pdf"))],
        ).json()
        sid = sess["session_id"]

    async def _run_concurrent() -> tuple[httpx.Response, httpx.Response]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            r1, r2 = await asyncio.gather(
                ac.post(f"/api/sessions/{sid}/walkthrough?tone=friend&language=english"),
                ac.post(f"/api/sessions/{sid}/walkthrough?tone=friend&language=english"),
            )
            return r1, r2

    r1, r2 = asyncio.run(_run_concurrent())
    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r1.json() == r2.json()
    assert calls.count("PlanDraft") == 1
    assert calls.count("StepDraft") == 1


def test_stage2_5_skipped_when_needs_hires_read_false(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    calls: list[str] = []
    app = create_app(
        custom_settings=settings,
        gateway=_mock_gateway(
            settings,
            calls,
            block_type="problem_statement",
            needs_hires_read=False,
        ),
    )
    pdf_bytes = _make_pdf_bytes(1)

    with TestClient(app) as client:
        resp = client.post(
            "/api/sessions",
            files=[("files", ("plain_notes.pdf", pdf_bytes, "application/pdf"))],
        )
        assert resp.status_code == 201
        sid = resp.json()["session_id"]
        trace = client.get(f"/api/sessions/{sid}/trace").json()

    assert "TranscriptionDraft" not in calls
    by_stage = {e["stage"]: e for e in trace["events"]}
    assert by_stage["stage2_5_transcribe"]["status"] == "skipped"
    assert by_stage["stage2_5_transcribe"]["details"]["transcribed_blocks"] == 0
