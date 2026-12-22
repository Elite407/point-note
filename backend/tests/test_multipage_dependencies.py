import asyncio
from pathlib import Path
from types import SimpleNamespace

from cryptography.fernet import Fernet
from PIL import Image

from app.config import Settings
from app.models.schemas import PageBlock, PageInfo, SessionInfo
from app.services.gateway import LLMGateway
from app.services.planner import PlanDraft, plan_session
from app.services.session_store import save_session, session_dir_for
from app.services.synthesizer import StepDraft, synthesize_walkthrough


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


def _write_blank_page(settings: Settings, session_id: str, page_num: int, size=(800, 1000)) -> str:
    s_dir = session_dir_for(settings.sessions_dir, session_id)
    s_dir.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, (255, 255, 255))
    disp = s_dir / f"page_{page_num:03d}_display.png"
    hires = s_dir / f"page_{page_num:03d}_hires.png"
    img.save(disp)
    img.save(hires)
    img.close()
    return str(hires)


def _usage() -> SimpleNamespace:
    return SimpleNamespace(
        prompt_token_count=120,
        candidates_token_count=45,
        cached_content_token_count=0,
        total_token_count=165,
    )


def test_dual_simplex_two_page_cross_page_dependency_refs(tmp_path: Path) -> None:
    """Page 2 step referencing Page 1 bottom-center table must keep dependency_boxes same-page."""
    settings = _make_settings(tmp_path)
    session_id = "dual_simplex_2p"
    h1 = _write_blank_page(settings, session_id, 1)
    h2 = _write_blank_page(settings, session_id, 2)

    p1_blocks = [
        PageBlock(
            block_id="P1_B1",
            type="problem_statement",
            box=[40, 60, 220, 920],
            spatial_anchor="top-center",
            brief_content="Minimize Z = 3x1 + 2x2 subject to -x1 - x2 <= -4",
        ),
        PageBlock(
            block_id="P1_B2",
            type="table",
            box=[620, 80, 920, 920],
            spatial_anchor="bottom-center",
            brief_content="Initial Dual Simplex tableau with RHS -4 and Zj-Cj row",
            exact_content="| RHS | -4 | s1 | 1 |",
            needs_hires_read=True,
        ),
    ]
    p2_blocks = [
        PageBlock(
            block_id="P2_B1",
            type="table",
            box=[120, 80, 460, 920],
            spatial_anchor="upper-center",
            brief_content="Iteration 2 tableau after pivoting on row s1 column x1",
            exact_content="| RHS | 4 | x1 | 1 |",
            needs_hires_read=True,
        ),
    ]
    session = SessionInfo(
        session_id=session_id,
        title="Dual Simplex 2-Page Notes",
        pages=[
            PageInfo(
                page_number=1,
                display_url=f"/static/sessions/{session_id}/page_001_display.png",
                hires_path=h1,
                width=800,
                height=1000,
                sharpness_score=210.0,
                ink_coverage=0.93,
                blocks=p1_blocks,
            ),
            PageInfo(
                page_number=2,
                display_url=f"/static/sessions/{session_id}/page_002_display.png",
                hires_path=h2,
                width=800,
                height=1000,
                sharpness_score=195.0,
                ink_coverage=0.91,
                blocks=p2_blocks,
            ),
        ],
        created_at="2026-12-22T00:00:00Z",
    )
    save_session(settings.sessions_dir, session)

    def fake_factory(_: str) -> object:
        class _FakeModels:
            @staticmethod
            def generate_content(**kwargs: object) -> object:
                schema = kwargs["config"].response_schema
                if schema is PlanDraft:
                    return SimpleNamespace(
                        parsed=PlanDraft(
                            topic_summary="Dual Simplex pivoting",
                            beats=[
                                {
                                    "beat_number": 1,
                                    "title": "Set up initial tableau",
                                    "primary_block_ids": ["P1_B1", "P1_B2"],
                                    "dependency_block_ids": [],
                                    "pedagogical_goal": "Identify RHS -4 leaving row.",
                                },
                                {
                                    "beat_number": 2,
                                    "title": "Compute pivoted iteration 2",
                                    "primary_block_ids": ["P2_B1"],
                                    "dependency_block_ids": ["P1_B2"],
                                    "pedagogical_goal": "Show how row s1 updates RHS to 4.",
                                },
                            ],
                        ),
                        text=None,
                        usage_metadata=_usage(),
                    )
                prompt_text = str(kwargs["contents"][0])
                if "Set up initial tableau" in prompt_text:
                    return SimpleNamespace(
                        parsed=StepDraft(
                            title="Set up initial tableau",
                            spatial_cue="Page 1 (bottom-center)",
                            visual_callout="RHS shows -4",
                            explanation="Start from Page 1's problem and table with RHS -4.",
                            why_this_matters="Flags the infeasible row.",
                        ),
                        text=None,
                        usage_metadata=_usage(),
                    )
                return SimpleNamespace(
                    parsed=StepDraft(
                        title="Compute pivoted iteration 2",
                        spatial_cue="Page 2 (upper-center)",
                        visual_callout="RHS flips from -4 to 4",
                        explanation="We pivoted row s1 from Page 1's table so RHS becomes 4.",
                        why_this_matters="Restores primal feasibility.",
                    ),
                    text=None,
                    usage_metadata=_usage(),
                )

        return SimpleNamespace(models=_FakeModels())

    gateway = LLMGateway(settings, client_factory=fake_factory)
    planned, _, gate3 = plan_session(session, user_id="u1", gateway=gateway, settings=settings)
    assert gate3.passed is True

    _, variant, _, _ = asyncio.run(
        synthesize_walkthrough(
            planned,
            tone="friend",
            language="english",
            user_id="u1",
            gateway=gateway,
            settings=settings,
        )
    )
    step2 = variant.steps[1]
    assert step2.page_number == 2
    assert step2.dependency_boxes == []  # strictly same-page only
    assert len(step2.dependency_refs) == 1
    assert step2.dependency_refs[0].page_number == 1
    assert step2.dependency_refs[0].block_id == "P1_B2"
    assert step2.dependency_refs[0].label == "Page 1 (bottom-center)"


def test_eight_slide_deck_separates_cross_page_and_same_page_dependencies(tmp_path: Path) -> None:
    """Slide 7 citing Slides 2, 5, and Slide 7 keeps only Slide 7 in dependency_boxes."""
    settings = _make_settings(tmp_path)
    session_id = "lecture_deck_8p"

    pages: list[PageInfo] = []
    for num in range(1, 9):
        hires = _write_blank_page(settings, session_id, num, size=(1280, 720))
        blocks = [
            PageBlock(
                block_id=f"P{num}_B1",
                type="equation_block" if num in (2, 5, 7) else "title",
                box=[120, 100, 320, 900],
                spatial_anchor="top-center" if num != 5 else "center",
                brief_content=f"Slide {num} equation RHS = {num}",
            )
        ]
        if num == 7:
            blocks.append(
                PageBlock(
                    block_id="P7_B2",
                    type="derivation_step",
                    box=[520, 100, 820, 900],
                    spatial_anchor="bottom-center",
                    brief_content="Substitute Slide 2 (2) and Slide 5 (5) into Slide 7 -> 7",
                )
            )
        pages.append(
            PageInfo(
                page_number=num,
                display_url=f"/static/sessions/{session_id}/page_{num:03d}_display.png",
                hires_path=hires,
                width=1280,
                height=720,
                sharpness_score=300.0,
                ink_coverage=0.96,
                blocks=blocks,
            )
        )

    session = SessionInfo(
        session_id=session_id,
        title="8-Slide Lecture PPTX",
        pages=pages,
        created_at="2026-12-22T00:00:00Z",
    )
    save_session(settings.sessions_dir, session)

    def fake_factory(_: str) -> object:
        class _FakeModels:
            @staticmethod
            def generate_content(**kwargs: object) -> object:
                schema = kwargs["config"].response_schema
                if schema is PlanDraft:
                    beats = [
                        {
                            "beat_number": 1,
                            "title": "Definitions on Slides 1-2",
                            "primary_block_ids": ["P2_B1"],
                            "dependency_block_ids": [],
                            "pedagogical_goal": "Introduce base constant 2.",
                        },
                        {
                            "beat_number": 2,
                            "title": "Lemma on Slide 5",
                            "primary_block_ids": ["P5_B1"],
                            "dependency_block_ids": ["P2_B1"],
                            "pedagogical_goal": "Introduce constant 5.",
                        },
                        {
                            "beat_number": 3,
                            "title": "State Slide 7 equation",
                            "primary_block_ids": ["P7_B1"],
                            "dependency_block_ids": [],
                            "pedagogical_goal": "Introduce Slide 7 base equation.",
                        },
                        {
                            "beat_number": 4,
                            "title": "Final proof on Slide 7",
                            "primary_block_ids": ["P7_B2"],
                            "dependency_block_ids": ["P2_B1", "P5_B1", "P7_B1"],
                            "pedagogical_goal": "Combine Slides 2, 5, and 7.",
                        },
                    ]
                    return SimpleNamespace(
                        parsed=PlanDraft(topic_summary="8-slide proof", beats=beats),
                        text=None,
                        usage_metadata=_usage(),
                    )
                prompt_text = str(kwargs["contents"][0])
                if "Final proof on Slide 7" in prompt_text:
                    explanation = (
                        "Using 2, 5, and 7 from the verified equations gives the result."
                    )
                else:
                    explanation = "Follow this verified slide equation step carefully."
                return SimpleNamespace(
                    parsed=StepDraft(
                        title="Step",
                        spatial_cue="Slide",
                        visual_callout="Key equation",
                        explanation=explanation,
                        why_this_matters="Links the whole deck.",
                    ),
                    text=None,
                    usage_metadata=_usage(),
                )

        return SimpleNamespace(models=_FakeModels())

    gateway = LLMGateway(settings, client_factory=fake_factory)
    planned, _, gate3 = plan_session(session, user_id="u1", gateway=gateway, settings=settings)
    assert gate3.passed is True

    _, variant, _, _ = asyncio.run(
        synthesize_walkthrough(
            planned,
            tone="friend",
            language="english",
            user_id="u1",
            gateway=gateway,
            settings=settings,
        )
    )
    final_step = variant.steps[3]
    assert final_step.page_number == 7
    assert final_step.dependency_boxes == [[120, 100, 320, 900]]  # Slide 7's P7_B1 only
    ref_pages = {ref.page_number for ref in final_step.dependency_refs}
    assert ref_pages == {2, 5, 7}
