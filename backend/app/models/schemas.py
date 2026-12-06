from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field

BlockType = Literal[
    "title",
    "problem_statement",
    "derivation_step",
    "equation_block",
    "matrix",
    "table",
    "diagram",
    "margin_note",
    "arrow_annotation",
]
ToneType = Literal["friend", "prof", "exam_cram"]
LanguageType = Literal["english", "hinglish"]
PlanTier = Literal["free", "pro", "byok"]
KeyMode = Literal["platform", "byok"]


def validate_bounding_box(coords: list[int]) -> list[int]:
    """Validate normalized [ymin, xmin, ymax, xmax] coordinates on a 0..1000 scale."""
    if len(coords) != 4:
        raise ValueError("BoundingBox must contain exactly 4 integers: [ymin, xmin, ymax, xmax].")
    ymin, xmin, ymax, xmax = coords
    if any(value < 0 or value > 1000 for value in coords):
        raise ValueError("BoundingBox coordinates must be within [0, 1000].")
    if ymin >= ymax:
        raise ValueError("BoundingBox requires ymin < ymax.")
    if xmin >= xmax:
        raise ValueError("BoundingBox requires xmin < xmax.")
    return coords


BoundingBox = Annotated[list[int], AfterValidator(validate_bounding_box)]


class PageBlock(BaseModel):
    """Atomic semantic region detected on a single page during Stage 2."""

    block_id: str = Field(min_length=1)
    type: BlockType
    box: BoundingBox
    spatial_anchor: str = Field(min_length=1)
    brief_content: str = Field(min_length=1)
    exact_content: str | None = None
    needs_hires_read: bool = False


class PageInfo(BaseModel):
    """Normalized page metadata and segmented blocks stored in session.json."""

    page_number: int = Field(ge=1)
    display_url: str = Field(min_length=1)
    hires_path: str = Field(min_length=1)
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    sharpness_score: float = Field(ge=0.0)
    is_blurry: bool = False
    ink_coverage: float = Field(default=0.0, ge=0.0, le=1.0)
    blocks: list[PageBlock] = Field(default_factory=list)


class TeachingBeat(BaseModel):
    """Logical pedagogical unit planned in Stage 3 across verified blocks."""

    beat_number: int = Field(ge=1)
    title: str = Field(min_length=1)
    primary_block_ids: list[str] = Field(min_length=1)
    dependency_block_ids: list[str] = Field(default_factory=list)
    pedagogical_goal: str = Field(min_length=1)
    relation_to_next: str = ""


class WalkthroughStep(BaseModel):
    """Grounded explanation step rendered in the UI for a selected persona/language."""

    step_number: int = Field(ge=1)
    title: str = Field(min_length=1)
    page_number: int = Field(ge=1)
    primary_boxes: list[BoundingBox] = Field(min_length=1)
    dependency_boxes: list[BoundingBox] = Field(default_factory=list)
    spatial_cue: str = Field(min_length=1)
    visual_callout: str = Field(min_length=1)
    explanation: str = Field(min_length=1)
    why_this_matters: str = ""


class WalkthroughVariant(BaseModel):
    """Cached walkthrough output keyed by tone and language."""

    tone: ToneType = "friend"
    language: LanguageType = "english"
    steps: list[WalkthroughStep] = Field(default_factory=list)


class SessionInfo(BaseModel):
    """Complete persisted session state."""

    session_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    pages: list[PageInfo] = Field(default_factory=list)
    beats: list[TeachingBeat] = Field(default_factory=list)
    walkthroughs: dict[str, WalkthroughVariant] = Field(default_factory=dict)
    created_at: str = Field(min_length=1)


class AskRequest(BaseModel):
    """Request payload for Stage 5 Circle & Ask queries."""

    page_number: int = Field(ge=1)
    selected_box: BoundingBox
    question: str = Field(min_length=1, max_length=1000)
    tone: ToneType = "friend"
    language: LanguageType = "english"


class HighlightRef(BaseModel):
    """Verified page coordinate linked inside an AskResponse."""

    page_number: int = Field(ge=1)
    block_id: str | None = None
    box: BoundingBox
    label: str = ""


class AskResponse(BaseModel):
    """Grounded response returned by Stage 5 Circle & Ask."""

    answer: str = Field(min_length=1)
    spatial_cue: str = Field(min_length=1)
    reference_block_ids: list[str] = Field(default_factory=list)
    highlight_boxes: list[HighlightRef] = Field(default_factory=list)


class QuotaWindow(BaseModel):
    """Remaining and consumed credits for a single time/scope window."""

    used: int = Field(ge=0)
    limit: int | None = None
    remaining: int | None = None


class QuotaStatus(BaseModel):
    """User credit balances across session, daily, and weekly windows."""

    user_id: str = Field(min_length=1)
    plan: PlanTier = "free"
    key_mode: KeyMode = "platform"
    session: QuotaWindow
    daily: QuotaWindow
    weekly: QuotaWindow


class TokenUsage(BaseModel):
    """Observed token usage and computed platform credits for a single LLM call."""

    prompt_tokens: int = Field(default=0, ge=0)
    candidates_tokens: int = Field(default=0, ge=0)
    cached_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    credits_charged: int = Field(default=0, ge=0)
