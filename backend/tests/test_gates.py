import numpy as np
import pytest

from app.models.schemas import PageBlock, PageInfo, TeachingBeat, WalkthroughStep
from app.services.gates import (
    CORE_BLOCK_TYPES,
    HIRES_REQUIRED_TYPES,
    TONE_MAX_WORDS,
    box_area_ratio,
    clamp_box,
    compute_ink_coverage,
    compute_iou,
    find_largest_uncovered_cluster,
    normalize_and_filter_blocks,
    validate_block_references,
    validate_teaching_beats,
    validate_walkthrough_step,
)


def _make_block(
    block_id: str,
    block_type: str,
    box: list[int] | None = None,
    *,
    anchor: str = "top-center",
    brief: str = "Block summary",
    exact: str | None = None,
) -> PageBlock:
    return PageBlock(
        block_id=block_id,
        type=block_type,  # type: ignore[arg-type]
        box=box or [100, 100, 300, 800],
        spatial_anchor=anchor,
        brief_content=brief,
        exact_content=exact,
    )


def _make_page(page_number: int, blocks: list[PageBlock]) -> PageInfo:
    return PageInfo(
        page_number=page_number,
        display_url=f"/static/sessions/s1/page_{page_number:03d}_display.png",
        hires_path=f"/tmp/page_{page_number:03d}_hires.png",
        width=1000,
        height=1000,
        sharpness_score=500.0,
        ink_coverage=0.95,
        blocks=blocks,
    )


def _make_step(
    *,
    explanation: str = "Check -3.5 in row 1.",
    visual_callout: str = "Top block",
    why_this_matters: str = "",
    primary_block_ids: list[str] | None = None,
    dependency_block_ids: list[str] | None = None,
) -> WalkthroughStep:
    return WalkthroughStep(
        step_number=1,
        title="Step title",
        page_number=1,
        primary_boxes=[[100, 100, 300, 800]],
        primary_block_ids=primary_block_ids or [],
        dependency_block_ids=dependency_block_ids or [],
        spatial_cue="Page 1 (top-center)",
        visual_callout=visual_callout,
        explanation=explanation,
        why_this_matters=why_this_matters,
    )


class TestClampBoxAndIoU:
    def test_clamps_out_of_range_and_rounds_floats(self) -> None:
        assert clamp_box([-25.4, -0.1, 1005.6, 999.7]) == [0, 0, 1000, 1000]
        assert clamp_box([10.4, 20.6, 300.5, 400.2]) == [10, 21, 300, 400]
        assert clamp_box([0, 0, 1000, 1000]) == [0, 0, 1000, 1000]

    @pytest.mark.parametrize(
        "coords",
        [
            [],
            [0, 0, 100],
            [0, 0, 100, 100, 200],
            [500, 100, 500, 800],  # ymin == ymax
            [600, 100, 400, 800],  # ymin > ymax
            [100, 300, 500, 300],  # xmin == xmax
            [100, 700, 500, 200],  # xmin > xmax
            [-50, 10, -10, 90],  # clamped entirely to y=0
            [1010, 10, 1050, 90],  # clamped entirely to y=1000
            [10, 1000, 90, 1200],  # clamped entirely to x=1000
        ],
    )
    def test_rejects_invalid_or_degenerate_boxes(self, coords: list[int | float]) -> None:
        assert clamp_box(coords) is None

    def test_area_ratio_and_iou_boundaries(self) -> None:
        assert box_area_ratio([0, 0, 1000, 1000]) == 1.0
        assert box_area_ratio([0, 0, 100, 50]) == pytest.approx(0.005)
        assert compute_iou([0, 0, 100, 100], [100, 0, 200, 100]) == 0.0
        assert compute_iou([0, 0, 100, 100], [0, 0, 100, 70]) == pytest.approx(0.70)
        assert compute_iou([0, 0, 100, 100], [0, 0, 100, 71]) == pytest.approx(0.71)


class TestNormalizeAndFilterBlocks:
    def test_nms_threshold_is_strictly_greater_than_0_70(self) -> None:
        exact_070 = [
            ("title", [0, 0, 100, 100], "Outer box", False),
            ("margin_note", [0, 0, 100, 70], "Exact 0.70 IoU box", False),
        ]
        kept_exact = normalize_and_filter_blocks(exact_070, page_number=1)
        assert len(kept_exact) == 2

        above_070 = [
            ("margin_note", [0, 0, 100, 71], "Smaller 0.71 IoU box", False),
            ("title", [0, 0, 100, 100], "Larger box listed second", False),
        ]
        kept_above = normalize_and_filter_blocks(above_070, page_number=1)
        assert len(kept_above) == 1
        assert kept_above[0].type == "title"
        assert kept_above[0].box == [0, 0, 100, 100]

    def test_tiny_noise_filtering_and_exempt_indices(self) -> None:
        raw = [
            ("margin_note", [0, 0, 70, 70], "Below 0.005 (0.0049)", False),
            ("margin_note", [100, 0, 170, 70], "Exempt tiny speck", False),
            ("title", [200, 0, 300, 50], "Exact 0.005 threshold", False),
            ("diagram", [500, 500, 500, 600], "Degenerate box", False),
            ("diagram", [400, 100, 600, 400], "   ", False),
        ]
        blocks = normalize_and_filter_blocks(
            raw,
            page_number=3,
            min_area_ratio=0.005,
            exempt_min_area_indices={1},
        )
        assert [b.block_id for b in blocks] == ["P3_B1", "P3_B2", "P3_B3"]
        assert blocks[0].brief_content == "Exempt tiny speck"
        assert blocks[1].brief_content == "Exact 0.005 threshold"
        assert blocks[2].brief_content == "diagram region"

    def test_custom_iou_threshold_and_hires_flag_enforcement(self) -> None:
        raw = [
            ("diagram", [0, 0, 200, 200], "Outer diagram", False),
            ("title", [0, 0, 200, 100], "Half overlap (IoU=0.50)", False),
            ("diagram", [400, 0, 500, 200], "Explicit hires diagram", True),
            ("derivation_step", [600, 0, 700, 200], "Step", False),
            ("equation_block", [720, 0, 800, 200], "Equation", False),
            ("matrix", [820, 0, 900, 200], "Matrix", False),
            ("table", [910, 0, 990, 200], "Table", False),
        ]
        blocks = normalize_and_filter_blocks(raw, page_number=2, iou_threshold=0.45)
        types = [b.type for b in blocks]
        assert types == [
            "diagram",
            "diagram",
            "derivation_step",
            "equation_block",
            "matrix",
            "table",
        ]
        for block in blocks:
            if block.type in HIRES_REQUIRED_TYPES:
                assert block.needs_hires_read is True
        assert blocks[0].needs_hires_read is False
        assert blocks[1].needs_hires_read is True


class TestInkCoverageAndUncoveredCluster:
    def test_full_partial_empty_and_overlapping_boxes(self) -> None:
        empty_mask = np.zeros((200, 300), dtype=np.uint8)
        assert compute_ink_coverage(empty_mask, []) == 1.0
        assert compute_ink_coverage(empty_mask, [[10, 10, 50, 50]]) == 1.0

        # Non-square 400x800 mask with two equal 100x100 ink squares:
        #   top-left square:     y=40..140 (100..350 norm), x=80..180 (100..225 norm)
        #   bottom-right square: y=280..380 (700..950 norm), x=600..700 (750..875 norm)
        mask = np.zeros((400, 800), dtype=np.uint8)
        mask[40:140, 80:180] = 255
        mask[280:380, 600:700] = 255

        assert compute_ink_coverage(mask, []) == 0.0
        assert compute_ink_coverage(mask, [[100, 100, 350, 225]]) == 0.5
        # Overlapping copies of the same region must not double-count ink
        assert compute_ink_coverage(mask, [[100, 100, 350, 225], [100, 100, 350, 225]]) == 0.5
        # Disjoint union covers 100%
        assert compute_ink_coverage(mask, [[100, 100, 350, 225], [700, 750, 950, 875]]) == 1.0
        # Single full-page box covers 100%
        assert compute_ink_coverage(mask, [[0, 0, 1000, 1000]]) == 1.0

    def test_uncovered_cluster_selects_largest_and_respects_min_pixels(self) -> None:
        empty_mask = np.zeros((400, 400), dtype=np.uint8)
        assert find_largest_uncovered_cluster(empty_mask, []) is None

        # Only 20 ink pixels -> below default min_cluster_pixels=30
        speck_mask = np.zeros((400, 400), dtype=np.uint8)
        speck_mask[10:14, 10:15] = 255
        assert find_largest_uncovered_cluster(speck_mask, [], min_cluster_pixels=30) is None
        assert find_largest_uncovered_cluster(speck_mask, [], min_cluster_pixels=10) is not None

        # Non-square 400x800 mask with one small uncovered cluster and one large corner cluster
        mask = np.zeros((400, 800), dtype=np.uint8)
        mask[20:40, 20:60] = 255  # 800 px (small, top-left)
        mask[300:395, 650:795] = 255  # 13,775 px (large, bottom-right)
        cluster = find_largest_uncovered_cluster(mask, [], padding_norm=35)
        assert cluster is not None
        # Should pick bottom-right cluster and clamp padded xmax/ymax cleanly to 1000
        assert cluster[0] >= 650 and cluster[1] >= 700
        assert cluster[2] == 1000 and cluster[3] == 1000

        # Once the large cluster is covered, the remaining small cluster is returned
        small_cluster = find_largest_uncovered_cluster(mask, [cluster], padding_norm=35)
        assert small_cluster is not None
        assert small_cluster[0] == 0 and small_cluster[1] == 0
        assert small_cluster[2] < 300 and small_cluster[3] < 300

        # Covering both yields None
        assert find_largest_uncovered_cluster(mask, [cluster, small_cluster]) is None


class TestGate3ValidateTeachingBeats:
    def test_empty_and_single_block_granularity(self) -> None:
        one_page = [_make_page(1, [_make_block("P1_B1", "title")])]
        empty_report = validate_teaching_beats([], one_page)
        assert empty_report.passed is False
        assert empty_report.granularity_error is not None
        assert empty_report.summary() != "ok"

        single_beat = [
            TeachingBeat(
                beat_number=1,
                title="Intro",
                primary_block_ids=["P1_B1"],
                pedagogical_goal="Read title",
            )
        ]
        ok_report = validate_teaching_beats(single_beat, one_page)
        assert ok_report.passed is True
        assert ok_report.summary() == "ok"

    def test_granularity_min_two_and_max_ten_cap(self) -> None:
        blocks = [_make_block(f"P1_B{i}", "margin_note") for i in range(1, 13)]
        pages = [_make_page(1, blocks)]

        too_few = [
            TeachingBeat(
                beat_number=1,
                title="Everything",
                primary_block_ids=["P1_B1"],
                pedagogical_goal="Too coarse",
            )
        ]
        r_few = validate_teaching_beats(too_few, pages)
        assert r_few.passed is False
        assert r_few.granularity_error == "Expected at least 2 beats, got 1."

        exactly_ten = [
            TeachingBeat(
                beat_number=i,
                title=f"Beat {i}",
                primary_block_ids=[f"P1_B{i}"],
                pedagogical_goal="Step",
            )
            for i in range(1, 11)
        ]
        assert validate_teaching_beats(exactly_ten, pages).passed is True

        eleven = [
            TeachingBeat(
                beat_number=i,
                title=f"Beat {i}",
                primary_block_ids=[f"P1_B{i}"],
                pedagogical_goal="Step",
            )
            for i in range(1, 12)
        ]
        r_many = validate_teaching_beats(eleven, pages)
        assert r_many.passed is False
        assert r_many.granularity_error == "Expected at most 10 beats, got 11."

    def test_phantom_mixed_page_forward_dep_and_dedup(self) -> None:
        p1 = _make_page(
            1,
            [
                _make_block("P1_B1", "problem_statement"),
                _make_block("P1_B2", "equation_block"),
            ],
        )
        p2 = _make_page(2, [_make_block("P2_B1", "derivation_step")])

        beats = [
            TeachingBeat(
                beat_number=1,
                title="Bad beat",
                primary_block_ids=["P1_B2", "P2_B1", "P9_PHANTOM"],
                dependency_block_ids=["P9_PHANTOM", "P8_DEP_GHOST"],
                pedagogical_goal="Trigger checks",
            ),
            TeachingBeat(
                beat_number=2,
                title="Later context",
                primary_block_ids=["P1_B1"],
                dependency_block_ids=["P1_B2"],
                pedagogical_goal="Backward dep is valid",
            ),
        ]
        report = validate_teaching_beats(beats, [p1, p2])
        assert report.passed is False
        assert report.phantom_ids == ["P9_PHANTOM", "P8_DEP_GHOST"]
        assert report.mixed_page_beats == [1]
        assert report.forward_dependency_errors == []
        assert "Unknown block_ids" in report.summary()
        assert "mixing pages" in report.summary()

        forward_beats = [
            TeachingBeat(
                beat_number=1,
                title="Premature ref",
                primary_block_ids=["P1_B2"],
                dependency_block_ids=["P2_B1"],
                pedagogical_goal="Depends on beat 2",
            ),
            TeachingBeat(
                beat_number=2,
                title="Actually later",
                primary_block_ids=["P2_B1"],
                dependency_block_ids=["P1_B1"],
                pedagogical_goal="Uses non-core context",
            ),
        ]
        r_fwd = validate_teaching_beats(forward_beats, [p1, p2])
        assert r_fwd.passed is False
        assert r_fwd.forward_dependency_errors == [(1, "P2_B1")]
        assert "Forward DAG dependencies" in r_fwd.summary()

    def test_cross_page_dependency_allowed_and_all_core_types_required(self) -> None:
        core_blocks = [
            _make_block(f"P1_B{i}", btype)
            for i, btype in enumerate(sorted(CORE_BLOCK_TYPES), start=1)
        ]
        non_core_blocks = [
            _make_block("P2_B1", "title"),
            _make_block("P2_B2", "diagram"),
            _make_block("P2_B3", "margin_note"),
        ]
        pages = [_make_page(1, core_blocks), _make_page(2, non_core_blocks)]

        # Only cover non-core blocks -> every core block must be flagged uncovered
        missing_beats = [
            TeachingBeat(
                beat_number=1,
                title="Title only",
                primary_block_ids=["P2_B1"],
                pedagogical_goal="Skip core",
            ),
            TeachingBeat(
                beat_number=2,
                title="Diagram only",
                primary_block_ids=["P2_B2"],
                dependency_block_ids=["P1_B1"],  # dep does NOT count as covered primary
                pedagogical_goal="Still missing core",
            ),
        ]
        r_missing = validate_teaching_beats(missing_beats, pages)
        assert r_missing.passed is False
        assert set(r_missing.uncovered_core_block_ids) == {b.block_id for b in core_blocks}
        assert "Uncovered core blocks" in r_missing.summary()

        # Cover all core blocks + cite cross-page non-core context (P2_B1); leave P2_B2/B3 out
        valid_beats = [
            TeachingBeat(
                beat_number=1,
                title="Core group 1",
                primary_block_ids=[core_blocks[0].block_id, core_blocks[1].block_id],
                dependency_block_ids=["P2_B1"],  # cross-page dependency is allowed
                pedagogical_goal="Explain first pair",
            ),
            TeachingBeat(
                beat_number=2,
                title="Core group 2",
                primary_block_ids=[core_blocks[2].block_id, core_blocks[3].block_id],
                dependency_block_ids=[core_blocks[0].block_id],
                pedagogical_goal="Explain second pair",
            ),
        ]
        assert validate_teaching_beats(valid_beats, pages).passed is True


class TestGate4ValidateWalkthroughStep:
    @pytest.mark.parametrize("tone", ["friend", "exam_cram", "prof"])
    def test_brevity_limits_per_tone_exact_boundary(self, tone: str) -> None:
        max_words = TONE_MAX_WORDS[tone]  # type: ignore[index]
        at_limit = _make_step(explanation=" ".join(["word"] * max_words))
        r_ok = validate_walkthrough_step(at_limit, tone=tone, grounded_texts=[])  # type: ignore[arg-type]
        assert r_ok.passed is True
        assert r_ok.brevity_ok is True
        assert r_ok.word_count == max_words
        assert r_ok.max_words == max_words
        assert r_ok.summary() == "ok"

        over_limit = _make_step(explanation=" ".join(["word"] * (max_words + 1)))
        r_fail = validate_walkthrough_step(over_limit, tone=tone, grounded_texts=[])  # type: ignore[arg-type]
        assert r_fail.passed is False
        assert r_fail.brevity_ok is False
        assert r_fail.word_count == max_words + 1
        assert "too long" in r_fail.summary()

    def test_negative_decimal_unspaced_minus_and_structural_grounding(self) -> None:
        grounded = ["f(x) = -2.5x + 0.75, pivot y-4 = -3, row 8"]
        valid_step = _make_step(
            visual_callout="In Step 2 on Page 1, 2nd line shows -2.5x",
            explanation="Notice 0.75 and y-4 with value -3 and 8 from columns 9.",
            why_this_matters="Beat 3 checks row 12 before -4.",
        )
        r_ok = validate_walkthrough_step(valid_step, tone="friend", grounded_texts=grounded)
        assert r_ok.passed is True
        assert r_ok.ungrounded_numbers == []

        bad_step = _make_step(
            visual_callout="See -9.5 on the side",
            explanation="Use 2.5 instead of -2.5 and 0.751 or 3.",
            why_this_matters="Later multiply by -12.25.",
        )
        r_bad = validate_walkthrough_step(bad_step, tone="friend", grounded_texts=grounded)
        assert r_bad.passed is False
        assert set(r_bad.ungrounded_numbers) == {"-9.5", "2.5", "0.751", "3", "-12.25"}
        assert "Ungrounded numbers" in r_bad.summary()

    def test_phantom_block_ids_across_fields_and_inline_citations(self) -> None:
        step = _make_step(
            primary_block_ids=["P1_B1", "P1_B99"],
            dependency_block_ids=["P2_B7", "P1_B99"],
            visual_callout="Cross-check P3_B4",
            explanation="Compare P1_B1 against P4_B5.",
            why_this_matters="Links back to P3_B4 and P2_B7.",
        )
        r_bad = validate_walkthrough_step(
            step,
            tone="friend",
            grounded_texts=[],
            valid_block_ids={"P1_B1"},
        )
        assert r_bad.passed is False
        assert r_bad.phantom_block_ids == ["P1_B99", "P2_B7", "P4_B5", "P3_B4"]
        assert "Phantom block_ids" in r_bad.summary()

        # When valid_block_ids is None, phantom check is skipped
        r_skip = validate_walkthrough_step(
            step,
            tone="friend",
            grounded_texts=[],
            valid_block_ids=None,
        )
        assert r_skip.passed is True
        assert r_skip.phantom_block_ids == []

    def test_validate_block_references_deduplicates_and_formats_labels(self) -> None:
        pages = [
            _make_page(1, [_make_block("P1_B1", "table", anchor="bottom-left")]),
            _make_page(2, [_make_block("P2_B1", "matrix", anchor="top-right")]),
        ]
        valid_ids, refs = validate_block_references(
            ["P2_B1", "P9_NOPE", "P1_B1", "P2_B1"], pages
        )
        assert valid_ids == ["P2_B1", "P1_B1"]
        assert [(r.page_number, r.block_id, r.label) for r in refs] == [
            (2, "P2_B1", "Page 2 (top-right)"),
            (1, "P1_B1", "Page 1 (bottom-left)"),
        ]
        assert validate_block_references(["P9_NOPE"], pages) == ([], [])
