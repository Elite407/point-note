import re
from dataclasses import dataclass, field

import cv2
import numpy as np

from app.models.schemas import (
    BlockType,
    HighlightRef,
    PageBlock,
    PageInfo,
    TeachingBeat,
    ToneType,
    WalkthroughStep,
)

HIRES_REQUIRED_TYPES: set[BlockType] = {
    "table",
    "matrix",
    "equation_block",
    "derivation_step",
}
CORE_BLOCK_TYPES: set[BlockType] = {"derivation_step", "equation_block", "matrix", "table"}
TONE_MAX_WORDS: dict[ToneType, int] = {
    "friend": 110,
    "exam_cram": 55,
    "prof": 150,
}

_STRUCTURAL_NUMBER_RE = re.compile(
    r"\b(?:page|step|beat|row|rows|col|cols|column|columns|line|lines)[-\s]+\d+\b",
    re.IGNORECASE,
)
_BLOCK_ID_RE = re.compile(r"\bP\d+_B\d+\b")
_ORDINAL_RE = re.compile(r"\b\d+(?:st|nd|rd|th)\b", re.IGNORECASE)
_UNSPACED_MINUS_RE = re.compile(r"(?<=[A-Za-z)])-(?=\d)")
_STANDALONE_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_])-?\d+(?:\.\d+)?(?![A-Za-z0-9_])")
_COEFF_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_])-?\d+(?:\.\d+)?(?=[A-Za-z(])")


class GateValidationError(ValueError):
    """Raised when a deterministic pipeline gate fails after allowed repair attempts."""


@dataclass(frozen=True)
class Gate3Report:
    """Deterministic Gate 3 validation results for Stage 3 TeachingBeats."""

    passed: bool
    phantom_ids: list[str] = field(default_factory=list)
    mixed_page_beats: list[int] = field(default_factory=list)
    uncovered_core_block_ids: list[str] = field(default_factory=list)
    forward_dependency_errors: list[tuple[int, str]] = field(default_factory=list)
    granularity_error: str | None = None

    def summary(self) -> str:
        """Return a human-readable summary of any Gate 3 violations."""
        issues: list[str] = []
        if self.phantom_ids:
            issues.append(f"Unknown block_ids: {self.phantom_ids}")
        if self.mixed_page_beats:
            issues.append(f"Beats mixing pages in primary_block_ids: {self.mixed_page_beats}")
        if self.uncovered_core_block_ids:
            issues.append(f"Uncovered core blocks: {self.uncovered_core_block_ids}")
        if self.forward_dependency_errors:
            issues.append(f"Forward DAG dependencies: {self.forward_dependency_errors}")
        if self.granularity_error:
            issues.append(self.granularity_error)
        return "; ".join(issues) if issues else "ok"


@dataclass(frozen=True)
class Gate4Report:
    """Deterministic Gate 4 validation results for a Stage 4 WalkthroughStep."""

    passed: bool
    word_count: int
    max_words: int
    brevity_ok: bool
    ungrounded_numbers: list[str] = field(default_factory=list)
    phantom_block_ids: list[str] = field(default_factory=list)

    def summary(self) -> str:
        """Return a concise summary of Gate 4 issues."""
        issues: list[str] = []
        if not self.brevity_ok:
            issues.append(f"Explanation too long ({self.word_count} > {self.max_words} words)")
        if self.ungrounded_numbers:
            issues.append(f"Ungrounded numbers not in exact_content: {self.ungrounded_numbers}")
        if self.phantom_block_ids:
            issues.append(f"Phantom block_ids not in registry: {self.phantom_block_ids}")
        return "; ".join(issues) if issues else "ok"


def clamp_box(coords: list[int | float]) -> list[int] | None:
    """Clamp [ymin, xmin, ymax, xmax] to 0..1000; return None if degenerate."""
    if len(coords) != 4:
        return None
    ymin = max(0, min(1000, round(float(coords[0]))))
    xmin = max(0, min(1000, round(float(coords[1]))))
    ymax = max(0, min(1000, round(float(coords[2]))))
    xmax = max(0, min(1000, round(float(coords[3]))))
    if ymin >= ymax or xmin >= xmax:
        return None
    return [ymin, xmin, ymax, xmax]


def box_area_ratio(box: list[int]) -> float:
    """Return fraction of total normalized page area covered by box."""
    ymin, xmin, ymax, xmax = box
    return ((ymax - ymin) * (xmax - xmin)) / 1_000_000.0


def compute_iou(box_a: list[int], box_b: list[int]) -> float:
    """Compute Intersection-over-Union (IoU) for two [ymin, xmin, ymax, xmax] boxes."""
    ay1, ax1, ay2, ax2 = box_a
    by1, bx1, by2, bx2 = box_b

    inter_y1 = max(ay1, by1)
    inter_x1 = max(ax1, bx1)
    inter_y2 = min(ay2, by2)
    inter_x2 = min(ax2, bx2)

    if inter_y2 <= inter_y1 or inter_x2 <= inter_x1:
        return 0.0

    inter_area = float((inter_y2 - inter_y1) * (inter_x2 - inter_x1))
    area_a = float((ay2 - ay1) * (ax2 - ax1))
    area_b = float((by2 - by1) * (bx2 - bx1))
    union = area_a + area_b - inter_area
    if union <= 0.0:
        return 0.0
    return inter_area / union


def compute_spatial_anchor(box: list[int]) -> str:
    """Deterministically map box center onto a 3x3 page position grid."""
    ymin, xmin, ymax, xmax = box
    yc = (ymin + ymax) / 2.0
    xc = (xmin + xmax) / 2.0

    if yc < 333.33:
        v_pos = "top"
    elif yc <= 666.67:
        v_pos = "middle"
    else:
        v_pos = "bottom"

    if xc < 333.33:
        h_pos = "left"
    elif xc <= 666.67:
        h_pos = "center"
    else:
        h_pos = "right"

    return f"{v_pos}-{h_pos}"


def suppress_overlapping_candidates(
    candidates: list[tuple[BlockType, list[int], str, bool]],
    *,
    iou_threshold: float = 0.70,
) -> list[tuple[BlockType, list[int], str, bool]]:
    """Run greedy Non-Maximum Suppression keeping larger boxes when IoU > threshold."""
    ordered = sorted(candidates, key=lambda item: box_area_ratio(item[1]), reverse=True)
    kept: list[tuple[BlockType, list[int], str, bool]] = []
    for candidate in ordered:
        cand_box = candidate[1]
        if any(compute_iou(cand_box, prev[1]) > iou_threshold for prev in kept):
            continue
        kept.append(candidate)
    return kept


def normalize_and_filter_blocks(
    raw_blocks: list[tuple[BlockType, list[int | float], str, bool]],
    *,
    page_number: int,
    min_area_ratio: float = 0.005,
    iou_threshold: float = 0.70,
    exempt_min_area_indices: set[int] | None = None,
) -> list[PageBlock]:
    """Validate geometry, filter tiny noise, apply NMS, and build PageBlock list."""
    exempt = exempt_min_area_indices or set()
    valid_candidates: list[tuple[BlockType, list[int], str, bool]] = []
    for idx, (b_type, raw_box, brief, needs_hires) in enumerate(raw_blocks):
        clamped = clamp_box(raw_box)
        if clamped is None:
            continue
        if idx not in exempt and box_area_ratio(clamped) < min_area_ratio:
            continue
        cleaned_brief = brief.strip() or f"{b_type} region"
        valid_candidates.append((b_type, clamped, cleaned_brief, needs_hires))

    deduped = suppress_overlapping_candidates(valid_candidates, iou_threshold=iou_threshold)
    deduped.sort(key=lambda item: (item[1][0], item[1][1]))

    blocks: list[PageBlock] = []
    for idx, (b_type, box, brief, needs_hires) in enumerate(deduped, start=1):
        blocks.append(
            PageBlock(
                block_id=f"P{page_number}_B{idx}",
                type=b_type,
                box=box,
                spatial_anchor=compute_spatial_anchor(box),
                brief_content=brief,
                needs_hires_read=needs_hires or (b_type in HIRES_REQUIRED_TYPES),
            )
        )
    return blocks


def _box_to_pixels(box: list[int], width: int, height: int) -> tuple[int, int, int, int]:
    ymin, xmin, ymax, xmax = box
    py1 = max(0, min(height, round(ymin * height / 1000.0)))
    px1 = max(0, min(width, round(xmin * width / 1000.0)))
    py2 = max(0, min(height, round(ymax * height / 1000.0)))
    px2 = max(0, min(width, round(xmax * width / 1000.0)))
    return py1, px1, py2, px2


def _build_box_union_mask(shape: tuple[int, int], boxes: list[list[int]]) -> np.ndarray:
    height, width = shape
    union_mask = np.zeros((height, width), dtype=np.uint8)
    for box in boxes:
        py1, px1, py2, px2 = _box_to_pixels(box, width, height)
        if py2 > py1 and px2 > px1:
            union_mask[py1:py2, px1:px2] = 255
    return union_mask


def compute_ink_coverage(ink_mask: np.ndarray, boxes: list[list[int]]) -> float:
    """Compute fraction of foreground ink pixels covered by at least one bounding box."""
    total_ink = int(np.count_nonzero(ink_mask))
    if total_ink == 0:
        return 1.0
    if not boxes:
        return 0.0
    union_mask = _build_box_union_mask((ink_mask.shape[0], ink_mask.shape[1]), boxes)
    covered_ink = int(np.count_nonzero((ink_mask > 0) & (union_mask > 0)))
    return round(min(1.0, covered_ink / float(total_ink)), 4)


def find_largest_uncovered_cluster(
    ink_mask: np.ndarray,
    boxes: list[list[int]],
    *,
    padding_norm: int = 35,
    min_cluster_pixels: int = 30,
) -> list[int] | None:
    """Locate the largest contiguous cluster of ink outside all detected boxes."""
    height, width = ink_mask.shape[:2]
    uncovered = (ink_mask > 0).astype(np.uint8) * 255
    if boxes:
        union_mask = _build_box_union_mask((height, width), boxes)
        uncovered[union_mask > 0] = 0

    if int(np.count_nonzero(uncovered)) < min_cluster_pixels:
        return None

    # Dilate nearby strokes so adjacent words/equations merge into one coherent cluster.
    kernel = np.ones((15, 15), np.uint8)
    grouped = cv2.dilate(uncovered, kernel, iterations=2)
    num_labels, _, stats, _ = cv2.connectedComponentsWithStats(grouped, connectivity=8)

    best_idx = -1
    best_area = 0
    for label_idx in range(1, num_labels):
        area = int(stats[label_idx, cv2.CC_STAT_AREA])
        if area > best_area:
            best_area = area
            best_idx = label_idx

    if best_idx == -1:
        return None

    x = int(stats[best_idx, cv2.CC_STAT_LEFT])
    y = int(stats[best_idx, cv2.CC_STAT_TOP])
    w = int(stats[best_idx, cv2.CC_STAT_WIDTH])
    h = int(stats[best_idx, cv2.CC_STAT_HEIGHT])

    ymin = max(0, round((y / float(height)) * 1000.0) - padding_norm)
    xmin = max(0, round((x / float(width)) * 1000.0) - padding_norm)
    ymax = min(1000, round(((y + h) / float(height)) * 1000.0) + padding_norm)
    xmax = min(1000, round(((x + w) / float(width)) * 1000.0) + padding_norm)
    return clamp_box([ymin, xmin, ymax, xmax])


def build_block_registry(pages: list[PageInfo]) -> dict[str, tuple[int, PageBlock]]:
    """Map every block_id across pages to (page_number, PageBlock)."""
    registry: dict[str, tuple[int, PageBlock]] = {}
    for page in pages:
        for block in page.blocks:
            registry[block.block_id] = (page.page_number, block)
    return registry


def validate_teaching_beats(
    beats: list[TeachingBeat],
    pages: list[PageInfo],
) -> Gate3Report:
    """Run deterministic Gate 3 checks on Stage 3 TeachingBeats."""
    registry = build_block_registry(pages)
    total_blocks = len(registry)

    if not beats:
        return Gate3Report(
            passed=False,
            granularity_error="At least 1 TeachingBeat is required.",
        )

    phantom_ids: list[str] = []
    mixed_page_beats: list[int] = []
    forward_errors: list[tuple[int, str]] = []
    covered_primary_ids: set[str] = set()

    # Map each primary block_id to its earliest 1-based beat index so non-core context
    # blocks (e.g. problem_statement) can be cited in Beat 1's dependency_block_ids.
    earliest_primary_beat: dict[str, int] = {}
    for pos, beat in enumerate(beats, start=1):
        for bid in beat.primary_block_ids:
            if bid in registry and bid not in earliest_primary_beat:
                earliest_primary_beat[bid] = pos

    for pos, beat in enumerate(beats, start=1):
        primary_pages: set[int] = set()
        for bid in beat.primary_block_ids:
            if bid not in registry:
                if bid not in phantom_ids:
                    phantom_ids.append(bid)
            else:
                page_num, _ = registry[bid]
                primary_pages.add(page_num)
                covered_primary_ids.add(bid)

        if len(primary_pages) > 1:
            mixed_page_beats.append(beat.beat_number)

        for dep_id in beat.dependency_block_ids:
            if dep_id not in registry:
                if dep_id not in phantom_ids:
                    phantom_ids.append(dep_id)
            elif dep_id in earliest_primary_beat and earliest_primary_beat[dep_id] > pos:
                forward_errors.append((beat.beat_number, dep_id))

    uncovered_core = [
        bid
        for bid, (_, block) in registry.items()
        if block.type in CORE_BLOCK_TYPES and bid not in covered_primary_ids
    ]

    min_beats = 2 if total_blocks >= 2 else 1
    granularity_error: str | None = None
    if total_blocks > 0:
        if len(beats) < min_beats:
            granularity_error = f"Expected at least {min_beats} beats, got {len(beats)}."
        elif len(beats) > 10:
            granularity_error = f"Expected at most 10 beats, got {len(beats)}."

    passed = not (
        phantom_ids
        or mixed_page_beats
        or uncovered_core
        or forward_errors
        or granularity_error
    )
    return Gate3Report(
        passed=passed,
        phantom_ids=phantom_ids,
        mixed_page_beats=mixed_page_beats,
        uncovered_core_block_ids=uncovered_core,
        forward_dependency_errors=forward_errors,
        granularity_error=granularity_error,
    )


def count_words(text: str) -> int:
    """Count whitespace-delimited words in a step explanation."""
    return len(text.split())


def extract_numeric_tokens(text: str, *, strip_structural: bool = True) -> list[str]:
    """Extract numeric literals and variable coefficients while preserving minus signs."""
    cleaned = text
    if strip_structural:
        cleaned = _STRUCTURAL_NUMBER_RE.sub(" ", cleaned)
        cleaned = _ORDINAL_RE.sub(" ", cleaned)
    cleaned = _UNSPACED_MINUS_RE.sub(" -", cleaned)

    seen: list[str] = []
    for regex in (_STANDALONE_NUMBER_RE, _COEFF_NUMBER_RE):
        for match in regex.findall(cleaned):
            if match not in seen:
                seen.append(match)
    return seen


def validate_walkthrough_step(
    step: WalkthroughStep,
    *,
    tone: ToneType,
    grounded_texts: list[str],
    valid_block_ids: set[str] | None = None,
) -> Gate4Report:
    """Run deterministic Gate 4 brevity, numeric grounding, and phantom block_id checks."""
    max_words = TONE_MAX_WORDS[tone]
    words = count_words(step.explanation)
    brevity_ok = words <= max_words

    grounded_blob = "\n".join(grounded_texts)
    grounded_nums = set(extract_numeric_tokens(grounded_blob, strip_structural=False))

    combined_step_text = " ".join(
        part for part in (step.explanation, step.visual_callout, step.why_this_matters) if part
    )
    ungrounded: list[str] = []
    for token in extract_numeric_tokens(combined_step_text, strip_structural=True):
        if token not in grounded_nums and token not in ungrounded:
            ungrounded.append(token)

    phantom_block_ids: list[str] = []
    if valid_block_ids is not None:
        cited_ids = [
            *step.primary_block_ids,
            *step.dependency_block_ids,
            *_BLOCK_ID_RE.findall(combined_step_text),
        ]
        for bid in cited_ids:
            if bid not in valid_block_ids and bid not in phantom_block_ids:
                phantom_block_ids.append(bid)

    passed = brevity_ok and len(ungrounded) == 0 and len(phantom_block_ids) == 0
    return Gate4Report(
        passed=passed,
        word_count=words,
        max_words=max_words,
        brevity_ok=brevity_ok,
        ungrounded_numbers=ungrounded,
        phantom_block_ids=phantom_block_ids,
    )


def validate_block_references(
    block_ids: list[str],
    pages: list[PageInfo],
) -> tuple[list[str], list[HighlightRef]]:
    """Filter reference_block_ids to Stage 2 registry entries and build HighlightRefs."""
    registry = build_block_registry(pages)
    valid_ids: list[str] = []
    highlights: list[HighlightRef] = []
    for bid in block_ids:
        if bid in registry and bid not in valid_ids:
            page_num, block = registry[bid]
            valid_ids.append(bid)
            highlights.append(
                HighlightRef(
                    page_number=page_num,
                    block_id=bid,
                    box=list(block.box),
                    label=f"Page {page_num} ({block.spatial_anchor})",
                )
            )
    return valid_ids, highlights
