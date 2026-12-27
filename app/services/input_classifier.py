"""Extensible multimodal Input Classifier for chat captures & uploads.

Determines which workspace/domain an incoming upload or capture belongs to
(`household`, `kitchen_deals`, `kitchen`, and future domains like `research`,
`health`, `finance`) before running the heavy ingestion pipeline:
  1. Explicit Destination picked by the user in `+` -> trusted immediately (0 tokens).
  2. Strong keyword/filename hint -> fast-path classification (0 tokens).
  3. Lightweight multimodal LLM pass (via `LLMRouter`) -> inspects up to 2 preview
     images or a short text snippet and only routes away from `household` when
     confidence >= 0.75.
"""

from __future__ import annotations

import base64
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.config import get_settings
from app.llm_router import get_effective_ai_config, get_llm_router
from app.services.pii_shield import is_local_llm_base_url

logger = logging.getLogger(__name__)

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic", ".heif"}

_CIRCULAR_HINT_RE = re.compile(
    r"\b(circular|weekly\s+ad|coupon\s+book|savings\s+book|store\s+deals?|grocery\s+deals?|sale\s+flyer|promo\s+flyer)\b",
    re.IGNORECASE,
)

# Declarative workspace classification catalog — add 1 entry here when adding new domains!
CLASSIFICATION_TARGETS: list[dict[str, str]] = [
    {
        "domain": "kitchen_deals",
        "label": "Store Circular / Weekly Deals",
        "description": (
            "Grocery store weekly circulars, Costco/Sam's coupon books, supermarket sale flyers, "
            "multi-item promotional price sheets, or store discount ads."
        ),
    },
    {
        "domain": "kitchen",
        "label": "Kitchen Recipe",
        "description": (
            "A recipe card, cookbook page photo, recipe screenshot, or cooking instructions with "
            "an ingredients list and preparation steps."
        ),
    },
    {
        "domain": "household",
        "label": "Household Record",
        "description": (
            "Default for everything else: receipts, invoices, vet or doctor visits, medical labs, "
            "warranties, car maintenance, home repairs, school notices, insurance policies, or general notes."
        ),
    },
]

_VALID_DOMAINS = {t["domain"] for t in CLASSIFICATION_TARGETS}

_CLASSIFIER_SYSTEM_PROMPT = (
    "You are a fast, accurate document & photo router for a family knowledge base.\n"
    "Classify the user's upload/capture into exactly ONE target domain:\n"
    + "\n".join(f"- `{t['domain']}` ({t['label']}): {t['description']}" for t in CLASSIFICATION_TARGETS)
    + "\n\nReturn ONLY valid JSON:\n"
    '{"domain": "household | kitchen_deals | kitchen", "confidence": 0.0, "reason": "short 1-sentence reason"}\n\n'
    "Rules:\n"
    "- Store circulars/flyers/coupon books with many discounted grocery products and prices -> `kitchen_deals`.\n"
    "- A single grocery checkout receipt showing what the family ALREADY purchased -> `household` (NOT `kitchen_deals`).\n"
    "- Cookbook pages or recipe cards with ingredients & directions -> `kitchen`.\n"
    "- When uncertain, choose `household` with lower confidence."
)


@dataclass(frozen=True)
class ClassificationResult:
    domain: str
    confidence: float
    method: str  # "explicit" | "keyword" | "llm" | "fallback"
    reason: str = ""


def _label_for_domain(domain: str) -> str:
    for t in CLASSIFICATION_TARGETS:
        if t["domain"] == domain:
            return t["label"]
    return domain


def classify_capture_input(
    *,
    explicit_domain: str | None = None,
    category: str | None = None,
    visibility: str | None = None,
    title: str | None = None,
    caption: str | None = None,
    text: str | None = None,
    attachments: list[dict[str, Any]] | None = None,
    allow_text_classification: bool = False,
) -> ClassificationResult:
    """Classify an incoming capture into a target workspace domain."""
    norm_domain = (explicit_domain or "").strip().lower()
    if norm_domain and norm_domain != "household":
        return ClassificationResult(
            domain=norm_domain,
            confidence=1.0,
            method="explicit",
            reason=f"User selected {_label_for_domain(norm_domain)}",
        )

    norm_cat = (category or "").strip().lower()
    if norm_cat in ("deals", "circular", "kitchen_deals"):
        return ClassificationResult(
            domain="kitchen_deals",
            confidence=1.0,
            method="explicit",
            reason="Explicit deals category",
        )

    att_list = attachments or []
    filenames = [str(a.get("filename") or "") for a in att_list]
    combined_meta = " ".join(part for part in [title, caption, text, *filenames] if part)
    normalized_meta = re.sub(r"[-_]+", " ", combined_meta)
    if normalized_meta and _CIRCULAR_HINT_RE.search(normalized_meta):
        return ClassificationResult(
            domain="kitchen_deals",
            confidence=0.95,
            method="keyword",
            reason="Matched store circular / weekly deals keyword",
        )

    # Never send private or sensitive financial/medical uploads to cloud classification
    norm_vis = (visibility or "").strip().lower()
    if norm_vis == "private" or norm_cat in ("finance", "medical", "dental", "health"):
        return ClassificationResult(
            domain="household",
            confidence=1.0,
            method="privacy_skip",
            reason="Sensitive/private upload kept directly in household vault",
        )

    # Only spend an LLM classification call when there are file attachments (photos/PDFs),
    # OR when `allow_text_classification=True` (headless pipes like Gmail sync) with substantial text.
    body_text = (text or "").strip()
    if not att_list and not (allow_text_classification and len(body_text) >= 80):
        return ClassificationResult(domain="household", confidence=1.0, method="fallback", reason="Plain note")

    cfg = get_effective_ai_config()
    settings = get_settings()
    if (
        settings.pii_shield_enabled
        and (settings.pii_privacy_policy or "").strip().lower() == "local_only"
        and not is_local_llm_base_url(cfg.base_url)
    ):
        return ClassificationResult(
            domain="household",
            confidence=1.0,
            method="privacy_skip",
            reason="Skipped cloud classification under local_only privacy policy",
        )
    if not cfg.api_key and cfg.provider != "ollama":
        return ClassificationResult(domain="household", confidence=0.5, method="fallback", reason="LLM not configured")

    preview_images: list[tuple[str, str]] = []
    snippet_parts: list[str] = []
    if combined_meta.strip():
        snippet_parts.append(f"User text / filenames: {combined_meta.strip()[:1400]}")

    for att in att_list[:2]:
        fp_raw = att.get("file_path")
        if not fp_raw:
            continue
        fp = Path(fp_raw)
        if not fp.is_file():
            continue
        fname = str(att.get("filename") or fp.name)
        ext = Path(fname).suffix.lower()
        ct = str(att.get("content_type") or "").lower()
        if (ext in IMAGE_EXTENSIONS or ct.startswith("image/")) and cfg.capabilities.supports_vision:
            try:
                raw_bytes = fp.read_bytes()
                if len(raw_bytes) <= 12 * 1024 * 1024:
                    mime = ct if ct.startswith("image/") else "image/jpeg"
                    preview_images.append((mime, base64.b64encode(raw_bytes).decode("ascii")))
            except Exception:
                pass
        elif ext == ".pdf" or "pdf" in ct:
            try:
                import pymupdf

                doc = pymupdf.open(str(fp))
                try:
                    page_text = "\n".join((doc[i].get_text("text") or "").strip() for i in range(min(2, len(doc)))).strip()
                    if page_text:
                        snippet_parts.append(f"PDF preview ({fname}):\n{page_text[:1200]}")
                    elif cfg.capabilities.supports_vision and len(doc) > 0:
                        pix = doc[0].get_pixmap(dpi=110)
                        preview_images.append(("image/png", base64.b64encode(pix.tobytes("png")).decode("ascii")))
                finally:
                    doc.close()
            except Exception:
                pass

    if not preview_images and len(snippet_parts) <= 1 and not (allow_text_classification and len(body_text) >= 80):
        return ClassificationResult(domain="household", confidence=0.5, method="fallback", reason="No previewable content")

    try:
        parsed = get_llm_router().extract_json(
            task="extraction",
            system_prompt=_CLASSIFIER_SYSTEM_PROMPT,
            user_prompt="\n\n".join(snippet_parts) or "Classify the attached image(s).",
            images=preview_images or None,
            temperature=0.0,
        )
        detected = str(parsed.get("domain") or "household").strip().lower()
        confidence = float(parsed.get("confidence") or 0.0)
        reason = str(parsed.get("reason") or "").strip()[:200]
        if detected in _VALID_DOMAINS and detected != "household" and confidence >= 0.75:
            logger.info("Input classifier routed capture to %s (conf=%.2f): %s", detected, confidence, reason)
            return ClassificationResult(domain=detected, confidence=confidence, method="llm", reason=reason)
        return ClassificationResult(domain="household", confidence=max(0.5, confidence), method="llm", reason=reason)
    except Exception as exc:
        logger.warning("Input classifier failed; falling back to household: %s", exc)
        return ClassificationResult(domain="household", confidence=0.5, method="fallback", reason="Classifier error")
