import asyncio
from collections import defaultdict
from pathlib import Path

from PIL import Image
from pydantic import BaseModel, ConfigDict, Field

from app.config import Settings
from app.models.schemas import PageBlock, PageInfo, SessionInfo, TokenUsage
from app.services.gates import HIRES_REQUIRED_TYPES
from app.services.gateway import LLMGateway
from app.services.session_store import save_session, session_dir_for

PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "transcribe_prompt.txt"
HIRES_TRANSCRIBE_TYPES = HIRES_REQUIRED_TYPES
DEFAULT_CROP_PADDING_RATIO = 0.02


class TranscriptionDraft(BaseModel):
    """Structured verbatim transcription returned by Stage 2.5."""

    model_config = ConfigDict(str_strip_whitespace=True)

    exact_content: str = Field(min_length=1)


def _load_transcribe_prompt() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8").strip()


def should_transcribe_block(block: PageBlock) -> bool:
    """Return True if a PageBlock requires Stage 2.5 high-res micro-transcription."""
    return block.needs_hires_read or block.type in HIRES_TRANSCRIBE_TYPES


def crop_hires_region(
    img: Image.Image,
    norm_box: list[int],
    *,
    padding_ratio: float = DEFAULT_CROP_PADDING_RATIO,
) -> Image.Image:
    """Crop [ymin, xmin, ymax, xmax] (0..1000) from hires image with clamped padding."""
    ymin, xmin, ymax, xmax = norm_box
    pad_x = round(padding_ratio * img.width)
    pad_y = round(padding_ratio * img.height)

    left = min(max(0, img.width - 1), max(0, round(xmin * img.width / 1000.0) - pad_x))
    top = min(max(0, img.height - 1), max(0, round(ymin * img.height / 1000.0) - pad_y))
    right = min(img.width, max(left + 1, round(xmax * img.width / 1000.0) + pad_x))
    bottom = min(img.height, max(top + 1, round(ymax * img.height / 1000.0) + pad_y))
    return img.crop((left, top, right, bottom))


def _resolve_hires_path(sessions_dir: Path, session_id: str, page_number: int) -> Path:
    return session_dir_for(sessions_dir, session_id) / f"page_{page_number:03d}_hires.png"


def _transcribe_cropped(
    cropped: Image.Image,
    *,
    page_number: int,
    block: PageBlock,
    session_id: str,
    user_id: str,
    gateway: LLMGateway,
    header_byok_key: str | None = None,
    request_id: str | None = None,
) -> tuple[PageBlock, TokenUsage]:
    base_prompt = _load_transcribe_prompt()
    prompt = (
        f"{base_prompt}\n\n"
        f"Block ID: {block.block_id}\n"
        f"Region Type: {block.type}\n"
        f"Location: {block.spatial_anchor} (Page {page_number})\n"
        f"Layout Summary: {block.brief_content}"
    )
    try:
        draft, usage, _ = gateway.generate(
            user_id=user_id,
            session_id=session_id,
            stage="stage2_5_transcribe",
            contents=[prompt, cropped],
            header_byok_key=header_byok_key,
            response_schema=TranscriptionDraft,
            temperature=0.0,
            media_resolution="MEDIA_RESOLUTION_HIGH",
            request_id=request_id,
        )
    finally:
        cropped.close()

    updated_block = block.model_copy(update={"exact_content": draft.exact_content.strip()})
    return updated_block, usage


def transcribe_block(
    page: PageInfo,
    block: PageBlock,
    *,
    session_id: str,
    user_id: str,
    gateway: LLMGateway,
    settings: Settings | None = None,
    header_byok_key: str | None = None,
    padding_ratio: float = DEFAULT_CROP_PADDING_RATIO,
    request_id: str | None = None,
) -> tuple[PageBlock, TokenUsage]:
    """Run Stage 2.5 micro-transcription on one block cropped from hires.png."""
    hires_path = (
        _resolve_hires_path(settings.sessions_dir, session_id, page.page_number)
        if settings is not None
        else Path(page.hires_path)
    )
    with Image.open(hires_path) as raw_hires:
        hires_img = raw_hires.convert("RGB")
        try:
            cropped = crop_hires_region(hires_img, block.box, padding_ratio=padding_ratio)
        finally:
            hires_img.close()

    return _transcribe_cropped(
        cropped,
        page_number=page.page_number,
        block=block,
        session_id=session_id,
        user_id=user_id,
        gateway=gateway,
        header_byok_key=header_byok_key,
        request_id=request_id,
    )


async def transcribe_session(
    session: SessionInfo,
    *,
    user_id: str,
    gateway: LLMGateway,
    settings: Settings,
    header_byok_key: str | None = None,
    max_concurrency: int | None = None,
    request_id: str | None = None,
) -> tuple[SessionInfo, list[TokenUsage]]:
    """Run Stage 2.5 high-res micro-transcription across qualifying blocks in parallel."""
    grouped: dict[int, list[tuple[int, PageBlock]]] = defaultdict(list)
    for p_idx, page in enumerate(session.pages):
        for b_idx, block in enumerate(page.blocks):
            if should_transcribe_block(block):
                grouped[p_idx].append((b_idx, block))

    if not grouped:
        return session, []

    # Pre-crop each page's qualifying regions once and release the full-res RGB buffer
    # before dispatching parallel gateway requests.
    cropped_jobs: list[tuple[int, int, int, PageBlock, Image.Image]] = []
    for p_idx, block_entries in grouped.items():
        page = session.pages[p_idx]
        hires_path = _resolve_hires_path(
            settings.sessions_dir, session.session_id, page.page_number
        )
        with Image.open(hires_path) as raw_hires:
            hires_img = raw_hires.convert("RGB")
            try:
                for b_idx, block in block_entries:
                    crop = crop_hires_region(
                        hires_img,
                        block.box,
                        padding_ratio=DEFAULT_CROP_PADDING_RATIO,
                    )
                    cropped_jobs.append((p_idx, b_idx, page.page_number, block, crop))
            finally:
                hires_img.close()

    concurrency = max(1, max_concurrency or settings.max_llm_concurrent)
    semaphore = asyncio.Semaphore(concurrency)

    async def _run_one(
        p_idx: int,
        b_idx: int,
        page_number: int,
        block: PageBlock,
        cropped: Image.Image,
    ) -> tuple[int, int, PageBlock, TokenUsage]:
        async with semaphore:
            updated_block, usage = await asyncio.to_thread(
                _transcribe_cropped,
                cropped,
                page_number=page_number,
                block=block,
                session_id=session.session_id,
                user_id=user_id,
                gateway=gateway,
                header_byok_key=header_byok_key,
                request_id=request_id,
            )
            return p_idx, b_idx, updated_block, usage

    results = await asyncio.gather(
        *[
            _run_one(p_idx, b_idx, page_num, block, crop)
            for p_idx, b_idx, page_num, block, crop in cropped_jobs
        ]
    )

    pages_copy = [
        page.model_copy(update={"blocks": list(page.blocks)}) for page in session.pages
    ]
    usages: list[TokenUsage] = []
    for p_idx, b_idx, updated_block, usage in results:
        pages_copy[p_idx].blocks[b_idx] = updated_block
        usages.append(usage)

    updated_session = session.model_copy(update={"pages": pages_copy})
    save_session(settings.sessions_dir, updated_session)
    return updated_session, usages
