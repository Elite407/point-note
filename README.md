# PointNote

**An AI visual spatial study tutor that points directly at your handwritten notes, lecture PDFs, and PPT/PPTX slides—breaking dense or messy pages into provably grounded, step-by-step walkthroughs.**

> **Core Insight — Spatial Memory Matters:** When a student studies from a notebook photo or lecture deck, simply reading a wall of text loses *where* every equation, margin arrow, and table lives on the page. PointNote decouples **where things are** (vision + deterministic ink geometry) from **how to teach them** (dependency planning + persona synthesis), so every explanation is anchored to a verified bounding box you can see, zoom into, and interrogate.

**Live site:** [point-note.vercel.app](https://point-note.vercel.app) · **Try it without a key:** [the sample](https://point-note.vercel.app/demo)

---

## Website

| Page | What it does |
| :--- | :--- |
| `/` | Landing page with a small sample you can step through |
| `/demo` | A prepared two-page sample on the real canvas. Makes no API calls beyond loading public settings. |
| `/plans`, `/privacy`, `/terms` | Limits (read from `/api/config`), data handling and rules |
| `/signup`, `/login` | Email and password, plus Google when `GOOGLE_CLIENT_ID` is set |
| `/library` | Search, open, rename and delete saved notes |
| `/account` | Credits, saved Gemini key, password, log out, delete account |
| `/app`, `/app/:sessionId` | The workspace. Works for guests too; their notes move into an account when they create one or log in. |

---

## Key Features

* **Unified Multi-Format Ingestion:** Handles **handwritten photos** (`.jpg`, `.jpeg`, `.png`, `.webp` with EXIF auto-rotate, CLAHE shadow cleanup, and Laplacian blur checks), **lecture PDFs** (`.pdf` via PyMuPDF at 200 DPI), and **slide decks** (`.ppt`, `.pptx` via headless LibreOffice).
* **Dual-Layer Spotlight & Auto-Zoom:** Smooth SVG cutout mask highlights the active step's `primary_boxes` while linking same-page `dependency_boxes` with dashed amber/cyan outlines and clickable **cross-page jump badges** (*"Back to Step k"*).
* **Circle & Ask (Targeted Visual-RAG):** Drag a box anywhere on the page—or single-click any pre-detected Stage 2 block (`P1_B1`, …)—to crop from `hires.png`, pull DAG neighbors, and ask multi-turn follow-up questions grounded strictly in verified block IDs.
* **Tone × Language Personas (Decoupled Stage 4):** Switch freely between **`Friend`**, **`Prof`**, and **`Exam Cram`** across **`English`** and **`Hinglish`** (6 prompt profiles under `backend/app/prompts/personas/`). Re-synthesis reuses cached Stages 1–3, and previously generated variants serve from cache for **0 credits**.
* **Pipeline Inspector & Quick Recall:** Toggle live Stage 2 overlays (`block_id`, `type`, `spatial_anchor`, `ink_coverage %`) to audit grounding directly in the canvas, plus a **Hide Highlighted Spots** Quick Recall toggle (blur/click-to-reveal active spots for self-testing).
* **BYOK + QuotaGuard (`LLMGateway`):** Supports managed platform credits with atomic **per-session**, **daily**, and **weekly** caps (`Free` / `Pro` / `BYOK` tiers), plus Bring-Your-Own-Key (`X-User-Gemini-Key` header or Fernet-encrypted SQLite storage, masked hints only, **0 platform credits** deducted when BYOK is active).
* **Systems Resilience:** Redis-backed L2 cache-aside (with automatic in-memory fallback), SHA-256 duplicate-upload deduplication, quantized Circle & Ask box caching, sliding-window rate limiting (`429` + `Retry-After`), Singleflight locks, LibreOffice/LLM bulkheads, circuit breaker with exponential backoff + jitter, and SSE async ingestion (`GET /api/jobs/{id}/events`).

---

## Architecture: 5-Stage Pipeline, 4 Gates & L1/L2/L3 Cache

PointNote never collapses vision, OCR, pedagogy, and styling into a single brittle prompt. Every LLM call routes through `LLMGateway`, and deterministic Python gates verify each boundary before the next stage executes.

```mermaid
flowchart TD
    Upload["Upload: Photo / PDF / PPTX"] --> RL["Rate Limiter + QuotaGuard"]
    RL --> S1["Stage 1: normalizer.py<br/>EXIF / PyMuPDF 200 DPI / LibreOffice<br/>display.png + hires.png + ink_mask.png"]
    S1 --> G1{"Gate 1: Quality<br/>Laplacian Blur Score"}
    G1 -->|"is_blurry warning"| Hash{"L2 Cache: SHA-256 Dedup<br/>+ Singleflight Lock"}
    G1 -->|"sharp"| Hash
    Hash -->|"Hit (0 credits)"| S3
    Hash -->|"Miss"| S2["Stage 2: segmenter.py<br/>Layout-only PageBlocks (P1_B1...)"]
    S2 --> G2{"Gate 2: gates.py<br/>Bounds, NMS IoU > 0.70,<br/>Ink Coverage >= 0.85"}
    G2 -->|"< 0.85 (max 2 rescans)"| S2
    G2 -->|"Verified Registry"| S25["Stage 2.5: transcriber.py<br/>Hi-res (+2% pad) crops for<br/>tables, matrices, equations"]
    S25 --> S3["Stage 3: planner.py<br/>Cross-Page Dependency DAG<br/>& TeachingBeats (2..10)"]
    S3 --> G3{"Gate 3: gates.py<br/>100% valid block_ids, Core Coverage,<br/>No Forward Deps (1 repair retry)"}
    G3 -->|"Verified DAG"| S4["Stage 4: synthesizer.py<br/>Persona x Language (6 profiles)<br/>Friend / Prof / Exam Cram x EN / Hinglish"]
    S4 --> G4{"Gate 4: gates.py<br/>Brevity, Numeric Grounding,<br/>Zero Phantom IDs (1 repair retry)"}
    G4 -->|"Verified Steps"| UI["Walkthrough UI"]
    S25 -.->|"On-demand query"| S5["Stage 5: Circle & Ask<br/>IoU Lookup + DAG Neighbors<br/>+ hires.png crop + Multi-turn"]
    S3 -.->|"DAG neighbors"| S5

    subgraph CacheLayer["Multi-Tier Caching & Durability"]
        L1["L1: HTTP Static PNGs<br/>Cache-Control: immutable + ETag"]
        L2["L2: Redis (or in-memory fallback)<br/>Sessions, Walkthroughs, SHA-256,<br/>Quantized Ask Box, Singleflight"]
        L3["L3: SQLite (app.db, WAL)<br/>users, Fernet byok_keys,<br/>usage_ledger, pipeline_trace.json"]
    end

    S1 -.-> L1
    S2 -.-> L2
    S4 -.-> L2
    S5 -.-> L2
    RL -.-> L3
    S4 -.-> L3
    S5 -.-> L3
```

### Pipeline Stages & Verification Gates

| Stage | Module | LLM Calls | Deterministic Gate / Guarantee |
| :--- | :--- | :--- | :--- |
| **Stage 1** | `backend/app/services/normalizer.py` | `0` | **Gate 1:** EXIF fix, CLAHE cleanup, dual-res (`display.png` `1200px` typed / `1600px` photo, `hires.png` `2400px`), Laplacian blur flag, OpenCV `ink_mask.png` |
| **Stage 2** | `backend/app/services/segmenter.py` | 1/page (+ up to 2 rescans) | **Gate 2:** `[0..1000]` clamping, tiny-noise filter, NMS (`IoU > 0.70`), `3×3` `spatial_anchor`, **Ink Coverage `>= 0.85`** with missed-ink crop re-scan |
| **Stage 2.5** | `backend/app/services/transcriber.py` | 1 per math/table block | Crops `table`, `matrix`, `equation_block`, `derivation_step` (or `needs_hires_read=True`) from `hires.png` with `+2%` padding |
| **Stage 3** | `backend/app/services/planner.py` | 1 (+1 repair retry) | **Gate 3:** 100% valid `block_id`s, single-page `primary_block_ids`, 100% core block coverage, no forward DAG dependencies, beat count bounds |
| **Stage 4** | `backend/app/services/synthesizer.py` | 1/beat (+1 repair retry) | **Gate 4:** Word budget per tone (`exam_cram <= 55`, `friend <= 110`, `prof <= 150`), numeric grounding vs. `exact_content`, zero phantom `block_id`s |
| **Stage 5** | `backend/app/services/synthesizer.py` | 1/question (cached) | IoU block lookup + DAG neighbors + `hires.png` crop + deterministic `validate_block_references` filter |

---

## Evaluation Benchmark

The repository includes a reproducible ablation harness under [`evals/`](evals/README.md) comparing:

* **Baseline A (Naive 1-Shot):** Single full-image LLM pass producing steps, boxes, transcriptions, and explanations without deterministic gates.
* **Pipeline B (5-Stage PointNote):** Normalized dual-res pages + ink-gated blocks + hi-res crops + Dependency DAG + grounded synthesis.

### Golden Dataset (`evals/golden_dataset/`)

* **12 validated pages** defined in [`evals/golden_dataset/manifest.json`](evals/golden_dataset/manifest.json) (synthetic baseline covering all 9 `BlockType`s, cross-page Dual Simplex dependencies, matrix/eigenvalue/calculus sheets, dense PDFs, crowded slides, physics diagrams, and Circle & Ask queries).
* Real handwritten photos can be appended alongside the baseline following the schema in `evals/golden_dataset/schema.py` and validated with `evals/golden_dataset/validate_dataset.py`.

### Running the Harness

```powershell
# Offline harness verification (0 API cost — simulated fixtures only)
.\backend\venv\Scripts\python.exe evals/run_eval.py --mode dry-run

# Live Gemini benchmark (requires GEMINI_API_KEY)
$env:GEMINI_API_KEY = "<your-key>"
.\backend\venv\Scripts\python.exe evals/run_eval.py --mode live
```

### Live Gemini Results Status

> **Status: Live Gemini numbers are NOT yet recorded.**
> Only `--mode dry-run` (simulated fixture verification -> `evals/results/dry_run_report.md`) has been exercised offline so far. No live Gemini API numbers are claimed or fabricated in this README. Run `--mode live` with a valid `GEMINI_API_KEY` to populate `evals/results/latest_report.md` and `evals/results/latest_results.json`.

| Category | Metrics Tracked by `evals/run_eval.py` | Baseline A (1-Shot) | Pipeline B (5-Stage) |
| :--- | :--- | :---: | :---: |
| **Spatial & Math Grounding** | Ink Coverage Recall (%), Box mIoU, Symbol Exact-Match (%), Table/Eq CER (%) | *Pending live key* | *Pending live key* |
| **Production AI & Guardrails** | Latency `p50` / `p95` (ms), Mean Tokens & Credits/Page, Phantom `block_id` Rate (%), Ungrounded Number Rate (%), Gate Trigger Rate (%), Leaked Violation Rate (%) | *Pending live key* | *Pending live key* |
| **Visual-RAG & Recovery** | Stage 5 `Recall@K` & `Precision@K` (%), Faithfulness (%), Answer Relevance (%), Conciseness (%), Task Completion Rate (%), Error Recovery Rate (%) | *Pending live key* | *Pending live key* |

---

## Quickstart

### Option 1: Docker Compose (Backend + Frontend Nginx + Redis 7)

Requires Docker Engine / Docker Desktop with Compose v2. Reference the root [`docker-compose.yml`](docker-compose.yml):

```bash
# Copy backend/.env.example -> backend/.env (optional; BYOK users can run without GEMINI_API_KEY)
docker compose up --build
```

Services started by `docker-compose.yml`:
* **`redis`** (`redis:7-alpine`): L2 cache, SHA-256 dedup, Singleflight locks, and sliding-window rate limits with persistent volume and `redis-cli ping` healthcheck.
* **`backend`** (`python:3.12-slim` + OpenCV + PyMuPDF + LibreOffice): FastAPI on port `8000` with `REDIS_URL=redis://redis:6379/0` and `/health` healthcheck.
* **`frontend`** (`node:22-alpine` build -> `nginx:1.27-alpine`): serves the React SPA and proxies `/api/`, `/health`, and `/static/` to `backend:8000` (with SSE buffering disabled for `/api/jobs/`).

### Option 2: Local Development (Windows PowerShell)

**Backend** (Python 3.12+):
```powershell
cd backend
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
# Fill in GEMINI_API_KEY (or use BYOK in the UI), BYOK_ENCRYPTION_KEY, and AUTH_SECRET
uvicorn app.main:app --reload --port 8000
```
*Note: Install **LibreOffice** (`soffice --headless --version`) locally if you want `.ppt`/`.pptx` conversion outside Docker. Leaving `REDIS_URL` empty enables the automatic in-memory fallback.*

**Frontend** (Node 22+ / npm):
```powershell
cd frontend
npm ci
npm run dev
```

---

## Live Vercel Deployment Notes

PointNote deploys as two separate Vercel projects configured by [`frontend/vercel.json`](frontend/vercel.json) and [`backend/vercel.json`](backend/vercel.json) (`sin1` region): the frontend rewrites `/api/:path*`, `/static/:path*`, and `/health` to `point-note-api.vercel.app`.

**Free-tier / Serverless constraints to know:**
* **`4.5 MB` request body cap:** Vercel Serverless Functions cap incoming HTTP request payloads at `4.5 MB` (whereas local/Docker defaults allow up to `25 MB` per file / `50 MB` total).
* **Storage needs `DATABASE_URL`:** Serverless instances have no durable disk. With a PostgreSQL `DATABASE_URL` (the live site uses Neon), accounts, usage and study sessions are kept there and restored on any instance. Without it, everything lives in `/tmp` and accounts are switched off. Use the pooled connection string.
* **`500 MB` function bundle cap:** `backend/pyproject.toml` is what Vercel installs. `uvicorn[standard]` sits in its `server` extra, and OpenCV is held at 4.11, to stay under the cap.
* **No background jobs:** Async SSE background jobs are disabled when running under Vercel (`health` reports `async_jobs_supported: "no"`).
* **No LibreOffice binary:** `.ppt`/`.pptx` conversion is unavailable in the serverless Python runtime; uploading slides returns HTTP `503` prompting the user to export the deck as PDF. Use local dev or Docker Compose for full `.ppt`/`.pptx` support.

### Settings that switch features on

Set these on the backend. All are optional.

| Variable | Effect |
| :--- | :--- |
| `DATABASE_URL` | PostgreSQL instead of SQLite and local files. Required for accounts on Vercel. |
| `GOOGLE_CLIENT_ID` | Shows Google sign-in. Create an OAuth **Web** client in Google Cloud and add the site to its authorised JavaScript origins. |
| `GEMINI_API_KEY` | Turns on included credits. Without it, visitors need their own Gemini key. |

Password reset by email is not available, because the project has no email provider.

---

## API Overview

| Method & Route | Purpose |
| :--- | :--- |
| `POST /api/auth/session` | Issue/refresh HMAC-signed `HttpOnly` session cookie (+ bearer token) |
| `GET /api/config` | Public settings: whether accounts, Google and included credits are on, plus plan limits |
| `GET /api/auth/me` | Who is signed in; guests get `is_guest: true` |
| `POST /api/auth/signup` · `/login` · `/google` · `/logout` | Create an account, sign in, sign out |
| `POST /api/auth/password` · `/delete-account` | Change password (signs out other devices) or delete the account and all its data |
| `GET /health` | Readiness probe (`status`, `gemini_configured`, `async_jobs_supported`) |
| `POST /api/sessions` | Upload `.jpg`/`.png`/`.pdf`/`.ppt`/`.pptx` and run Stages 1 → 2 → 2.5 (`?async_mode=true` returns `202` job) |
| `GET /api/jobs/{job_id}/events` | SSE progress stream for async ingestion jobs |
| `GET /api/sessions` · `GET /api/sessions/{id}` | List or fetch owner-scoped sessions (L2 cached) |
| `PATCH /api/sessions/{id}` · `DELETE /api/sessions/{id}` | Rename or delete a session |
| `GET /api/sessions/{id}/trace` | Retrieve `pipeline_trace.json` (per-stage latency, token usage, gate results) |
| `POST /api/sessions/{id}/walkthrough?tone=&language=` | Run Stages 3 & 4 (or cached Stage 4-only persona re-synthesis) |
| `POST /api/sessions/{id}/ask` | Stage 5 **Circle & Ask** with multi-turn `conversation_history` and quantized-box caching |
| `GET /static/sessions/{id}/{filename}` | Owner-verified private PNG serving (`Cache-Control: immutable` + `ETag`) |
| `GET /api/quota` | Session, daily, and weekly credit balances + active plan/BYOK mode |
| `POST /api/byok/validate` · `DELETE /api/byok` | Validate (and optionally Fernet-encrypt & save) or delete a user Gemini key |

---

## `MySlate` Integration Note (`Elite407/MySlate`)

PointNote is deliberately built with the same frontend stack (**React 19 + Vite + Tailwind CSS + Lucide Icons + KaTeX**) and a clean, standalone FastAPI REST contract so [`Elite407/MySlate`](https://github.com/Elite407/MySlate) can adopt it later **without coupling either codebase today**.

### Recommended Integration Boundary

1. **Keep Separate Services & Repos Today:** Run PointNote as its own FastAPI backend (Docker / deployed API URL) with no monorepo dependency inside `MySlate`.
2. **Consume the REST API:**
   * Authenticate via `POST /api/auth/session` (`credentials: 'include'` cookie or `Authorization: Bearer <token>`).
   * Configure `CORS_ORIGINS` on PointNote to include `MySlate`'s origin.
   * Call `POST /api/sessions` → `POST /api/sessions/{id}/walkthrough?tone=&language=` → `POST /api/sessions/{id}/ask` (optionally forwarding `X-User-Gemini-Key` if `MySlate` supplies BYOK).
   * All spatial boxes returned by the API are normalized **`[ymin, xmin, ymax, xmax]` on a `0..1000` scale**, independent of viewport size or DPR.
3. **Reuse `NoteCanvas` When Ready:**
   * [`frontend/src/components/NoteCanvas.jsx`](frontend/src/components/NoteCanvas.jsx) (along with `SpotlightOverlay.jsx`, `CircleSelector.jsx`, `utils/spotlight.js`, and `utils/circle.js`) is self-contained and prop-driven:
     * **Inputs:** `page`, `sessionKey`, `activeStep`, `highlightedRefs`, `spotlightEnabled`, `autoZoom`, `circleMode`, `selectedRegion`, `showDebugBlocks`.
     * **Callbacks:** `onSelectRegion`, `onCancelCircleMode`, `onReturnToStep`, `onZoomChange`, `onResetNeededChange`.
   * Copy or publish that canvas slice as an internal package when `MySlate` is ready to embed spatial note walkthroughs inline inside its workspace.

---

## Security & Verification

* **BYOK Privacy:** User API keys are never logged, never returned unmasked in JSON responses (`key_hint` shows `abcd...wxyz` only), and stored encrypted via **Fernet** (`BYOK_ENCRYPTION_KEY`) in the `byok_keys` table.
* **Session & Path Safety:** HMAC-signed `HttpOnly` cookies, strict `owner_user_id` checks on every session/image/job route, regex-validated session IDs and static image filenames, and CI secret scanning (`gitleaks`).
* **Pre-Completion Checks:**
  ```powershell
  # Backend tests & lint
  .\backend\venv\Scripts\python.exe -m pytest backend/tests -q
  .\backend\venv\Scripts\python.exe -m ruff check backend

  # Frontend lint, tests & production build
  Set-Location frontend; npm run lint; npm test; npm run build
  ```

---

## Documentation

* [BLUEPRINT.md](BLUEPRINT.md) — Product vision, personas, and v1 scope
* [CORE_PIPELINE.md](CORE_PIPELINE.md) — Detailed 5-stage contracts & gate math
* [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) — 4-week build plan & Definition of Done
* [evals/README.md](evals/README.md) — Ablation harness usage (`dry-run` vs. `live`)
* [AGENTS.md](AGENTS.md) — Contributor & AI agent workflow rules
