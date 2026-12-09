import asyncio
from pathlib import Path
from types import SimpleNamespace

from cryptography.fernet import Fernet
from PIL import Image, ImageDraw

from app.config import Settings
from app.models.schemas import PageBlock, PageInfo, SessionInfo
from app.services.gateway import LLMGateway
from app.services.session_store import load_session
from app.services.transcriber import (
    TranscriptionDraft,
    crop_hires_region,
    should_transcribe_block,
    transcribe_session,
)


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        gemini_api_key="dummy-platform-key-9999",
        byok_encryption_key=Fernet.generate_key().decode("utf-8"),
        data_dir=tmp_path / "data",
        sessions_dir=tmp_path / "data" / "sessions",
        db_path=tmp_path / "data" / "app.db",
    )


def _create_hires_page(settings: Settings, session_id: str, blocks: list[PageBlock]) -> PageInfo:
    s_dir = settings.sessions_dir / session_id
    s_dir.mkdir(parents=True, exist_ok=True)
    hires_img = Image.new("RGB", (2000, 2000), (255, 255, 255))
    draw = ImageDraw.Draw(hires_img)
    draw.rectangle([200, 1400, 1600, 1900], outline=(10, 10, 10), width=6)

    hires_path = s_dir / "page_001_hires.png"
    hires_img.save(hires_path)
    hires_img.resize((1000, 1000)).save(s_dir / "page_001_display.png")

    return PageInfo(
        page_number=1,
        display_url=f"/static/sessions/{session_id}/page_001_display.png",
        hires_path=str(hires_path),
        width=1000,
        height=1000,
        sharpness_score=900.0,
        blocks=blocks,
    )


def test_crop_hires_region_padding_and_clamping() -> None:
    img = Image.new("RGB", (1000, 1000), (255, 255, 255))
    # Edge box [0, 0, 100, 100] -> +2% (20px) clamped on top/left, expanded on right/bottom
    edge_crop = crop_hires_region(img, [0, 0, 100, 100], padding_ratio=0.02)
    assert edge_crop.size == (120, 120)

    # Interior box [400, 300, 500, 600] -> +20px all around
    mid_crop = crop_hires_region(img, [400, 300, 500, 600], padding_ratio=0.02)
    assert mid_crop.size == (340, 140)


def test_should_transcribe_block_filters_prose_vs_math() -> None:
    title_block = PageBlock(
        block_id="P1_B1",
        type="title",
        box=[20, 50, 90, 600],
        spatial_anchor="top-center",
        brief_content="Lecture 4: Dual Simplex",
        needs_hires_read=False,
    )
    table_block = PageBlock(
        block_id="P1_B2",
        type="table",
        box=[700, 100, 950, 800],
        spatial_anchor="bottom-center",
        brief_content="Simplex tableau",
        needs_hires_read=False,
    )
    matrix_block = PageBlock(
        block_id="P1_B3",
        type="matrix",
        box=[100, 100, 300, 400],
        spatial_anchor="top-left",
        brief_content="Matrix A",
        needs_hires_read=False,
    )
    eq_block = PageBlock(
        block_id="P1_B4",
        type="equation_block",
        box=[320, 100, 400, 600],
        spatial_anchor="middle-center",
        brief_content="x_1 + 2x_2 = 3",
        needs_hires_read=False,
    )
    deriv_block = PageBlock(
        block_id="P1_B5",
        type="derivation_step",
        box=[420, 100, 500, 600],
        spatial_anchor="middle-center",
        brief_content="Step 1 derivation",
        needs_hires_read=False,
    )
    unflagged_diagram = PageBlock(
        block_id="P1_B6",
        type="diagram",
        box=[200, 100, 500, 700],
        spatial_anchor="middle-center",
        brief_content="Plain block diagram",
        needs_hires_read=False,
    )
    flagged_diagram = PageBlock(
        block_id="P1_B7",
        type="diagram",
        box=[200, 100, 500, 700],
        spatial_anchor="middle-center",
        brief_content="Labeled graph with tiny numbers",
        needs_hires_read=True,
    )
    assert should_transcribe_block(title_block) is False
    assert should_transcribe_block(table_block) is True
    assert should_transcribe_block(matrix_block) is True
    assert should_transcribe_block(eq_block) is True
    assert should_transcribe_block(deriv_block) is True
    assert should_transcribe_block(unflagged_diagram) is False
    assert should_transcribe_block(flagged_diagram) is True


def test_transcribe_session_skips_prose_only_pages(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    blocks = [
        PageBlock(
            block_id="P1_B1",
            type="title",
            box=[50, 50, 150, 800],
            spatial_anchor="top-center",
            brief_content="Introduction slide",
            needs_hires_read=False,
        )
    ]
    page = _create_hires_page(settings, "sess-prose", blocks)
    session = SessionInfo(
        session_id="sess-prose",
        title="Prose Slide",
        pages=[page],
        created_at="2026-12-08T16:00:00Z",
    )

    call_count = 0

    def fake_factory(_: str) -> object:
        nonlocal call_count
        call_count += 1
        return SimpleNamespace(models=SimpleNamespace())

    gateway = LLMGateway(settings, client_factory=fake_factory)
    updated, usages = asyncio.run(
        transcribe_session(session, user_id="student-1", gateway=gateway, settings=settings)
    )
    assert call_count == 0
    assert usages == []
    assert updated.pages[0].blocks[0].exact_content is None


def test_transcribe_session_populates_exact_content_and_persists(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    blocks = [
        PageBlock(
            block_id="P1_B1",
            type="title",
            box=[40, 60, 120, 600],
            spatial_anchor="top-center",
            brief_content="Dual Simplex Example",
            needs_hires_read=False,
        ),
        PageBlock(
            block_id="P1_B2",
            type="table",
            box=[700, 100, 950, 800],
            spatial_anchor="bottom-center",
            brief_content="Initial tableau",
            needs_hires_read=True,
        ),
        PageBlock(
            block_id="P1_B3",
            type="equation_block",
            box=[200, 100, 320, 700],
            spatial_anchor="top-center",
            brief_content="Constraint flip",
            needs_hires_read=False,
        ),
    ]
    page = _create_hires_page(settings, "sess-math", blocks)
    session = SessionInfo(
        session_id="sess-math",
        title="Dual Simplex",
        pages=[page],
        created_at="2026-12-08T16:00:00Z",
    )

    seen_prompts: list[str] = []
    seen_sizes: list[tuple[int, int]] = []

    def fake_factory(_: str) -> object:
        class _FakeModels:
            @staticmethod
            def generate_content(**kwargs: object) -> object:
                prompt_text = str(kwargs["contents"][0])
                crop_img = kwargs["contents"][1]
                seen_prompts.append(prompt_text)
                seen_sizes.append(crop_img.size)
                if "P1_B2" in prompt_text:
                    text_out = "| y_B | y_0 |\n| s_1 | -3 |\n| s_2 | -2 |"
                else:
                    text_out = "-x_1 - 2x_2 + s_1 = -3"
                return SimpleNamespace(
                    parsed=TranscriptionDraft(exact_content=text_out),
                    text=None,
                    usage_metadata=SimpleNamespace(
                        prompt_token_count=400,
                        candidates_token_count=80,
                        cached_content_token_count=0,
                        total_token_count=480,
                    ),
                )

        return SimpleNamespace(models=_FakeModels())

    gateway = LLMGateway(settings, client_factory=fake_factory)
    updated, usages = asyncio.run(
        transcribe_session(session, user_id="student-1", gateway=gateway, settings=settings)
    )

    assert len(usages) == 2
    assert len(seen_prompts) == 2
    # Verify crops are scaled from 2000x2000 hires.png (not 1000x1000 display.png).
    assert any(w > 1200 for w, _ in seen_sizes)
    assert updated.pages[0].blocks[0].exact_content is None
    assert "-3" in (updated.pages[0].blocks[1].exact_content or "")
    assert "-x_1 - 2x_2 + s_1 = -3" == updated.pages[0].blocks[2].exact_content

    persisted = load_session(settings.sessions_dir, "sess-math")
    assert persisted.pages[0].blocks[1].exact_content is not None
