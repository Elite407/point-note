import io
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

import cv2
import numpy as np
import pymupdf
from PIL import Image, ImageOps

from app.config import Settings
from app.models.schemas import PageInfo, SessionInfo
from app.services.session_store import save_session, session_dir_for

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
PDF_EXTENSIONS = {".pdf"}
SLIDE_EXTENSIONS = {".ppt", ".pptx"}
SUPPORTED_EXTENSIONS = IMAGE_EXTENSIONS | PDF_EXTENSIONS | SLIDE_EXTENSIONS

SourceKind = Literal["photo", "pdf", "slides"]

DISPLAY_MAX_EDGE_PHOTO = 1500
DISPLAY_MAX_EDGE_TYPED = 1200
HIRES_MAX_EDGE = 2400
PDF_RENDER_DPI = 200


@dataclass(frozen=True)
class RawUpload:
    """In-memory uploaded file container decoupled from HTTP framework types."""

    filename: str
    content: bytes


def _extension_for(filename: str) -> str:
    return Path(filename).suffix.lower()


def find_soffice_executable() -> str | None:
    """Locate LibreOffice CLI executable across PATH and common install locations."""
    for candidate in ("soffice", "libreoffice"):
        found = shutil.which(candidate)
        if found:
            return found

    if os.name == "nt":
        for win_path in (
            r"C:\Program Files\LibreOffice\program\soffice.exe",
            r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
        ):
            if Path(win_path).exists():
                return win_path
    return None


def _resize_to_max_edge(img: Image.Image, max_edge: int) -> Image.Image:
    width, height = img.size
    longest = max(width, height)
    if longest <= max_edge:
        return img.copy()
    scale = max_edge / float(longest)
    new_size = (max(1, round(width * scale)), max(1, round(height * scale)))
    return img.resize(new_size, Image.Resampling.LANCZOS)


def _to_clean_rgb(img: Image.Image) -> Image.Image:
    """Convert any image mode (including RGBA/palette) onto an opaque white RGB canvas."""
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        white_bg = Image.new("RGB", rgba.size, (255, 255, 255))
        white_bg.paste(rgba, mask=rgba.getchannel("A"))
        return white_bg
    if img.mode != "RGB":
        return img.convert("RGB")
    return img


def enhance_photo_contrast(img: Image.Image) -> Image.Image:
    """Apply gentle CLAHE luminance normalization to remove uneven camera lighting."""
    rgb_arr = np.array(img)
    lab = cv2.cvtColor(rgb_arr, cv2.COLOR_RGB2LAB)
    l_channel, a_channel, b_channel = cv2.split(lab)
    clahe = cv2.createCLAHE(clipLimit=1.8, tileGridSize=(8, 8))
    l_enhanced = clahe.apply(l_channel)
    merged = cv2.merge((l_enhanced, a_channel, b_channel))
    rgb_out = cv2.cvtColor(merged, cv2.COLOR_LAB2RGB)
    return Image.fromarray(rgb_out)


def compute_sharpness_score(img: Image.Image) -> float:
    """Compute Laplacian variance on grayscale display image (higher means sharper)."""
    gray = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2GRAY)
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def extract_ink_mask(img: Image.Image) -> Image.Image:
    """Generate a binary foreground ink mask (255 = ink/text, 0 = background)."""
    gray = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2GRAY)
    smoothed = cv2.GaussianBlur(gray, (3, 3), 0)
    mask = cv2.adaptiveThreshold(
        smoothed,
        255,
        cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
        cv2.THRESH_BINARY_INV,
        21,
        10,
    )
    kernel = np.ones((2, 2), np.uint8)
    cleaned = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel, iterations=1)
    return Image.fromarray(cleaned)


def _render_pdf_bytes(pdf_bytes: bytes, max_pages: int) -> list[Image.Image]:
    """Render PDF bytes into RGB Pillow images at PDF_RENDER_DPI."""
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        if doc.page_count == 0:
            raise ValueError("Uploaded PDF has 0 pages.")
        if doc.page_count > max_pages:
            raise ValueError(
                f"PDF has {doc.page_count} pages, exceeding the session limit of {max_pages} pages."
            )
        zoom = PDF_RENDER_DPI / 72.0
        matrix = pymupdf.Matrix(zoom, zoom)
        pages: list[Image.Image] = []
        for page in doc:
            pix = page.get_pixmap(matrix=matrix, alpha=False)
            pages.append(Image.frombytes("RGB", (pix.width, pix.height), pix.samples))
        return pages
    finally:
        doc.close()


def _convert_slides_to_pdf_bytes(filename: str, content: bytes) -> bytes:
    """Convert .ppt/.pptx bytes to PDF bytes via LibreOffice headless."""
    soffice = find_soffice_executable()
    if not soffice:
        raise RuntimeError(
            "LibreOffice (soffice) is required for .ppt/.pptx conversion. "
            "Install LibreOffice and ensure 'soffice' is available on PATH."
        )

    with tempfile.TemporaryDirectory() as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        safe_name = f"input{_extension_for(filename)}"
        src_path = tmp_dir / safe_name
        src_path.write_bytes(content)

        try:
            subprocess.run(
                [
                    soffice,
                    "--headless",
                    "--convert-to",
                    "pdf",
                    str(src_path),
                    "--outdir",
                    str(tmp_dir),
                ],
                check=True,
                timeout=60,
                capture_output=True,
                text=True,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"Slide conversion timed out for {filename!r}.") from exc
        except subprocess.CalledProcessError as exc:
            raise RuntimeError(
                f"LibreOffice failed to convert {filename!r}: {exc.stderr or exc.stdout}"
            ) from exc

        pdf_candidates = list(tmp_dir.glob("*.pdf"))
        if not pdf_candidates:
            raise RuntimeError(f"LibreOffice produced no PDF output for {filename!r}.")
        return pdf_candidates[0].read_bytes()


def normalize_uploads(
    uploads: list[RawUpload],
    *,
    session_id: str,
    settings: Settings,
    max_pages: int | None = None,
) -> list[PageInfo]:
    """Run Stage 1 normalization across JPG/PNG, PDF, and PPT/PPTX uploads."""
    if not uploads:
        raise ValueError("At least one note file must be uploaded.")

    page_limit = max_pages if max_pages is not None else settings.max_pages_per_session
    extracted: list[tuple[Image.Image, SourceKind]] = []

    for upload in uploads:
        ext = _extension_for(upload.filename)
        if ext not in SUPPORTED_EXTENSIONS:
            raise ValueError(
                f"Unsupported file format {ext!r} for {upload.filename!r}. "
                f"Supported: {sorted(SUPPORTED_EXTENSIONS)}"
            )

        if ext in IMAGE_EXTENSIONS:
            with Image.open(io.BytesIO(upload.content)) as raw_img:
                oriented = ImageOps.exif_transpose(raw_img)
                cleaned = enhance_photo_contrast(_to_clean_rgb(oriented))
            extracted.append((cleaned, "photo"))
        elif ext in PDF_EXTENSIONS:
            remaining = page_limit - len(extracted)
            if remaining <= 0:
                raise ValueError(f"Upload exceeds session limit of {page_limit} pages.")
            for page_img in _render_pdf_bytes(upload.content, max_pages=remaining):
                extracted.append((page_img, "pdf"))
        else:
            remaining = page_limit - len(extracted)
            if remaining <= 0:
                raise ValueError(f"Upload exceeds session limit of {page_limit} pages.")
            pdf_bytes = _convert_slides_to_pdf_bytes(upload.filename, upload.content)
            for page_img in _render_pdf_bytes(pdf_bytes, max_pages=remaining):
                extracted.append((page_img, "slides"))

        if len(extracted) > page_limit:
            raise ValueError(
                f"Total page count ({len(extracted)}) exceeds session limit of {page_limit} pages."
            )

    s_dir = session_dir_for(settings.sessions_dir, session_id)
    s_dir.mkdir(parents=True, exist_ok=True)

    pages: list[PageInfo] = []
    for idx, (page_img, source_kind) in enumerate(extracted, start=1):
        hires_img = _resize_to_max_edge(page_img, HIRES_MAX_EDGE)
        display_max = DISPLAY_MAX_EDGE_PHOTO if source_kind == "photo" else DISPLAY_MAX_EDGE_TYPED
        display_img = _resize_to_max_edge(hires_img, display_max)

        sharpness = compute_sharpness_score(display_img)
        is_blurry = source_kind == "photo" and sharpness < settings.blur_threshold
        ink_mask = extract_ink_mask(display_img)

        display_name = f"page_{idx:03d}_display.png"
        hires_name = f"page_{idx:03d}_hires.png"
        mask_name = f"page_{idx:03d}_ink_mask.png"

        display_path = s_dir / display_name
        hires_path = s_dir / hires_name
        mask_path = s_dir / mask_name

        display_img.save(display_path, format="PNG")
        hires_img.save(hires_path, format="PNG")
        ink_mask.save(mask_path, format="PNG")

        pages.append(
            PageInfo(
                page_number=idx,
                display_url=f"/static/sessions/{session_id}/{display_name}",
                hires_path=str(hires_path),
                width=display_img.width,
                height=display_img.height,
                sharpness_score=round(sharpness, 2),
                is_blurry=is_blurry,
                ink_coverage=0.0,
                blocks=[],
            )
        )

    return pages


def create_normalized_session(
    uploads: list[RawUpload],
    *,
    title: str,
    settings: Settings,
    session_id: str | None = None,
    max_pages: int | None = None,
) -> SessionInfo:
    """Create and persist a normalized SessionInfo ready for Stage 2 segmentation."""
    resolved_id = session_id or uuid4().hex[:12]
    pages = normalize_uploads(
        uploads,
        session_id=resolved_id,
        settings=settings,
        max_pages=max_pages,
    )
    session = SessionInfo(
        session_id=resolved_id,
        title=title.strip() or "Untitled Notes",
        pages=pages,
        created_at=datetime.now(UTC).isoformat(),
    )
    save_session(settings.sessions_dir, session)
    return session
