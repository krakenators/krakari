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
