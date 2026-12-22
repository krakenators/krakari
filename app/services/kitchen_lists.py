"""Kitchen Running Lists & List Items CRUD + Word-Boundary Store Section Classifier."""

from __future__ import annotations

import logging
import re
from typing import Any
from uuid import UUID

from app.db import get_conn
from app.schemas import ListCreate, ListItemInput, ListItemUpdate, ListUpdate
from app.services.household import normalize_circle, shared_circles_for_sql

logger = logging.getLogger(__name__)

# Deterministic zero-latency store & grocery section classifier.
# Uses strict word-boundary regexes so substrings like "roll" inside "scroll" never misfire!
_SECTION_RULES: list[tuple[str, tuple[str, ...]]] = [
    (
        "Auto & Tires",
        (
            "tire", "wiper", "wiper blade", "motor oil", "oil filter", "cabin filter",
            "car battery", "brake", "brake pad", "coolant", "antifreeze", "floor mat",
            "jump starter", "car wash", "spark plug", "windshield", "washer fluid",
            "transmission fluid", "roof rack", "hitch", "air compressor", "tire gauge",
        ),
    ),
    (
        "Hardware & Home",
        (
            "paint", "primer", "paint roller", "paintbrush", "painter's tape", "masking tape",
            "duct tape", "tape", "screw", "nail", "bolt", "hex nut", "wing nut", "anchor",
            "lumber", "plywood", "2x4", "caulk", "silicone", "grout", "mulch", "potting soil",
            "soil", "fertilizer", "grass seed", "light bulb", "led bulb", "bulb",
            "furnace filter", "hvac filter", "air filter", "water filter", "fridge filter",
            "garden hose", "hose", "drill", "drill bit", "wrench", "screwdriver", "hammer",
            "saw", "extension cord", "power strip", "smoke detector", "thermostat",
            "wood glue", "super glue", "sandpaper", "wd-40", "tarp", "bungee", "zip tie",
            "propane", "charcoal", "salt pellets", "water softener salt",
        ),
    ),
    (
        "Pharmacy & Personal Care",
        (
            "advil", "ibuprofen", "tylenol", "acetaminophen", "aspirin", "aleve",
            "vitamin", "supplement", "allergy", "zyrtec", "claritin", "benadryl",
            "band-aid", "bandage", "first aid", "sunscreen", "lotion", "moisturizer",
            "lip balm", "toothpaste", "toothbrush", "floss", "mouthwash", "deodorant",
            "shampoo", "conditioner", "body wash", "razor", "shaving cream",
            "contact solution", "eye drop", "medicine", "cough drop", "thermometer",
            "fluticasone", "flonase", "melatonin", "probiotic",
        ),
    ),
    (
        "Pet Supplies",
        (
            "dog food", "cat food", "pet food", "kibble", "dog treat", "cat treat",
            "poop bag", "litter", "cat litter", "leash", "collar", "flea", "tick",
            "heartworm", "dog toy", "bully stick", "greenies", "pet bed",
        ),
    ),
    (
        "Electronics & Office",
        (
            "usb", "usb-c", "lightning cable", "cable", "charger", "hdmi", "ethernet",
            "printer", "ink", "toner", "copy paper", "printer paper", "pen", "pencil",
            "sharpie", "marker", "notebook", "folder", "envelope", "stamp",
            "ssd", "sd card", "flash drive",
        ),
    ),
    (
        "Produce",
        (
            "apple", "avocado", "banana", "basil", "bell pepper", "berry", "berries",
            "blackberry", "blackberries", "blueberry", "blueberries", "broccoli",
            "cabbage", "carrot", "cauliflower", "celery", "cilantro", "cucumber",
            "garlic", "ginger", "grape", "green bean", "jalapeno", "kale", "lemon",
            "lettuce", "lime", "mango", "mint", "mushroom", "onion", "orange",
            "parsley", "peach", "pear", "pepper", "potato", "raspberry", "raspberries",
            "salad", "scallion", "shallot", "spinach", "squash", "strawberry",
            "strawberries", "sweet potato", "thyme", "tomato", "zucchini", "fruit",
            "vegetable", "veggie", "greens", "herb", "produce",
        ),
    ),
    (
        "Dairy & Eggs",
        (
            "butter", "cheese", "cheddar", "cream", "cream cheese", "cottage cheese",
            "egg", "feta", "ghee", "half and half", "kefir", "milk", "mozzarella",
            "oat milk", "almond milk", "paneer", "parmesan", "ricotta", "sour cream",
            "yogurt",
        ),
    ),
    (
        "Meat & Seafood",
        (
            "bacon", "beef", "brisket", "chicken", "cod", "fish", "ground beef",
            "ground pork", "ground turkey", "ham", "lamb", "pork", "ribs", "salmon",
            "sausage", "shrimp", "steak", "tilapia", "tofu", "tuna", "turkey",
        ),
    ),
    (
        "Pantry & Baking",
        (
            "almond", "all-purpose flour", "all purpose flour", "avocado oil",
            "baking powder", "baking soda", "bean", "bread flour", "broth", "canola oil",
            "cashew", "cereal", "chickpea", "chip", "chocolate", "cinnamon", "cocoa",
            "coconut milk", "coffee", "cooking oil", "cornstarch", "cracker", "cumin",
            "curry", "dal", "flour", "granola", "honey", "jam", "jelly", "ketchup",
            "lentil", "maple syrup", "mayo", "mayonnaise", "mixed nuts", "mustard",
            "noodle", "oat", "oatmeal", "olive oil", "olive", "pasta", "peanut",
            "peanut butter", "pecan", "pistachio", "popcorn", "pretzel", "quinoa",
            "ramen", "rice", "salsa", "salt", "sauce", "sesame", "sesame oil", "soup",
            "soy sauce", "spaghetti", "spice", "stock", "sugar", "tea", "tomato paste",
            "turmeric", "vanilla", "vegetable oil", "vinegar", "walnut", "whole wheat flour",
            "yeast", "oil",
        ),
    ),
    (
        "Bakery",
        (
            "bagel", "baguette", "bread", "bun", "cake", "cinnamon roll", "croissant",
            "dinner roll", "donut", "doughnut", "english muffin", "muffin", "naan",
            "pastry", "pie", "pita", "roll", "sourdough", "tortilla",
        ),
    ),
    (
        "Frozen",
        ("dumpling", "edamame", "frozen", "gyoza", "ice cream", "lasagna", "pea", "pizza", "waffle"),
    ),
    (
        "Beverages",
        (
            "beer", "cider", "cola", "energy drink", "gatorade", "iced tea", "juice",
            "kombucha", "la croix", "lemonade", "seltzer", "soda", "sparkling",
            "sparkling water", "water", "wine",
        ),
    ),
    (
        "Household",
        (
            "aluminum foil", "battery", "batteries", "bleach", "cleaner", "clorox",
            "detergent", "dish soap", "dishwasher", "dryer sheet", "fabric softener",
            "foil", "garbage bag", "hand soap", "kleenex", "laundry", "lysol", "napkin",
            "paper towel", "parchment", "plastic wrap", "saran wrap", "soap", "sponge",
            "storage bag", "tissue", "toilet paper", "trash bag", "wipe", "ziploc",
        ),
    ),
]

_COMPILED_SECTION_RULES: list[tuple[str, re.Pattern[str]]] = [
    (
        section,
        re.compile(
            r"\b(?:" + "|".join(re.escape(kw) + r"(?:s|es)?" for kw in keywords) + r")\b",
            re.IGNORECASE,
        ),
    )
    for section, keywords in _SECTION_RULES
]

LIST_SECTIONS: list[str] = [section for section, _ in _SECTION_RULES] + ["Other"]


def guess_aisle_section(item_name: str, explicit_section: str | None = None) -> str:
    if explicit_section and explicit_section.strip():
        return explicit_section.strip()
    text = item_name.strip()
    if not text:
        return "Other"
    for section, pattern in _COMPILED_SECTION_RULES:
        if pattern.search(text):
            return section
    return "Other"


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    return slug[:60] or "list"


# =============================================================================
# Running Lists (`lists` & `list_items`)
# =============================================================================
def list_all_lists(
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
    include_archived: bool = False,
) -> list[dict[str, Any]]:
    allowed_circles = shared_circles_for_sql(user_circles)
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT
                l.id, l.name, l.slug, l.list_type, l.visibility, l.owner_user,
                l.icon, l.archived, l.created_at, l.updated_at,
                COUNT(i.id) FILTER (WHERE i.checked = false)::int AS unchecked_count,
                COUNT(i.id)::int AS total_count
            FROM lists l
            LEFT JOIN list_items i ON i.list_id = l.id
            WHERE (l.visibility = ANY(%s::text[]) OR (%s::text IS NOT NULL AND lower(l.owner_user) = lower(%s)))
              AND (%s OR l.archived = false)
            GROUP BY l.id
            ORDER BY
                CASE l.slug WHEN 'groceries' THEN 0 WHEN 'costco' THEN 1 WHEN 'home-depot' THEN 2 ELSE 10 END,
                l.name ASC
            """,
            (allowed_circles, current_user, current_user, include_archived),
        ).fetchall()
    return [dict(r) for r in rows]


def get_list_by_id(
    list_id: UUID | str,
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
) -> dict[str, Any] | None:
    allowed_circles = shared_circles_for_sql(user_circles)
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT id, name, slug, list_type, visibility, owner_user, icon, archived, created_at, updated_at
            FROM lists
            WHERE id = %s::uuid
              AND (visibility = ANY(%s::text[]) OR (%s::text IS NOT NULL AND lower(owner_user) = lower(%s)))
            """,
            (str(list_id), allowed_circles, current_user, current_user),
        ).fetchone()
    return dict(row) if row else None


def find_or_create_list_by_name(
    name: str,
    *,
    current_user: str,
    user_circles: list[str] | None = None,
    visibility: str = "household",
) -> dict[str, Any]:
    clean = (name or "Groceries").strip() or "Groceries"
    slug = _slugify(clean)
    allowed_circles = shared_circles_for_sql(user_circles)
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT id, name, slug, list_type, visibility, owner_user, icon, archived, created_at, updated_at
            FROM lists
            WHERE (lower(slug) = lower(%s) OR lower(name) = lower(%s))
              AND (visibility = ANY(%s::text[]) OR lower(owner_user) = lower(%s))
            LIMIT 1
            """,
            (slug, clean, allowed_circles, current_user),
        ).fetchone()
        if row:
            return dict(row)

    return create_list(
        ListCreate(name=clean, list_type="shopping", visibility=normalize_circle(visibility, "household")),
        owner_user=current_user,
    )


def create_list(payload: ListCreate, *, owner_user: str) -> dict[str, Any]:
    base_slug = _slugify(payload.name)
    vis = normalize_circle(payload.visibility, "household")
    with get_conn() as conn:
        slug = base_slug
        suffix = 2
        while conn.execute("SELECT 1 FROM lists WHERE slug = %s", (slug,)).fetchone():
            slug = f"{base_slug}-{suffix}"
            suffix += 1
        row = conn.execute(
            """
            INSERT INTO lists (name, slug, list_type, visibility, owner_user, icon)
            VALUES (%s, %s, %s, %s, %s, %s)
            RETURNING id, name, slug, list_type, visibility, owner_user, icon, archived, created_at, updated_at
            """,
            (payload.name.strip(), slug, payload.list_type, vis, owner_user, payload.icon),
        ).fetchone()
        conn.commit()
    res = dict(row)
    res["unchecked_count"] = 0
    res["total_count"] = 0
    return res


def update_list(
    list_id: UUID | str,
    payload: ListUpdate,
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
) -> dict[str, Any] | None:
    existing = get_list_by_id(list_id, current_user=current_user, user_circles=user_circles)
    if not existing:
        return None
    updates = payload.model_dump(exclude_unset=True)
    with get_conn() as conn:
        row = conn.execute(
            """
            UPDATE lists
            SET name = %s,
                list_type = %s,
                visibility = %s,
                icon = %s,
                archived = %s
            WHERE id = %s::uuid
            RETURNING id, name, slug, list_type, visibility, owner_user, icon, archived, created_at, updated_at
            """,
            (
                updates["name"].strip() if updates.get("name") else existing["name"],
                updates.get("list_type") or existing["list_type"],
                normalize_circle(updates["visibility"]) if updates.get("visibility") else existing["visibility"],
                updates["icon"] if "icon" in updates else existing["icon"],
                updates["archived"] if "archived" in updates else existing["archived"],
                str(list_id),
            ),
        ).fetchone()
        conn.commit()
    return dict(row) if row else None


def delete_list(
    list_id: UUID | str,
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
) -> bool:
    existing = get_list_by_id(list_id, current_user=current_user, user_circles=user_circles)
    if not existing:
        return False
    with get_conn() as conn:
        conn.execute("DELETE FROM lists WHERE id = %s::uuid", (str(list_id),))
        conn.commit()
    return True


def list_items_for_list(
    list_id: UUID | str,
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
    include_checked: bool = True,
) -> list[dict[str, Any]] | None:
    if not get_list_by_id(list_id, current_user=current_user, user_circles=user_circles):
        return None
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, list_id, name, quantity, section, checked, notes, added_by,
                   source_recipe_id, created_at, updated_at
            FROM list_items
            WHERE list_id = %s::uuid
              AND (%s OR checked = false)
            ORDER BY checked ASC, section ASC, created_at DESC
            """,
            (str(list_id), include_checked),
        ).fetchall()
    items = [dict(r) for r in rows]
    if items:
        try:
            from app.services.object_links import resolve_links_for_sources

            links_map = resolve_links_for_sources(
                "list_item",
                [it["id"] for it in items],
                current_user=current_user,
                user_circles=user_circles,
                include_expired=False,
            )
            for it in items:
                it["links"] = links_map.get(str(it["id"]), [])
        except Exception as exc:
            logger.debug("Skipping object_links resolution for list_items: %s", exc)
            for it in items:
                it.setdefault("links", [])
    return items


def add_list_items(
    list_id: UUID | str,
    items: list[ListItemInput],
    *,
    added_by: str,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
) -> list[dict[str, Any]] | None:
    target_list = get_list_by_id(list_id, current_user=current_user, user_circles=user_circles)
    if not target_list:
        return None

    created_or_updated: list[dict[str, Any]] = []
    explicit_deal_item_ids: set[str] = set()
    with get_conn() as conn:
        for item in items:
            clean_name = item.name.strip()
            if not clean_name:
                continue
            section = guess_aisle_section(clean_name, item.section)
            qty = (item.quantity or "").strip() or None
            notes = (item.notes or "").strip() or None

            # Dedupe against existing unchecked item with the same name AND context note
            # (so "Tires" for "2019 Honda Civic" and "Tires" for "2021 Subaru Outback" stay distinct)
            existing = conn.execute(
                """
                SELECT id, quantity, notes
                FROM list_items
                WHERE list_id = %s::uuid
                  AND checked = false
                  AND lower(name) = lower(%s)
                  AND lower(COALESCE(notes, '')) = lower(COALESCE(%s, ''))
                LIMIT 1
                """,
                (str(list_id), clean_name, notes),
            ).fetchone()

            if existing:
                row = conn.execute(
                    """
                    UPDATE list_items
                    SET quantity = COALESCE(%s, quantity),
                        notes = COALESCE(%s, notes),
                        section = %s,
                        added_by = %s
                    WHERE id = %s::uuid
                    RETURNING id, list_id, name, quantity, section, checked, notes, added_by,
                              source_recipe_id, created_at, updated_at
                    """,
                    (qty, notes, section, added_by, str(existing["id"])),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    INSERT INTO list_items (list_id, name, quantity, section, notes, added_by, source_recipe_id)
                    VALUES (%s::uuid, %s, %s, %s, %s, %s, %s)
                    RETURNING id, list_id, name, quantity, section, checked, notes, added_by,
                              source_recipe_id, created_at, updated_at
                    """,
                    (
                        str(list_id),
                        clean_name,
                        qty,
                        section,
                        notes,
                        added_by,
                        str(item.source_recipe_id) if item.source_recipe_id else None,
                    ),
                ).fetchone()
            if row:
                created_item = dict(row)
                created_or_updated.append(created_item)
                # Persist generalized object_links (recipe provenance + explicit deal/entity links)
                try:
                    from app.services.object_links import create_link

                    if item.source_recipe_id:
                        create_link(
                            source_type="list_item",
                            source_id=created_item["id"],
                            target_type="recipe",
                            target_id=item.source_recipe_id,
                            relation="ingredient_for",
                        )
                    for lnk in item.links or []:
                        if lnk.relation == "on_sale_via" or lnk.target_type == "kitchen_deal":
                            explicit_deal_item_ids.add(str(created_item["id"]))
                        create_link(
                            source_type="list_item",
                            source_id=created_item["id"],
                            target_type=lnk.target_type,
                            target_id=lnk.target_id,
                            relation=lnk.relation,
                            metadata=lnk.metadata,
                        )
                except Exception as exc:
                    logger.debug("Skipping object_link creation for list_item: %s", exc)
        conn.commit()

    # Auto-link active store deals onto newly added shopping list items (e.g. "add apple pies" -> Local Market Apple Pie deal)
    if created_or_updated and target_list.get("list_type") == "shopping":
        try:
            from app.services.kitchen_deals import find_matching_deals_for_item_name, list_deals
            from app.services.object_links import create_link, resolve_links_for_sources

            unlinked = [it for it in created_or_updated if str(it["id"]) not in explicit_deal_item_ids]
            if unlinked:
                active_deals = list_deals(
                    current_user=current_user,
                    user_circles=user_circles,
                    include_expired=False,
                    limit=120,
                )
                if active_deals:
                    for it in unlinked:
                        for matched_deal in find_matching_deals_for_item_name(str(it["name"]), active_deals):
                            create_link(
                                source_type="list_item",
                                source_id=it["id"],
                                target_type="kitchen_deal",
                                target_id=matched_deal["id"],
                                relation="on_sale_via",
                                metadata={"auto_matched": True},
                            )
            links_map = resolve_links_for_sources(
                "list_item",
                [it["id"] for it in created_or_updated],
                current_user=current_user,
                user_circles=user_circles,
                include_expired=False,
            )
            for it in created_or_updated:
                it["links"] = links_map.get(str(it["id"]), [])
        except Exception as exc:
            logger.debug("Skipping auto-deal linking for list_items: %s", exc)

    return created_or_updated


def update_list_item(
    item_id: UUID | str,
    payload: ListItemUpdate,
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
) -> dict[str, Any] | None:
    allowed_circles = shared_circles_for_sql(user_circles)
    with get_conn() as conn:
        existing = conn.execute(
            """
            SELECT i.id, i.list_id, i.name, i.quantity, i.section, i.checked, i.notes,
                   i.added_by, i.source_recipe_id
            FROM list_items i
            JOIN lists l ON l.id = i.list_id
            WHERE i.id = %s::uuid
              AND (l.visibility = ANY(%s::text[]) OR (%s::text IS NOT NULL AND lower(l.owner_user) = lower(%s)))
            """,
            (str(item_id), allowed_circles, current_user, current_user),
        ).fetchone()
        if not existing:
            return None

        updates = payload.model_dump(exclude_unset=True)
        name = updates["name"].strip() if updates.get("name") else existing["name"]
        quantity = updates["quantity"] if "quantity" in updates else existing["quantity"]
        section = (
            updates["section"].strip()
            if updates.get("section")
            else existing["section"]
        )
        checked = updates["checked"] if "checked" in updates else existing["checked"]
        notes = updates["notes"] if "notes" in updates else existing["notes"]

        row = conn.execute(
            """
            UPDATE list_items
            SET name = %s, quantity = %s, section = %s, checked = %s, notes = %s
            WHERE id = %s::uuid
            RETURNING id, list_id, name, quantity, section, checked, notes, added_by,
                      source_recipe_id, created_at, updated_at
            """,
            (name, quantity, section, checked, notes, str(item_id)),
        ).fetchone()
        conn.commit()
    return dict(row) if row else None


def delete_list_item(
    item_id: UUID | str,
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
) -> bool:
    allowed_circles = shared_circles_for_sql(user_circles)
    with get_conn() as conn:
        row = conn.execute(
            """
            DELETE FROM list_items i
            USING lists l
            WHERE i.list_id = l.id
              AND i.id = %s::uuid
              AND (l.visibility = ANY(%s::text[]) OR (%s::text IS NOT NULL AND lower(l.owner_user) = lower(%s)))
            RETURNING i.id
            """,
            (str(item_id), allowed_circles, current_user, current_user),
        ).fetchone()
        conn.commit()
    if row is not None:
        try:
            from app.services.object_links import delete_links_for_object

            delete_links_for_object("list_item", item_id)
        except Exception:
            pass
    return row is not None


def clear_checked_items(
    list_id: UUID | str,
    *,
    current_user: str | None = None,
    user_circles: list[str] | None = None,
) -> int | None:
    if not get_list_by_id(list_id, current_user=current_user, user_circles=user_circles):
        return None
    with get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM list_items WHERE list_id = %s::uuid AND checked = true",
            (str(list_id),),
        )
        deleted = cur.rowcount
        conn.commit()
    return int(deleted)


