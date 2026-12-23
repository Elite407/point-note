"""Day 23 ablation benchmark: Baseline A (Naive 1-Shot) vs. Pipeline B (5-Stage PointNote)."""

import argparse
import asyncio
import json
import os
import re
import secrets
import sys
import tempfile
import time
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal

import numpy as np
from cryptography.fernet import Fernet
from PIL import Image
from pydantic import BaseModel, Field

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
for _p in (str(REPO_ROOT), str(BACKEND_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from app.config import Settings  # noqa: E402
from app.models.schemas import AskRequest, SessionInfo  # noqa: E402
from app.services.gates import (  # noqa: E402
    GateValidationError,
    compute_ink_coverage,
    validate_walkthrough_step,
)
from app.services.gateway import LLMGateway  # noqa: E402
from app.services.normalizer import RawUpload, create_normalized_session  # noqa: E402
from app.services.planner import PlanDraft, plan_session  # noqa: E402
from app.services.segmenter import (  # noqa: E402
    PageLayoutDraft,
    RawDetectedBlock,
    segment_session,
)
from app.services.synthesizer import (  # noqa: E402
    AskDraft,
    StepDraft,
    _find_matching_blocks_and_neighbors,
    answer_circle_question,
    synthesize_walkthrough,
)
from app.services.transcriber import TranscriptionDraft, transcribe_session  # noqa: E402
from evals.golden_dataset.schema import GoldenManifest, GoldenPage  # noqa: E402
from evals.metrics import (  # noqa: E402
    PageEvalRecord,
    aggregate_records,
    compute_faithfulness_and_relevance,
    compute_retrieval_metrics,
    match_boxes_miou,
    normalized_cer,
    symbol_exact_recall,
)

RunMode = Literal["auto", "live", "dry-run"]

_ONE_SHOT_PROMPT = (
    "You are an AI tutor. Analyze the full note image in a SINGLE pass. "
    "Return JSON with teaching steps covering every section: block_id, type, "
    "bounding box [ymin, xmin, ymax, xmax] (0..1000), exact_text transcription, "
    "reference_block_ids, and a concise explanation."
)


class OneShotStep(BaseModel):
    """Un-gated output structure for Baseline A (Naive 1-Shot)."""

    block_id: str = Field(min_length=1)
    type: str = Field(min_length=1)
    box: list[int] = Field(min_length=4, max_length=4)
    exact_text: str = ""
    reference_block_ids: list[str] = Field(default_factory=list)
    explanation: str = ""


class OneShotDraft(BaseModel):
    """Structured response for Baseline A (single full-image LLM call)."""

    steps: list[OneShotStep] = Field(default_factory=list)


def _load_golden_pages(dataset_dir: Path, limit: int | None = None) -> list[GoldenPage]:
    manifest = GoldenManifest.model_validate_json(
        (dataset_dir / "manifest.json").read_text(encoding="utf-8")
    )
    entries = manifest.pages[:limit] if limit is not None else manifest.pages
    return [
        GoldenPage.model_validate_json(
            (dataset_dir / entry.label_file).read_text(encoding="utf-8")
        )
        for entry in entries
    ]


def _make_eval_settings(tmp_root: Path, *, dry_run: bool) -> Settings:
    data_dir = tmp_root / "data"
    api_key = "dummy-dry-run-key-0000" if dry_run else os.environ.get("GEMINI_API_KEY", "")
    settings = Settings(
        data_dir=data_dir,
        sessions_dir=data_dir / "sessions",
        db_path=data_dir / "eval.db",
        auth_secret=secrets.token_urlsafe(24),
        gemini_api_key=api_key,
        byok_encryption_key=Fernet.generate_key().decode("utf-8"),
        llm_max_retries=1,
    )
    settings.ensure_directories()
    return settings


def _load_ink_mask_array(settings: Settings, session_id: str) -> np.ndarray:
    mask_path = settings.sessions_dir / session_id / "page_001_ink_mask.png"
    with Image.open(mask_path) as mask_img:
        return np.array(mask_img.convert("L"))


def _build_dry_run_gateway(settings: Settings, page: GoldenPage) -> LLMGateway:
    """Deterministic fixture gateway used ONLY for --mode dry-run harness verification."""
    usage_small = SimpleNamespace(
        prompt_token_count=420,
        candidates_token_count=120,
        cached_content_token_count=0,
        total_token_count=540,
    )
    usage_oneshot = SimpleNamespace(
        prompt_token_count=1100,
        candidates_token_count=480,
        cached_content_token_count=0,
        total_token_count=1580,
    )
    ordered = sorted(page.blocks, key=lambda b: (b.box[0], b.box[1]))
    label_to_block = {blk.label: blk for blk in ordered}
    summary_re = re.compile(r"Layout Summary:\s*(.+)")
    registry_marker = "Verified Page Block Registry:"
    primary_marker = "Primary Blocks:"

    def _parse_json_after(text: str, marker: str) -> list[dict[str, Any]]:
        if marker not in text:
            return []
        tail = text.split(marker, 1)[1].lstrip()
        try:
            parsed, _ = json.JSONDecoder().raw_decode(tail)
            return parsed if isinstance(parsed, list) else []
        except json.JSONDecodeError:
            return []

    def fake_factory(_: str) -> object:
        class _FakeModels:
            @staticmethod
            def generate_content(**kwargs: object) -> object:
                schema = kwargs["config"].response_schema
                if schema is OneShotDraft:
                    # Simulate naive 1-shot drift: dropped last block, slight box shift,
                    # dropped minus sign on math text, and one phantom reference ID.
                    steps: list[OneShotStep] = []
                    for idx, blk in enumerate(page.blocks[:-1] or page.blocks):
                        shifted = [
                            max(0, blk.box[0] + 18),
                            max(0, blk.box[1] + 15),
                            min(1000, blk.box[2] - 12),
                            min(1000, blk.box[3] - 14),
                        ]
                        degraded_text = blk.exact_text.replace("-", "")
                        refs = [blk.block_id]
                        if idx == 0:
                            refs.append("P1_B99")
                        steps.append(
                            OneShotStep(
                                block_id=blk.block_id,
                                type=blk.type,
                                box=shifted,
                                exact_text=degraded_text,
                                reference_block_ids=refs,
                                explanation=f"Simulated summary of {blk.label} with 999.",
                            )
                        )
                    return SimpleNamespace(
                        parsed=OneShotDraft(steps=steps),
                        text=None,
                        usage_metadata=usage_oneshot,
                    )

                if schema is PageLayoutDraft:
                    return SimpleNamespace(
                        parsed=PageLayoutDraft(
                            blocks=[
                                RawDetectedBlock(
                                    type=blk.type,
                                    box=list(blk.box),
                                    brief_content=blk.label,
                                    needs_hires_read=blk.needs_hires_read,
                                )
                                for blk in page.blocks
                            ]
                        ),
                        text=None,
                        usage_metadata=usage_small,
                    )

                if schema is TranscriptionDraft:
                    contents = kwargs["contents"]
                    prompt_text = str(contents[0]) if isinstance(contents, list) else str(contents)
                    match = summary_re.search(prompt_text)
                    summary_txt = match.group(1).strip() if match else ""
                    blk = label_to_block.get(summary_txt)
                    return SimpleNamespace(
                        parsed=TranscriptionDraft(
                            exact_content=blk.exact_text if blk else (summary_txt or "verified")
                        ),
                        text=None,
                        usage_metadata=usage_small,
                    )

                if schema is PlanDraft:
                    contents = kwargs["contents"]
                    prompt_text = str(contents[0]) if isinstance(contents, list) else str(contents)
                    reg_items = _parse_json_after(prompt_text, registry_marker)
                    reg_ids: list[str] = []
                    for item in reg_items:
                        if isinstance(item, dict) and isinstance(item.get("blocks"), list):
                            for blk in item["blocks"]:
                                if isinstance(blk, dict) and blk.get("block_id"):
                                    reg_ids.append(str(blk["block_id"]))
                        elif isinstance(item, dict) and item.get("block_id"):
                            reg_ids.append(str(item["block_id"]))
                    if not reg_ids:
                        reg_ids = [f"P1_B{i}" for i in range(1, len(ordered) + 1)]
                    # Pack all blocks into at most 6 beats to satisfy Gate 3 granularity.
                    chunks: list[list[str]] = []
                    target = min(6, len(reg_ids))
                    for idx, bid in enumerate(reg_ids):
                        bucket = min(target - 1, idx * target // len(reg_ids))
                        while len(chunks) <= bucket:
                            chunks.append([])
                        chunks[bucket].append(bid)
                    beats = [
                        {
                            "beat_number": i,
                            "title": f"Step {i}: {', '.join(group)}",
                            "primary_block_ids": group,
                            "dependency_block_ids": chunks[i - 2][:1] if i > 1 else [],
                            "pedagogical_goal": f"Explain {', '.join(group)}",
                            "relation_to_next": "Continue." if i < len(chunks) else "Done.",
                        }
                        for i, group in enumerate(chunks, start=1)
                    ]
                    return SimpleNamespace(
                        parsed=PlanDraft(topic_summary=f"Study {page.page_id}", beats=beats),
                        text=None,
                        usage_metadata=usage_small,
                    )

                if schema is StepDraft:
                    contents = kwargs["contents"]
                    prompt_text = str(contents[0]) if isinstance(contents, list) else str(contents)
                    prim_items = _parse_json_after(prompt_text, primary_marker)
                    if prim_items:
                        first_txt = str(
                            prim_items[0].get("exact_content")
                            or prim_items[0].get("brief_content")
                            or "Key note content."
                        )
                        label = str(prim_items[0].get("brief_content") or "this block")
                    else:
                        first_txt = "Key note content."
                        label = "this block"
                    return SimpleNamespace(
                        parsed=StepDraft(
                            visual_callout=f"Look at {label[:60]}.",
                            explanation=first_txt[:220],
                            why_this_matters="Supports downstream reasoning.",
                        ),
                        text=None,
                        usage_metadata=usage_small,
                    )

                # Stage 5 AskDraft
                q = page.ask_queries[0] if page.ask_queries else None
                terms = ", ".join(q.expected_terms) if q else "key term"
                return SimpleNamespace(
                    parsed=AskDraft(
                        answer=f"Grounded answer citing {terms}.",
                        spatial_cue="Page 1 (center)",
                        reference_block_ids=["P1_B1"],
                    ),
                    text=None,
                    usage_metadata=usage_small,
                )

        return SimpleNamespace(models=_FakeModels())

    return LLMGateway(settings, client_factory=fake_factory)


def _eval_baseline_one_shot(
    page: GoldenPage,
    img_path: Path,
    settings: Settings,
    gateway: LLMGateway,
) -> PageEvalRecord:
    raw = img_path.read_bytes()
    upload = RawUpload(filename=img_path.name, content=raw)
    t0 = time.perf_counter()
    session = create_normalized_session(
        [upload],
        title=page.page_id,
        settings=settings,
        session_id=f"base_{page.page_id}"[:20],
        owner_user_id="eval",
    )
    ink_mask = _load_ink_mask_array(settings, session.session_id)
    with Image.open(img_path) as im:
        pil_img = im.convert("RGB")
        try:
            t_llm = time.perf_counter()
            draft, usage, _ = gateway.generate(
                user_id="eval",
                session_id=session.session_id,
                stage="baseline_oneshot",
                contents=[_ONE_SHOT_PROMPT, pil_img],
                response_schema=OneShotDraft,
                temperature=0.2,
            )
            llm_ms = round((time.perf_counter() - t_llm) * 1000.0, 2)
        finally:
            pil_img.close()
    total_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    pred_boxes = [s.box for s in draft.steps if len(s.box) == 4]
    gold_boxes = [b.box for b in page.blocks]
    ink_cov = compute_ink_coverage(ink_mask, pred_boxes)
    miou, matches = match_boxes_miou(pred_boxes, gold_boxes)
    match_map = {gi: pi for gi, pi, _ in matches}

    sym_scores: list[float] = []
    cer_scores: list[float] = []
    for gi, gblk in enumerate(page.blocks):
        if not gblk.needs_hires_read:
            continue
        pi = match_map.get(gi)
        pred_txt = draft.steps[pi].exact_text if pi is not None else ""
        sym_scores.append(symbol_exact_recall(pred_txt, gblk.reference_symbols))
        cer_scores.append(normalized_cer(pred_txt, gblk.exact_text))

    valid_ids = {s.block_id for s in draft.steps}
    total_refs = sum(len(s.reference_block_ids) for s in draft.steps)
    phantom_refs = sum(
        1 for s in draft.steps for rid in s.reference_block_ids if rid not in valid_ids
    )
    all_ctx = "\n".join(b.exact_text for b in page.blocks)
    faith_scores: list[float] = []
    rel_scores: list[float] = []
    conc_scores: list[float] = []
    ungrounded_steps = 0
    violating_steps = 0
    for s in draft.steps:
        fr = compute_faithfulness_and_relevance(s.explanation, [], all_ctx)
        faith_scores.append(fr["faithfulness"])
        rel_scores.append(fr["answer_relevance"])
        conc_scores.append(fr["conciseness"])
        has_phantom = any(rid not in valid_ids for rid in s.reference_block_ids)
        has_ungrounded = fr["faithfulness"] < 1.0
        if has_ungrounded:
            ungrounded_steps += 1
        if has_phantom or has_ungrounded:
            violating_steps += 1

    return PageEvalRecord(
        page_id=page.page_id,
        system="baseline_1shot",
        completed=bool(draft.steps),
        ink_coverage=ink_cov,
        box_miou=miou,
        symbol_recall=round(sum(sym_scores) / len(sym_scores), 4) if sym_scores else 1.0,
        mean_cer=round(sum(cer_scores) / len(cer_scores), 4) if cer_scores else 0.0,
        latency_ms=total_ms,
        stage_ms={"oneshot_all": llm_ms},
        total_tokens=usage.total_tokens,
        credits_charged=usage.credits_charged,
        phantom_refs=phantom_refs,
        total_refs=total_refs,
        ungrounded_numbers=ungrounded_steps,
        total_steps=len(draft.steps),
        leaked_violations=violating_steps,
        faithfulness_scores=faith_scores,
        relevance_scores=rel_scores,
        conciseness_scores=conc_scores,
    )


async def _eval_pipeline_b(
    page: GoldenPage,
    img_path: Path,
    settings: Settings,
    gateway: LLMGateway,
) -> PageEvalRecord:
    raw = img_path.read_bytes()
    upload = RawUpload(filename=img_path.name, content=raw)
    stage_ms: dict[str, float] = {}
    t_all = time.perf_counter()

    t1 = time.perf_counter()
    session: SessionInfo = create_normalized_session(
        [upload],
        title=page.page_id,
        settings=settings,
        session_id=f"pipe_{page.page_id}"[:20],
        owner_user_id="eval",
    )
    stage_ms["stage1_normalize"] = round((time.perf_counter() - t1) * 1000.0, 2)
    ink_mask = _load_ink_mask_array(settings, session.session_id)

    t2 = time.perf_counter()
    session, seg_usages = await segment_session(
        session, user_id="eval", gateway=gateway, settings=settings
    )
    stage_ms["stage2_segment"] = round((time.perf_counter() - t2) * 1000.0, 2)

    t25 = time.perf_counter()
    session, trans_usages = await transcribe_session(
        session, user_id="eval", gateway=gateway, settings=settings
    )
    stage_ms["stage2_5_transcribe"] = round((time.perf_counter() - t25) * 1000.0, 2)

    try:
        t3 = time.perf_counter()
        session, plan_usages, gate3 = plan_session(
            session, user_id="eval", gateway=gateway, settings=settings
        )
        stage_ms["stage3_planner"] = round((time.perf_counter() - t3) * 1000.0, 2)

        t4 = time.perf_counter()
        session, variant, synth_usages, gate4_reports = await synthesize_walkthrough(
            session,
            tone="friend",
            language="english",
            user_id="eval",
            gateway=gateway,
            settings=settings,
        )
        stage_ms["stage4_synth"] = round((time.perf_counter() - t4) * 1000.0, 2)
    except (GateValidationError, ValueError) as exc:
        all_usages = [*seg_usages, *trans_usages]
        return PageEvalRecord(
            page_id=page.page_id,
            system="pipeline_5stage",
            completed=False,
            ink_coverage=compute_ink_coverage(
                ink_mask, [b.box for b in session.pages[0].blocks]
            ),
            box_miou=0.0,
            symbol_recall=0.0,
            mean_cer=1.0,
            latency_ms=round((time.perf_counter() - t_all) * 1000.0, 2),
            stage_ms=stage_ms,
            total_tokens=sum(u.total_tokens for u in all_usages),
            credits_charged=sum(u.credits_charged for u in all_usages),
            gate_triggers=1,
            leaked_violations=0,
            error=str(exc),
        )

    pred_page = session.pages[0]
    pred_boxes = [b.box for b in pred_page.blocks]
    gold_boxes = [b.box for b in page.blocks]
    ink_cov = compute_ink_coverage(ink_mask, pred_boxes)
    miou, matches = match_boxes_miou(pred_boxes, gold_boxes)
    match_map = {gi: pi for gi, pi, _ in matches}

    sym_scores: list[float] = []
    cer_scores: list[float] = []
    for gi, gblk in enumerate(page.blocks):
        if not gblk.needs_hires_read:
            continue
        pi = match_map.get(gi)
        if pi is None:
            sym_scores.append(0.0)
            cer_scores.append(1.0)
            continue
        pblk = pred_page.blocks[pi]
        pred_txt = pblk.exact_content or pblk.brief_content
        sym_scores.append(symbol_exact_recall(pred_txt, gblk.reference_symbols))
        cer_scores.append(normalized_cer(pred_txt, gblk.exact_text))

    # Map golden block_ids -> predicted block_ids for retrieval Recall@K / Precision@K.
    gold_to_pred_id = {
        page.blocks[gi].block_id: pred_page.blocks[pi].block_id for gi, pi, _ in matches
    }
    ret_recalls: list[float] = []
    ret_precisions: list[float] = []
    faith_scores: list[float] = []
    rel_scores: list[float] = []
    conc_scores: list[float] = []
    ask_usages = []
    t5 = time.perf_counter()
    for q in page.ask_queries:
        matched, neighbors = _find_matching_blocks_and_neighbors(
            session, pred_page, q.selected_box
        )
        retrieved_ids = [bid for bid, _, _ in [*matched, *neighbors]]
        gold_mapped = [
            gold_to_pred_id.get(gid, gid) for gid in q.relevant_block_ids
        ]
        rec_k, prec_k = compute_retrieval_metrics(retrieved_ids, gold_mapped)
        ret_recalls.append(rec_k)
        ret_precisions.append(prec_k)

        ask_res, u5 = answer_circle_question(
            session,
            AskRequest(
                page_number=1,
                selected_box=q.selected_box,
                question=q.question,
            ),
            user_id="eval",
            gateway=gateway,
            settings=settings,
        )
        ask_usages.extend(u5)
        ctx_text = "\n".join(b.exact_content or b.brief_content for b in pred_page.blocks)
        fr = compute_faithfulness_and_relevance(ask_res.answer, q.expected_terms, ctx_text)
        faith_scores.append(fr["faithfulness"])
        rel_scores.append(fr["answer_relevance"])
        conc_scores.append(fr["conciseness"])
    if page.ask_queries:
        stage_ms["stage5_ask"] = round((time.perf_counter() - t5) * 1000.0, 2)

    all_usages = [*seg_usages, *trans_usages, *plan_usages, *synth_usages, *ask_usages]
    valid_ids = {b.block_id for b in pred_page.blocks}
    step_refs = [
        rid
        for step in variant.steps
        for rid in [*step.primary_block_ids, *step.dependency_block_ids]
    ]
    phantom_refs = sum(1 for rid in step_refs if rid not in valid_ids)
    ungrounded = sum(1 for r in gate4_reports if r.ungrounded_numbers)
    ctx_text_all = "\n".join(b.exact_content or b.brief_content for b in pred_page.blocks)
    for step in variant.steps:
        fr = compute_faithfulness_and_relevance(step.explanation, [], ctx_text_all)
        faith_scores.append(fr["faithfulness"])
        conc_scores.append(fr["conciseness"])

    gate_triggers = int(len(seg_usages) > 1) + int(len(plan_usages) > 1) + int(
        len(synth_usages) > len(variant.steps)
    )
    blk_by_id = {b.block_id: b for b in pred_page.blocks}
    leaked = phantom_refs + sum(
        0
        if validate_walkthrough_step(
            s,
            tone="friend",
            grounded_texts=[
                blk_by_id[bid].exact_content or blk_by_id[bid].brief_content
                for bid in [*s.primary_block_ids, *s.dependency_block_ids]
                if bid in blk_by_id
            ],
            valid_block_ids=valid_ids,
        ).passed
        else 1
        for s in variant.steps
    )
    gate_recoveries = gate_triggers if (gate3.passed and leaked == 0) else 0
    total_ms = round((time.perf_counter() - t_all) * 1000.0, 2)

    return PageEvalRecord(
        page_id=page.page_id,
        system="pipeline_5stage",
        completed=bool(variant.steps),
        ink_coverage=ink_cov,
        box_miou=miou,
        symbol_recall=round(sum(sym_scores) / len(sym_scores), 4) if sym_scores else 1.0,
        mean_cer=round(sum(cer_scores) / len(cer_scores), 4) if cer_scores else 0.0,
        latency_ms=total_ms,
        stage_ms=stage_ms,
        total_tokens=sum(u.total_tokens for u in all_usages),
        credits_charged=sum(u.credits_charged for u in all_usages),
        phantom_refs=phantom_refs,
        total_refs=len(step_refs),
        ungrounded_numbers=ungrounded,
        total_steps=len(variant.steps),
        gate_triggers=gate_triggers,
        gate_recoveries=gate_recoveries,
        leaked_violations=leaked,
        retrieval_recalls=ret_recalls,
        retrieval_precisions=ret_precisions,
        faithfulness_scores=faith_scores,
        relevance_scores=rel_scores,
        conciseness_scores=conc_scores,
    )


def format_markdown_report(
    *,
    mode: str,
    baseline_summary: dict[str, Any],
    pipeline_summary: dict[str, Any],
    dataset_pages: int,
    generated_at: str,
) -> str:
    """Export side-by-side Baseline A vs. Pipeline B Markdown ablation table."""
    banner = (
        "> **DRY-RUN (Simulated Fixtures — NOT live Gemini metrics).** "
        "Set `GEMINI_API_KEY` and run `--mode live` for real model scores."
        if mode == "dry-run"
        else "> **LIVE Gemini Evaluation Run.**"
    )
    rows = [
        ("Spatial & Math Grounding", "Ink Coverage Recall (%)", "ink_coverage_pct", "%"),
        ("Spatial & Math Grounding", "Box mIoU vs. Golden Labels", "box_miou", ""),
        ("Spatial & Math Grounding", "Symbol Exact-Match (%)", "symbol_exact_match_pct", "%"),
        ("Spatial & Math Grounding", "Table/Eq CER (%) ↓", "mean_cer_pct", "%"),
        ("Production AI & Guardrails", "End-to-End Latency p50 (ms)", "p50_ms", " ms"),
        ("Production AI & Guardrails", "End-to-End Latency p95 (ms)", "p95_ms", " ms"),
        ("Production AI & Guardrails", "Mean Tokens / Page", "mean_tokens_per_page", ""),
        ("Production AI & Guardrails", "Mean Credits / Page", "mean_credits_per_page", ""),
        ("Production AI & Guardrails", "Phantom block_id Rate (%) ↓", "phantom_block_id_rate_pct", "%"),
        ("Production AI & Guardrails", "Ungrounded Number Rate (%) ↓", "ungrounded_number_rate_pct", "%"),
        ("Production AI & Guardrails", "Gate Trigger Rate (%)", "gate_trigger_rate_pct", "%"),
        ("Production AI & Guardrails", "Leaked Violation Rate (%) ↓", "leaked_violation_rate_pct", "%"),
        ("Visual-RAG & Recovery", "Stage 5 Recall@K (%)", "retrieval_recall_at_k_pct", "%"),
        ("Visual-RAG & Recovery", "Stage 5 Precision@K (%)", "retrieval_precision_at_k_pct", "%"),
        ("Visual-RAG & Recovery", "Faithfulness (%)", "faithfulness_pct", "%"),
        ("Visual-RAG & Recovery", "Answer Relevance (%)", "answer_relevance_pct", "%"),
        ("Visual-RAG & Recovery", "Conciseness (%)", "conciseness_pct", "%"),
        ("Visual-RAG & Recovery", "Task Completion Rate (%)", "task_completion_rate_pct", "%"),
        ("Visual-RAG & Recovery", "Error Recovery Rate (%)", "error_recovery_rate_pct", "%"),
    ]
    lines = [
        "# PointNote Day 23 Ablation Benchmark Report",
        "",
        banner,
        "",
        f"- **Generated:** `{generated_at}`",
        f"- **Mode:** `{mode}`",
        f"- **Golden pages evaluated:** `{dataset_pages}`",
        "",
        "| Category | Metric | Baseline A (1-Shot) | Pipeline B (5-Stage) | Delta (B − A) |",
        "| :--- | :--- | :---: | :---: | :---: |",
    ]
    for category, label, key, suffix in rows:
        a_val = float(baseline_summary.get(key, 0.0))
        b_val = float(pipeline_summary.get(key, 0.0))
        delta = round(b_val - a_val, 4)
        sign = "+" if delta > 0 else ""
        lines.append(
            f"| {category} | {label} | {a_val}{suffix} | {b_val}{suffix} | {sign}{delta}{suffix} |"
        )
    return "\n".join(lines) + "\n"


def run_ablation(
    *,
    dataset_dir: Path,
    output_dir: Path,
    mode: RunMode,
    limit: int | None = None,
) -> dict[str, Any]:
    """Execute Baseline A vs. Pipeline B over the golden dataset and export reports."""
    effective_mode = mode
    if effective_mode == "auto":
        effective_mode = "live" if os.environ.get("GEMINI_API_KEY", "").strip() else ""
        if not effective_mode:
            raise RuntimeError(
                "GEMINI_API_KEY is not configured. Pass --mode dry-run for offline harness "
                "verification, or set GEMINI_API_KEY for --mode live."
            )
    if effective_mode == "live" and not os.environ.get("GEMINI_API_KEY", "").strip():
        raise RuntimeError("GEMINI_API_KEY must be set when running --mode live.")

    pages = _load_golden_pages(dataset_dir, limit=limit)
    base_records: list[PageEvalRecord] = []
    pipe_records: list[PageEvalRecord] = []

    with tempfile.TemporaryDirectory() as tmp_str:
        tmp_root = Path(tmp_str)
        settings = _make_eval_settings(tmp_root, dry_run=(effective_mode == "dry-run"))
        for page in pages:
            img_path = dataset_dir / page.image_file
            gateway_a = (
                _build_dry_run_gateway(settings, page)
                if effective_mode == "dry-run"
                else LLMGateway(settings)
            )
            base_records.append(_eval_baseline_one_shot(page, img_path, settings, gateway_a))

            gateway_b = (
                _build_dry_run_gateway(settings, page)
                if effective_mode == "dry-run"
                else LLMGateway(settings)
            )
            pipe_records.append(asyncio.run(_eval_pipeline_b(page, img_path, settings, gateway_b)))

    baseline_summary = aggregate_records(base_records)
    pipeline_summary = aggregate_records(pipe_records)
    generated_at = datetime.now(UTC).isoformat()

    output_dir.mkdir(parents=True, exist_ok=True)
    prefix = "dry_run" if effective_mode == "dry-run" else "latest"
    md = format_markdown_report(
        mode=effective_mode,
        baseline_summary=baseline_summary,
        pipeline_summary=pipeline_summary,
        dataset_pages=len(pages),
        generated_at=generated_at,
    )
    payload = {
        "mode": effective_mode,
        "generated_at": generated_at,
        "pages_evaluated": len(pages),
        "baseline_summary": baseline_summary,
        "pipeline_summary": pipeline_summary,
        "baseline_pages": [asdict(r) for r in base_records],
        "pipeline_pages": [asdict(r) for r in pipe_records],
    }
    (output_dir / f"{prefix}_report.md").write_text(md, encoding="utf-8")
    (output_dir / f"{prefix}_results.json").write_text(
        json.dumps(payload, indent=2) + "\n",
        encoding="utf-8",
    )
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PointNote Day 23 Ablation Benchmark")
    parser.add_argument(
        "--mode",
        choices=["auto", "live", "dry-run"],
        default="auto",
        help="Benchmark mode ('live' calls Gemini, 'dry-run' uses offline fixtures).",
    )
    parser.add_argument("--limit", type=int, default=None, help="Limit pages evaluated.")
    parser.add_argument(
        "--dataset-dir",
        type=Path,
        default=REPO_ROOT / "evals" / "golden_dataset",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=REPO_ROOT / "evals" / "results",
    )
    args = parser.parse_args(argv)
    try:
        result = run_ablation(
            dataset_dir=args.dataset_dir,
            output_dir=args.output_dir,
            mode=args.mode,
            limit=args.limit,
        )
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    prefix = "dry_run" if result["mode"] == "dry-run" else "latest"
    print(f"Exported {args.output_dir / f'{prefix}_report.md'}")
    print(f"Exported {args.output_dir / f'{prefix}_results.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
