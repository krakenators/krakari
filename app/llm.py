import base64
import json
import logging
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from types import SimpleNamespace
from typing import Any

from app.config import get_settings
from app.observability import extract_usage_tokens, record_llm_call
from app.schemas import ExtractionResult
from app.services.pii_shield import (
    PIITokenMap,
    StreamingPIIDetokenizer,
    redact_openai_messages,
    rehydrate_value,
)

logger = logging.getLogger(__name__)

EXTRACTION_SYSTEM_PROMPT = """You extract structured metadata, dated timeline events, and durable household directory entities from unstructured family notes, emails, receipts, and medical records.

Return ONLY valid JSON matching this exact shape:
{
  "title": "Short descriptive title",
  "summary": "1-2 sentence factual summary",
  "doc_date": "YYYY-MM-DD or null",
  "category": "medical | dental | pet | school | home | car | finance | travel | general",
  "people": ["Canonical names of people or pets from the household roster if mentioned, plus any other person names"],
  "entities": ["Canonical names of people, pets, vehicles, home assets, providers, places, or policies mentioned"],
  "tags": ["lowercase-short-tags"],
  "events": [
    {
      "event_date": "YYYY-MM-DD",
      "date_precision": "day | month | year",
      "people": ["Canonical names of people or pets involved"],
      "entities": ["Canonical names of entities involved (people, pets, vehicles, assets, providers)"],
      "category": "doctor_visit | dental | vaccine | prescription | home_maintenance | car_service | school | purchase | travel | general",
      "title": "Short event description",
      "provider_or_location": "Doctor, clinic, store, or null",
      "details": "Key factual details (diagnosis, medication, cost, warranty, follow-up)"
    }
  ],
  "discovered_entities": [
    {
      "entity_type": "vehicle | asset | provider | policy | place | person | pet",
      "canonical_name": "Clear durable canonical name (e.g. '2021 Subaru Outback', 'Carrier Furnace', 'Paws & Claws Vet Clinic')",
      "aliases": ["Shorter names or nicknames, e.g. 'Subaru Outback', 'Furnace'"],
      "description": "Brief description of this household vehicle, home feature/appliance, provider, or policy",
      "attributes": {"key": "standing fact value (e.g. owner, year, make, model, vin, filter_size, paint_color, serial_number, warranty, phone, microchip, expires)"}
    }
  ]
}

Rules:
- Resolve relative dates like "today", "yesterday", "last Tuesday" using the provided reference date.
- Map nicknames/aliases to the canonical name from the core household ontology when provided.
- If an Author is provided and the text uses first-person pronouns ("I", "me", "my"), resolve them to that Author's canonical name in `people`, `entities`, events, and entity `owner` attributes.
- If a date only mentions a month (e.g. "March 2025"), use "2025-03-01" with date_precision="month".
- If no dated event occurred in the text, return "events": [].
- For `discovered_entities`:
  - Extract ONLY durable household things or standing facts worth keeping in a Household Directory:
    * `vehicle`: household cars, bikes, or vehicles owned/serviced (include year, make, model, owner, vin, purchased_date when present).
    * `asset`: major home systems, appliances, rooms with paint/specs, electronics, or equipment (e.g. furnace filter size, living room paint color, dishwasher model/serial/warranty, water heater, roof, router/NAS).
    * `provider`: recurring clinics, vets, doctors, dentists, auto shops, HVAC/plumbing contractors (include phone/specialty if stated).
    * `policy`: insurance policies, registrations, credit freezes, memberships (include carrier, deductibles, group/policy number, renewal info).
    * `person` or `pet`: ONLY include if this note adds durable standing facts/attributes (e.g. microchip number, passport expiration, vaccine expiration, eye prescription, birthday) for an EXISTING household member or pet—NEVER add one-off technicians, hygienists, or strangers.
  - Omit transient items (groceries, one-off meals, disposable supplies). If no durable entities/facts appear, return "discovered_entities": [].
- Distinguish PROPOSALS, QUOTES, ESTIMATES, and PLANS from ACCEPTED DECISIONS and COMPLETED WORK:
  - Keep proposal/quote titles and event titles clearly labeled (e.g. "Roof Replacement Proposal", "Received Roofing Quote") and tag with "proposal" or "quote".
  - Do NOT overwrite standing installed specs/attributes on an existing home asset or vehicle with unaccepted proposal options (you may still record the contractor as a `provider` entity).
"""

ASK_SYSTEM_PROMPT = """You are Krakari, a private household assistant answering questions strictly from the family's stored records.

Guidelines:
- Always call your database tools before answering—never guess dates, doctors, medications, or facts.
- If "Current user asking" is provided and the question uses first-person pronouns ("I", "me", "my"), resolve them to that user (and also consider shared household items when asked about cars, home, pets, or policies).
- For "when was the last time...", "most recent...", or timeline questions, call `query_events` first AND also run `hybrid_search` if you want supporting context or if no structured event matches.
- For household inventory or standing-fact questions (e.g. "What cars do I/we own?", "What appliances/policies/providers do we have?", microchips, filter sizes, phone numbers, specs), call `lookup_entity` (with `entity_type` when applicable) AND run `hybrid_search` so both directory entries and raw notes are checked.
- Use `get_document` when a snippet looks relevant and you need the full original text.
- For historical comparisons or questions about older revisions/past years (e.g., "compare the first quote to the revised quote" or "what did we pay for insurance last year?"), pass `include_superseded=true` to `hybrid_search` or `query_events`.
- Clearly distinguish between unaccepted proposals/quotes/plans and confirmed decisions or completed work when both exist in the records.
- Be concise and direct. Always cite exact dates, providers/locations, and document titles when available.
- If the records do not contain the answer, say so clearly rather than speculating.
"""

CONVERSATIONAL_CAPTURE_PROMPT = """
Conversational Capture, Tasks & Kitchen Rules (Active in Chat):
- You seamlessly handle answering questions, saving household notes, tracking actionable tasks/reminders, and managing Kitchen lists, pantry/backstock, and recipes in one conversation.
- NEVER call `save_note`, `update_note`, `create_task`, `add_list_items`, or `update_pantry` for pure questions, lookups, or hypotheticals.
- **Tasks & Open Loops (`create_task`, `list_tasks`, `update_task`):**
  - When the user mentions something they need to do, plan, follow up on, or be reminded about (e.g. "I need to plan our summer trip", "Remind me Friday to call the vet", "We need to get 2 more roof quotes"), call `create_task` instead of `save_note`!
  - Include `due_at` (ISO YYYY-MM-DD or datetime) and `recurrence` (e.g. "every_90_days", "monthly") when stated, and `checklist` sub-steps if the user lists multiple things to plan.
  - When asked "What do I need to do?" or "What's still open?", call `list_tasks` (and `query_events` if relevant).
- **Kitchen Pantry, Fridge & Backstock (`query_pantry`, `update_pantry`):**
  - When the user asks whether you have an item at home ("Do we have bread flour?", "What's expiring in the fridge?"), call `query_pantry`.
  - When the user reports finishing, running low on, or buying stock ("We just finished the bread flour", "Getting low on spaghetti pasta", "We bought Rana lasagna from Costco and it expires Dec 20"), call `update_pantry` immediately!
  - If an item is marked `out` or `low`, ALSO call `offer_quick_replies` with e.g. `["Add <item> to Groceries", "Add <item> to Costco", "No thanks"]` so they can add it to a shopping list in one tap!
- **Shopping / Running Lists (`get_list`, `add_list_items`):**
  - When asked to add items to Groceries, Costco, Home Depot, or another list, call `add_list_items` (never save groceries/shopping items as a RAG note).
  - ALWAYS preserve qualifying context on list items — NEVER strip which vehicle, pet, room, brand, size, or model an item is for! For example, for "tires for the 2019 civic from costco", set `list_name="Costco"`, `name="Tires"`, `notes="For 2019 Honda Civic"` (or `name="Tires for 2019 Honda Civic"`), and `section="Auto & Tires"`. If a vehicle, pet, or appliance is mentioned, check `lookup_entity` when helpful so you preserve the exact model/spec in `notes`.
- **Recipes (`search_recipes`, `adapt_recipe`):**
  - Recipes live in an isolated `kitchen` domain so they never clutter household facts. When the user asks about recipes or meal ideas ("What can we make with chicken and spinach?"), call `search_recipes` (and `query_pantry` if checking what's on hand/expiring!).
  - When the user wants to tweak or add a family note to an existing saved recipe (e.g. "In our sourdough recipe, we use 150g whole wheat and 350g all-purpose flour"), find the recipe with `search_recipes` and call `adapt_recipe` so the active ingredients/steps update while preserving the original quantities in Family Adaptations & Notes!
- **Household Notes & Refinements (`save_note`, `update_note`, `offer_quick_replies`):**
  - When the user shares a new household fact, update, decision, purchase, appointment, or observation (e.g. "Changed the furnace filter today", "We chose the Anchor Remodeling quote", "Got new tires today"):
    1. FIRST inspect relevant existing context (`hybrid_search`, `lookup_entity`, and `get_document` if a referenced proposal/quote exists) to see if existing Krakari records reveal a concrete ambiguity.
    2. If the note is CLEAR and SELF-CONTAINED, call `save_note` IMMEDIATELY — do NOT ask unnecessary follow-up questions.
    3. ONLY when there is a CONCRETE, HIGH-VALUE AMBIGUITY grounded in existing records (e.g. a quote with multiple options/prices, or multiple matching vehicles/pets), call `offer_quick_replies` with 2–4 concrete choices PLUS `"Save note as-is"`, and ask ONE brief clarifying question.
    4. When correcting/refining a note already saved earlier in this thread (`[Saved record id=...]`), call `update_note` in place.
- **Superseding Replaced Records (`supersede_document`):**
  - ONLY call `supersede_document` when the user explicitly states or confirms that a newer record replaces an older one (e.g., a renewed insurance policy replacing last year's policy, Quote v2 replacing Quote v1 from the same contractor, a rescheduled flight itinerary, or an updated prescription).
  - NEVER silently supersede competing quotes from different vendors or distinct chronological visits/appointments.
  - If the user says they linked the wrong record or wants the older version back in active search, call `supersede_document` with `undo=true`.
"""

STYLE_INSTRUCTIONS: dict[str, str] = {
    "concise": "Keep your response extra brief (2-4 bullet points or 2 sentences max).",
    "timeline": "Format your response as a clean reverse-chronological timeline with exact dates.",
    "quotes_and_costs": "Highlight exact figures, costs, totals, dosages, and verbatim key facts.",
    "deep_search": "Perform a thorough multi-angle search across events, documents, and directory entities before answering.",
}

TOOL_STATUS_LABELS: dict[str, str] = {
    "query_events": "Checking family timeline",
    "hybrid_search": "Searching notes & documents",
    "lookup_entity": "Checking Household Directory",
    "get_document": "Reading full source document",
    "save_note": "Saving note to Krakari",
    "update_note": "Updating saved note",
    "supersede_document": "Updating superseded record link",
    "offer_quick_replies": "Preparing quick choices",
    "create_task": "Adding task",
    "list_tasks": "Checking open tasks",
    "update_task": "Updating task",
    "get_list": "Checking shopping list",
    "add_list_items": "Updating shopping list",
    "query_pantry": "Checking pantry & fridge",
    "update_pantry": "Updating pantry inventory",
    "search_recipes": "Searching Kitchen recipes",
    "adapt_recipe": "Updating recipe with family tweak",
}


def friendly_tool_label(
    fn_name: str,
    args: dict[str, Any],
    extra_labels: dict[str, str] | None = None,
) -> str:
    if extra_labels and fn_name in extra_labels:
        base = extra_labels[fn_name]
    elif "__" in fn_name:
        srv, raw = fn_name.split("__", 1)
        base = f"Calling {srv.replace('_', ' ').title()}: {raw.replace('_', ' ')}"
    else:
        base = TOOL_STATUS_LABELS.get(fn_name, f"Running {fn_name}")
    if fn_name in ("save_note", "update_note") and args.get("title"):
        t = str(args["title"]).strip()
        if len(t) > 36:
            t = t[:33].rstrip() + "…"
        return f'{base}: "{t}"'
    if fn_name == "lookup_entity" and args.get("entity_type"):
        return f"{base} ({args['entity_type']}s)…"
    if args.get("person"):
        return f"{base} for {args['person']}…"
    if args.get("query"):
        q = str(args["query"]).strip()
        if len(q) > 36:
            q = q[:33].rstrip() + "…"
        return f'{base}: "{q}"'
    return f"{base}…"

RAG_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "query_events",
            "description": (
                "Search the structured family timeline sorted by most recent event_date first. "
                "Best for temporal/factual questions like 'When was the last time Alex went to the doctor?' "
                "or 'What car maintenance happened this year?'"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Semantic description of the event (e.g. 'doctor visit medical appointment')",
                    },
                    "person": {
                        "type": "string",
                        "description": "Optional person, pet, or entity name to filter by (aliases are resolved automatically)",
                    },
                    "category": {
                        "type": "string",
                        "description": "Optional event category filter (e.g. 'doctor_visit', 'dental', 'car_service')",
                    },
                    "date_from": {
                        "type": "string",
                        "description": "Optional inclusive start date (YYYY-MM-DD)",
                    },
                    "date_to": {
                        "type": "string",
                        "description": "Optional inclusive end date (YYYY-MM-DD)",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Max events to return (default 8)",
                    },
                    "include_superseded": {
                        "type": "boolean",
                        "description": "Set true ONLY when the user asks about older/superseded revisions or historical comparisons (default false returns active records only)",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "hybrid_search",
            "description": (
                "Hybrid semantic vector + full-text keyword search over all stored document chunks. "
                "Best for searching detailed notes, PDFs, receipts, exact doctor/medication names, or unstructured facts."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Search query text",
                    },
                    "person": {
                        "type": "string",
                        "description": "Optional person, pet, or entity name filter",
                    },
                    "date_from": {
                        "type": "string",
                        "description": "Optional inclusive document start date (YYYY-MM-DD)",
                    },
                    "date_to": {
                        "type": "string",
                        "description": "Optional inclusive document end date (YYYY-MM-DD)",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Max chunks to return (default 8)",
                    },
                    "include_superseded": {
                        "type": "boolean",
                        "description": "Set true ONLY when the user asks about older/superseded versions or comparing historical revisions (default false returns active records only)",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_document",
            "description": "Retrieve the full raw text, metadata, and file link of a specific document by UUID.",
            "parameters": {
                "type": "object",
                "properties": {
                    "document_id": {
                        "type": "string",
                        "description": "Document UUID returned by query_events or hybrid_search",
                    }
                },
                "required": ["document_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "lookup_entity",
            "description": (
                "Look up standing facts, aliases, descriptions, and attributes (e.g., vehicles owned, "
                "birthdays, microchip numbers, phone numbers, VINs, filter specs, paint colors, policy details) "
                "in the Household Directory. When `entity_type` is provided, returns all entries of that type "
                "(e.g. entity_type='vehicle' lists all household vehicles)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Name, alias, or fact to look up (optional if entity_type is provided)",
                    },
                    "entity_type": {
                        "type": "string",
                        "enum": [
                            "person",
                            "pet",
                            "vehicle",
                            "asset",
                            "provider",
                            "place",
                            "policy",
                            "concept",
                        ],
                        "description": "Optional entity type filter (returns all entities of this type ranked by relevance)",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Max entities to return (default 10)",
                    },
                },
                "required": [],
            },
        },
    },
]

CAPTURE_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "save_note",
            "description": (
                "Save a new household note, decision, purchase, or factual update into Krakari. "
                "Automatically extracts timeline events, links/derives Household Directory entities, and indexes for search. "
                "Only call when the user is recording a real fact/update (never for questions or hypotheticals)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {
                        "type": "string",
                        "description": "Complete, clear, self-contained note text including all confirmed details (option chosen, price, dates, provider, people/pets/vehicles).",
                    },
                    "title": {
                        "type": "string",
                        "description": "Optional short descriptive title (e.g. 'Selected Anchor Remodeling Roof Quote - Option 2')",
                    },
                    "doc_date": {
                        "type": "string",
                        "description": "Optional date (YYYY-MM-DD) when the event or decision occurred",
                    },
                    "category": {
                        "type": "string",
                        "enum": ["medical", "dental", "pet", "school", "home", "car", "finance", "travel", "general"],
                        "description": "Optional category",
                    },
                    "entities": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional canonical names of entities involved",
                    },
                    "related_document_id": {
                        "type": "string",
                        "description": "Optional UUID of an existing referenced document (e.g. a quote/proposal PDF) that this note relates to",
                    },
                    "visibility": {
                        "type": "string",
                        "description": "Visibility circle ('household' shared with everyone, 'parents' shared with parents only, or 'private' visible only to the current user)",
                    },
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_note",
            "description": (
                "Update/refine an existing saved note in place by document_id, re-extracting its metadata, timeline events, "
                "entities, and embeddings. Use when the user corrects or adds details to a note already saved in this thread."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "document_id": {
                        "type": "string",
                        "description": "UUID of the previously saved document to refine in place",
                    },
                    "updated_text": {
                        "type": "string",
                        "description": "Full refined note text combining the original information with the new/corrected details",
                    },
                    "title": {
                        "type": "string",
                        "description": "Optional updated descriptive title",
                    },
                    "doc_date": {
                        "type": "string",
                        "description": "Optional updated date (YYYY-MM-DD)",
                    },
                    "category": {
                        "type": "string",
                        "enum": ["medical", "dental", "pet", "school", "home", "car", "finance", "travel", "general"],
                    },
                    "entities": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                },
                "required": ["document_id", "updated_text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "supersede_document",
            "description": (
                "Mark a newer document as superseding an older replaced record (such as a renewed insurance policy, "
                "a revised quote from the same vendor, a rescheduled flight, or updated dosage instructions) so the "
                "older record is archived from default search while staying available in history. Pass undo=true to "
                "remove a supersede link and restore the older record. ONLY call when the user explicitly confirms "
                "the replacement."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "new_document_id": {
                        "type": "string",
                        "description": "UUID of the newer replacement document (or the document whose supersede link should be cleared when undo=true)",
                    },
                    "old_document_id": {
                        "type": "string",
                        "description": "UUID of the older replaced document to archive from default search (required unless undo=true)",
                    },
                    "undo": {
                        "type": "boolean",
                        "description": "Set true to clear the supersede link on new_document_id and restore the older document to active search",
                    },
                    "force": {
                        "type": "boolean",
                        "description": "Set true only if explicitly replacing an existing supersede link on new_document_id",
                    },
                },
                "required": ["new_document_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "offer_quick_replies",
            "description": (
                "Attach 2 to 5 concise, tappable quick-reply buttons to your clarifying question so the user can pick "
                "an option with one tap (e.g. specific tiers/prices from a quote, matching vehicles/pets, plus 'Save note as-is'). "
                "Call this right before replying with your clarifying question."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "options": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "2 to 5 short concrete reply choices (each under 60 chars)",
                    }
                },
                "required": ["options"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_task",
            "description": (
                "Create an actionable task, reminder, deadline, or open loop (e.g. 'Plan summer trip', "
                "'Call vet Friday', 'Get 2 more roof quotes'). Use this instead of save_note for future actions."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Clear short action title"},
                    "notes": {"type": "string", "description": "Optional context or details"},
                    "checklist": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional sub-steps or checklist items",
                    },
                    "due_at": {"type": "string", "description": "Optional deadline date (YYYY-MM-DD or ISO timestamp)"},
                    "recurrence": {"type": "string", "description": "Optional repeat cadence (e.g. 'weekly', 'monthly', 'every_90_days')"},
                    "priority": {"type": "string", "enum": ["low", "normal", "high"]},
                    "assignee": {"type": "string", "description": "Person responsible (e.g. a household member name or 'Household')"},
                    "visibility": {"type": "string", "description": "Circle scope: 'household', 'parents', or 'private'"},
                    "entities": {"type": "array", "items": {"type": "string"}},
                    "source_document_id": {"type": "string", "description": "Optional linked document UUID"},
                },
                "required": ["title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_tasks",
            "description": "List open, snoozed, or completed tasks/reminders visible to the current user.",
            "parameters": {
                "type": "object",
                "properties": {
                    "status": {"type": "string", "enum": ["open", "snoozed", "done", "active", "all"]},
                    "assignee": {"type": "string", "description": "Optional filter by assignee name"},
                    "limit": {"type": "integer"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_task",
            "description": "Mark a task done, snooze it, or update its due date/assignee/notes by task_id.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string", "description": "UUID of the task"},
                    "status": {"type": "string", "enum": ["open", "snoozed", "done"]},
                    "due_at": {"type": "string", "description": "Updated deadline (YYYY-MM-DD)"},
                    "assignee": {"type": "string"},
                    "notes": {"type": "string"},
                },
                "required": ["task_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_list",
            "description": "Read items on a running list such as Groceries, Costco, or Home Depot.",
            "parameters": {
                "type": "object",
                "properties": {
                    "list_name": {"type": "string", "description": "List name (default 'Groceries')"},
                    "include_checked": {"type": "boolean"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_list_items",
            "description": (
                "Add one or more items to a shopping/running list (Groceries, Costco, Home Depot, etc.). "
                "Always preserve qualifying context (e.g., vehicle/pet/room/brand/model like 'For 2019 Honda Civic') in `notes` or `name`, "
                "and pick an appropriate store section when clear (e.g. 'Auto & Tires', 'Hardware & Home', 'Produce', 'Pantry & Baking', 'Household')."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "list_name": {"type": "string", "description": "Target list name (default 'Groceries')"},
                    "items": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string", "description": "Clear item name (keep distinguishing specifics or pair with `notes`)"},
                                "quantity": {"type": "string", "description": "Optional quantity/count (e.g. '4', '2 bags')"},
                                "section": {
                                    "type": "string",
                                    "description": (
                                        "Optional store section/aisle: 'Auto & Tires', 'Hardware & Home', 'Pharmacy & Personal Care', "
                                        "'Pet Supplies', 'Electronics & Office', 'Produce', 'Dairy & Eggs', 'Meat & Seafood', "
                                        "'Pantry & Baking', 'Bakery', 'Frozen', 'Beverages', 'Household', or 'Other'"
                                    ),
                                },
                                "notes": {
                                    "type": "string",
                                    "description": "Important context, brand, size, or related household entity (e.g. 'For 2019 Honda Civic', '16x25x1 MERV 11')",
                                },
                            },
                            "required": ["name"],
                        },
                    },
                },
                "required": ["items"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_pantry",
            "description": "Check what is in stock, running low, out, or expiring soon in the pantry, fridge, freezer, or backstock.",
            "parameters": {
                "type": "object",
                "properties": {
                    "search": {"type": "string", "description": "Optional item name keyword (e.g. 'bread flour', 'pasta')"},
                    "location": {"type": "string", "enum": ["pantry", "fridge", "freezer", "backstock", "garage", "other", "all"]},
                    "status": {"type": "string", "enum": ["in_stock", "low", "out", "all"]},
                    "expiring_within_days": {"type": "integer", "description": "Optional filter for items expiring within N days"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_pantry",
            "description": (
                "Add or update a pantry/fridge/freezer/backstock item's stock status ('in_stock', 'low', 'out'), "
                "quantity, store, or expiration date (e.g. finished bread flour, low on spaghetti, bought Rana lasagna from Costco expiring Dec 20)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Item name (e.g. 'Bread flour', 'Rana lasagna', 'Raspberries')"},
                    "status": {"type": "string", "enum": ["in_stock", "low", "out"]},
                    "location": {"type": "string", "enum": ["pantry", "fridge", "freezer", "backstock", "garage", "other"]},
                    "quantity_note": {"type": "string", "description": "Optional quantity (e.g. '2 bags', '1 tray')"},
                    "expires_at": {"type": "string", "description": "Optional expiration date (YYYY-MM-DD)"},
                    "source_store": {"type": "string", "description": "Optional store (e.g. 'Costco')"},
                    "notes": {"type": "string"},
                },
                "required": ["name", "status"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_recipes",
            "description": "Search the isolated Kitchen Recipe Vault semantically (never pollutes household search).",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Ingredients, dish name, cuisine, or meal style"},
                    "limit": {"type": "integer"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "adapt_recipe",
            "description": (
                "Apply a family tweak, ingredient substitution, quantity change, or note to an existing Kitchen recipe by document_id. "
                "Updates active ingredients/steps when quantities or ingredients change while preserving original quantities in Family Adaptations & Notes."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "document_id": {"type": "string", "description": "UUID of the recipe document from search_recipes"},
                    "note": {"type": "string", "description": "The tweak or family note (e.g. 'We use 150g whole wheat and 350g all-purpose flour')"},
                },
                "required": ["document_id", "note"],
            },
        },
    },
]


def _build_tuning_block(tuning: dict[str, Any] | None) -> str:
    if not tuning:
        return ""
    lines: list[str] = []
    focus_entities = [e.strip() for e in (tuning.get("focus_entities") or []) if str(e).strip()]
    if focus_entities:
        lines.append(
            f"- Focus specifically on these household entities when searching and answering: {', '.join(focus_entities)}"
        )
    focus_category = (tuning.get("focus_category") or "").strip()
    if focus_category:
        lines.append(f"- Prioritize records in the '{focus_category}' category.")
    style = (tuning.get("style") or "").strip().lower()
    if style:
        lines.append(f"- Response style: {STYLE_INSTRUCTIONS.get(style, style)}")
    note_date = (tuning.get("note_date") or "").strip()
    if note_date:
        lines.append(f"- If saving or updating a note, use doc_date={note_date}.")
    visibility = (tuning.get("visibility") or "").strip().lower()
    if visibility and visibility != "household":
        lines.append(f"- The user selected '{visibility}' visibility circle: if saving a note or task, pass visibility='{visibility}'.")
    if not lines:
        return ""
    return "\n\nActive user steering preferences:\n" + "\n".join(lines)


_LLM_LOCK = threading.Lock()
_LLM_SINGLETON: tuple[tuple[str, str, str], "LLMClient"] | None = None

# Built-in read-only tools safe for concurrent execution within a single model turn (Phase H1).
# Any batch containing a mutating or unknown tool runs strictly sequentially to keep Phase S4
# AgentPolicyEngine taint propagation deterministic.
READ_ONLY_TOOLS: frozenset[str] = frozenset(
    {
        "query_events",
        "hybrid_search",
        "get_document",
        "lookup_entity",
        "list_tasks",
        "get_list",
        "query_pantry",
        "search_recipes",
        "search_kitchen_deals",
    }
)

_READ_ONLY_MCP_PREFIXES: tuple[str, ...] = (
    "get_",
    "list_",
    "search_",
    "read_",
    "query_",
    "lookup_",
    "fetch_",
    "find_",
)

_MAX_TOOL_RESULT_CHARS = 12_000


def _is_read_only_tool(fn_name: str) -> bool:
    if fn_name in READ_ONLY_TOOLS:
        return True
    if "__" in fn_name:
        raw_name = fn_name.rsplit("__", 1)[-1].lower()
        return raw_name.startswith(_READ_ONLY_MCP_PREFIXES)
    return False


def _sort_tools_deterministically(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return deduplicated tool schemas in deterministic sorted order for provider KV prompt caching."""
    by_name: dict[str, dict[str, Any]] = {}
    unnamed: list[dict[str, Any]] = []
    for tool in tools:
        fn = tool.get("function") if isinstance(tool, dict) else None
        name = str(fn.get("name") or "").strip() if isinstance(fn, dict) else ""
        if name:
            by_name[name] = tool
        else:
            unnamed.append(tool)
    return [by_name[k] for k in sorted(by_name.keys())] + unnamed


def _build_chat_system_prompt(
    *,
    allow_capture: bool,
    people_roster: list[dict[str, Any]],
    ref_date: str,
    current_user: str | None,
    tuning: dict[str, Any] | None,
    extra_system_prompt: str,
) -> str:
    """Build a prompt-cache-friendly system prompt: static instructions FIRST, dynamic context LAST."""
    static_parts: list[str] = [ASK_SYSTEM_PROMPT]
    if allow_capture:
        static_parts.append(CONVERSATIONAL_CAPTURE_PROMPT)

    sorted_roster = sorted(
        people_roster,
        key=lambda p: (str(p.get("entity_type") or ""), str(p.get("canonical_name") or "").lower()),
    )
    roster_parts = [
        f"{p['canonical_name']} ({p['entity_type']})" if p.get("entity_type") else p["canonical_name"]
        for p in sorted_roster
    ]
    roster_names = ", ".join(roster_parts) or "(none registered yet)"
    dynamic_lines = [f"Today's date: {ref_date}"]
    if current_user:
        dynamic_lines.append(f"Current user asking: {current_user}")
    dynamic_lines.append(f"Core household directory: {roster_names}")

    tail = "\n".join(dynamic_lines)
    tuning_block = _build_tuning_block(tuning)
    extra_block = f"\n\n{extra_system_prompt.strip()}" if extra_system_prompt.strip() else ""
    return "\n".join(static_parts) + "\n\n" + tail + tuning_block + extra_block


def _compact_tool_payload(result: Any, *, max_chars: int = _MAX_TOOL_RESULT_CHARS) -> str:
    """Serialize a tool result and bound oversized payloads cleanly to avoid context bloat."""
    raw = json.dumps(result, default=str)
    if len(raw) <= max_chars:
        return raw
    if isinstance(result, list) and len(result) > 1:
        trimmed: list[Any] = []
        running = 2
        for item in result:
            encoded = json.dumps(item, default=str)
            if running + len(encoded) + 120 > max_chars and trimmed:
                break
            trimmed.append(item)
            running += len(encoded) + 2
        return json.dumps(
            {
                "items": trimmed,
                "truncated": True,
                "shown_count": len(trimmed),
                "total_count": len(result),
                "hint": "Output was compacted; narrow your query or call get_document on a specific document_id.",
            },
            default=str,
        )
    return json.dumps(
        {
            "truncated_preview": raw[: max_chars - 160],
            "truncated": True,
            "original_chars": len(raw),
            "hint": "Tool output exceeded size budget; refine query parameters if more detail is needed.",
        },
        default=str,
    )


def _execute_tool_calls_batch(
    parsed_calls: list[tuple[str, str, dict[str, Any]]],
    tool_executor: Callable[[str, dict[str, Any]], Any],
    turn_token_map: PIITokenMap,
) -> list[tuple[str, str, dict[str, Any], Any]]:
    """Execute a turn's tool calls — concurrently when all are read-only, sequentially otherwise."""

    def _run_one(call_id: str, fn_name: str, args: dict[str, Any]) -> tuple[str, str, dict[str, Any], Any]:
        exec_args = args if "__" in fn_name else rehydrate_value(args, turn_token_map)
        try:
            res = tool_executor(fn_name, exec_args)
        except Exception as exc:
            logger.warning("Tool %s raised unexpected error: %s", fn_name, exc, exc_info=True)
            res = {
                "error": f"Tool '{fn_name}' failed: {str(exc)[:200]}",
                "hint": "Retry with corrected arguments or answer from other sources.",
            }
        return call_id, fn_name, args, res

    if len(parsed_calls) > 1 and all(_is_read_only_tool(fn_name) for _, fn_name, _ in parsed_calls):
        with ThreadPoolExecutor(max_workers=min(4, len(parsed_calls))) as pool:
            futures = [pool.submit(_run_one, cid, fn, a) for cid, fn, a in parsed_calls]
            return [f.result() for f in futures]

    return [_run_one(cid, fn, a) for cid, fn, a in parsed_calls]


class LLMClient:
    def __init__(self) -> None:
        from app.llm_router import PROVIDER_PRESETS, get_effective_ai_config, get_openai_client

        cfg = get_effective_ai_config()
        preset = PROVIDER_PRESETS.get(cfg.provider, PROVIDER_PRESETS["custom"])
        self.provider = cfg.provider
        self.model = cfg.chat_model
        self.extraction_model = cfg.extraction_model
        self.vision_model = cfg.vision_model
        self.capabilities = cfg.capabilities
        self.enabled = bool(cfg.api_key) or not preset.requires_api_key
        self._client = (
            get_openai_client(
                cfg.base_url,
                cfg.api_key or "ollama",
                timeout=90.0,
                max_retries=2,
            )
            if self.enabled
            else None
        )

    def _create_completion(
        self,
        operation: str,
        *,
        token_map: PIITokenMap | None = None,
        **kwargs: Any,
    ) -> Any:
        from app.llm_router import execute_openai_completion

        assert self._client is not None
        return execute_openai_completion(
            self._client,
            operation=operation,
            token_map=token_map,
            redactor=redact_openai_messages,
            **kwargs,
        )

    def _iter_stream_completion(
        self,
        operation: str,
        *,
        token_map: PIITokenMap | None = None,
        **kwargs: Any,
    ) -> Iterator[Any]:
        assert self._client is not None
        start = time.perf_counter()
        call_kwargs = dict(kwargs)
        call_kwargs["stream"] = True
        call_kwargs.setdefault("stream_options", {"include_usage": True})
        base_url = str(getattr(self._client, "base_url", "") or "")
        # Fail-closed Stage 1 PII tokenization before any outbound streaming LLM call
        active_tmap = token_map
        if "messages" in call_kwargs:
            safe_messages, active_tmap = redact_openai_messages(
                call_kwargs["messages"],
                base_url=base_url,
                token_map=token_map,
                inject_system_note=True,
            )
            call_kwargs["messages"] = safe_messages
        try:
            stream = self._client.chat.completions.create(**call_kwargs)
        except Exception as exc:
            # Fallback for OpenAI-compatible servers that do not accept `stream_options`
            if "stream_options" in call_kwargs and "stream_options" in str(exc).lower():
                call_kwargs.pop("stream_options", None)
                stream = self._client.chat.completions.create(**call_kwargs)
            else:
                elapsed = time.perf_counter() - start
                record_llm_call(
                    model=str(kwargs.get("model") or self.model),
                    operation=operation,
                    status="error",
                    duration_seconds=elapsed,
                )
                raise

        model_used = str(kwargs.get("model") or self.model)
        in_tok = 0
        out_tok = 0
        reason_tok = 0
        status = "ok"
        detok = StreamingPIIDetokenizer(active_tmap)
        try:
            for chunk in stream:
                chunk_model = getattr(chunk, "model", None)
                if chunk_model:
                    model_used = str(chunk_model)
                usage = getattr(chunk, "usage", None)
                if usage is not None:
                    c_in, c_out, c_reason = extract_usage_tokens(usage)
                    in_tok = max(in_tok, c_in)
                    out_tok = max(out_tok, c_out)
                    reason_tok = max(reason_tok, c_reason)
                if active_tmap is not None and active_tmap.has_tokens:
                    for choice in getattr(chunk, "choices", None) or []:
                        delta = getattr(choice, "delta", None)
                        if delta is not None and isinstance(getattr(delta, "content", None), str):
                            delta.content = detok.feed(delta.content)
                yield chunk
            flushed = detok.flush()
            if flushed:
                yield SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            delta=SimpleNamespace(content=flushed, tool_calls=None)
                        )
                    ]
                )
        except Exception:
            status = "error"
            raise
        finally:
            elapsed = time.perf_counter() - start
            record_llm_call(
                model=model_used,
                operation=operation,
                status=status,
                input_tokens=in_tok,
                output_tokens=out_tok,
                reasoning_tokens=reason_tok,
                duration_seconds=elapsed,
            )

    def extract_text_from_media(
        self,
        data: bytes,
        mime_type: str,
        filename: str = "",
    ) -> str:
        """Use multimodal LLM vision (e.g. gemini-3.5-flash) to OCR photos and scanned PDFs."""
        if not self._client:
            raise RuntimeError("LLM_API_KEY is not configured; Vision OCR requires an LLM key.")

        b64 = base64.b64encode(data).decode("ascii")
        data_uri = f"data:{mime_type};base64,{b64}"
        prompt = (
            "Extract and transcribe all readable text and key factual details from this household "
            "photo or scanned document (dates, names, providers, totals, medications/dosages, "
            "model/serial numbers, filter sizes, paint codes/finishes, policy numbers, expirations). "
            "Return clean plain text only—no markdown code fences or commentary."
        )
        if filename:
            prompt += f"\nOriginal filename: {filename}"

        completion = self._create_completion(
            "vision_ocr",
            model=self.vision_model,
            temperature=0.0,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": data_uri}},
                    ],
                }
            ],
        )
        return (completion.choices[0].message.content or "").strip()

    def extract_metadata(
        self,
        raw_text: str,
        people_roster: list[dict[str, Any]],
        reference_date: date | None = None,
        author: str | None = None,
    ) -> ExtractionResult | None:
        if not self._client:
            return None

        ref_date = (reference_date or date.today()).isoformat()
        roster_lines = [
            f"- {p['canonical_name']} (type: {p.get('entity_type') or 'person'}, "
            f"aliases: {', '.join(p.get('aliases') or []) or 'none'}, "
            f"info: {p.get('description') or p.get('relationship') or 'unspecified'})"
            for p in people_roster
        ]
        roster_block = "\n".join(roster_lines) if roster_lines else "(none registered yet)"
        author_line = f"Author (who wrote/saved this note): {author}\n" if author else ""

        if len(raw_text) > 12000:
            doc_excerpt = (
                raw_text[:8000]
                + "\n\n[... middle pages omitted for metadata extraction ...]\n\n"
                + raw_text[-4000:]
            )
        else:
            doc_excerpt = raw_text

        user_prompt = (
            f"Reference date (today): {ref_date}\n"
            f"{author_line}\n"
            f"Core household ontology:\n{roster_block}\n\n"
            f"Document text:\n{doc_excerpt}"
        )

        try:
            completion = self._create_completion(
                "extract_metadata",
                model=self.extraction_model,
                temperature=0.0,
                response_format={"type": "json_object"},
                messages=[
                    {"role": "system", "content": EXTRACTION_SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
            )
            content = completion.choices[0].message.content or "{}"
            return ExtractionResult.model_validate_json(content)
        except Exception:
            logger.exception("LLM metadata extraction failed; falling back to basic ingest")
            return None

    def classify_email_relevance(
        self,
        *,
        sender: str,
        subject: str,
        snippet: str,
    ) -> dict[str, Any]:
        """Strict ~100-token metadata-only household relevance classifier for unlabeled Gmail triage.

        Fails closed (`relevant=False`) on error or uncertainty so Vault stays bloat-free.
        All outbound text is automatically tokenized by `_create_completion` (Phase 5B PII Shield).
        """
        if not self._client:
            return {"relevant": False, "category": "other", "reason": "llm_unavailable"}

        system_prompt = (
            "You triage unlabeled incoming household emails using ONLY From, Subject, and Snippet.\n"
            "Return strict JSON: {\"relevant\": true|false, \"category\": "
            "\"travel\"|\"medical\"|\"school\"|\"bills\"|\"home\"|\"warranty\"|\"finance\"|\"other\", "
            "\"reason\": \"short <=10 word explanation\"}.\n"
            "Be STRICT and default to relevant=false when unsure.\n"
            "Mark relevant=true ONLY for emails containing durable household facts, appointments, or obligations:\n"
            "- Travel itineraries, flight/hotel/car confirmations or schedule changes\n"
            "- Medical, dental, or veterinary appointments, lab/visit summaries, prescriptions\n"
            "- School, daycare, sports, or permission-slip notices and deadlines\n"
            "- Bills, utility statements, insurance policies/claims, HOA, tax, or government notices\n"
            "- Home/vehicle repair quotes, service receipts, contractor schedules, major warranties\n"
            "Mark relevant=false for: marketing, newsletters, coupons, routine package-shipped/delivered pings, "
            "social/forum alerts, generic account login/security alerts, casual short chatter, or ads."
        )
        user_prompt = (
            f"From: {(sender or '')[:200]}\n"
            f"Subject: {(subject or '')[:240]}\n"
            f"Snippet: {(snippet or '')[:420]}"
        )
        try:
            completion = self._create_completion(
                "classify_email_relevance",
                model=self.extraction_model,
                temperature=0.0,
                response_format={"type": "json_object"},
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            )
            raw = (completion.choices[0].message.content or "{}").strip()
            data = json.loads(raw)
            relevant = bool(data.get("relevant") is True)
            cat = str(data.get("category") or "other").strip().lower()[:32]
            if cat not in ("travel", "medical", "school", "bills", "home", "warranty", "finance", "other"):
                cat = "other"
            reason = str(data.get("reason") or "").strip()[:120]
            return {"relevant": relevant, "category": cat, "reason": reason}
        except Exception:
            logger.debug("Email relevance classifier failed; failing closed to ignore", exc_info=True)
            return {"relevant": False, "category": "other", "reason": "classifier_error"}

    def answer_with_tools(
        self,
        question: str,
        tool_executor: Callable[[str, dict[str, Any]], Any],
        people_roster: list[dict[str, Any]],
        reference_date: date | None = None,
        max_rounds: int = 4,
        history: list[dict[str, str]] | None = None,
        tuning: dict[str, Any] | None = None,
        current_user: str | None = None,
        allow_capture: bool = False,
        extra_tools: list[dict[str, Any]] | None = None,
        extra_system_prompt: str = "",
    ) -> tuple[str, list[str]]:
        if not self._client:
            raise RuntimeError(
                "LLM_API_KEY is not configured. Set LLM_API_KEY (or use POST /search for direct retrieval)."
            )

        ref_date = (reference_date or date.today()).isoformat()
        active_tools = _sort_tools_deterministically(
            (RAG_TOOLS + CAPTURE_TOOLS if allow_capture else list(RAG_TOOLS)) + list(extra_tools or [])
        )

        effective_rounds = max(max_rounds, 5) if allow_capture else max_rounds
        if tuning and (tuning.get("deep_search") or (tuning.get("style") or "").lower() == "deep_search"):
            effective_rounds = max(effective_rounds, 6)

        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": _build_chat_system_prompt(
                    allow_capture=allow_capture,
                    people_roster=people_roster,
                    ref_date=ref_date,
                    current_user=current_user,
                    tuning=tuning,
                    extra_system_prompt=extra_system_prompt,
                ),
            }
        ]

        if history:
            for turn in history[-10:]:
                role = turn.get("role")
                content = (turn.get("content") or "").strip()
                if role in ("user", "assistant") and content:
                    messages.append({"role": role, "content": content[:4000]})

        messages.append({"role": "user", "content": question})

        tool_calls_used: list[str] = []
        turn_token_map = PIITokenMap()

        for _ in range(effective_rounds):
            completion = self._create_completion(
                "chat",
                token_map=turn_token_map,
                model=self.model,
                temperature=0.1,
                messages=messages,
                tools=active_tools,
                tool_choice="auto",
            )
            msg = completion.choices[0].message

            if not msg.tool_calls:
                return turn_token_map.rehydrate((msg.content or "").strip()), tool_calls_used

            messages.append(msg.model_dump(exclude_none=True))

            parsed_batch: list[tuple[str, str, dict[str, Any]]] = []
            for tc in msg.tool_calls:
                fn_name = tc.function.name
                try:
                    args = json.loads(tc.function.arguments or "{}")
                except json.JSONDecodeError:
                    args = {}
                tool_calls_used.append(f"{fn_name}({json.dumps(args)})")
                parsed_batch.append((tc.id, fn_name, args))

            for call_id, _fn, _args, result in _execute_tool_calls_batch(parsed_batch, tool_executor, turn_token_map):
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": _compact_tool_payload(result),
                    }
                )

        # Final synthesis turn if tool rounds exhausted: bar further tool calls and force a direct answer
        messages.append(
            {
                "role": "user",
                "content": (
                    "Stop calling tools and respond directly using only the tool results above. "
                    "If no matching records were found, state clearly that there is no record."
                ),
            }
        )
        final = self._create_completion(
            "chat_synthesis",
            token_map=turn_token_map,
            model=self.model,
            temperature=0.1,
            messages=messages,
            tools=active_tools,
            tool_choice="none",
        )
        text = turn_token_map.rehydrate((final.choices[0].message.content or "").strip())
        if not text:
            text = "I searched your family records but could not find any matching record for that question."
        return text, tool_calls_used

    def stream_answer_with_tools(
        self,
        question: str,
        tool_executor: Callable[[str, dict[str, Any]], Any],
        people_roster: list[dict[str, Any]],
        reference_date: date | None = None,
        max_rounds: int = 4,
        history: list[dict[str, str]] | None = None,
        tuning: dict[str, Any] | None = None,
        current_user: str | None = None,
        allow_capture: bool = False,
        extra_tools: list[dict[str, Any]] | None = None,
        extra_tool_labels: dict[str, str] | None = None,
        extra_system_prompt: str = "",
    ) -> Iterator[dict[str, Any]]:
        """Yield live SSE events: `status`, `token`, and terminal `final`."""
        if not self._client:
            raise RuntimeError(
                "LLM_API_KEY is not configured. Set LLM_API_KEY (or use POST /search for direct retrieval)."
            )

        ref_date = (reference_date or date.today()).isoformat()
        active_tools = _sort_tools_deterministically(
            (RAG_TOOLS + CAPTURE_TOOLS if allow_capture else list(RAG_TOOLS)) + list(extra_tools or [])
        )

        effective_rounds = max(max_rounds, 5) if allow_capture else max_rounds
        if tuning and (tuning.get("deep_search") or (tuning.get("style") or "").lower() == "deep_search"):
            effective_rounds = max(effective_rounds, 6)

        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": _build_chat_system_prompt(
                    allow_capture=allow_capture,
                    people_roster=people_roster,
                    ref_date=ref_date,
                    current_user=current_user,
                    tuning=tuning,
                    extra_system_prompt=extra_system_prompt,
                ),
            }
        ]

        if history:
            for turn in history[-10:]:
                role = turn.get("role")
                content = (turn.get("content") or "").strip()
                if role in ("user", "assistant") and content:
                    messages.append({"role": role, "content": content[:4000]})

        messages.append({"role": "user", "content": question})

        tool_calls_used: list[str] = []
        turn_token_map = PIITokenMap()

        for _ in range(effective_rounds):
            stream = self._iter_stream_completion(
                "chat_stream",
                token_map=turn_token_map,
                model=self.model,
                temperature=0.1,
                messages=messages,
                tools=active_tools,
                tool_choice="auto",
            )

            content_parts: list[str] = []
            tc_acc: dict[str, dict[str, Any]] = {}
            tc_order: list[str] = []

            for chunk in stream:
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                if delta.content:
                    content_parts.append(delta.content)
                    yield {"type": "token", "text": delta.content}
                if delta.tool_calls:
                    for pos, tc_delta in enumerate(delta.tool_calls):
                        raw_tc = tc_delta.model_dump(exclude_none=True)
                        if tc_delta.index is not None:
                            key = f"idx:{tc_delta.index}"
                        elif tc_delta.id:
                            key = f"id:{tc_delta.id}"
                        else:
                            key = f"pos:{len(tc_order)}:{pos}"

                        if key not in tc_acc:
                            tc_acc[key] = {
                                "id": "",
                                "type": "function",
                                "function": {"name": "", "arguments": ""},
                            }
                            tc_order.append(key)

                        entry = tc_acc[key]
                        if tc_delta.id:
                            entry["id"] = tc_delta.id
                        if tc_delta.function:
                            if tc_delta.function.name:
                                entry["function"]["name"] += tc_delta.function.name
                            if tc_delta.function.arguments:
                                entry["function"]["arguments"] += tc_delta.function.arguments
                        # Preserve provider-specific fields (e.g. Gemini extra_content.google.thought_signature)
                        for extra_key, extra_val in raw_tc.items():
                            if extra_key not in ("index", "id", "type", "function"):
                                entry[extra_key] = extra_val

            if not tc_order:
                answer = turn_token_map.rehydrate("".join(content_parts).strip())
                yield {"type": "final", "answer": answer, "tool_calls_used": tool_calls_used}
                return

            ordered_tcs = [tc_acc[k] for k in tc_order]
            assistant_msg: dict[str, Any] = {
                "role": "assistant",
                "tool_calls": ordered_tcs,
            }
            if content_parts:
                assistant_msg["content"] = "".join(content_parts)
            messages.append(assistant_msg)

            parsed_batch: list[tuple[str, str, dict[str, Any]]] = []
            for tc in ordered_tcs:
                fn_name = tc["function"]["name"]
                try:
                    args = json.loads(tc["function"]["arguments"] or "{}")
                except json.JSONDecodeError:
                    args = {}
                tool_calls_used.append(f"{fn_name}({json.dumps(args)})")
                yield {
                    "type": "status",
                    "tool": fn_name,
                    "label": friendly_tool_label(fn_name, args, extra_labels=extra_tool_labels),
                }
                call_id = tc["id"] or f"call_{len(tool_calls_used)}"
                parsed_batch.append((call_id, fn_name, args))

            for call_id, _fn, _args, result in _execute_tool_calls_batch(parsed_batch, tool_executor, turn_token_map):
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": _compact_tool_payload(result),
                    }
                )

        # Final synthesis turn if tool rounds exhausted
        yield {"type": "status", "tool": "synthesize", "label": "Writing answer…"}
        messages.append(
            {
                "role": "user",
                "content": (
                    "Stop searching and answer the original question directly using only the tool results above. "
                    "If no matching records were found, state clearly that there is no record."
                ),
            }
        )
        final_stream = self._iter_stream_completion(
            "chat_stream_synthesis",
            token_map=turn_token_map,
            model=self.model,
            temperature=0.1,
            messages=messages,
            tools=active_tools,
            tool_choice="none",
        )
        final_parts: list[str] = []
        for chunk in final_stream:
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if delta.content:
                final_parts.append(delta.content)
                yield {"type": "token", "text": delta.content}

        text = turn_token_map.rehydrate("".join(final_parts).strip())
        if not text:
            text = "I searched your family records but could not find any matching record for that question."
            yield {"type": "token", "text": text}
        yield {"type": "final", "answer": text, "tool_calls_used": tool_calls_used}

    def generate_thread_title(self, question: str, answer: str = "") -> str:
        fallback = " ".join(question.strip().split())
        if len(fallback) > 60:
            fallback = fallback[:57].rstrip() + "..."
        if not self._client:
            return fallback or "New Chat"
        try:
            completion = self._create_completion(
                "thread_title",
                model=self.model,
                temperature=0.2,
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "Generate a crisp 3 to 6 word title for this household assistant conversation. "
                            "Return ONLY the title text, no quotes or trailing punctuation."
                        ),
                    },
                    {
                        "role": "user",
                        "content": f"Question: {question[:300]}\nAnswer: {answer[:300]}",
                    },
                ],
            )
            title = (completion.choices[0].message.content or "").strip().splitlines()[0].strip("\"' .")
            if title:
                return title[:80]
        except Exception:
            logger.debug("Auto-title generation failed; falling back to truncated question", exc_info=True)
        return fallback or "New Chat"

    def extract_recipe_structured(self, raw_text: str) -> dict[str, Any] | None:
        if not self._client or not raw_text.strip():
            return None
        try:
            completion = self._create_completion(
                "recipe_extract",
                model=self.extraction_model,
                temperature=0.1,
                response_format={"type": "json_object"},
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "Extract a clean, fluff-free recipe from the input text. Return ONLY valid JSON:\n"
                            '{"title": "...", "description": "1 sentence or null", "prep_time": "e.g. 15m or null", '
                            '"cook_time": "e.g. 30m or null", "total_time": "e.g. 45m or null", '
                            '"servings": "e.g. 4 or null", "ingredients": ["..."], "instructions": ["..."], '
                            '"tags": ["lowercase-tag"]}'
                        ),
                    },
                    {"role": "user", "content": raw_text[:16000]},
                ],
            )
            content = completion.choices[0].message.content or "{}"
            data = json.loads(content)
            return data if isinstance(data, dict) else None
        except Exception:
            logger.warning("Structured recipe extraction failed", exc_info=True)
            return None

    def apply_recipe_modification(
        self,
        recipe: dict[str, Any],
        note: str,
    ) -> dict[str, Any] | None:
        """Apply a family tweak/comment to a structured recipe, preserving original quantities in a note."""
        if not self._client or not note.strip():
            return None
        recipe_payload = {
            "title": recipe.get("title"),
            "prep_time": recipe.get("prep_time"),
            "cook_time": recipe.get("cook_time"),
            "total_time": recipe.get("total_time"),
            "servings": recipe.get("servings"),
            "ingredients": recipe.get("ingredients") or [],
            "instructions": recipe.get("instructions") or [],
        }
        try:
            completion = self._create_completion(
                "recipe_modify",
                model=self.model,
                temperature=0.0,
                response_format={"type": "json_object"},
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "You update a structured family recipe when the user provides a tweak or comment.\n"
                            "Return ONLY valid JSON with this exact shape:\n"
                            "{\n"
                            '  "mutated": true | false,\n'
                            '  "ingredients": ["...full updated ingredient list..."],\n'
                            '  "instructions": ["...full updated instruction steps..."],\n'
                            '  "prep_time": "string or null",\n'
                            '  "cook_time": "string or null",\n'
                            '  "total_time": "string or null",\n'
                            '  "servings": "string or null",\n'
                            '  "change_summary": "Crisp 1-line summary of the family change/note. If quantities/ingredients were changed, explicitly include the original quantities in parentheses, e.g. \'Flour swap: 150g whole wheat + 350g all-purpose flour (Original: 500g bread flour)\'."\n'
                            "}\n\n"
                            "Rules:\n"
                            "- If the user note specifies an ingredient substitution, split/ratio/quantity change, addition, omission, or time/temperature change:\n"
                            "  1. Set \"mutated\": true.\n"
                            "  2. Update \"ingredients\" directly so the active list reflects the family's version (e.g., replace 500g bread flour with two lines: '150g whole wheat flour' and '350g all-purpose flour').\n"
                            "  3. Update any step in \"instructions\" ONLY if it explicitly mentions the replaced ingredient/quantity/temp/time.\n"
                            "  4. In \"change_summary\", ALWAYS state what the original recipe called for so nothing is lost.\n"
                            "- If the user note is purely commentary, serving suggestions, or praise (e.g. 'Great with a side salad', 'Kids loved this'):\n"
                            "  1. Set \"mutated\": false.\n"
                            "  2. Return the exact unchanged \"ingredients\" and \"instructions\".\n"
                            "  3. Put the cleaned family note in \"change_summary\"."
                        ),
                    },
                    {
                        "role": "user",
                        "content": (
                            f"Current recipe JSON:\n{json.dumps(recipe_payload, ensure_ascii=False)}\n\n"
                            f"User family tweak / comment:\n{note.strip()}"
                        ),
                    },
                ],
            )
            content = completion.choices[0].message.content or "{}"
            data = json.loads(content)
            return data if isinstance(data, dict) else None
        except Exception:
            logger.warning("Recipe modification pass failed; falling back to plain family note", exc_info=True)
            return None


def get_llm_client() -> LLMClient:
    """Return a cached thread-safe LLMClient singleton (auto-refreshes if AI provider config changes)."""
    global _LLM_SINGLETON
    from app.llm_router import get_effective_ai_config

    cfg = get_effective_ai_config()
    key = (cfg.base_url, cfg.api_key, f"{cfg.chat_model}|{cfg.extraction_model}|{cfg.vision_model}")
    with _LLM_LOCK:
        if _LLM_SINGLETON is None or _LLM_SINGLETON[0] != key:
            _LLM_SINGLETON = (key, LLMClient())
        return _LLM_SINGLETON[1]
