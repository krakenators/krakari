"""Unit tests for extensible multimodal Input Classifier (`app/services/input_classifier.py`)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

from app.config import get_settings
from app.services.input_classifier import classify_capture_input


def test_explicit_domain_and_keyword_fast_paths():
    r1 = classify_capture_input(explicit_domain="kitchen_deals")
    assert r1.domain == "kitchen_deals"
    assert r1.method == "explicit"
    assert r1.confidence == 1.0

    r2 = classify_capture_input(explicit_domain="kitchen")
    assert r2.domain == "kitchen"
    assert r2.method == "explicit"

    r3 = classify_capture_input(
        explicit_domain="household",
        caption="Here is this week's Lidl circular",
        attachments=[{"filename": "photo1.jpg"}],
    )
    assert r3.domain == "kitchen_deals"
    assert r3.method == "keyword"


def test_multimodal_llm_classifier_routes_circular_and_recipe_photos(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai/")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_MODEL", "gemini-3.5-flash")
    get_settings.cache_clear()

    img = tmp_path / "1000035042.jpg"
    img.write_bytes(b"\xff\xd8\xff\xe0fakejpeg")

    mock_router = MagicMock()
    mock_router.extract_json.return_value = {
        "domain": "kitchen_deals",
        "confidence": 0.94,
        "reason": "Multi-item supermarket weekly flyer with sale prices",
    }

    try:
        with patch("app.services.input_classifier.get_llm_router", return_value=mock_router):
            res = classify_capture_input(
                explicit_domain="household",
                attachments=[{"file_path": img, "filename": img.name, "content_type": "image/jpeg"}],
            )
            assert res.domain == "kitchen_deals"
            assert res.method == "llm"
            assert res.confidence >= 0.75
            assert len(mock_router.extract_json.call_args.kwargs["images"]) == 1

            # Low-confidence classification safely falls back to household
            mock_router.extract_json.return_value = {
                "domain": "kitchen_deals",
                "confidence": 0.45,
                "reason": "Ambiguous photo",
            }
            res_low = classify_capture_input(
                explicit_domain="household",
                attachments=[{"file_path": img, "filename": img.name, "content_type": "image/jpeg"}],
            )
            assert res_low.domain == "household"

            # High-confidence recipe photo routes to kitchen
            mock_router.extract_json.return_value = {
                "domain": "kitchen",
                "confidence": 0.91,
                "reason": "Cookbook page with ingredients and baking steps",
            }
            res_rec = classify_capture_input(
                explicit_domain="household",
                attachments=[{"file_path": img, "filename": img.name, "content_type": "image/jpeg"}],
            )
            assert res_rec.domain == "kitchen"
            assert res_rec.method == "llm"
    finally:
        get_settings.cache_clear()


def test_classifier_skips_cloud_llm_for_private_financial_or_local_only(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai/")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_MODEL", "gemini-3.5-flash")
    monkeypatch.setenv("PII_SHIELD_ENABLED", "true")
    monkeypatch.setenv("PII_PRIVACY_POLICY", "tokenized_cloud")
    get_settings.cache_clear()

    pdf = tmp_path / "closing_disclosure.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    mock_router = MagicMock()

    try:
        with patch("app.services.input_classifier.get_llm_router", return_value=mock_router):
            res_priv = classify_capture_input(
                explicit_domain="household",
                visibility="private",
                attachments=[{"file_path": pdf, "filename": pdf.name, "content_type": "application/pdf"}],
            )
            assert res_priv.domain == "household"
            assert res_priv.method == "privacy_skip"
            mock_router.extract_json.assert_not_called()

            res_fin = classify_capture_input(
                explicit_domain="household",
                category="finance",
                attachments=[{"file_path": pdf, "filename": pdf.name, "content_type": "application/pdf"}],
            )
            assert res_fin.domain == "household"
            assert res_fin.method == "privacy_skip"
            mock_router.extract_json.assert_not_called()

            monkeypatch.setenv("PII_PRIVACY_POLICY", "local_only")
            get_settings.cache_clear()
            res_local = classify_capture_input(
                explicit_domain="household",
                attachments=[{"file_path": pdf, "filename": pdf.name, "content_type": "application/pdf"}],
            )
            assert res_local.domain == "household"
            assert res_local.method == "privacy_skip"
            mock_router.extract_json.assert_not_called()
    finally:
        get_settings.cache_clear()


def test_private_headless_text_classifies_via_pii_shield_without_raw_images(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai/")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_MODEL", "gemini-3.5-flash")
    monkeypatch.setenv("PII_SHIELD_ENABLED", "true")
    monkeypatch.setenv("PII_PRIVACY_POLICY", "tokenized_cloud")
    get_settings.cache_clear()

    photo = tmp_path / "dinner.jpg"
    photo.write_bytes(b"\xff\xd8\xff\xe0fakejpeg")
    mock_router = MagicMock()
    mock_router.extract_json.return_value = {
        "domain": "kitchen",
        "confidence": 0.93,
        "reason": "Cooking recipe with ingredients and instructions",
    }

    try:
        with patch("app.services.input_classifier.get_llm_router", return_value=mock_router):
            res = classify_capture_input(
                explicit_domain="household",
                visibility="private",
                title="Email: Grandma's Chili",
                text=(
                    "Ingredients: 2 lbs ground beef, 2 cans kidney beans, 1 can diced tomatoes, "
                    "2 tbsp chili powder, 1 diced onion. Directions: brown beef with onion, add spices, simmer 45 min."
                ),
                attachments=[{"file_path": photo, "filename": photo.name, "content_type": "image/jpeg"}],
                allow_text_classification=True,
            )
            assert res.domain == "kitchen"
            assert res.method == "llm"
            # Raw image pixels MUST NOT be sent to cloud vision when visibility='private'
            assert mock_router.extract_json.call_args.kwargs["images"] is None
    finally:
        get_settings.cache_clear()
