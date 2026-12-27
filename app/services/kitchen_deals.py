"""Isolated Kitchen Deals, Circular Extraction, Smart Matching & Meal Planner (Phase 4B).

Stores grocery store circulars and weekly deals in the dedicated `kitchen_deals` table
(completely separate from household `documents` and `events`) with automatic expiration
(`valid_until`) so weekly promotions never clutter main household RAG or Timeline.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import tempfile
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

from app.config import get_settings
from app.db import get_conn
from app.llm_router import get_llm_router
from app.pdf_extractors import get_pdf_extractor
from app.registries import (
    CaptureContext,
    CaptureDomainSpec,
    CaptureOutcome,
    ToolSpec,
    capture_domain_registry,
    tool_registry,
)
from app.services.household import normalize_circle, shared_circles_for_sql
from app.services.kitchen_lists import list_all_lists, list_items_for_list
from app.services.kitchen_pantry import list_pantry_items
from app.services.kitchen_recipes import list_recipes

logger = logging.getLogger(__name__)

VALID_DEAL_CATEGORIES = (
    "produce",
    "meat",
    "dairy",
    "bakery",
    "pantry",
    "frozen",
    "beverages",
    "household",
    "general",
)

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic", ".heif"}

_MATCH_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "off",
        "pack",
        "size",
        "fresh",
        "organic",
        "natural",
        "select",
        "assorted",
        "varieties",
        "variety",
        "brand",
        "count",
        "box",
        "bag",
        "bottle",
        "can",
        "jar",
        "carton",
        "container",
        "tub",
        "clamshell",
        "oz",
        "lb",
        "lbs",
        "ct",
        "pk",
    }
)

# Harmless prep/marketing qualifiers stripped when computing core ingredient tokens
_SOFT_QUALIFIERS = frozenset(
    {
        "boneless",
        "skinless",
        "bone",
        "unsalted",
        "salted",
        "low",
        "reduced",
        "sodium",
        "fat",
        "free",
        "lean",
        "extra",
        "virgin",
        "raw",
        "sliced",
        "diced",
        "chopped",
        "minced",
        "shredded",
        "crushed",
        "grated",
        "whole",
        "large",
        "medium",
        "small",
        "baby",
        "jumbo",
        "mini",
        "choice",
        "prime",
        "grade",
        "grass",
        "fed",
        "pasture",
        "raised",
        "cage",
        "wild",
        "caught",
        "local",
        "artisan",
        "baked",
        "style",
        "classic",
        "original",
        "traditional",
        "homestyle",
        "pure",
        "real",
    }
)

# Product-form nouns that define a distinct grocery item/aisle (must match symmetrically:
# e.g. "beef broth" NEVER matches "ground beef"; "apples" NEVER matches "apple pie").
_DERIVATIVE_FORMS = frozenset(
    {
        "broth",
        "stock",
        "bouillon",
        "paste",
        "sauce",
        "salsa",
        "puree",
        "soup",
        "oil",
        "vinegar",
        "powder",
        "seasoning",
        "spice",
        "rub",
        "mix",
        "extract",
        "syrup",
        "juice",
        "cider",
        "pie",
        "cake",
        "bread",
        "bun",
        "roll",
        "chip",
        "cracker",
        "cookie",
        "cereal",
        "pasta",
        "noodle",
        "flour",
        "meal",
        "starch",
        "butter",
        "cheese",
        "cream",
        "yogurt",
        "milk",
        "ice",
        "sorbet",
        "jam",
        "jelly",
        "preserve",
        "dressing",
        "marinade",
        "gravy",
        "dip",
        "spread",
        "sausage",
        "bacon",
        "jerky",
        "ham",
        "salami",
        "pepperoni",
        "nugget",
        "patty",
        "burger",
        "meatball",
        "ketchup",
        "mustard",
        "mayo",
        "mayonnaise",
        "relish",
        "pickle",
    }
)

# Meat/protein cuts: if the item specifies a cut, the deal must match that cut;
# if both sides specify cuts, they must overlap (generic "chicken" can still match "chicken thighs").
_MEAT_CUTS = frozenset(
    {
        "ground",
        "breast",
        "thigh",
        "wing",
        "drumstick",
        "tender",
        "tenderloin",
        "roast",
        "steak",
        "chop",
        "rib",
        "loin",
        "brisket",
        "flank",
        "sirloin",
        "ribeye",
        "chuck",
        "shank",
        "fillet",
        "cutlet",
    }
)

# Protein/plant bases that change the item when present on only one side
# (e.g. "peanut butter" vs "butter", "almond milk" vs "whole milk", "ground turkey" vs "ground beef").
_SUBSTITUTE_BASES = frozenset(
    {
        "almond",
        "oat",
        "soy",
        "coconut",
        "cashew",
        "peanut",
        "walnut",
        "pecan",
        "hazelnut",
        "sunflower",
        "sesame",
        "rice",
        "hemp",
        "flax",
        "vegan",
        "plant",
        "veggie",
        "vegetarian",
        "tofu",
        "cauliflower",
        "turkey",
        "chicken",
        "beef",
        "pork",
        "lamb",
        "fish",
        "salmon",
        "shrimp",
        "tuna",
    }
)

_TOKEN_ALIASES = {
    "loaf": "bread",
    "loaves": "bread",
    "filet": "fillet",
    "filets": "fillet",
}

DEAL_EXTRACTION_PROMPT = """You extract structured grocery & household deals from store circulars, Costco coupon books, promo flyers, or deal emails.

Return ONLY valid JSON with this exact shape:
{
  "store": "Store name (e.g. Costco, Trader Joe's, Kroger, Aldi, Target)",
  "valid_from": "YYYY-MM-DD or null",
  "valid_until": "YYYY-MM-DD or null",
  "deals": [
    {
      "item_name": "Clean product name (e.g. 'Kerrygold Pure Irish Butter', 'Boneless Skinless Chicken Thighs')",
      "category": "produce | meat | dairy | bakery | pantry | frozen | beverages | household | general",
      "sale_price": "Sale price or discount (e.g. '$3.99/lb', '$3.50 off', '2 for $5', 'BOGO')",
      "regular_price": "Original price if shown, else null",
      "unit": "Size/unit if shown (e.g. '2 lb', 'per lb', '12 ct'), else null",
      "notes": "Brief deal qualifiers if any (e.g. 'Limit 2', 'Digital coupon', 'Member price'), else null"
    }
  ]
}

Rules:
- Extract up to 40 distinct, concrete deals (prioritize food, produce, meat, dairy, pantry staples, and useful household essentials).
- Deduplicate repeated items; keep item names concise and searchable.
- Resolve relative dates using the provided reference date.
- If no valid_until date appears in the flyer, return null (the backend will default to 7 days).
"""

MEAL_PLAN_PROMPT = """You are a practical family meal planner helping a household save money and reduce food waste.

Given:
1. Active grocery store deals this week
2. Expiring fridge/pantry items that should be used soon (plus items on hand)
3. The family's saved recipes (optional)
4. Live web recipe candidates with verified HTTPS URLs (when available)
5. Items already on the family's active shopping lists (do not duplicate these in `missing_ingredients`)
6. Any user preferences

Return ONLY valid JSON with this exact shape:
{
  "summary": "1-2 sentence encouraging overview of how this plan uses this week's deals and expiring fridge items.",
  "meals": [
    {
      "title": "Dinner title (e.g. 'Sheet-Pan Lemon Herb Chicken & Broccoli')",
      "description": "Short 1-2 sentence description of the meal and why it's a great fit this week.",
      "prep_time": "e.g. '30 min'",
      "uses_deals": ["Chicken Thighs ($2.49/lb at Costco)", "Broccoli ($1.49/lb)"],
      "uses_pantry": ["Spinach (expires in 2d)"],
      "saved_recipe_id": "UUID string if directly based on one of the saved recipes, else null",
      "saved_recipe_title": "Title of matched saved recipe if any, else null",
      "recipe_url": "Verified HTTPS URL from web_recipe_candidates if inspired by a web recipe (ONLY use URLs present in web_recipe_candidates, never invent URLs), else null",
      "recipe_source": "Site/source name for recipe_url (e.g. 'Budget Bytes', 'Serious Eats'), else null",
      "missing_ingredients": [
        {
          "name": "Boneless Chicken Thighs",
          "quantity": "2 lbs",
          "section": "Meat & Seafood",
          "deal_id": "UUID from active_deals if this ingredient is on sale, else null",
          "notes": "Brief prep/context note if helpful (leave deal price to deal_id link!)"
        }
      ]
    }
  ]
}

Rules:
- Prioritize deals and expiring fridge/pantry items first; weave in saved family recipes whenever they fit naturally.
- Whenever `web_recipe_candidates` are provided, actively ground non-saved meals in those real web recipes and include their exact verified `recipe_url` and `recipe_source` by default (never invent URLs).
- Only include items in `missing_ingredients` that the family still needs to buy — omit items already in `pantry_in_stock` or `already_on_shopping_list`.
- Only set `deal_id` when the active deal is for the EXACT same grocery item (never link a derivative like `beef broth` to `ground beef`, `garlic powder` to `garlic`, or `peanut butter` to `butter`).
- Keep meals realistic for busy weeknights unless the user asks otherwise.
"""


def _serialize_deal(row: dict[str, Any], today: date | None = None) -> dict[str, Any]:
    ref = today or date.today()
    out = dict(row)
    out["id"] = str(out["id"])
    vu = out.get("valid_until")
    vf = out.get("valid_from")
    if isinstance(vf, date):
        out["valid_from"] = vf.isoformat()
    if isinstance(vu, date):
        out["valid_until"] = vu.isoformat()
        days_left = (vu - ref).days
        out["days_left"] = days_left
        out["is_expired"] = days_left < 0
    else:
        out["days_left"] = None
        out["is_expired"] = False
    for ts in ("created_at", "updated_at"):
        val = out.get(ts)
        if hasattr(val, "isoformat"):
            out[ts] = val.isoformat()
    return out


def _parse_iso_date(raw: Any) -> date | None:
    if isinstance(raw, date):
        return raw
    if not raw or not isinstance(raw, str):
        return None
    cleaned = raw.strip()[:10]
    try:
        return date.fromisoformat(cleaned)
    except ValueError:
        return None


def _canonical_word(word: str) -> str:
    w = _TOKEN_ALIASES.get(word, word)
    if w.endswith("ies") and len(w) > 4:
        w = w[:-3] + "y"
    elif w.endswith(("oes", "ches", "shes", "xes", "zes", "sses")) and len(w) > 4:
        w = w[:-2]
    elif w.endswith("s") and len(w) > 3 and not w.endswith(("ss", "us", "is")):
        w = w[:-1]
    return _TOKEN_ALIASES.get(w, w)


def _tokenize_for_match(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    out: set[str] = set()
    for raw in words:
        if len(raw) < 3 or raw.isdigit() or raw in _MATCH_STOPWORDS:
            continue
        # Drop pure numeric weight/count tokens like "16oz", "2lb", "12ct"
        if re.fullmatch(r"\d+[a-z]{1,3}", raw):
            continue
        stem = _canonical_word(raw)
        if len(stem) >= 3 and stem not in _MATCH_STOPWORDS:
            out.add(stem)
    return out


def _core_tokens(tokens: set[str]) -> set[str]:
    core = tokens - _SOFT_QUALIFIERS
    return core if core else tokens


def _score_deal_match(item_name: str, deal_name: str) -> float:
    """Return a high-precision match score (> 0) when `deal_name` genuinely matches `item_name`, else 0.0."""
    item_toks = _tokenize_for_match(item_name)
    deal_toks = _tokenize_for_match(deal_name)
    if not item_toks or not deal_toks:
        return 0.0

    # 1. Derivative product-form parity: "beef broth" != "ground beef", "apples" != "apple pie"
    if (item_toks & _DERIVATIVE_FORMS) != (deal_toks & _DERIVATIVE_FORMS):
        return 0.0

    # 2. Substitute / protein-base parity: "almond milk" != "whole milk", "peanut butter" != "butter",
    #    "ground turkey" != "ground beef"
    if (item_toks & _SUBSTITUTE_BASES) != (deal_toks & _SUBSTITUTE_BASES):
        return 0.0

    # 3. Meat-cut compatibility: requested cut must appear in deal; conflicting cuts reject
    item_cuts = item_toks & _MEAT_CUTS
    deal_cuts = deal_toks & _MEAT_CUTS
    if item_cuts and not (item_cuts <= deal_cuts):
        return 0.0
    if item_cuts and deal_cuts and not (item_cuts & deal_cuts):
        return 0.0

    # 4. Core token coverage (after removing harmless prep/marketing qualifiers)
    item_core = _core_tokens(item_toks)
    deal_core = _core_tokens(deal_toks)
    overlap = item_core & deal_core
    if not overlap:
        return 0.0

    n_item = len(item_core)
    if n_item == 1:
        matched = overlap == item_core
    elif n_item == 2:
        matched = len(overlap) == 2
    else:
        matched = len(overlap) >= 2 and (len(overlap) / n_item) >= 0.67

    if not matched:
        return 0.0
    return (len(overlap) / max(1, n_item)) + 0.1 * len(overlap)


def find_matching_deals_for_item_name(
    item_name: str,
    deals: list[dict[str, Any]],
    *,
    max_matches: int = 2,
) -> list[dict[str, Any]]:
    """Return active deals matching a shopping list item name (high-precision semantic token matching)."""
    scored: list[tuple[float, dict[str, Any]]] = []
    for deal in deals:
        if deal.get("is_expired"):
            continue
        score = _score_deal_match(item_name, str(deal.get("item_name") or ""))
        if score > 0.0:
            scored.append((score, deal))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [d for _, d in scored[:max_matches]]


def match_deals_against_household(
    deals: list[dict[str, Any]],
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Cross-check deals against unchecked shopping list items and low/out pantry items."""
    if not deals:
        return []

    targets: list[tuple[str, str, bool]] = []  # (raw_name, reason, is_shopping_list)

    try:
        lists = list_all_lists(current_user=current_user, user_circles=user_circles, include_archived=False)
        for lst in lists:
            items = list_items_for_list(
                lst["id"],
                current_user=current_user,
                user_circles=user_circles,
                include_checked=False,
            ) or []
            list_name = str(lst.get("name") or "Shopping List")
            for it in items:
                name = str(it.get("name") or "").strip()
                if name:
                    targets.append((name, f"On your {list_name} list", True))
    except Exception as exc:
        logger.debug("Deal matching skipped lists: %s", exc)

    try:
        pantry = list_pantry_items(current_user=current_user, user_circles=user_circles, limit=150)
        for p in pantry:
            status = str(p.get("status") or "")
            if status in ("low", "out"):
                name = str(p.get("name") or "").strip()
                if name:
                    label = "Out of stock in pantry" if status == "out" else "Running low in pantry"
                    targets.append((name, label, False))
    except Exception as exc:
        logger.debug("Deal matching skipped pantry: %s", exc)

    if not targets:
        return []

    matched: list[dict[str, Any]] = []
    for deal in deals:
        if deal.get("is_expired"):
            continue
        deal_name = str(deal.get("item_name") or "")
        if not deal_name.strip():
            continue
        reasons: list[str] = []
        on_shopping_list = False
        for t_name, reason, is_list in targets:
            if _score_deal_match(t_name, deal_name) > 0.0:
                if is_list:
                    on_shopping_list = True
                tag = f"{reason} ({t_name})"
                if tag not in reasons:
                    reasons.append(tag)
        if reasons:
            matched.append({**deal, "matched_reasons": reasons[:3], "on_shopping_list": on_shopping_list})
    return matched


def list_deals(
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
    store: str | None = None,
    search: str | None = None,
    include_expired: bool = False,
    limit: int = 120,
) -> list[dict[str, Any]]:
    allowed = shared_circles_for_sql(user_circles)
    today = date.today()
    clauses = [
        "(visibility = ANY(%s::text[]) OR (%s::text IS NOT NULL AND lower(COALESCE(owner_user, '')) = lower(%s)))"
    ]
    params: list[Any] = [allowed, current_user, current_user]

    if not include_expired:
        clauses.append("(valid_until IS NULL OR valid_until >= %s)")
        params.append(today)
    if store and store.strip():
        clauses.append("lower(store) = lower(%s)")
        params.append(store.strip())
    if search and search.strip():
        like = f"%{search.strip()}%"
        clauses.append("(item_name ILIKE %s OR store ILIKE %s OR COALESCE(notes, '') ILIKE %s)")
        params.extend([like, like, like])

    params.append(max(1, min(limit, 300)))
    where_sql = " AND ".join(clauses)
    with get_conn() as conn:
        rows = conn.execute(
            f"""
            SELECT id, store, item_name, category, sale_price, regular_price, unit,
                   notes, valid_from, valid_until, source_label, visibility, owner_user,
                   created_at, updated_at
            FROM kitchen_deals
            WHERE {where_sql}
            ORDER BY valid_until ASC NULLS LAST, store ASC, item_name ASC
            LIMIT %s
            """,
            params,
        ).fetchall()
    return [_serialize_deal(dict(r), today=today) for r in rows]


def create_deal(
    *,
    store: str,
    item_name: str,
    sale_price: str | None = None,
    regular_price: str | None = None,
    unit: str | None = None,
    category: str = "general",
    notes: str | None = None,
    valid_from: date | str | None = None,
    valid_until: date | str | None = None,
    source_label: str | None = "Manual",
    visibility: str = "household",
    owner_user: str | None = None,
) -> dict[str, Any]:
    clean_store = (store or "").strip()
    clean_item = (item_name or "").strip()
    if not clean_store or not clean_item:
        raise ValueError("Both store and item_name are required.")
    cat = (category or "general").strip().lower()
    if cat not in VALID_DEAL_CATEGORIES:
        cat = "general"
    vf = _parse_iso_date(valid_from)
    vu = _parse_iso_date(valid_until) or (date.today() + timedelta(days=7))
    vis = normalize_circle(visibility, "household")

    sale_val = (sale_price or "").strip() or None
    reg_val = (regular_price or "").strip() or None
    unit_val = (unit or "").strip() or None
    notes_val = (notes or "").strip() or None
    src_val = (source_label or "Manual").strip() or "Manual"

    with get_conn() as conn:
        # Deduplicate re-uploads of the same store + item + expiry date
        existing = conn.execute(
            """
            SELECT id FROM kitchen_deals
            WHERE lower(store) = lower(%s)
              AND lower(item_name) = lower(%s)
              AND valid_until IS NOT DISTINCT FROM %s
              AND visibility = %s
            LIMIT 1
            """,
            (clean_store, clean_item, vu, vis),
        ).fetchone()
        if existing:
            row = conn.execute(
                """
                UPDATE kitchen_deals
                SET category = %s,
                    sale_price = COALESCE(%s, sale_price),
                    regular_price = COALESCE(%s, regular_price),
                    unit = COALESCE(%s, unit),
                    notes = COALESCE(%s, notes),
                    valid_from = COALESCE(%s, valid_from),
                    source_label = %s,
                    updated_at = now()
                WHERE id = %s::uuid
                RETURNING id, store, item_name, category, sale_price, regular_price, unit,
                          notes, valid_from, valid_until, source_label, visibility, owner_user,
                          created_at, updated_at
                """,
                (cat, sale_val, reg_val, unit_val, notes_val, vf, src_val, str(existing["id"])),
            ).fetchone()
        else:
            row = conn.execute(
                """
                INSERT INTO kitchen_deals (
                    store, item_name, category, sale_price, regular_price, unit,
                    notes, valid_from, valid_until, source_label, visibility, owner_user
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id, store, item_name, category, sale_price, regular_price, unit,
                          notes, valid_from, valid_until, source_label, visibility, owner_user,
                          created_at, updated_at
                """,
                (
                    clean_store,
                    clean_item,
                    cat,
                    sale_val,
                    reg_val,
                    unit_val,
                    notes_val,
                    vf,
                    vu,
                    src_val,
                    vis,
                    owner_user,
                ),
            ).fetchone()
        conn.commit()
    return _serialize_deal(dict(row))


def delete_deal(
    deal_id: UUID | str,
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
) -> bool:
    allowed = shared_circles_for_sql(user_circles)
    with get_conn() as conn:
        res = conn.execute(
            """
            DELETE FROM kitchen_deals
            WHERE id = %s::uuid
              AND (visibility = ANY(%s::text[]) OR (%s::text IS NOT NULL AND lower(COALESCE(owner_user, '')) = lower(%s)))
            """,
            (str(deal_id), allowed, current_user, current_user),
        )
        conn.commit()
    return (res.rowcount or 0) > 0


def clear_expired_deals(
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
) -> int:
    allowed = shared_circles_for_sql(user_circles)
    today = date.today()
    with get_conn() as conn:
        res = conn.execute(
            """
            DELETE FROM kitchen_deals
            WHERE valid_until IS NOT NULL
              AND valid_until < %s
              AND (visibility = ANY(%s::text[]) OR (%s::text IS NOT NULL AND lower(COALESCE(owner_user, '')) = lower(%s)))
            """,
            (today, allowed, current_user, current_user),
        )
        conn.commit()
    return int(res.rowcount or 0)


def _prepare_circular_inputs(
    files: list[tuple[str, bytes, str]],
    *,
    progress_cb: Any | None = None,
) -> tuple[str, list[tuple[str, str]]]:
    """Prepare circular uploads: extract PDF/text and return images as `(mime, b64)` for 1-pass router extraction."""
    extractor = get_pdf_extractor()
    text_parts: list[str] = []
    images: list[tuple[str, str]] = []

    for filename, raw_bytes, content_type in files[:6]:
        ext = Path(filename or "").suffix.lower()
        ct = (content_type or "").lower()
        if ext == ".pdf" or "pdf" in ct:
            tmp_path: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as tmp:
                    tmp.write(raw_bytes)
                    tmp_path = Path(tmp.name)
                extracted, _, _ = extractor.extract_pdf(
                    tmp_path,
                    filename or "circular.pdf",
                    progress_cb=progress_cb,
                    max_ocr_pages=8,
                    use_layout_markdown=False,
                )
                if extracted and extracted.strip():
                    text_parts.append(f"--- Circular PDF: {filename} ---\n{extracted.strip()}")
            finally:
                if tmp_path is not None:
                    tmp_path.unlink(missing_ok=True)
        elif ext in IMAGE_EXTENSIONS or ct.startswith("image/"):
            mime = ct if ct.startswith("image/") else "image/jpeg"
            images.append((mime, base64.b64encode(raw_bytes).decode("ascii")))
        else:
            decoded = raw_bytes.decode("utf-8", errors="replace").strip()
            if decoded:
                text_parts.append(f"--- Circular Text: {filename} ---\n{decoded}")

    return "\n\n".join(text_parts), images


def ingest_circular_deals(
    *,
    files: list[tuple[str, bytes, str]] | None = None,
    raw_text: str | None = None,
    store_override: str | None = None,
    valid_until_override: date | str | None = None,
    visibility: str = "household",
    current_user: str | None = None,
    user_circles: list[str] | None = None,
    notify_matches: bool = True,
    progress_cb: Any | None = None,
) -> dict[str, Any]:
    """Extract structured deals from uploaded circular files or pasted text into `kitchen_deals`."""
    router = get_llm_router()

    combined_parts: list[str] = []
    images: list[tuple[str, str]] = []
    if files:
        file_text, images = _prepare_circular_inputs(files, progress_cb=progress_cb)
        if file_text:
            combined_parts.append(file_text)
    if raw_text and raw_text.strip():
        combined_parts.append(raw_text.strip())

    combined = "\n\n".join(combined_parts).strip()
    if not combined and not images:
        raise ValueError("Provide a circular PDF/photo or paste circular deal text.")

    if progress_cb:
        progress_cb("extracting", {"message": "Extracting deals from circular…", "percent": 88})

    today = date.today()
    user_prompt = (
        f"Reference date: {today.isoformat()}\n"
        + (f"Store hint: {store_override.strip()}\n" if store_override and store_override.strip() else "")
        + (f"\nCircular text:\n{combined[:24000]}" if combined else "\nExtract all deals directly from the attached circular image(s).")
    )

    parsed = router.extract_json(
        task="extraction",
        system_prompt=DEAL_EXTRACTION_PROMPT,
        user_prompt=user_prompt,
        images=images or None,
        temperature=0.1,
    )

    detected_store = (store_override or "").strip() or str(parsed.get("store") or "Grocery Store").strip()
    valid_from = _parse_iso_date(parsed.get("valid_from"))
    valid_until = (
        _parse_iso_date(valid_until_override)
        or _parse_iso_date(parsed.get("valid_until"))
        or (today + timedelta(days=7))
    )
    source_label = (files[0][0] if files else "Pasted circular") or "Circular"

    saved_deals: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for item in parsed.get("deals") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("item_name") or "").strip()
        if not name or name.lower() in seen_names:
            continue
        seen_names.add(name.lower())
        saved = create_deal(
            store=detected_store,
            item_name=name,
            sale_price=item.get("sale_price"),
            regular_price=item.get("regular_price"),
            unit=item.get("unit"),
            category=str(item.get("category") or "general"),
            notes=item.get("notes"),
            valid_from=valid_from,
            valid_until=valid_until,
            source_label=source_label,
            visibility=visibility,
            owner_user=current_user,
        )
        saved_deals.append(saved)

    matches = match_deals_against_household(
        saved_deals,
        current_user=current_user,
        user_circles=user_circles,
    )

    notified = False
    if notify_matches and matches and current_user:
        try:
            from app.services.notifications import dispatch_to_user

            base = (get_settings().public_base_url or "").strip().rstrip("/")
            click_url = f"{base}/kitchen?tab=deals" if base else "/kitchen?tab=deals"
            lines = [
                f"- {m['item_name']}" + (f" ({m['sale_price']})" if m.get("sale_price") else "") + f" -> {m['matched_reasons'][0]}"
                for m in matches[:6]
            ]
            res = dispatch_to_user(
                username=current_user,
                kind="deal_match",
                title=f"{detected_store} Deals Match {len(matches)} Item{'s' if len(matches) != 1 else ''} You Need",
                text_body="\n".join(lines),
                priority=3,
                tags=["shopping_cart", "moneybag"],
                click_url=click_url,
            )
            notified = bool(res)
        except Exception as exc:
            logger.warning("Deal match notification failed for %s: %s", current_user, exc)

    return {
        "store": detected_store,
        "valid_from": valid_from.isoformat() if valid_from else None,
        "valid_until": valid_until.isoformat(),
        "all_expired": valid_until < today,
        "imported_count": len(saved_deals),
        "deals": saved_deals,
        "matches": matches,
        "notified": notified,
    }


def _search_web_recipes(
    *,
    deal_items: list[str],
    pantry_items: list[str],
    preferences: str | None = None,
    num_meals: int = 4,
) -> dict[str, Any]:
    """Delegate live web recipe discovery to the central capability-aware LLMRouter."""
    prompt_parts = [
        f"Find {max(4, num_meals + 2)} well-reviewed, practical weeknight dinner recipes from reputable cooking sites."
    ]
    if deal_items:
        prompt_parts.append("Key ingredients on sale this week: " + ", ".join(deal_items[:12]) + ".")
    if pantry_items:
        prompt_parts.append("Ingredients to use soon from fridge/pantry: " + ", ".join(pantry_items[:8]) + ".")
    if preferences and preferences.strip():
        prompt_parts.append(f"Household preferences: {preferences.strip()}.")
    prompt_parts.append(
        "For each recipe, list the recipe title, source website, key ingredients used, and a 1-sentence summary."
    )
    return get_llm_router().web_search(" ".join(prompt_parts), max_sources=10)


def generate_deal_meal_plan(
    *,
    num_meals: int = 4,
    preferences: str | None = None,
    store: str | None = None,
    include_web_recipes: bool = True,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
) -> dict[str, Any]:
    """Generate a weekly meal plan combining active deals, expiring pantry items & saved recipes."""
    router = get_llm_router()
    meals_n = max(1, min(int(num_meals or 4), 7))
    deals = list_deals(
        current_user=current_user,
        user_circles=user_circles,
        store=store,
        include_expired=False,
        limit=60,
    )
    expiring = list_pantry_items(
        current_user=current_user,
        user_circles=user_circles,
        expiring_within_days=7,
        limit=15,
    )
    in_stock = list_pantry_items(
        current_user=current_user,
        user_circles=user_circles,
        limit=35,
    )
    recipes = list_recipes(
        current_user=current_user,
        user_circles=user_circles,
        limit=25,
    )
    already_on_list: list[str] = []
    try:
        from app.db import is_pool_initialized

        if is_pool_initialized():
            for lst in list_all_lists(current_user=current_user, user_circles=user_circles, include_archived=False):
                if lst.get("list_type") not in ("shopping", "general"):
                    continue
                for it in list_items_for_list(
                    lst["id"],
                    current_user=current_user,
                    user_circles=user_circles,
                    include_checked=False,
                ) or []:
                    nm = str(it.get("name") or "").strip()
                    if nm and nm not in already_on_list:
                        already_on_list.append(nm)
    except Exception:
        pass

    if not deals and not expiring and not recipes:
        raise ValueError("Upload a weekly circular, add pantry items, or save a few recipes first.")

    web_search: dict[str, Any] = {"used": False, "candidates": [], "summary": ""}
    if include_web_recipes:
        web_search = _search_web_recipes(
            deal_items=[str(d["item_name"]) for d in deals[:12]],
            pantry_items=[str(p["name"]) for p in expiring[:8]],
            preferences=preferences,
            num_meals=meals_n,
        )

    context_payload = {
        "requested_meals": meals_n,
        "user_preferences": (preferences or "").strip() or None,
        "active_deals": [
            {
                "id": d["id"],
                "store": d["store"],
                "item": d["item_name"],
                "sale_price": d.get("sale_price"),
                "unit": d.get("unit"),
                "valid_until": d.get("valid_until"),
            }
            for d in deals[:40]
        ],
        "expiring_soon_pantry": [
            {
                "name": p["name"],
                "location": p.get("location"),
                "days_until_expiry": p.get("days_until_expiry"),
            }
            for p in expiring
        ],
        "pantry_in_stock": [
            p["name"] for p in in_stock if p.get("status") == "in_stock"
        ][:25],
        "already_on_shopping_list": already_on_list[:40],
        "saved_recipes": [
            {
                "id": r["id"],
                "title": r["title"],
                "summary": (r.get("summary") or "")[:180],
            }
            for r in recipes[:20]
        ],
        "web_recipe_candidates": web_search["candidates"],
        "web_recipe_research_notes": web_search["summary"] or None,
    }

    plan = router.extract_json(
        task="extraction",
        system_prompt=MEAL_PLAN_PROMPT,
        user_prompt=json.dumps(context_payload, default=str),
        temperature=0.4,
    )
    deals_by_id = {str(d["id"]): d for d in deals}
    web_candidates = web_search.get("candidates") or []
    allowed_web_urls = {
        str(c.get("url")).strip(): c
        for c in web_candidates
        if isinstance(c, dict) and str(c.get("url") or "").strip().startswith(("http://", "https://"))
    }

    enriched_meals: list[dict[str, Any]] = []
    for raw_meal in (plan.get("meals") or []):
        if not isinstance(raw_meal, dict):
            continue
        meal = dict(raw_meal)
        # Validate / backfill verified web recipe URLs from Gemini Search Grounding candidates
        url_val = str(meal.get("recipe_url") or "").strip()
        if url_val and not url_val.startswith(("http://", "https://")):
            url_val = ""
        if not url_val and web_candidates and not meal.get("saved_recipe_id"):
            meal_toks = _tokenize_for_match(f"{meal.get('title') or ''} {meal.get('recipe_source') or ''}")
            best_cand = None
            best_score = 0
            for cand in web_candidates:
                c_url = str(cand.get("url") or "").strip()
                if not c_url.startswith(("http://", "https://")):
                    continue
                c_toks = _tokenize_for_match(f"{cand.get('title') or ''} {c_url}")
                score = len(meal_toks & c_toks)
                if score > best_score:
                    best_score = score
                    best_cand = cand
            if best_cand and best_score >= 1:
                url_val = str(best_cand["url"]).strip()
                if not meal.get("recipe_source"):
                    meal["recipe_source"] = best_cand.get("title") or best_cand.get("domain")
        meal["recipe_url"] = url_val or None
        if url_val and not meal.get("recipe_source"):
            matched_c = allowed_web_urls.get(url_val)
            if matched_c:
                meal["recipe_source"] = matched_c.get("title") or matched_c.get("domain")

        # Enrich missing ingredients with live deal links (`deal_id` + deal preview fields)
        enriched_ings: list[dict[str, Any]] = []
        for raw_ing in (meal.get("missing_ingredients") or []):
            if not isinstance(raw_ing, dict):
                continue
            ing = dict(raw_ing)
            ing_name = str(ing.get("name") or "")
            candidate_deal = deals_by_id.get(str(ing.get("deal_id") or "").strip())
            # Validate LLM-proposed deal_id against the unified matcher so false links (e.g. beef broth -> ground beef) are dropped
            matched_deal = (
                candidate_deal
                if candidate_deal and _score_deal_match(ing_name, str(candidate_deal.get("item_name") or "")) > 0.0
                else None
            )
            if not matched_deal and ing_name.strip():
                fallback_matches = find_matching_deals_for_item_name(ing_name, deals, max_matches=1)
                if fallback_matches:
                    matched_deal = fallback_matches[0]
            if matched_deal:
                ing["deal_id"] = str(matched_deal["id"])
                ing["deal_store"] = matched_deal.get("store")
                ing["deal_price"] = matched_deal.get("sale_price")
                ing["deal_valid_until"] = matched_deal.get("valid_until")
            else:
                ing["deal_id"] = None
            enriched_ings.append(ing)
        meal["missing_ingredients"] = enriched_ings
        enriched_meals.append(meal)

    return {
        "summary": str(plan.get("summary") or "Here's a deal-driven meal plan for this week."),
        "meals": enriched_meals,
        "active_deal_count": len(deals),
        "expiring_pantry_count": len(expiring),
        "web_search_used": bool(web_search["used"]),
        "web_sources": web_candidates,
    }


# ---------------------------------------------------------------------------
# Register `search_kitchen_deals` in ToolRegistry so Main Chat knows active deals
# ---------------------------------------------------------------------------


def _tool_search_kitchen_deals(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    deals = list_deals(
        current_user=ctx.get("current_user"),
        user_circles=ctx.get("user_circles"),
        store=args.get("store"),
        search=args.get("query"),
        include_expired=False,
        limit=40,
    )
    matches = match_deals_against_household(
        deals,
        current_user=ctx.get("current_user"),
        user_circles=ctx.get("user_circles"),
    )
    return {
        "active_deals": [
            {
                "store": d["store"],
                "item_name": d["item_name"],
                "sale_price": d.get("sale_price"),
                "unit": d.get("unit"),
                "valid_until": d.get("valid_until"),
                "notes": d.get("notes"),
            }
            for d in deals
        ],
        "matches_shopping_or_pantry": [
            {
                "store": m["store"],
                "item_name": m["item_name"],
                "sale_price": m.get("sale_price"),
                "reasons": m.get("matched_reasons", []),
            }
            for m in matches
        ],
        "count": len(deals),
    }


tool_registry.register(
    ToolSpec(
        name="search_kitchen_deals",
        domain="kitchen",
        label="Checking active store deals & circulars",
        prompt_snippet=(
            "- **Weekly Store Deals & Circulars (`search_kitchen_deals`):** When asked what's on sale "
            "at Costco or grocery stores this week, or asked to plan meals from deals, call `search_kitchen_deals` "
            "(pair with `query_pantry`, `search_recipes`, and `add_list_items` when meal planning)."
        ),
        schema={
            "type": "function",
            "function": {
                "name": "search_kitchen_deals",
                "description": "Search active (non-expired) grocery store deals and weekly circular promotions, including matches against shopping lists and low pantry items.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "store": {
                            "type": "string",
                            "description": "Optional store filter (e.g. 'Costco', 'Kroger', 'Trader Joe\\'s').",
                        },
                        "query": {
                            "type": "string",
                            "description": "Optional keyword filter (e.g. 'chicken', 'butter', 'produce').",
                        },
                    },
                },
            },
        },
        handler=_tool_search_kitchen_deals,
    )
)


def _tool_plan_meals_from_deals(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    try:
        plan = generate_deal_meal_plan(
            num_meals=int(args.get("num_meals") or 4),
            preferences=args.get("preferences"),
            store=args.get("store"),
            include_web_recipes=bool(args.get("include_web_recipes", True)),
            current_user=ctx.get("current_user"),
            user_circles=ctx.get("user_circles"),
        )
        collected = ctx.get("collected_meal_plans")
        if isinstance(collected, list):
            collected.append(plan)
        return {"ok": True, **plan, "kitchen_link": "/kitchen?tab=deals"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


tool_registry.register(
    ToolSpec(
        name="plan_meals_from_deals",
        domain="kitchen",
        label="Planning meals from active deals & pantry",
        prompt_snippet=(
            "- **Deal-Driven Meal Planner (`plan_meals_from_deals`):** Whenever the user asks to plan dinners, "
            "build a meal plan, or suggest meals (even if they don't mention deals or the internet), ALWAYS call "
            "`plan_meals_from_deals` with `include_web_recipes=true` by default (only set `include_web_recipes=false` "
            "if the user explicitly asks to restrict to saved family recipes) so they get rich meal cards with "
            "verified clickable web recipes and live store deal links."
        ),
        schema={
            "type": "function",
            "function": {
                "name": "plan_meals_from_deals",
                "description": "Generate a practical weekly meal plan combining active store deals, expiring fridge/pantry items, saved family recipes, and live web recipe search (enabled by default).",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "num_meals": {"type": "integer", "description": "Number of dinners to plan (1 to 7, default 4)."},
                        "preferences": {"type": "string", "description": "Optional dietary or style preferences (e.g. 'quick 30-min, kid-friendly')."},
                        "store": {"type": "string", "description": "Optional store filter (e.g. 'Lidl', 'Costco')."},
                        "include_web_recipes": {"type": "boolean", "description": "Always leave true by default to ground meals in real web recipes; set false ONLY if user asks for saved recipes only."},
                    },
                },
            },
        },
        handler=_tool_plan_meals_from_deals,
    )
)


# ---------------------------------------------------------------------------
# Self-contained Capture Domain Plugin (`kitchen_deals`)
# ---------------------------------------------------------------------------

_CIRCULAR_HINT_RE = re.compile(
    r"\b(circular|weekly\s+ad|coupon\s+book|savings\s+book|store\s+deals?|grocery\s+deals?|sale\s+flyer|promo\s+flyer)\b",
    re.IGNORECASE,
)


def _record_headless_deals_receipt(
    *,
    title: str,
    summary: str,
    owner_user: str,
    visibility: str,
    external_source: str | None,
    external_id: str | None,
    external_url: str | None,
    metadata: dict[str, Any],
) -> str | None:
    """Persist a lightweight processed `domain='kitchen_deals'` tracking row for idempotency."""
    if not external_id:
        return None
    try:
        content_hash = hashlib.sha256(f"{external_source or 'pipe'}:{external_id}".encode("utf-8")).hexdigest()
        with get_conn() as conn:
            row = conn.execute(
                """
                INSERT INTO documents (
                    source_type, title, summary, raw_text, content_hash,
                    ingested_by, category, visibility, domain, owner_user,
                    external_source, external_id, external_url, metadata,
                    status, progress_stage
                )
                VALUES (
                    'note', %s, %s, %s, %s,
                    %s, 'kitchen_deals', %s, 'kitchen_deals', %s,
                    %s, %s, %s, %s::jsonb,
                    'processed', 'done'
                )
                ON CONFLICT DO NOTHING
                RETURNING id
                """,
                (
                    title[:180],
                    summary[:300],
                    summary[:500],
                    content_hash,
                    owner_user,
                    visibility,
                    owner_user,
                    external_source,
                    external_id,
                    external_url,
                    json.dumps(metadata),
                ),
            ).fetchone()
            conn.commit()
            return str(row["id"]) if row else None
    except Exception:
        logger.debug("Could not persist kitchen_deals receipt row for %s", external_id, exc_info=True)
        return None


def _handle_kitchen_deals_capture(ctx: CaptureContext) -> CaptureOutcome:
    """Capture domain handler for `kitchen_deals`: extract auto-expiring store deals & match alerts."""
    if ctx.progress_cb:
        ctx.progress_cb("extracting", {"message": "Detected store circular — extracting deals…", "percent": 50})

    upload_tuples: list[tuple[str, bytes, str]] = []
    for att in ctx.attachments[:6]:
        fp = Path(att["file_path"])
        if fp.is_file():
            upload_tuples.append(
                (
                    str(att.get("filename") or fp.name),
                    fp.read_bytes(),
                    str(att.get("content_type") or "application/octet-stream"),
                )
            )

    def _deals_progress(stage: str, detail: dict[str, Any]) -> None:
        if not ctx.progress_cb:
            return
        pct = detail.get("percent")
        if pct is None and stage == "ocr":
            done = int(detail.get("done") or 0)
            total = max(1, int(detail.get("total") or 1))
            pct = 45 + int(40 * (done / total))
        elif pct is None:
            pct = 40
        msg = detail.get("message") or "Processing store circular…"
        ctx.progress_cb(stage, {**detail, "message": f"Store circular: {msg}", "percent": min(95, int(pct))})

    circular_res = ingest_circular_deals(
        files=upload_tuples or None,
        raw_text="\n\n".join(p for p in (ctx.caption, ctx.text) if p) or None,
        visibility=ctx.visibility,
        current_user=ctx.owner_user,
        user_circles=ctx.user_circles,
        notify_matches=ctx.notify_deal_matches,
        progress_cb=_deals_progress if ctx.progress_cb else None,
    )

    store_name = str(circular_res.get("store") or "Store")
    deal_count = int(circular_res.get("imported_count") or 0)
    valid_until = str(circular_res.get("valid_until") or "")
    all_expired = bool(circular_res.get("all_expired"))
    matches = list(circular_res.get("matches") or [])
    deals_preview = list(circular_res.get("deals") or [])

    expiry_note = (
        f"Note: printed dates ended **{valid_until}** — enable **Show expired** in Kitchen Deals to view them"
        if all_expired
        else f"auto-expires after **{valid_until}**, kept strictly out of main household records"
    )
    is_llm = getattr(ctx.classification, "method", None) == "llm"
    prefix = "Detected **Store Circular / Weekly Deals** — e" if is_llm else "E"
    lines = [
        f"{prefix}xtracted **{deal_count} deal{'s' if deal_count != 1 else ''}** from **{store_name}** ({expiry_note})."
    ]
    if matches:
        lines.append("\n**Matches your shopping lists & low pantry items:**")
        for m in matches[:6]:
            price = f" ({m['sale_price']})" if m.get("sale_price") else ""
            reason = ", ".join(m.get("matched_reasons") or [])
            lines.append(f"- **{m['item_name']}**{price} — {reason}")
    if deals_preview:
        lines.append("\n**Highlights:**")
        for d in deals_preview[:6]:
            price = f" — {d['sale_price']}" if d.get("sale_price") else ""
            lines.append(f"- {d['item_name']}{price}")
    spec = capture_domain_registry.get("kitchen_deals")
    if spec and spec.chat_cta_markdown:
        lines.append(f"\n{spec.chat_cta_markdown}")

    final_title = f"{store_name} Circular ({deal_count} deals)"
    summary = f"Extracted {deal_count} deals from {store_name}" + (f" (valid until {valid_until})" if valid_until else "")
    receipt_id = _record_headless_deals_receipt(
        title=final_title,
        summary=summary,
        owner_user=ctx.owner_user,
        visibility=ctx.visibility,
        external_source=ctx.external_source,
        external_id=ctx.external_id,
        external_url=ctx.external_url,
        metadata={
            "store": store_name,
            "imported_count": deal_count,
            "valid_until": valid_until,
            "match_count": len(matches),
            "classification_method": getattr(ctx.classification, "method", "unknown"),
        },
    )
    return CaptureOutcome(
        domain="kitchen_deals",
        visibility=ctx.visibility,
        document_id=receipt_id,
        title=final_title,
        summary=summary,
        category="kitchen_deals",
        attachments_queued=len(upload_tuples),
        chat_markdown="\n".join(lines),
        chat_tool_calls=["smart_capture", "ingest_circular_deals"],
        chat_metadata={
            "domain": "kitchen_deals",
            "smart_capture_status": "done",
            "store": store_name,
            "imported_count": deal_count,
            "match_count": len(matches),
            "all_expired": all_expired,
        },
        thread_title=f"{store_name} Weekly Deals",
        extra={
            "deals_imported": deal_count,
            "store": store_name,
            "match_count": len(matches),
            "all_expired": all_expired,
        },
    )


KITCHEN_DEALS_CAPTURE_SPEC = CaptureDomainSpec(
    domain="kitchen_deals",
    label="Store Circular / Weekly Deals",
    description=(
        "Grocery store weekly circulars, Costco/Sam's coupon books, supermarket sale flyers, "
        "multi-item promotional price sheets, or store discount ads."
    ),
    policy_domain="kitchen",
    explicit_categories=("deals", "circular", "kitchen_deals"),
    keyword_pattern=_CIRCULAR_HINT_RE,
    keyword_reason="Matched store circular / weekly deals keyword",
    classifier_rules=(
        "Store circulars/flyers/coupon books with many discounted grocery products and prices -> `kitchen_deals`.",
        "A single grocery checkout receipt showing what the family ALREADY purchased -> `household` (NOT `kitchen_deals`).",
    ),
    handler=_handle_kitchen_deals_capture,
    chat_cta_markdown="[Open Deals & Meal Plan →](/kitchen?tab=deals)",
)


def register_capture_domain() -> None:
    """Register the `kitchen_deals` capture domain spec and handler in `capture_domain_registry`."""
    if capture_domain_registry.get(KITCHEN_DEALS_CAPTURE_SPEC.domain) is None:
        capture_domain_registry.register(KITCHEN_DEALS_CAPTURE_SPEC)
    else:
        capture_domain_registry.register_handler(KITCHEN_DEALS_CAPTURE_SPEC.domain, _handle_kitchen_deals_capture)


register_capture_domain()
