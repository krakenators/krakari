"""Kitchen Workspace facade re-exporting Lists, Pantry, and Recipes domain services.

Implementation lives in:
- `app.services.kitchen_lists`: Running lists, list items, and store-aware aisle classifier.
- `app.services.kitchen_pantry`: Pantry, fridge, freezer, and backstock inventory + expiries.
- `app.services.kitchen_recipes`: Isolated Recipe Vault, SSRF-safe importer, JSON-LD & adaptations.
"""

from app.services.kitchen_lists import (
    _SECTION_RULES,
    _slugify,
    add_list_items,
    clear_checked_items,
    create_list,
    delete_list,
    delete_list_item,
    find_or_create_list_by_name,
    get_list_by_id,
    guess_aisle_section,
    list_all_lists,
    list_items_for_list,
    update_list,
    update_list_item,
)
from app.services.kitchen_pantry import (
    delete_pantry_item,
    list_pantry_items,
    update_pantry_item,
    upsert_pantry_item,
)
from app.services.kitchen_recipes import (
    MAX_RECIPE_HTML_BYTES,
    _enqueue_recipe_job,
    _execute_recipe_note_import,
    _execute_recipe_url_import,
    _extract_instructions_from_document,
    _fetch_public_html_safely,
    _find_jsonld_recipe,
    _flatten_instructions,
    _format_iso_duration,
    _friendly_url_title,
    _is_global_public_ip,
    _render_recipe_markdown,
    _validate_public_http_url,
    adapt_recipe,
    apply_recipe_note_or_tweak,
    extract_ingredients_from_document,
    import_recipe_from_url,
    list_recipes,
    parse_recipe_from_html,
    process_queued_recipe,
    save_recipe_note,
)

__all__ = [
    "MAX_RECIPE_HTML_BYTES",
    "adapt_recipe",
    "add_list_items",
    "apply_recipe_note_or_tweak",
    "clear_checked_items",
    "create_list",
    "delete_list",
    "delete_list_item",
    "delete_pantry_item",
    "extract_ingredients_from_document",
    "find_or_create_list_by_name",
    "get_list_by_id",
    "guess_aisle_section",
    "import_recipe_from_url",
    "list_all_lists",
    "list_items_for_list",
    "list_pantry_items",
    "list_recipes",
    "parse_recipe_from_html",
    "process_queued_recipe",
    "save_recipe_note",
    "update_list",
    "update_list_item",
    "update_pantry_item",
    "upsert_pantry_item",
]
