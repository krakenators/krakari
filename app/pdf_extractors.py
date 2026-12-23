"""Pluggable PDF extraction interface (`PDFExtractor`) with PyMuPDF as default backend.

Allows swapping the underlying PDF parser (e.g., to `pypdf`/`pypdfium2` for permissive
commercial licensing) via `PDF_BACKEND` or `register_pdf_extractor()` without touching
the ingestion pipeline.
"""

from __future__ import annotations

import gc
import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from app.config import get_settings
from app.llm import get_llm_client

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[str, dict[str, Any]], None]
DEFAULT_MAX_PDF_OCR_PAGES = 25
MAX_OCR_PIXMAP_EDGE_PX = 2000
MAX_LAYOUT_DRAWINGS_PER_PAGE = 800

# Serialize local CPU/RAM-intensive PDF parsing & rendering so concurrent worker jobs
# queue gracefully instead of spiking pod memory and triggering OOMKills.
# Released during network-bound Vision OCR HTTP calls so I/O still overlaps.
_PDF_WORK_SEMAPHORE = threading.Semaphore(1)


class OCRProvider(Protocol):
    """Pluggable OCR backend protocol (e.g., `cloud_vision` default, local `rapidocr` in Phase 5B)."""

    name: str

    def is_available(self) -> bool:
        """Return True when this OCR provider is configured and ready to process images."""
        ...

    def extract_text(
        self,
        image_bytes: bytes,
        mime_type: str,
        *,
        filename: str = "image.jpg",
    ) -> str:
        """Extract plain/markdown text from raw image bytes."""
        ...


class CloudVisionOCRProvider:
    """Default OCR provider delegating to the configured multimodal LLMClient."""

    name = "cloud_vision"

    def is_available(self) -> bool:
        return bool(get_llm_client().enabled)

    def extract_text(
        self,
        image_bytes: bytes,
        mime_type: str,
        *,
        filename: str = "image.jpg",
    ) -> str:
        llm = get_llm_client()
        if not llm.enabled:
            raise ValueError("Vision OCR requires LLM_API_KEY (or an active AI provider) to be configured.")
        return llm.extract_text_from_media(image_bytes, mime_type, filename=filename)


_OCR_PROVIDERS: dict[str, Callable[[], OCRProvider]] = {
    "cloud_vision": CloudVisionOCRProvider,
}


def register_ocr_provider(name: str, factory: Callable[[], OCRProvider]) -> None:
    """Register a custom OCR backend (e.g., local offline `rapidocr` or `tesseract`)."""
    _OCR_PROVIDERS[name.strip().lower()] = factory


def available_ocr_providers() -> list[str]:
    return sorted(_OCR_PROVIDERS.keys())


def get_ocr_provider(backend: str | None = None) -> OCRProvider:
    chosen = (backend or get_settings().ocr_backend or "cloud_vision").strip().lower()
    factory = _OCR_PROVIDERS.get(chosen)
    if factory is None:
        raise ValueError(
            f"Unknown OCR_BACKEND='{chosen}'. Available backends: {', '.join(available_ocr_providers())}"
        )
    return factory()


class PDFExtractor(Protocol):
    name: str

    def extract_pdf(
        self,
        pdf_path: Path,
        filename: str,
        *,
        progress_cb: ProgressCallback | None = None,
        max_ocr_pages: int | None = None,
        use_layout_markdown: bool = True,
        ocr_backend: str | None = None,
    ) -> tuple[str, bool, int]:
        """Return `(extracted_markdown_text, used_vision_ocr, page_count)`."""
        ...


def _render_clamped_jpeg(page: Any, *, dpi: int = 150, max_edge_px: int = MAX_OCR_PIXMAP_EDGE_PX) -> bytes:
    """Render a PyMuPDF page to JPEG at `dpi`, clamping oversized poster pages to `max_edge_px`."""
    import pymupdf

    scale = dpi / 72.0
    rect = page.rect
    longest_px = max(rect.width, rect.height) * scale
    if longest_px > max_edge_px and longest_px > 0:
        scale *= max_edge_px / longest_px
    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale))
    try:
        return pix.tobytes("jpeg", jpg_quality=82)
    finally:
        del pix
        pymupdf.TOOLS.store_shrink(100)


class PyMuPDFExtractor:
    """Default PyMuPDF + pymupdf4llm extractor with memory-bounded page-by-page extraction."""

    name = "pymupdf"

    def extract_pdf(
        self,
        pdf_path: Path,
        filename: str,
        *,
        progress_cb: ProgressCallback | None = None,
        max_ocr_pages: int | None = None,
        use_layout_markdown: bool = True,
        ocr_backend: str | None = None,
    ) -> tuple[str, bool, int]:
        import pymupdf
        import pymupdf4llm

        effective_max_ocr = (
            max_ocr_pages
            if max_ocr_pages is not None
            else max(1, int(get_settings().max_pdf_ocr_pages or DEFAULT_MAX_PDF_OCR_PAGES))
        )

        used_ocr = False
        page_count = 0
        page_texts: list[str] = []
        scanned_indices: list[int] = []

        if progress_cb:
            progress_cb("extracting", {"message": "Extracting PDF text & tables…"})

        # Phase 1: Extract text/markdown page-by-page under semaphore to bound peak RAM
        with _PDF_WORK_SEMAPHORE:
            doc = pymupdf.open(str(pdf_path))
            try:
                page_count = len(doc)
                for idx in range(page_count):
                    page = doc[idx]
                    plain = (page.get_text("text") or "").strip()
                    if len(plain) < 30:
                        scanned_indices.append(idx)

                    extracted_page = plain
                    if use_layout_markdown and plain:
                        try:
                            drawing_count = len(page.get_drawings())
                        except Exception:
                            drawing_count = 0
                        if drawing_count <= MAX_LAYOUT_DRAWINGS_PER_PAGE:
                            try:
                                md_page = (pymupdf4llm.to_markdown(doc, pages=[idx]) or "").strip()
                                if md_page:
                                    extracted_page = md_page
                            except Exception:
                                logger.warning(
                                    "pymupdf4llm failed on %s page %d; falling back to plain text",
                                    filename,
                                    idx + 1,
                                    exc_info=True,
                                )
                        else:
                            logger.info(
                                "Skipping pymupdf4llm on graphic-heavy %s page %d (%d drawings); using plain text",
                                filename,
                                idx + 1,
                                drawing_count,
                            )

                    if extracted_page:
                        page_texts.append(extracted_page)
                    pymupdf.TOOLS.store_shrink(100)
            finally:
                doc.close()
                pymupdf.TOOLS.store_shrink(100)
                gc.collect()

        md_text = "\n\n".join(page_texts).strip()

        # Phase 2: Selective OCR on scanned pages via pluggable OCRProvider (lock only for local
        # pixmap render, release during network/OCR call so concurrent worker jobs still overlap I/O)
        if scanned_indices:
            ocr_provider = get_ocr_provider(ocr_backend)
            if ocr_provider.is_available():
                ocr_targets = scanned_indices[:effective_max_ocr]
                total_ocr = len(ocr_targets)
                ocr_sections: list[str] = []
                for pos, idx in enumerate(ocr_targets, start=1):
                    if progress_cb:
                        progress_cb(
                            "ocr",
                            {
                                "message": f"Running OCR ({ocr_provider.name}, page {pos}/{total_ocr})…",
                                "done": pos - 1,
                                "total": total_ocr,
                            },
                        )
                    try:
                        with _PDF_WORK_SEMAPHORE:
                            doc = pymupdf.open(str(pdf_path))
                            try:
                                jpeg_bytes = _render_clamped_jpeg(doc[idx], dpi=150)
                            finally:
                                doc.close()
                                pymupdf.TOOLS.store_shrink(100)
                        page_ocr = ocr_provider.extract_text(
                            jpeg_bytes,
                            "image/jpeg",
                            filename=f"{filename}#page-{idx + 1}",
                        )
                        del jpeg_bytes
                        if page_ocr:
                            used_ocr = True
                            ocr_sections.append(f"[Page {idx + 1} OCR]\n{page_ocr}")
                    except Exception:
                        logger.warning("Vision OCR failed on %s page %d", filename, idx + 1, exc_info=True)
                if ocr_sections:
                    md_text = (
                        f"{md_text}\n\n" + "\n\n".join(ocr_sections)
                        if md_text
                        else "\n\n".join(ocr_sections)
                    )
                gc.collect()

        return md_text.strip(), used_ocr, page_count


_PDF_EXTRACTORS: dict[str, Callable[[], PDFExtractor]] = {
    "pymupdf": PyMuPDFExtractor,
}


def register_pdf_extractor(name: str, factory: Callable[[], PDFExtractor]) -> None:
    """Register a custom PDF extractor backend (e.g., `pypdf`, `pypdfium2`, or external OCR)."""
    _PDF_EXTRACTORS[name.strip().lower()] = factory


def available_pdf_extractors() -> list[str]:
    return sorted(_PDF_EXTRACTORS.keys())


def get_pdf_extractor(backend: str | None = None) -> PDFExtractor:
    chosen = (backend or get_settings().pdf_backend or "pymupdf").strip().lower()
    factory = _PDF_EXTRACTORS.get(chosen)
    if factory is None:
        raise ValueError(
            f"Unknown PDF_BACKEND='{chosen}'. Available backends: {', '.join(available_pdf_extractors())}"
        )
    return factory()
