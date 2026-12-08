import asyncio
from pathlib import Path

from PIL import Image
from pydantic import BaseModel, Field

from app.config import Settings
from app.models.schemas import BlockType, PageBlock, PageInfo, SessionInfo, TokenUsage
from app.services.gateway import LLMGateway
from app.services.session_store import save_session

PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "transcribe_prompt.txt"
HIRES_TRANSCRIBE_TYPES: set[BlockType] = {
    "table",
    "matrix",
    "equation_block",
    "derivation_step",
}
DEFAULT_CROP_PADDING_RATIO = 0.02


class TranscriptionDraft(BaseModel):
    """Structured verbatim transcription returned by Stage 2.5."""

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

    left = max(0, round(xmin * img.width / 1000.0) - pad_x)
    top = max(0, round(ymin * img.height / 1000.0) - pad_y)
    right = min(img.width, max(left + 1, round(xmax * img.width / 1000.0) + pad_x))
    bottom = min(img.height, max(top + 1, round(ymax * img.height / 1000.0) + pad_y))
    return img.crop((left, top, right, bottom))


def transcribe_block(
    page: PageInfo,
    block: PageBlock,
    *,
    session_id: str,
    user_id: str,
    gateway: LLMGateway,
    header_byok_key: str | None = None,
    padding_ratio: float = DEFAULT_CROP_PADDING_RATIO,
) -> tuple[PageBlock, TokenUsage]:
    """Run Stage 2.5 micro-transcription on one block cropped from hires.png."""
    with Image.open(page.hires_path) as raw_hires:
        hires_img = raw_hires.convert("RGB")
    cropped = crop_hires_region(hires_img, block.box, padding_ratio=padding_ratio)

    base_prompt = _load_transcribe_prompt()
    prompt = (
        f"{base_prompt}\n\n"
        f"Block ID: {block.block_id}\n"
        f"Region Type: {block.type}\n"
        f"Location: {block.spatial_anchor} (Page {page.page_number})\n"
        f"Layout Summary: {block.brief_content}"
    )

    draft, usage, _ = gateway.generate(
        user_id=user_id,
        session_id=session_id,
        stage="stage2_5_transcribe",
        contents=[prompt, cropped],
        header_byok_key=header_byok_key,
        response_schema=TranscriptionDraft,
        temperature=0.0,
    )
    updated_block = block.model_copy(update={"exact_content": draft.exact_content.strip()})
    return updated_block, usage


async def transcribe_session(
    session: SessionInfo,
    *,
    user_id: str,
    gateway: LLMGateway,
    settings: Settings,
    header_byok_key: str | None = None,
    max_concurrency: int | None = None,
) -> tuple[SessionInfo, list[TokenUsage]]:
    """Run Stage 2.5 high-res micro-transcription across qualifying blocks in parallel."""
    targets: list[tuple[int, int, PageInfo, PageBlock]] = []
    for p_idx, page in enumerate(session.pages):
        for b_idx, block in enumerate(page.blocks):
            if should_transcribe_block(block):
                targets.append((p_idx, b_idx, page, block))

    if not targets:
        return session, []

    concurrency = max(1, max_concurrency or settings.max_llm_concurrent)
    semaphore = asyncio.Semaphore(concurrency)

    async def _run_one(
        p_idx: int,
        b_idx: int,
        page: PageInfo,
        block: PageBlock,
    ) -> tuple[int, int, PageBlock, TokenUsage]:
        async with semaphore:
            updated_block, usage = await asyncio.to_thread(
                transcribe_block,
                page,
                block,
                session_id=session.session_id,
                user_id=user_id,
                gateway=gateway,
                header_byok_key=header_byok_key,
            )
            return p_idx, b_idx, updated_block, usage

    results = await asyncio.gather(
        *[_run_one(p_idx, b_idx, page, block) for p_idx, b_idx, page, block in targets]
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
