import asyncio
import json
from pathlib import Path
from typing import Any

from PIL import Image
from pydantic import BaseModel, Field

from app.config import Settings
from app.models.schemas import (
    AskRequest,
    AskResponse,
    HighlightRef,
    LanguageType,
    PageBlock,
    PageInfo,
    SessionInfo,
    TeachingBeat,
    TokenUsage,
    ToneType,
    WalkthroughStep,
    WalkthroughVariant,
)
from app.services.gates import (
    TONE_MAX_WORDS,
    Gate4Report,
    build_block_registry,
    compute_iou,
    compute_spatial_anchor,
    validate_block_references,
    validate_walkthrough_step,
)
from app.services.gateway import LLMGateway
from app.services.session_store import save_session, session_dir_for
from app.services.transcriber import crop_hires_region

PERSONAS_DIR = Path(__file__).resolve().parent.parent / "prompts" / "personas"
_TONE_FILE_PREFIX: dict[ToneType, str] = {
    "friend": "friend",
    "prof": "prof",
    "exam_cram": "cram",
}


class StepDraft(BaseModel):
    """Structured Stage 4 output for a single TeachingBeat."""

    visual_callout: str = Field(min_length=1)
    explanation: str = Field(min_length=1)
    why_this_matters: str = ""


class AskDraft(BaseModel):
    """Structured Stage 5 Circle & Ask response before deterministic ID validation."""

    answer: str = Field(min_length=1)
    spatial_cue: str = Field(min_length=1)
    reference_block_ids: list[str] = Field(default_factory=list)


def walkthrough_variant_key(tone: ToneType, language: LanguageType) -> str:
    """Return canonical cache key inside SessionInfo.walkthroughs."""
    return f"{tone}_{language}"


def load_persona_prompt(tone: ToneType, language: LanguageType) -> str:
    """Load the persona x language system instructions from prompts/personas/."""
    prefix = _TONE_FILE_PREFIX.get(tone, tone)
    path = PERSONAS_DIR / f"{prefix}_{language}.txt"
    if not path.exists():
        raise ValueError(
            f"Persona profile '{tone}/{language}' is not configured yet ({path.name} missing)."
        )
    return path.read_text(encoding="utf-8").strip()


def _truncate_to_words(text: str, max_words: int) -> str:
    words = text.split()
    if len(words) <= max_words:
        return text
    trimmed = " ".join(words[:max_words]).rstrip(".,;:")
    return f"{trimmed}..."


def _serialize_blocks(blocks: list[tuple[str, int, PageBlock]]) -> str:
    return json.dumps(
        [
            {
                "block_id": bid,
                "page_number": p_num,
                "type": blk.type,
                "spatial_anchor": blk.spatial_anchor,
                "brief_content": blk.brief_content,
                "exact_content": blk.exact_content,
            }
            for bid, p_num, blk in blocks
        ],
        indent=2,
    )


def _synthesize_single_beat(
    beat: TeachingBeat,
    *,
    session: SessionInfo,
    tone: ToneType,
    language: LanguageType,
    persona_prompt: str,
    user_id: str,
    gateway: LLMGateway,
    header_byok_key: str | None = None,
) -> tuple[WalkthroughStep, list[TokenUsage], Gate4Report]:
    registry = build_block_registry(session.pages)
    primary_entries: list[tuple[str, int, PageBlock]] = []
    for bid in beat.primary_block_ids:
        if bid not in registry:
            raise ValueError(f"Unknown primary block_id {bid!r} in beat {beat.beat_number}.")
        p_num, blk = registry[bid]
        primary_entries.append((bid, p_num, blk))

    page_number = primary_entries[0][1]
    page = next(p for p in session.pages if p.page_number == page_number)

    dep_entries: list[tuple[str, int, PageBlock]] = []
    same_page_dep_boxes: list[list[int]] = []
    dependency_refs: list[HighlightRef] = []
    for dep_id in beat.dependency_block_ids:
        if dep_id in registry:
            dep_page, dep_blk = registry[dep_id]
            dep_entries.append((dep_id, dep_page, dep_blk))
            dependency_refs.append(
                HighlightRef(
                    page_number=dep_page,
                    block_id=dep_id,
                    box=list(dep_blk.box),
                    label=f"Page {dep_page} ({dep_blk.spatial_anchor})",
                )
            )
            if dep_page == page_number:
                same_page_dep_boxes.append(list(dep_blk.box))

    anchors = list(dict.fromkeys(blk.spatial_anchor for _, _, blk in primary_entries))
    spatial_cue = f"Page {page_number} ({', '.join(anchors)})"

    crops: list[Image.Image] = []
    with Image.open(page.hires_path) as raw_hires:
        hires_img = raw_hires.convert("RGB")
        for _, _, blk in primary_entries[:3]:
            crops.append(crop_hires_region(hires_img, blk.box, padding_ratio=0.02))

    grounded_texts = [
        blk.exact_content or blk.brief_content
        for _, _, blk in [*primary_entries, *dep_entries]
    ]

    prompt = (
        f"{persona_prompt}\n\n"
        f"Beat {beat.beat_number}: {beat.title}\n"
        f"Topic Summary: {session.topic_summary}\n"
        f"Pedagogical Goal: {beat.pedagogical_goal}\n"
        f"Relation to Next Beat: {beat.relation_to_next}\n"
        f"Spatial Cue: {spatial_cue}\n"
        f"Primary Blocks:\n{_serialize_blocks(primary_entries)}\n"
        f"Dependency Blocks:\n{_serialize_blocks(dep_entries)}\n\n"
        f"Remember: explanation must be <= {TONE_MAX_WORDS[tone]} words and use only verified "
        "numbers/symbols from exact_content or the attached image crop(s)."
    )

    usages: list[TokenUsage] = []
    draft, usage, _ = gateway.generate(
        user_id=user_id,
        session_id=session.session_id,
        stage="stage4_synth",
        contents=[prompt, *crops],
        header_byok_key=header_byok_key,
        response_schema=StepDraft,
        temperature=0.25,
    )
    usages.append(usage)

    primary_boxes = [list(blk.box) for _, _, blk in primary_entries]
    step = WalkthroughStep(
        step_number=beat.beat_number,
        title=beat.title,
        page_number=page_number,
        primary_boxes=primary_boxes,
        dependency_boxes=same_page_dep_boxes,
        primary_block_ids=list(beat.primary_block_ids),
        dependency_block_ids=list(beat.dependency_block_ids),
        dependency_refs=dependency_refs,
        spatial_cue=spatial_cue,
        visual_callout=draft.visual_callout.strip(),
        explanation=draft.explanation.strip(),
        why_this_matters=(draft.why_this_matters or beat.relation_to_next).strip(),
    )

    gate_report = validate_walkthrough_step(step, tone=tone, grounded_texts=grounded_texts)
    if not gate_report.passed:
        repair_prompt = (
            f"{prompt}\n\n"
            f"Previous draft:\n{draft.model_dump_json(indent=2)}\n\n"
            f"Gate 4 feedback: {gate_report.summary()}\n"
            f"Rewrite to be <= {TONE_MAX_WORDS[tone]} words and ensure every digit/symbol "
            "matches exact_content (express step counts like 'two' in words if not in math)."
        )
        repaired_draft, repair_usage, _ = gateway.generate(
            user_id=user_id,
            session_id=session.session_id,
            stage="stage4_synth_repair",
            contents=[repair_prompt, *crops],
            header_byok_key=header_byok_key,
            response_schema=StepDraft,
            temperature=0.1,
        )
        usages.append(repair_usage)
        step = step.model_copy(
            update={
                "visual_callout": repaired_draft.visual_callout.strip(),
                "explanation": repaired_draft.explanation.strip(),
                "why_this_matters": (
                    repaired_draft.why_this_matters or beat.relation_to_next
                ).strip(),
            }
        )
        gate_report = validate_walkthrough_step(step, tone=tone, grounded_texts=grounded_texts)

    if not gate_report.brevity_ok:
        trimmed = _truncate_to_words(step.explanation, TONE_MAX_WORDS[tone])
        step = step.model_copy(update={"explanation": trimmed})
        gate_report = validate_walkthrough_step(step, tone=tone, grounded_texts=grounded_texts)

    return step, usages, gate_report


async def synthesize_walkthrough(
    session: SessionInfo,
    *,
    tone: ToneType = "friend",
    language: LanguageType = "english",
    user_id: str,
    gateway: LLMGateway,
    settings: Settings,
    header_byok_key: str | None = None,
    max_concurrency: int | None = None,
) -> tuple[SessionInfo, WalkthroughVariant, list[TokenUsage], list[Gate4Report]]:
    """Run Stage 4 persona-grounded walkthrough synthesis (returning cached variant if ready)."""
    if not session.beats:
        raise ValueError("Cannot synthesize walkthrough before Stage 3 plans TeachingBeats.")

    key = walkthrough_variant_key(tone, language)
    cached_variant = session.walkthroughs.get(key)
    if cached_variant is not None and cached_variant.steps:
        return session, cached_variant, [], []

    persona_prompt = load_persona_prompt(tone, language)
    semaphore = asyncio.Semaphore(max(1, max_concurrency or settings.max_llm_concurrent))

    async def _run_beat(
        beat: TeachingBeat,
    ) -> tuple[WalkthroughStep, list[TokenUsage], Gate4Report]:
        async with semaphore:
            return await asyncio.to_thread(
                _synthesize_single_beat,
                beat,
                session=session,
                tone=tone,
                language=language,
                persona_prompt=persona_prompt,
                user_id=user_id,
                gateway=gateway,
                header_byok_key=header_byok_key,
            )

    results = await asyncio.gather(*[_run_beat(beat) for beat in session.beats])
    steps = sorted((item[0] for item in results), key=lambda s: s.step_number)
    all_usages = [u for _, beat_usages, _ in results for u in beat_usages]
    reports = [item[2] for item in results]

    variant = WalkthroughVariant(tone=tone, language=language, steps=steps)
    updated_walkthroughs = dict(session.walkthroughs)
    updated_walkthroughs[key] = variant
    updated_session = session.model_copy(update={"walkthroughs": updated_walkthroughs})
    save_session(settings.sessions_dir, updated_session)
    return updated_session, variant, all_usages, reports


def _selection_overlap_ratio(selected_box: list[int], block_box: list[int]) -> float:
    sy1, sx1, sy2, sx2 = selected_box
    by1, bx1, by2, bx2 = block_box
    iy1, ix1 = max(sy1, by1), max(sx1, bx1)
    iy2, ix2 = min(sy2, by2), min(sx2, bx2)
    if iy2 <= iy1 or ix2 <= ix1:
        return 0.0
    sel_area = float((sy2 - sy1) * (sx2 - sx1))
    if sel_area <= 0.0:
        return 0.0
    return ((iy2 - iy1) * (ix2 - ix1)) / sel_area


def _find_matching_blocks_and_neighbors(
    session: SessionInfo,
    page: PageInfo,
    selected_box: list[int],
) -> tuple[list[tuple[str, int, PageBlock]], list[tuple[str, int, PageBlock]]]:
    """Match user's circled box against Stage 2 blocks and gather Stage 3 DAG neighbors."""
    scored: list[tuple[float, PageBlock]] = []
    for block in page.blocks:
        iou = compute_iou(selected_box, block.box)
        overlap = _selection_overlap_ratio(selected_box, block.box)
        score = max(iou, overlap)
        if iou >= 0.05 or overlap >= 0.25:
            scored.append((score, block))
    scored.sort(key=lambda item: item[0], reverse=True)

    matched: list[tuple[str, int, PageBlock]] = [
        (blk.block_id, page.page_number, blk) for _, blk in scored[:3]
    ]
    matched_ids = {bid for bid, _, _ in matched}

    registry = build_block_registry(session.pages)
    neighbor_ids: list[str] = []
    for beat in session.beats:
        beat_ids = set(beat.primary_block_ids) | set(beat.dependency_block_ids)
        if beat_ids & matched_ids:
            for candidate_id in [*beat.primary_block_ids, *beat.dependency_block_ids]:
                if (
                    candidate_id not in matched_ids
                    and candidate_id in registry
                    and candidate_id not in neighbor_ids
                ):
                    neighbor_ids.append(candidate_id)

    neighbors = [(nid, registry[nid][0], registry[nid][1]) for nid in neighbor_ids[:5]]
    return matched, neighbors


def answer_circle_question(
    session: SessionInfo,
    request: AskRequest,
    *,
    user_id: str,
    gateway: LLMGateway,
    settings: Settings,
    header_byok_key: str | None = None,
) -> tuple[AskResponse, list[TokenUsage]]:
    """Run Stage 5 Circle & Ask: IoU graph lookup + DAG neighbors + 15% hi-res crop."""
    page = next((p for p in session.pages if p.page_number == request.page_number), None)
    if page is None:
        raise ValueError(
            f"Page {request.page_number} does not exist in session {session.session_id}."
        )

    persona_prompt = load_persona_prompt(request.tone, request.language)
    matched, neighbors = _find_matching_blocks_and_neighbors(
        session, page, request.selected_box
    )

    with Image.open(page.hires_path) as raw_hires:
        hires_img = raw_hires.convert("RGB")
    cropped_selection = crop_hires_region(hires_img, request.selected_box, padding_ratio=0.15)

    images: list[Any] = [cropped_selection]
    display_path = (
        session_dir_for(settings.sessions_dir, session.session_id)
        / f"page_{page.page_number:03d}_display.png"
    )
    if display_path.exists():
        with Image.open(display_path) as raw_display:
            images.append(raw_display.convert("RGB"))

    valid_ids = [b.block_id for p in session.pages for b in p.blocks]
    anchor = compute_spatial_anchor(request.selected_box)
    prompt = (
        f"{persona_prompt}\n\n"
        "You are answering a targeted 'Circle & Ask' question about a circled region.\n"
        f"Page: {request.page_number} ({anchor})\n"
        f"Student's Question: {request.question}\n"
        f"Matched Page Blocks:\n{_serialize_blocks(matched)}\n"
        f"Connected Dependency DAG Neighbors:\n{_serialize_blocks(neighbors)}\n"
        f"Valid block_ids you may cite in reference_block_ids: {valid_ids}\n\n"
        "Give a clear, direct, friendly explanation grounded in the cropped image and "
        "exact_content. Only cite block_ids from the valid list above."
    )

    draft, usage, _ = gateway.generate(
        user_id=user_id,
        session_id=session.session_id,
        stage="stage5_ask",
        contents=[prompt, *images],
        header_byok_key=header_byok_key,
        response_schema=AskDraft,
        temperature=0.2,
    )

    verified_ids, highlight_boxes = validate_block_references(
        draft.reference_block_ids, session.pages
    )
    if not verified_ids and matched:
        verified_ids, highlight_boxes = validate_block_references(
            [bid for bid, _, _ in matched], session.pages
        )

    response = AskResponse(
        answer=draft.answer.strip(),
        spatial_cue=draft.spatial_cue.strip(),
        reference_block_ids=verified_ids,
        highlight_boxes=highlight_boxes,
    )
    return response, [usage]
