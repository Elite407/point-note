# PointNote — AI Agent Instructions & Guardrails

This document defines mandatory operational rules, architecture boundaries, and Git/CI workflows for all AI coding assistants (Google Antigravity, GitHub Copilot, Claude, Cursor) working on **PointNote**.

---

## 1. Protected Files & Secrets (NEVER Commit or Leak)

The following files and paths must **NEVER** be committed to Git, pushed to GitHub, or logged in output:

* **`.env` and `backend/.env`**: Live `GEMINI_API_KEY`, `BYOK_ENCRYPTION_KEY`, or tokens. Only commit changes to `backend/.env.example` with placeholder values.
* **`backend/data/`** and **`*.db` / `*.sqlite3`**: Runtime user note images, `session.json`, and SQLite ledgers.
* **`backend/venv/`**, **`node_modules/`**, **`.vscode/`**, **`dist/`**.
* **BYOK Security Rule:** User-supplied Gemini API keys (`X-User-Gemini-Key`) must NEVER be logged, returned unmasked in JSON responses, or stored unencrypted.

---

## 2. Git, Issue & PR Workflow (Mandatory)

* **No Direct Commits to `main`:** `main` is protected. Work on feature branches—either **Milestone-Based** (grouping coherent milestone commits) or **Task/Day-Based** when requested:
  * `feat/<issue-number>-<short-slug>` (e.g., `feat/16-week2-day14-stepper`)
  * `fix/<issue-number>-<short-slug>`
  * `chore/<short-slug>`
* **Milestone-Driven Issues:**
  * Every milestone corresponds to a GitHub Issue with explicit **Depends On / Blocked By** references.
  * Reference the issue in PR descriptions (`Closes #<id>` when completing a milestone, or `Part of #<id>` for incremental PRs).
* **No Blind Staging:** NEVER run `git add .` or `git add -A`. Stage explicit paths only.
* **PR Lifecycle & Merge Gate:**
  * Every PR must pass **all CI checks** (`backend-ci`, `secret-scan`, and `frontend-ci` when present).
  * The agent is authorized to **open, merge (once all CI checks pass), and close PRs** when requested by the user. By default, leave new PRs open for **GitHub Copilot Code Review** + final human review unless the user explicitly asks to merge or close them.
* **Line Endings:** Follow `.gitattributes` (`* text=auto eol=lf`).

---

## 3. Architecture & 5-Stage Pipeline Invariants

Do not collapse the pipeline back into a one-shot prompt. Keep stages strictly separated:

1. **Stage 1 (`normalizer.py`)**: Deterministic conversion (`JPG/PNG`, `PDF`, `PPT/PPTX`) + dual resolution (`display.png` & `hires.png`) + Laplacian blur check + OpenCV ink mask. Zero LLM calls.
2. **Stage 2 (`segmenter.py`)**: Layout-only block extraction (`PageBlock`) + Gate 2 (`gates.py`: box bounds, NMS `IoU > 0.70`, Ink Coverage `>= 0.85` with missed-ink re-scan).
3. **Stage 2.5 (`transcriber.py`)**: High-res crop transcription for dense math, matrices, and tables.
4. **Stage 3 (`planner.py`)**: Cross-page Dependency DAG + `TeachingBeat` division + Gate 3 (100% valid `block_id`s, zero phantom references).
5. **Stage 4 & 5 (`synthesizer.py`)**: Grounded persona/language synthesis (`friend`/`prof`/`cram` × `english`/`hinglish`) + `Circle & Ask` + Gate 4 (conciseness & symbol grounding).
6. **Governance (`gateway.py` + `quota.py`)**: All LLM calls must go through `LLMGateway` (resolving Platform Key vs. BYOK and enforcing `per-session`, `daily`, and `weekly` credit quotas).

---

## 4. Pre-Completion Verification

Before marking any task or PR ready:
* **Backend changes:** Run `.\backend\venv\Scripts\python.exe -m pytest backend/tests` and `.\backend\venv\Scripts\python.exe -m ruff check backend`.
* **Frontend changes:** Run `npm run lint` and `npm run build` inside `frontend/`.
* Never claim tests pass unless actually executed after your final edit.
