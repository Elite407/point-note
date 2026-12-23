import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _ensure_repo_root() -> None:
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))


def test_eval_metrics_core_math() -> None:
    _ensure_repo_root()
    from evals.metrics import (
        compute_faithfulness_and_relevance,
        compute_percentile,
        compute_retrieval_metrics,
        match_boxes_miou,
        normalized_cer,
        symbol_exact_recall,
    )

    miou, matches = match_boxes_miou(
        pred_boxes=[[0, 0, 100, 100], [500, 500, 600, 600]],
        gold_boxes=[[0, 0, 100, 100], [500, 500, 600, 600], [800, 800, 900, 900]],
    )
    assert len(matches) == 2
    assert miou == pytest.approx(2.0 / 3.0, abs=1e-3)

    assert normalized_cer("RHS = -4", "RHS = -4") == 0.0
    assert normalized_cer("RHS = 4", "RHS = -4") == pytest.approx(1.0 / 8.0, abs=1e-3)
    assert symbol_exact_recall("Row s2 has RHS = -6", ["s2", "-6", "-3"]) == pytest.approx(
        2.0 / 3.0, abs=1e-3
    )

    assert compute_percentile([10.0, 20.0, 30.0, 40.0], 50) == 25.0
    assert compute_percentile([10.0, 20.0, 30.0, 40.0], 95) == 38.5

    rec, prec = compute_retrieval_metrics(["P1_B1", "P1_B2", "P1_B3"], ["P1_B2", "P1_B4"])
    assert rec == 0.5
    assert prec == pytest.approx(1.0 / 3.0, abs=1e-3)

    fr = compute_faithfulness_and_relevance(
        "Here s2 leaves because RHS = -6.",
        ["s2", "-6"],
        "s2 row has RHS -6",
    )
    assert fr["faithfulness"] == 1.0
    assert fr["answer_relevance"] == 1.0
    assert fr["conciseness"] == 1.0


def test_run_eval_dry_run_exports_honest_report(tmp_path: Path) -> None:
    _ensure_repo_root()
    from evals.run_eval import run_ablation

    result = run_ablation(
        dataset_dir=REPO_ROOT / "evals" / "golden_dataset",
        output_dir=tmp_path,
        mode="dry-run",
        limit=2,
    )
    assert result["mode"] == "dry-run"
    assert result["pages_evaluated"] == 2
    report_path = tmp_path / "dry_run_report.md"
    json_path = tmp_path / "dry_run_results.json"
    assert report_path.exists()
    assert json_path.exists()
    md = report_path.read_text(encoding="utf-8")
    assert "DRY-RUN (Simulated Fixtures" in md
    assert "Baseline A (1-Shot)" in md
    assert "Pipeline B (5-Stage)" in md

    assert result["pipeline_summary"]["task_completion_rate_pct"] == 100.0
    assert result["pipeline_summary"]["error_recovery_rate_pct"] == 100.0
    assert result["pipeline_summary"]["phantom_block_id_rate_pct"] == 0.0
    assert result["baseline_summary"]["phantom_block_id_rate_pct"] > 0.0
    assert (
        result["pipeline_summary"]["symbol_exact_match_pct"]
        > result["baseline_summary"]["symbol_exact_match_pct"]
    )
    assert result["pipeline_summary"]["retrieval_recall_at_k_pct"] > 0.0


def test_run_eval_auto_mode_refuses_without_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    _ensure_repo_root()
    from evals.run_eval import main

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert main(["--mode", "auto"]) == 2
