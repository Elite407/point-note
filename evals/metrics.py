"""Deterministic evaluation metrics for PointNote Day 23 ablation benchmarks."""

import math
import re
from dataclasses import dataclass, field

from app.services.gates import compute_iou

_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_])-?\d+(?:\.\d+)?(?![A-Za-z0-9_])")
_WHITESPACE_RE = re.compile(r"\s+")


def _norm_ws(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", text).strip()


def match_boxes_miou(
    pred_boxes: list[list[int]],
    gold_boxes: list[list[int]],
) -> tuple[float, list[tuple[int, int, float]]]:
    """Compute greedy 1-to-1 mean IoU over gold boxes (unmatched gold boxes score 0.0)."""
    if not gold_boxes:
        return 1.0, []
    if not pred_boxes:
        return 0.0, []

    candidates: list[tuple[float, int, int]] = []
    for gi, gbox in enumerate(gold_boxes):
        for pi, pbox in enumerate(pred_boxes):
            iou = compute_iou(pbox, gbox)
            if iou > 0.0:
                candidates.append((iou, gi, pi))
    candidates.sort(key=lambda item: item[0], reverse=True)

    used_gold: set[int] = set()
    used_pred: set[int] = set()
    matches: list[tuple[int, int, float]] = []
    total_iou = 0.0
    for iou, gi, pi in candidates:
        if gi in used_gold or pi in used_pred:
            continue
        used_gold.add(gi)
        used_pred.add(pi)
        matches.append((gi, pi, round(iou, 4)))
        total_iou += iou

    return round(total_iou / float(len(gold_boxes)), 4), matches


def levenshtein_distance(seq_a: str, seq_b: str) -> int:
    """Compute exact character-level Levenshtein edit distance."""
    if seq_a == seq_b:
        return 0
    if not seq_a:
        return len(seq_b)
    if not seq_b:
        return len(seq_a)

    prev = list(range(len(seq_b) + 1))
    for i, ch_a in enumerate(seq_a, start=1):
        curr = [i]
        for j, ch_b in enumerate(seq_b, start=1):
            cost = 0 if ch_a == ch_b else 1
            curr.append(min(curr[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


def normalized_cer(predicted: str, reference: str) -> float:
    """Compute whitespace-normalized Character Error Rate (capped at 1.0)."""
    ref = _norm_ws(reference)
    pred = _norm_ws(predicted)
    if not ref:
        return 0.0 if not pred else 1.0
    return round(min(1.0, levenshtein_distance(pred, ref) / float(len(ref))), 4)


def symbol_exact_recall(predicted: str, reference_symbols: list[str]) -> float:
    """Compute fraction of exact math/table reference symbols present in predicted text."""
    if not reference_symbols:
        return 1.0
    pred_norm = _norm_ws(predicted)
    pred_compact = pred_norm.replace(" ", "")
    hits = 0
    for sym in reference_symbols:
        s_norm = _norm_ws(sym)
        if not s_norm:
            continue
        if s_norm in pred_norm or s_norm.replace(" ", "") in pred_compact:
            hits += 1
    return round(hits / float(len(reference_symbols)), 4)


def compute_percentile(values: list[float], pct: float) -> float:
    """Compute linear-interpolated percentile (pct in 0..100)."""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 2)
    rank = (max(0.0, min(100.0, pct)) / 100.0) * (len(ordered) - 1)
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return round(ordered[lo], 2)
    frac = rank - lo
    return round(ordered[lo] + frac * (ordered[hi] - ordered[lo]), 2)


def compute_retrieval_metrics(
    retrieved_ids: list[str],
    relevant_ids: list[str],
) -> tuple[float, float]:
    """Return (Recall@K, Precision@K) for Stage 5 Circle & Ask retrieval."""
    rel_set = set(relevant_ids)
    ret_set = set(retrieved_ids)
    if not rel_set:
        return 1.0, 1.0
    if not ret_set:
        return 0.0, 0.0
    hits = len(rel_set & ret_set)
    return round(hits / float(len(rel_set)), 4), round(hits / float(len(ret_set)), 4)


def compute_faithfulness_and_relevance(
    answer: str,
    expected_terms: list[str],
    context_text: str,
    *,
    max_words: int = 120,
) -> dict[str, float]:
    """Compute grounded faithfulness, answer relevance, and conciseness scores (0..1)."""
    ans_norm = _norm_ws(answer)
    ans_lower = ans_norm.lower()
    if expected_terms:
        term_hits = sum(1 for t in expected_terms if t.lower() in ans_lower)
        relevance = term_hits / float(len(expected_terms))
    else:
        relevance = 1.0 if ans_norm else 0.0

    ans_nums = set(_NUMBER_RE.findall(ans_norm))
    ctx_nums = set(_NUMBER_RE.findall(_norm_ws(context_text)))
    if ans_nums:
        grounded = len(ans_nums & ctx_nums)
        faithfulness = grounded / float(len(ans_nums))
    else:
        faithfulness = 1.0 if ans_norm else 0.0

    word_count = len(ans_norm.split())
    if word_count <= max_words:
        conciseness = 1.0 if word_count > 0 else 0.0
    else:
        conciseness = max(0.0, 1.0 - (word_count - max_words) / float(max_words))

    return {
        "faithfulness": round(faithfulness, 4),
        "answer_relevance": round(relevance, 4),
        "conciseness": round(conciseness, 4),
    }


@dataclass
class PageEvalRecord:
    """Per-page benchmark output for either Baseline A or Pipeline B."""

    page_id: str
    system: str
    completed: bool
    ink_coverage: float
    box_miou: float
    symbol_recall: float
    mean_cer: float
    latency_ms: float
    stage_ms: dict[str, float] = field(default_factory=dict)
    total_tokens: int = 0
    credits_charged: int = 0
    phantom_refs: int = 0
    total_refs: int = 0
    ungrounded_numbers: int = 0
    total_steps: int = 0
    gate_triggers: int = 0
    gate_recoveries: int = 0
    leaked_violations: int = 0
    retrieval_recalls: list[float] = field(default_factory=list)
    retrieval_precisions: list[float] = field(default_factory=list)
    faithfulness_scores: list[float] = field(default_factory=list)
    relevance_scores: list[float] = field(default_factory=list)
    conciseness_scores: list[float] = field(default_factory=list)
    error: str | None = None


def _avg(values: list[float]) -> float:
    return sum(values) / float(len(values)) if values else 0.0


def aggregate_records(records: list[PageEvalRecord]) -> dict[str, object]:
    """Aggregate per-page records into the Day 23 comparison metric dictionary."""
    if not records:
        return {}
    completed = [r for r in records if r.completed]
    latencies = [r.latency_ms for r in records]
    stage_buckets: dict[str, list[float]] = {}
    for rec in records:
        for stage, ms in rec.stage_ms.items():
            stage_buckets.setdefault(stage, []).append(ms)

    total_refs = sum(r.total_refs for r in records)
    total_steps = sum(r.total_steps for r in records)
    total_triggers = sum(r.gate_triggers for r in records)
    total_recoveries = sum(r.gate_recoveries for r in records)
    total_leaked = sum(r.leaked_violations for r in records)

    all_rec = [v for r in records for v in r.retrieval_recalls]
    all_prec = [v for r in records for v in r.retrieval_precisions]
    all_faith = [v for r in records for v in r.faithfulness_scores]
    all_rel = [v for r in records for v in r.relevance_scores]
    all_conc = [v for r in records for v in r.conciseness_scores]

    return {
        "pages_evaluated": len(records),
        "ink_coverage_pct": round(_avg([r.ink_coverage for r in completed]) * 100.0, 2),
        "box_miou": round(_avg([r.box_miou for r in completed]), 4),
        "symbol_exact_match_pct": round(_avg([r.symbol_recall for r in completed]) * 100.0, 2),
        "mean_cer_pct": round(_avg([r.mean_cer for r in completed]) * 100.0, 2),
        "p50_ms": compute_percentile(latencies, 50),
        "p95_ms": compute_percentile(latencies, 95),
        "stage_p50_ms": {s: compute_percentile(vals, 50) for s, vals in sorted(stage_buckets.items())},
        "mean_tokens_per_page": round(_avg([float(r.total_tokens) for r in records]), 1),
        "mean_credits_per_page": round(_avg([float(r.credits_charged) for r in records]), 2),
        "phantom_block_id_rate_pct": round(
            (sum(r.phantom_refs for r in records) / float(total_refs) * 100.0)
            if total_refs
            else 0.0,
            2,
        ),
        "ungrounded_number_rate_pct": round(
            (sum(r.ungrounded_numbers for r in records) / float(total_steps) * 100.0)
            if total_steps
            else 0.0,
            2,
        ),
        "gate_trigger_rate_pct": round(
            (total_triggers / float(len(records)) * 100.0) if records else 0.0,
            2,
        ),
        "leaked_violation_rate_pct": round(
            (total_leaked / float(max(1, total_steps)) * 100.0),
            2,
        ),
        "retrieval_recall_at_k_pct": round(_avg(all_rec) * 100.0, 2),
        "retrieval_precision_at_k_pct": round(_avg(all_prec) * 100.0, 2),
        "faithfulness_pct": round(_avg(all_faith) * 100.0, 2),
        "answer_relevance_pct": round(_avg(all_rel) * 100.0, 2),
        "conciseness_pct": round(_avg(all_conc) * 100.0, 2),
        "task_completion_rate_pct": round(len(completed) / float(len(records)) * 100.0, 2),
        "error_recovery_rate_pct": round(
            (total_recoveries / float(total_triggers) * 100.0) if total_triggers else 100.0,
            2,
        ),
    }
