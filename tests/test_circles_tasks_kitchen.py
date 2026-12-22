from datetime import datetime, timezone

import pytest

from app.auth import get_user_context
from app.services.household import (
    normalize_circle,
    parse_remote_groups,
    shared_circles_for_sql,
)
from app.services.kitchen import (
    _friendly_url_title,
    _render_recipe_markdown,
    _validate_public_http_url,
    apply_recipe_note_or_tweak,
    extract_ingredients_from_document,
    guess_aisle_section,
    import_recipe_from_url,
    parse_recipe_from_html,
)
from app.services.tasks import _next_recurrence_due


def test_shared_circles_never_include_private():
    res = shared_circles_for_sql(["parents", "private", "admins", "bad scope!"])
    assert "household" in res
    assert "parents" in res
    assert "admins" in res
    assert "private" not in res


def test_normalize_circle_and_parse_groups():
    assert normalize_circle("Parents") == "parents"
    assert normalize_circle("private") == "private"
    assert normalize_circle("bad space") == "household"
    assert parse_remote_groups("admins, parents, household") == ["admins", "parents", "household"]


def test_user_context_merges_remote_groups(monkeypatch):
    monkeypatch.setenv("AUTH_REQUIRE_PROXY_HEADER", "true")
    from app.config import get_settings

    get_settings.cache_clear()
    try:
        ctx = get_user_context(
            remote_user="sam",
            remote_groups="parents,household",
            x_family_user="Alex",
        )
        assert ctx.username == "Sam"
        assert "parents" in ctx.circles
        assert "household" in ctx.circles
        assert "private" not in ctx.circles
        assert ctx.auth_mode == "proxy"
    finally:
        get_settings.cache_clear()


def test_task_recurrence_calculation():
    base = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
    assert _next_recurrence_due(base, "weekly") == datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
    assert _next_recurrence_due(base, "every_90_days") == datetime(2027, 3, 12, 12, 0, tzinfo=timezone.utc)
    assert _next_recurrence_due(base, "every 3 months") == datetime(2027, 3, 12, 12, 0, tzinfo=timezone.utc)


def test_aisle_classifier():
    assert guess_aisle_section("Organic Raspberries") == "Produce"
    assert guess_aisle_section("Oat milk") == "Dairy & Eggs"
    assert guess_aisle_section("King Arthur Bread Flour") == "Pantry & Baking"
    assert guess_aisle_section("Paper towels") == "Household"
    assert guess_aisle_section("Mystery widget", "Custom Aisle") == "Custom Aisle"
    # Word-boundary & store-aware sections (regression: "civic" must NOT match "roll" in Bakery!)
    assert guess_aisle_section("tires for the 2019 Civic") == "Auto & Tires"
    assert guess_aisle_section("0W-20 motor oil") == "Auto & Tires"
    assert guess_aisle_section("16x25x1 furnace filter") == "Hardware & Home"
    assert guess_aisle_section("painter's tape") == "Hardware & Home"
    assert guess_aisle_section("shampoo") == "Pharmacy & Personal Care"
    assert guess_aisle_section("dog food") == "Pet Supplies"
    assert guess_aisle_section("dinner rolls") == "Bakery"
    assert guess_aisle_section("2019 Civic floor mats") == "Auto & Tires"


def test_jsonld_recipe_parser():
    sample_html = """
    <html><head>
    <script type="application/ld+json">
    {
      "@context": "https://schema.org",
      "@graph": [
        {
          "@type": "Recipe",
          "name": "Weeknight Thai Basil Chicken",
          "description": "Fast 20-minute stir fry.",
          "prepTime": "PT10M",
          "cookTime": "PT15M",
          "recipeYield": ["4 servings"],
          "recipeIngredient": ["1 lb ground chicken", "2 cups Thai basil", "3 cloves garlic"],
          "recipeInstructions": [
            {"@type": "HowToStep", "text": "Brown garlic and chicken in wok."},
            {"@type": "HowToStep", "text": "Toss with sauce and basil."}
          ],
          "keywords": "weeknight, thai, spicy"
        }
      ]
    }
    </script></head><body>Lots of blog story fluff...</body></html>
    """
    parsed = parse_recipe_from_html(sample_html)
    assert parsed is not None
    assert parsed["title"] == "Weeknight Thai Basil Chicken"
    assert parsed["prep_time"] == "10m"
    assert parsed["cook_time"] == "15m"
    assert parsed["servings"] == "4 servings"
    assert len(parsed["ingredients"]) == 3
    assert len(parsed["instructions"]) == 2
    assert "thai" in parsed["tags"]


def test_extract_ingredients_from_markdown_fallback():
    doc = {
        "metadata": {},
        "raw_text": "# Chili\n\n## Ingredients\n- 1 lb beef\n- 2 cans kidney beans\n\n## Instructions\n1. Simmer.",
    }
    assert extract_ingredients_from_document(doc) == ["1 lb beef", "2 cans kidney beans"]


def test_ssrf_url_validation_blocks_local_hosts():
    with pytest.raises(ValueError):
        _validate_public_http_url("http://127.0.0.1:8000/secret")
    with pytest.raises(ValueError):
        _validate_public_http_url("http://brain.example.com/api/config")
    with pytest.raises(ValueError):
        _validate_public_http_url("file:///etc/passwd")


def test_recipe_adaptation_mutates_ingredients_and_preserves_originals():
    class FakeLLM:
        enabled = True

        def apply_recipe_modification(self, recipe, note):
            if "whole wheat" in note.lower():
                return {
                    "mutated": True,
                    "ingredients": ["150g whole wheat flour", "350g all-purpose flour", "350g water", "10g salt"],
                    "instructions": ["Mix whole wheat and all-purpose flour with water and salt."],
                    "change_summary": "Used 150g whole wheat + 350g all-purpose flour (Original: 500g bread flour)",
                }
            return {
                "mutated": False,
                "ingredients": recipe["ingredients"],
                "instructions": recipe["instructions"],
                "change_summary": "Great with salted butter!",
            }

    base_recipe = {
        "title": "Country Sourdough",
        "ingredients": ["500g bread flour", "350g water", "10g salt"],
        "instructions": ["Mix bread flour with water and salt."],
    }

    # 1. Ingredient tweak mutates active ingredients & preserves originals
    updated, ad1 = apply_recipe_note_or_tweak(
        base_recipe,
        "We use 150g whole wheat and 350g all purpose flour",
        llm=FakeLLM(),
        added_by="Alex",
    )
    assert ad1["mutated"] is True
    assert "150g whole wheat flour" in updated["ingredients"]
    assert "350g all-purpose flour" in updated["ingredients"]
    assert "500g bread flour" not in updated["ingredients"]
    assert updated["original_ingredients"] == ["500g bread flour", "350g water", "10g salt"]
    assert "Original: 500g bread flour" in ad1["summary"]

    md = _render_recipe_markdown(updated, adaptations=[ad1])
    assert "## Family Adaptations & Notes" in md
    assert "150g whole wheat flour" in md
    assert "Original: 500g bread flour" in md

    # 2. Pure commentary leaves ingredients untouched
    unchanged, ad2 = apply_recipe_note_or_tweak(
        updated,
        "Great with salted butter!",
        llm=FakeLLM(),
        added_by="Sam",
    )
    assert ad2["mutated"] is False
    assert unchanged["ingredients"] == updated["ingredients"]


def test_async_recipe_url_enqueue_and_worker_dispatch(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import patch
    from uuid import uuid4

    from app import worker
    from app.config import get_settings
    from app.schemas import IngestResponse

    assert _friendly_url_title("https://www.seriouseats.com/best-sourdough-bread-5189234") == "Best Sourdough Bread"
    assert _friendly_url_title("https://cooking.nytimes.com/recipes/1019152-classic-lasagna.html") == "1019152 Classic Lasagna"

    monkeypatch.setenv("USE_ASYNC_WORKER_QUEUE", "true")
    get_settings.cache_clear()
    fake_id = uuid4()
    try:
        queued_resp = IngestResponse(
            document_id=fake_id,
            deduplicated=False,
            status="queued",
            progress_stage="queued",
            progress_detail={"message": "Queued for recipe import…", "percent": 5},
            title="Best Sourdough Bread",
            domain="kitchen",
        )
        with (
            patch("app.services.kitchen_recipes._validate_public_http_url", side_effect=lambda u: u),
            patch("app.services.kitchen_recipes._lookup_existing_by_external", return_value=None),
            patch("app.services.kitchen_recipes._enqueue_recipe_job", return_value=queued_resp) as mock_enq,
        ):
            res = import_recipe_from_url(
                url="https://www.seriouseats.com/best-sourdough-bread-5189234",
                current_user="Alex",
                notes="We use 150g whole wheat and 350g AP flour",
            )
            assert res.status == "queued"
            assert res.domain == "kitchen"
            mock_enq.assert_called_once()
            assert mock_enq.call_args.kwargs["job_type"] == "import_recipe_url"
            assert mock_enq.call_args.kwargs["import_payload"]["notes"] == "We use 150g whole wheat and 350g AP flour"

        # Worker dispatches import_recipe_url to process_queued_recipe (not process_queued_document)
        fake_job = {
            "id": uuid4(),
            "document_id": fake_id,
            "job_type": "import_recipe_url",
            "attempts": 1,
            "max_attempts": 3,
            "priority": 1,
        }
        done_res = SimpleNamespace(title="Best Sourdough Bread", chunks_created=3, events_created=0)
        with (
            patch("app.worker.claim_next_job", return_value=fake_job),
            patch("app.worker.process_queued_recipe", return_value=done_res) as mock_rec,
            patch("app.worker.process_queued_document") as mock_doc,
            patch("app.worker.complete_job") as mock_done,
        ):
            assert worker.run_once("test-worker") is True
            mock_rec.assert_called_once_with(fake_id)
            mock_doc.assert_not_called()
            mock_done.assert_called_once_with(fake_job["id"])
    finally:
        get_settings.cache_clear()
