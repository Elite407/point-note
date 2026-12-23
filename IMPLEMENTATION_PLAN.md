# 4-Week Complete Implementation Plan — Visual Spatial Note Tutor

This plan takes `d:\Project\idea` to a **complete, provable, portfolio-grade AI web app** for **handwritten notes, lecture PDFs, and PPT/PPTX slides**—implementing the v1 product scope from [BLUEPRINT.md](file:///d:/Project/idea/BLUEPRINT.md) and the 5-stage architecture from [CORE_PIPELINE.md](file:///d:/Project/idea/CORE_PIPELINE.md).

---

## 0. Finalized Tech Stack & Architecture

* **Frontend:** React 19 + Vite + Tailwind CSS + Lucide Icons + KaTeX *(matches `MySlate`’s frontend stack so it can be embedded later if desired)*
* **Backend:** Python 3.11+ + FastAPI + Uvicorn
* **Vision, Document & Math Processing:**
  * `opencv-python-headless` + `numpy` (Stage 1 blur detection, CLAHE shadow cleanup, ink-mask extraction, Stage 2 Ink Coverage Gate, NMS)
  * `Pillow` (EXIF auto-rotate, dual-res saving, high-res region cropping)
  * `PyMuPDF` (`fitz`) (PDF $\rightarrow$ 200 DPI PNG pages)
  * `LibreOffice` (headless CLI: `soffice --headless --convert-to pdf`) for `.ppt` / `.pptx` $\rightarrow$ PDF $\rightarrow$ PNG pages
* **AI / Multimodal Engine:** Google Gemini API (`google-genai` SDK) routed through a unified `LLMGateway` supporting **Platform Managed Key** + **BYOK** (`X-User-Gemini-Key` / encrypted storage)
* **Governance, Caching & Rate Limiting:** Redis (cache-aside sessions/walkthroughs, SHA-256 dedup, sliding-window rate limits, Singleflight lock, hot credit counters) with automatic in-memory fallback in local dev + SQLite (`app.db`, swappable to PostgreSQL) for durable `plans` and `usage_ledger`
* **Storage (v1):** Local filesystem (`backend/data/sessions/{session_id}/`) + JSON artifacts (`session.json`, `pipeline_trace.json`)

### Target Project Structure
```text
d:\Project\idea\
├── backend/
│   ├── app/
│   │   ├── main.py                      # FastAPI entrypoint, CORS, static serving
│   │   ├── config.py                    # Env vars (GEMINI_API_KEY, ENCRYPTION_KEY, thresholds)
│   │   ├── db.py                        # SQLite setup (users/clients, plans, usage_ledger)
│   │   ├── models/
│   │   │   └── schemas.py               # PageBlock, TeachingBeat, VerifiedStep, Quota, Ask
│   │   ├── services/
│   │   │   ├── cache.py                 # Cache-aside (Redis / in-memory fallback) + SHA-256 dedup + Singleflight lock
│   │   │   ├── rate_limiter.py          # Sliding-window / token-bucket middleware (Redis + Retry-After)
│   │   │   ├── gateway.py               # KeyProvider (Platform vs BYOK) + Bulkhead semaphore + circuit breaker
│   │   │   ├── quota.py                 # QuotaGuard (atomic session / daily / weekly caps + Plan rules)
│   │   │   ├── normalizer.py            # Stage 1: Convert + dual-res + blur & ink mask
│   │   │   ├── segmenter.py             # Stage 2: Layout segmentation + uncovered-ink rescan
│   │   │   ├── transcriber.py           # Stage 2.5: Hi-res crop transcription for tables/math
│   │   │   ├── planner.py               # Stage 3: Cross-page Dependency DAG & Beat chunking
│   │   │   ├── synthesizer.py           # Stage 4 & 5: Grounded persona explanations + Circle & Ask
│   │   │   └── gates.py                 # Deterministic verification gates (IoU, Ink %, DAG, symbols)
│   │   └── prompts/
│   │       ├── segmenter_prompt.txt     # Layout-only block extraction prompt
│   │       ├── transcribe_prompt.txt    # Verbatim table/equation micro-transcription prompt
│   │       ├── planner_prompt.txt       # Dependency DAG & beat division prompt
│   │       └── personas/                # Stage 4 style profiles (tone x language)
│   │           ├── friend_english.txt   # Sprint 1 default
│   │           ├── prof_english.txt     # Sprint 2
│   │           ├── cram_english.txt     # Sprint 2
│   │           ├── friend_hinglish.txt  # Sprint 2
│   │           └── prof_hinglish.txt    # Sprint 2
│   ├── data/
│   │   ├── app.db                       # SQLite ledger (credits, plans, encrypted optional BYOK)
│   │   └── sessions/                    # display.png, hires.png, ink_mask.png, session.json
│   ├── tests/                           # Pytest suite for normalizer, gates, quota, BYOK, API
│   └── requirements.txt
├── evals/
│   ├── golden_dataset/                  # 10-15 real labeled pages (handwritten, PDF, PPT)
│   └── run_eval.py                      # Benchmark: Naive 1-Shot Baseline vs. 5-Stage Pipeline
├── frontend/
│   ├── src/
│   │   ├── api/client.js                # Sends X-User-Gemini-Key header automatically when BYOK active
│   │   ├── components/
│   │   │   ├── UploadDropzone.jsx       # Upload PDF, PPTX, or notebook photos + blur warning
│   │   │   ├── NoteCanvas.jsx           # Pan/zoom + SVG spotlight (primary) & dashed (dependency)
│   │   │   ├── CircleSelector.jsx       # Drag box to "Circle & Ask"
│   │   │   ├── WalkthroughPanel.jsx     # Step cards, Tone/Language switcher, KaTeX, Next/Prev
│   │   │   ├── AskPanel.jsx             # Targeted answer + clickable highlight chips
│   │   │   ├── PipelineInspector.jsx    # Toggle to view Page Blocks (P1_B1..) & Ink Coverage %
│   │   │   ├── QuotaAndKeyModal.jsx     # BYOK setup, Plan view, Session/Daily/Weekly credit meters
│   │   │   └── PageStrip.jsx            # Multi-page thumbnail bar
│   │   ├── App.jsx
│   │   └── main.jsx
│   └── package.json
├── BLUEPRINT.md
├── CORE_PIPELINE.md
├── IMPLEMENTATION_PLAN.md
└── README.md
```

---

## Week 1: The Provable 5-Stage Core Backend

**Goal:** By end of Week 1, uploading a handwritten photo, PDF, or `.pptx` via FastAPI `/docs` runs Stages 1 $\rightarrow$ 4 with deterministic verification gates and returns provably grounded walkthrough steps + bounding boxes.

### Day 1 — Environment & Repo Setup
1. Initialize git in `d:\Project\idea` with `.gitignore` (`.env`, `venv/`, `node_modules/`, `backend/data/`).
2. Create Python venv (`backend/venv`) and install:
   * `fastapi`, `uvicorn[standard]`, `python-multipart`, `pydantic`, `pydantic-settings`, `cryptography`, `redis`
   * `google-genai`, `pymupdf`, `pillow`, `opencv-python-headless`, `numpy`, `pytest`, `httpx`
3. Install **LibreOffice** on Windows and verify `soffice --headless --version`.
4. Set up `backend/.env` (`GEMINI_API_KEY=...`, `BYOK_ENCRYPTION_KEY=...`) and `backend/app/config.py` (blur threshold, min ink coverage `0.85`, default plan credit limits).

### Day 2 — Data Contracts, SQLite Ledger & Key Gateway (`schemas.py`, `db.py`, `gateway.py`)
1. Define strict Pydantic schemas matching [CORE_PIPELINE.md](file:///d:/Project/idea/CORE_PIPELINE.md):
   * `BoundingBox`, `PageBlock`, `PageInfo`, `TeachingBeat`, `WalkthroughStep` (keyed by `(tone, language)`), `AskRequest`/`AskResponse`.
   * Governance schemas: `PlanTier` (`free`, `pro`, `byok`), `QuotaStatus` (`session_used/cap`, `daily_used/cap`, `weekly_used/cap`, `mode: "platform" | "byok"`).
2. Create `db.py` (SQLite tables: `users`, `usage_ledger`, `byok_keys`) and `gateway.py` (`LLMGateway`):
   * Resolves `X-User-Gemini-Key` header (or encrypted saved key) vs. server `GEMINI_API_KEY`.
   * Captures `usage_metadata` tokens on every call and converts them into **AI Credits** (`0` platform credits deducted when BYOK is active).

### Day 3 — Stage 1: Visual Normalization & Blur/Ink Gates (`normalizer.py`)
1. **Unified conversion:**
   * Photos $\rightarrow$ `ImageOps.exif_transpose`, optional mild deskew + CLAHE luminance contrast enhancement.
   * PDFs $\rightarrow$ `PyMuPDF` at 200 DPI (cap 20 pages).
   * PPT/PPTX $\rightarrow$ LibreOffice headless PDF $\rightarrow$ 200 DPI PNG.
2. **Dual-resolution save:** `display.png` (max edge `1500px`) and `hires.png` (up to `2400px`).
3. **Deterministic Quality & Ink Extraction:**
   * Compute Laplacian variance (`sharpness_score`) and set `is_blurry` if below threshold.
   * Generate binary `ink_mask.png` via OpenCV adaptive thresholding (`cv2.adaptiveThreshold`) so Stage 2 knows every pixel where writing exists.

### Day 4 — Stage 2 & Gate 2: Layout Segmentation + Ink Coverage Proof (`segmenter.py`, `gates.py`)
1. Write `prompts/segmenter_prompt.txt` (strictly *no explaining*—only detect semantic regions & types).
2. Run layout segmentation per page on `display.png` (parallel `asyncio.gather`, max 4 concurrent).
3. Implement deterministic Python **Gate 2** in `gates.py`:
   * Clamp boxes (`0..1000`), reject degenerate tiny boxes (`< 0.5%` area), run NMS (`IoU > 0.70`).
   * Compute `spatial_anchor` deterministically from box `(xc, yc)` on a `3x3` grid (`top-left` .. `bottom-right`).
   * **Ink Coverage Check:** Overlay boxes on `ink_mask.png`. If `ink_coverage < 0.85`, find the bounding box of the largest uncovered ink cluster, crop it, and run one targeted re-scan to register missed margin notes/equations.

### Day 5 — Stage 2.5: High-Res Micro-Transcription (`transcriber.py`)
1. Filter `PageBlock`s where `needs_hires_read == True` or `type in {"table", "matrix", "equation_block", "derivation_step"}`.
2. Crop each block from `hires.png` with `+2%` padding.
3. Run parallel micro-transcription calls (`prompts/transcribe_prompt.txt`) to populate `exact_content` (preserving minus signs, subscripts, and table rows accurately).

### Day 6 — Stages 3 & 4 + Gates 3 & 4 (`planner.py`, `synthesizer.py`, `gates.py`)
1. **Stage 3 (`planner.py`):** Pass verified `blocks` + `exact_content` across Pages `1..N` to generate the Cross-Page Dependency DAG & `TeachingBeat` list (`2..10` beats).
2. **Gate 3 (`gates.py`):** Deterministically verify:
   * `100%` of `primary_block_ids` and `dependency_block_ids` exist in Stage 2's registry (auto-repair/retry once if a phantom ID appears).
   * `100%` of core blocks (`derivation_step`, `equation_block`, `matrix`, `table`) are covered by at least one beat.
3. **Stage 4 (`synthesizer.py`) — Sprint 1 Default (`friend` + `english`):** Synthesize `WalkthroughStep` per beat using `prompts/personas/friend_english.txt` + cropped image of `primary_block_ids` + `exact_content`, and cache under `walkthroughs["friend_english"]` inside `session.json`.
4. **Gate 4 (`gates.py`):** Enforce conciseness (`<= 110 words`/beat for `friend`) and run symbol/number grounding check against `exact_content`.

### Day 7 — Stage 5 ("Circle & Ask"), QuotaGuard, API Routes & Week 1 Verification
1. Implement `answer_circle_question` (IoU lookup against Stage 2 `blocks` + DAG neighbors from Stage 3 + high-res crop from `hires.png`).
2. Implement `quota.py` (`QuotaGuard`) + `rate_limiter.py`:
   * Endpoint sliding-window rate limits (`3 uploads/min`, `20 asks/min`) returning `429` + `Retry-After` / `X-RateLimit-Remaining` headers.
   * Pre-check + atomic reserve across **per-session**, **daily**, and **weekly** caps (plus Plan rules), and reconcile exact credit deduction post-call.
3. Implement `cache.py` (`CacheBackend` protocol with Redis + in-memory local fallback):
   * Cache `session` + `(tone, language)` walkthroughs, SHA-256 file hash dedup for Stages 2/2.5, and Singleflight distributed lock (`SET NX EX`) so duplicate clicks never double-charge.
4. Wire FastAPI routes in `main.py`:
   * `POST /api/sessions` (returns job/session + runs Stage 1 $\rightarrow$ 2 $\rightarrow$ 2.5 behind `Semaphore` bulkheads)
   * `GET /api/jobs/{id}/events` (SSE stream for live stage progress)
   * `GET /api/sessions/{id}` & `GET /api/sessions`
   * `POST /api/sessions/{id}/walkthrough?tone=friend&language=english` (caches per tone+language)
   * `POST /api/sessions/{id}/ask` (runs Stage 5)
   * `GET /api/quota` & `POST /api/byok/validate` (tests user Gemini key cleanly without saving unless opted in)
   * `GET /api/sessions/{id}/trace` (returns `pipeline_trace.json` for debugging/inspection)
5. **Milestone Check:** Write `pytest` tests for `normalizer`, `gates`, `quota`, `rate_limiter`, `cache` (SHA-256 dedup + Singleflight), and test on your 2 Dual Simplex handwritten pages + 1 `.pptx` via `/docs`.

---

## Week 2: Interactive Visual Canvas & Pipeline Transparency (Frontend)

**Goal:** By end of Week 2, the React UI renders uploaded pages with smooth pan/zoom, dual-layer spotlights (primary vs. dependency dashed boxes), an interactive "Circle & Ask" selector, and a toggleable Pipeline Inspector.

### Day 8 — Frontend Scaffold, Layout Shell & Settings/Quota Bar
1. Initialize Vite + React 19 + Tailwind CSS + `lucide-react` + `katex` in `frontend/`.
2. Build **2-Column Study Workspace**:
   * **Top Bar:** Session title, **Credit Meter pill** (Session / Today / Week remaining, or `BYOK Active` green badge), Settings/BYOK button, and `+ New Notes`.
   * **Main (68%):** `NoteCanvas` + toolbar + `PageStrip` at bottom.
   * **Sidebar (32%):** Tabs for **Walkthrough**, **Circle & Ask**, and **Pipeline Debug**.

### Day 9 — Upload Dropzone & Multi-Stage Progress (`UploadDropzone.jsx`)
1. Drag-and-drop for `.jpg, .png, .pdf, .ppt, .pptx`.
2. Show clear upload status (*"Normalizing & checking sharpness $\rightarrow$ Segmenting page blocks $\rightarrow$ Reading math/tables..."*) and display a friendly banner if Gate 1 flags a blurry photo.

### Day 10 — Pan/Zoom Note Canvas (`NoteCanvas.jsx`)
1. Smooth mouse-wheel zoom, drag-to-pan, and `Reset View` button.
2. Exact aspect-ratio synchronization between `display.png` and SVG `viewBox="0 0 1000 1000"` so boxes stay pixel-aligned at every screen size and zoom level.

### Day 11 — Dual-Layer Spotlight Overlay (`NoteCanvas.jsx`)
1. SVG `<mask>` cutout dimming everything outside `primary_boxes` (`rgba(15, 23, 42, 0.48)`), with soft glowing border + step pill (`Step 1`).
2. **Visual Dependency Linking:** Render `dependency_boxes` on the same page with a soft **dashed amber/cyan outline** + tag (e.g., *"Referenced here"*), visually proving how Step `k` builds on an earlier block!

### Day 12 — Smooth Auto-Zoom to Active Beat
1. Implement `focusOnBoxes(primary_boxes, dependency_boxes)`: frames the primary box cleanly with ~20% padding using smooth CSS transitions (`450ms cubic-bezier(0.22, 1, 0.36, 1)`).
2. Add **Auto-Zoom** toggle (`On` / `Full Page`).

### Day 13 — "Circle & Ask" Box Drawer & Block Clicker (`CircleSelector.jsx`)
1. **"Circle a Spot"** mode: drag a glowing dashed rectangle anywhere on the page $\rightarrow$ outputs `[ymin, xmin, ymax, xmax]` (`0..1000`).
2. **Bonus UX:** When hovering in normal mode, faintly highlight Stage 2's pre-detected `blocks` (`P1_B1..`) so users can also **single-click any block** to ask about it without dragging!

### Day 14 — Walkthrough Stepper, Tone Switcher Stub, BYOK Modal & Inspector (`WalkthroughPanel.jsx`, `QuotaAndKeyModal.jsx`, `PipelineInspector.jsx`)
1. Build step cards with **Previous / Next** + `←` / `→` keyboard shortcuts, auto page-flipping when a step changes pages, and KaTeX math rendering.
2. Add the **Tone × Language switcher** header (`Friend` active in Sprint 1, with `Prof` / `Exam Cram` / `Hinglish` cleanly wired for Sprint 2) + `QuotaAndKeyModal.jsx` (paste & validate BYOK key, view Plan limits & Session/Day/Week credits).
3. Build `PipelineInspector.jsx` toggle: overlays all Stage 2 blocks (`P1_B1`, `type`, `ink_coverage %`) so you (and portfolio reviewers) can inspect the underlying Page Graph live.

---

## Week 3: Full End-to-End Integration, Prompt & Gate Tuning

**Goal:** By end of Week 3, the full 5-stage pipeline + React UI works cleanly across handwritten notes, lecture PDFs, and PPTs with tuned prompts and zero phantom references.

### Day 15 — Wire Upload, Pipeline Stats & Walkthrough End-to-End
Connect `UploadDropzone` $\rightarrow$ `POST /api/sessions` $\rightarrow$ `WalkthroughPanel` (`POST /api/sessions/{id}/walkthrough`), displaying live `ink_coverage` and step cards.

### Day 16 — Wire "Circle & Ask" End-to-End
Connect `CircleSelector` (plus quick chips: *"Explain simply"*, *"Why this step?"*, *"What symbol is this?"*) $\rightarrow$ `POST /api/sessions/{id}/ask` $\rightarrow$ render `AskPanel` with clickable highlight chips that focus/pulse the referenced boxes on the canvas. Support multi-turn follow-up context (`conversation_history`) inside the active circled spot and optional token streaming (SSE) for responsive Q&A.

### Day 17 — Cross-Page Dependency Experience
1. Test multi-page notes (Dual Simplex 2-page notes + 8-slide PPTX):
   * Add **"Came from Page 1 (Bottom Table)"** clickable badge on Step `k` if its `dependency_block_ids` live on an earlier page—clicking it temporarily jumps to Page 1 & pulses that block, with a *"Back to Step k"* pill!

### Day 18 — Sprint 1 Prompt Tuning (`friend_english.txt`) & Web-Chat Quality Parity Across 6 Real Samples
1. Test on 2 handwritten math/theory pages, 2 lecture PDFs, and 2 PPTs, tuning each prompt independently:
   * `segmenter_prompt.txt`: ensure margin notes & arrows aren't merged into adjacent paragraphs.
   * `transcribe_prompt.txt`: verify minus signs, fractions, and table column alignments.
   * `planner_prompt.txt`: ensure logical beat granularity (no giant 20-line beats).
   * `personas/friend_english.txt`: eliminate textbook filler, enforce spatial cues + intuition-first friend tone with **2–3 gold-standard few-shot examples** and calibrated temperature (`0.4`–`0.55` for Stages 4/5 vs. `0.0`–`0.1` for Stages 2–3).
2. Upgrade Gemini API generation parity in `config.py` / `gateway.py` / Stages 3–5:
   * **Tiered model routing:** fast model (`gemini-2.5-flash`) for Stages 2 & 2.5, stronger reasoning model or higher `thinking_config` budget for Stages 3, 4, and 5 (separating internal reasoning / scratchpad before structured JSON output).
   * **High-res vision detail:** pass `media_resolution=MEDIA_RESOLUTION_HIGH` on Stage 2 pages and Stage 2.5 / Stage 5 crops.
   * **Cross-step narrative continuity:** pass `previous_beats_summary` (or session context cache) into Stage 4 so steps flow naturally across the method.

### Day 19 — Sprint 2 Unlock: Tone (`Prof`, `Exam Cram`) & Language (`Hinglish`) + Gate Recovery
1. Create `prompts/personas/prof_english.txt`, `cram_english.txt`, `friend_hinglish.txt`, `prof_hinglish.txt` (enforcing technical-term preservation in English/LaTeX for Hinglish).
2. Wire fast **Stage 4-only re-synthesis**: switching tone or language reuses cached Stages 1–3 (`~1 Credit` or `0 Credits` if already cached!) and updates cards cleanly.
3. Add `+1.5%` visual display padding around rendered spotlights + 1-time repair retry if Gate 3 or Gate 4 catches a phantom `block_id`.

### Day 20 — Multi-Tier Caching, SHA-256 Dedup & Credit Ledger Verification
1. Verify **L1 (`Cache-Control: immutable` + `ETag` on page images)**, **L2 (Redis cache-aside for sessions/walkthroughs + SHA-256 duplicate-upload skip + Circle & Ask quantized box cache)**, and **L3 (SQLite `usage_ledger` persistence)**.
2. Verify cached sessions, duplicate PDF/PPTX uploads, and previously generated tones return in `<10ms` for **0 Credits**, and test graceful `402/429` Limit & Rate-Limit UX (*"Daily managed credits used — switch to BYOK..."* and `Retry-After` countdown).

### Day 21 — Backpressure, Circuit Breaker & Edge Cases
Handle invalid files, `>20` page PDF warnings, LibreOffice bulkhead `Semaphore(2)` + timeout fallback, Gemini `429/503` exponential backoff with jitter + circuit breaker, Singleflight request coalescing, and skipping Stage 2.5 when `needs_hires_read == false`.

---

## Week 4: Provable Eval Benchmark, Optimization & Showcase Readiness

**Goal:** By end of Week 4, you have **hard benchmark numbers** proving your 5-stage pipeline outperforms naive 1-shot prompting, plus Docker, full tests, and a flagship README.

### Day 22 — Build Golden Eval Set (`evals/golden_dataset/`)
1. Collect **10–15 real pages** (handwritten math like Dual Simplex, handwritten theory, dense PDFs, crowded PPT slides).
2. Create simple JSON ground truth for each page: labeled `blocks` (`box` + `type`) and key reference symbols/terms for math tables.

### Day 23 — Run Provable Ablation Benchmark (`evals/run_eval.py`)
Write `run_eval.py` to run all golden pages through:
* **Baseline A:** Naive 1-Shot prompt (full image $\rightarrow$ steps + boxes + explanation)
* **Pipeline B:** Your 5-Stage Pipeline (Normalized + Ink-Gated Blocks + Hi-Res Crop + DAG + Grounded Synthesis)
Measure and export a markdown comparison table covering spatial grounding, Production AI, Visual-RAG, and Agentic/Tutor metrics:
* **Spatial & Math Grounding:**
  * **Ink Coverage Recall (%)**
  * **Box mIoU vs. Golden Labels**
  * **Table/Equation Symbol Fidelity** (CER / exact-match)
* **Production AI & Guardrails:**
  * **Latency (`p50` / `p95` ms)** per stage and end-to-end
  * **Cost per Session / Request** (tokens & credits for Upload + Walkthrough + 5 Follow-Ups)
  * **Hallucination Rate (%)** (Phantom `block_id` Reference Rate `0%` via Gate 3 + Gate 4 ungrounded number/sign rate)
  * **Guardrail Violations & Gate Trigger Rate (%)** (Gate 2/3/4 repair triggers vs. `0%` leaked violations)
* **Visual-RAG & Pipeline Recovery:**
  * **Stage 5 Retrieval `Recall@K` & `Precision@K`** (Circle & Ask IoU/containment + DAG neighbor selection)
  * **Faithfulness, Answer Relevance & Coherence** (groundedness vs. `exact_content` + tutor clarity rubric)
  * **Task Completion Rate (%) & Error Recovery Rate (%)** (full walkthrough success + Gate 2 rescan / Gate 3–4 auto-repair recovery)

### Day 24 — Cost, Latency & Optional "Quick Recall" Polish
1. Tune max resolution by input type (`1200px` for typed PDF/PPTX, `1600px` display / `2400px` hires for handwriting).
2. Add lightweight **"Hide Highlighted Spots"** toggle in `WalkthroughPanel` (blurs walkthrough boxes on the page so you can click to test recall).

### Day 25 — Full Automated Test Suite (`pytest`)
Expand `backend/tests/`:
* `test_normalizer.py` (EXIF, PDF cap, blur detection, ink mask)
* `test_gates.py` (box clamping, NMS, Ink Coverage calculation, phantom-ID rejection, topological check)
* `test_quota_and_byok.py` (per-session / daily / weekly limits, atomic credit deduction, Free vs. Pro plan tone/page gating, BYOK 0-credit bypass, encrypted key roundtrip)
* `test_api.py` (FastAPI `TestClient` contract tests with mocked Gemini client)

### Day 26 — Dockerization (`docker-compose.yml` with Redis)
Package `backend/Dockerfile` (Python + LibreOffice + OpenCV + PyMuPDF) + `frontend/Dockerfile` + **Redis 7 Alpine service** in root `docker-compose.yml` (with healthcheck & persistent volume), and verify clean startup via `docker compose up --build`.

### Day 27 — Flagship AI Engineering `README.md`
Include:
* The spatial-memory insight + 5-Stage Pipeline Mermaid diagram
* Your **real Baseline vs. 5-Stage benchmark table** from Day 23
* Screenshots / GIFs of the Dual Simplex walkthrough, Pipeline Inspector overlay, and Circle & Ask crop flow

### Day 28 — Final QA & Optional `MySlate` Integration Note
Test 3 fresh unseen files end-to-end; document in `README.md` how `MySlate` (`Elite407/MySlate`) can consume this FastAPI service + React `NoteCanvas` component later without coupling the codebases today.

---

## Summary Checklist (Definition of Done)
- [x] Stage 1–5 pipeline implemented cleanly in separate modules (`normalizer`, `segmenter`, `transcriber`, `planner`, `synthesizer`, `gates`)
- [x] All 4 deterministic verification gates enforced (Blur, Ink Coverage `>= 85%`, Zero Phantom IDs + Core Coverage, Symbol/Brevity Guard)
- [x] **Tone × Language** decoupled at Stage 4 (`Friend`, `Prof`, `Exam Cram` × `English`, `Hinglish` — 6 persona prompt files) with 0-credit caching
- [x] **BYOK + Managed Credits (`QuotaGuard`)** enforcing `per-session`, `daily`, and `weekly` caps + Free / Pro / BYOK plans
- [x] Works uniformly across **Handwritten photos**, **Lecture PDFs**, and **PPT/PPTX** *(headless LibreOffice required for `.ppt`/`.pptx`; serverless Vercel deployments return `503` prompting PDF export)*
- [x] Frontend supports Dual-Layer Spotlight (primary + dashed dependency), auto page-flip, **Circle & Ask**, **Pipeline Inspector**, and **BYOK/Quota Modal**
- [x] **Redis + Systems Design Layer** implemented: multi-tier caching (`L1` HTTP immutable + `ETag`, `L2` Redis with in-memory fallback + SHA-256 dedup, `L3` SQLite `usage_ledger`), sliding-window rate limiting (`429` + `Retry-After`), Singleflight lock, Bulkhead semaphores, and SSE async ingestion
- [x] Automated test suite (`pytest` incl. unseen 3-file E2E QA in `backend/tests/test_day28_e2e_qa.py`) + 12-page golden eval dataset (`evals/golden_dataset/`) + `evals/run_eval.py` harness verified in `--mode dry-run`
- [x] Flagship `README.md` with spatial-memory insight, Mermaid pipeline/gate/cache diagram, honest eval status, Vercel limits, and `MySlate` integration note
- [ ] **Live Gemini benchmark run (`evals/run_eval.py --mode live`):** *not yet executed — requires `GEMINI_API_KEY` before real 1-Shot vs. 5-Stage numbers can be recorded*
- [ ] **Docker Compose runtime startup (`docker compose up --build` with Redis 7 Alpine):** *Dockerfile/compose packaging authored in Day 26; verify live build & container healthchecks once run against a Docker daemon*
