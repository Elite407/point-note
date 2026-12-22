import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
def test_golden_dataset_valid_and_covers_all_block_types() -> None:
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from evals.golden_dataset.validate_dataset import validate_dataset

    dataset_dir = REPO_ROOT / "evals" / "golden_dataset"
    stats = validate_dataset(dataset_dir)

    assert stats["page_count"] >= 10
    assert stats["total_blocks"] >= 40
    assert stats["hires_blocks"] >= 15
    assert stats["ask_queries"] >= 4
    expected_types = {
        "title",
        "problem_statement",
        "derivation_step",
        "equation_block",
        "matrix",
        "table",
        "diagram",
        "margin_note",
        "arrow_annotation",
    }
    assert set(stats["block_types"].keys()) == expected_types
