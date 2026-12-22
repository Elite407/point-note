import asyncio
from pathlib import Path
from types import SimpleNamespace

from cryptography.fernet import Fernet
from PIL import Image

from app.config import Settings
from app.models.schemas import (
    LanguageType,
    PageBlock,
    PageInfo,
    SessionInfo,
    TeachingBeat,
    ToneType,
)
from app.services.gates import TONE_MAX_WORDS
from app.services.gateway import LLMGateway
from app.services.session_store import save_session, session_dir_for
from app.services.synthesizer import StepDraft, load_persona_prompt, synthesize_walkthrough


def _make_settings(tmp_path: Path) -> Settings:
    data_dir = tmp_path / "data"
    settings = Settings(
        data_dir=data_dir,
        sessions_dir=data_dir / "sessions",
        db_path=data_dir / "app.db",
        gemini_api_key="dummy-platform-key-9999",
        byok_encryption_key=Fernet.generate_key().decode("utf-8"),
    )
    settings.ensure_directories()
    return settings


def _usage() -> SimpleNamespace:
    return SimpleNamespace(
        prompt_token_count=100,
        candidates_token_count=30,
        cached_content_token_count=0,
        total_token_count=130,
    )


def _make_session_with_beats(settings: Settings, session_id: str) -> SessionInfo:
    s_dir = session_dir_for(settings.sessions_dir, session_id)
    s_dir.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (600, 600), (255, 255, 255))
    hires = s_dir / "page_001_hires.png"
    disp = s_dir / "page_001_display.png"
    img.save(disp)
    img.save(hires)
    img.close()

    session = SessionInfo(
        session_id=session_id,
        title="Dual Simplex",
        topic_summary="Pivot step",
        pages=[
            PageInfo(
                page_number=1,
                display_url=f"/static/sessions/{session_id}/page_001_display.png",
                hires_path=str(hires),
                width=600,
                height=600,
                sharpness_score=200.0,
                ink_coverage=0.95,
                blocks=[
                    PageBlock(
                        block_id="P1_B1",
                        type="table",
                        box=[200, 100, 600, 900],
                        spatial_anchor="center",
                        brief_content="Tableau with RHS -4",
                        exact_content="| RHS | -4 |",
                    )
                ],
            )
        ],
        beats=[
            TeachingBeat(
                beat_number=1,
                title="Identify leaving row",
                primary_block_ids=["P1_B1"],
                dependency_block_ids=[],
                pedagogical_goal="Locate -4 in RHS.",
                relation_to_next="Run ratio test next.",
            )
        ],
        created_at="2026-12-22T00:00:00Z",
    )
    save_session(settings.sessions_dir, session)
    return session


def test_all_six_persona_prompts_load_with_matching_word_caps_and_hinglish_rules() -> None:
    tones: list[ToneType] = ["friend", "prof", "exam_cram"]
    langs: list[LanguageType] = ["english", "hinglish"]
    for tone in tones:
        for lang in langs:
            text = load_persona_prompt(tone, lang)
            assert str(TONE_MAX_WORDS[tone]) in text
            if lang == "hinglish":
                assert "Technical-Term Rule" in text
                assert "Roman script" in text


def test_stage4_only_resynthesis_and_cache_hit_skip_stage3(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    session = _make_session_with_beats(settings, "sess-resynth")
    llm_calls: list[str] = []

    def fake_factory(_: str) -> object:
        class _FakeModels:
            @staticmethod
            def generate_content(**kwargs: object) -> object:
                prompt = str(kwargs["contents"][0])
                llm_calls.append(prompt)
                if "Dual Simplex algorithm" in prompt or "professor" in prompt.lower():
                    explanation = "RHS -4 violates primal feasibility, selecting this leaving row."
                else:
                    explanation = "Look at -4 in RHS; that flags our leaving row."
                return SimpleNamespace(
                    parsed=StepDraft(
                        title="Identify leaving row",
                        spatial_cue="Page 1 (center)",
                        visual_callout="Check -4 in the center table.",
                        explanation=explanation,
                        why_this_matters="Sets up the ratio test next.",
                    ),
                    text=None,
                    usage_metadata=_usage(),
                )

        return SimpleNamespace(models=_FakeModels())

    gateway = LLMGateway(settings, client_factory=fake_factory)

    # First run: friend/english synthesizes Stage 4 only (no Stage 3 call).
    session, wk_friend, usages_1, _ = asyncio.run(
        synthesize_walkthrough(
            session,
            tone="friend",
            language="english",
            user_id="u1",
            gateway=gateway,
            settings=settings,
        )
    )
    assert len(llm_calls) == 1
    assert len(usages_1) == 1
    assert wk_friend.tone == "friend"

    # Second run: switching to prof/english re-synthesizes ONLY Stage 4 (1 call).
    session, wk_prof, usages_2, _ = asyncio.run(
        synthesize_walkthrough(
            session,
            tone="prof",
            language="english",
            user_id="u1",
            gateway=gateway,
            settings=settings,
        )
    )
    assert len(llm_calls) == 2
    assert len(usages_2) == 1
    assert wk_prof.tone == "prof"

    # Third run: requesting cached prof/english returns immediately (0 LLM calls, 0 usages).
    _, wk_cached, usages_3, _ = asyncio.run(
        synthesize_walkthrough(
            session,
            tone="prof",
            language="english",
            user_id="u1",
            gateway=gateway,
            settings=settings,
        )
    )
    assert len(llm_calls) == 2
    assert usages_3 == []
    assert wk_cached == wk_prof


def test_gate4_repairs_phantom_block_id_in_stage4_output(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    session = _make_session_with_beats(settings, "sess-phantom-g4")
    attempts = 0

    def fake_factory(_: str) -> object:
        class _FakeModels:
            @staticmethod
            def generate_content(**kwargs: object) -> object:
                nonlocal attempts
                attempts += 1
                prompt = str(kwargs["contents"][0])
                if attempts == 1:
                    # Inject a phantom block_id P99_B7 in prose -> Gate 4 must trigger repair!
                    return SimpleNamespace(
                        parsed=StepDraft(
                            visual_callout="Check P99_B7 for -4.",
                            explanation="RHS -4 sits right in P99_B7 as our leaving row.",
                            why_this_matters="Fixes infeasibility.",
                        ),
                        text=None,
                        usage_metadata=_usage(),
                    )
                assert "Phantom block_ids not in registry: ['P99_B7']" in prompt
                return SimpleNamespace(
                    parsed=StepDraft(
                        visual_callout="Check the center table for -4.",
                        explanation="RHS -4 sits right in the center table as our leaving row.",
                        why_this_matters="Fixes infeasibility.",
                    ),
                    text=None,
                    usage_metadata=_usage(),
                )

        return SimpleNamespace(models=_FakeModels())

    gateway = LLMGateway(settings, client_factory=fake_factory)
    _, variant, usages, reports = asyncio.run(
        synthesize_walkthrough(
            session,
            tone="friend",
            language="english",
            user_id="u1",
            gateway=gateway,
            settings=settings,
        )
    )
    assert attempts == 2
    assert len(usages) == 2
    assert reports[0].passed is True
    assert reports[0].phantom_block_ids == []
    assert "P99_B7" not in variant.steps[0].explanation
    assert "P99_B7" not in variant.steps[0].visual_callout
