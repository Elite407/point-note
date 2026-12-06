# PointNote — GitHub Copilot Pull Request Review Guidelines

When reviewing Pull Requests in this repository, prioritize the following checks:

## 1. Security & Secrets (Highest Priority)
- Flag any hardcoded API keys, `.env` files, or unencrypted storage/logging of user-supplied `X-User-Gemini-Key` (BYOK) secrets.
- Ensure BYOK keys are never returned unmasked in API payloads or persisted in plaintext.

## 2. 5-Stage AI Pipeline Integrity
- Keep stages decoupled: layout segmentation (`segmenter.py`), transcription (`transcriber.py`), DAG planning (`planner.py`), and tone/language synthesis (`synthesizer.py`) must not be merged into one-shot prompts.
- Ensure every LLM call routes through `LLMGateway` (`gateway.py`) and checks `QuotaGuard` (`quota.py`) before spending platform credits.
- Verify deterministic gates (`gates.py`) are preserved: normalized boxes stay within `[0, 1000]`, `ymin < ymax`, `xmin < xmax`, and Stage 3/4 block references are validated against Stage 2's registry.

## 3. Code Quality & Testing
- Every new service, endpoint, or gate change must include unit or FastAPI `TestClient` tests under `backend/tests/` (mocking external Gemini API calls).
- Flag missing error handling around subprocess calls (LibreOffice PPTX conversion timeouts) and file uploads (extension/size/page-count validation).
- Keep functions small, typed (Python type hints + Pydantic schemas), and free of duplicated logic.
