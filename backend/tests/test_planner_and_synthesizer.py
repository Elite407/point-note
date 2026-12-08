import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from PIL import Image, ImageDraw

from app.config import Settings
from app.models.schemas import (
    AskRequest,
    PageBlock,
    PageInfo,
    SessionInfo,
    TeachingBeat,
    WalkthroughStep,
)
from app.services.gates import (
    GateValidationError,
    validate_block_references,
    validate_teaching_beats,
    validate_walkthrough_step,
)
from app.services.gateway import LLMGateway
from app.services.planner import PlanDraft, plan_session
from app.services.session_store import load_session
from app.services.synthesizer import (
    AskDraft,
    StepDraft,
    answer_circle_question,
    synthesize_walkthrough,
)


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        gemini_api_key="dummy-platform-key-9999",
        byok_encryption_key=Fernet.generate_key().decode("utf-8"),
        data_dir=tmp_path / "data",
        sessions_dir=tmp_path / "data" / "sessions",
        db_path=tmp_path / "data" / "app.db",
    )


def _build_two_page_session(settings: Settings, session_id: str = "sess-dual") -> SessionInfo:
    s_dir = settings.sessions_dir / session_id
    s_dir.mkdir(parents=True, exist_ok=True)
    for page_num in (1, 2):
        img = Image.new("RGB", (1000, 1000), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        draw.rectangle([100, 100, 800, 300], outline=(10, 10, 10), width=6)
        img.save(s_dir / f"page_{page_num:03d}_display.png")
        img.save(s_dir / f"page_{page_num:03d}_hires.png")

    p1 = PageInfo(
        page_number=1,
        display_url=f"/static/sessions/{session_id}/page_001_display.png",
        hires_path=str(s_dir / "page_001_hires.png"),
        width=1000,
        height=1000,
        sharpness_score=800.0,
        ink_coverage=0.95,
        blocks=[
            PageBlock(
                block_id="P1_B1",
                type="problem_statement",
                box=[50, 60, 220, 780],
                spatial_anchor="top-center",
                brief_content="Minimize z = x1 + 4x2",
                exact_content="Minimize z = x_1 + 4x_2",
            ),
            PageBlock(
                block_id="P1_B2",
                type="table",
                box=[680, 50, 950, 880],
                spatial_anchor="bottom-center",
                brief_content="Initial simplex tableau",
                exact_content="y_0 = [-3, -2], s_1 = -3",
                needs_hires_read=True,
            ),
        ],
    )
    p2 = PageInfo(
        page_number=2,
        display_url=f"/static/sessions/{session_id}/page_002_display.png",
        hires_path=str(s_dir / "page_002_hires.png"),
        width=1000,
        height=1000,
        sharpness_score=820.0,
        ink_coverage=0.96,
        blocks=[
            PageBlock(
                block_id="P2_B1",
                type="derivation_step",
                box=[120, 80, 420, 850],
                spatial_anchor="top-center",
                brief_content="Pick leaving variable s1 (-3) and ratio test",
                exact_content="leaving = s_1 (-3), pivot ratio = 2",
                needs_hires_read=True,
            )
        ],
    )
    return SessionInfo(
        session_id=session_id,
        title="Dual Simplex Notes",
        pages=[p1, p2],
        created_at="2026-12-08T16:10:00Z",
    )


def test_gate3_rejects_phantom_uncovered_mixed_and_forward_beats(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    session = _build_two_page_session(settings)

    valid_beats = [
        TeachingBeat(
            beat_number=1,
            title="Read initial problem and tableau",
            primary_block_ids=["P1_B1", "P1_B2"],
            dependency_block_ids=[],
            pedagogical_goal="Locate infeasible y_0 values",
        ),
        TeachingBeat(
            beat_number=2,
            title="Pick leaving variable on Page 2",
            primary_block_ids=["P2_B1"],
            dependency_block_ids=["P1_B2"],
            pedagogical_goal="Pick -3 as most negative",
        ),
    ]
    assert validate_teaching_beats(valid_beats, session.pages).passed is True

    bad_beats = [
        TeachingBeat(
            beat_number=1,
            title="Mixed & phantom",
            primary_block_ids=["P1_B1", "P2_B1"],  # mixed pages!
            dependency_block_ids=["P1_B2", "P99_FAKE"],  # forward + phantom!
            pedagogical_goal="Broken beat",
        )
    ]
    report = validate_teaching_beats(bad_beats, session.pages)
    assert report.passed is False
    assert "P99_FAKE" in report.phantom_ids
    assert 1 in report.mixed_page_beats
    assert "P1_B2" in report.uncovered_core_block_ids
    assert (1, "P1_B2") in report.forward_dependency_errors
    assert report.granularity_error is not None


def test_plan_session_repairs_phantom_id_once(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    session = _build_two_page_session(settings)

    attempts = 0

    def fake_factory(_: str) -> object:
        class _FakeModels:
            @staticmethod
            def generate_content(**kwargs: object) -> object:
                nonlocal attempts
                attempts += 1
                # Text-only since there are no diagram/arrow_annotation blocks
                assert len(kwargs["contents"]) == 1
                if attempts == 1:
                    draft = PlanDraft(
                        topic_summary="Dual Simplex",
                        beats=[
                            TeachingBeat(
                                beat_number=1,
                                title="Setup",
                                primary_block_ids=["P1_B1", "P1_B2"],
                                dependency_block_ids=["P1_PHANTOM"],
                                pedagogical_goal="Setup tableau",
                            ),
                            TeachingBeat(
                                beat_number=2,
                                title="Pivot",
                                primary_block_ids=["P2_B1"],
                                dependency_block_ids=["P1_B2"],
                                pedagogical_goal="Leave s1",
                            ),
                        ],
                    )
                else:
                    draft = PlanDraft(
                        topic_summary="Dual Simplex",
                        beats=[
                            TeachingBeat(
                                beat_number=1,
                                title="Setup",
                                primary_block_ids=["P1_B1", "P1_B2"],
                                dependency_block_ids=[],
                                pedagogical_goal="Setup tableau",
                            ),
                            TeachingBeat(
                                beat_number=2,
                                title="Pivot",
                                primary_block_ids=["P2_B1"],
                                dependency_block_ids=["P1_B2"],
                                pedagogical_goal="Leave s1",
                            ),
                        ],
                    )
                return SimpleNamespace(
                    parsed=draft,
                    text=None,
                    usage_metadata=SimpleNamespace(
                        prompt_token_count=500,
                        candidates_token_count=120,
                        cached_content_token_count=0,
                        total_token_count=620,
                    ),
                )

        return SimpleNamespace(models=_FakeModels())

    gateway = LLMGateway(settings, client_factory=fake_factory)
    planned, usages, gate3 = plan_session(
        session, user_id="student-1", gateway=gateway, settings=settings
    )
    assert attempts == 2
    assert len(usages) == 2
    assert gate3.passed is True
    assert len(planned.beats) == 2
    assert load_session(settings.sessions_dir, "sess-dual").topic_summary == "Dual Simplex"


def test_plan_session_raises_when_repair_still_fails(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    session = _build_two_page_session(settings)

    def fake_factory(_: str) -> object:
        class _FakeModels:
            @staticmethod
            def generate_content(**kwargs: object) -> object:
                draft = PlanDraft(
                    topic_summary="Broken",
                    beats=[
                        TeachingBeat(
                            beat_number=1,
                            title="Only phantom",
                            primary_block_ids=["P1_GHOST"],
                            pedagogical_goal="Fail",
                        )
                    ],
                )
                return SimpleNamespace(
                    parsed=draft,
                    text=None,
                    usage_metadata=SimpleNamespace(
                        prompt_token_count=100,
                        candidates_token_count=50,
                        cached_content_token_count=0,
                        total_token_count=150,
                    ),
                )

        return SimpleNamespace(models=_FakeModels())

    gateway = LLMGateway(settings, client_factory=fake_factory)
    with pytest.raises(GateValidationError, match="Gate 3 failed"):
        plan_session(session, user_id="student-1", gateway=gateway, settings=settings)


def test_gate4_brevity_and_numeric_grounding() -> None:
    step_ok = WalkthroughStep(
        step_number=1,
        title="Pick leaving row",
        page_number=2,
        primary_boxes=[[120, 80, 420, 850]],
        spatial_cue="Page 2 (top-center)",
        visual_callout="Look at Page 2 top-center",
        explanation="In Step 1 on Page 2, pick s_1 because -3 is the most negative entry.",
    )
    r_ok = validate_walkthrough_step(
        step_ok, tone="friend", grounded_texts=["y_0 = [-3, -2], s_1 = -3"]
    )
    assert r_ok.passed is True

    long_words = " ".join(["word"] * 115)
    step_bad = step_ok.model_copy(
        update={"explanation": f"{long_words} and hallucinated number 999."}
    )
    r_bad = validate_walkthrough_step(
        step_bad, tone="friend", grounded_texts=["y_0 = [-3, -2], s_1 = -3"]
    )
    assert r_bad.passed is False
    assert r_bad.brevity_ok is False
    assert "999" in r_bad.ungrounded_numbers


def test_synthesize_walkthrough_cross_page_and_cache(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    session = _build_two_page_session(settings).model_copy(
        update={
            "topic_summary": "Dual Simplex",
            "beats": [
                TeachingBeat(
                    beat_number=1,
                    title="Inspect initial tableau",
                    primary_block_ids=["P1_B2"],
                    dependency_block_ids=["P1_B1"],
                    pedagogical_goal="Spot negative y0",
                    relation_to_next="Leads to leaving variable choice",
                ),
                TeachingBeat(
                    beat_number=2,
                    title="Select leaving variable",
                    primary_block_ids=["P2_B1"],
                    dependency_block_ids=["P1_B2"],
                    pedagogical_goal="Pick -3 first",
                    relation_to_next="Compute ratios next",
                ),
            ],
        }
    )

    calls = 0

    def fake_factory(_: str) -> object:
        class _FakeModels:
            @staticmethod
            def generate_content(**kwargs: object) -> object:
                nonlocal calls
                calls += 1
                prompt_text = str(kwargs["contents"][0])
                if "Beat 1" in prompt_text and "Previous draft" not in prompt_text:
                    # Trigger Gate 4 repair on Beat 1 via >110 words
                    draft = StepDraft(
                        visual_callout="Look at bottom table",
                        explanation=" ".join(["word"] * 120),
                        why_this_matters="Sets up the leaving variable.",
                    )
                else:
                    draft = StepDraft(
                        visual_callout="Check -3 in y_0",
                        explanation=(
                            "Look at the -3 in y_0: it is the most negative, so s_1 leaves."
                        ),
                        why_this_matters="Next we compute ratios.",
                    )
                return SimpleNamespace(
                    parsed=draft,
                    text=None,
                    usage_metadata=SimpleNamespace(
                        prompt_token_count=400,
                        candidates_token_count=90,
                        cached_content_token_count=0,
                        total_token_count=490,
                    ),
                )

        return SimpleNamespace(models=_FakeModels())

    gateway = LLMGateway(settings, client_factory=fake_factory)
    updated, variant, usages, reports = asyncio.run(
        synthesize_walkthrough(
            session,
            tone="friend",
            language="english",
            user_id="student-1",
            gateway=gateway,
            settings=settings,
        )
    )
    assert calls == 3  # Beat 1 initial + Beat 1 repair + Beat 2 initial
    assert len(variant.steps) == 2
    assert all(r.brevity_ok for r in reports)
    # Beat 1 dependency P1_B1 is on same page (Page 1) -> dependency_boxes populated
    assert len(variant.steps[0].dependency_boxes) == 1
    # Beat 2 dependency P1_B2 is on Page 1 while step is on Page 2 -> dependency_boxes empty,
    # while dependency_refs retains the Page 1 reference for cross-page jump badges!
    assert variant.steps[1].dependency_boxes == []
    assert len(variant.steps[1].dependency_refs) == 1
    assert variant.steps[1].dependency_refs[0].page_number == 1

    # Second call returns cached variant with 0 LLM calls
    _, cached_variant, cached_usages, _ = asyncio.run(
        synthesize_walkthrough(
            updated,
            tone="friend",
            language="english",
            user_id="student-1",
            gateway=gateway,
            settings=settings,
        )
    )
    assert calls == 3
    assert cached_usages == []
    assert len(cached_variant.steps) == 2


def test_stage5_circle_and_ask_strips_phantom_ids(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    session = _build_two_page_session(settings).model_copy(
        update={
            "beats": [
                TeachingBeat(
                    beat_number=1,
                    title="Leaving variable",
                    primary_block_ids=["P2_B1"],
                    dependency_block_ids=["P1_B2"],
                    pedagogical_goal="Pick -3",
                )
            ]
        }
    )

    valid_ids, refs = validate_block_references(["P2_B1", "P99_NOPE", "P2_B1"], session.pages)
    assert valid_ids == ["P2_B1"]
    assert len(refs) == 1

    def fake_factory(_: str) -> object:
        class _FakeModels:
            @staticmethod
            def generate_content(**kwargs: object) -> object:
                # Should contain prompt + 15% crop + display page thumbnail
                assert len(kwargs["contents"]) == 3
                assert "P1_B2" in str(kwargs["contents"][0])  # DAG neighbor included!
                draft = AskDraft(
                    answer="We pick s_1 because -3 in Page 1's bottom table is most negative.",
                    spatial_cue="Page 2 (top-center)",
                    reference_block_ids=["P2_B1", "P1_B2", "P99_PHANTOM"],
                )
                return SimpleNamespace(
                    parsed=draft,
                    text=None,
                    usage_metadata=SimpleNamespace(
                        prompt_token_count=300,
                        candidates_token_count=60,
                        cached_content_token_count=0,
                        total_token_count=360,
                    ),
                )

        return SimpleNamespace(models=_FakeModels())

    gateway = LLMGateway(settings, client_factory=fake_factory)
    res, usages = answer_circle_question(
        session,
        AskRequest(
            page_number=2,
            selected_box=[130, 90, 400, 820],
            question="Why did we pick s1?",
        ),
        user_id="student-1",
        gateway=gateway,
        settings=settings,
    )
    assert len(usages) == 1
    assert res.reference_block_ids == ["P2_B1", "P1_B2"]
    assert all(ref.block_id != "P99_PHANTOM" for ref in res.highlight_boxes)
