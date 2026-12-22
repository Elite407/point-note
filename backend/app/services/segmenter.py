import asyncio
from pathlib import Path

import numpy as np
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field

from app.config import Settings
from app.models.schemas import BlockType, PageInfo, SessionInfo, TokenUsage
from app.services.gates import (
    clamp_box,
    compute_ink_coverage,
    find_largest_uncovered_cluster,
    normalize_and_filter_blocks,
)
from app.services.gateway import LLMGateway
from app.services.session_store import save_session, session_dir_for

PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "segmenter_prompt.txt"


class RawDetectedBlock(BaseModel):
    """Unvalidated block candidate emitted by the layout segmentation model."""

    model_config = ConfigDict(str_strip_whitespace=True)

    type: BlockType
    box: list[int | float] = Field(min_length=4, max_length=4)
    brief_content: str = Field(min_length=1)
    needs_hires_read: bool = False


class PageLayoutDraft(BaseModel):
    """Raw Gemini layout response schema for Stage 2."""

    blocks: list[RawDetectedBlock] = Field(default_factory=list)


def _load_segmenter_prompt() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8").strip()


def _map_crop_box_to_page(
    crop_box: list[int | float],
    parent_box: list[int],
) -> list[int] | None:
    """Project a 0..1000 box detected inside a cropped region back to full-page 0..1000."""
    clamped = clamp_box(crop_box)
    if clamped is None:
        return None
    py1, px1, py2, px2 = parent_box
    ph = py2 - py1
    pw = px2 - px1
    cy1, cx1, cy2, cx2 = clamped
    mapped = [
        py1 + round((cy1 / 1000.0) * ph),
        px1 + round((cx1 / 1000.0) * pw),
        py1 + round((cy2 / 1000.0) * ph),
        px1 + round((cx2 / 1000.0) * pw),
    ]
    return clamp_box(mapped)


def _crop_display_region(img: Image.Image, norm_box: list[int]) -> Image.Image:
    ymin, xmin, ymax, xmax = norm_box
    left = min(max(0, img.width - 1), max(0, round(xmin * img.width / 1000.0)))
    top = min(max(0, img.height - 1), max(0, round(ymin * img.height / 1000.0)))
    right = min(img.width, max(left + 1, round(xmax * img.width / 1000.0)))
    bottom = min(img.height, max(top + 1, round(ymax * img.height / 1000.0)))
    return img.crop((left, top, right, bottom))


def segment_page(
    page: PageInfo,
    *,
    session_id: str,
    user_id: str,
    gateway: LLMGateway,
    settings: Settings,
    header_byok_key: str | None = None,
    max_rescans: int = 2,
    request_id: str | None = None,
) -> tuple[PageInfo, list[TokenUsage]]:
    """Run Stage 2 layout segmentation + Gate 2 Ink Coverage re-scan loop on one page."""
    s_dir = session_dir_for(settings.sessions_dir, session_id)
    display_path = s_dir / f"page_{page.page_number:03d}_display.png"
    mask_path = s_dir / f"page_{page.page_number:03d}_ink_mask.png"

    prompt = _load_segmenter_prompt()
    usages: list[TokenUsage] = []

    with Image.open(display_path) as raw_display, Image.open(mask_path) as raw_mask:
        display_img = raw_display.convert("RGB")
        ink_mask = np.array(raw_mask.convert("L"))

    try:
        draft, usage, _ = gateway.generate(
            user_id=user_id,
            session_id=session_id,
            stage="stage2_segment",
            contents=[prompt, display_img],
            header_byok_key=header_byok_key,
            response_schema=PageLayoutDraft,
            temperature=0.1,
            media_resolution="MEDIA_RESOLUTION_HIGH",
            request_id=request_id,
        )
        usages.append(usage)

        candidates: list[tuple[BlockType, list[int | float], str, bool]] = [
            (b.type, b.box, b.brief_content, b.needs_hires_read) for b in draft.blocks
        ]
        exempt_indices: set[int] = set()
        blocks = normalize_and_filter_blocks(candidates, page_number=page.page_number)
        coverage = compute_ink_coverage(ink_mask, [b.box for b in blocks])

        seen_clusters: set[tuple[int, int, int, int]] = set()
        for _ in range(max(0, max_rescans)):
            if coverage >= settings.min_ink_coverage:
                break
            cluster_box = find_largest_uncovered_cluster(ink_mask, [b.box for b in blocks])
            if cluster_box is None:
                break
            cluster_key = tuple(cluster_box)
            if cluster_key in seen_clusters:
                break
            seen_clusters.add(cluster_key)  # type: ignore[arg-type]

            cropped_img = _crop_display_region(display_img, cluster_box)
            try:
                rescan_prompt = (
                    f"{prompt}\n\nThis is a cropped sub-region that may contain missed margin "
                    "notes, annotations, or equations. Segment everything visible inside this crop."
                )
                rescan_draft, rescan_usage, _ = gateway.generate(
                    user_id=user_id,
                    session_id=session_id,
                    stage="stage2_rescan",
                    contents=[rescan_prompt, cropped_img],
                    header_byok_key=header_byok_key,
                    response_schema=PageLayoutDraft,
                    temperature=0.1,
                    media_resolution="MEDIA_RESOLUTION_HIGH",
                    request_id=request_id,
                )
                usages.append(rescan_usage)
            finally:
                cropped_img.close()

            for item in rescan_draft.blocks:
                projected = _map_crop_box_to_page(item.box, cluster_box)
                if projected is not None:
                    exempt_indices.add(len(candidates))
                    candidates.append(
                        (item.type, projected, item.brief_content, item.needs_hires_read)
                    )

            blocks = normalize_and_filter_blocks(
                candidates,
                page_number=page.page_number,
                exempt_min_area_indices=exempt_indices,
            )
            coverage = compute_ink_coverage(ink_mask, [b.box for b in blocks])
    finally:
        display_img.close()

    updated_page = page.model_copy(update={"blocks": blocks, "ink_coverage": coverage})
    return updated_page, usages


async def segment_session(
    session: SessionInfo,
    *,
    user_id: str,
    gateway: LLMGateway,
    settings: Settings,
    header_byok_key: str | None = None,
    max_concurrency: int = 4,
    request_id: str | None = None,
) -> tuple[SessionInfo, list[TokenUsage]]:
    """Run Stage 2 segmentation across all pages in parallel and persist session.json."""
    semaphore = asyncio.Semaphore(max(1, max_concurrency))

    async def _run_one(page: PageInfo) -> tuple[PageInfo, list[TokenUsage]]:
        async with semaphore:
            return await asyncio.to_thread(
                segment_page,
                page,
                session_id=session.session_id,
                user_id=user_id,
                gateway=gateway,
                settings=settings,
                header_byok_key=header_byok_key,
                request_id=request_id,
            )

    results = await asyncio.gather(*[_run_one(page) for page in session.pages])
    updated_pages = [item[0] for item in results]
    all_usages = [u for _, page_usages in results for u in page_usages]

    updated_session = session.model_copy(update={"pages": updated_pages})
    save_session(settings.sessions_dir, updated_session)
    return updated_session, all_usages
