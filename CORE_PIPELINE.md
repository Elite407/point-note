# Core AI Pipeline Specification — Provable Multi-Stage Spatial Tutor

## Why One-Shot Prompting Fails (And Why We Separate Concerns)

If you send 2–5 note pages to an LLM in a single prompt and ask it to *"read everything, find bounding boxes, break it into steps, and explain like a friend"*, six different failure modes happen inside one black box:
1. **Attention Dilution:** Trying to compute pixel coordinates *and* teach well simultaneously causes boxes to drift and explanations to become shallow.
2. **Lost Minus Signs / Subscripts:** Reading dense handwritten tables (`-1`, `s₁`, `r_j`) from a full-page image frequently drops signs or misreads subscripts.
3. **Skipped Steps / Textbook Walls:** Long derivations get compressed into huge paragraphs instead of digestible beats.
4. **Unverifiable Output:** When something is wrong, you can’t tell whether the model misread the ink, picked the wrong box, or reasoned poorly.

**Solution:** Separate the core logic into **5 deterministic + AI stages**, where each stage has a **narrow job, an explicit JSON artifact, and a provable verification gate** before the next stage runs.

---

```mermaid
flowchart TD
    A[Raw Upload: Photo / PDF / PPTX] --> B[Stage 1: Visual Normalization & Sharpness Gate]
    B --> C[Stage 2: Page Layout Segmentation & Block Graph]
    C --> D{Ink Coverage & Box Sanity Gate}
    D -- Uncovered Ink > 15% --> C2[Targeted Re-Scan of Missed Regions]
    C2 --> D
    D -- Pass --> E[Stage 2.5: Hi-Res Crop Transcription for Tables/Math]
    E --> F[Stage 3: Cross-Page Dependency DAG & Beat Chunking]
    F --> G{Reference & Topological Order Gate}
    G -- Pass --> H[Stage 4: Grounded Friend-Style Step Synthesis]
    H --> I{Symbol Grounding & Conciseness Gate}
    I -- Pass --> J[Verified Walkthrough JSON + Cached Session]
```

---

## Stage 1: Visual Normalization & Quality Gate *(100% Deterministic — No LLM)*

**Purpose:** Turn messy inputs into clean, predictable dual-resolution assets before spending a single AI token.

### Steps
1. **Unified Conversion:**
   * `JPG/PNG/WEBP` $\rightarrow$ EXIF auto-orient (`ImageOps.exif_transpose`)
   * `PDF` $\rightarrow$ Render each page at 200 DPI (`PyMuPDF`)
   * `PPT/PPTX` $\rightarrow$ LibreOffice headless PDF $\rightarrow$ 200 DPI PNG
2. **Photo Cleanup (Handwritten / Camera Inputs Only):**
   * Mild perspective/deskew correction if page edges are tilted.
   * Local contrast normalization (CLAHE on luminance channel) to remove uneven phone shadows without washing out faint ink.
3. **Dual-Resolution Storage:**
   * `display.png` (max edge `1400px`–`1600px`) $\rightarrow$ sent to UI and layout detector.
   * `hires.png` (original resolution, up to `2400px`) $\rightarrow$ kept on disk exclusively for **high-res region cropping** in Stage 2.5 and Circle & Ask.
4. **Ink Map Extraction:**
   * Compute a lightweight binary foreground ink mask (adaptive thresholding) to know *where writing actually exists* on the page.

### Provable Gate 1
* **Blur / Sharpness Check:** Compute Laplacian variance on `hires.png`. If below threshold, warn the user immediately (*"This photo looks blurry around the edges—retake or continue anyway?"*) instead of letting the LLM hallucinate unreadable math.

---

## Stage 2: Spatial Layout Segmentation ("Understand & Divide the Page")

**Purpose:** Do **zero teaching** here. Only carve each page into an explicit, numbered **Page Block Registry** (`B1, B2, ...`).

### What Stage 2 Extracts per Page
```json
{
  "page_number": 1,
  "blocks": [
    {
      "block_id": "P1_B1",
      "type": "problem_statement",
      "box": [45, 70, 235, 780],
      "spatial_anchor": "top-center",
      "brief_content": "Minimize z = x1 + 4x2 + 3x4 subject to 2 constraints",
      "needs_hires_read": false
    },
    {
      "block_id": "P1_B5",
      "type": "table",
      "box": [745, 15, 995, 720],
      "spatial_anchor": "bottom-center",
      "brief_content": "Initial simplex tableau with yB, xB, cB, a1..a6, y0",
      "needs_hires_read": true
    }
  ]
}
```
* **Allowed Block Types:** `title`, `problem_statement`, `derivation_step`, `equation_block`, `matrix`, `table`, `diagram`, `margin_note`, `arrow_annotation`.
* **Deterministic Spatial Anchor:** Computed in Python directly from box center `(xc, yc)` on a `3x3` grid (`top-left`, `middle-center`, `bottom-right`, etc.)—**never** left to LLM guesswork.

### Provable Gate 2 (Geometry + Ink Coverage)
1. **Box Validity:** Enforce `0 <= ymin < ymax <= 1000`, `0 <= xmin < xmax <= 1000`, and minimum box area (`>= 0.5%` of page).
2. **Duplicate / Overlap Suppression:** Run Non-Maximum Suppression (NMS) if two blocks have `IoU > 0.70`.
3. **Ink Coverage Proof (Key Innovation):**
   * Overlay all detected `box` polygons onto Stage 1's foreground **Ink Mask**.
   * Compute:
     $$\text{Ink Coverage} = \frac{\text{Foreground Ink Pixels Inside Any Box}}{\text{Total Foreground Ink Pixels on Page}}$$
   * If **Ink Coverage < 85%** (e.g., the model missed a margin note or bottom equation): automatically crop the **largest uncovered ink cluster** and run a targeted recovery pass to register the missing `P1_Bk` block!

---

## Stage 2.5: High-Res Micro-Transcription (Precision Guard for Math & Tables)

**Purpose:** Prevent subtle sign/subscript errors (`-1` vs `1`, `s₁` vs `s₂`) that ruin math explanations.

### Steps
1. Filter blocks where `needs_hires_read == true` OR `type in {table, matrix, equation_block, derivation_step}`.
2. Crop each block from `hires.png` with `+2%` padding.
3. Run a focused **Transcription-Only** call (in parallel) asking ONLY for exact verbatim text / LaTeX / structured table rows—zero teaching, zero coordinate math.
4. Store `exact_content` onto each block in the Page Registry.

### Why This Works
Reading a cropped `700x250` table image gives dramatically higher character accuracy than reading the same table shrunk inside a full multi-page prompt—and turns `exact_content` into a **grounded source of truth** for Stage 3 and Stage 4.

---

## Stage 3: Cross-Page Dependency Graph & Teaching Beat Division

**Purpose:** Decide *how* to divide a long method across 1 or more pages into intuitive steps **before** writing prose.

### Steps
1. **Input (Text/JSON Only — Super Cheap):** Send the verified **Page Block Registry** across Pages `1..N` (block IDs, types, spatial anchors, `exact_content`). *(Attach low-res page thumbnails only if `arrow_annotation` / `diagram` visual layout matters.)*
2. **Build the Flow DAG & Teaching Beats:**
   The planner outputs an ordered sequence of **Teaching Beats** (`Beat 1 .. Beat K`):
   ```json
   {
     "topic_summary": "Solving a minimization LP using Dual Simplex when primal is infeasible",
     "beats": [
       {
         "beat_number": 1,
         "title": "Flip constraints to <= form",
         "primary_block_ids": ["P1_B2"],
         "dependency_block_ids": ["P1_B1"],
         "pedagogical_goal": "Explain why >= must become <= by multiplying by -1",
         "relation_to_next": "Prepares constraints to add +s1, +s2 slack variables"
       },
       {
         "beat_number": 4,
         "title": "Pick the leaving variable first",
         "primary_block_ids": ["P2_B1"],
         "dependency_block_ids": ["P1_B5"],
         "pedagogical_goal": "Explain why Dual Simplex picks most negative y0 (-3) first",
         "relation_to_next": "Row 1 becomes the pivot row for the ratio test"
       }
     ]
   }
   ```

### Provable Gate 3 (Graph & Coverage Invariants — Deterministic Python)
1. **Zero Phantom References:** Every ID in `primary_block_ids` and `dependency_block_ids` **must** exist in Stage 2's verified Block Registry. Any invalid ID fails validation and triggers a targeted repair.
2. **Content Coverage Check:** Every core block (`derivation_step`, `equation_block`, `matrix`, `table`) must appear as a `primary_block_id` in at least one beat—proving the AI didn't silently skip half the student's derivation.
3. **DAG / Causal Order:** `dependency_block_ids` should point to blocks from the current or earlier beats (unless explicitly marked as forward preview).
4. **Chunk Granularity Guard:** Enforce `2 <= len(beats) <= 10` for a single topic so long methods are never collapsed into a single one-shot wall.

---

## Stage 4: Grounded Style-Adaptable Explanation Synthesis

**Purpose:** Now that boxes, transcriptions, spatial anchors, and step order are **locked and verified**, the LLM focuses **100%** on pedagogy—controlled by a decoupled **Persona × Language** matrix.

### Why Tone & Language Switching Is Cheap Here
Because **Stages 1, 2, 2.5, and 3** are completely persona- and language-agnostic, they run **once per session** and are cached. Switching from **Friend (English)** to **Prof (Hinglish)** or **Exam Cram** does **not** re-segment pages or rebuild the DAG—it **only re-runs Stage 4** (or loads the cached tone variant!).

### Tone × Language Matrix
* **Sprint 1 (Default):** `tone = "friend"` + `language = "english"`
* **Sprint 2 Extensions:**
  * `tone = "prof"`: Structured, rigorous, defines *why* theorems/rules hold, points out common exam traps.
  * `tone = "exam_cram"`: Ultra-short 2-line punchy checklists + memory triggers.
  * `language = "hinglish"`: Natural Roman-script Hindi + English (*"Yahan dekh, `-3` sabse negative hai toh pehle `s₁` ko bahar nikalna padega"*). **Hard Rule:** Always keep domain/math symbols and terms (`Dual Simplex`, `basic variable`, `infeasible`, `ratio test`, LaTeX) in English—never awkwardly translate technical terms into pure Hindi.

### Steps (Can Run in Parallel per Beat or Sequentially with Running Context)
For each verified `Beat` + selected `(tone, language)`:
* **Inputs:**
  * `exact_content` of `primary_block_ids` and `dependency_block_ids`
  * Deterministic `spatial_anchor` + page numbers
  * Cropped image of `primary_block_ids` (so the model sees colors, underlines, circles, or arrows like `←`)
  * `style_profile` (loaded from `prompts/personas/{tone}_{language}.txt`)
* **Outputs:**
  * `explanation`: Styled explanation matching `(tone, language)`, intuition-first and grounded in exact numbers from the student's page.
  * `visual_callout`: *"Look at the rightmost column (`y₀`) in the bottom table on Page 1—see `-3` and `-2`?"*
  * `why_this_matters`: 1-line link to the next beat.
* **UI Rendering Rule:**
  * `primary_block_ids` $\rightarrow$ **Solid Spotlight Cutout + Numbered Badge**
  * `dependency_block_ids` $\rightarrow$ **Soft Dashed Reference Highlight** (shows *where* the number came from!)
* **Cache Key:** `(session_id, tone, language)` stored inside `session.json` so switching back to a previously generated tone costs **0 credits**.

### Provable Gate 4 (Grounding & Readability Guard)
1. **No Coordinate Hallucination Possible:** Stage 4 **cannot invent or alter coordinates**; it only cites verified `block_id`s from Stage 2.
2. **Numeric / Symbol Sanity Check:** Extract numeric values/variables cited in `explanation` and verify key equations match `exact_content` from Stage 2.5 (flags potential hallucinated numbers before showing to the user).
3. **Brevity & Style Guard:** Enforce per-tone max word count (`friend <= 110 words`, `exam_cram <= 55 words`, `prof <= 150 words`) so cards stay crisp.

---

## Stage 5: "Circle & Ask" Micro-Pipeline (Query-Time)

When a user drags a box `user_box = [ymin, xmin, ymax, xmax]` on Page `p` and asks a question (respecting active `tone` & `language`):
1. **Instant Graph Lookup (Deterministic):**
   * Compute IoU between `user_box` and all Stage 2 `blocks` on Page `p`.
   * Retrieve the matched block(s) + their Stage 2.5 `exact_content` + their connected neighbors in Stage 3's **Dependency DAG**!
2. **High-Res Crop:** Crop `user_box` (+15% padding) from `hires.png`.
3. **Targeted Call:** Send `{cropped_image, matched_blocks + DAG neighbors, display_page_thumbnail, user_question, tone, language}`.
4. **Output:** Persona-matched answer + clickable `reference_block_ids` (validated against Stage 2's registry) that pulse/highlight on the canvas when clicked.

---

## Cross-Cutting Governance: BYOK, Credit Metering & User Plans

To support both **personal use / BYOK** and **public SaaS users with managed API keys**, every LLM call passes through a single `LLMGateway` layer.

```mermaid
flowchart LR
    Req[API Request] --> Key{BYOK Header or Saved Key?}
    Key -- Yes: BYOK --> CheckRPM[Light Anti-Abuse RPM & Page Cap]
    CheckRPM --> RunBYOK[Call Gemini with User Key -> Log Tokens Only -> 0 Platform Credits]
    Key -- No: Platform Key --> Quota[QuotaGuard: Check Session / Daily / Weekly Credits]
    Quota -- Exceeded --> Block[402/429 Friendly Limit + Upgrade or Switch to BYOK]
    Quota -- Allowed --> RunPlat[Call Gemini with Server Key -> Atomic Deduct from UsageLedger]
```

### 1. Dual Key Resolution (`KeyProvider`)
* **Mode A — Platform Key (Managed Credits):** Uses server's `GEMINI_API_KEY` and enforces `QuotaGuard` across session, daily, and weekly windows.
* **Mode B — BYOK (Bring Your Own Key):**
  * User enters their own Gemini API key in UI Settings.
  * **Security Rule:** Pass via `X-User-Gemini-Key` HTTPS header (kept in browser session memory by default) or, if user opts into "Save key", encrypt at rest using **Fernet / AES-GCM** with server secret—**never** log raw keys or return unmasked keys (`AIza...9x2a`).
  * **Billing Rule:** When BYOK is active, **platform credit deduction = 0** (only light CPU/RAM safeguards like max 20 pages/PDF and rate limiting apply).

### 2. Multi-Window Credit Metering (`QuotaGuard` + `UsageLedger`)
Raw LLM tokens are confusing to students, so convert actual Gemini `usage_metadata` (input + output + cached tokens) into transparent **AI Credits** (`1 Credit ≈ 1,000 weighted tokens`, or fixed predictable estimates):
* **Approximate Action Costs (Platform Key):**
  * Upload & Index (Stages 1–2.5): **~2 Credits / page** (skip Stage 2.5 on simple text slides $\rightarrow$ ~1 Credit)
  * Generate Walkthrough (Stages 3–4): **~3 Credits / session**
  * Switch Tone/Language (Stage 4 only, cached Stage 1–3): **~1 Credit**
  * Circle & Ask follow-up (Stage 5): **~1 Credit / question**
  * Opening cached sessions / switching back to a generated tone / Quick Recall blur: **0 Credits**
* **3-Window Enforcement (Pre-Check + Atomic Post-Reconciliation):**
  1. **Per-Session Cap:** Stops one single session from burning an entire user balance (e.g., max `20 Credits/session` on Free).
  2. **Daily Cap (rolling 24h / UTC midnight):** Prevents single-day burst drain.
  3. **Weekly Cap (rolling 7d):** Ensures fair pacing across a full study week.
* **Pre-Check + Post-Deduct:** Before starting a stage, verify `remaining >= estimated_cost` across all 3 windows; after Gemini responds, reconcile exact token usage in `usage_ledger` atomically.

### 3. Plan Tiers Matrix
| Feature / Limit | Free (Managed) | Student Pro (Paid) | BYOK Mode (Any User) |
| :--- | :--- | :--- | :--- |
| **Daily Credits** | `100 Credits / day` | `120 Credits / day` | Unlimited (own API key) |
| **Weekly Credits** | `400 Credits / week` | `600 Credits / week` | Unlimited (own API key) |
| **Per-Session Credit Cap** | `100 Credits / session` | `60 Credits / session` | Unlimited |
| **Max Pages / Session** | `5 pages` | `20 pages` | `20 pages` (server RAM cap) |
| **Tones** | `Friend` | `Friend`, `Prof`, `Exam Cram` | All Tones |
| **Languages** | `English` (or 1 free trial) | `English`, `Hinglish` | All Languages |
| **Cached Replays** | Free (`0 Credits`) | Free (`0 Credits`) | Free (`0 Credits`) |

---

## Systems Design & Scalability Architecture (Redis, Caching, Rate Limiting & Resilience)

To handle expensive multimodal LLM calls, heavy CPU conversions (LibreOffice / OpenCV), and concurrent public traffic without blowing up latency or API bills, PointNote applies production systems design patterns behind clean interfaces (**local in-memory/SQLite fallback in dev $\rightarrow$ Redis + PostgreSQL in Docker/production**):

```mermaid
flowchart TD
    Client[React Client] --> Edge[API Middleware: Sliding-Window Rate Limiter]
    Edge --> Cache{Redis L2 Cache / SHA-256 Dedup}
    Cache -- Hit: Session / Walkthrough / PageHash --> FastOut[Return in <10ms · 0 Credits]
    Cache -- Miss --> Lock[Singleflight Lock SET NX EX]
    Lock --> Quota[Redis Atomic Credit Check + SQLite/PG Write-Through]
    Quota --> Queue[Async Worker / Bulkhead Semaphores]
    Queue --> LLM[Gemini API + Context Cache + Circuit Breaker]
    LLM --> Store[Write Cache + Reconcile Ledger + SSE Progress]
```

### 1. Multi-Tier Caching & Content Deduplication
* **L1 (Browser HTTP Cache):** Serve immutable page images (`display.png`) with `Cache-Control: public, max-age=86400, immutable` and `ETag` so multi-page flipping never re-downloads images.
* **L2 (Redis Cache-Aside / Lazy Loading):**
  * `session:{id}` & `walkthrough:{id}:{tone}:{lang}` cached with TTL (e.g., `24h`) for sub-10ms reloads and **0-credit** tone switching.
  * **SHA-256 Content-Addressable Dedup:** Hash raw uploaded files/images (`doc_hash:{sha256}`). If two users upload the exact same lecture PDF or PPTX deck, skip Stages 2 & 2.5 completely and clone the verified `PageBlock` registry (**0 indexing tokens**).
  * **Circle & Ask Box Cache:** Keyed by `(page_hash, quantized_box, normalized_question, tone, lang)` (quantized to nearest `1%` grid) to avoid redundant crops/LLM calls on repeated clicks.
* **L3 (Gemini Context Caching + Disk/S3):** Pin multi-page context on active sessions using Gemini Context Caching (`~75%` cheaper input tokens on follow-up Q&A), backed by durable `session.json` / `app.db`.

### 2. Dual-Layer Rate Limiting & Atomic Credit Quotas (Redis)
* **Layer A — Endpoint Rate Limiting (Abuse & CPU Protection):**
  * **Sliding Window Counter / Token Bucket in Redis** (`ZREMRANGEBYSCORE` / atomic Lua script) per `user_id` + IP:
    * Heavy upload/conversion (`/api/sessions`): e.g., `3 req/min` (protects LibreOffice & RAM).
    * Study & Ask (`/walkthrough`, `/ask`): e.g., `20 req/min` burst, including BYOK users.
  * Returns standard HTTP `429 Too Many Requests` with `Retry-After` and `X-RateLimit-Remaining` headers.
* **Layer B — Atomic Credit Quotas (Race-Condition Safe):**
  * `QuotaGuard` keeps hot `session`, `daily`, and `weekly` credit balances in **Redis Hashes** (`HINCRBY` / Lua compare-and-reserve) so two parallel requests cannot bypass credit caps, then persists records to `usage_ledger` (**Write-Through**).

### 3. Concurrency, Backpressure & Fault Tolerance
* **Async Job Queue + SSE Progress:** Uploading a 20-slide `.pptx` runs Stages 1 $\rightarrow$ 2.5 asynchronously (`202 Accepted` + `job_id`), streaming live progress via **Server-Sent Events** (`GET /api/jobs/{id}/events`: *"Sharpness OK $\rightarrow$ 91% Ink Covered $\rightarrow$ Reading Tables"*).
* **Singleflight (Request Coalescing):** A short-TTL Redis distributed lock (`SET lock:{session_id}:{tone}:{lang} NX EX 60`) prevents double-billing when a user double-clicks *Walk Me Through It* or refreshes mid-generation.
* **Bulkhead Isolation:** Separate `asyncio.Semaphore` pools cap concurrent LibreOffice subprocesses (`max=2`) and concurrent Gemini Vision requests (`max=4`) so one large upload never starves interactive `Circle & Ask` latency.
* **Retry + Circuit Breaker:** Exponential backoff with full jitter on transient `429/503` Gemini responses; trips a short cooldown circuit breaker on sustained upstream outages with graceful fallback to cached sessions.

---

## How to Prove It Works: Evaluation Harness (`evals/`)

To make this pipeline genuinely **provable** (and standout on a resume/GitHub):

| Metric | How It’s Measured | Target |
| :--- | :--- | :--- |
| **Ink Coverage Recall** | `% of foreground ink pixels inside Stage 2 boxes` (OpenCV) | `>= 90%` |
| **Segmentation mIoU** | Predicted `blocks` vs. human-labeled golden boxes on 10–15 test pages | `>= 0.75` |
| **Math / Symbol Accuracy** | Exact-match / CER on cropped tables & equations vs. one-shot baseline | Track uplift vs. 1-shot |
| **Reference Integrity** | `% of steps/answers whose cited block IDs exist in Stage 2` | `100%` (hard-enforced) |
| **Step Completeness** | `% of core derivation/table blocks covered by Teaching Beats` | `100%` (hard-enforced) |
| **Token Cost & Latency** | Total tokens for Upload Indexing + Walkthrough + 5 Follow-up Questions | Compare vs. naive multi-image chat |

### Ablation Comparison (Great for Your README!)
Run your 10–15 page benchmark (mix of handwritten math, lecture PDFs, and PPTs) in **two modes**:
1. **Baseline (Naive 1-Shot):** Send full images + ask for steps + boxes + explanations in one prompt.
2. **Full 5-Stage Pipeline:** Normalized + Ink-Checked Blocks + Hi-Res Crop + Dependency DAG + Grounded Beats.

Comparing Baseline vs. 5-Stage on **mIoU, Ink Coverage, Symbol Accuracy, and Phantom-Reference Rate** proves objectively *why* your architecture is superior.
