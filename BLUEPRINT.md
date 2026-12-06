# Visual Spatial Note Tutor — Product & Technical Blueprint

## 1. The Core Idea

**One-Line Pitch:**
An AI study companion that sits beside your **actual notes** (handwritten photos, lecture PDFs, or PPTs) and **points to the exact spot on the page** while explaining long or messy concepts like a friend.

### Why This Is Different From Existing Tools
| Tool Category | How It Works | What’s Missing |
| :--- | :--- | :--- |
| **ChatGPT / Gemini Web** | Reads uploaded files and outputs a wall of linear text. | Destroys page layout and spatial memory (*"where it was written"*). |
| **NotebookLM / ChatPDF** | Great for citing text paragraphs in clean PDFs. | Built for text synthesis, not messy handwriting, visual diagrams, or step-by-step pointing. |
| **Anki / RemNote Image Occlusion** | Blurs labels on static diagrams for flashcard drills. | Helps memorize labels, not *understand* long methods conversationally. |
| **Your Idea** | Keeps your visual page center-stage; AI circles, zooms, and steps across exact spots while explaining in simple words. | **Combines visual pointing + friendly breakdown + spatial anchoring** in one loop. |

---

## 2. Scoped v1 Product Design

### Target & Ambition
* **Phase 1:** Personal study tool (fast to test on your own real notes).
* **Architecture:** Built as a clean web app from day one so it can grow into a public tool later without a full rewrite.

### Supported Inputs (Unified)
* **Handwritten Notes** (camera photos / scans)
* **Lecture Notes** (PDFs, iPad/GoodNotes exports)
* **Presentations** (PPT / PPTX / slide PDFs)
* **Session Scope:** **One topic or lecture at a time** (e.g., 1 PPT deck, 1 lecture PDF, or 2–10 notebook photos). Keeps context tight, fast, and affordable.

### The Two Core v1 Features
1. **"Walk Me Through It" (Step-by-Step Visual Breakdown)**
   * Designed for long, dense methods, derivations, or crowded slides.
   * AI breaks the method into 3–7 bite-sized steps (`Step 1 -> Step 2 -> Step 3`).
   * As you click **Next**, the viewer automatically flips pages (if needed), dims the background, highlights/zooms to the exact region, and gives a plain-English explanation anchored to the layout (*"Look at this red box on the top-right under the graph..."*).
2. **"Circle & Ask" (Targeted Confusion Buster)**
   * You draw a box or click directly on any messy line, symbol, or diagram you don't understand.
   * You ask *"What is this part doing?"* or *"Why did this jump from A to B?"*
   * AI explains just that spot in simple words and points to any connected clues elsewhere on the page.

### Explicitly Deferred to v2+ (Out of Scope for v1)
* **Blur & Recall ("Hide & Test Me")** memory quizzes (v2 — build right on top of saved walkthrough boxes)
* **Voice walkthroughs** synced with the moving pointer (v2)
* **Whole-semester library / cross-course search**, user accounts, and billing (v3)

---

## 3. Technical Blueprint (Solving API Cost & Quality)

### A. Unified Page Pipeline
Instead of building 3 separate AI engines for photos, PDFs, and PPTs, convert everything into **uniform page images** on upload:
1. **Photos (JPG/PNG):** Auto-rotate + mild contrast boost $\rightarrow$ Page Image.
2. **PDFs:** Render each page to high-DPI PNG (e.g., `pdf.js` / `PyMuPDF`).
3. **PPT/PPTX:** Convert slides to PDF/images on upload (e.g., LibreOffice headless or cloud conversion) $\rightarrow$ Page Images.

Now the rest of the app only ever deals with **Pages**.

### B. Avoiding "API Heavy" Costs & Coordinate Drift
**The Naive Trap:** Sending 15 full-resolution images to a Vision API on every chat message and asking it to guess `[x, y, w, h]` coordinates from scratch.
* *Result:* Slow (10–20s), expensive, and boxes often land a few lines off.

**The Smart Architecture ("Index Once, Point Cheaply"):**
1. **One-Time Upload Pass:**
   * Detect or extract regions/blocks on each page (headings, paragraphs, formulas, diagrams) with their saved bounding boxes (`[ymin, xmin, ymax, xmax]`) and short text/visual summaries.
   * This can combine lightweight OCR/layout detection + a single multimodal vision pass.
2. **Fast Study Chat Pass:**
   * During Q&A or walkthrough generation, pass the structured block map + only the 1–2 relevant page images (using prompt/context caching where available).
   * Force **structured JSON output** from the model:
     ```json
     {
       "steps": [
         {
           "step": 1,
           "page": 2,
           "target_box": [120, 450, 310, 880],
           "spatial_cue": "Top-right box below the red heading",
           "explanation": "Here we're just splitting the equation so..."
         }
       ]
     }
     ```
   * **For "Circle & Ask":** Crop the exact region the user circled (plus send the full page for context) so the model sees tiny/messy handwriting at maximum clarity.

### C. Why API Responses Can Feel Worse Than Web Chat — And How to Beat It
Web apps (like Gemini/ChatGPT web) wrap models with tuned system prompts, high-res image tiling, and structured context handling. To make your API output **match or beat** web chat:
* Use a dedicated **"Friend Tutor" system prompt** (short sentences, intuition first, zero textbook jargon unless explaining a symbol).
* Send **cropped high-res zooms** when reading messy handwriting.
* Enforce **structured JSON steps** so the UI renders clean cards + visual highlights rather than raw markdown walls.

---

## 4. Honest Pros, Cons & Risks

### Pros
* **Genuine whitespace:** Bridges visual note-taking and AI tutoring—neither chatbots nor flashcard tools nail this loop.
* **High personal utility:** Even if built just for yourself, it directly solves dense exam prep.
* **Natural v2 moat:** Once you store `concept -> page coordinate` links, adding Blur-to-Recall quizzes and spaced repetition becomes trivial.

### Cons & Hard Technical Challenges
* **Messy handwriting & math symbols:** Cursive, faint ink, sideways margins, or dense equations can still trip up vision models.
* **Bounding-box precision:** Models sometimes highlight a slightly shifted box; UI needs forgiving highlights (soft spotlight/rounded glow rather than razor-thin boxes) and easy user adjustment.
* **PPTX conversion edge cases:** Server-side PPTX rendering can shift custom fonts slightly unless rendered cleanly via LibreOffice/PDF.
* **Public scaling cost:** If opened publicly for free, vision tokens add up quickly—public launch would need strict page limits, caching, or Bring-Your-Own-Key (BYOK) / paid tiers.

---

## 5. Recommended Roadmap (No Code Yet)

### Stage 0 — 1-Page Reality Check (Before Building an App)
* Pick **1 messy handwritten page** and **1 dense lecture slide** from your real study material.
* Test a multimodal prompt that returns JSON bounding boxes + friendly step-by-step explanations.
* **Success Check:** Plot the returned boxes on the image—do they point to the right spots, and does the explanation actually feel clearer than regular chat?

### Stage 1 — v1 Personal Web MVP
* Suggested stack when ready: **Next.js / React** (Canvas/SVG overlay for smooth spotlight, pan/zoom, and circle-drawing) + lightweight backend (**FastAPI or Next.js API routes**) + **Gemini Vision API** (strong native `[ymin, xmin, ymax, xmax]` coordinate support + PDF/image handling).
* Build: Upload 1 topic $\rightarrow$ Page Viewer $\rightarrow$ "Walk Me Through It" stepper $\rightarrow$ "Circle & Ask".

### Stage 2 — Spatial Recall (v2)
* Add **"Hide & Test Me"**: one click blurs the boxes from your walkthrough so you recall what’s written in each spot before revealing it.
* Save study sessions locally or in a database.

### Stage 3 — Public Tool (v3)
* Add user accounts, usage quotas or BYOK, shareable walkthrough links, and multi-lecture organization.
