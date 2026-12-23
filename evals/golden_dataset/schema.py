from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, model_validator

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
HIRES_REQUIRED_TYPES: set[str] = {"table", "matrix", "equation_block", "derivation_step"}
PageCategory = Literal[
    "math_table",
    "handwritten_style_math",
    "handwritten_style_theory",
    "dense_pdf",
    "crowded_slide",
    "diagram_physics",
]
SourceOrigin = Literal["synthetic", "real_photo", "real_pdf", "real_slide"]
Modality = Literal["photo", "pdf", "slides"]


def _validate_box(coords: list[int]) -> list[int]:
    if len(coords) != 4:
        raise ValueError("box must contain exactly 4 integers: [ymin, xmin, ymax, xmax].")
    ymin, xmin, ymax, xmax = coords
    if any(v < 0 or v > 1000 for v in coords):
        raise ValueError("box coordinates must stay within [0, 1000].")
    if ymin >= ymax or xmin >= xmax:
        raise ValueError("box requires ymin < ymax and xmin < xmax.")
    return coords


class GoldenBlock(BaseModel):
    """Ground-truth labeled region on an evaluation page."""

    block_id: str = Field(min_length=1)
    type: BlockType
    box: list[int]
    needs_hires_read: bool = False
    label: str = Field(min_length=1)
    exact_text: str = Field(min_length=1)
    reference_symbols: list[str] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_block_rules(self) -> "GoldenBlock":
        _validate_box(self.box)
        if self.needs_hires_read and self.type in HIRES_REQUIRED_TYPES:
            if not self.reference_symbols:
                raise ValueError(
                    f"Block {self.block_id!r} ({self.type}) requires non-empty reference_symbols."
                )
        return self


class GoldenAskQuery(BaseModel):
    """Circle & Ask evaluation query for Stage 5 Recall@K / Precision@K."""

    query_id: str = Field(min_length=1)
    selected_box: list[int]
    question: str = Field(min_length=1)
    relevant_block_ids: list[str] = Field(min_length=1)
    expected_terms: list[str] = Field(min_length=1)

    @model_validator(mode="after")
    def _check_query_box(self) -> "GoldenAskQuery":
        _validate_box(self.selected_box)
        return self


class GoldenPage(BaseModel):
    """Complete ground-truth annotation for a single golden evaluation page."""

    page_id: str = Field(min_length=1)
    image_file: str = Field(min_length=1)
    category: PageCategory
    source_origin: SourceOrigin
    modality: Modality
    group_id: str | None = None
    page_number: int = Field(default=1, ge=1)
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    blocks: list[GoldenBlock] = Field(min_length=1)
    ask_queries: list[GoldenAskQuery] = Field(default_factory=list)
    notes: str = ""

    @model_validator(mode="after")
    def _check_unique_ids_and_queries(self) -> "GoldenPage":
        block_ids = [b.block_id for b in self.blocks]
        if len(block_ids) != len(set(block_ids)):
            raise ValueError(f"Duplicate block_id found in page {self.page_id!r}.")
        valid_ids = set(block_ids)
        for query in self.ask_queries:
            missing = [bid for bid in query.relevant_block_ids if bid not in valid_ids]
            if missing:
                raise ValueError(
                    f"Query {query.query_id!r} references unknown block_ids: {missing}"
                )
        return self


class ManifestEntry(BaseModel):
    """Lightweight pointer inside manifest.json to a page image and its label JSON."""

    page_id: str = Field(min_length=1)
    image_file: str = Field(min_length=1)
    label_file: str = Field(min_length=1)
    category: PageCategory
    source_origin: SourceOrigin


class GoldenManifest(BaseModel):
    """Top-level manifest describing the golden evaluation dataset."""

    dataset_version: str = Field(min_length=1)
    description: str = Field(min_length=1)
    pages: list[ManifestEntry] = Field(min_length=1)


def resolve_dataset_dir() -> Path:
    """Return the canonical evals/golden_dataset directory path."""
    return Path(__file__).resolve().parent
