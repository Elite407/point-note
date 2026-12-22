import secrets
import time
from pathlib import Path
from types import SimpleNamespace

import pymupdf
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import get_connection
from app.main import create_app
from app.services.gateway import LLMGateway
from app.services.planner import PlanDraft
from app.services.segmenter import PageLayoutDraft, RawDetectedBlock
from app.services.synthesizer import AskDraft, StepDraft
from app.services.transcriber import TranscriptionDraft


def _make_settings(
    tmp_path: Path,
    *,
    free_daily_credits: int = 15,
    upload_rate_limit_per_min: int = 10,
    ask_rate_limit_per_min: int = 20,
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
        free_daily_credits=free_daily_credits,
        free_weekly_credits=60,
        free_session_credits=18,
        upload_rate_limit_per_min=upload_rate_limit_per_min,
        ask_rate_limit_per_min=ask_rate_limit_per_min,
    )
    settings.ensure_directories()
    return settings


def _make_pdf_bytes() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=500, height=600)
    page.draw_rect(pymupdf.Rect(50, 50, 450, 260), color=(0, 0, 0), width=4)
    page.insert_text((80, 140), "RHS = -4", fontsize=22)
    raw = doc.tobytes()
    doc.close()
    return raw


def _usage() -> SimpleNamespace:
    return SimpleNamespace(
        prompt_token_count=200,
        candidates_token_count=50,
        cached_content_token_count=0,
        total_token_count=250,
    )


def _mock_gateway(settings: Settings, call_log: list[str]) -> LLMGateway:
    def fake_factory(_: str) -> object:
        class _FakeModels:
            @staticmethod
            def generate_content(**kwargs: object) -> object:
                schema = kwargs["config"].response_schema
                call_log.append(schema.__name__)
                if schema is PageLayoutDraft:
                    return SimpleNamespace(
                        parsed=PageLayoutDraft(
                            blocks=[
                                RawDetectedBlock(
                                    type="table",
                                    box=[40, 60, 480, 940],
                                    brief_content="Table with RHS -4",
                                    needs_hires_read=True,
                                )
                            ]
                        ),
                        text=None,
                        usage_metadata=_usage(),
                    )
                if schema is TranscriptionDraft:
                    return SimpleNamespace(
                        parsed=TranscriptionDraft(exact_content="| RHS | -4 |"),
                        text=None,
                        usage_metadata=_usage(),
                    )
                if schema is PlanDraft:
                    return SimpleNamespace(
                        parsed=PlanDraft(
                            topic_summary="Pivot setup",
                            beats=[
                                {
                                    "beat_number": 1,
                                    "title": "Spot negative RHS",
                                    "primary_block_ids": ["P1_B1"],
                                    "dependency_block_ids": [],
                                    "pedagogical_goal": "Locate -4.",
                                    "relation_to_next": "Done.",
                                }
                            ],
                        ),
                        text=None,
                        usage_metadata=_usage(),
                    )
                if schema is StepDraft:
                    return SimpleNamespace(
                        parsed=StepDraft(
                            visual_callout="Look at -4 in the top table.",
                            explanation="RHS -4 flags this row for pivoting.",
                            why_this_matters="Fixes infeasibility.",
                        ),
                        text=None,
                        usage_metadata=_usage(),
                    )
                return SimpleNamespace(
                    parsed=AskDraft(
                        answer="RHS -4 marks the leaving row.",
                        spatial_cue="Page 1 (top)",
                        reference_block_ids=["P1_B1"],
                    ),
                    text=None,
                    usage_metadata=_usage(),
                )

        return SimpleNamespace(models=_FakeModels())

    return LLMGateway(settings, client_factory=fake_factory)


def _ledger_count_and_credits(db_path: Path) -> tuple[int, int]:
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS cnt, COALESCE(SUM(credits_charged), 0) AS creds FROM usage_ledger"
        ).fetchone()
        return int(row["cnt"]), int(row["creds"])


def test_day20_l1_l2_dedup_quantized_ask_and_l3_ledger(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    calls: list[str] = []
    app = create_app(custom_settings=settings, gateway=_mock_gateway(settings, calls))
    pdf_bytes = _make_pdf_bytes()

    with TestClient(app) as client:
        # First PDF upload executes Stages 1 -> 2 -> 2.5 and records L3 usage_ledger rows.
        r1 = client.post(
            "/api/sessions",
            files=[("files", ("notes.pdf", pdf_bytes, "application/pdf"))],
            data={"title": "Day 20 PDF"},
        )
        assert r1.status_code == 201
        sess = r1.json()
        sid = sess["session_id"]
        calls_after_upload = len(calls)
        rows_after_upload, creds_after_upload = _ledger_count_and_credits(settings.db_path)
        assert rows_after_upload >= 1
        assert creds_after_upload >= 1

        # L1: static PNG carries private immutable Cache-Control + ETag + 304 round-trip.
        disp_url = sess["pages"][0]["display_url"]
        img_resp = client.get(disp_url)
        assert img_resp.status_code == 200
        assert "immutable" in img_resp.headers["cache-control"]
        etag = img_resp.headers["etag"]
        img_304 = client.get(disp_url, headers={"If-None-Match": etag})
        assert img_304.status_code == 304

        # L2 session cache-aside: repeated GET serves exact session for 0 credits.
        g_resp = client.get(f"/api/sessions/{sid}")
        assert g_resp.status_code == 200
        assert g_resp.json() == sess
        assert len(calls) == calls_after_upload
        assert _ledger_count_and_credits(settings.db_path) == (
            rows_after_upload,
            creds_after_upload,
        )

        # L2 SHA-256 dedup: identical PDF under a new filename skips Stages 2/2.5 for 0 credits
        # while keeping an isolated session ID and fresh image URLs.
        t0 = time.perf_counter()
        r_dup = client.post(
            "/api/sessions",
            files=[("files", ("renamed_copy.pdf", pdf_bytes, "application/pdf"))],
            data={"title": "Duplicate"},
        )
        dup_ms = (time.perf_counter() - t0) * 1000.0
        assert r_dup.status_code == 201
        dup_sess = r_dup.json()
        dup_id = dup_sess["session_id"]
        assert dup_id != sid
        assert dup_sess["pages"][0]["blocks"] == sess["pages"][0]["blocks"]
        assert dup_sess["pages"][0]["ink_coverage"] == sess["pages"][0]["ink_coverage"]
        assert len(calls) == calls_after_upload
        assert _ledger_count_and_credits(settings.db_path) == (
            rows_after_upload,
            creds_after_upload,
        )
        dup_trace = client.get(f"/api/sessions/{dup_id}/trace").json()
        by_stage = {e["stage"]: e for e in dup_trace["events"]}
        assert by_stage["stage2_segment"]["cache_hit"] is True
        assert by_stage["stage2_5_transcribe"]["cache_hit"] is True
        assert by_stage["stage2_5_transcribe"]["status"] == "skipped"
        assert dup_ms < 500.0

        # L2 Walkthrough cache: repeat call returns cached variant for 0 credits.
        w1 = client.post(f"/api/sessions/{sid}/walkthrough?tone=friend&language=english")
        assert w1.status_code == 200
        calls_after_wk = len(calls)
        ledger_after_wk = _ledger_count_and_credits(settings.db_path)

        t_wk = time.perf_counter()
        w2 = client.post(f"/api/sessions/{sid}/walkthrough?tone=friend&language=english")
        wk_hit_ms = (time.perf_counter() - t_wk) * 1000.0
        assert w2.status_code == 200
        assert w2.json() == w1.json()
        assert len(calls) == calls_after_wk
        assert _ledger_count_and_credits(settings.db_path) == ledger_after_wk
        assert wk_hit_ms < 250.0

        # L2 Quantized Circle & Ask box cache: nudged box hits same bucket for 0 credits.
        a1 = client.post(
            f"/api/sessions/{sid}/ask",
            json={
                "page_number": 1,
                "selected_box": [101, 102, 298, 297],
                "question": "Why -4?",
            },
        )
        assert a1.status_code == 200
        calls_after_ask = len(calls)
        ledger_after_ask = _ledger_count_and_credits(settings.db_path)

        t_ask = time.perf_counter()
        a2 = client.post(
            f"/api/sessions/{sid}/ask",
            json={
                "page_number": 1,
                "selected_box": [103, 104, 296, 295],
                "question": "Why   -4?",
            },
        )
        ask_hit_ms = (time.perf_counter() - t_ask) * 1000.0
        assert a2.status_code == 200
        assert a2.json() == a1.json()
        assert len(calls) == calls_after_ask
        assert _ledger_count_and_credits(settings.db_path) == ledger_after_ask
        assert ask_hit_ms < 250.0

    # L3 SQLite durability: fresh app instance over same DB preserves charged credits.
    restarted_app = create_app(custom_settings=settings, gateway=_mock_gateway(settings, []))
    with TestClient(restarted_app) as restarted_client:
        quota = restarted_client.get(f"/api/quota?session_id={sid}")
        assert quota.status_code == 200
        q_data = quota.json()
        assert q_data["daily"]["used"] == ledger_after_ask[1]
        assert q_data["weekly"]["used"] == ledger_after_ask[1]
        assert q_data["session"]["used"] == ledger_after_ask[1]
        assert q_data["daily"]["used"] >= 1


def test_day20_graceful_402_quota_and_429_retry_after_contracts(tmp_path: Path) -> None:
    # 1. Exhaust daily managed quota cleanly -> 402 with structured window + quota details.
    quota_settings = _make_settings(tmp_path / "q", free_daily_credits=1)
    quota_app = create_app(
        custom_settings=quota_settings,
        gateway=_mock_gateway(quota_settings, []),
    )
    pdf_bytes = _make_pdf_bytes()
    with TestClient(quota_app) as client:
        r_over = client.post(
            "/api/sessions",
            files=[("files", ("notes.pdf", pdf_bytes, "application/pdf"))],
        )
        assert r_over.status_code == 402
        detail = r_over.json()["detail"]
        assert detail["error"] == "quota_exceeded"
        assert detail["window"] == "daily"
        assert "quota" in detail

    # 2. Exceed sliding-window rate limit -> 429 with matching Retry-After header & body.
    rl_settings = _make_settings(tmp_path / "rl", upload_rate_limit_per_min=1)
    rl_app = create_app(
        custom_settings=rl_settings,
        gateway=_mock_gateway(rl_settings, []),
    )
    with TestClient(rl_app) as client:
        first = client.post(
            "/api/sessions",
            files=[("files", ("first.pdf", pdf_bytes, "application/pdf"))],
        )
        assert first.status_code == 201
        second = client.post(
            "/api/sessions",
            files=[("files", ("second.pdf", pdf_bytes, "application/pdf"))],
        )
        assert second.status_code == 429
        detail = second.json()["detail"]
        assert detail["error"] == "rate_limit_exceeded"
        assert int(second.headers["retry-after"]) == detail["retry_after"]
        assert detail["retry_after"] >= 1
