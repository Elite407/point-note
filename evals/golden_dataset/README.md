# PointNote Golden Evaluation Dataset

This directory holds the labeled evaluation dataset used by Day 23 (`evals/run_eval.py`) to benchmark **Baseline A (Naive 1-Shot)** against **Pipeline B (5-Stage PointNote Pipeline)**.

## Current Baseline (`source_origin: "synthetic"`)

The initial 12 pages committed here are **deterministically generated synthetic pages** (created by `generate_synthetic_dataset.py`) with exact, programmatically computed `[ymin, xmin, ymax, xmax]` ground-truth boxes on a `0..1000` scale.

They are explicitly tagged `"source_origin": "synthetic"` (not real handwritten phone photos) so CI and Day 23 ablations remain reproducible and honest.

| Coverage Dimension | Included |
| :--- | :--- |
| Total pages | **12** (portrait notes, dense PDFs, 2-page Dual Simplex sequence, 16:9 crowded slides, physics FBD diagram) |
| `BlockType` coverage | **9 / 9** (`title`, `problem_statement`, `derivation_step`, `equation_block`, `matrix`, `table`, `diagram`, `margin_note`, `arrow_annotation`) |
| Hi-res math/table symbol ground truth | Verbatim `exact_text` + `reference_symbols` on every `needs_hires_read` block |
| Cross-page dependencies | `synth_01_dual_simplex_p1` → `synth_02_dual_simplex_p2` |
| Circle & Ask eval queries | Box + question + `relevant_block_ids` + `expected_terms` for Stage 5 `Recall@K` / `Precision@K` |

## Adding Real Handwritten Photos, PDFs & PPT Slides

To evaluate on real classroom notes alongside the synthetic baseline:

1. Save clean, unblurred images (e.g., `pages/real_01_dual_simplex.jpg`) — **never include personal info or secrets**.
2. Create a matching JSON file under `labels/real_01_dual_simplex.json` following `schema.py`:
   - Set `"source_origin": "real_photo"` (or `"real_pdf"` / `"real_slide"`).
   - Set `"modality": "photo"` (or `"pdf"` / `"slides"`).
   - Record normalized `[ymin, xmin, ymax, xmax]` boxes (`0..1000`).
   - Add `"reference_symbols"` for every `table`, `matrix`, `equation_block`, and `derivation_step`.
3. Add an entry to `manifest.json`.
4. Run the validator:

```powershell
.\backend\venv\Scripts\python.exe evals/golden_dataset/validate_dataset.py
```

## Regenerating the Synthetic Baseline

```powershell
.\backend\venv\Scripts\python.exe evals/golden_dataset/generate_synthetic_dataset.py
```
