"""Deterministic generator for the 12-page synthetic Day 22 golden baseline dataset."""

import io
import json
import sys
from pathlib import Path

import numpy as np
import pymupdf
from PIL import Image

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from evals.golden_dataset.schema import (
    GoldenAskQuery,
    GoldenBlock,
    GoldenManifest,
    GoldenPage,
    ManifestEntry,
    resolve_dataset_dir,
)


class _PageCanvas:
    """Helper that draws vector blocks via PyMuPDF and records exact 0..1000 boxes."""

    def __init__(
        self,
        *,
        page_id: str,
        width_pt: float = 600.0,
        height_pt: float = 780.0,
        dpi: int = 120,
        paper_rgb: tuple[float, float, float] = (1.0, 1.0, 1.0),
    ) -> None:
        self.page_id = page_id
        self.width_pt = width_pt
        self.height_pt = height_pt
        self.dpi = dpi
        self.doc = pymupdf.open()
        self.page = self.doc.new_page(width=width_pt, height=height_pt)
        if paper_rgb != (1.0, 1.0, 1.0):
            self.page.draw_rect(
                pymupdf.Rect(0, 0, width_pt, height_pt),
                fill=paper_rgb,
                color=paper_rgb,
            )
        self.blocks: list[GoldenBlock] = []
        self.ask_queries: list[GoldenAskQuery] = []

    def _to_norm_box(self, rect: pymupdf.Rect) -> list[int]:
        ymin = max(0, min(999, round(rect.y0 * 1000.0 / self.height_pt)))
        xmin = max(0, min(999, round(rect.x0 * 1000.0 / self.width_pt)))
        ymax = max(ymin + 1, min(1000, round(rect.y1 * 1000.0 / self.height_pt)))
        xmax = max(xmin + 1, min(1000, round(rect.x1 * 1000.0 / self.width_pt)))
        return [ymin, xmin, ymax, xmax]

    def add_text_block(
        self,
        *,
        block_id: str,
        block_type: str,
        rect: tuple[float, float, float, float],
        lines: list[str],
        label: str,
        needs_hires_read: bool = False,
        reference_symbols: list[str] | None = None,
        depends_on: list[str] | None = None,
        fontsize: float = 12.0,
        border_color: tuple[float, float, float] | None = (0.18, 0.22, 0.30),
        fill_color: tuple[float, float, float] | None = None,
        fontname: str = "helv",
    ) -> list[int]:
        r = pymupdf.Rect(*rect)
        if fill_color is not None or border_color is not None:
            self.page.draw_rect(
                r,
                color=border_color,
                fill=fill_color,
                width=1.2 if border_color else 0,
            )
        y = r.y0 + fontsize + 6
        for line in lines:
            if y < r.y1 - 3:
                self.page.insert_text(
                    (r.x0 + 8, y),
                    line,
                    fontsize=fontsize,
                    fontname=fontname,
                    color=(0.08, 0.10, 0.14),
                )
            y += fontsize * 1.38
        norm_box = self._to_norm_box(r)
        self.blocks.append(
            GoldenBlock(
                block_id=block_id,
                type=block_type,  # type: ignore[arg-type]
                box=norm_box,
                needs_hires_read=needs_hires_read,
                label=label,
                exact_text="\n".join(lines),
                reference_symbols=reference_symbols or [],
                depends_on=depends_on or [],
            )
        )
        return norm_box

    def add_table_block(
        self,
        *,
        block_id: str,
        rect: tuple[float, float, float, float],
        rows: list[list[str]],
        label: str,
        reference_symbols: list[str],
        depends_on: list[str] | None = None,
        fontsize: float = 10.5,
    ) -> list[int]:
        r = pymupdf.Rect(*rect)
        n_rows = len(rows)
        n_cols = len(rows[0])
        row_h = r.height / n_rows
        col_w = r.width / n_cols
        # Header fill
        self.page.draw_rect(
            pymupdf.Rect(r.x0, r.y0, r.x1, r.y0 + row_h),
            color=(0.15, 0.2, 0.3),
            fill=(0.90, 0.93, 0.98),
            width=1.0,
        )
        for ri, row in enumerate(rows):
            y0 = r.y0 + ri * row_h
            for ci, cell in enumerate(row):
                x0 = r.x0 + ci * col_w
                cell_r = pymupdf.Rect(x0, y0, x0 + col_w, y0 + row_h)
                self.page.draw_rect(cell_r, color=(0.2, 0.25, 0.35), width=0.9)
                self.page.insert_text(
                    (x0 + 5, y0 + row_h * 0.65),
                    cell,
                    fontsize=fontsize,
                    fontname="cour" if ri > 0 else "hebo",
                    color=(0.06, 0.08, 0.12),
                )
        norm_box = self._to_norm_box(r)
        exact = "\n".join(" | ".join(row) for row in rows)
        self.blocks.append(
            GoldenBlock(
                block_id=block_id,
                type="table",
                box=norm_box,
                needs_hires_read=True,
                label=label,
                exact_text=exact,
                reference_symbols=reference_symbols,
                depends_on=depends_on or [],
            )
        )
        return norm_box

    def add_arrow_block(
        self,
        *,
        block_id: str,
        start: tuple[float, float],
        end: tuple[float, float],
        caption: str,
        label: str,
        depends_on: list[str] | None = None,
    ) -> list[int]:
        p0 = pymupdf.Point(*start)
        p1 = pymupdf.Point(*end)
        self.page.draw_line(p0, p1, color=(0.75, 0.15, 0.15), width=2.2)
        dx = p1.x - p0.x
        dy = p1.y - p0.y
        length = max(1.0, (dx * dx + dy * dy) ** 0.5)
        ux, uy = dx / length, dy / length
        head_len = 8.0
        left = pymupdf.Point(p1.x - head_len * (ux + 0.45 * uy), p1.y - head_len * (uy - 0.45 * ux))
        right = pymupdf.Point(
            p1.x - head_len * (ux - 0.45 * uy),
            p1.y - head_len * (uy + 0.45 * ux),
        )
        self.page.draw_polyline([left, p1, right], color=(0.75, 0.15, 0.15), width=2.0)
        tx = p0.x + 6
        ty = max(p0.y, p1.y) + 12
        self.page.insert_text(
            (tx, ty),
            caption,
            fontsize=9.5,
            fontname="hebo",
            color=(0.70, 0.12, 0.12),
        )
        rect = pymupdf.Rect(
            min(p0.x, p1.x, tx) - 6,
            min(p0.y, p1.y) - 6,
            max(p0.x, p1.x, tx + len(caption) * 5.6) + 8,
            max(p0.y, p1.y, ty + 6) + 8,
        )
        norm_box = self._to_norm_box(rect)
        self.blocks.append(
            GoldenBlock(
                block_id=block_id,
                type="arrow_annotation",
                box=norm_box,
                needs_hires_read=False,
                label=label,
                exact_text=caption,
                depends_on=depends_on or [],
            )
        )
        return norm_box

    def add_ask_query(
        self,
        *,
        query_id: str,
        selected_box: list[int],
        question: str,
        relevant_block_ids: list[str],
        expected_terms: list[str],
    ) -> None:
        self.ask_queries.append(
            GoldenAskQuery(
                query_id=query_id,
                selected_box=selected_box,
                question=question,
                relevant_block_ids=relevant_block_ids,
                expected_terms=expected_terms,
            )
        )

    def render_image(self, *, simulate_photo_lighting: bool = False, seed: int = 0) -> Image.Image:
        zoom = self.dpi / 72.0
        pix = self.page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
        img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        self.doc.close()
        if simulate_photo_lighting:
            arr = np.array(img, dtype=np.float32)
            h, w, _ = arr.shape
            grad_x = np.linspace(0.92, 1.03, w, dtype=np.float32)[None, :, None]
            grad_y = np.linspace(0.94, 1.01, h, dtype=np.float32)[:, None, None]
            rng = np.random.default_rng(seed)
            noise = rng.normal(0.0, 3.0, size=arr.shape).astype(np.float32)
            arr = np.clip(arr * grad_x * grad_y + noise, 0, 255).astype(np.uint8)
            img = Image.fromarray(arr)
        return img


def _build_pages() -> list[tuple[GoldenPage, Image.Image]]:
    items: list[tuple[GoldenPage, Image.Image]] = []

    def finalize(
        canvas: _PageCanvas,
        *,
        category: str,
        modality: str,
        group_id: str | None = None,
        page_number: int = 1,
        simulate_photo: bool = False,
        seed: int = 0,
        notes: str = "",
    ) -> None:
        img = canvas.render_image(simulate_photo_lighting=simulate_photo, seed=seed)
        ext = "jpg" if simulate_photo else "png"
        page = GoldenPage(
            page_id=canvas.page_id,
            image_file=f"pages/{canvas.page_id}.{ext}",
            category=category,  # type: ignore[arg-type]
            source_origin="synthetic",
            modality=modality,  # type: ignore[arg-type]
            group_id=group_id,
            page_number=page_number,
            width=img.width,
            height=img.height,
            blocks=canvas.blocks,
            ask_queries=canvas.ask_queries,
            notes=notes,
        )
        items.append((page, img))

    # 1. Dual Simplex Page 1
    c1 = _PageCanvas(page_id="synth_01_dual_simplex_p1", paper_rgb=(0.99, 0.98, 0.95))
    c1.add_text_block(
        block_id="P1_B1",
        block_type="title",
        rect=(32, 24, 568, 66),
        lines=["Dual Simplex Method - Page 1: Initial Tableau"],
        label="Page title",
        fontsize=16,
        fontname="hebo",
        border_color=None,
    )
    c1.add_text_block(
        block_id="P1_B2",
        block_type="problem_statement",
        rect=(32, 82, 568, 165),
        lines=[
            "Minimize Z = 3x1 + 2x2",
            "Subject to: 2x1 + x2 >= 4   and   x1 + 3x2 >= 6",
            "Multiply both constraints by -1 to convert to <= slack form.",
        ],
        label="LP formulation",
        fontsize=12,
        fill_color=(0.96, 0.97, 1.0),
    )
    b3_box = c1.add_table_block(
        block_id="P1_B3",
        rect=(32, 195, 568, 355),
        rows=[
            ["Basis", "x1", "x2", "s1", "s2", "RHS"],
            ["s1", "-2", "-1", "1", "0", "-4"],
            ["s2", "-1", "-3", "0", "1", "-6"],
            ["Z", "3", "2", "0", "0", "0"],
        ],
        label="Initial infeasible Dual Simplex tableau",
        reference_symbols=["-2", "-1", "-3", "-4", "-6", "3", "2", "s1", "s2", "RHS"],
    )
    c1.add_text_block(
        block_id="P1_B4",
        block_type="margin_note",
        rect=(32, 415, 330, 505),
        lines=[
            "Key rule: Most negative RHS leaves first!",
            "Here s2 has RHS = -6 < -4, so s2 leaves.",
        ],
        label="Leaving-row margin rule",
        depends_on=["P1_B3"],
        fill_color=(1.0, 0.98, 0.88),
        border_color=(0.75, 0.62, 0.15),
    )
    c1.add_arrow_block(
        block_id="P1_B5",
        start=(350, 445),
        end=(525, 315),
        caption="Pivot row (s2)",
        label="Arrow to leaving row s2",
        depends_on=["P1_B3", "P1_B4"],
    )
    c1.add_ask_query(
        query_id="q_ds1_leaving",
        selected_box=b3_box,
        question="Which variable leaves the basis and why?",
        relevant_block_ids=["P1_B3", "P1_B4"],
        expected_terms=["s2", "-6"],
    )
    finalize(
        c1,
        category="math_table",
        modality="photo",
        group_id="dual_simplex_2p",
        page_number=1,
        simulate_photo=True,
        seed=1,
        notes="Synthetic Dual Simplex tableau page 1.",
    )

    # 2. Dual Simplex Page 2 (cross-page dependency on Page 1)
    c2 = _PageCanvas(page_id="synth_02_dual_simplex_p2", paper_rgb=(0.99, 0.98, 0.95))
    c2.add_text_block(
        block_id="P2_B1",
        block_type="title",
        rect=(32, 24, 568, 66),
        lines=["Dual Simplex Method - Page 2: Ratio Test & Pivot"],
        label="Page 2 title",
        fontsize=16,
        fontname="hebo",
        border_color=None,
    )
    c2.add_text_block(
        block_id="P2_B2",
        block_type="derivation_step",
        rect=(32, 85, 568, 195),
        lines=[
            "Ratio test on row s2 (from Page 1 tableau):",
            "  x1: |3 / (-1)| = 3",
            "  x2: |2 / (-3)| = 2/3   <-- minimum ratio (x2 enters!)",
            "Pivot element = -3 at (s2, x2). Divide row s2 by -3.",
        ],
        label="Minimum ratio test",
        needs_hires_read=True,
        reference_symbols=["|3 / (-1)| = 3", "|2 / (-3)| = 2/3", "-3", "x2", "s2"],
        depends_on=["synth_01_dual_simplex_p1:P1_B3"],
    )
    t2_box = c2.add_table_block(
        block_id="P2_B3",
        rect=(32, 225, 568, 385),
        rows=[
            ["Basis", "x1", "x2", "s1", "s2", "RHS"],
            ["s1", "-5/3", "0", "1", "-1/3", "-2"],
            ["x2", "1/3", "1", "0", "-1/3", "2"],
            ["Z", "7/3", "0", "0", "2/3", "-4"],
        ],
        label="Updated tableau after pivoting x2 in for s2",
        reference_symbols=["-5/3", "1/3", "-1/3", "7/3", "2/3", "-2", "2", "-4"],
        depends_on=["P2_B2"],
    )
    c2.add_text_block(
        block_id="P2_B4",
        block_type="equation_block",
        rect=(32, 420, 568, 500),
        lines=[
            "Next iteration pivot: s1 leaves (RHS = -2), x1 enters (-5/3).",
            "Optimal check stops only once every RHS >= 0.",
        ],
        label="Optimality stopping criterion",
        needs_hires_read=True,
        reference_symbols=["RHS = -2", "-5/3", "RHS >= 0", "s1", "x1"],
        depends_on=["P2_B3"],
        fill_color=(0.95, 0.99, 0.95),
    )
    c2.add_ask_query(
        query_id="q_ds2_ratio",
        selected_box=t2_box,
        question="Why is s1 still infeasible after this pivot?",
        relevant_block_ids=["P2_B3", "P2_B4"],
        expected_terms=["-2", "RHS"],
    )
    finalize(
        c2,
        category="math_table",
        modality="photo",
        group_id="dual_simplex_2p",
        page_number=2,
        simulate_photo=True,
        seed=2,
        notes="Cross-page follow-up referencing synth_01_dual_simplex_p1:P1_B3.",
    )

    # 3. Gaussian Elimination Matrix
    c3 = _PageCanvas(page_id="synth_03_gaussian_matrix", paper_rgb=(0.98, 0.98, 0.96))
    c3.add_text_block(
        block_id="P1_B1",
        block_type="title",
        rect=(32, 26, 568, 66),
        lines=["Linear Algebra: Gaussian Elimination"],
        label="Title",
        fontsize=16,
        fontname="hebo",
        border_color=None,
    )
    m1_box = c3.add_text_block(
        block_id="P1_B2",
        block_type="matrix",
        rect=(32, 90, 290, 225),
        lines=[
            "[  1   2  -1 |  3 ]",
            "[  2   1   1 |  4 ]",
            "[ -1   3   2 |  5 ]",
        ],
        label="Initial augmented matrix",
        needs_hires_read=True,
        reference_symbols=["-1", "2", "3", "4", "5"],
        fontname="cour",
        fontsize=13,
    )
    c3.add_text_block(
        block_id="P1_B3",
        block_type="derivation_step",
        rect=(315, 90, 568, 225),
        lines=[
            "Row operations:",
            "R2 <- R2 - 2*R1",
            "R3 <- R3 + R1",
        ],
        label="Elimination steps",
        needs_hires_read=True,
        reference_symbols=["R2 - 2*R1", "R3 + R1"],
        depends_on=["P1_B2"],
        fontname="cour",
    )
    c3.add_text_block(
        block_id="P1_B4",
        block_type="matrix",
        rect=(32, 275, 360, 415),
        lines=[
            "[  1   2  -1 |  3 ]",
            "[  0  -3   3 | -2 ]",
            "[  0   5   1 |  8 ]",
        ],
        label="Matrix after column-1 elimination",
        needs_hires_read=True,
        reference_symbols=["-3", "-2", "5", "8", "-1"],
        depends_on=["P1_B3"],
        fontname="cour",
        fontsize=13,
    )
    c3.add_text_block(
        block_id="P1_B5",
        block_type="margin_note",
        rect=(385, 290, 568, 405),
        lines=["Watch the sign!", "4 - 2(3) = -2"],
        label="Sign warning note",
        fill_color=(1.0, 0.96, 0.88),
        border_color=(0.75, 0.55, 0.15),
    )
    c3.add_ask_query(
        query_id="q_gauss_sign",
        selected_box=m1_box,
        question="How did RHS of R2 become -2?",
        relevant_block_ids=["P1_B2", "P1_B3", "P1_B4", "P1_B5"],
        expected_terms=["-2", "R2"],
    )
    finalize(
        c3,
        category="handwritten_style_math",
        modality="photo",
        simulate_photo=True,
        seed=3,
        notes="Augmented matrix with negative signs.",
    )

    # 4. Eigenvalues
    c4 = _PageCanvas(page_id="synth_04_eigenvalues", paper_rgb=(0.98, 0.99, 0.97))
    c4.add_text_block(
        block_id="P1_B1",
        block_type="title",
        rect=(32, 26, 568, 66),
        lines=["Eigenvalues of a 2x2 Matrix"],
        label="Title",
        fontsize=16,
        fontname="hebo",
        border_color=None,
    )
    c4.add_text_block(
        block_id="P1_B2",
        block_type="matrix",
        rect=(32, 92, 250, 195),
        lines=["A = [  3   4 ]", "    [  2   1 ]"],
        label="Matrix A",
        needs_hires_read=True,
        reference_symbols=["3", "4", "2", "1"],
        fontname="cour",
        fontsize=13,
    )
    c4.add_text_block(
        block_id="P1_B3",
        block_type="equation_block",
        rect=(32, 225, 568, 340),
        lines=[
            "det(A - L*I) = (3 - L)(1 - L) - (4)(2) = 0",
            "L^2 - 4L + 3 - 8 = 0  =>  L^2 - 4L - 5 = 0",
        ],
        label="Characteristic equation",
        needs_hires_read=True,
        reference_symbols=["L^2 - 4L - 5 = 0", "-8", "3"],
        depends_on=["P1_B2"],
        fontname="cour",
    )
    eq_eig = c4.add_text_block(
        block_id="P1_B4",
        block_type="derivation_step",
        rect=(32, 375, 568, 490),
        lines=[
            "Factor: (L - 5)(L + 1) = 0",
            "Eigenvalues: L1 = 5,   L2 = -1",
            "Check trace: 5 + (-1) = 4 = 3 + 1 (matches!)",
        ],
        label="Factoring and trace check",
        needs_hires_read=True,
        reference_symbols=["L1 = 5", "L2 = -1", "(L - 5)(L + 1) = 0"],
        depends_on=["P1_B3"],
    )
    c4.add_ask_query(
        query_id="q_eig_check",
        selected_box=eq_eig,
        question="How does the trace verify these eigenvalues?",
        relevant_block_ids=["P1_B2", "P1_B4"],
        expected_terms=["5", "-1", "4"],
    )
    finalize(
        c4,
        category="handwritten_style_math",
        modality="photo",
        simulate_photo=True,
        seed=4,
    )

    # 5. Integration by Parts
    c5 = _PageCanvas(page_id="synth_05_calculus_ibp", paper_rgb=(0.99, 0.98, 0.96))
    c5.add_text_block(
        block_id="P1_B1",
        block_type="title",
        rect=(32, 26, 568, 66),
        lines=["Calculus: Integration by Parts"],
        label="Title",
        fontsize=16,
        fontname="hebo",
        border_color=None,
    )
    c5.add_text_block(
        block_id="P1_B2",
        block_type="problem_statement",
        rect=(32, 86, 568, 145),
        lines=["Evaluate:  int( x * e^(-2x) dx )"],
        label="Integral problem",
        fontname="cour",
        fontsize=13,
    )
    c5.add_table_block(
        block_id="P1_B3",
        rect=(32, 175, 568, 290),
        rows=[
            ["Choice", "Expression", "Derivative / Integral"],
            ["u", "x", "du = dx"],
            ["dv", "e^(-2x) dx", "v = -(1/2) e^(-2x)"],
        ],
        label="u-dv substitution table",
        reference_symbols=["u", "x", "du = dx", "e^(-2x)", "-(1/2)"],
        depends_on=["P1_B2"],
    )
    c5.add_text_block(
        block_id="P1_B4",
        block_type="derivation_step",
        rect=(32, 325, 568, 455),
        lines=[
            "int(u dv) = u*v - int(v du)",
            "= -(1/2) x e^(-2x) + (1/2) int(e^(-2x) dx)",
            "= -(1/2) x e^(-2x) - (1/4) e^(-2x) + C",
        ],
        label="Step-by-step evaluation",
        needs_hires_read=True,
        reference_symbols=["-(1/2)", "-(1/4)", "e^(-2x)", "+ C"],
        depends_on=["P1_B3"],
        fontname="cour",
    )
    finalize(
        c5,
        category="handwritten_style_math",
        modality="photo",
        simulate_photo=True,
        seed=5,
    )

    # 6. OS Deadlock Theory + Resource Allocation Diagram
    c6 = _PageCanvas(page_id="synth_06_theory_deadlock", paper_rgb=(0.98, 0.98, 0.99))
    c6.add_text_block(
        block_id="P1_B1",
        block_type="title",
        rect=(32, 24, 568, 66),
        lines=["Operating Systems: Deadlock & Coffman Conditions"],
        label="Title",
        fontsize=15.5,
        fontname="hebo",
        border_color=None,
    )
    c6.add_text_block(
        block_id="P1_B2",
        block_type="problem_statement",
        rect=(32, 85, 568, 195),
        lines=[
            "Four necessary conditions for deadlock:",
            "1. Mutual Exclusion  (non-shareable resource)",
            "2. Hold and Wait     (holds >= 1, waits for another)",
            "3. No Preemption     (released voluntarily only)",
            "4. Circular Wait     (closed cycle of waits)",
        ],
        label="Coffman conditions",
        fill_color=(0.96, 0.97, 1.0),
    )
    diag_r = pymupdf.Rect(32, 235, 340, 455)
    c6.page.draw_rect(diag_r, color=(0.2, 0.25, 0.35), width=1.1)
    c6.page.draw_circle(pymupdf.Point(110, 300), 26, color=(0.15, 0.35, 0.75), width=1.8)
    c6.page.insert_text((101, 305), "P1", fontsize=12, fontname="hebo")
    c6.page.draw_circle(pymupdf.Point(260, 390), 26, color=(0.15, 0.35, 0.75), width=1.8)
    c6.page.insert_text((251, 395), "P2", fontsize=12, fontname="hebo")
    c6.page.draw_rect(pymupdf.Rect(236, 276, 284, 324), color=(0.15, 0.55, 0.35), width=1.8)
    c6.page.insert_text((251, 305), "R1", fontsize=12, fontname="hebo")
    c6.page.draw_rect(pymupdf.Rect(86, 366, 134, 414), color=(0.15, 0.55, 0.35), width=1.8)
    c6.page.insert_text((101, 395), "R2", fontsize=12, fontname="hebo")
    c6.page.draw_line(pymupdf.Point(136, 300), pymupdf.Point(236, 300), color=(0.2, 0.2, 0.2), width=1.5)
    c6.page.draw_line(pymupdf.Point(260, 324), pymupdf.Point(260, 364), color=(0.2, 0.2, 0.2), width=1.5)
    c6.page.draw_line(pymupdf.Point(234, 390), pymupdf.Point(134, 390), color=(0.2, 0.2, 0.2), width=1.5)
    c6.page.draw_line(pymupdf.Point(110, 366), pymupdf.Point(110, 326), color=(0.2, 0.2, 0.2), width=1.5)
    c6.blocks.append(
        GoldenBlock(
            block_id="P1_B3",
            type="diagram",
            box=c6._to_norm_box(diag_r),
            needs_hires_read=False,
            label="Resource allocation cycle diagram",
            exact_text="Cycle P1 -> R1 -> P2 -> R2 -> P1",
            depends_on=["P1_B2"],
        )
    )
    c6.add_text_block(
        block_id="P1_B4",
        block_type="margin_note",
        rect=(370, 255, 568, 395),
        lines=[
            "Single-instance rule:",
            "Cycle in RAG implies",
            "deadlock is guaranteed.",
        ],
        label="Exam shortcut note",
        fill_color=(1.0, 0.98, 0.88),
        border_color=(0.75, 0.62, 0.15),
    )
    finalize(
        c6,
        category="handwritten_style_theory",
        modality="photo",
        simulate_photo=True,
        seed=6,
    )

    # 7. DBMS Normalization Dense PDF
    c7 = _PageCanvas(page_id="synth_07_dbms_normalization")
    c7.add_text_block(
        block_id="P1_B1",
        block_type="title",
        rect=(32, 24, 568, 64),
        lines=["Database Normalization: 1NF through BCNF"],
        label="Title",
        fontsize=16,
        fontname="hebo",
        border_color=None,
    )
    c7.add_table_block(
        block_id="P1_B2",
        rect=(32, 85, 568, 300),
        rows=[
            ["Form", "Eliminates", "Requirement"],
            ["1NF", "Repeating groups", "Atomic cell values"],
            ["2NF", "Partial dependency", "Full key dependency"],
            ["3NF", "Transitive dep.", "RHS prime or LHS superkey"],
            ["BCNF", "Any non-key det.", "Every determinant superkey"],
        ],
        label="Normalization comparison table",
        reference_symbols=["1NF", "2NF", "3NF", "BCNF", "superkey"],
    )
    c7.add_text_block(
        block_id="P1_B3",
        block_type="equation_block",
        rect=(32, 335, 568, 425),
        lines=[
            "Functional Dependencies:  A -> B,  B -> C  =>  A -> C",
            "Lossless join test:  (R1 n R2) -> R1  or  (R1 n R2) -> R2",
        ],
        label="FD and lossless join rules",
        needs_hires_read=True,
        reference_symbols=["A -> B", "B -> C", "R1 n R2"],
        depends_on=["P1_B2"],
        fontname="cour",
    )
    c7.add_text_block(
        block_id="P1_B4",
        block_type="margin_note",
        rect=(32, 460, 568, 525),
        lines=["Tip: BCNF guarantees zero redundancy from FDs, but may lose dependency preservation."],
        label="BCNF tradeoff note",
        fill_color=(0.95, 0.96, 1.0),
    )
    finalize(c7, category="dense_pdf", modality="pdf")

    # 8. Bayes Theorem Dense PDF
    c8 = _PageCanvas(page_id="synth_08_bayes_theorem")
    c8.add_text_block(
        block_id="P1_B1",
        block_type="title",
        rect=(32, 24, 568, 64),
        lines=["Probability: Bayes' Theorem Diagnostic Example"],
        label="Title",
        fontsize=15.5,
        fontname="hebo",
        border_color=None,
    )
    c8.add_table_block(
        block_id="P1_B2",
        rect=(32, 85, 568, 235),
        rows=[
            ["Parameter", "Symbol", "Value"],
            ["Prevalence", "P(D)", "0.01"],
            ["Sensitivity", "P(+ | D)", "0.95"],
            ["False Positive", "P(+ | ~D)", "0.08"],
        ],
        label="Diagnostic test parameters",
        reference_symbols=["P(D)", "0.01", "P(+ | D)", "0.95", "P(+ | ~D)", "0.08"],
    )
    c8.add_text_block(
        block_id="P1_B3",
        block_type="derivation_step",
        rect=(32, 270, 568, 430),
        lines=[
            "P(+) = P(+|D)P(D) + P(+|~D)P(~D)",
            "     = (0.95)(0.01) + (0.08)(0.99) = 0.0095 + 0.0792 = 0.0887",
            "P(D | +) = 0.0095 / 0.0887 = 0.1071  (~10.7%)",
        ],
        label="Posterior probability calculation",
        needs_hires_read=True,
        reference_symbols=["0.0095", "0.0792", "0.0887", "0.1071", "10.7%"],
        depends_on=["P1_B2"],
        fontname="cour",
    )
    finalize(c8, category="dense_pdf", modality="pdf")

    # 9. Physics Free-Body Diagram
    c9 = _PageCanvas(page_id="synth_09_physics_fbd")
    c9.add_text_block(
        block_id="P1_B1",
        block_type="title",
        rect=(32, 24, 568, 64),
        lines=["Mechanics: Block on a Rough Inclined Plane"],
        label="Title",
        fontsize=15.5,
        fontname="hebo",
        border_color=None,
    )
    fbd_r = pymupdf.Rect(32, 85, 360, 320)
    c9.page.draw_rect(fbd_r, color=(0.2, 0.25, 0.35), width=1.1)
    c9.page.draw_polyline(
        [pymupdf.Point(70, 290), pymupdf.Point(330, 290), pymupdf.Point(330, 145), pymupdf.Point(70, 290)],
        color=(0.15, 0.2, 0.25),
        width=2.0,
    )
    c9.page.draw_rect(pymupdf.Rect(185, 192, 232, 232), color=(0.15, 0.35, 0.7), fill=(0.88, 0.92, 1.0), width=1.6)
    c9.page.insert_text((202, 216), "m", fontsize=12, fontname="hebo")
    c9.page.draw_line(pymupdf.Point(208, 232), pymupdf.Point(208, 282), color=(0.75, 0.15, 0.15), width=1.8)
    c9.page.insert_text((214, 275), "mg", fontsize=10.5, fontname="hebo")
    c9.page.draw_line(pymupdf.Point(208, 200), pymupdf.Point(175, 142), color=(0.1, 0.5, 0.2), width=1.8)
    c9.page.insert_text((160, 140), "N", fontsize=10.5, fontname="hebo")
    c9.page.insert_text((108, 282), "30 deg", fontsize=10, fontname="helv")
    c9.blocks.append(
        GoldenBlock(
            block_id="P1_B2",
            type="diagram",
            box=c9._to_norm_box(fbd_r),
            needs_hires_read=False,
            label="Inclined plane free-body diagram",
            exact_text="Block m on 30 deg incline with forces mg, N, f_k",
        )
    )
    c9.add_text_block(
        block_id="P1_B3",
        block_type="equation_block",
        rect=(32, 355, 568, 470),
        lines=[
            "Perpendicular:  N = mg * cos(30)",
            "Parallel:       m*a = mg * sin(30) - mu_k * N",
            "Result:         a = g * (sin(30) - mu_k * cos(30))",
        ],
        label="Newton's 2nd law force balance",
        needs_hires_read=True,
        reference_symbols=["N = mg * cos(30)", "sin(30)", "mu_k", "g"],
        depends_on=["P1_B2"],
        fontname="cour",
    )
    c9.add_text_block(
        block_id="P1_B4",
        block_type="margin_note",
        rect=(385, 120, 568, 250),
        lines=["Friction f_k acts", "UP the plane,", "opposing motion."],
        label="Friction direction note",
        fill_color=(1.0, 0.98, 0.88),
        border_color=(0.75, 0.62, 0.15),
    )
    finalize(c9, category="diagram_physics", modality="photo", simulate_photo=True, seed=9)

    # 10. Crowded 16:9 Slide — Big-O & Master Theorem
    c10 = _PageCanvas(page_id="synth_10_bigo_slide", width_pt=800.0, height_pt=450.0, dpi=115)
    c10.add_text_block(
        block_id="P1_B1",
        block_type="title",
        rect=(28, 20, 772, 60),
        lines=["Algorithm Complexity & Master Theorem (Slide 4)"],
        label="Slide title",
        fontsize=17,
        fontname="hebo",
        border_color=None,
    )
    c10.add_table_block(
        block_id="P1_B2",
        rect=(28, 80, 420, 310),
        rows=[
            ["Algorithm", "Best", "Worst"],
            ["Binary Search", "O(1)", "O(log n)"],
            ["Merge Sort", "O(n log n)", "O(n log n)"],
            ["Quick Sort", "O(n log n)", "O(n^2)"],
            ["Insertion Sort", "O(n)", "O(n^2)"],
        ],
        label="Time complexity table",
        reference_symbols=["O(1)", "O(log n)", "O(n log n)", "O(n^2)", "O(n)"],
    )
    c10.add_text_block(
        block_id="P1_B3",
        block_type="equation_block",
        rect=(455, 80, 772, 230),
        lines=[
            "T(n) = a * T(n / b) + f(n)",
            "Merge Sort: a=2, b=2, f(n)=n",
            "n^(log_b a) = n^1 == f(n)",
            "=> Case 2: T(n) = Theta(n log n)",
        ],
        label="Master Theorem application",
        needs_hires_read=True,
        reference_symbols=["a=2", "b=2", "n^(log_b a)", "Theta(n log n)"],
        fontname="cour",
        fontsize=11,
    )
    c10.add_text_block(
        block_id="P1_B4",
        block_type="margin_note",
        rect=(455, 265, 772, 345),
        lines=[
            "Exam trap: Quick Sort worst case hits",
            "O(n^2) on sorted input with naive pivot.",
        ],
        label="Quick Sort pivot note",
        fill_color=(1.0, 0.96, 0.88),
        border_color=(0.75, 0.55, 0.15),
    )
    c10.add_arrow_block(
        block_id="P1_B5",
        start=(450, 210),
        end=(400, 195),
        caption="Matches",
        label="Arrow linking Master Theorem to Merge Sort",
        depends_on=["P1_B2", "P1_B3"],
    )
    finalize(c10, category="crowded_slide", modality="slides")

    # 11. Crowded 16:9 Slide — Truth Table & De Morgan
    c11 = _PageCanvas(page_id="synth_11_logic_slide", width_pt=800.0, height_pt=450.0, dpi=115)
    c11.add_text_block(
        block_id="P1_B1",
        block_type="title",
        rect=(28, 18, 772, 56),
        lines=["Digital Logic: Truth Table & De Morgan's Law"],
        label="Slide title",
        fontsize=17,
        fontname="hebo",
        border_color=None,
    )
    c11.add_table_block(
        block_id="P1_B2",
        rect=(28, 76, 385, 395),
        rows=[
            ["A", "B", "A AND B", "NOT(A AND B)"],
            ["0", "0", "0", "1"],
            ["0", "1", "0", "1"],
            ["1", "0", "0", "1"],
            ["1", "1", "1", "0"],
        ],
        label="NAND truth table",
        reference_symbols=["A AND B", "NOT(A AND B)", "0", "1"],
    )
    c11.add_text_block(
        block_id="P1_B3",
        block_type="derivation_step",
        rect=(420, 76, 772, 220),
        lines=[
            "De Morgan's Law:",
            "NOT(A AND B) = (NOT A) OR (NOT B)",
            "NOT(A OR B)  = (NOT A) AND (NOT B)",
        ],
        label="De Morgan identities",
        needs_hires_read=True,
        reference_symbols=["NOT(A AND B)", "(NOT A) OR (NOT B)", "(NOT A) AND (NOT B)"],
        fontname="cour",
        fontsize=11,
    )
    gate_r = pymupdf.Rect(420, 250, 772, 395)
    c11.page.draw_rect(gate_r, color=(0.2, 0.25, 0.35), width=1.1)
    c11.page.draw_rect(pymupdf.Rect(500, 290, 585, 355), color=(0.15, 0.35, 0.7), fill=(0.90, 0.94, 1.0), width=1.6)
    c11.page.insert_text((520, 327), "AND", fontsize=12, fontname="hebo")
    c11.page.draw_circle(pymupdf.Point(595, 322), 8, color=(0.75, 0.15, 0.15), width=1.6)
    c11.page.draw_line(pymupdf.Point(455, 306), pymupdf.Point(500, 306), color=(0.1, 0.1, 0.1), width=1.4)
    c11.page.draw_line(pymupdf.Point(455, 338), pymupdf.Point(500, 338), color=(0.1, 0.1, 0.1), width=1.4)
    c11.page.draw_line(pymupdf.Point(603, 322), pymupdf.Point(710, 322), color=(0.1, 0.1, 0.1), width=1.4)
    c11.page.insert_text((440, 310), "A", fontsize=10.5, fontname="hebo")
    c11.page.insert_text((440, 342), "B", fontsize=10.5, fontname="hebo")
    c11.page.insert_text((716, 326), "Y", fontsize=10.5, fontname="hebo")
    c11.blocks.append(
        GoldenBlock(
            block_id="P1_B4",
            type="diagram",
            box=c11._to_norm_box(gate_r),
            needs_hires_read=False,
            label="NAND gate schematic",
            exact_text="Inputs A, B -> AND gate -> invert bubble -> output Y",
            depends_on=["P1_B2"],
        )
    )
    finalize(c11, category="crowded_slide", modality="slides")

    # 12. Statistics Exam Cram Cheat Sheet
    c12 = _PageCanvas(page_id="synth_12_stats_cheatsheet")
    c12.add_text_block(
        block_id="P1_B1",
        block_type="title",
        rect=(32, 24, 568, 64),
        lines=["Statistics Quick-Recall Sheet"],
        label="Title",
        fontsize=16,
        fontname="hebo",
        border_color=None,
    )
    c12.add_text_block(
        block_id="P1_B2",
        block_type="equation_block",
        rect=(32, 85, 568, 210),
        lines=[
            "Mean:       mu = (1/n) * sum(x_i)",
            "Variance:   sigma^2 = (1/n) * sum((x_i - mu)^2)",
            "Z-Score:    z = (x - mu) / sigma",
        ],
        label="Summary statistics formulas",
        needs_hires_read=True,
        reference_symbols=["mu", "sigma^2", "z = (x - mu) / sigma", "1/n"],
        fontname="cour",
    )
    c12.add_table_block(
        block_id="P1_B3",
        rect=(32, 245, 568, 410),
        rows=[
            ["Distribution", "Mean", "Variance"],
            ["Binomial(n, p)", "n*p", "n*p*(1 - p)"],
            ["Poisson(lam)", "lam", "lam"],
            ["Normal(mu, s)", "mu", "s^2"],
        ],
        label="Core distributions table",
        reference_symbols=["n*p", "n*p*(1 - p)", "lam", "s^2"],
    )
    c12.add_text_block(
        block_id="P1_B4",
        block_type="margin_note",
        rect=(32, 445, 568, 520),
        lines=["Central Limit Theorem (CLT): for n >= 30, sample mean is approximately Normal."],
        label="CLT threshold rule",
        fill_color=(0.95, 0.99, 0.95),
        border_color=(0.15, 0.55, 0.30),
    )
    finalize(c12, category="dense_pdf", modality="pdf")

    return items


def generate(output_dir: Path | None = None) -> None:
    root = output_dir or resolve_dataset_dir()
    pages_dir = root / "pages"
    labels_dir = root / "labels"
    pages_dir.mkdir(parents=True, exist_ok=True)
    labels_dir.mkdir(parents=True, exist_ok=True)

    entries: list[ManifestEntry] = []
    for page, img in _build_pages():
        img_path = root / page.image_file
        buf = io.BytesIO()
        if img_path.suffix.lower() in (".jpg", ".jpeg"):
            img.save(buf, format="JPEG", quality=85, optimize=True)
        else:
            img.save(buf, format="PNG", optimize=True)
        img_path.write_bytes(buf.getvalue())
        img.close()

        label_file = f"labels/{page.page_id}.json"
        (root / label_file).write_text(
            json.dumps(page.model_dump(mode="json"), indent=2) + "\n",
            encoding="utf-8",
        )
        entries.append(
            ManifestEntry(
                page_id=page.page_id,
                image_file=page.image_file,
                label_file=label_file,
                category=page.category,
                source_origin=page.source_origin,
            )
        )

    manifest = GoldenManifest(
        dataset_version="1.0.0",
        description=(
            "PointNote Day 22 golden baseline dataset (12 synthetic pages covering all 9 "
            "BlockTypes, cross-page Dual Simplex dependencies, and Circle & Ask queries). "
            "Real handwritten photos can be added alongside these using README.md."
        ),
        pages=entries,
    )
    (root / "manifest.json").write_text(
        json.dumps(manifest.model_dump(mode="json"), indent=2) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    generate()
