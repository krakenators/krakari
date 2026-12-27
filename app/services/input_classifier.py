"""Extensible multimodal Input Classifier for chat captures & headless pipes.

Determines which workspace/domain an incoming upload or capture belongs to
(`household`, `kitchen_deals`, `kitchen`, and any registered future domain like
`research`, `health`, `finance`) before running the heavy ingestion pipeline:
  1. Explicit Destination picked by the user in `+` -> trusted immediately (0 tokens).
  2. Strong keyword/filename hint from `capture_domain_registry` -> fast-path (0 tokens).
  3. Lightweight multimodal LLM pass (via PII-shielded `LLMRouter`) -> inspects up to 2
     preview images or a short text snippet and only routes away from `household` when
     confidence >= 0.75.

All target domains, descriptions, keyword regexes, explicit categories, and disambiguation
rules are read dynamically from `capture_domain_registry` (`app/registries.py`).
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
from app.registries import capture_domain_registry
from app.services.bootstrap import bootstrap_domain_plugins
from app.services.pii_shield import is_local_llm_base_url

logger = logging.getLogger(__name__)

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic", ".heif"}

# Backwards-compatible alias
ensure_builtin_capture_domains = bootstrap_domain_plugins


def _build_classifier_system_prompt() -> str:
    bootstrap_domain_plugins()
    domain_union = " | ".join(capture_domain_registry.domains())
    rules_block = capture_domain_registry.classifier_prompt_rules()
    rules_section = f"\n\nRules:\n{rules_block}" if rules_block else ""
    return (
        "You are a fast, accurate document & photo router for a family knowledge base.\n"
        "Classify the user's upload/capture into exactly ONE target domain:\n"
        + capture_domain_registry.classifier_prompt_targets()
        + "\n\nReturn ONLY valid JSON:\n"
        + f'{{"domain": "{domain_union}", "confidence": 0.0, "reason": "short 1-sentence reason"}}'
        + rules_section
    )


@dataclass(frozen=True)
class ClassificationResult:
    domain: str
    confidence: float
    method: str  # "explicit" | "keyword" | "llm" | "privacy_skip" | "fallback"
    reason: str = ""


def _label_for_domain(domain: str) -> str:
    return capture_domain_registry.label_for(domain)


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
    bootstrap_domain_plugins()
    norm_domain = (explicit_domain or "").strip().lower()
    if norm_domain and norm_domain != "household":
        return ClassificationResult(
            domain=norm_domain,
            confidence=1.0,
            method="explicit",
            reason=f"User selected {_label_for_domain(norm_domain)}",
        )

    cat_spec = capture_domain_registry.match_explicit_category(category)
    if cat_spec is not None:
        return ClassificationResult(
            domain=cat_spec.domain,
            confidence=1.0,
            method="explicit",
            reason=f"Explicit {cat_spec.label} category",
        )

    att_list = attachments or []
    filenames = [str(a.get("filename") or "") for a in att_list]
    combined_meta = " ".join(part for part in [title, caption, text, *filenames] if part)
    normalized_meta = re.sub(r"[-_]+", " ", combined_meta)
    kw_spec = capture_domain_registry.match_keyword(normalized_meta)
    if kw_spec is not None:
        return ClassificationResult(
            domain=kw_spec.domain,
            confidence=0.95,
            method="keyword",
            reason=kw_spec.keyword_reason or f"Matched {kw_spec.label} keyword",
        )

    body_text = (text or "").strip()
    norm_cat = (category or "").strip().lower()
    norm_vis = (visibility or "").strip().lower()

    # Never send sensitive financial/medical categories to cloud classification
    if norm_cat in ("finance", "medical", "dental", "health"):
        return ClassificationResult(
            domain="household",
            confidence=1.0,
            method="privacy_skip",
            reason="Sensitive category kept directly in household vault",
        )

    cfg = get_effective_ai_config()
    settings = get_settings()
    is_local_llm = is_local_llm_base_url(cfg.base_url)
    privacy_policy = (settings.pii_privacy_policy or "").strip().lower()

    if settings.pii_shield_enabled and privacy_policy == "local_only" and not is_local_llm:
        return ClassificationResult(
            domain="household",
            confidence=1.0,
            method="privacy_skip",
            reason="Skipped cloud classification under local_only privacy policy",
        )

    # Privacy guard for `visibility='private'`:
    # - Raw pixels (photos / scanned PDFs) cannot be PII-masked, so private captures NEVER send
    #   images to a cloud LLM.
    # - When using a local LLM (Ollama) OR when a headless text pipe explicitly opts in with
    #   substantial text (`allow_text_classification=True`) AND PII Shield is active, allow
    #   text-only PII-shielded classification (zero raw images).
    allow_private_text_only = (
        allow_text_classification
        and len(body_text) >= 80
        and settings.pii_shield_enabled
        and privacy_policy != "local_only"
    )
    if norm_vis == "private" and not is_local_llm and not allow_private_text_only:
        return ClassificationResult(
            domain="household",
            confidence=1.0,
            method="privacy_skip",
            reason="Private upload kept directly in household vault",
        )

    # Only spend an LLM classification call when there are file attachments (photos/PDFs),
    # OR when `allow_text_classification=True` (headless pipes like Gmail sync) with substantial text.
    if not att_list and not (allow_text_classification and len(body_text) >= 80):
        return ClassificationResult(domain="household", confidence=1.0, method="fallback", reason="Plain note")

    if not cfg.api_key and cfg.provider != "ollama":
        return ClassificationResult(domain="household", confidence=0.5, method="fallback", reason="LLM not configured")

    allow_vision = cfg.capabilities.supports_vision and (norm_vis != "private" or is_local_llm)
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
        if (ext in IMAGE_EXTENSIONS or ct.startswith("image/")) and allow_vision:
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
                    elif allow_vision and len(doc) > 0:
                        pix = doc[0].get_pixmap(dpi=110)
                        preview_images.append(("image/png", base64.b64encode(pix.tobytes("png")).decode("ascii")))
                finally:
                    doc.close()
            except Exception:
                pass

    if not preview_images and len(snippet_parts) <= 1 and not (allow_text_classification and len(body_text) >= 80):
        return ClassificationResult(domain="household", confidence=0.5, method="fallback", reason="No previewable content")

    try:
        valid_domains = set(capture_domain_registry.domains())
        parsed = get_llm_router().extract_json(
            task="extraction",
            system_prompt=_build_classifier_system_prompt(),
            user_prompt="\n\n".join(snippet_parts) or "Classify the attached image(s).",
            images=preview_images or None,
            temperature=0.0,
        )
        detected = str(parsed.get("domain") or "household").strip().lower()
        confidence = float(parsed.get("confidence") or 0.0)
        reason = str(parsed.get("reason") or "").strip()[:200]
        if detected in valid_domains and detected != "household" and confidence >= 0.75:
            logger.info("Input classifier routed capture to %s (conf=%.2f): %s", detected, confidence, reason)
            return ClassificationResult(domain=detected, confidence=confidence, method="llm", reason=reason)
        return ClassificationResult(domain="household", confidence=max(0.5, confidence), method="llm", reason=reason)
    except Exception as exc:
        logger.warning("Input classifier failed; falling back to household: %s", exc)
        return ClassificationResult(domain="household", confidence=0.5, method="fallback", reason="Classifier error")
