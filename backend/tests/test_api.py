import io
from pathlib import Path
from types import SimpleNamespace

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.config import Settings
from app.main import create_app
from app.models.schemas import TeachingBeat
from app.services.gateway import LLMGateway
from app.services.planner import PlanDraft
from app.services.segmenter import PageLayoutDraft, RawDetectedBlock
from app.services.synthesizer import AskDraft, StepDraft
from app.services.transcriber import TranscriptionDraft


def _make_settings(tmp_path: Path, **overrides: object) -> Settings:
    defaults: dict[str, object] = {
        "gemini_api_key": "dummy-platform-key-9999",
        "byok_encryption_key": Fernet.generate_key().decode("utf-8"),
        "data_dir": tmp_path / "data",
        "sessions_dir": tmp_path / "data" / "sessions",
        "db_path": tmp_path / "data" / "app.db",
        "free_daily_credits": 15,
        "free_weekly_credits": 60,
        "free_session_credits": 18,
        "upload_rate_limit_per_min": 5,
        "ask_rate_limit_per_min": 3,
    }
    defaults.update(overrides)
    return Settings(**defaults)  # type: ignore[arg-type]


def _make_note_png() -> bytes:
    img = Image.new("RGB", (900, 900), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([90, 90, 720, 250], outline=(15, 23, 42), width=10)
    draw.rectangle([90, 620, 810, 860], outline=(15, 23, 42), width=10)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _build_mock_gateway(settings: Settings, call_log: list[tuple[str, str]]) -> LLMGateway:
    def fake_factory(api_key: str) -> object:
        class _FakeModels:
            @staticmethod
            def generate_content(**kwargs: object) -> object:
                schema = kwargs["config"].response_schema

                if schema is PageLayoutDraft:
                    call_log.append(("segment", api_key))
                    parsed: object = PageLayoutDraft(
                        blocks=[
                            RawDetectedBlock(
                                type="problem_statement",
                                box=[80, 80, 300, 820],
                                brief_content="Minimize z = x1 + 4x2",
                                needs_hires_read=False,
                            ),
                            RawDetectedBlock(
                                type="table",
                                box=[670, 80, 975, 920],
                                brief_content="Initial Dual Simplex tableau",
                                needs_hires_read=True,
                            ),
                        ]
                    )
                elif schema is TranscriptionDraft:
                    call_log.append(("transcribe", api_key))
                    parsed = TranscriptionDraft(exact_content="| y_0 |\n| -3 |\n| -2 |")
                elif schema is PlanDraft:
                    call_log.append(("plan", api_key))
                    parsed = PlanDraft(
                        topic_summary="Dual Simplex Initialization",
                        beats=[
                            TeachingBeat(
                                beat_number=1,
                                title="Read objective and constraints",
                                primary_block_ids=["P1_B1"],
                                dependency_block_ids=[],
                                pedagogical_goal="Identify objective",
                                relation_to_next="Leads to initial tableau",
                            ),
                            TeachingBeat(
                                beat_number=2,
                                title="Pick leaving variable from y_0",
                                primary_block_ids=["P1_B2"],
                                dependency_block_ids=["P1_B1"],
                                pedagogical_goal="Select -3 row",
                                relation_to_next="Perform ratio test",
                            ),
                        ],
                    )
                elif schema is StepDraft:
                    call_log.append(("synth", api_key))
                    parsed = StepDraft(
                        visual_callout="Check the bottom table y_0 column",
                        explanation="Pick -3 from y_0 because it is the most negative row.",
                        why_this_matters="Sets our pivot row next.",
                    )
                elif schema is AskDraft:
                    call_log.append(("ask", api_key))
                    parsed = AskDraft(
                        answer="-3 is the most negative entry in y_0.",
                        spatial_cue="Page 1 (bottom-center)",
                        reference_block_ids=["P1_B2", "P1_FAKE"],
                    )
                else:
                    call_log.append(("validate", api_key))
                    if api_key == "bad-user-key":
                        raise RuntimeError("401 Unauthorized")
                    parsed = None

                return SimpleNamespace(
                    parsed=parsed,
                    text="OK",
                    usage_metadata=SimpleNamespace(
                        prompt_token_count=400,
                        candidates_token_count=100,
                        cached_content_token_count=0,
                        total_token_count=500,
                    ),
                )

        return SimpleNamespace(models=_FakeModels())

    return LLMGateway(settings, client_factory=fake_factory)


def test_end_to_end_session_walkthrough_ask_cache_and_static_l1(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    call_log: list[tuple[str, str]] = []
    gateway = _build_mock_gateway(settings, call_log)
    app = create_app(settings, gateway=gateway)

    with TestClient(app) as client:
        png_bytes = _make_note_png()

        # 1. Upload notes (Stages 1 -> 2 -> 2.5)
        res = client.post(
            "/api/sessions",
            files={"files": ("dual_simplex.png", png_bytes, "image/png")},
            data={"title": "Dual Simplex Page 1"},
            headers={"X-User-Id": "student-a"},
        )
        assert res.status_code == 201
        session_payload = res.json()
        session_id = session_payload["session_id"]
        assert len(session_payload["pages"]) == 1
        assert len(session_payload["pages"][0]["blocks"]) == 2
        assert (
            session_payload["pages"][0]["blocks"][1]["exact_content"]
            == "| y_0 |\n| -3 |\n| -2 |"
        )
        assert len(call_log) == 2  # 1 segment + 1 transcribe

        # 2. L1 static HTTP cache + ETag + path-safety check
        img_url = session_payload["pages"][0]["display_url"]
        img_resp = client.get(img_url)
        assert img_resp.status_code == 200
        assert "immutable" in img_resp.headers["cache-control"]
        etag = img_resp.headers["etag"]
        assert client.get(img_url, headers={"If-None-Match": etag}).status_code == 304
        assert client.get(f"/static/sessions/{session_id}/session.json").status_code == 404

        # 3. SHA-256 duplicate upload skips Stage 2 & 2.5 (0 LLM calls)
        dup_res = client.post(
            "/api/sessions",
            files={"files": ("dual_copy.png", png_bytes, "image/png")},
            headers={"X-User-Id": "student-b"},
        )
        assert dup_res.status_code == 201
        dup_id = dup_res.json()["session_id"]
        assert len(call_log) == 2
        dup_trace = client.get(f"/api/sessions/{dup_id}/trace").json()
        assert dup_trace["events"][1]["cache_hit"] is True

        # 4. Generate walkthrough (Stages 3 + 4) + 0-credit cache replay
        wk = client.post(
            f"/api/sessions/{session_id}/walkthrough?tone=friend&language=english",
            headers={"X-User-Id": "student-a"},
        )
        assert wk.status_code == 200
        steps = wk.json()["steps"]
        assert len(steps) == 2
        calls_after_wk = len(call_log)

        wk_cached = client.post(
            f"/api/sessions/{session_id}/walkthrough?tone=friend&language=english",
            headers={"X-User-Id": "student-a"},
        )
        assert wk_cached.status_code == 200
        assert len(call_log) == calls_after_wk

        # 5. Free user blocked from Prof tone without BYOK
        prof_denied = client.post(
            f"/api/sessions/{session_id}/walkthrough?tone=prof&language=english",
            headers={"X-User-Id": "student-a"},
        )
        assert prof_denied.status_code == 403

        # 6. Circle & Ask + quantized cache + rate limit (3/min)
        ask_payload = {
            "page_number": 1,
            "selected_box": [680, 90, 950, 900],
            "question": "Why pick -3?",
        }
        ask_res = client.post(
            f"/api/sessions/{session_id}/ask",
            json=ask_payload,
            headers={"X-User-Id": "student-a"},
        )
        assert ask_res.status_code == 200
        ask_data = ask_res.json()
        assert ask_data["reference_block_ids"] == ["P1_B2"]
        calls_before_cache_ask = len(call_log)

        # Quantized duplicate box hits cache (0 LLM calls)
        ask_cached = client.post(
            f"/api/sessions/{session_id}/ask",
            json={**ask_payload, "selected_box": [682, 92, 948, 899]},
            headers={"X-User-Id": "student-a"},
        )
        assert ask_cached.status_code == 200
        assert len(call_log) == calls_before_cache_ask

        # Exceed ask_rate_limit_per_min=3 -> 429 + Retry-After
        assert (
            client.post(
                f"/api/sessions/{session_id}/ask",
                json={**ask_payload, "question": "Q3"},
                headers={"X-User-Id": "student-a"},
            ).status_code
            == 200
        )
        limited = client.post(
            f"/api/sessions/{session_id}/ask",
            json={**ask_payload, "question": "Q4"},
            headers={"X-User-Id": "student-a"},
        )
        assert limited.status_code == 429
        assert "retry-after" in limited.headers

        # 7. Trace, sessions list, and quota check
        assert len(client.get("/api/sessions").json()) == 2
        assert client.get(f"/api/sessions/{session_id}").status_code == 200
        trace = client.get(f"/api/sessions/{session_id}/trace").json()
        assert len(trace["events"]) >= 5
        quota = client.get(
            f"/api/quota?session_id={session_id}",
            headers={"X-User-Id": "student-a"},
        )
        assert quota.status_code == 200
        assert quota.json()["daily"]["used"] > 0


def test_async_upload_sse_byok_validation_and_quota_exhaustion(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, free_daily_credits=1)
    call_log: list[tuple[str, str]] = []
    gateway = _build_mock_gateway(settings, call_log)
    app = create_app(settings, gateway=gateway)

    with TestClient(app) as client:
        png_bytes = _make_note_png()

        # 1. Platform key blocked by tiny daily_credits=1 -> 402
        blocked = client.post(
            "/api/sessions",
            files={"files": ("note.png", png_bytes, "image/png")},
            headers={"X-User-Id": "broke-student"},
        )
        assert blocked.status_code == 402
        assert blocked.json()["detail"]["error"] == "quota_exceeded"

        # 2. Invalid BYOK key rejected cleanly
        bad_byok = client.post(
            "/api/byok/validate",
            json={"api_key": "bad-user-key", "save": True},
            headers={"X-User-Id": "broke-student"},
        )
        assert bad_byok.status_code == 200
        assert bad_byok.json()["valid"] is False
        assert bad_byok.json()["saved"] is False

        # 3. Valid BYOK key validated & saved encrypted (never returned unmasked!)
        raw_user_key = "user-valid-secret-key-4321"
        good_byok = client.post(
            "/api/byok/validate",
            json={"api_key": raw_user_key, "save": True},
            headers={"X-User-Id": "broke-student"},
        )
        assert good_byok.status_code == 200
        payload = good_byok.json()
        assert payload["valid"] is True
        assert payload["saved"] is True
        assert raw_user_key not in str(payload)
        assert payload["key_hint"] == "user...4321"

        # 4. Now upload async_mode=true using saved BYOK -> 202 + SSE events!
        accepted = client.post(
            "/api/sessions?async_mode=true",
            files={"files": ("note.png", png_bytes, "image/png")},
            headers={"X-User-Id": "broke-student"},
        )
        assert accepted.status_code == 202
        job_data = accepted.json()
        events_resp = client.get(f"/api/jobs/{job_data['job_id']}/events")
        assert events_resp.status_code == 200
        assert "event: completed" in events_resp.text

        # Delete saved BYOK key cleanly
        assert client.delete("/api/byok", headers={"X-User-Id": "broke-student"}).status_code == 200
        quota_after = client.get("/api/quota", headers={"X-User-Id": "broke-student"}).json()
        assert quota_after["key_mode"] == "platform"
        assert quota_after["saved_byok_hint"] is None


def test_upload_error_cases(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    app = create_app(settings, gateway=_build_mock_gateway(settings, []))
    with TestClient(app) as client:
        bad_ext = client.post(
            "/api/sessions",
            files={"files": ("bad.docx", b"1234", "application/octet-stream")},
        )
        assert bad_ext.status_code == 400
        assert client.get("/api/sessions/does-not-exist").status_code == 404
        assert client.get("/api/jobs/does-not-exist/events").status_code == 404
