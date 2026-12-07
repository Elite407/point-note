import pytest
from pydantic import ValidationError

from app.models.schemas import (
    AskRequest,
    PageBlock,
    QuotaStatus,
    QuotaWindow,
    TeachingBeat,
    WalkthroughStep,
)


def test_page_block_valid_bounding_box() -> None:
    block = PageBlock(
        block_id="P1_B1",
        type="table",
        box=[745, 15, 995, 720],
        spatial_anchor="bottom-center",
        brief_content="Initial simplex table",
        needs_hires_read=True,
    )
    assert block.box == [745, 15, 995, 720]
    assert block.needs_hires_read is True


@pytest.mark.parametrize(
    "bad_box",
    [
        [10, 20, 30],  # wrong length
        [-1, 20, 100, 200],  # below 0
        [10, 20, 1001, 200],  # above 1000
        [500, 10, 500, 200],  # ymin == ymax
        [600, 10, 500, 200],  # ymin > ymax
        [10, 300, 200, 300],  # xmin == xmax
    ],
)
def test_invalid_bounding_box_rejected(bad_box: list[int]) -> None:
    with pytest.raises(ValidationError):
        PageBlock(
            block_id="P1_B1",
            type="equation_block",
            box=bad_box,
            spatial_anchor="top-left",
            brief_content="Invalid box test",
        )


def test_walkthrough_and_ask_models() -> None:
    beat = TeachingBeat(
        beat_number=1,
        title="Flip constraints",
        primary_block_ids=["P1_B2"],
        dependency_block_ids=["P1_B1"],
        pedagogical_goal="Show why >= flips to <=",
    )
    step = WalkthroughStep(
        step_number=1,
        title=beat.title,
        page_number=1,
        primary_boxes=[[240, 40, 365, 620]],
        dependency_boxes=[[45, 70, 235, 780]],
        spatial_cue="Upper-middle of Page 1",
        visual_callout="Look at the arrow below the constraints",
        explanation="Multiply by -1 so slack variables stay clean.",
    )
    ask = AskRequest(page_number=1, selected_box=[240, 40, 365, 620], question="Why flip sign?")
    quota = QuotaStatus(
        user_id="local-dev",
        plan="free",
        key_mode="platform",
        session=QuotaWindow(used=3, limit=18, remaining=15),
        daily=QuotaWindow(used=3, limit=15, remaining=12),
        weekly=QuotaWindow(used=3, limit=60, remaining=57),
    )
    assert step.page_number == 1
    assert ask.tone == "friend"
    assert ask.language == "english"
    assert quota.daily.remaining == 12
