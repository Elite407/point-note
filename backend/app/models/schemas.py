from typing import Annotated, Any, Literal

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


class HighlightRef(BaseModel):
    """Verified page coordinate linked inside a WalkthroughStep or AskResponse."""

    page_number: int = Field(ge=1)
    block_id: str | None = None
    box: BoundingBox
    label: str = ""


class WalkthroughStep(BaseModel):
    """Grounded explanation step rendered in the UI for a selected persona/language."""

    step_number: int = Field(ge=1)
    title: str = Field(min_length=1)
    page_number: int = Field(ge=1)
    primary_boxes: list[BoundingBox] = Field(min_length=1)
    dependency_boxes: list[BoundingBox] = Field(default_factory=list)
    primary_block_ids: list[str] = Field(default_factory=list)
    dependency_block_ids: list[str] = Field(default_factory=list)
    dependency_refs: list[HighlightRef] = Field(default_factory=list)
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
    owner_user_id: str = ""
    title: str = Field(min_length=1)
    topic_summary: str = ""
    source_hash: str = ""
    pages: list[PageInfo] = Field(default_factory=list)
    beats: list[TeachingBeat] = Field(default_factory=list)
    walkthroughs: dict[str, WalkthroughVariant] = Field(default_factory=dict)
    created_at: str = Field(min_length=1)


class AskMessage(BaseModel):
    """Single prior conversation turn for multi-turn Circle & Ask follow-ups."""

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=2000)


class AskRequest(BaseModel):
    """Request payload for Stage 5 Circle & Ask queries."""

    page_number: int = Field(ge=1)
    selected_box: BoundingBox
    question: str = Field(min_length=1, max_length=1000)
    tone: ToneType = "friend"
    language: LanguageType = "english"
    conversation_history: list[AskMessage] = Field(default_factory=list, max_length=12)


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
    saved_byok_hint: str | None = None
    max_pages_per_session: int = 5
    allowed_tones: list[ToneType] = Field(default_factory=lambda: ["friend"])
    allowed_languages: list[LanguageType] = Field(default_factory=lambda: ["english"])


class TokenUsage(BaseModel):
    """Observed token usage and computed platform credits for a single LLM call."""

    prompt_tokens: int = Field(default=0, ge=0)
    candidates_tokens: int = Field(default=0, ge=0)
    cached_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    credits_charged: int = Field(default=0, ge=0)


class ByokValidateRequest(BaseModel):
    """Request payload to validate (and optionally save encrypted) a user Gemini API key."""

    api_key: str = Field(min_length=8, max_length=256)
    save: bool = False


class AuthSessionResponse(BaseModel):
    """Response returned when establishing an authenticated session cookie/token."""

    user_id: str = Field(min_length=1)
    authenticated: bool = True
    token: str = Field(min_length=1)


class SignupRequest(BaseModel):
    """Create an email + password account."""

    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=8, max_length=128)
    display_name: str = Field(default="", max_length=80)


class LoginRequest(BaseModel):
    """Sign in with email + password."""

    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=128)


class GoogleSignInRequest(BaseModel):
    """Sign in with a Google Identity ID token."""

    credential: str = Field(min_length=16, max_length=8192)


class ChangePasswordRequest(BaseModel):
    """Set a new password; the current one is required when the account has one."""

    current_password: str = Field(default="", max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class DeleteAccountRequest(BaseModel):
    """Confirm account deletion by typing the account email, plus the password if set."""

    confirm_email: str = Field(min_length=3, max_length=254)
    password: str = Field(default="", max_length=128)


class UserProfile(BaseModel):
    """Who the caller is. Guests have no email."""

    user_id: str = Field(min_length=1)
    is_guest: bool = True
    email: str | None = None
    display_name: str = ""
    has_password: bool = False
    has_google: bool = False
    created_at: str | None = None
    password_removed: bool = False


class PublicConfig(BaseModel):
    """Settings the website needs before anyone signs in."""

    accounts_available: bool
    google_client_id: str = ""
    platform_ai_available: bool = False
    slides_supported: bool = True
    max_upload_bytes: int
    free_plan: dict[str, int]
    byok_max_pages: int


class RenameSessionRequest(BaseModel):
    """Rename a saved study session."""

    title: str = Field(min_length=1, max_length=120)


class ByokValidateResponse(BaseModel):
    """Validation result for a user-supplied BYOK key (never contains the raw key)."""

    valid: bool
    key_hint: str
    saved: bool = False
    message: str


class StageTraceEvent(BaseModel):
    """Execution telemetry and gate verification outcome for one pipeline stage."""

    stage: str = Field(min_length=1)
    status: Literal["passed", "repaired", "skipped", "failed"] = "passed"
    duration_ms: float = Field(default=0.0, ge=0.0)
    cache_hit: bool = False
    tokens: TokenUsage = Field(default_factory=TokenUsage)
    details: dict[str, Any] = Field(default_factory=dict)


class PipelineTrace(BaseModel):
    """Full provable execution trace persisted to pipeline_trace.json."""

    session_id: str = Field(min_length=1)
    events: list[StageTraceEvent] = Field(default_factory=list)
    updated_at: str = Field(min_length=1)


class JobAcceptedResponse(BaseModel):
    """Response returned when uploading with async_mode=true."""

    job_id: str = Field(min_length=1)
    session_id: str = Field(min_length=1)
    status: Literal["queued", "processing", "completed", "failed"] = "queued"
