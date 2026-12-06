# PointNote

An AI visual spatial study tutor that **points directly at your handwritten notes, lecture PDFs, and PPT/PPTX slides**—breaking long or messy pages into grounded, step-by-step walkthroughs like a friend sitting next to you.

---

## Core Architecture

PointNote avoids brittle one-shot prompting by using a **provable 5-stage pipeline**:
1. **Stage 1 — Visual Normalization & Quality Gate:** Unified conversion (`JPG/PNG`, `PDF`, `PPTX`) into dual resolutions (`display.png` + `hires.png`), Laplacian blur detection, and adaptive ink-mask extraction.
2. **Stage 2 — Page Block Segmentation + Ink Coverage Gate:** Carves each page into numbered semantic regions (`P1_B1`, …) and verifies `>= 85%` foreground ink coverage (auto-rescanning missed margin notes).
3. **Stage 2.5 — High-Res Micro-Transcription:** Crops dense math tables, matrices, and equations from `hires.png` for sign-accurate transcription.
4. **Stage 3 — Cross-Page Dependency DAG & Beat Division:** Plans a verified teaching sequence across pages with zero phantom block IDs.
5. **Stage 4 & 5 — Grounded Style Synthesis & Circle & Ask:** Generates persona/language-styled steps (`Friend`, `Prof`, `Exam Cram` × `English`, `Hinglish`) and handles targeted high-res region Q&A.

See [BLUEPRINT.md](BLUEPRINT.md), [CORE_PIPELINE.md](CORE_PIPELINE.md), and [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) for full details.

---

## Development Workflow

* All work follows **Issue $\rightarrow$ Feature Branch $\rightarrow$ CI (`ruff`, `pytest`, `gitleaks`) $\rightarrow$ GitHub Copilot Code Review $\rightarrow$ Merge to `main`**.
* See [AGENTS.md](AGENTS.md) for mandatory contributor & AI assistant rules.

### Local Backend Setup
```bash
cd backend
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
pytest -v tests
```
