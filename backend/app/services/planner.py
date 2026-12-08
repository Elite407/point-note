import json
from pathlib import Path
from typing import Any

from PIL import Image
from pydantic import BaseModel, Field

from app.config import Settings
from app.models.schemas import PageInfo, SessionInfo, TeachingBeat, TokenUsage
from app.services.gates import Gate3Report, GateValidationError, validate_teaching_beats
from app.services.gateway import LLMGateway
from app.services.session_store import save_session, session_dir_for

PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "planner_prompt.txt"
VISUAL_THUMBNAIL_TYPES = {"diagram", "arrow_annotation"}


class PlanDraft(BaseModel):
    """Structured Stage 3 Cross-Page Dependency DAG and TeachingBeat output."""

    topic_summary: str = Field(min_length=1)
    beats: list[TeachingBeat] = Field(min_length=1)


def _load_planner_prompt() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8").strip()


def _serialize_registry(pages: list[PageInfo]) -> str:
    payload = []
    for page in pages:
        payload.append(
            {
                "page_number": page.page_number,
                "blocks": [
                    {
                        "block_id": b.block_id,
                        "type": b.type,
                        "spatial_anchor": b.spatial_anchor,
                        "brief_content": b.brief_content,
                        "exact_content": b.exact_content,
                    }
                    for b in page.blocks
                ],
            }
        )
    return json.dumps(payload, indent=2)


def _collect_visual_thumbnails(
    session: SessionInfo,
    settings: Settings,
) -> list[Image.Image]:
    """Attach display thumbnails only when diagram or arrow_annotation blocks exist."""
    thumbnails: list[Image.Image] = []
    s_dir = session_dir_for(settings.sessions_dir, session.session_id)
    for page in session.pages:
        if any(block.type in VISUAL_THUMBNAIL_TYPES for block in page.blocks):
            display_path = s_dir / f"page_{page.page_number:03d}_display.png"
            if display_path.exists():
                with Image.open(display_path) as raw_img:
                    thumbnails.append(raw_img.convert("RGB"))
    return thumbnails


def _renumber_beats(beats: list[TeachingBeat]) -> list[TeachingBeat]:
    return [beat.model_copy(update={"beat_number": idx}) for idx, beat in enumerate(beats, 1)]


def plan_session(
    session: SessionInfo,
    *,
    user_id: str,
    gateway: LLMGateway,
    settings: Settings,
    header_byok_key: str | None = None,
) -> tuple[SessionInfo, list[TokenUsage], Gate3Report]:
    """Run Stage 3 Cross-Page Dependency DAG planning + Gate 3 verification."""
    all_blocks = [block for page in session.pages for block in page.blocks]
    if not all_blocks:
        raise ValueError("Cannot plan teaching beats before Stage 2 detects at least one block.")

    base_prompt = _load_planner_prompt()
    registry_json = _serialize_registry(session.pages)
    prompt = f"{base_prompt}\n\nVerified Page Block Registry:\n{registry_json}"
    thumbnails = _collect_visual_thumbnails(session, settings)
    contents: list[Any] = [prompt, *thumbnails]

    usages: list[TokenUsage] = []
    draft, usage, _ = gateway.generate(
        user_id=user_id,
        session_id=session.session_id,
        stage="stage3_planner",
        contents=contents,
        header_byok_key=header_byok_key,
        response_schema=PlanDraft,
        temperature=0.1,
    )
    usages.append(usage)

    beats = _renumber_beats(draft.beats)
    report = validate_teaching_beats(beats, session.pages)

    if not report.passed:
        repair_prompt = (
            f"{prompt}\n\n"
            f"Previous draft JSON:\n{draft.model_dump_json(indent=2)}\n\n"
            "Gate 3 verification failed with these errors:\n"
            f"- {report.summary()}\n"
            "Fix ALL errors strictly using only valid block_ids from the registry above."
        )
        repaired_draft, repair_usage, _ = gateway.generate(
            user_id=user_id,
            session_id=session.session_id,
            stage="stage3_planner_repair",
            contents=[repair_prompt, *thumbnails],
            header_byok_key=header_byok_key,
            response_schema=PlanDraft,
            temperature=0.0,
        )
        usages.append(repair_usage)
        draft = repaired_draft
        beats = _renumber_beats(draft.beats)
        report = validate_teaching_beats(beats, session.pages)

    if not report.passed:
        raise GateValidationError(f"Gate 3 failed after repair: {report.summary()}")

    updated_session = session.model_copy(
        update={
            "topic_summary": draft.topic_summary.strip(),
            "beats": beats,
        }
    )
    save_session(settings.sessions_dir, updated_session)
    return updated_session, usages, report
