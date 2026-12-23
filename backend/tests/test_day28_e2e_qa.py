"""Day 28 E2E QA smoke test across 3 unseen files (noisy JPG, 2-page PDF, mocked PPTX)."""

import io
import secrets
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pymupdf
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.config import Settings
from app.db import get_connection
from app.main import create_app
from app.services.gateway import LLMGateway, decrypt_byok_key, mask_api_key
from app.services.planner import PlanDraft
from app.services.segmenter import PageLayoutDraft, RawDetectedBlock
from app.services.synthesizer import AskDraft, StepDraft
from app.services.transcriber import TranscriptionDraft


def _make_settings(tmp_path: Path) -> Settings:
    data_dir = tmp_path / "data"
    settings = Settings(
        data_dir=data_dir,
        sessions_dir=data_dir / "sessions",
        db_path=data_dir / "app.db",
        auth_secret=secrets.token_urlsafe(32),
        allow_dev_user_header=True,
        gemini_api_key="dummy-platform-key-9999",
        byok_encryption_key=Fernet.generate_key().decode("utf-8"),
        free_daily_credits=30,
        free_weekly_credits=120,
        free_session_credits=30,
        upload_rate_limit_per_min=10,
        walkthrough_rate_limit_per_min=10,
        ask_rate_limit_per_min=10,
        validate_rate_limit_per_min=10,
    )
    settings.ensure_directories()
    return settings


def _usage(prompt: int = 180, candidates: int = 60) -> SimpleNamespace:
    return SimpleNamespace(
        prompt_token_count=prompt,
        candidates_token_count=candidates,
        cached_content_token_count=0,
        total_token_count=prompt + candidates,
    )


def _make_noisy_photo_jpg() -> bytes:
    """Create an unseen synthetic notebook photo (.jpg) with mild Gaussian noise."""
    width, height = 1000, 1200
    img = Image.new("RGB", (width, height), (248, 248, 244))
    draw = ImageDraw.Draw(img)

    # Top problem box -> normalized ~ [67, 80, 267, 920]
    draw.rectangle([80, 80, 920, 320], outline=(20, 24, 38), width=8)
    draw.line([130, 150, 760, 150], fill=(20, 24, 38), width=8)
    draw.line([130, 230, 620, 230], fill=(20, 24, 38), width=8)

    # Middle derivation box -> normalized ~ [400, 80, 767, 920]
    draw.rectangle([80, 480, 920, 920], outline=(20, 24, 38), width=8)
    for y in (560, 660, 760, 840):
        draw.line([130, y, 820, y], fill=(20, 24, 38), width=7)

    # Apply mild deterministic camera sensor noise without destroying sharpness.
    arr = np.array(img, dtype=np.float32)
    rng = np.random.default_rng(2801)
    noisy = np.clip(arr + rng.normal(0.0, 3.0, size=arr.shape), 0, 255).astype(np.uint8)
    out = Image.fromarray(noisy, mode="RGB")
    buf = io.BytesIO()
    out.save(buf, format="JPEG", quality=92)
    img.close()
    out.close()
    return buf.getvalue()


def _make_two_page_pdf() -> bytes:
    """Create an unseen 2-page PDF where Page 2 references Page 1's characteristic equation."""
    doc = pymupdf.open()

    p1 = doc.new_page(width=500, height=650)
    p1.draw_rect(pymupdf.Rect(40, 40, 460, 180), color=(0, 0, 0), width=4)
    p1.insert_text((60, 115), "Eigenvalues of A = [[4, 1], [2, 3]]", fontsize=18)
    p1.draw_rect(pymupdf.Rect(40, 340, 460, 560), color=(0, 0, 0), width=4)
    p1.insert_text((60, 450), "lambda^2 - 7 lambda + 10 = 0", fontsize=19)

    p2 = doc.new_page(width=500, height=650)
    p2.draw_rect(pymupdf.Rect(40, 60, 460, 320), color=(0, 0, 0), width=4)
    p2.insert_text((60, 190), "lambda_1 = 5, lambda_2 = 2", fontsize=20)
    p2.draw_rect(pymupdf.Rect(40, 380, 460, 560), color=(0, 0, 0), width=4)
    p2.insert_text((60, 470), "trace = 5 + 2 = 7, det = 5 * 2 = 10", fontsize=18)

    raw = doc.tobytes()
    doc.close()
    return raw


def _make_two_slide_pdf_for_pptx() -> bytes:
    """Create a 2-slide 16:9 PDF returned by the mocked LibreOffice PPTX converter."""
    doc = pymupdf.open()

    s1 = doc.new_page(width=720, height=405)
    s1.draw_rect(pymupdf.Rect(40, 40, 680, 140), color=(0, 0, 0), width=4)
    s1.insert_text((65, 100), "Bayes Theorem Overview", fontsize=24)
    s1.draw_rect(pymupdf.Rect(40, 180, 680, 350), color=(0, 0, 0), width=4)
    s1.insert_text((65, 270), "P(A|B) = P(B|A) * P(A) / P(B)", fontsize=20)

    s2 = doc.new_page(width=720, height=405)
    s2.draw_rect(pymupdf.Rect(40, 50, 680, 330), color=(0, 0, 0), width=4)
    s2.insert_text((65, 190), "Prior: 0.2 | Likelihood: 0.9 | Posterior: 0.6", fontsize=19)

    raw = doc.tobytes()
    doc.close()
    return raw


def _build_qa_gateway(settings: Settings, bad_byok_prefix: str = "invalid-") -> LLMGateway:
    """Build a deterministic mocked LLMGateway serving all 3 unseen QA files."""

    def fake_factory(api_key: str) -> object:
        class _FakeModels:
            @staticmethod
            def generate_content(**kwargs: object) -> object:
                if api_key.startswith(bad_byok_prefix):
                    raise RuntimeError("401 Unauthorized: API key not valid")

                cfg = kwargs.get("config")
                schema = getattr(cfg, "response_schema", None)
                if schema is None:
                    # Lightweight key probe from LLMGateway.validate_api_key
                    return SimpleNamespace(text="OK", usage_metadata=_usage(5, 2))

                contents = kwargs["contents"]
                prompt_text = contents[0] if isinstance(contents, list) else str(contents)
                image_obj = (
                    contents[1]
                    if isinstance(contents, list) and len(contents) > 1
                    else None
                )

                if schema is PageLayoutDraft:
                    w, h = getattr(image_obj, "size", (1000, 1200))
                    aspect = w / float(h)
                    gray = np.array(image_obj.convert("L"))
                    # Route layout statelessly by aspect ratio & inter-box gap so parallel
                    # Stage 2 threads are 100% deterministic.
                    if aspect > 1.4:
                        # 16:9 PPTX deck: Slide 1 has a gap at y=0.39..0.41; Slide 2 spans it.
                        band = gray[int(0.39 * h) : int(0.41 * h), :]
                        is_slide_1 = int(np.count_nonzero(band < 150)) == 0
                        if is_slide_1:
                            blocks = [
                                RawDetectedBlock(
                                    type="title",
                                    box=[70, 40, 370, 960],
                                    brief_content="Bayes Theorem Overview",
                                    needs_hires_read=False,
                                ),
                                RawDetectedBlock(
                                    type="equation_block",
                                    box=[420, 40, 890, 960],
                                    brief_content="P(A|B) = P(B|A) * P(A) / P(B)",
                                    needs_hires_read=True,
                                ),
                            ]
                        else:
                            blocks = [
                                RawDetectedBlock(
                                    type="table",
                                    box=[90, 40, 850, 960],
                                    brief_content="Prior 0.2, Likelihood 0.9, Posterior 0.6",
                                    needs_hires_read=True,
                                ),
                            ]
                    elif aspect < 0.80:
                        # 2-page PDF: Page 1 has a white gap at y=0.36..0.46; Page 2 has borders.
                        band = gray[int(0.36 * h) : int(0.46 * h), :]
                        is_pdf_page_1 = int(np.count_nonzero(band < 150)) == 0
                        if is_pdf_page_1:
                            blocks = [
                                RawDetectedBlock(
                                    type="problem_statement",
                                    box=[40, 60, 300, 940],
                                    brief_content="Eigenvalues of A = [[4, 1], [2, 3]]",
                                    needs_hires_read=False,
                                ),
                                RawDetectedBlock(
                                    type="equation_block",
                                    box=[500, 60, 885, 940],
                                    brief_content="lambda^2 - 7 lambda + 10 = 0",
                                    needs_hires_read=True,
                                ),
                            ]
                        else:
                            blocks = [
                                RawDetectedBlock(
                                    type="derivation_step",
                                    box=[70, 60, 520, 940],
                                    brief_content="lambda_1 = 5, lambda_2 = 2",
                                    needs_hires_read=True,
                                ),
                                RawDetectedBlock(
                                    type="equation_block",
                                    box=[560, 60, 885, 940],
                                    brief_content="trace = 5 + 2 = 7, det = 5 * 2 = 10",
                                    needs_hires_read=True,
                                ),
                            ]
                    else:
                        # Synthetic noisy JPG photo (1000 x 1200 -> ratio ~0.833)
                        blocks = [
                            RawDetectedBlock(
                                type="problem_statement",
                                box=[50, 60, 285, 940],
                                brief_content="Integrate x e^(2x) dx",
                                needs_hires_read=False,
                            ),
                            RawDetectedBlock(
                                type="derivation_step",
                                box=[380, 60, 785, 940],
                                brief_content="Integration by parts result for x e^(2x)",
                                needs_hires_read=True,
                            ),
                        ]
                    return SimpleNamespace(
                        parsed=PageLayoutDraft(blocks=blocks),
                        text=None,
                        usage_metadata=_usage(),
                    )

                if schema is TranscriptionDraft:
                    if "Bayes" in prompt_text or "P(A|B)" in prompt_text:
                        exact = "P(A|B) = P(B|A) * P(A) / P(B)"
                    elif "Posterior" in prompt_text or "Prior" in prompt_text:
                        exact = "| Prior | 0.2 | Likelihood | 0.9 | Posterior | 0.6 |"
                    elif "lambda^2" in prompt_text:
                        exact = "lambda^2 - 7 lambda + 10 = 0"
                    elif "lambda_1" in prompt_text:
                        exact = "lambda_1 = 5, lambda_2 = 2"
                    elif "trace" in prompt_text:
                        exact = "trace = 5 + 2 = 7; det = 5 * 2 = 10"
                    else:
                        exact = "int x e^(2x) dx = (1/2) x e^(2x) - (1/4) e^(2x) + C"
                    return SimpleNamespace(
                        parsed=TranscriptionDraft(exact_content=exact),
                        text=None,
                        usage_metadata=_usage(),
                    )

                if schema is PlanDraft:
                    if "Bayes Theorem Overview" in prompt_text:
                        plan = PlanDraft(
                            topic_summary="Bayes posterior calculation",
                            beats=[
                                {
                                    "beat_number": 1,
                                    "title": "State Bayes rule",
                                    "primary_block_ids": ["P1_B1", "P1_B2"],
                                    "dependency_block_ids": [],
                                    "pedagogical_goal": "Introduce Bayes formula.",
                                },
                                {
                                    "beat_number": 2,
                                    "title": "Apply probability table",
                                    "primary_block_ids": ["P2_B1"],
                                    "dependency_block_ids": ["P1_B2"],
                                    "pedagogical_goal": "Link Page 1 formula to Page 2 values.",
                                },
                            ],
                        )
                    elif "Eigenvalues of A" in prompt_text:
                        plan = PlanDraft(
                            topic_summary="2x2 Eigenvalue derivation",
                            beats=[
                                {
                                    "beat_number": 1,
                                    "title": "Set up characteristic equation",
                                    "primary_block_ids": ["P1_B1", "P1_B2"],
                                    "dependency_block_ids": [],
                                    "pedagogical_goal": "Form the quadratic polynomial.",
                                },
                                {
                                    "beat_number": 2,
                                    "title": "Solve for eigenvalues",
                                    "primary_block_ids": ["P2_B1"],
                                    "dependency_block_ids": ["P1_B2"],
                                    "pedagogical_goal": "Extract roots from Page 1 equation.",
                                },
                                {
                                    "beat_number": 3,
                                    "title": "Check trace and determinant",
                                    "primary_block_ids": ["P2_B2"],
                                    "dependency_block_ids": ["P2_B1", "P1_B2"],
                                    "pedagogical_goal": "Verify roots sum and product.",
                                },
                            ],
                        )
                    else:
                        plan = PlanDraft(
                            topic_summary="Integration by parts",
                            beats=[
                                {
                                    "beat_number": 1,
                                    "title": "Read the integral",
                                    "primary_block_ids": ["P1_B1"],
                                    "dependency_block_ids": [],
                                    "pedagogical_goal": "Pick u and dv.",
                                },
                                {
                                    "beat_number": 2,
                                    "title": "Apply IBP formula",
                                    "primary_block_ids": ["P1_B2"],
                                    "dependency_block_ids": ["P1_B1"],
                                    "pedagogical_goal": "Simplify antiderivative.",
                                },
                            ],
                        )
                    return SimpleNamespace(
                        parsed=plan,
                        text=None,
                        usage_metadata=_usage(),
                    )

                if schema is StepDraft:
                    if "State Bayes rule" in prompt_text:
                        step = StepDraft(
                            visual_callout="Focus on the formula box on Page 1.",
                            explanation=(
                                "Yahan Bayes rule P(A|B) = P(B|A) * P(A) / P(B) "
                                "posterior probability nikalne ka core relation hai."
                            ),
                            why_this_matters="Links prior beliefs to observed evidence.",
                        )
                    elif "Apply probability table" in prompt_text:
                        step = StepDraft(
                            visual_callout="Check Page 2 probability table.",
                            explanation=(
                                "Prior 0.2 aur likelihood 0.9 ko formula mein rakhne par "
                                "posterior 0.6 milta hai."
                            ),
                            why_this_matters="Demonstrates exact belief updating.",
                        )
                    elif "Set up characteristic equation" in prompt_text:
                        step = StepDraft(
                            visual_callout="Focus on the bottom equation on Page 1.",
                            explanation=(
                                "Start from matrix A and solve lambda^2 - 7 lambda + 10 = 0 "
                                "for the characteristic equation."
                            ),
                            why_this_matters="Yields the eigenvalue candidates.",
                        )
                    elif "Solve for eigenvalues" in prompt_text:
                        step = StepDraft(
                            visual_callout="Check the upper block on Page 2.",
                            explanation=(
                                "Factor the quadratic from Page 1 to get eigenvalues 5 and 2."
                            ),
                            why_this_matters="Produces the two spectrum values.",
                        )
                    elif "Check trace and determinant" in prompt_text:
                        step = StepDraft(
                            visual_callout="Inspect the verification equation at the bottom.",
                            explanation=(
                                "Verify both checks: sum 5 + 2 = 7 and product 5 * 2 = 10."
                            ),
                            why_this_matters="Confirms zero arithmetic slips.",
                        )
                    elif "Read the integral" in prompt_text:
                        step = StepDraft(
                            visual_callout="Start at the problem statement at the top.",
                            explanation=(
                                "Choose u as x and dv as e^(2x) dx before applying the rule."
                            ),
                            why_this_matters="Sets up the integration by parts split.",
                        )
                    else:
                        step = StepDraft(
                            visual_callout="Check the derivation step in the middle.",
                            explanation=(
                                "Integrating e^(2x) brings down 1/2, and the next term yields "
                                "1/4 with a minus sign."
                            ),
                            why_this_matters="Finishes the antiderivative plus C.",
                        )
                    return SimpleNamespace(
                        parsed=step,
                        text=None,
                        usage_metadata=_usage(),
                    )

                # Stage 5 AskDraft — intentionally inject a phantom ID to verify filtering.
                if "Bayes" in prompt_text or "Prior" in prompt_text or "posterior" in prompt_text:
                    ask = AskDraft(
                        answer="Prior 0.2 and likelihood 0.9 combine via Bayes rule to give 0.6.",
                        spatial_cue="Page 2 (middle-center)",
                        reference_block_ids=["P2_B1", "P1_B2", "P8_B88"],
                    )
                elif "eigen" in prompt_text.lower() or "lambda" in prompt_text.lower():
                    ask = AskDraft(
                        answer="The roots 5 and 2 solve lambda^2 - 7 lambda + 10 = 0 from Page 1.",
                        spatial_cue="Page 2 (top-center)",
                        reference_block_ids=["P2_B1", "P1_B2", "P9_B99"],
                    )
                else:
                    ask = AskDraft(
                        answer="The 1/4 coefficient comes from integrating e^(2x) twice.",
                        spatial_cue="Page 1 (middle-center)",
                        reference_block_ids=["P1_B2", "P9_B99"],
                    )
                return SimpleNamespace(
                    parsed=ask,
                    text=None,
                    usage_metadata=_usage(),
                )

        return SimpleNamespace(models=_FakeModels())

    return LLMGateway(settings, client_factory=fake_factory)


def _assert_no_raw_secret(secret: str, *, payload_texts: list[str], db_path: Path) -> None:
    for text in payload_texts:
        assert secret not in text, "Raw BYOK key leaked into HTTP response or JSON artifact!"

    secret_bytes = secret.encode("utf-8")
    for candidate in (db_path, db_path.with_name(f"{db_path.name}-wal")):
        if candidate.exists():
            assert secret_bytes not in candidate.read_bytes(), (
                f"Raw BYOK key found in plaintext inside {candidate.name}!"
            )


def test_day28_unseen_three_file_e2e_qa_and_zero_byok_leakage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Push noisy JPG, 2-page PDF, and mocked PPTX through Stages 1 -> 5 with trace & BYOK QA."""
    settings = _make_settings(tmp_path)
    gateway = _build_qa_gateway(settings)
    app = create_app(custom_settings=settings, gateway=gateway)

    # Generate ephemeral test BYOK strings at runtime (no hardcoded high-entropy literals).
    saved_byok_key = f"byok-qa-saved-{secrets.token_hex(6)}"
    header_byok_key = f"byok-qa-hdr-{secrets.token_hex(6)}"

    captured_pptx_calls: list[str] = []
    slide_pdf_bytes = _make_two_slide_pdf_for_pptx()

    def _mock_convert_slides(
        filename: str,
        content: bytes,
        *,
        timeout_seconds: int = 60,
    ) -> bytes:
        assert filename.endswith(".pptx")
        assert len(content) > 0
        assert timeout_seconds >= 1
        captured_pptx_calls.append(filename)
        return slide_pdf_bytes

    monkeypatch.setattr(
        "app.services.normalizer._convert_slides_to_pdf_bytes",
        _mock_convert_slides,
    )

    with TestClient(app) as client:
        # 1. Unseen synthetic photo (.jpg) with mild Gaussian noise -> Stages 1..5
        jpg_resp = client.post(
            "/api/sessions",
            files=[("files", ("unseen_ibp_photo.jpg", _make_noisy_photo_jpg(), "image/jpeg"))],
            data={"title": "Unseen IBP Photo"},
            headers={"X-User-Id": "qa-student"},
        )
        assert jpg_resp.status_code == 201, jpg_resp.text
        jpg_session = jpg_resp.json()
        jpg_id = jpg_session["session_id"]
        assert len(jpg_session["pages"]) == 1
        assert jpg_session["pages"][0]["is_blurry"] is False
        assert jpg_session["pages"][0]["ink_coverage"] >= 0.85

        jpg_wk = client.post(
            f"/api/sessions/{jpg_id}/walkthrough?tone=friend&language=english",
            headers={"X-User-Id": "qa-student"},
        )
        assert jpg_wk.status_code == 200, jpg_wk.text
        assert len(jpg_wk.json()["steps"]) == 2

        jpg_ask = client.post(
            f"/api/sessions/{jpg_id}/ask",
            json={
                "page_number": 1,
                "selected_box": [390, 70, 770, 930],
                "question": "Why does 1/4 appear?",
            },
            headers={"X-User-Id": "qa-student"},
        )
        assert jpg_ask.status_code == 200, jpg_ask.text
        jpg_ask_data = jpg_ask.json()
        assert jpg_ask_data["reference_block_ids"] == ["P1_B2"]
        assert "P9_B99" not in jpg_ask_data["reference_block_ids"]

        jpg_trace = client.get(
            f"/api/sessions/{jpg_id}/trace",
            headers={"X-User-Id": "qa-student"},
        ).json()
        jpg_stages = {ev["stage"]: ev for ev in jpg_trace["events"]}
        for stage in (
            "stage1_normalize",
            "stage2_segment",
            "stage2_5_transcribe",
            "stage3_planner",
            "stage4_synth",
            "stage5_ask",
        ):
            assert stage in jpg_stages
        assert jpg_stages["stage2_segment"]["status"] in {"passed", "repaired"}
        assert jpg_stages["stage3_planner"]["details"]["gate3_passed"] is True
        assert jpg_stages["stage4_synth"]["status"] == "passed"
        assert jpg_stages["stage4_synth"]["details"]["ungrounded_warnings"] == []

        # 2. Unseen 2-page PDF with cross-page dependency reference -> Stages 1..5
        pdf_resp = client.post(
            "/api/sessions",
            files=[("files", ("unseen_eigen_2p.pdf", _make_two_page_pdf(), "application/pdf"))],
            data={"title": "Unseen 2-Page Eigen PDF"},
            headers={"X-User-Id": "qa-student"},
        )
        assert pdf_resp.status_code == 201, pdf_resp.text
        pdf_session = pdf_resp.json()
        pdf_id = pdf_session["session_id"]
        assert len(pdf_session["pages"]) == 2
        assert all(p["ink_coverage"] >= 0.85 for p in pdf_session["pages"])

        pdf_wk = client.post(
            f"/api/sessions/{pdf_id}/walkthrough?tone=friend&language=english",
            headers={"X-User-Id": "qa-student"},
        )
        assert pdf_wk.status_code == 200, pdf_wk.text
        steps = pdf_wk.json()["steps"]
        assert len(steps) == 3

        # Step 2 (Page 2) cites Page 1's P1_B2 strictly in dependency_refs, not dependency_boxes.
        assert steps[1]["page_number"] == 2
        assert steps[1]["dependency_boxes"] == []
        assert len(steps[1]["dependency_refs"]) == 1
        assert steps[1]["dependency_refs"][0]["page_number"] == 1
        assert steps[1]["dependency_refs"][0]["block_id"] == "P1_B2"

        # Step 3 (Page 2) keeps same-page P2_B1 in dependency_boxes & both pages in dependency_refs.
        assert steps[2]["page_number"] == 2
        assert len(steps[2]["dependency_boxes"]) == 1
        assert {ref["page_number"] for ref in steps[2]["dependency_refs"]} == {1, 2}

        pdf_ask = client.post(
            f"/api/sessions/{pdf_id}/ask",
            json={
                "page_number": 2,
                "selected_box": [80, 70, 500, 930],
                "question": "How do these eigenvalues come from the lambda equation?",
            },
            headers={"X-User-Id": "qa-student"},
        )
        assert pdf_ask.status_code == 200, pdf_ask.text
        pdf_ask_data = pdf_ask.json()
        assert pdf_ask_data["reference_block_ids"] == ["P2_B1", "P1_B2"]
        assert {hb["page_number"] for hb in pdf_ask_data["highlight_boxes"]} == {1, 2}

        pdf_trace = client.get(
            f"/api/sessions/{pdf_id}/trace",
            headers={"X-User-Id": "qa-student"},
        ).json()
        pdf_stages = {ev["stage"]: ev for ev in pdf_trace["events"]}
        assert pdf_stages["stage3_planner"]["details"]["gate3_passed"] is True
        assert pdf_stages["stage4_synth"]["status"] == "passed"
        assert pdf_stages["stage4_synth"]["details"]["ungrounded_warnings"] == []
        assert pdf_stages["stage5_ask"]["details"]["reference_block_ids"] == ["P2_B1", "P1_B2"]

        # 3. Validate & save encrypted BYOK key, then push mocked PPTX deck via header BYOK.
        val_resp = client.post(
            "/api/byok/validate",
            json={"api_key": saved_byok_key, "save": True},
            headers={"X-User-Id": "qa-byok-user"},
        )
        assert val_resp.status_code == 200, val_resp.text
        val_data = val_resp.json()
        assert val_data["valid"] is True
        assert val_data["saved"] is True
        assert val_data["key_hint"] == mask_api_key(saved_byok_key)

        pptx_headers = {
            "X-User-Id": "qa-byok-user",
            "X-User-Gemini-Key": header_byok_key,
        }
        pptx_resp = client.post(
            "/api/sessions",
            files=[
                (
                    "files",
                    (
                        "unseen_bayes_deck.pptx",
                        b"PK\x03\x04mock-unseen-pptx-payload",
                        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                    ),
                )
            ],
            data={"title": "Unseen Bayes PPTX"},
            headers=pptx_headers,
        )
        assert pptx_resp.status_code == 201, pptx_resp.text
        assert captured_pptx_calls == ["unseen_bayes_deck.pptx"]
        pptx_session = pptx_resp.json()
        pptx_id = pptx_session["session_id"]
        assert len(pptx_session["pages"]) == 2
        assert all(p["ink_coverage"] >= 0.85 for p in pptx_session["pages"])

        # BYOK unlocks prof x hinglish with 0 platform credits deducted.
        pptx_wk = client.post(
            f"/api/sessions/{pptx_id}/walkthrough?tone=prof&language=hinglish",
            headers=pptx_headers,
        )
        assert pptx_wk.status_code == 200, pptx_wk.text
        pptx_steps = pptx_wk.json()["steps"]
        assert len(pptx_steps) == 2
        assert pptx_steps[1]["dependency_refs"][0]["page_number"] == 1

        pptx_ask = client.post(
            f"/api/sessions/{pptx_id}/ask",
            json={
                "page_number": 2,
                "selected_box": [100, 60, 840, 940],
                "question": "How does Bayes give posterior 0.6?",
                "tone": "prof",
                "language": "hinglish",
            },
            headers=pptx_headers,
        )
        assert pptx_ask.status_code == 200, pptx_ask.text
        assert pptx_ask.json()["reference_block_ids"] == ["P2_B1", "P1_B2"]

        pptx_trace_resp = client.get(
            f"/api/sessions/{pptx_id}/trace",
            headers=pptx_headers,
        )
        assert pptx_trace_resp.status_code == 200
        pptx_trace = pptx_trace_resp.json()
        pptx_stages = {ev["stage"]: ev for ev in pptx_trace["events"]}
        for stage in (
            "stage1_normalize",
            "stage2_segment",
            "stage2_5_transcribe",
            "stage3_planner",
            "stage4_synth",
            "stage5_ask",
        ):
            assert stage in pptx_stages
            assert pptx_stages[stage]["tokens"]["credits_charged"] == 0
        assert pptx_stages["stage3_planner"]["details"]["gate3_passed"] is True
        assert pptx_stages["stage4_synth"]["status"] == "passed"
        assert pptx_stages["stage4_synth"]["details"]["ungrounded_warnings"] == []

        quota_resp = client.get(
            f"/api/quota?session_id={pptx_id}",
            headers=pptx_headers,
        )
        assert quota_resp.status_code == 200
        quota_data = quota_resp.json()
        assert quota_data["key_mode"] == "byok"
        assert quota_data["daily"]["limit"] is None
        assert quota_data["saved_byok_hint"] == mask_api_key(saved_byok_key)

        # Confirm encrypted DB roundtrip works while raw BYOK keys never leak anywhere.
        with get_connection(settings.db_path) as conn:
            row = conn.execute(
                "SELECT encrypted_key, key_hint FROM byok_keys WHERE user_id = ?",
                ("qa-byok-user",),
            ).fetchone()
            assert row is not None
            assert decrypt_byok_key(str(row["encrypted_key"]), settings.byok_encryption_key) == (
                saved_byok_key
            )
            assert str(row["key_hint"]) == mask_api_key(saved_byok_key)

        pptx_session_json = (
            settings.sessions_dir / pptx_id / "session.json"
        ).read_text(encoding="utf-8")
        pptx_trace_json = (
            settings.sessions_dir / pptx_id / "pipeline_trace.json"
        ).read_text(encoding="utf-8")
        collected_texts = [
            val_resp.text,
            pptx_resp.text,
            pptx_wk.text,
            pptx_ask.text,
            pptx_trace_resp.text,
            quota_resp.text,
            pptx_session_json,
            pptx_trace_json,
        ]
        _assert_no_raw_secret(
            saved_byok_key, payload_texts=collected_texts, db_path=settings.db_path
        )
        _assert_no_raw_secret(
            header_byok_key, payload_texts=collected_texts, db_path=settings.db_path
        )
