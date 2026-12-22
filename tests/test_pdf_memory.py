"""Tests for memory-bounded, classification-aware PDF extraction backpressure."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

from app import pdf_extractors
from app.pdf_extractors import (
    MAX_LAYOUT_DRAWINGS_PER_PAGE,
    MAX_OCR_PIXMAP_EDGE_PX,
    PyMuPDFExtractor,
    _render_clamped_jpeg,
)


def _make_pdf(path: Path, pages: list[tuple[float, float, str]]) -> None:
    import pymupdf

    doc = pymupdf.open()
    for w, h, text in pages:
        page = doc.new_page(width=w, height=h)
        if text:
            page.insert_text((36, 72), text)
    doc.save(str(path))
    doc.close()


def test_kitchen_deals_skips_pymupdf4llm_layout_markdown(tmp_path: Path):
    pdf_path = tmp_path / "flyer.pdf"
    _make_pdf(pdf_path, [(612, 792, "Local Market Weekly Deals: Strawberries $1.99/lb, Chicken Breast $2.49/lb")])

    with patch("pymupdf4llm.to_markdown") as mock_md:
        text, used_ocr, count = PyMuPDFExtractor().extract_pdf(
            pdf_path,
            "flyer.pdf",
            use_layout_markdown=False,
        )

    assert count == 1
    assert used_ocr is False
    assert "Strawberries" in text
    mock_md.assert_not_called()


def test_normal_pdf_uses_page_by_page_layout_and_guards_dense_graphics(tmp_path: Path):
    pdf_path = tmp_path / "report.pdf"
    _make_pdf(
        pdf_path,
        [
            (612, 792, "Page 1 Vet Invoice for Buddy: Annual Wellness Exam $85.00"),
            (612, 792, "Page 2 Graphic Brochure with hundreds of promotional vector shapes"),
        ],
    )

    real_open = __import__("pymupdf").open

    class _WrappedPage:
        def __init__(self, inner, drawing_count: int):
            self._inner = inner
            self._drawing_count = drawing_count

        def get_text(self, *args, **kwargs):
            return self._inner.get_text(*args, **kwargs)

        def get_drawings(self):
            return [None] * self._drawing_count

    class _WrappedDoc:
        def __init__(self, inner):
            self._inner = inner

        def __len__(self):
            return len(self._inner)

        def __getitem__(self, idx):
            return _WrappedPage(self._inner[idx], 10 if idx == 0 else MAX_LAYOUT_DRAWINGS_PER_PAGE + 50)

        def close(self):
            self._inner.close()

    with (
        patch("pymupdf.open", side_effect=lambda p: _WrappedDoc(real_open(p))),
        patch("pymupdf4llm.to_markdown", return_value="| Item | Cost |\n|---|---|\n| Exam | $85 |") as mock_md,
    ):
        text, used_ocr, count = PyMuPDFExtractor().extract_pdf(
            pdf_path,
            "report.pdf",
            use_layout_markdown=True,
        )

    assert count == 2
    assert used_ocr is False
    # Page 1 used pymupdf4llm page-by-page; Page 2 skipped pymupdf4llm due to drawing density
    assert mock_md.call_count == 1
    assert mock_md.call_args.kwargs["pages"] == [0]
    assert "| Exam | $85 |" in text
    assert "Graphic Brochure" in text


def test_render_clamped_jpeg_keeps_letter_at_150dpi_and_clamps_posters(tmp_path: Path):
    import pymupdf

    pdf_path = tmp_path / "sizes.pdf"
    # Page 0: Standard US Letter (8.5x11" = 612x792pt); Page 1: Giant 36x48" poster (2592x3456pt)
    _make_pdf(pdf_path, [(612, 792, "Letter"), (2592, 3456, "Poster")])

    doc = pymupdf.open(str(pdf_path))
    try:
        letter_jpg = _render_clamped_jpeg(doc[0], dpi=150)
        poster_jpg = _render_clamped_jpeg(doc[1], dpi=150)
    finally:
        doc.close()

    letter_pix = pymupdf.Pixmap(letter_jpg)
    poster_pix = pymupdf.Pixmap(poster_jpg)
    lw, lh = letter_pix.width, letter_pix.height
    pw, ph = poster_pix.width, poster_pix.height

    # Standard US Letter stays at exact 150 DPI (1275 x 1650)
    assert abs(lw - 1275) <= 2
    assert abs(lh - 1650) <= 2
    # Giant poster is clamped to <= MAX_OCR_PIXMAP_EDGE_PX (2000px) on its longest edge
    assert max(pw, ph) <= MAX_OCR_PIXMAP_EDGE_PX + 2
    assert max(pw, ph) >= MAX_OCR_PIXMAP_EDGE_PX - 10
    assert pdf_extractors._PDF_WORK_SEMAPHORE is not None
