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
    _truncate_to_words,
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


def _build_two_page_session(
    settings: Settings,
    session_id: str = "sess-dual",
    *,
    include_diagram: bool = False,
) -> SessionInfo:
    s_dir = settings.sessions_dir / session_id
    s_dir.mkdir(parents=True, exist_ok=True)
    for page_num in (1, 2):
        img = Image.new("RGB", (1000, 1000), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        draw.rectangle([100, 100, 800, 300], outline=(10, 10, 10), width=6)
        img.save(s_dir / f"page_{page_num:03d}_display.png")
        img.save(s_dir / f"page_{page_num:03d}_hires.png")

    p1_blocks = [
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
    ]
    if include_diagram:
        p1_blocks.append(
            PageBlock(
                block_id="P1_B3",
                type="diagram",
                box=[260, 100, 520, 500],
                spatial_anchor="middle-left",
                brief_content="Feasible region diagram",
            )
        )

    p1 = PageInfo(
        page_number=1,
        display_url=f"/static/sessions/{session_id}/page_001_display.png",
        hires_path=str(s_dir / "page_001_hires.png"),
        width=1000,
        height=1000,
        sharpness_score=800.0,
        ink_coverage=0.95,
        blocks=p1_blocks,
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
            ),
            PageBlock(
                block_id="P2_B2",
                type="margin_note",
                box=[880, 880, 920, 940],
                spatial_anchor="bottom-right",
                brief_content="Small margin hint: sign flip",
                exact_content="sign flip",
            ),
        ],
    )
    return SessionInfo(
        session_id=session_id,
        title="Dual Simplex Notes",
        pages=[p1, p2],
        created_at="2026-12-08T16:10:00Z",
    )


def test_gate3_allows_context_dep_and_rejects_forward_phantom_mixed_and_empty(
    tmp_path: Path,
) -> None:
    settings = _make_settings(tmp_path)
    session = _build_two_page_session(settings)

    # Beat 1 cites non-core P1_B1 (problem_statement) in dependency_block_ids without making
    # P1_B1 a primary block — matches CORE_PIPELINE.md Beat 1 example and must pass!
    valid_beats = [
        TeachingBeat(
            beat_number=1,
            title="Inspect initial tableau",
            primary_block_ids=["P1_B2"],
            dependency_block_ids=["P1_B1"],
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

    assert validate_teaching_beats([], session.pages).passed is False

    bad_beats = [
        TeachingBeat(
            beat_number=1,
            title="Mixed & phantom",
            primary_block_ids=["P1_B1", "P2_B1"],  # mixed pages!
            dependency_block_ids=["P1_B2", "P99_FAKE"],  # forward (P1_B2 in Beat 2) + phantom!
            pedagogical_goal="Broken beat",
        ),
        TeachingBeat(
            beat_number=2,
            title="Late tableau",
            primary_block_ids=["P1_B2"],
            pedagogical_goal="Tableau here",
        ),
    ]
    report = validate_teaching_beats(bad_beats, session.pages)
    assert report.passed is False
    assert "P99_FAKE" in report.phantom_ids
    assert 1 in report.mixed_page_beats
    assert (1, "P1_B2") in report.forward_dependency_errors


def test_plan_session_repairs_phantom_id_once_and_attaches_labeled_thumbnails(
    tmp_path: Path,
) -> None:
    settings = _make_settings(tmp_path)
    session = _build_two_page_session(settings, include_diagram=True)

    attempts = 0

    def fake_factory(_: str) -> object:
        class _FakeModels:
            @staticmethod
            def generate_content(**kwargs: object) -> object:
                nonlocal attempts
                attempts += 1
                # Expect prompt + "Page 1 visual thumbnail:" + Image
                assert len(kwargs["contents"]) == 3
                assert "Page 1 visual thumbnail:" in str(kwargs["contents"][1])
                if attempts == 1:
                    draft = PlanDraft(
                        topic_summary="Dual Simplex",
                        beats=[
                            TeachingBeat(
                                beat_number=2,
                                title="Setup",
                                primary_block_ids=["P1_B2"],
                                dependency_block_ids=["P1_PHANTOM"],
                                pedagogical_goal="Setup tableau",
                            ),
                            TeachingBeat(
                                beat_number=1,
                                title="Pivot",
                                primary_block_ids=["P2_B1"],
                                dependency_block_ids=[],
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
                                primary_block_ids=["P1_B2"],
                                dependency_block_ids=["P1_B1"],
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
    assert [b.beat_number for b in planned.beats] == [1, 2]
    assert load_session(settings.sessions_dir, "sess-dual").topic_summary == "Dual Simplex"


def test_plan_session_raises_when_repair_still_fails_or_no_blocks(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    empty_session = SessionInfo(
        session_id="sess-empty",
        title="Empty",
        pages=[],
        created_at="2026-12-08T16:10:00Z",
    )
    gw_empty = LLMGateway(settings)
    with pytest.raises(ValueError, match="at least one block"):
        plan_session(empty_session, user_id="student-1", gateway=gw_empty, settings=settings)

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


def test_gate4_brevity_sign_preservation_coefficients_and_empty_grounding() -> None:
    step_ok = WalkthroughStep(
        step_number=1,
        title="Pick leaving row",
        page_number=2,
        primary_boxes=[[120, 80, 420, 850]],
        spatial_cue="Page 2 (top-center)",
        visual_callout="Look at Page 2 top-center for 4x_2",
        explanation="In Step 1 on Page 2, pick s_1 because -3 is most negative.",
    )
    r_ok = validate_walkthrough_step(
        step_ok, tone="friend", grounded_texts=["z = x_1 + 4x_2; y_0 = [-3, -2], s_1 = -3"]
    )
    assert r_ok.passed is True

    # Dropping minus sign (-3 -> 3) must be caught!
    step_sign_drop = step_ok.model_copy(
        update={"explanation": "Pick s_1 because 3 is positive here."}
    )
    r_sign = validate_walkthrough_step(
        step_sign_drop, tone="friend", grounded_texts=["y_0 = [-3, -2]"]
    )
    assert r_sign.passed is False
    assert "3" in r_sign.ungrounded_numbers

    # Hallucinated coefficient (99x_2) and ungrounded callout number must be caught even on prose!
    step_prose_halluc = step_ok.model_copy(
        update={
            "visual_callout": "Check value 77 here",
            "explanation": "Notice 99x_2 on this prose slide.",
        }
    )
    r_prose = validate_walkthrough_step(
        step_prose_halluc, tone="friend", grounded_texts=["Pure prose without numbers"]
    )
    assert r_prose.passed is False
    assert "99" in r_prose.ungrounded_numbers
    assert "77" in r_prose.ungrounded_numbers

    # Truncation preserves valid $...$ LaTeX balance
    truncated = _truncate_to_words("Use $x_1 + 4x_2 = -3$ and then pivot carefully", 3)
    assert truncated.count("$") % 2 == 0


def test_synthesize_walkthrough_cross_page_cache_and_gate4_failure(tmp_path: Path) -> None:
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
                    draft = StepDraft(
                        visual_callout="Look at bottom table",
                        explanation=" ".join(["word"] * 120),
                        why_this_matters="Sets up the leaving variable.",
                    )
                else:
                    draft = StepDraft(
                        visual_callout="Check -3 in y_0",
                        explanation="Look at the -3 in y_0: it is most negative, so s_1 leaves.",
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
    updated, variant, _, reports = asyncio.run(
        synthesize_walkthrough(
            session,
            tone="friend",
            language="english",
            user_id="student-1",
            gateway=gateway,
            settings=settings,
        )
    )
    assert calls == 3
    assert len(variant.steps) == 2
    assert all(r.passed for r in reports)
    assert len(variant.steps[0].dependency_boxes) == 1
    assert variant.steps[1].dependency_boxes == []
    assert len(variant.steps[1].dependency_refs) == 1
    assert variant.steps[1].dependency_refs[0].page_number == 1

    # Second call hits cache with 0 LLM calls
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

    # Unrepairable ungrounded number raises GateValidationError
    def bad_num_factory(_: str) -> object:
        class _BadModels:
            @staticmethod
            def generate_content(**kwargs: object) -> object:
                return SimpleNamespace(
                    parsed=StepDraft(
                        visual_callout="Check bottom",
                        explanation="Hallucinated 888 value.",
                        why_this_matters="Broken",
                    ),
                    text=None,
                    usage_metadata=SimpleNamespace(
                        prompt_token_count=100,
                        candidates_token_count=30,
                        cached_content_token_count=0,
                        total_token_count=130,
                    ),
                )

        return SimpleNamespace(models=_BadModels())

    bad_gw = LLMGateway(settings, client_factory=bad_num_factory)
    with pytest.raises(GateValidationError, match="Gate 4 failed"):
        asyncio.run(
            synthesize_walkthrough(
                session,
                tone="friend",
                language="english",
                user_id="student-1",
                gateway=bad_gw,
                settings=settings,
            )
        )


def test_stage5_circle_and_ask_dag_neighbors_containment_and_phantom_fallback(
    tmp_path: Path,
) -> None:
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
                prompt_text = str(kwargs["contents"][0])
                assert len(kwargs["contents"]) == 3
                # Non-tautological slice checking ONLY the DAG Neighbors JSON section!
                dag_section = prompt_text.split("Connected Dependency DAG Neighbors:")[1].split(
                    "Valid block_ids"
                )[0]
                assert "P1_B2" in dag_section
                # Small margin_note P2_B2 [880, 880, 920, 940] enclosed in wide circle must match
                matched_section = prompt_text.split("Matched Page Blocks:")[1].split(
                    "Connected Dependency DAG Neighbors:"
                )[0]
                assert "P2_B2" in matched_section

                draft = AskDraft(
                    answer="We pick s_1 because -3 in Page 1's bottom table is most negative.",
                    spatial_cue="Page 2 (bottom-right)",
                    reference_block_ids=["P99_ONLY_PHANTOM"],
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
    # Broad circle enclosing both P2_B1 and tiny P2_B2; phantom-only LLM IDs fall back cleanly
    res, usages = answer_circle_question(
        session,
        AskRequest(
            page_number=2,
            selected_box=[100, 60, 960, 960],
            question="Why did we pick s1?",
        ),
        user_id="student-1",
        gateway=gateway,
        settings=settings,
    )
    assert len(usages) == 1
    assert "P99_ONLY_PHANTOM" not in res.reference_block_ids
    assert "P2_B1" in res.reference_block_ids
    assert "P2_B2" in res.reference_block_ids

    with pytest.raises(ValueError, match="Page 99"):
        answer_circle_question(
            session,
            AskRequest(page_number=99, selected_box=[10, 10, 100, 100], question="Hello?"),
            user_id="student-1",
            gateway=gateway,
            settings=settings,
        )


def test_stage5_multiturn_history_prompt_and_cache_key_isolation(tmp_path: Path) -> None:
    from app.models.schemas import AskMessage
    from app.services.cache import ask_cache_key

    settings = _make_settings(tmp_path)
    session = _build_two_page_session(settings)

    captured_prompts: list[str] = []

    def fake_factory(_: str) -> object:
        class _FakeModels:
            @staticmethod
            def generate_content(**kwargs: object) -> object:
                captured_prompts.append(str(kwargs["contents"][0]))
                draft = AskDraft(
                    answer="That negative entry marks the pivot column.",
                    spatial_cue="Page 1 (bottom)",
                    reference_block_ids=["P1_B2"],
                )
                return SimpleNamespace(
                    parsed=draft,
                    text=None,
                    usage_metadata=SimpleNamespace(
                        prompt_token_count=220,
                        candidates_token_count=40,
                        cached_content_token_count=0,
                        total_token_count=260,
                    ),
                )

        return SimpleNamespace(models=_FakeModels())

    gateway = LLMGateway(settings, client_factory=fake_factory)
    answer_circle_question(
        session,
        AskRequest(
            page_number=1,
            selected_box=[620, 80, 900, 900],
            question="What does that negative sign mean?",
            conversation_history=[
                AskMessage(role="user", content="Explain simply"),
                AskMessage(role="assistant", content="It tracks the reduced cost -3."),
            ],
        ),
        user_id="student-1",
        gateway=gateway,
        settings=settings,
    )
    assert captured_prompts
    assert "Prior Conversation on This Circled Region" in captured_prompts[0]
    assert "Student: Explain simply" in captured_prompts[0]
    assert "Tutor: It tracks the reduced cost -3." in captured_prompts[0]

    base_kwargs = dict(
        user_id="student-1",
        session_id=session.session_id,
        layout_hash="lh1",
        page_number=1,
        selected_box=[620, 80, 900, 900],
        question="What does that mean?",
        tone="friend",
        language="english",
    )
    k_empty = ask_cache_key(**base_kwargs)
    k_hist_a = ask_cache_key(
        **base_kwargs,
        conversation_history=[("user", "Explain simply"), ("assistant", "Cost -3")],
    )
    k_hist_b = ask_cache_key(
        **base_kwargs,
        conversation_history=[("user", "Why this step?"), ("assistant", "Leaving row")],
    )
    assert k_empty != k_hist_a
    assert k_hist_a != k_hist_b
