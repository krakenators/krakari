"""Unit tests for Phase 4B: Kitchen Deals, Circular Extraction, Smart Matching & Meal Planner."""

from __future__ import annotations

import json
from datetime import date, timedelta
from unittest.mock import MagicMock, patch
from uuid import uuid4

from app.registries import tool_registry
from app.services.kitchen_deals import (
    _serialize_deal,
    generate_deal_meal_plan,
    ingest_circular_deals,
    match_deals_against_household,
)


def test_serialize_deal_computes_days_left_and_expiry():
    today = date(2026, 12, 16)
    active = _serialize_deal(
        {
            "id": uuid4(),
            "store": "Costco",
            "item_name": "Kerrygold Butter",
            "valid_until": date(2026, 12, 20),
        },
        today=today,
    )
    assert active["days_left"] == 4
    assert active["is_expired"] is False

    expired = _serialize_deal(
        {
            "id": uuid4(),
            "store": "Kroger",
            "item_name": "Strawberries",
            "valid_until": date(2026, 12, 14),
        },
        today=today,
    )
    assert expired["days_left"] == -2
    assert expired["is_expired"] is True


def test_match_deals_against_shopping_lists_and_low_pantry():
    deals = [
        {"id": "d1", "store": "Costco", "item_name": "Kerrygold Pure Irish Butter", "sale_price": "$3.50 off", "is_expired": False},
        {"id": "d2", "store": "Kroger", "item_name": "Fresh Raspberries 6oz", "sale_price": "2 for $5", "is_expired": False},
        {"id": "d3", "store": "Costco", "item_name": "Motor Oil 5W-30", "sale_price": "$10 off", "is_expired": False},
        {"id": "d4", "store": "Kroger", "item_name": "Expired Butter", "sale_price": "$2", "is_expired": True},
    ]
    fake_lists = [{"id": "l1", "name": "Groceries"}]
    fake_list_items = [{"name": "Raspberries"}]
    fake_pantry = [
        {"name": "Kerrygold Butter", "status": "low"},
        {"name": "Bread Flour", "status": "in_stock"},
    ]

    with (
        patch("app.services.kitchen_deals.list_all_lists", return_value=fake_lists),
        patch("app.services.kitchen_deals.list_items_for_list", return_value=fake_list_items),
        patch("app.services.kitchen_deals.list_pantry_items", return_value=fake_pantry),
    ):
        matched = match_deals_against_household(deals, current_user="Alex", user_circles=["household"])

    matched_ids = [m["id"] for m in matched]
    assert "d1" in matched_ids
    assert "d2" in matched_ids
    assert "d3" not in matched_ids
    assert "d4" not in matched_ids
    by_id = {m["id"]: m for m in matched}
    assert any("pantry" in r.lower() for r in by_id["d1"]["matched_reasons"])
    assert any("groceries" in r.lower() for r in by_id["d2"]["matched_reasons"])


def test_ingest_circular_deals_extracts_saves_and_notifies():
    mock_router = MagicMock()
    mock_router.extract_json.return_value = {
        "store": "Costco",
        "valid_from": "2026-12-16",
        "valid_until": "2026-12-23",
        "deals": [
            {
                "item_name": "Boneless Chicken Thighs",
                "category": "meat",
                "sale_price": "$2.49/lb",
                "unit": "per lb",
            },
            {
                "item_name": "Kerrygold Butter",
                "category": "dairy",
                "sale_price": "$3.50 off",
            },
        ],
    }

    def fake_create_deal(**kwargs):
        return {
            "id": str(uuid4()),
            "store": kwargs["store"],
            "item_name": kwargs["item_name"],
            "sale_price": kwargs.get("sale_price"),
            "valid_until": str(kwargs.get("valid_until") or (date.today() + timedelta(days=7))),
            "is_expired": False,
        }

    with (
        patch("app.services.kitchen_deals.get_llm_router", return_value=mock_router),
        patch("app.services.kitchen_deals.create_deal", side_effect=fake_create_deal),
        patch(
            "app.services.kitchen_deals.match_deals_against_household",
            return_value=[
                {
                    "id": "d1",
                    "store": "Costco",
                    "item_name": "Kerrygold Butter",
                    "sale_price": "$3.50 off",
                    "matched_reasons": ["Running low in pantry (Kerrygold Butter)"],
                }
            ],
        ),
        patch("app.services.notifications.dispatch_to_user", return_value={"ntfy": "sent"}) as mock_dispatch,
    ):
        res = ingest_circular_deals(
            raw_text="Costco Weekly Savings: Chicken Thighs $2.49/lb, Kerrygold Butter $3.50 off",
            current_user="Sam",
            user_circles=["household"],
            notify_matches=True,
        )

    assert res["store"] == "Costco"
    assert res["imported_count"] == 2
    assert len(res["matches"]) == 1
    assert res["notified"] is True
    assert mock_dispatch.called
    assert mock_dispatch.call_args.kwargs["click_url"].endswith("/kitchen?tab=deals")


def test_generate_deal_meal_plan_with_gemini_web_grounding():
    assert tool_registry.get("search_kitchen_deals") is not None

    mock_router = MagicMock()
    mock_router.web_search.return_value = {
        "used": True,
        "provider": "gemini",
        "candidates": [
            {
                "title": "Budget Bytes - Lemon Garlic Chicken & Spinach",
                "url": "https://www.budgetbytes.com/lemon-garlic-chicken-spinach/",
            }
        ],
        "summary": "1. Lemon Garlic Chicken & Spinach Skillet from Budget Bytes",
    }
    mock_router.extract_json.return_value = {
        "summary": "Uses Costco chicken thighs and expiring spinach.",
        "meals": [
            {
                "title": "Garlic Lemon Chicken & Spinach Skillet",
                "description": "Fast 25-minute weeknight skillet.",
                "prep_time": "25 min",
                "uses_deals": ["Chicken Thighs ($2.49/lb at Costco)"],
                "uses_pantry": ["Baby Spinach (expires in 2d)"],
                "recipe_url": "https://www.budgetbytes.com/lemon-garlic-chicken-spinach/",
                "recipe_source": "Budget Bytes",
                "missing_ingredients": [
                    {"name": "Chicken Thighs", "quantity": "2 lbs", "notes": "$2.49/lb at Costco"}
                ],
            }
        ],
    }

    with (
        patch("app.services.kitchen_deals.get_llm_router", return_value=mock_router),
        patch(
            "app.services.kitchen_deals.list_deals",
            return_value=[{"id": "d1", "store": "Costco", "item_name": "Chicken Thighs", "sale_price": "$2.49/lb"}],
        ),
        patch(
            "app.services.kitchen_deals.list_pantry_items",
            return_value=[{"name": "Baby Spinach", "location": "fridge", "status": "in_stock", "days_until_expiry": 2}],
        ),
        patch("app.services.kitchen_deals.list_recipes", return_value=[]),
    ):
        plan = generate_deal_meal_plan(
            num_meals=3,
            include_web_recipes=True,
            current_user="Sam",
            user_circles=["household"],
        )

    assert mock_router.web_search.called
    assert plan["web_search_used"] is True
    assert plan["active_deal_count"] == 1
    assert len(plan["meals"]) == 1
    assert plan["meals"][0]["recipe_url"] == "https://www.budgetbytes.com/lemon-garlic-chicken-spinach/"


def test_chat_composer_circular_routing_detection():
    from app.services.chat import _is_circular_capture

    assert _is_circular_capture(
        domain="kitchen_deals", category=None, title=None, caption=None, text=None, filenames=["ad.pdf"]
    ) is True
    assert _is_circular_capture(
        domain="household", category=None, title=None, caption="This week's Costco circular", text=None, filenames=["img1.jpg"]
    ) is True
    assert _is_circular_capture(
        domain="household", category=None, title=None, caption=None, text=None, filenames=["kroger-weekly-ad.pdf"]
    ) is True
    assert _is_circular_capture(
        domain="household", category="pet", title="Buddy Vet Visit", caption=None, text=None, filenames=["vet_bill.pdf"]
    ) is False


def test_prepare_circular_inputs_multimodal_images_and_pdf():
    from app.services.kitchen_deals import _prepare_circular_inputs

    mock_extractor = MagicMock()
    mock_extractor.extract_pdf.return_value = ("Kroger: Chicken Thighs $2.49/lb", False, 1)

    with patch("app.services.kitchen_deals.get_pdf_extractor", return_value=mock_extractor):
        text_out, images = _prepare_circular_inputs(
            [
                ("flyer.jpg", b"\xff\xd8\xff\xe0", "image/jpeg"),
                ("weekly.pdf", b"%PDF-1.4", "application/pdf"),
            ]
        )

    assert "Chicken Thighs" in text_out
    assert len(images) == 1
    assert images[0][0] == "image/jpeg"
    assert mock_extractor.extract_pdf.called


def test_non_streaming_chat_collects_registered_kitchen_deal_tools():
    from app.services.chat import _collect_chat_tools_and_prompt

    fake_mcp = MagicMock()
    fake_mcp.get_tools_for_user.return_value = ([], {}, "")
    with (
        patch("app.services.chat.get_mcp_manager", return_value=fake_mcp),
        patch("app.services.chat.get_all_connector_tools_for_user", return_value=([], {}, "")),
        patch("app.services.chat.get_household_ai_instructions_prompt", return_value=""),
    ):
        tools, _, labels, prompt = _collect_chat_tools_and_prompt("Sam", ["household"], allow_capture=True)

    tool_names = {t["function"]["name"] for t in tools}
    assert "search_kitchen_deals" in tool_names
    assert "plan_meals_from_deals" in tool_names
    assert "plan_meals_from_deals" in labels
    assert "plan_meals_from_deals" in prompt


def test_llm_client_routes_vision_and_extraction_models():
    from types import SimpleNamespace
    from app.llm import LLMClient

    db_cfg = {
        "provider": "openai",
        "base_url": "https://api.openai.com/v1",
        "api_key": "sk-test-slot-routing",
        "model": "gpt-4o",
        "chat_model": "gpt-4o",
        "extraction_model": "gpt-4o-mini",
        "vision_model": "gpt-4.1-mini",
    }
    captured_models: dict[str, str] = {}

    def _fake_create(op: str, **kwargs):
        captured_models[op] = kwargs["model"]
        content = "{}" if op in ("extract_metadata", "recipe_extract") else "OCR text"
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])

    with patch("app.llm_router._load_db_ai_config", return_value=db_cfg):
        client = LLMClient()

    with patch.object(client, "_create_completion", side_effect=_fake_create):
        client.extract_text_from_media(b"img", "image/jpeg", filename="receipt.jpg")
        client.extract_metadata("Vet visit today", people_roster=[])
        client.extract_recipe_structured("1 cup flour, mix and bake")

    assert captured_models["vision_ocr"] == "gpt-4.1-mini"
    assert captured_models["extract_metadata"] == "gpt-4o-mini"
    assert captured_models["recipe_extract"] == "gpt-4o-mini"
