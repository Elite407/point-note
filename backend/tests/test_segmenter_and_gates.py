import asyncio
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from cryptography.fernet import Fernet
from PIL import Image, ImageDraw

from app.config import Settings
from app.models.schemas import PageInfo, SessionInfo
from app.services.gates import (
    clamp_box,
    compute_ink_coverage,
    compute_iou,
    compute_spatial_anchor,
    find_largest_uncovered_cluster,
    normalize_and_filter_blocks,
)
from app.services.gateway import LLMGateway
from app.services.segmenter import (
    PageLayoutDraft,
    RawDetectedBlock,
    _crop_display_region,
    segment_page,
    segment_session,
)
from app.services.session_store import load_session, session_dir_for


def _make_settings(tmp_path: Path, *, min_ink_coverage: float = 0.85) -> Settings:
    return Settings(
        gemini_api_key="dummy-platform-key-9999",
        byok_encryption_key=Fernet.generate_key().decode("utf-8"),
        min_ink_coverage=min_ink_coverage,
        data_dir=tmp_path / "data",
        sessions_dir=tmp_path / "data" / "sessions",
        db_path=tmp_path / "data" / "app.db",
    )


def _create_two_region_page(settings: Settings, session_id: str, page_num: int = 1) -> PageInfo:
    s_dir = settings.sessions_dir / session_id
    s_dir.mkdir(parents=True, exist_ok=True)
    width, height = 1000, 1000

    display_img = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(display_img)
    # Top block (y: 100..250, x: 100..700)
    draw.rectangle([100, 100, 700, 250], outline=(10, 10, 10), width=12)
    # Bottom missed block (y: 700..860, x: 150..800)
    draw.rectangle([150, 700, 800, 860], outline=(10, 10, 10), width=12)

    mask_img = Image.new("L", (width, height), 0)
    mask_draw = ImageDraw.Draw(mask_img)
    mask_draw.rectangle([100, 100, 700, 250], outline=255, width=12)
    mask_draw.rectangle([150, 700, 800, 860], outline=255, width=12)

    display_path = s_dir / f"page_{page_num:03d}_display.png"
    hires_path = s_dir / f"page_{page_num:03d}_hires.png"
    mask_path = s_dir / f"page_{page_num:03d}_ink_mask.png"

    display_img.save(display_path)
    display_img.save(hires_path)
    mask_img.save(mask_path)

    return PageInfo(
        page_number=page_num,
        display_url=f"/static/sessions/{session_id}/page_{page_num:03d}_display.png",
        hires_path=str(hires_path),
        width=width,
        height=height,
        sharpness_score=950.0,
        is_blurry=False,
    )


def test_geometry_and_spatial_anchors() -> None:
    assert clamp_box([-10, 20, 1020, 800]) == [0, 20, 1000, 800]
    assert clamp_box([500, 10, 500, 90]) is None
    assert compute_iou([0, 0, 100, 100], [0, 0, 100, 100]) == 1.0
    assert compute_iou([0, 0, 100, 100], [200, 200, 300, 300]) == 0.0

    assert compute_spatial_anchor([50, 50, 200, 200]) == "top-left"
    assert compute_spatial_anchor([50, 400, 200, 600]) == "top-center"
    assert compute_spatial_anchor([50, 750, 200, 950]) == "top-right"
    assert compute_spatial_anchor([400, 50, 600, 200]) == "middle-left"
    assert compute_spatial_anchor([400, 400, 600, 600]) == "middle-center"
    assert compute_spatial_anchor([400, 750, 600, 950]) == "middle-right"
    assert compute_spatial_anchor([750, 50, 950, 200]) == "bottom-left"
    assert compute_spatial_anchor([750, 400, 950, 600]) == "bottom-center"
    assert compute_spatial_anchor([750, 750, 950, 950]) == "bottom-right"


def test_normalize_and_filter_blocks_nms_and_ordering() -> None:
    raw = [
        ("derivation_step", [705, 55, 945, 895], "Smaller duplicate first", False),
        ("table", [700, 50, 950, 900], "Simplex tableau", False),
        ("margin_note", [10, 10, 15, 20], "Tiny dust", False),  # < 0.5% area -> dropped
        ("problem_statement", [40.2, 60.4, 240.1, 780.9], "Minimize objective", False),
        ("matrix", [300, 50, 480, 450], "Coefficient matrix", False),
        ("equation_block", [500, 50, 620, 600], "Dual equation", False),
    ]
    blocks = normalize_and_filter_blocks(raw, page_number=1)
    assert [b.block_id for b in blocks] == ["P1_B1", "P1_B2", "P1_B3", "P1_B4"]
    assert blocks[0].type == "problem_statement"
    assert blocks[0].box == [40, 60, 240, 781]
    assert blocks[1].type == "matrix" and blocks[1].needs_hires_read is True
    assert blocks[2].type == "equation_block" and blocks[2].needs_hires_read is True
    assert blocks[3].type == "table" and blocks[3].needs_hires_read is True


def test_session_dir_for_blocks_windows_drive_and_traversal(tmp_path: Path) -> None:
    for bad_id in ("", ".", "..", "a/b", "a\\b", "C:evil", "D:foo", "sess:stream", "bad\x00id"):
        with pytest.raises(ValueError):
            session_dir_for(tmp_path, bad_id)
    assert session_dir_for(tmp_path, "valid_sess-123") == tmp_path / "valid_sess-123"


def test_edge_crop_near_bounds_stays_non_empty() -> None:
    img = Image.new("RGB", (400, 400), (255, 255, 255))
    edge_crop = _crop_display_region(img, [999, 999, 1000, 1000])
    assert edge_crop.width >= 1 and edge_crop.height >= 1


def test_ink_coverage_and_uncovered_cluster() -> None:
    mask = np.zeros((1000, 1000), dtype=np.uint8)
    mask[100:250, 100:700] = 255
    mask[700:860, 150:800] = 255

    assert compute_ink_coverage(np.zeros((100, 100), dtype=np.uint8), []) == 1.0
    partial = compute_ink_coverage(mask, [[90, 90, 260, 710]])
    assert 0.40 <= partial <= 0.55

    cluster = find_largest_uncovered_cluster(mask, [[90, 90, 260, 710]])
    assert cluster is not None
    assert cluster[0] <= 700 and cluster[2] >= 860

    full = compute_ink_coverage(mask, [[90, 90, 260, 710], cluster])
    assert full == 1.0


def test_segment_page_triggers_rescan_when_ink_missed(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, min_ink_coverage=0.85)
    page = _create_two_region_page(settings, "sess-seg", page_num=1)

    call_stages: list[str] = []

    def fake_client_factory(_: str) -> object:
        class _FakeModels:
            @staticmethod
            def generate_content(**kwargs: object) -> object:
                contents = kwargs["contents"]
                prompt_text = contents[0]
                if "cropped sub-region" in prompt_text:
                    call_stages.append("rescan")
                    draft = PageLayoutDraft(
                        blocks=[
                            RawDetectedBlock(
                                type="table",
                                box=[10, 10, 990, 990],
                                brief_content="Recovered bottom table",
                                needs_hires_read=True,
                            )
                        ]
                    )
                else:
                    call_stages.append("initial")
                    draft = PageLayoutDraft(
                        blocks=[
                            RawDetectedBlock(
                                type="problem_statement",
                                box=[90, 90, 260, 710],
                                brief_content="Top problem statement",
                                needs_hires_read=False,
                            )
                        ]
                    )
                return SimpleNamespace(
                    parsed=draft,
                    text=None,
                    usage_metadata=SimpleNamespace(
                        prompt_token_count=800,
                        candidates_token_count=150,
                        cached_content_token_count=0,
                        total_token_count=950,
                    ),
                )

        return SimpleNamespace(models=_FakeModels())

    gateway = LLMGateway(settings, client_factory=fake_client_factory)
    updated_page, usages = segment_page(
        page,
        session_id="sess-seg",
        user_id="student-1",
        gateway=gateway,
        settings=settings,
    )
    assert call_stages == ["initial", "rescan"]
    assert len(usages) == 2
    assert len(updated_page.blocks) == 2
    assert updated_page.ink_coverage >= 0.95
    assert updated_page.blocks[1].type == "table"
    # Verify projected rescan box landed inside the bottom region (y >= 650, x >= 100)
    assert updated_page.blocks[1].box[0] >= 650
    assert updated_page.blocks[1].box[2] >= 850


@pytest.mark.parametrize("pages_count", [2])
def test_segment_session_persists_blocks_in_parallel(tmp_path: Path, pages_count: int) -> None:
    settings = _make_settings(tmp_path, min_ink_coverage=0.85)
    pages = [
        _create_two_region_page(settings, "sess-multi", page_num=i)
        for i in range(1, pages_count + 1)
    ]
    session = SessionInfo(
        session_id="sess-multi",
        title="Multi-Page Notes",
        pages=pages,
        created_at="2026-12-08T15:00:00Z",
    )

    def fake_client_factory(_: str) -> object:
        class _FakeModels:
            @staticmethod
            def generate_content(**kwargs: object) -> object:
                draft = PageLayoutDraft(
                    blocks=[
                        RawDetectedBlock(
                            type="problem_statement",
                            box=[90, 90, 260, 710],
                            brief_content="Top block",
                        ),
                        RawDetectedBlock(
                            type="table",
                            box=[690, 140, 870, 810],
                            brief_content="Bottom block",
                            needs_hires_read=True,
                        ),
                    ]
                )
                return SimpleNamespace(
                    parsed=draft,
                    text=None,
                    usage_metadata=SimpleNamespace(
                        prompt_token_count=600,
                        candidates_token_count=120,
                        cached_content_token_count=0,
                        total_token_count=720,
                    ),
                )

        return SimpleNamespace(models=_FakeModels())

    gateway = LLMGateway(settings, client_factory=fake_client_factory)
    updated_session, usages = asyncio.run(
        segment_session(session, user_id="student-1", gateway=gateway, settings=settings)
    )
    assert len(usages) == 2
    assert all(p.ink_coverage == 1.0 for p in updated_session.pages)
    assert updated_session.pages[1].blocks[0].block_id == "P2_B1"

    loaded = load_session(settings.sessions_dir, "sess-multi")
    assert len(loaded.pages[0].blocks) == 2
