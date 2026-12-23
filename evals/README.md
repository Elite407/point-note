# PointNote Evaluation Harness (`evals/`)

Compares **Baseline A (Naive 1-Shot)** against **Pipeline B (5-Stage PointNote Pipeline)** across the validated golden dataset in `evals/golden_dataset/`.

## Usage

### Offline Harness Verification (0 API Cost)

```powershell
.\backend\venv\Scripts\python.exe evals/run_eval.py --mode dry-run
```

Outputs `evals/results/dry_run_report.md` and `evals/results/dry_run_results.json`, explicitly labeled as **simulated fixture dry-run output** (never live Gemini numbers).

### Live Gemini Benchmark

Set `GEMINI_API_KEY` in your shell, then run:

```powershell
$env:GEMINI_API_KEY = "<your-key>"
.\backend\venv\Scripts\python.exe evals/run_eval.py --mode live
```

Outputs `evals/results/latest_report.md` and `evals/results/latest_results.json`.
