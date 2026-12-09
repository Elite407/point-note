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
        "auth_secret": "test-hmac-secret-key-for-sessions",
        "allow_dev_user_header": True,
        "data_dir": tmp_path / "data",
        "sessions_dir": tmp_path / "data" / "sessions",
        "db_path": tmp_path / "data" / "app.db",
        "free_daily_credits": 15,
        "free_weekly_credits": 60,
        "free_session_credits": 18,
        "upload_rate_limit_per_min": 5,
        "walkthrough_rate_limit_per_min": 10,
        "ask_rate_limit_per_min": 3,
        "validate_rate_limit_per_min": 5,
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
                contents = kwargs["contents"]
                prompt_text = contents[0] if isinstance(contents, list) else str(contents)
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
                    if "Beat 1:" in prompt_text:
                        parsed = StepDraft(
                            visual_callout="Look at top-center for x1 and 4x2",
                            explanation="First identify the objective with x1 and 4x2.",
                            why_this_matters="Next check the initial tableau.",
                        )
                    else:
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
        assert client.get("/health").status_code == 200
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
        assert session_payload["pages"][0]["hires_path"] == "page_001_hires.png"
        assert len(session_payload["pages"][0]["blocks"]) == 2
        assert (
            session_payload["pages"][0]["blocks"][1]["exact_content"]
            == "| y_0 |\n| -3 |\n| -2 |"
        )
        assert len(call_log) == 2

        # 2. L1 static HTTP cache (private) + ETag + path-safety + cross-user IDOR blocking
        img_url = session_payload["pages"][0]["display_url"]
        img_resp = client.get(img_url, headers={"X-User-Id": "student-a"})
        assert img_resp.status_code == 200
        assert "private" in img_resp.headers["cache-control"]
        assert "immutable" in img_resp.headers["cache-control"]
        etag = img_resp.headers["etag"]
        assert (
            client.get(
                img_url,
                headers={"X-User-Id": "student-a", "If-None-Match": etag},
            ).status_code
            == 304
        )
        assert (
            client.get(
                f"/static/sessions/{session_id}/page_001_hires.png",
                headers={"X-User-Id": "student-a"},
            ).status_code
            == 404
        )
        assert (
            client.get(
                f"/static/sessions/{session_id}/session.json",
                headers={"X-User-Id": "student-a"},
            ).status_code
            == 404
        )
        # Cross-user IDOR denied on image, session, and trace
        assert client.get(img_url, headers={"X-User-Id": "student-b"}).status_code == 403
        assert (
            client.get(
                f"/api/sessions/{session_id}",
                headers={"X-User-Id": "student-b"},
            ).status_code
            == 403
        )
        assert (
            client.get(
                f"/api/sessions/{session_id}/trace",
                headers={"X-User-Id": "student-b"},
            ).status_code
            == 403
        )

        # 3. SHA-256 duplicate upload clones blocks/exact_content and spends 0 credits
        dup_res = client.post(
            "/api/sessions",
            files={"files": ("dual_copy.png", png_bytes, "image/png")},
            headers={"X-User-Id": "student-b"},
        )
        assert dup_res.status_code == 201
        dup_data = dup_res.json()
        dup_id = dup_data["session_id"]
        assert len(call_log) == 2
        assert len(dup_data["pages"][0]["blocks"]) == 2
        assert dup_data["pages"][0]["blocks"][1]["exact_content"] == "| y_0 |\n| -3 |\n| -2 |"
        dup_trace = client.get(
            f"/api/sessions/{dup_id}/trace", headers={"X-User-Id": "student-b"}
        ).json()
        assert dup_trace["events"][1]["cache_hit"] is True
        b_quota = client.get("/api/quota", headers={"X-User-Id": "student-b"}).json()
        assert b_quota["daily"]["used"] == 0

        # 4. Generate walkthrough (Stages 3 + 4) + 0-credit cache replay
        wk = client.post(
            f"/api/sessions/{session_id}/walkthrough?tone=friend&language=english",
            headers={"X-User-Id": "student-a"},
        )
        assert wk.status_code == 200
        assert len(wk.json()["steps"]) == 2
        calls_after_wk = len(call_log)

        wk_cached = client.post(
            f"/api/sessions/{session_id}/walkthrough?tone=friend&language=english",
            headers={"X-User-Id": "student-a"},
        )
        assert wk_cached.status_code == 200
        assert len(call_log) == calls_after_wk

        # 5. Free user blocked from Prof/Hinglish without valid BYOK; fake BYOK returns 401
        assert (
            client.post(
                f"/api/sessions/{session_id}/walkthrough?tone=prof&language=english",
                headers={"X-User-Id": "student-a"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/sessions/{session_id}/walkthrough?tone=friend&language=hinglish",
                headers={"X-User-Id": "student-a"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/sessions/{session_id}/walkthrough?tone=prof&language=english",
                headers={"X-User-Id": "student-a", "X-User-Gemini-Key": "bad-user-key"},
            ).status_code
            == 401
        )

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
        assert ask_res.json()["reference_block_ids"] == ["P1_B2"]
        calls_before_cache_ask = len(call_log)

        ask_cached = client.post(
            f"/api/sessions/{session_id}/ask",
            json={**ask_payload, "selected_box": [682, 92, 948, 899]},
            headers={"X-User-Id": "student-a"},
        )
        assert ask_cached.status_code == 200
        assert len(call_log) == calls_before_cache_ask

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
        assert "x-ratelimit-remaining" in limited.headers
        assert limited.json()["detail"]["error"] == "rate_limit_exceeded"

        # 7. Owner-scoped sessions list, trace & quota
        a_sessions = client.get("/api/sessions", headers={"X-User-Id": "student-a"}).json()
        assert len(a_sessions) == 1 and a_sessions[0]["session_id"] == session_id
        assert (
            client.get(
                f"/api/sessions/{session_id}", headers={"X-User-Id": "student-a"}
            ).status_code
            == 200
        )
        trace = client.get(
            f"/api/sessions/{session_id}/trace", headers={"X-User-Id": "student-a"}
        ).json()
        assert len(trace["events"]) >= 5
        quota = client.get(
            f"/api/quota?session_id={session_id}", headers={"X-User-Id": "student-a"}
        )
        assert quota.status_code == 200
        assert quota.json()["daily"]["used"] > 0


def test_signed_auth_session_prevents_header_spoofing(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, allow_dev_user_header=False)
    gateway = _build_mock_gateway(settings, [])
    app = create_app(settings, gateway=gateway)

    with TestClient(app) as client:
        # Unauthenticated requests and raw X-User-Id are rejected with 401
        assert client.get("/api/quota", headers={"X-User-Id": "victim"}).status_code == 401
        assert client.get("/api/sessions").status_code == 401

        auth_res = client.post("/api/auth/session")
        assert auth_res.status_code == 200
        auth_data = auth_res.json()
        assert auth_data["authenticated"] is True
        assert auth_data["user_id"].startswith("u_")

        # Cookie allows authenticated quota & session calls
        quota_res = client.get("/api/quota")
        assert quota_res.status_code == 200
        assert quota_res.json()["user_id"] == auth_data["user_id"]


def test_async_upload_sse_byok_validation_and_quota_exhaustion(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, free_daily_credits=0)
    call_log: list[tuple[str, str]] = []
    gateway = _build_mock_gateway(settings, call_log)
    app = create_app(settings, gateway=gateway)

    with TestClient(app) as client:
        png_bytes = _make_note_png()

        # 1. Platform key blocked BEFORE Stage 1 when daily_credits=0 -> 402
        blocked = client.post(
            "/api/sessions",
            files={"files": ("note.png", png_bytes, "image/png")},
            headers={"X-User-Id": "broke-student"},
        )
        assert blocked.status_code == 402
        assert blocked.json()["detail"]["error"] == "quota_exceeded"
        assert client.get("/api/sessions", headers={"X-User-Id": "broke-student"}).json() == []

        # 2. Invalid BYOK key rejected cleanly
        bad_byok = client.post(
            "/api/byok/validate",
            json={"api_key": "bad-user-key", "save": True},
            headers={"X-User-Id": "broke-student"},
        )
        assert bad_byok.status_code == 200
        assert bad_byok.json()["valid"] is False
        assert bad_byok.json()["saved"] is False

        # 3. Valid BYOK save=False works, then save=True encrypts without leaking raw key
        raw_user_key = "user-valid-secret-key-4321"
        probe_only = client.post(
            "/api/byok/validate",
            json={"api_key": raw_user_key, "save": False},
            headers={"X-User-Id": "broke-student"},
        )
        assert probe_only.status_code == 200 and probe_only.json()["saved"] is False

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

        # Active BYOK quota check shows unlimited credits and Pro tones
        quota_byok = client.get("/api/quota", headers={"X-User-Id": "broke-student"}).json()
        assert quota_byok["key_mode"] == "byok"
        assert quota_byok["daily"]["limit"] is None
        assert "prof" in quota_byok["allowed_tones"]

        # 4. Async upload SSE emits stage progress and completed event
        accepted = client.post(
            "/api/sessions?async_mode=true",
            files={"files": ("note.png", png_bytes, "image/png")},
            headers={"X-User-Id": "broke-student"},
        )
        assert accepted.status_code == 202
        job_data = accepted.json()
        events_resp = client.get(
            f"/api/jobs/{job_data['job_id']}/events",
            headers={"X-User-Id": "broke-student"},
        )
        assert events_resp.status_code == 200
        assert "event: stage1_started" in events_resp.text
        assert "event: completed" in events_resp.text

        # Delete saved BYOK key cleanly
        assert (
            client.delete("/api/byok", headers={"X-User-Id": "broke-student"}).status_code == 200
        )
        quota_after = client.get("/api/quota", headers={"X-User-Id": "broke-student"}).json()
        assert quota_after["key_mode"] == "platform"
        assert quota_after["saved_byok_hint"] is None


def test_upload_validation_size_limits_and_error_contracts(tmp_path: Path) -> None:
    settings = _make_settings(
        tmp_path,
        max_file_bytes=512,
        upload_rate_limit_per_min=3,
    )
    app = create_app(settings, gateway=_build_mock_gateway(settings, []))
    with TestClient(app) as client:
        assert (
            client.post(
                "/api/sessions",
                files={"files": ("bad.docx", b"1234", "application/octet-stream")},
                headers={"X-User-Id": "u-err"},
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/api/sessions",
                files={"files": ("empty.png", b"", "image/png")},
                headers={"X-User-Id": "u-err"},
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/api/sessions",
                files={"files": ("big.png", b"x" * 1024, "image/png")},
                headers={"X-User-Id": "u-err"},
            ).status_code
            == 413
        )
        # Upload rate limit = 2/min -> 4th upload attempt returns 429
        too_fast = client.post(
            "/api/sessions",
            files={"files": ("empty2.png", b"", "image/png")},
            headers={"X-User-Id": "u-err"},
        )
        assert too_fast.status_code == 429
        assert "retry-after" in too_fast.headers

        assert (
            client.get("/api/sessions/does-not-exist", headers={"X-User-Id": "u-err"}).status_code
            == 404
        )
        assert (
            client.get(
                "/api/sessions/C:evil/trace", headers={"X-User-Id": "u-err"}
            ).status_code
            == 400
        )
        assert (
            client.get(
                "/api/jobs/does-not-exist/events", headers={"X-User-Id": "u-err"}
            ).status_code
            == 404
        )
