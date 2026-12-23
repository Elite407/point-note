import io
import logging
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

logger = logging.getLogger(__name__)

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
PDF_EXTENSIONS = {".pdf"}
SLIDE_EXTENSIONS = {".ppt", ".pptx"}
SUPPORTED_EXTENSIONS = IMAGE_EXTENSIONS | PDF_EXTENSIONS | SLIDE_EXTENSIONS

SourceKind = Literal["photo", "pdf", "slides"]

DISPLAY_MAX_EDGE_PHOTO = 1600
DISPLAY_MAX_EDGE_TYPED = 1200
HIRES_MAX_EDGE = 2400
PDF_RENDER_DPI = 200
DEFAULT_MAX_IMAGE_PIXELS = 40_000_000
DEFAULT_SOFFICE_TIMEOUT_SECONDS = 60

SlideConversionFailureReason = Literal["unavailable", "timeout", "failed"]


class SlideConversionError(RuntimeError):
    """Raised when LibreOffice slide conversion is unavailable, times out, or fails."""

    def __init__(self, message: str, *, reason: SlideConversionFailureReason = "failed") -> None:
        super().__init__(message)
        self.reason = reason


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
        rgba.close()
        return white_bg
    if img.mode != "RGB":
        return img.convert("RGB")
    return img.copy()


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
    """Compute Laplacian variance on grayscale image (higher means sharper)."""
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


def _render_pdf_bytes(
    pdf_bytes: bytes,
    max_pages: int,
    *,
    filename: str = "document.pdf",
    max_pixels: int = DEFAULT_MAX_IMAGE_PIXELS,
) -> list[Image.Image]:
    """Render PDF bytes into RGB Pillow images at PDF_RENDER_DPI with bomb bounds."""
    try:
        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    except Exception as exc:
        raise ValueError(f"Invalid or corrupted PDF file {filename!r}.") from exc

    try:
        if doc.is_encrypted:
            raise ValueError(f"Password-protected PDF {filename!r} is not supported.")
        if doc.page_count == 0:
            raise ValueError("Uploaded PDF has 0 pages.")
        if doc.page_count > max_pages:
            raise ValueError(
                f"PDF has {doc.page_count} pages, exceeding the session limit of {max_pages} pages."
            )
        zoom = PDF_RENDER_DPI / 72.0
        matrix = pymupdf.Matrix(zoom, zoom)
        pages: list[Image.Image] = []
        for idx, page in enumerate(doc, start=1):
            est_w = max(1, int(page.rect.width * zoom))
            est_h = max(1, int(page.rect.height * zoom))
            if est_w * est_h > max_pixels:
                raise ValueError(
                    f"Page {idx} of {filename!r} exceeds maximum allowed pixel dimensions."
                )
            pix = page.get_pixmap(matrix=matrix, alpha=False)
            pages.append(Image.frombytes("RGB", (pix.width, pix.height), pix.samples))
        return pages
    finally:
        doc.close()


def _convert_slides_to_pdf_bytes(
    filename: str,
    content: bytes,
    *,
    timeout_seconds: int = DEFAULT_SOFFICE_TIMEOUT_SECONDS,
) -> bytes:
    """Convert .ppt/.pptx bytes to PDF bytes via isolated LibreOffice headless."""
    soffice = find_soffice_executable()
    if not soffice:
        raise SlideConversionError(
            "Slide conversion (LibreOffice) is unavailable on this server. "
            "Export your deck as PDF and upload the PDF instead.",
            reason="unavailable",
        )

    with tempfile.TemporaryDirectory() as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        profile_dir = tmp_dir / "lo_profile"
        profile_dir.mkdir(parents=True, exist_ok=True)
        safe_name = f"input{_extension_for(filename)}"
        src_path = tmp_dir / safe_name
        src_path.write_bytes(content)

        try:
            subprocess.run(
                [
                    soffice,
                    "--headless",
                    "--norestore",
                    "--nolockcheck",
                    "--nodefault",
                    f"-env:UserInstallation={profile_dir.as_uri()}",
                    "--convert-to",
                    "pdf",
                    str(src_path),
                    "--outdir",
                    str(tmp_dir),
                ],
                check=True,
                timeout=max(1, timeout_seconds),
                capture_output=True,
                text=True,
            )
        except subprocess.TimeoutExpired as exc:
            raise SlideConversionError(
                f"Slide conversion timed out for {filename!r} after {max(1, timeout_seconds)}s. "
                "Export your deck as PDF and upload the PDF instead.",
                reason="timeout",
            ) from exc
        except subprocess.CalledProcessError as exc:
            logger.warning(
                "LibreOffice conversion failed for %s: %s",
                filename,
                exc.stderr or exc.stdout,
            )
            raise SlideConversionError(
                f"Failed to convert slide deck {filename!r}. "
                "Export it as PDF and upload the PDF instead.",
                reason="failed",
            ) from exc

        pdf_candidates = list(tmp_dir.glob("*.pdf"))
        if not pdf_candidates:
            raise SlideConversionError(
                f"Slide converter produced no PDF output for {filename!r}. "
                "Export it as PDF and upload the PDF instead.",
                reason="failed",
            )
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
    max_pixels = getattr(settings, "max_image_pixels", DEFAULT_MAX_IMAGE_PIXELS)
    extracted: list[tuple[Image.Image, SourceKind]] = []

    try:
        for upload in uploads:
            ext = _extension_for(upload.filename)
            if ext not in SUPPORTED_EXTENSIONS:
                raise ValueError(
                    f"Unsupported file format {ext!r} for {upload.filename!r}. "
                    f"Supported: {sorted(SUPPORTED_EXTENSIONS)}"
                )

            if ext in IMAGE_EXTENSIONS:
                if len(extracted) >= page_limit:
                    raise ValueError(f"Upload exceeds session limit of {page_limit} pages.")
                prev_limit = Image.MAX_IMAGE_PIXELS
                Image.MAX_IMAGE_PIXELS = max_pixels
                try:
                    with Image.open(io.BytesIO(upload.content)) as raw_img:
                        if raw_img.width * raw_img.height > max_pixels:
                            raise ValueError(
                                f"Image {upload.filename!r} exceeds maximum pixel dimensions."
                            )
                        oriented = ImageOps.exif_transpose(raw_img)
                        clean_rgb = _to_clean_rgb(oriented)
                        if oriented is not raw_img:
                            oriented.close()
                        cleaned = enhance_photo_contrast(clean_rgb)
                        clean_rgb.close()
                except ValueError:
                    raise
                except Exception as exc:
                    raise ValueError(
                        f"Invalid or corrupted image file {upload.filename!r}."
                    ) from exc
                finally:
                    Image.MAX_IMAGE_PIXELS = prev_limit
                extracted.append((cleaned, "photo"))
            elif ext in PDF_EXTENSIONS:
                remaining = page_limit - len(extracted)
                if remaining <= 0:
                    raise ValueError(f"Upload exceeds session limit of {page_limit} pages.")
                for page_img in _render_pdf_bytes(
                    upload.content,
                    max_pages=remaining,
                    filename=upload.filename,
                    max_pixels=max_pixels,
                ):
                    extracted.append((page_img, "pdf"))
            else:
                remaining = page_limit - len(extracted)
                if remaining <= 0:
                    raise ValueError(f"Upload exceeds session limit of {page_limit} pages.")
                soffice_timeout = int(
                    getattr(settings, "soffice_timeout_seconds", DEFAULT_SOFFICE_TIMEOUT_SECONDS)
                )
                pdf_bytes = _convert_slides_to_pdf_bytes(
                    upload.filename,
                    upload.content,
                    timeout_seconds=soffice_timeout,
                )
                for page_img in _render_pdf_bytes(
                    pdf_bytes,
                    max_pages=remaining,
                    filename=upload.filename,
                    max_pixels=max_pixels,
                ):
                    extracted.append((page_img, "slides"))

            if len(extracted) > page_limit:
                raise ValueError(
                    f"Total page count ({len(extracted)}) exceeds session limit "
                    f"of {page_limit} pages."
                )

        s_dir = session_dir_for(settings.sessions_dir, session_id)
        s_dir.mkdir(parents=True, exist_ok=True)

        pages: list[PageInfo] = []
        for idx, (page_img, source_kind) in enumerate(extracted, start=1):
            hires_img = _resize_to_max_edge(page_img, HIRES_MAX_EDGE)
            page_img.close()
            display_max = (
                DISPLAY_MAX_EDGE_PHOTO if source_kind == "photo" else DISPLAY_MAX_EDGE_TYPED
            )
            display_img = _resize_to_max_edge(hires_img, display_max)

            # Compute Gate 1 Laplacian blur score on hires_img per CORE_PIPELINE.md.
            sharpness = compute_sharpness_score(hires_img)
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

            display_w, display_h = display_img.size
            display_img.close()
            hires_img.close()
            ink_mask.close()

            pages.append(
                PageInfo(
                    page_number=idx,
                    display_url=f"/static/sessions/{session_id}/{display_name}",
                    hires_path=str(hires_path),
                    width=display_w,
                    height=display_h,
                    sharpness_score=round(sharpness, 2),
                    is_blurry=is_blurry,
                    ink_coverage=0.0,
                    blocks=[],
                )
            )

        return pages
    finally:
        for img, _ in extracted:
            try:
                img.close()
            except Exception:
                pass


def create_normalized_session(
    uploads: list[RawUpload],
    *,
    title: str,
    settings: Settings,
    session_id: str | None = None,
    owner_user_id: str = "",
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
        owner_user_id=owner_user_id,
        title=title.strip() or "Untitled Notes",
        pages=pages,
        created_at=datetime.now(UTC).isoformat(),
    )
    save_session(settings.sessions_dir, session)
    return session
