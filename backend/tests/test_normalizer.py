import io
import subprocess
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pymupdf
import pytest
from PIL import Image, ImageDraw, ImageFilter

from app.config import Settings
from app.services.normalizer import (
    DISPLAY_MAX_EDGE_PHOTO,
    DISPLAY_MAX_EDGE_TYPED,
    HIRES_MAX_EDGE,
    RawUpload,
    compute_sharpness_score,
    create_normalized_session,
    extract_ink_mask,
    normalize_uploads,
)
from app.services.session_store import list_sessions, load_session


def _make_settings(tmp_path: Path, *, blur_threshold: float = 80.0) -> Settings:
    return Settings(
        blur_threshold=blur_threshold,
        data_dir=tmp_path / "data",
        sessions_dir=tmp_path / "data" / "sessions",
        db_path=tmp_path / "data" / "app.db",
    )


def _draw_crisp_notes_image(width: int = 800, height: int = 1000) -> Image.Image:
    img = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([80, 100, 680, 220], outline=(15, 23, 42), width=4)
    for y in range(280, 760, 48):
        draw.line([(90, y), (650, y)], fill=(20, 20, 20), width=3)
    return img


def _image_bytes(img: Image.Image, fmt: str = "PNG", exif: bytes | None = None) -> bytes:
    buf = io.BytesIO()
    if exif is not None:
        img.save(buf, format=fmt, exif=exif)
    else:
        img.save(buf, format=fmt)
    return buf.getvalue()


def _build_pdf_bytes(num_pages: int) -> bytes:
    doc = pymupdf.open()
    try:
        for idx in range(num_pages):
            page = doc.new_page(width=595, height=842)
            page.insert_text((72, 100), f"Lecture Slide {idx + 1}: Dual Simplex Method")
        return doc.tobytes()
    finally:
        doc.close()


def test_exif_transpose_and_dual_resolution_photo(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    # Build landscape image (2600x1800) with EXIF Orientation=6 (90 deg CW -> portrait 1800x2600)
    raw_img = _draw_crisp_notes_image(width=2600, height=1800)
    exif = Image.Exif()
    exif[274] = 6  # Orientation: Rotate 90 CW
    jpg_bytes = _image_bytes(raw_img, fmt="JPEG", exif=exif.tobytes())

    pages = normalize_uploads(
        [RawUpload(filename="page1.jpg", content=jpg_bytes)],
        session_id="sess-photo",
        settings=settings,
    )
    assert len(pages) == 1
    page = pages[0]
    # Portrait orientation restored and resized to 1600px max edge for display
    assert page.height > page.width
    assert page.height == DISPLAY_MAX_EDGE_PHOTO == 1600
    assert Path(page.hires_path).exists()
    with Image.open(page.hires_path) as hires:
        assert max(hires.size) == HIRES_MAX_EDGE == 2400
    mask_path = settings.sessions_dir / "sess-photo" / "page_001_ink_mask.png"
    assert mask_path.exists()


def test_blur_detection_flags_blurry_photo_only(tmp_path: Path) -> None:
    crisp = _draw_crisp_notes_image(900, 1100)
    blurry = crisp.filter(ImageFilter.GaussianBlur(radius=9))
    crisp_score = compute_sharpness_score(crisp)
    blurry_score = compute_sharpness_score(blurry)
    assert crisp_score > blurry_score

    settings = _make_settings(tmp_path, blur_threshold=(crisp_score + blurry_score) / 2.0)
    pages = normalize_uploads(
        [
            RawUpload(filename="crisp.png", content=_image_bytes(crisp)),
            RawUpload(filename="blurry.png", content=_image_bytes(blurry)),
        ],
        session_id="sess-blur",
        settings=settings,
    )
    assert pages[0].is_blurry is False
    assert pages[1].is_blurry is True


def test_ink_mask_captures_drawn_strokes(tmp_path: Path) -> None:
    blank = Image.new("RGB", (400, 400), (255, 255, 255))
    drawn = _draw_crisp_notes_image(400, 400)
    blank_pixels = int(np.count_nonzero(np.array(extract_ink_mask(blank))))
    drawn_pixels = int(np.count_nonzero(np.array(extract_ink_mask(drawn))))
    assert blank_pixels == 0
    assert drawn_pixels > 500


def test_pdf_conversion_and_page_limit(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    pdf_bytes = _build_pdf_bytes(3)
    session = create_normalized_session(
        [RawUpload(filename="lecture.pdf", content=pdf_bytes)],
        title="Optimization Lecture",
        settings=settings,
        session_id="sess-pdf",
        max_pages=5,
    )
    assert len(session.pages) == 3
    assert session.pages[0].display_url == "/static/sessions/sess-pdf/page_001_display.png"
    assert session.pages[0].is_blurry is False
    assert max(session.pages[0].width, session.pages[0].height) == DISPLAY_MAX_EDGE_TYPED == 1200
    with Image.open(session.pages[0].hires_path) as hires:
        assert max(hires.size) <= HIRES_MAX_EDGE == 2400

    loaded = load_session(settings.sessions_dir, "sess-pdf")
    assert loaded.title == "Optimization Lecture"
    assert len(list_sessions(settings.sessions_dir)) == 1

    too_many_pdf = _build_pdf_bytes(6)
    with pytest.raises(ValueError, match="exceeding the session limit"):
        normalize_uploads(
            [RawUpload(filename="big.pdf", content=too_many_pdf)],
            session_id="sess-too-big",
            settings=settings,
            max_pages=5,
        )


def test_pptx_conversion_via_mocked_libreoffice(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    pdf_bytes = _build_pdf_bytes(2)

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        outdir = Path(cmd[cmd.index("--outdir") + 1])
        (outdir / "input.pdf").write_bytes(pdf_bytes)
        return subprocess.CompletedProcess(cmd, 0, stdout="Converted", stderr="")

    with (
        patch("app.services.normalizer.find_soffice_executable", return_value="soffice"),
        patch("app.services.normalizer.subprocess.run", side_effect=fake_run),
    ):
        pages = normalize_uploads(
            [RawUpload(filename="slides.pptx", content=b"fake-pptx-bytes")],
            session_id="sess-pptx",
            settings=settings,
        )
    assert len(pages) == 2
    assert (settings.sessions_dir / "sess-pptx" / "page_002_display.png").exists()


def test_unsupported_extension_raises_value_error(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    with pytest.raises(ValueError, match="Unsupported file format"):
        normalize_uploads(
            [RawUpload(filename="notes.docx", content=b"abc")],
            session_id="sess-bad",
            settings=settings,
        )


def test_resolution_constants_and_caps() -> None:
    assert DISPLAY_MAX_EDGE_TYPED == 1200
    assert DISPLAY_MAX_EDGE_PHOTO == 1600
    assert HIRES_MAX_EDGE == 2400
    assert DISPLAY_MAX_EDGE_TYPED <= DISPLAY_MAX_EDGE_PHOTO <= HIRES_MAX_EDGE


def test_corrupt_files_and_pixel_bombs_raise_value_error(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    with pytest.raises(ValueError, match="Invalid or corrupted image"):
        normalize_uploads(
            [RawUpload(filename="fake.png", content=b"not-a-real-png")],
            session_id="sess-bad-img",
            settings=settings,
        )
    with pytest.raises(ValueError, match="Invalid or corrupted PDF"):
        normalize_uploads(
            [RawUpload(filename="fake.pdf", content=b"not-a-real-pdf")],
            session_id="sess-bad-pdf",
            settings=settings,
        )

    tight_settings = settings.model_copy(update={"max_image_pixels": 50_000})
    large_pdf = _build_pdf_bytes(1)
    with pytest.raises(ValueError, match="maximum allowed pixel dimensions"):
        normalize_uploads(
            [RawUpload(filename="huge.pdf", content=large_pdf)],
            session_id="sess-pdf-bomb",
            settings=tight_settings,
        )
