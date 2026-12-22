import asyncio
import json
from pathlib import Path

from PIL import Image
from pydantic import BaseModel, ConfigDict, Field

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
    GateValidationError,
    build_block_registry,
    compute_iou,
    compute_spatial_anchor,
    validate_block_references,
    validate_walkthrough_step,
)
from app.services.gateway import LLMGateway
from app.services.session_store import (
    get_session_lock,
    load_session,
    save_session,
    session_dir_for,
)
from app.services.transcriber import crop_hires_region

PERSONAS_DIR = Path(__file__).resolve().parent.parent / "prompts" / "personas"
_TONE_FILE_PREFIX: dict[ToneType, str] = {
    "friend": "friend",
    "prof": "prof",
    "exam_cram": "cram",
}


class StepDraft(BaseModel):
    """Structured Stage 4 output for a single TeachingBeat."""

    model_config = ConfigDict(str_strip_whitespace=True)

    visual_callout: str = Field(min_length=1)
    explanation: str = Field(min_length=1)
    why_this_matters: str = ""


class AskDraft(BaseModel):
    """Structured Stage 5 Circle & Ask response before deterministic ID validation."""

    model_config = ConfigDict(str_strip_whitespace=True)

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

    selected = words[:max_words]
    # Avoid leaving an unclosed inline or display LaTeX delimiter across the truncation point.
    joined = " ".join(selected)
    if joined.count("$") % 2 == 1:
        while selected and selected[-1].count("$") % 2 == 0:
            selected.pop()
        if selected:
            selected.pop()
    if not selected:
        selected = words[:max_words]
    trimmed = " ".join(selected).rstrip(".,;:")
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
    settings: Settings,
    header_byok_key: str | None = None,
    request_id: str | None = None,
) -> tuple[WalkthroughStep, list[TokenUsage], Gate4Report]:
    registry = build_block_registry(session.pages)
    primary_entries: list[tuple[str, int, PageBlock]] = []
    for bid in beat.primary_block_ids:
        if bid not in registry:
            raise ValueError(f"Unknown primary block_id {bid!r} in beat {beat.beat_number}.")
        p_num, blk = registry[bid]
        primary_entries.append((bid, p_num, blk))

    page_number = primary_entries[0][1]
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

    s_dir = session_dir_for(settings.sessions_dir, session.session_id)
    hires_path = s_dir / f"page_{page_number:03d}_hires.png"

    # Prioritize diagrams/annotations or blocks without exact_content first, up to 6 crops.
    ordered_crops = sorted(
        primary_entries,
        key=lambda item: (item[2].exact_content is not None, item[2].block_id),
    )[:6]

    crops: list[Image.Image] = []
    with Image.open(hires_path) as raw_hires:
        hires_img = raw_hires.convert("RGB")
        try:
            for _, _, blk in ordered_crops:
                crops.append(crop_hires_region(hires_img, blk.box, padding_ratio=0.02))
        finally:
            hires_img.close()

    grounded_texts = [
        blk.exact_content or blk.brief_content
        for _, _, blk in [*primary_entries, *dep_entries]
    ]

    prior_beats = sorted(
        (b for b in session.beats if b.beat_number < beat.beat_number),
        key=lambda b: b.beat_number,
    )
    if prior_beats:
        previous_beats_summary = "\n".join(
            f"- Step {b.beat_number}: {b.title} — {b.relation_to_next or b.pedagogical_goal}"
            for b in prior_beats[-5:]
        )
    else:
        previous_beats_summary = "(First step — introduce the setup cleanly.)"

    reasoning_model = settings.gemini_reasoning_model.strip() or settings.gemini_model

    prompt = (
        f"{persona_prompt}\n\n"
        f"Beat {beat.beat_number}: {beat.title}\n"
        f"Topic Summary: {session.topic_summary}\n"
        f"Previous Steps Covered (for smooth narrative flow; do not repeat earlier setup):\n"
        f"{previous_beats_summary}\n"
        f"Pedagogical Goal: {beat.pedagogical_goal}\n"
        f"Relation to Next Beat: {beat.relation_to_next}\n"
        f"Spatial Cue: {spatial_cue}\n"
        f"Primary Blocks:\n{_serialize_blocks(primary_entries)}\n"
        f"Dependency Blocks:\n{_serialize_blocks(dep_entries)}\n\n"
        f"Remember: explanation must be <= {TONE_MAX_WORDS[tone]} words and use only verified "
        "numbers/symbols from exact_content or the attached image crop(s)."
    )

    try:
        usages: list[TokenUsage] = []
        draft, usage, _ = gateway.generate(
            user_id=user_id,
            session_id=session.session_id,
            stage="stage4_synth",
            contents=[prompt, *crops],
            header_byok_key=header_byok_key,
            response_schema=StepDraft,
            model=reasoning_model,
            temperature=settings.synthesis_temperature,
            media_resolution="MEDIA_RESOLUTION_HIGH",
            thinking_budget=settings.stage4_thinking_budget,
            request_id=request_id,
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

        valid_block_ids = set(registry.keys())
        gate_report = validate_walkthrough_step(
            step,
            tone=tone,
            grounded_texts=grounded_texts,
            valid_block_ids=valid_block_ids,
        )
        if not gate_report.passed:
            repair_prompt = (
                f"{prompt}\n\n"
                f"Previous draft:\n{draft.model_dump_json(indent=2)}\n\n"
                f"Gate 4 feedback: {gate_report.summary()}\n"
                f"Rewrite to be <= {TONE_MAX_WORDS[tone]} words, ensure every number/sign "
                "matches exact_content (express counts like 'two' in words if not in math), "
                "and never cite any unverified block_id."
            )
            repaired_draft, repair_usage, _ = gateway.generate(
                user_id=user_id,
                session_id=session.session_id,
                stage="stage4_synth_repair",
                contents=[repair_prompt, *crops],
                header_byok_key=header_byok_key,
                response_schema=StepDraft,
                model=reasoning_model,
                temperature=0.1,
                media_resolution="MEDIA_RESOLUTION_HIGH",
                thinking_budget=settings.stage4_thinking_budget,
                request_id=request_id,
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
            gate_report = validate_walkthrough_step(
                step,
                tone=tone,
                grounded_texts=grounded_texts,
                valid_block_ids=valid_block_ids,
            )

        if not gate_report.brevity_ok:
            trimmed = _truncate_to_words(step.explanation, TONE_MAX_WORDS[tone])
            step = step.model_copy(update={"explanation": trimmed})
            gate_report = validate_walkthrough_step(
                step,
                tone=tone,
                grounded_texts=grounded_texts,
                valid_block_ids=valid_block_ids,
            )

        return step, usages, gate_report
    finally:
        for crop in crops:
            try:
                crop.close()
            except Exception:
                pass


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
    request_id: str | None = None,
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
                settings=settings,
                header_byok_key=header_byok_key,
                request_id=request_id,
            )

    results = await asyncio.gather(*[_run_beat(beat) for beat in session.beats])
    steps = sorted((item[0] for item in results), key=lambda s: s.step_number)
    all_usages = [u for _, beat_usages, _ in results for u in beat_usages]
    reports = [item[2] for item in results]

    failed_reports = [
        f"Step {step.step_number}: {rep.summary()}"
        for step, rep in zip(steps, reports, strict=True)
        if not rep.passed
    ]
    if failed_reports:
        raise GateValidationError(f"Gate 4 failed after repair: {'; '.join(failed_reports)}")

    variant = WalkthroughVariant(tone=tone, language=language, steps=steps)
    with get_session_lock(session.session_id):
        try:
            latest = load_session(settings.sessions_dir, session.session_id)
        except FileNotFoundError:
            latest = session
        updated_walkthroughs = dict(latest.walkthroughs)
        updated_walkthroughs[key] = variant
        updated_session = latest.model_copy(
            update={
                "topic_summary": session.topic_summary or latest.topic_summary,
                "beats": session.beats or latest.beats,
                "walkthroughs": updated_walkthroughs,
            }
        )
        save_session(settings.sessions_dir, updated_session)
    return updated_session, variant, all_usages, reports


def _box_intersection_area(box_a: list[int], box_b: list[int]) -> float:
    iy1 = max(box_a[0], box_b[0])
    ix1 = max(box_a[1], box_b[1])
    iy2 = min(box_a[2], box_b[2])
    ix2 = min(box_a[3], box_b[3])
    if iy2 <= iy1 or ix2 <= ix1:
        return 0.0
    return float((iy2 - iy1) * (ix2 - ix1))


def _box_area(box: list[int]) -> float:
    return float(max(0, box[2] - box[0]) * max(0, box[3] - box[1]))


def _find_matching_blocks_and_neighbors(
    session: SessionInfo,
    page: PageInfo,
    selected_box: list[int],
) -> tuple[list[tuple[str, int, PageBlock]], list[tuple[str, int, PageBlock]]]:
    """Match user's circled box against Stage 2 blocks and gather Stage 3 DAG neighbors."""
    sel_area = _box_area(selected_box)
    scored: list[tuple[float, PageBlock]] = []
    for block in page.blocks:
        iou = compute_iou(selected_box, block.box)
        inter_area = _box_intersection_area(selected_box, block.box)
        sel_overlap = inter_area / sel_area if sel_area > 0.0 else 0.0
        blk_area = _box_area(block.box)
        blk_containment = inter_area / blk_area if blk_area > 0.0 else 0.0
        score = max(iou, sel_overlap, blk_containment)
        if iou >= 0.05 or sel_overlap >= 0.25 or blk_containment >= 0.50:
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
    request_id: str | None = None,
) -> tuple[AskResponse, list[TokenUsage]]:
    """Run Stage 5 Circle & Ask: IoU/containment lookup + DAG neighbors + 15% hi-res crop."""
    page = next((p for p in session.pages if p.page_number == request.page_number), None)
    if page is None:
        raise ValueError(
            f"Page {request.page_number} does not exist in session {session.session_id}."
        )

    # Load persona voice profile while ignoring Stage 4 output-field names.
    persona_prompt = load_persona_prompt(request.tone, request.language)
    matched, neighbors = _find_matching_blocks_and_neighbors(
        session, page, request.selected_box
    )

    s_dir = session_dir_for(settings.sessions_dir, session.session_id)
    hires_path = s_dir / f"page_{page.page_number:03d}_hires.png"
    with Image.open(hires_path) as raw_hires:
        hires_img = raw_hires.convert("RGB")
        try:
            cropped_selection = crop_hires_region(
                hires_img,
                request.selected_box,
                padding_ratio=0.15,
            )
        finally:
            hires_img.close()

    images: list[Image.Image] = [cropped_selection]
    display_path = s_dir / f"page_{page.page_number:03d}_display.png"
    if display_path.exists():
        with Image.open(display_path) as raw_display:
            images.append(raw_display.convert("RGB"))

    valid_ids = [b.block_id for p in session.pages for b in p.blocks]
    anchor = compute_spatial_anchor(request.selected_box)
    history_block = ""
    if request.conversation_history:
        formatted_turns = []
        for turn in request.conversation_history[-8:]:
            speaker = "Student" if turn.role == "user" else "Tutor"
            snippet = turn.content.strip()[:1000]
            formatted_turns.append(f"{speaker}: {snippet}")
        history_block = (
            "Prior Conversation on This Circled Region (use for follow-up context):\n"
            + "\n".join(formatted_turns)
            + "\n\n"
        )
    prompt = (
        f"Voice/Tone Guidance (apply tone & language style only, ignore Stage 4 field names):\n"
        f"{persona_prompt}\n\n"
        "You are answering a targeted 'Circle & Ask' question about a circled region.\n"
        f"Page: {request.page_number} ({anchor})\n"
        f"{history_block}"
        f"Student's Question: {request.question}\n"
        f"Matched Page Blocks:\n{_serialize_blocks(matched)}\n"
        f"Connected Dependency DAG Neighbors:\n{_serialize_blocks(neighbors)}\n"
        f"Valid block_ids you may cite in reference_block_ids: {valid_ids}\n\n"
        "Build naturally on any prior conversation above while staying strictly grounded "
        "in the circled crop and verified page blocks. Return JSON with fields: `answer` "
        "(clear, grounded explanation), `spatial_cue`, and `reference_block_ids` "
        "(only from the valid list above)."
    )

    reasoning_model = settings.gemini_reasoning_model.strip() or settings.gemini_model
    try:
        draft, usage, _ = gateway.generate(
            user_id=user_id,
            session_id=session.session_id,
            stage="stage5_ask",
            contents=[prompt, *images],
            header_byok_key=header_byok_key,
            response_schema=AskDraft,
            model=reasoning_model,
            temperature=settings.synthesis_temperature,
            media_resolution="MEDIA_RESOLUTION_HIGH",
            thinking_budget=settings.stage5_thinking_budget,
            request_id=request_id,
        )
    finally:
        for img in images:
            try:
                img.close()
            except Exception:
                pass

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
