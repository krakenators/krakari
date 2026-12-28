export type EntityType =
	| 'person'
	| 'pet'
	| 'vehicle'
	| 'asset'
	| 'provider'
	| 'place'
	| 'policy'
	| 'concept';

export type UiAuthMode = 'local' | 'proxy' | 'builtin' | 'cloudflare';

export interface AppConfig {
	app_env: string;
	household_name?: string;
	profiles: string[];
	current_user: string;
	current_user_circles?: string[];
	is_admin?: boolean;
	available_circles?: string[];
	domain_policies?: Record<string, { default_visibility: string; allowed_circles: string[] }>;
	auth_mode?: UiAuthMode;
	needs_setup?: boolean;
	logout_url?: string | null;
	embedding_model: string;
	llm_configured: boolean;
	llm_model: string | null;
	s3_configured: boolean;
	storage_backend?: string;
	features: Record<string, boolean>;
}

export interface AuthStatus {
	auth_mode: UiAuthMode;
	household_name: string;
	needs_setup: boolean;
	authenticated: boolean;
	current_user: string | null;
}

export interface EntityItem {
	id: string;
	entity_type: EntityType;
	canonical_name: string;
	aliases: string[];
	description: string | null;
	attributes: Record<string, unknown>;
	is_core: boolean;
	created_at: string;
	updated_at: string;
}

export interface EventRecord {
	id: string;
	document_id: string | null;
	event_date: string;
	date_precision: 'day' | 'month' | 'year';
	people: string[];
	entities: string[];
	category: string;
	title: string;
	provider_or_location: string | null;
	details: string | null;
	document_title?: string | null;
	s3_key?: string | null;
	file_url?: string | null;
	visibility?: VisibilityScope;
}

export type VisibilityScope = string;

export interface ProgressDetail {
	message?: string;
	done?: number;
	total?: number;
	percent?: number;
	attempt?: number;
	max_attempts?: number;
}

export interface DocumentSummary {
	id: string;
	source_type: string;
	title: string | null;
	summary: string | null;
	category: string | null;
	people: string[];
	entities: string[];
	tags: string[];
	doc_date: string | null;
	ingested_at: string;
	ingested_by?: string | null;
	s3_key?: string | null;
	mime_type?: string | null;
	file_url?: string | null;
	status: string;
	progress_stage?: string | null;
	progress_detail?: ProgressDetail;
	visibility?: VisibilityScope;
	domain?: string;
	owner_user?: string | null;
	external_source?: string | null;
	external_id?: string | null;
	external_url?: string | null;
	parent_document_id?: string | null;
	supersedes_document_id?: string | null;
	is_superseded?: boolean;
}

export interface DocumentSupersedingRef {
	document_id: string;
	title: string | null;
	ingested_at: string;
}

export interface DocumentDetail extends DocumentSummary {
	raw_text: string;
	error_message?: string | null;
	s3_bucket?: string | null;
	metadata: Record<string, unknown>;
	download_url?: string | null;
	events: EventRecord[];
	superseded_by?: DocumentSupersedingRef | null;
}

export interface ChatTuning {
	focus_entities?: string[];
	focus_category?: string | null;
	style?: string | null;
	deep_search?: boolean;
	note_date?: string | null;
	visibility?: VisibilityScope | null;
}

export interface MessageSource {
	document_id: string;
	title?: string | null;
	doc_date?: string | null;
	event_date?: string | null;
	s3_key?: string | null;
	file_url?: string | null;
	download_url?: string | null;
	domain?: string | null;
}

export interface ChatThread {
	id: string;
	owner_user: string;
	title: string;
	tuning_context: Record<string, unknown>;
	is_shared: boolean;
	archived: boolean;
	created_at: string;
	updated_at: string;
	message_count: number;
}

export interface ChatMessage {
	id: string;
	thread_id: string;
	role: 'user' | 'assistant' | 'system';
	content: string;
	sources: MessageSource[];
	tool_calls: string[];
	metadata: Record<string, unknown>;
	created_at: string;
}

export interface ChatThreadDetail extends ChatThread {
	messages: ChatMessage[];
}

export interface ChatTurnResponse {
	thread: ChatThread;
	user_message: ChatMessage;
	assistant_message: ChatMessage;
}

export interface DerivedEntityResult extends EntityItem {
	action: 'created' | 'updated';
}

export interface IngestResponse {
	document_id: string;
	deduplicated: boolean;
	updated?: boolean;
	deleted?: boolean;
	status?: string;
	error_message?: string | null;
	progress_stage?: string | null;
	progress_detail?: ProgressDetail;
	visibility?: VisibilityScope;
	domain?: string;
	owner_user?: string | null;
	external_source?: string | null;
	external_id?: string | null;
	external_url?: string | null;
	title: string | null;
	summary: string | null;
	category: string | null;
	people: string[];
	entities: string[];
	tags: string[];
	chunks_created: number;
	events_created: number;
	events: EventRecord[];
	derived_entities?: DerivedEntityResult[];
	s3_key: string | null;
}

export interface UpcomingInsight {
	kind: 'upcoming_event' | 'birthday' | 'expiring' | 'recurring';
	title: string;
	subtitle: string;
	due_date?: string | null;
	days_until?: number | null;
	entity?: string | null;
	document_id?: string | null;
	event_id?: string | null;
	entity_id?: string | null;
}

export interface SuggestedPrompt {
	label: string;
	prompt: string;
	entity?: string | null;
	category?: string | null;
}

export interface CalendarEventBrief {
	title: string;
	start: string;
	end?: string | null;
	all_day?: boolean;
	location?: string | null;
	source?: string | null;
	account_email?: string | null;
	html_link?: string | null;
	email_url?: string | null;
	has_direct_email?: boolean;
	email_query?: string | null;
	message_id?: string | null;
}

export type GmailSyncMode = 'label_and_review' | 'label_and_auto' | 'label_only';

export interface GmailSyncSuggestion {
	id: string;
	connector_id?: string | null;
	owner_user: string;
	visibility: string;
	account_email?: string | null;
	account_label?: string | null;
	message_id: string;
	thread_id?: string | null;
	external_url?: string | null;
	sender: string;
	subject: string;
	message_date: string;
	snippet: string;
	triage_category: string;
	triage_reason: string;
	status: string;
	created_at?: string | null;
}

export interface GmailAttachmentBrief {
	filename: string;
	mime_type: string;
	size: number;
}

export interface GmailMessageSummary {
	message_id: string;
	thread_id: string;
	subject: string;
	from: string;
	to?: string;
	date: string;
	snippet: string;
	gmail_url: string;
	account_email?: string | null;
	account_scope?: string;
	account_label?: string;
}

export interface GmailMessageDetail extends GmailMessageSummary {
	body_text: string;
	attachments?: GmailAttachmentBrief[];
}

export interface GmailLookupResponse {
	ok: boolean;
	query_used?: string;
	account_email?: string | null;
	matches: GmailMessageSummary[];
	active_message: GmailMessageDetail | null;
	error?: string;
}

export interface InsightsData {
	upcoming: UpcomingInsight[];
	recent_events: EventRecord[];
	suggested_prompts: SuggestedPrompt[];
	open_tasks?: TaskItem[];
	expiring_pantry?: PantryItem[];
	calendar_today?: CalendarEventBrief[];
	gmail_suggestions?: GmailSyncSuggestion[];
	briefing?: {
		user?: string;
		headline?: string;
		counts?: {
			calendar_today?: number;
			open_tasks?: number;
			expiring_pantry?: number;
			upcoming_events?: number;
		};
	};
}

export interface HouseholdMember {
	username: string;
	display_name: string;
	circles: string[];
	is_admin: boolean;
	active: boolean;
}

export interface HouseholdProfile {
	household_name: string;
	ai_instructions: string;
	default_shopping_lists: string[];
	pantry_locations: string[];
}

export interface HouseholdConfig {
	circles: string[];
	domain_policies: Record<string, { default_visibility: string; allowed_circles: string[] }>;
	members: HouseholdMember[];
	profile?: HouseholdProfile;
	current_user?: string;
	current_user_circles?: string[];
	is_admin?: boolean;
}

export interface TaskChecklistItem {
	text: string;
	done: boolean;
}

export interface TaskItem {
	id: string;
	title: string;
	notes: string | null;
	checklist: TaskChecklistItem[];
	status: 'open' | 'snoozed' | 'done';
	priority: 'low' | 'normal' | 'high';
	due_at: string | null;
	remind_at: string | null;
	snoozed_until: string | null;
	recurrence: string | null;
	assignee: string;
	visibility: VisibilityScope;
	owner_user: string;
	entities: string[];
	source_document_id: string | null;
	source_thread_id: string | null;
	completed_at: string | null;
	created_at: string;
	updated_at: string;
	deleted?: boolean;
}

export interface HouseholdList {
	id: string;
	name: string;
	slug: string;
	list_type: 'shopping' | 'packing' | 'general';
	visibility: VisibilityScope;
	owner_user: string;
	icon: string | null;
	archived: boolean;
	unchecked_count: number;
	total_count: number;
	created_at: string;
	updated_at: string;
}

export interface InlineObjectLinkInput {
	target_type: string;
	target_id: string;
	relation?: string;
	metadata?: Record<string, unknown>;
}

export interface ResolvedObjectLink {
	id: string;
	relation: string;
	direction: 'outgoing' | 'incoming';
	target_type: string;
	target_id: string;
	label: string;
	sublabel?: string | null;
	is_expired?: boolean;
	href?: string | null;
	metadata?: Record<string, unknown>;
	preview?: Record<string, any>;
}

export interface ListItem {
	id: string;
	list_id: string;
	name: string;
	quantity: string | null;
	section: string;
	checked: boolean;
	notes: string | null;
	added_by: string | null;
	source_recipe_id: string | null;
	links?: ResolvedObjectLink[];
	created_at: string;
	updated_at: string;
}

export type PantryLocation = 'pantry' | 'fridge' | 'freezer' | 'backstock' | 'garage' | 'other';
export type PantryStatus = 'in_stock' | 'low' | 'out';

export interface PantryItem {
	id: string;
	name: string;
	location: PantryLocation;
	status: PantryStatus;
	quantity_note: string | null;
	expires_at: string | null;
	days_until_expiry: number | null;
	purchased_at: string | null;
	source_store: string | null;
	notes: string | null;
	visibility: VisibilityScope;
	owner_user: string;
	updated_by: string | null;
	created_at: string;
	updated_at: string;
}

export interface RecipeSummary {
	id: string;
	source_type: string;
	title: string | null;
	summary: string | null;
	raw_text: string;
	category: string | null;
	tags: string[];
	metadata: Record<string, unknown>;
	s3_key: string | null;
	file_url?: string | null;
	visibility: VisibilityScope;
	domain: string;
	owner_user: string | null;
	external_url: string | null;
	status: string;
	progress_stage?: string | null;
	progress_detail?: ProgressDetail | null;
	error_message?: string | null;
	ingredients: string[];
	ingested_at: string;
	updated_at: string;
}

export interface SearchChunkHit {
	document_id: string;
	title: string | null;
	doc_date: string | null;
	ingested_at: string;
	source_type: string;
	category: string | null;
	people: string[];
	entities: string[];
	tags: string[];
	s3_key: string | null;
	chunk_index: number;
	content: string;
	rrf_score: number;
	cosine_similarity: number | null;
}

export interface HybridSearchResponse {
	events: EventRecord[];
	chunks: SearchChunkHit[];
}

export interface QueueActivityItem {
	id: string;
	title: string | null;
	source_type: string;
	category: string | null;
	status: string;
	progress_stage: string | null;
	progress_detail: ProgressDetail;
	error_message: string | null;
	visibility: VisibilityScope;
	owner_user: string | null;
	ingested_at: string;
	updated_at: string;
	original_filename?: string | null;
}

export interface QueueActivityResponse {
	active: QueueActivityItem[];
	recent: QueueActivityItem[];
}

export interface MCPToolSummary {
	name: string;
	namespaced_name: string;
	requires_confirmation: boolean;
	description: string;
}

export interface MCPServerStatus {
	name: string;
	display_name: string;
	transport: 'streamable_http' | 'sse';
	scope: 'household' | 'personal' | 'circle';
	owner_user: string | null;
	allowed_circles: string[];
	capabilities: string[];
	user_email: string | null;
	enabled: boolean;
	accessible_to_me: boolean;
	status: 'connected' | 'offline' | 'error' | 'disabled' | 'uninitialized';
	tool_count: number;
	read_tool_count: number;
	confirm_tool_count: number;
	tools: MCPToolSummary[];
	last_checked_at: string | null;
	last_error: string | null;
}

export type MCPActionStatus = 'pending' | 'executed' | 'cancelled' | 'failed' | 'expired';

export interface MCPPendingAction {
	id: string;
	thread_id: string | null;
	owner_user: string;
	server_name: string;
	server_label: string | null;
	tool_name: string;
	namespaced_tool: string;
	summary: string;
	arguments: Record<string, unknown>;
	status: MCPActionStatus;
	result_payload?: Record<string, unknown> | null;
	error_message?: string | null;
	expires_at?: string | null;
	decided_at?: string | null;
	created_at: string;
	updated_at: string;
}

export interface PlannedMealIngredient {
	name: string;
	quantity?: string | null;
	section?: string | null;
	notes?: string | null;
	deal_id?: string | null;
	deal_store?: string | null;
	deal_price?: string | null;
	deal_valid_until?: string | null;
}

export interface PlannedMeal {
	title: string;
	description: string;
	prep_time?: string | null;
	uses_deals?: string[];
	uses_pantry?: string[];
	saved_recipe_id?: string | null;
	saved_recipe_title?: string | null;
	recipe_url?: string | null;
	recipe_source?: string | null;
	missing_ingredients?: PlannedMealIngredient[];
}

export interface MealPlanData {
	summary: string;
	meals: PlannedMeal[];
	active_deal_count?: number;
	expiring_pantry_count?: number;
	web_search_used?: boolean;
	web_sources?: Array<{ title?: string; url?: string; domain?: string }>;
}

export interface EntityDossier {
	entity: EntityItem;
	tasks: TaskItem[];
	list_items: Array<ListItem & { list_name?: string }>;
	events: EventRecord[];
	documents: DocumentSummary[];
}

export interface PIIShieldCategoryMeta {
	id: string;
	label: string;
	description: string;
	tokens: string[];
	default_enabled: boolean;
}

export interface PIIShieldConfig {
	enabled: boolean;
	privacy_policy: string;
	categories: Record<string, boolean>;
	custom_terms: string[];
	source: 'database' | 'default';
	catalog: PIIShieldCategoryMeta[];
}
