import asyncio
from pathlib import Path
from types import SimpleNamespace

from cryptography.fernet import Fernet
from google.genai import types
from PIL import Image

from app.config import Settings
from app.models.schemas import AskRequest, PageBlock, PageInfo, SessionInfo, TeachingBeat
from app.services.gateway import LLMGateway
from app.services.planner import PlanDraft, plan_session
from app.services.segmenter import PageLayoutDraft, RawDetectedBlock, segment_page
from app.services.session_store import save_session, session_dir_for
from app.services.synthesizer import (
    AskDraft,
    StepDraft,
    answer_circle_question,
    synthesize_walkthrough,
)
from app.services.transcriber import TranscriptionDraft, transcribe_session

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "app" / "prompts"


def _make_settings(tmp_path: Path, *, reasoning_model: str = "gemini-2.5-pro") -> Settings:
    data_dir = tmp_path / "data"
    settings = Settings(
        data_dir=data_dir,
        sessions_dir=data_dir / "sessions",
        db_path=data_dir / "app.db",
        gemini_api_key="dummy-platform-key-9999",
        gemini_model="gemini-2.5-flash",
        gemini_reasoning_model=reasoning_model,
        stage3_thinking_budget=1024,
        stage4_thinking_budget=512,
        stage5_thinking_budget=1024,
        synthesis_temperature=0.45,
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


def _create_page_assets(settings: Settings, session_id: str, page_num: int = 1) -> str:
    s_dir = session_dir_for(settings.sessions_dir, session_id)
    s_dir.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (600, 600), (255, 255, 255))
    mask = Image.new("L", (600, 600), 0)
    disp = s_dir / f"page_{page_num:03d}_display.png"
    hires = s_dir / f"page_{page_num:03d}_hires.png"
    mask_path = s_dir / f"page_{page_num:03d}_ink_mask.png"
    img.save(disp)
    img.save(hires)
    mask.save(mask_path)
    img.close()
    mask.close()
    return str(hires)


def test_day18_prompt_tuning_invariants() -> None:
    seg = (PROMPTS_DIR / "segmenter_prompt.txt").read_text(encoding="utf-8")
    tr = (PROMPTS_DIR / "transcribe_prompt.txt").read_text(encoding="utf-8")
    pl = (PROMPTS_DIR / "planner_prompt.txt").read_text(encoding="utf-8")
    fr = (PROMPTS_DIR / "personas" / "friend_english.txt").read_text(encoding="utf-8")

    assert "margin_note" in seg and "arrow_annotation" in seg
    assert "minus sign" in tr.lower() and "column alignment" in tr.lower()
    assert "1 to 3" in pl and "giant beat" in pl.lower()
    assert "Example 1" in fr and "Example 2" in fr and "Example 3" in fr
    assert "Previous Steps Covered" in fr


def test_day18_tiered_routing_thinking_hires_and_narrative_continuity(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, reasoning_model="gemini-2.5-pro")
    session_id = "sess-day18"
    hires = _create_page_assets(settings, session_id, 1)

    recorded_calls: list[dict[str, object]] = []

    def fake_factory(_: str) -> object:
        class _FakeModels:
            @staticmethod
            def generate_content(**kwargs: object) -> object:
                cfg = kwargs["config"]
                prompt_text = str(kwargs["contents"][0])
                recorded_calls.append(
                    {
                        "model": kwargs["model"],
                        "temperature": cfg.temperature,
                        "media_resolution": cfg.media_resolution,
                        "thinking_budget": (
                            cfg.thinking_config.thinking_budget if cfg.thinking_config else None
                        ),
                        "schema": cfg.response_schema,
                        "prompt": prompt_text,
                    }
                )
                schema = cfg.response_schema
                if schema is PageLayoutDraft:
                    return SimpleNamespace(
                        parsed=PageLayoutDraft(
                            blocks=[
                                RawDetectedBlock(
                                    type="equation_block",
                                    box=[50, 50, 250, 900],
                                    brief_content="Eq with RHS -4",
                                    needs_hires_read=True,
                                ),
                                RawDetectedBlock(
                                    type="derivation_step",
                                    box=[350, 50, 650, 900],
                                    brief_content="Result x = 4",
                                    needs_hires_read=False,
                                ),
                            ]
                        ),
                        text=None,
                        usage_metadata=_usage(),
                    )
                if schema is TranscriptionDraft:
                    is_b2 = "P1_B2" in prompt_text or "x = 4" in prompt_text
                    exact = "Result x = 4" if is_b2 else "RHS = -4"
                    return SimpleNamespace(
                        parsed=TranscriptionDraft(exact_content=exact),
                        text=None,
                        usage_metadata=_usage(),
                    )
                if schema is PlanDraft:
                    return SimpleNamespace(
                        parsed=PlanDraft(
                            topic_summary="Solving for x",
                            beats=[
                                {
                                    "beat_number": 1,
                                    "title": "Read initial RHS",
                                    "primary_block_ids": ["P1_B1"],
                                    "dependency_block_ids": [],
                                    "pedagogical_goal": "Spot -4.",
                                    "relation_to_next": "Moves into isolating x.",
                                },
                                {
                                    "beat_number": 2,
                                    "title": "Compute final x",
                                    "primary_block_ids": ["P1_B2"],
                                    "dependency_block_ids": ["P1_B1"],
                                    "pedagogical_goal": "Reach 4.",
                                    "relation_to_next": "Done.",
                                },
                            ],
                        ),
                        text=None,
                        usage_metadata=_usage(),
                    )
                if schema is StepDraft:
                    explanation = (
                        "Now we reach 4 directly from -4."
                        if "Compute final x" in prompt_text
                        else "Start with the equation showing -4 clearly."
                    )
                    return SimpleNamespace(
                        parsed=StepDraft(
                            title="Step",
                            spatial_cue="Page 1 (top)",
                            visual_callout="Look closely at the box.",
                            explanation=explanation,
                            why_this_matters="Connects cleanly to the next move.",
                        ),
                        text=None,
                        usage_metadata=_usage(),
                    )
                return SimpleNamespace(
                    parsed=AskDraft(
                        answer="It isolates x cleanly to reach 4.",
                        spatial_cue="Page 1 (middle)",
                        reference_block_ids=["P1_B2"],
                    ),
                    text=None,
                    usage_metadata=_usage(),
                )

        return SimpleNamespace(models=_FakeModels())

    gateway = LLMGateway(settings, client_factory=fake_factory)
    page = PageInfo(
        page_number=1,
        display_url=f"/static/sessions/{session_id}/page_001_display.png",
        hires_path=hires,
        width=600,
        height=600,
        sharpness_score=200.0,
        ink_coverage=1.0,
        blocks=[],
    )

    # Stage 2 -> fast model + MEDIA_RESOLUTION_HIGH + temp 0.1
    seg_page, _ = segment_page(
        page, session_id=session_id, user_id="u1", gateway=gateway, settings=settings
    )
    session = SessionInfo(
        session_id=session_id,
        title="Day 18 Parity",
        pages=[seg_page],
        created_at="2026-12-22T00:00:00Z",
    )
    save_session(settings.sessions_dir, session)

    # Stage 2.5 -> fast model + MEDIA_RESOLUTION_HIGH + temp 0.0
    session, _ = asyncio.run(
        transcribe_session(session, user_id="u1", gateway=gateway, settings=settings)
    )

    # Stage 3 -> reasoning model + thinking_budget=1024 + temp 0.1
    session, _, gate3 = plan_session(session, user_id="u1", gateway=gateway, settings=settings)
    assert gate3.passed is True

    # Stage 4 -> reasoning model + thinking_budget=512 + temp 0.45 + HIGH + continuity
    session, _, _, _ = asyncio.run(
        synthesize_walkthrough(
            session,
            tone="friend",
            language="english",
            user_id="u1",
            gateway=gateway,
            settings=settings,
        )
    )

    # Stage 5 -> reasoning model + thinking_budget=1024 + temp 0.45 + HIGH
    answer_circle_question(
        session,
        AskRequest(page_number=1, selected_box=[350, 50, 650, 900], question="Explain simply"),
        user_id="u1",
        gateway=gateway,
        settings=settings,
    )

    by_schema = {}
    for call in recorded_calls:
        by_schema.setdefault(call["schema"], []).append(call)

    # Stage 2 assertions
    s2 = by_schema[PageLayoutDraft][0]
    assert s2["model"] == "gemini-2.5-flash"
    assert s2["temperature"] == 0.1
    assert s2["media_resolution"] == types.MediaResolution.MEDIA_RESOLUTION_HIGH
    assert s2["thinking_budget"] is None

    # Stage 2.5 assertions
    s25 = by_schema[TranscriptionDraft][0]
    assert s25["model"] == "gemini-2.5-flash"
    assert s25["temperature"] == 0.0
    assert s25["media_resolution"] == types.MediaResolution.MEDIA_RESOLUTION_HIGH
    assert s25["thinking_budget"] is None

    # Stage 3 assertions
    s3 = by_schema[PlanDraft][0]
    assert s3["model"] == "gemini-2.5-pro"
    assert s3["temperature"] == 0.1
    assert s3["thinking_budget"] == 1024

    # Stage 4 assertions (including cross-step narrative continuity on Beat 2!)
    s4_calls = by_schema[StepDraft]
    assert len(s4_calls) == 2
    for call in s4_calls:
        assert call["model"] == "gemini-2.5-pro"
        assert call["temperature"] == 0.45
        assert call["media_resolution"] == types.MediaResolution.MEDIA_RESOLUTION_HIGH
        assert call["thinking_budget"] == 512
    beat2_call = next(c for c in s4_calls if "Beat 2: Compute final x" in c["prompt"])
    assert "Previous Steps Covered" in beat2_call["prompt"]
    assert "Step 1: Read initial RHS — Moves into isolating x." in beat2_call["prompt"]

    # Stage 5 assertions
    s5 = by_schema[AskDraft][0]
    assert s5["model"] == "gemini-2.5-pro"
    assert s5["temperature"] == 0.45
    assert s5["media_resolution"] == types.MediaResolution.MEDIA_RESOLUTION_HIGH
    assert s5["thinking_budget"] == 1024


def test_day18_zero_thinking_budget_omits_thinking_config(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, reasoning_model="").model_copy(
        update={"stage3_thinking_budget": 0}
    )
    captured_configs: list[object] = []

    def fake_factory(_: str) -> object:
        class _FakeModels:
            @staticmethod
            def generate_content(**kwargs: object) -> object:
                captured_configs.append((kwargs["model"], kwargs["config"]))
                return SimpleNamespace(
                    parsed=PlanDraft(
                        topic_summary="T",
                        beats=[
                            TeachingBeat(
                                beat_number=1,
                                title="B1",
                                primary_block_ids=["P1_B1"],
                                pedagogical_goal="G",
                            ).model_dump()
                        ],
                    ),
                    text=None,
                    usage_metadata=_usage(),
                )

        return SimpleNamespace(models=_FakeModels())

    session = SessionInfo(
        session_id="s-zero",
        title="Zero budget",
        pages=[
            PageInfo(
                page_number=1,
                display_url="/static/sessions/s-zero/page_001_display.png",
                hires_path=_create_page_assets(settings, "s-zero", 1),
                width=600,
                height=600,
                sharpness_score=200.0,
                blocks=[
                    PageBlock(
                        block_id="P1_B1",
                        type="equation_block",
                        box=[50, 50, 200, 500],
                        spatial_anchor="top",
                        brief_content="x=1",
                    )
                ],
            )
        ],
        created_at="2026-12-22T00:00:00Z",
    )
    gateway = LLMGateway(settings, client_factory=fake_factory)
    plan_session(session, user_id="u1", gateway=gateway, settings=settings)
    model, cfg = captured_configs[0]
    assert model == "gemini-2.5-flash"  # empty reasoning model falls back to gemini_model
    assert cfg.thinking_config is None
