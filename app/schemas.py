from datetime import date, datetime
from typing import Any, Literal
from urllib.parse import urlparse
from uuid import UUID

from pydantic import BaseModel, Field, field_validator


def _validate_http_url(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ValueError("URL must be a valid http:// or https:// address.")
    return cleaned

EntityType = Literal[
    "person",
    "pet",
    "vehicle",
    "asset",
    "provider",
    "place",
    "policy",
    "concept",
]

VisibilityScope = str
DocumentDomain = str


class PersonCreate(BaseModel):
    canonical_name: str = Field(..., min_length=1, max_length=100)
    aliases: list[str] = Field(default_factory=list)
    relationship: str | None = None
    birth_date: date | None = None
    notes: str | None = None


class PersonOut(PersonCreate):
    id: UUID
    created_at: datetime
    updated_at: datetime


class EntityCreate(BaseModel):
    entity_type: EntityType
    canonical_name: str = Field(..., min_length=1, max_length=150)
    aliases: list[str] = Field(default_factory=list)
    description: str | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)
    is_core: bool = False
    visibility: VisibilityScope = "household"
    domain: DocumentDomain = "household"


class EntityUpdate(BaseModel):
    entity_type: EntityType | None = None
    canonical_name: str | None = Field(default=None, min_length=1, max_length=150)
    aliases: list[str] | None = None
    description: str | None = None
    attributes: dict[str, Any] | None = None
    is_core: bool | None = None
    visibility: VisibilityScope | None = None
    domain: DocumentDomain | None = None


class EntityMergeRequest(BaseModel):
    target_id: UUID


class EntityOut(BaseModel):
    id: UUID
    entity_type: EntityType
    canonical_name: str
    aliases: list[str] = Field(default_factory=list)
    description: str | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)
    is_core: bool = False
    visibility: VisibilityScope = "household"
    domain: DocumentDomain = "household"
    owner_user: str | None = None
    created_at: datetime
    updated_at: datetime


class ExtractedEvent(BaseModel):
    event_date: date
    date_precision: Literal["day", "month", "year"] = "day"
    people: list[str] = Field(default_factory=list)
    entities: list[str] = Field(default_factory=list)
    category: str = "general"
    title: str
    provider_or_location: str | None = None
    details: str | None = None


class DiscoveredEntity(BaseModel):
    entity_type: EntityType
    canonical_name: str = Field(..., min_length=1, max_length=150)
    aliases: list[str] = Field(default_factory=list)
    description: str | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)


class ExtractionResult(BaseModel):
    title: str | None = None
    summary: str | None = None
    doc_date: date | None = None
    category: str = "general"
    people: list[str] = Field(default_factory=list)
    entities: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    events: list[ExtractedEvent] = Field(default_factory=list)
    discovered_entities: list[DiscoveredEntity] = Field(default_factory=list)


class NoteIngestRequest(BaseModel):
    text: str = Field(..., min_length=1)
    title: str | None = None
    doc_date: datetime | None = None
    ingested_by: str | None = None
    category: str | None = None
    people: list[str] = Field(default_factory=list)
    entities: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    visibility: VisibilityScope = "household"
    domain: DocumentDomain = "household"
    owner_user: str | None = None
    external_source: str | None = None
    external_id: str | None = None
    external_url: str | None = None
    parent_document_id: UUID | None = None
    supersedes_document_id: UUID | None = None

    @field_validator("external_url")
    @classmethod
    def validate_external_url(cls, v: str | None) -> str | None:
        return _validate_http_url(v)


class IngestResponse(BaseModel):
    document_id: UUID
    deduplicated: bool = False
    updated: bool = False
    status: str = "processed"
    error_message: str | None = None
    progress_stage: str | None = None
    progress_detail: dict[str, Any] = Field(default_factory=dict)
    visibility: VisibilityScope = "household"
    domain: DocumentDomain = "household"
    owner_user: str | None = None
    external_source: str | None = None
    external_id: str | None = None
    external_url: str | None = None
    parent_document_id: UUID | None = None
    title: str | None = None
    summary: str | None = None
    category: str | None = None
    people: list[str] = Field(default_factory=list)
    entities: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    chunks_created: int = 0
    events_created: int = 0
    events: list[dict[str, Any]] = Field(default_factory=list)
    derived_entities: list[dict[str, Any]] = Field(default_factory=list)
    s3_key: str | None = None


class DocumentRefineRequest(BaseModel):
    text: str = Field(..., min_length=1)
    title: str | None = None
    doc_date: datetime | None = None
    category: str | None = None
    entities: list[str] | None = None
    metadata: dict[str, Any] | None = None


class PaperlessWebhookRequest(BaseModel):
    paperless_id: int = Field(..., ge=1)
    title: str | None = None
    content: str | None = None
    created: datetime | None = None
    correspondent: str | None = None
    document_type: str | None = None
    tags: list[str] = Field(default_factory=list)
    paperless_url: str | None = None
    original_filename: str | None = None

    @field_validator("paperless_url")
    @classmethod
    def validate_paperless_url(cls, v: str | None) -> str | None:
        return _validate_http_url(v)


class DocumentUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    summary: str | None = None
    doc_date: datetime | None = None
    category: str | None = None
    people: list[str] | None = None
    entities: list[str] | None = None
    tags: list[str] | None = None
    metadata: dict[str, Any] | None = None
    visibility: VisibilityScope | None = None
    domain: DocumentDomain | None = None


class EventUpdate(BaseModel):
    event_date: date | None = None
    date_precision: Literal["day", "month", "year"] | None = None
    people: list[str] | None = None
    entities: list[str] | None = None
    category: str | None = None
    title: str | None = Field(default=None, min_length=1, max_length=300)
    provider_or_location: str | None = None
    details: str | None = None
    metadata: dict[str, Any] | None = None


class SearchRequest(BaseModel):
    query: str = Field(..., min_length=1)
    person: str | None = None
    entity: str | None = None
    category: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    domain: DocumentDomain | None = None
    limit: int = Field(default=8, ge=1, le=25)


class ChatTuning(BaseModel):
    focus_entities: list[str] = Field(default_factory=list)
    focus_category: str | None = None
    style: str | None = None
    deep_search: bool = False
    note_date: str | None = None
    visibility: VisibilityScope | None = None
    domain: DocumentDomain | None = None


class AskRequest(BaseModel):
    question: str = Field(..., min_length=1)
    tuning: ChatTuning | None = None


class AskResponse(BaseModel):
    answer: str
    sources: list[dict[str, Any]] = Field(default_factory=list)
    tool_calls_used: list[str] = Field(default_factory=list)


class ChatThreadCreate(BaseModel):
    title: str = Field(default="New Chat", min_length=1, max_length=200)
    tuning_context: dict[str, Any] = Field(default_factory=dict)
    is_shared: bool = False


class ChatThreadUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    tuning_context: dict[str, Any] | None = None
    is_shared: bool | None = None
    archived: bool | None = None


class ChatThreadOut(BaseModel):
    id: UUID
    owner_user: str
    title: str
    tuning_context: dict[str, Any] = Field(default_factory=dict)
    is_shared: bool = False
    archived: bool = False
    created_at: datetime
    updated_at: datetime
    message_count: int = 0


class ChatMessageCreate(BaseModel):
    content: str = Field(..., min_length=1)
    tuning: ChatTuning | None = None


class ChatMessageOut(BaseModel):
    id: UUID
    thread_id: UUID
    role: Literal["user", "assistant", "system"]
    content: str
    sources: list[dict[str, Any]] = Field(default_factory=list)
    tool_calls: list[Any] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class ChatThreadDetailOut(ChatThreadOut):
    messages: list[ChatMessageOut] = Field(default_factory=list)


class ChatTurnResponse(BaseModel):
    thread: ChatThreadOut
    user_message: ChatMessageOut
    assistant_message: ChatMessageOut


class ConfigResponse(BaseModel):
    app_env: str
    household_name: str = "Krakari"
    profiles: list[str]
    current_user: str
    current_user_circles: list[str] = Field(default_factory=lambda: ["household"])
    is_admin: bool = False
    available_circles: list[str] = Field(default_factory=lambda: ["household", "parents", "private"])
    domain_policies: dict[str, dict[str, Any]] = Field(default_factory=dict)
    auth_mode: Literal["local", "proxy", "builtin", "cloudflare"] = "local"
    needs_setup: bool = False
    logout_url: str | None = None
    embedding_model: str
    llm_configured: bool
    llm_model: str | None
    s3_configured: bool
    storage_backend: str = "local"
    features: dict[str, bool]


class InsightsResponse(BaseModel):
    upcoming: list[dict[str, Any]] = Field(default_factory=list)
    recent_events: list[dict[str, Any]] = Field(default_factory=list)
    suggested_prompts: list[dict[str, Any]] = Field(default_factory=list)
    open_tasks: list[dict[str, Any]] = Field(default_factory=list)
    expiring_pantry: list[dict[str, Any]] = Field(default_factory=list)
    calendar_today: list[dict[str, Any]] = Field(default_factory=list)
    briefing: dict[str, Any] = Field(default_factory=dict)


# =============================================================================
# Phase 2B — Configurable Household Circles & Tasks / Open Loops
# =============================================================================
class HouseholdMemberUpsert(BaseModel):
    username: str = Field(..., min_length=2, max_length=32)
    display_name: str = Field(..., min_length=1, max_length=80)
    circles: list[str] = Field(default_factory=lambda: ["household"])
    is_admin: bool = False
    active: bool = True


class HouseholdConfigUpdate(BaseModel):
    circles: list[str] | None = None
    domain_policies: dict[str, dict[str, Any]] | None = None


class HouseholdProfileUpdate(BaseModel):
    household_name: str | None = Field(default=None, max_length=80)
    ai_instructions: str | None = Field(default=None, max_length=2000)
    default_shopping_lists: list[str] | None = None
    pantry_locations: list[str] | None = None


class TaskChecklistItem(BaseModel):
    text: str = Field(..., min_length=1, max_length=300)
    done: bool = False


TaskStatus = Literal["open", "snoozed", "done"]
TaskPriority = Literal["low", "normal", "high"]


class TaskCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=300)
    notes: str | None = None
    checklist: list[TaskChecklistItem] = Field(default_factory=list)
    priority: TaskPriority = "normal"
    due_at: datetime | None = None
    remind_at: datetime | None = None
    recurrence: str | None = Field(default=None, max_length=80)
    assignee: str | None = None
    visibility: VisibilityScope = "household"
    entities: list[str] = Field(default_factory=list)
    source_document_id: UUID | None = None
    source_thread_id: UUID | None = None


class TaskUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    notes: str | None = None
    checklist: list[TaskChecklistItem] | None = None
    status: TaskStatus | None = None
    priority: TaskPriority | None = None
    due_at: datetime | None = None
    clear_due_at: bool = False
    remind_at: datetime | None = None
    snoozed_until: datetime | None = None
    recurrence: str | None = Field(default=None, max_length=80)
    assignee: str | None = None
    visibility: VisibilityScope | None = None
    entities: list[str] | None = None


class TaskOut(BaseModel):
    id: UUID
    title: str
    notes: str | None = None
    checklist: list[dict[str, Any]] = Field(default_factory=list)
    status: TaskStatus
    priority: TaskPriority
    due_at: datetime | None = None
    remind_at: datetime | None = None
    snoozed_until: datetime | None = None
    recurrence: str | None = None
    assignee: str
    visibility: VisibilityScope
    owner_user: str
    entities: list[str] = Field(default_factory=list)
    source_document_id: UUID | None = None
    source_thread_id: UUID | None = None
    notified_at: datetime | None = None
    completed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


# =============================================================================
# Phase 2C — Kitchen: Running Lists, Pantry/Backstock & Recipes
# =============================================================================
ListType = Literal["shopping", "packing", "general"]
PantryLocation = Literal["pantry", "fridge", "freezer", "backstock", "garage", "other"]
PantryStatus = Literal["in_stock", "low", "out"]


class ListCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    list_type: ListType = "shopping"
    visibility: VisibilityScope = "household"
    icon: str | None = None


class ListUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    list_type: ListType | None = None
    visibility: VisibilityScope | None = None
    icon: str | None = None
    archived: bool | None = None


class InlineObjectLinkInput(BaseModel):
    target_type: str = Field(..., min_length=2, max_length=40)
    target_id: UUID
    relation: str = Field(default="related_to", min_length=2, max_length=60)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ListItemInput(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    quantity: str | None = Field(default=None, max_length=80)
    section: str | None = Field(default=None, max_length=60)
    notes: str | None = Field(default=None, max_length=300)
    source_recipe_id: UUID | None = None
    links: list[InlineObjectLinkInput] = Field(default_factory=list)


class ListItemsBatchCreate(BaseModel):
    items: list[ListItemInput] = Field(..., min_length=1, max_length=60)


class ListItemUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    quantity: str | None = Field(default=None, max_length=80)
    section: str | None = Field(default=None, max_length=60)
    checked: bool | None = None
    notes: str | None = Field(default=None, max_length=300)


class PantryItemCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=160)
    location: PantryLocation = "pantry"
    status: PantryStatus = "in_stock"
    quantity_note: str | None = Field(default=None, max_length=120)
    expires_at: date | None = None
    purchased_at: date | None = None
    source_store: str | None = Field(default=None, max_length=100)
    notes: str | None = Field(default=None, max_length=500)
    visibility: VisibilityScope = "household"


class PantryItemUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    location: PantryLocation | None = None
    status: PantryStatus | None = None
    quantity_note: str | None = Field(default=None, max_length=120)
    expires_at: date | None = None
    clear_expires_at: bool = False
    purchased_at: date | None = None
    source_store: str | None = Field(default=None, max_length=100)
    notes: str | None = Field(default=None, max_length=500)
    visibility: VisibilityScope | None = None


class RecipeUrlImportRequest(BaseModel):
    url: str = Field(..., min_length=8, max_length=2000)
    title: str | None = None
    notes: str | None = None
    apply_notes: bool = True
    tags: list[str] = Field(default_factory=list)
    visibility: VisibilityScope = "household"

    @field_validator("url")
    @classmethod
    def validate_recipe_url(cls, v: str) -> str:
        validated = _validate_http_url(v)
        if not validated:
            raise ValueError("Recipe URL is required.")
        return validated


class RecipeAdaptRequest(BaseModel):
    note: str = Field(..., min_length=2, max_length=2000)
    apply_to_recipe: bool = True


class RecipeNoteCreate(BaseModel):
    title: str | None = None
    text: str = Field(..., min_length=5)
    tags: list[str] = Field(default_factory=list)
    visibility: VisibilityScope = "household"


# =============================================================================
# Phase 2D — Generic MCP Client & Pending Action Confirmations
# =============================================================================
MCPActionStatus = Literal["pending", "executed", "cancelled", "failed", "expired"]


class MCPPendingActionOut(BaseModel):
    id: UUID
    thread_id: UUID | None = None
    owner_user: str
    server_name: str
    server_label: str | None = None
    tool_name: str
    namespaced_tool: str
    summary: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    status: MCPActionStatus
    result_payload: Any = None
    error_message: str | None = None
    expires_at: datetime | None = None
    decided_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
