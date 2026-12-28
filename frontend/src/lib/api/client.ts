import type {
	AppConfig,
	AuthStatus,
	ChatMessage,
	ChatThread,
	ChatThreadDetail,
	ChatTuning,
	ChatTurnResponse,
	DocumentDetail,
	DocumentSummary,
	EntityDossier,
	EntityItem,
	EntityType,
	EventRecord,
	GmailLookupResponse,
	GmailMessageDetail,
	GmailSyncSuggestion,
	HouseholdConfig,
	HouseholdList,
	HouseholdMember,
	HouseholdProfile,
	HybridSearchResponse,
	IngestResponse,
	InlineObjectLinkInput,
	InsightsData,
	ListItem,
	MCPPendingAction,
	MCPServerStatus,
	PantryItem,
	PantryLocation,
	PantryStatus,
	PIIShieldConfig,
	QueueActivityResponse,
	RecipeSummary,
	ResolvedObjectLink,
	UiAuthMode,
	TaskChecklistItem,
	TaskItem,
	VisibilityScope
} from './types';

export interface StreamTurnCallbacks {
	onUserMessage?: (msg: ChatMessage) => void;
	onStatus?: (status: { tool: string; label: string }) => void;
	onToken?: (text: string) => void;
	onDone?: (turn: ChatTurnResponse) => void;
	onError?: (detail: string) => void;
}

let activeUserResolver: () => string = () => 'Admin';
let authModeResolver: () => UiAuthMode = () => 'local';

export function setActiveUserResolver(resolver: () => string): void {
	activeUserResolver = resolver;
}

export function setAuthModeResolver(resolver: () => UiAuthMode): void {
	authModeResolver = resolver;
}

function formatErrorDetail(errBody: unknown, fallback: string): string {
	if (!errBody || typeof errBody !== 'object') return fallback;
	const detail = (errBody as { detail?: unknown }).detail;
	if (typeof detail === 'string' && detail.trim()) {
		return detail;
	}
	if (Array.isArray(detail) && detail.length > 0) {
		const parts = detail
			.map((item) => {
				if (typeof item === 'string') return item;
				if (item && typeof item === 'object') {
					const obj = item as { msg?: unknown; loc?: unknown };
					const msg = typeof obj.msg === 'string' ? obj.msg : '';
					const loc = Array.isArray(obj.loc)
						? obj.loc
								.filter((p) => p !== 'body')
								.map(String)
								.join('.')
						: '';
					return loc && msg ? `${loc}: ${msg}` : msg;
				}
				return '';
			})
			.filter(Boolean);
		if (parts.length > 0) return parts.join('; ');
	}
	return fallback;
}

export class ApiError extends Error {
	status: number;
	constructor(status: number, message: string) {
		super(message);
		this.status = status;
		this.name = 'ApiError';
	}
}

async function apiFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
	const headers = new Headers(init.headers);
	if (authModeResolver() === 'local') {
		headers.set('X-Family-User', activeUserResolver());
	}

	if (init.body && !(init.body instanceof FormData) && !headers.has('Content-Type')) {
		headers.set('Content-Type', 'application/json');
	}

	const res = await fetch(path, { ...init, headers });
	if (!res.ok) {
		let detail = `Request failed (${res.status})`;
		try {
			const errBody = await res.json();
			detail = formatErrorDetail(errBody, detail);
		} catch {
			// Ignore non-JSON error bodies
		}
		throw new ApiError(res.status, detail);
	}

	if (res.status === 204) {
		return undefined as T;
	}
	return (await res.json()) as T;
}

export const api = {
	getAuthStatus(): Promise<AuthStatus> {
		return apiFetch<AuthStatus>('/api/auth/status');
	},

	setupBuiltinAuth(payload: {
		username: string;
		display_name: string;
		password: string;
	}): Promise<{ authenticated: boolean }> {
		return apiFetch<{ authenticated: boolean }>('/api/auth/setup', {
			method: 'POST',
			body: JSON.stringify(payload)
		});
	},

	loginBuiltinAuth(payload: {
		username: string;
		password: string;
	}): Promise<{ authenticated: boolean }> {
		return apiFetch<{ authenticated: boolean }>('/api/auth/login', {
			method: 'POST',
			body: JSON.stringify(payload)
		});
	},

	logoutBuiltinAuth(): Promise<{ ok: boolean }> {
		return apiFetch<{ ok: boolean }>('/api/auth/logout', { method: 'POST' });
	},

	getConfig(): Promise<AppConfig> {
		return apiFetch<AppConfig>('/api/config');
	},

	getInsights(): Promise<InsightsData> {
		return apiFetch<InsightsData>('/api/insights');
	},

	getQueueActivity(recentLimit = 5): Promise<QueueActivityResponse> {
		return apiFetch<QueueActivityResponse>(`/api/queue/activity?recent_limit=${recentLimit}`);
	},

	retryDocument(documentId: string): Promise<Record<string, unknown>> {
		return apiFetch<Record<string, unknown>>(`/api/documents/${documentId}/retry`, {
			method: 'POST'
		});
	},

	listEntities(params?: {
		entity_type?: string;
		is_core?: boolean;
		search?: string;
	}): Promise<EntityItem[]> {
		const qs = new URLSearchParams();
		if (params?.entity_type) qs.set('entity_type', params.entity_type);
		if (params?.is_core !== undefined) qs.set('is_core', String(params.is_core));
		if (params?.search) qs.set('search', params.search);
		const suffix = qs.toString() ? `?${qs}` : '';
		return apiFetch<EntityItem[]>(`/api/entities${suffix}`);
	},

	createEntity(payload: {
		entity_type: EntityType;
		canonical_name: string;
		aliases?: string[];
		description?: string | null;
		attributes?: Record<string, unknown>;
		is_core?: boolean;
	}): Promise<EntityItem> {
		return apiFetch<EntityItem>('/api/entities', {
			method: 'POST',
			body: JSON.stringify(payload)
		});
	},

	updateEntity(
		entityId: string,
		payload: Partial<{
			entity_type: EntityType;
			canonical_name: string;
			aliases: string[];
			description: string | null;
			attributes: Record<string, unknown>;
			is_core: boolean;
		}>
	): Promise<EntityItem> {
		return apiFetch<EntityItem>(`/api/entities/${entityId}`, {
			method: 'PATCH',
			body: JSON.stringify(payload)
		});
	},

	deleteEntity(entityId: string): Promise<void> {
		return apiFetch<void>(`/api/entities/${entityId}`, { method: 'DELETE' });
	},

	mergeEntity(sourceId: string, targetId: string): Promise<EntityItem> {
		return apiFetch<EntityItem>(`/api/entities/${sourceId}/merge`, {
			method: 'POST',
			body: JSON.stringify({ target_id: targetId })
		});
	},

	hybridSearch(payload: {
		query: string;
		entity?: string | null;
		category?: string | null;
		limit?: number;
	}): Promise<HybridSearchResponse> {
		return apiFetch<HybridSearchResponse>('/api/search', {
			method: 'POST',
			body: JSON.stringify({
				query: payload.query,
				entity: payload.entity || undefined,
				category: payload.category || undefined,
				limit: payload.limit ?? 12
			})
		});
	},

	listThreads(includeShared = false): Promise<ChatThread[]> {
		const qs = new URLSearchParams();
		if (includeShared) qs.set('include_shared', 'true');
		const suffix = qs.toString() ? `?${qs}` : '';
		return apiFetch<ChatThread[]>(`/api/threads${suffix}`);
	},

	createThread(payload: {
		title?: string;
		tuning_context?: Record<string, unknown>;
		is_shared?: boolean;
	} = {}): Promise<ChatThread> {
		return apiFetch<ChatThread>('/api/threads', {
			method: 'POST',
			body: JSON.stringify(payload)
		});
	},

	getThread(threadId: string): Promise<ChatThreadDetail> {
		return apiFetch<ChatThreadDetail>(`/api/threads/${threadId}`);
	},

	updateThread(
		threadId: string,
		payload: {
			title?: string;
			tuning_context?: Record<string, unknown>;
			is_shared?: boolean;
			archived?: boolean;
		}
	): Promise<ChatThread> {
		return apiFetch<ChatThread>(`/api/threads/${threadId}`, {
			method: 'PATCH',
			body: JSON.stringify(payload)
		});
	},

	deleteThread(threadId: string): Promise<void> {
		return apiFetch<void>(`/api/threads/${threadId}`, { method: 'DELETE' });
	},

	sendThreadMessage(
		threadId: string,
		content: string,
		tuning?: ChatTuning
	): Promise<ChatTurnResponse> {
		return apiFetch<ChatTurnResponse>(`/api/threads/${threadId}/messages`, {
			method: 'POST',
			body: JSON.stringify({
				content,
				tuning: tuning && Object.keys(tuning).length > 0 ? tuning : undefined
			})
		});
	},

	async streamThreadMessage(
		threadId: string,
		content: string,
		tuning: ChatTuning | undefined,
		callbacks: StreamTurnCallbacks
	): Promise<void> {
		const streamHeaders: Record<string, string> = {
			'Content-Type': 'application/json'
		};
		if (authModeResolver() === 'local') {
			streamHeaders['X-Family-User'] = activeUserResolver();
		}
		const res = await fetch(`/api/threads/${threadId}/messages/stream`, {
			method: 'POST',
			headers: streamHeaders,
			body: JSON.stringify({
				content,
				tuning: tuning && Object.keys(tuning).length > 0 ? tuning : undefined
			})
		});

		if (!res.ok || !res.body) {
			let detail = `Request failed (${res.status})`;
			try {
				const body = await res.json();
				detail = formatErrorDetail(body, detail);
			} catch {
				// ignore
			}
			callbacks.onError?.(detail);
			return;
		}

		const reader = res.body.getReader();
		const decoder = new TextDecoder();
		let buffer = '';
		let receivedTerminal = false;

		while (true) {
			const { value, done } = await reader.read();
			if (done) break;
			buffer += decoder.decode(value, { stream: true });

			let sepIndex = buffer.indexOf('\n\n');
			while (sepIndex !== -1) {
				const rawEvent = buffer.slice(0, sepIndex).trim();
				buffer = buffer.slice(sepIndex + 2);
				sepIndex = buffer.indexOf('\n\n');

				if (!rawEvent) continue;
				const dataLine = rawEvent
					.split('\n')
					.filter((l) => l.startsWith('data:'))
					.map((l) => l.slice(5).trim())
					.join('\n');
				if (!dataLine) continue;

				try {
					const ev = JSON.parse(dataLine);
					if (ev.type === 'user_message' && ev.message) {
						callbacks.onUserMessage?.(ev.message as ChatMessage);
					} else if (ev.type === 'status') {
						callbacks.onStatus?.({ tool: ev.tool || 'search', label: ev.label || 'Searching…' });
					} else if (ev.type === 'token' && typeof ev.text === 'string') {
						callbacks.onToken?.(ev.text);
					} else if (ev.type === 'done') {
						receivedTerminal = true;
						callbacks.onDone?.({
							thread: ev.thread,
							user_message: ev.user_message,
							assistant_message: ev.assistant_message
						});
					} else if (ev.type === 'error') {
						receivedTerminal = true;
						callbacks.onError?.(ev.detail || 'Stream error');
					}
				} catch {
					// Ignore malformed SSE chunk
				}
			}
		}

		if (!receivedTerminal) {
			callbacks.onError?.('Connection closed before the response finished. Please try again.');
		}
	},

	ingestNote(payload: {
		text: string;
		title?: string;
		doc_date?: string;
		category?: string;
		entities?: string[];
		tags?: string[];
		visibility?: VisibilityScope;
		domain?: string;
	}): Promise<IngestResponse> {
		return apiFetch<IngestResponse>('/api/ingest/note', {
			method: 'POST',
			body: JSON.stringify(payload)
		});
	},

	ingestFile(payload: {
		file: File;
		title?: string;
		caption?: string;
		category?: string;
		entities?: string[];
		doc_date?: string;
		visibility?: VisibilityScope;
		domain?: string;
	}): Promise<IngestResponse> {
		const form = new FormData();
		form.append('file', payload.file);
		if (payload.title) form.append('title', payload.title);
		if (payload.caption) form.append('caption', payload.caption);
		if (payload.category) form.append('category', payload.category);
		if (payload.entities && payload.entities.length > 0) {
			form.append('entities', JSON.stringify(payload.entities));
		}
		if (payload.doc_date) form.append('doc_date', payload.doc_date);
		if (payload.visibility) form.append('visibility', payload.visibility);
		if (payload.domain) form.append('domain', payload.domain);
		return apiFetch<IngestResponse>('/api/ingest/file', {
			method: 'POST',
			body: form
		});
	},

	listDocuments(params?: {
		limit?: number;
		offset?: number;
		category?: string;
		entity?: string;
		search?: string;
		visibility?: VisibilityScope;
		domain?: string;
	}): Promise<DocumentSummary[]> {
		const qs = new URLSearchParams();
		if (params?.limit) qs.set('limit', String(params.limit));
		if (params?.offset) qs.set('offset', String(params.offset));
		if (params?.category) qs.set('category', params.category);
		if (params?.entity) qs.set('entity', params.entity);
		if (params?.search) qs.set('search', params.search);
		if (params?.visibility) qs.set('visibility', params.visibility);
		if (params?.domain) qs.set('domain', params.domain);
		const suffix = qs.toString() ? `?${qs}` : '';
		return apiFetch<DocumentSummary[]>(`/api/documents${suffix}`);
	},

	getDocument(documentId: string): Promise<DocumentDetail> {
		return apiFetch<DocumentDetail>(`/api/documents/${documentId}`);
	},

	updateDocument(
		documentId: string,
		payload: Partial<
			Pick<DocumentDetail, 'title' | 'summary' | 'category' | 'people' | 'entities' | 'tags' | 'visibility'>
		>
	): Promise<DocumentDetail> {
		return apiFetch<DocumentDetail>(`/api/documents/${documentId}`, {
			method: 'PATCH',
			body: JSON.stringify(payload)
		});
	},

	deleteDocument(documentId: string): Promise<void> {
		return apiFetch<void>(`/api/documents/${documentId}`, { method: 'DELETE' });
	},

	supersedeDocument(
		documentId: string,
		supersedesDocumentId: string,
		force = false
	): Promise<{
		ok: boolean;
		document_id: string;
		supersedes_document_id: string;
		superseded_title?: string | null;
		active_now?: boolean;
	}> {
		return apiFetch(`/api/documents/${documentId}/supersede`, {
			method: 'POST',
			body: JSON.stringify({
				supersedes_document_id: supersedesDocumentId,
				force
			})
		});
	},

	clearDocumentSupersede(documentId: string): Promise<{
		ok: boolean;
		document_id: string;
		cleared_supersedes_document_id: string | null;
	}> {
		return apiFetch(`/api/documents/${documentId}/supersede`, {
			method: 'DELETE'
		});
	},

	refineDocument(
		documentId: string,
		payload: {
			text: string;
			title?: string | null;
			doc_date?: string | null;
			category?: string | null;
			entities?: string[] | null;
		}
	): Promise<IngestResponse> {
		return apiFetch<IngestResponse>(`/api/documents/${documentId}/refine`, {
			method: 'POST',
			body: JSON.stringify(payload)
		});
	},

	captureInThread(
		threadId: string,
		payload: {
			file?: File | null;
			files?: File[];
			text?: string;
			title?: string;
			caption?: string;
			category?: string;
			entities?: string[];
			doc_date?: string;
			visibility?: VisibilityScope;
			domain?: string;
		}
	): Promise<ChatTurnResponse> {
		const form = new FormData();
		if (payload.files && payload.files.length > 0) {
			for (const f of payload.files) {
				form.append('files', f);
			}
		} else if (payload.file) {
			form.append('file', payload.file);
		}
		if (payload.text) form.append('text', payload.text);
		if (payload.title) form.append('title', payload.title);
		if (payload.caption) form.append('caption', payload.caption);
		if (payload.category) form.append('category', payload.category);
		if (payload.entities && payload.entities.length > 0) {
			form.append('entities', JSON.stringify(payload.entities));
		}
		if (payload.doc_date) form.append('doc_date', payload.doc_date);
		if (payload.visibility) form.append('visibility', payload.visibility);
		if (payload.domain) form.append('domain', payload.domain);
		return apiFetch<ChatTurnResponse>(`/api/threads/${threadId}/capture`, {
			method: 'POST',
			body: form
		});
	},

	listEvents(params?: {
		limit?: number;
		offset?: number;
		category?: string;
		entity?: string;
	}): Promise<EventRecord[]> {
		const qs = new URLSearchParams();
		if (params?.limit) qs.set('limit', String(params.limit));
		if (params?.offset) qs.set('offset', String(params.offset));
		if (params?.category) qs.set('category', params.category);
		if (params?.entity) qs.set('entity', params.entity);
		const suffix = qs.toString() ? `?${qs}` : '';
		return apiFetch<EventRecord[]>(`/api/events${suffix}`);
	},

	updateEvent(
		eventId: string,
		payload: Partial<
			Pick<
				EventRecord,
				'event_date' | 'date_precision' | 'title' | 'category' | 'provider_or_location' | 'details' | 'people' | 'entities'
			>
		>
	): Promise<EventRecord> {
		return apiFetch<EventRecord>(`/api/events/${eventId}`, {
			method: 'PATCH',
			body: JSON.stringify(payload)
		});
	},

	deleteEvent(eventId: string): Promise<void> {
		return apiFetch<void>(`/api/events/${eventId}`, { method: 'DELETE' });
	},

	// --- Household Circles & Permissions (Phase 2B) ---
	getHouseholdConfig(): Promise<HouseholdConfig> {
		return apiFetch<HouseholdConfig>('/api/household/config');
	},

	updateHouseholdConfig(payload: {
		circles?: string[];
		domain_policies?: Record<string, { default_visibility: string; allowed_circles: string[] }>;
	}): Promise<HouseholdConfig> {
		return apiFetch<HouseholdConfig>('/api/household/config', {
			method: 'PATCH',
			body: JSON.stringify(payload)
		});
	},

	getHouseholdProfile(): Promise<HouseholdProfile> {
		return apiFetch<HouseholdProfile>('/api/household/profile');
	},

	updateHouseholdProfile(payload: Partial<HouseholdProfile>): Promise<HouseholdProfile> {
		return apiFetch<HouseholdProfile>('/api/household/profile', {
			method: 'PATCH',
			body: JSON.stringify(payload)
		});
	},

	upsertHouseholdMember(payload: {
		username: string;
		display_name: string;
		circles: string[];
		is_admin?: boolean;
		active?: boolean;
	}): Promise<HouseholdMember> {
		return apiFetch<HouseholdMember>('/api/household/members', {
			method: 'PUT',
			body: JSON.stringify(payload)
		});
	},

	deleteHouseholdMember(username: string): Promise<void> {
		return apiFetch<void>(`/api/household/members/${encodeURIComponent(username)}`, {
			method: 'DELETE'
		});
	},

	// --- Tasks & Open Loops (Phase 2B) ---
	listTasks(params?: {
		status?: string;
		assignee?: string;
		scope?: string;
		visibility?: string;
	}): Promise<TaskItem[]> {
		const qs = new URLSearchParams();
		if (params?.status) qs.set('status', params.status);
		if (params?.assignee) qs.set('assignee', params.assignee);
		if (params?.scope) qs.set('scope', params.scope);
		if (params?.visibility) qs.set('visibility', params.visibility);
		const suffix = qs.toString() ? `?${qs}` : '';
		return apiFetch<TaskItem[]>(`/api/tasks${suffix}`);
	},

	createTask(payload: {
		title: string;
		notes?: string | null;
		checklist?: TaskChecklistItem[];
		priority?: 'low' | 'normal' | 'high';
		due_at?: string | null;
		recurrence?: string | null;
		assignee?: string | null;
		visibility?: VisibilityScope;
		entities?: string[];
	}): Promise<TaskItem> {
		return apiFetch<TaskItem>('/api/tasks', {
			method: 'POST',
			body: JSON.stringify(payload)
		});
	},

	updateTask(
		taskId: string,
		payload: Partial<{
			title: string;
			notes: string | null;
			checklist: TaskChecklistItem[];
			status: 'open' | 'snoozed' | 'done';
			priority: 'low' | 'normal' | 'high';
			due_at: string | null;
			clear_due_at: boolean;
			snoozed_until: string | null;
			recurrence: string | null;
			assignee: string;
			visibility: VisibilityScope;
		}>
	): Promise<TaskItem> {
		return apiFetch<TaskItem>(`/api/tasks/${taskId}`, {
			method: 'PATCH',
			body: JSON.stringify(payload)
		});
	},

	deleteTask(taskId: string): Promise<void> {
		return apiFetch<void>(`/api/tasks/${taskId}`, { method: 'DELETE' });
	},

	// --- Kitchen Running Lists (Phase 2C) ---
	listLists(): Promise<HouseholdList[]> {
		return apiFetch<HouseholdList[]>('/api/lists');
	},

	createList(payload: {
		name: string;
		list_type?: 'shopping' | 'packing' | 'general';
		visibility?: VisibilityScope;
	}): Promise<HouseholdList> {
		return apiFetch<HouseholdList>('/api/lists', {
			method: 'POST',
			body: JSON.stringify(payload)
		});
	},

	updateList(
		listId: string,
		payload: Partial<{
			name: string;
			list_type: 'shopping' | 'packing' | 'general';
			visibility: VisibilityScope;
			archived: boolean;
		}>
	): Promise<HouseholdList> {
		return apiFetch<HouseholdList>(`/api/lists/${listId}`, {
			method: 'PATCH',
			body: JSON.stringify(payload)
		});
	},

	deleteList(listId: string): Promise<void> {
		return apiFetch<void>(`/api/lists/${listId}`, { method: 'DELETE' });
	},

	getListItems(listId: string, includeChecked = true): Promise<ListItem[]> {
		return apiFetch<ListItem[]>(`/api/lists/${listId}/items?include_checked=${includeChecked}`);
	},

	addListItems(
		listId: string,
		items: Array<{
			name: string;
			quantity?: string | null;
			section?: string | null;
			notes?: string | null;
			source_recipe_id?: string | null;
			links?: InlineObjectLinkInput[];
		}>
	): Promise<ListItem[]> {
		return apiFetch<ListItem[]>(`/api/lists/${listId}/items`, {
			method: 'POST',
			body: JSON.stringify({ items })
		});
	},

	addItemsByListName(
		listName: string,
		items: Array<{
			name: string;
			quantity?: string | null;
			section?: string | null;
			notes?: string | null;
			source_recipe_id?: string | null;
			links?: InlineObjectLinkInput[];
		}>
	): Promise<{ list: HouseholdList; items: ListItem[] }> {
		return apiFetch<{ list: HouseholdList; items: ListItem[] }>(
			`/api/lists/by-name/${encodeURIComponent(listName)}/items`,
			{
				method: 'POST',
				body: JSON.stringify({ items })
			}
		);
	},

	updateListItem(
		itemId: string,
		payload: Partial<{ name: string; quantity: string | null; section: string; checked: boolean; notes: string | null }>
	): Promise<ListItem> {
		return apiFetch<ListItem>(`/api/list-items/${itemId}`, {
			method: 'PATCH',
			body: JSON.stringify(payload)
		});
	},

	deleteListItem(itemId: string): Promise<void> {
		return apiFetch<void>(`/api/list-items/${itemId}`, { method: 'DELETE' });
	},

	clearCheckedItems(listId: string): Promise<{ deleted: number }> {
		return apiFetch<{ deleted: number }>(`/api/lists/${listId}/clear-checked`, { method: 'POST' });
	},

	// --- Kitchen Pantry / Backstock (Phase 2C) ---
	listPantry(params?: {
		location?: string;
		status?: string;
		search?: string;
		expiring_within_days?: number;
	}): Promise<PantryItem[]> {
		const qs = new URLSearchParams();
		if (params?.location) qs.set('location', params.location);
		if (params?.status) qs.set('status', params.status);
		if (params?.search) qs.set('search', params.search);
		if (params?.expiring_within_days !== undefined) {
			qs.set('expiring_within_days', String(params.expiring_within_days));
		}
		const suffix = qs.toString() ? `?${qs}` : '';
		return apiFetch<PantryItem[]>(`/api/pantry${suffix}`);
	},

	upsertPantryItem(payload: {
		name: string;
		location?: PantryLocation;
		status?: PantryStatus;
		quantity_note?: string | null;
		expires_at?: string | null;
		source_store?: string | null;
		notes?: string | null;
		visibility?: VisibilityScope;
	}): Promise<PantryItem> {
		return apiFetch<PantryItem>('/api/pantry', {
			method: 'POST',
			body: JSON.stringify(payload)
		});
	},

	updatePantryItem(
		itemId: string,
		payload: Partial<{
			name: string;
			location: PantryLocation;
			status: PantryStatus;
			quantity_note: string | null;
			expires_at: string | null;
			clear_expires_at: boolean;
			source_store: string | null;
			notes: string | null;
		}>
	): Promise<PantryItem> {
		return apiFetch<PantryItem>(`/api/pantry/${itemId}`, {
			method: 'PATCH',
			body: JSON.stringify(payload)
		});
	},

	deletePantryItem(itemId: string): Promise<void> {
		return apiFetch<void>(`/api/pantry/${itemId}`, { method: 'DELETE' });
	},

	// --- Kitchen Recipes (Phase 2C) ---
	listRecipes(params?: { search?: string; tag?: string }): Promise<RecipeSummary[]> {
		const qs = new URLSearchParams();
		if (params?.search) qs.set('search', params.search);
		if (params?.tag) qs.set('tag', params.tag);
		const suffix = qs.toString() ? `?${qs}` : '';
		return apiFetch<RecipeSummary[]>(`/api/recipes${suffix}`);
	},

	importRecipeUrl(payload: {
		url: string;
		title?: string;
		notes?: string;
		apply_notes?: boolean;
		tags?: string[];
		visibility?: VisibilityScope;
	}): Promise<IngestResponse> {
		return apiFetch<IngestResponse>('/api/recipes/import-url', {
			method: 'POST',
			body: JSON.stringify(payload)
		});
	},

	adaptRecipe(
		documentId: string,
		payload: { note: string; apply_to_recipe?: boolean }
	): Promise<RecipeSummary & { adaptation?: { summary?: string; mutated?: boolean } }> {
		return apiFetch<RecipeSummary & { adaptation?: { summary?: string; mutated?: boolean } }>(
			`/api/recipes/${documentId}/adapt`,
			{
				method: 'POST',
				body: JSON.stringify(payload)
			}
		);
	},

	createRecipeNote(payload: {
		title?: string;
		text: string;
		tags?: string[];
		visibility?: VisibilityScope;
	}): Promise<IngestResponse> {
		return apiFetch<IngestResponse>('/api/recipes/note', {
			method: 'POST',
			body: JSON.stringify(payload)
		});
	},

	recipeToList(documentId: string, listName = 'Groceries'): Promise<{ list: HouseholdList; added_count: number }> {
		return apiFetch<{ list: HouseholdList; added_count: number }>(
			`/api/recipes/${documentId}/to-list?list_name=${encodeURIComponent(listName)}`,
			{ method: 'POST' }
		);
	},

	// --- Generic MCP Connections & Action Confirmations (Phase 2D) ---
	listMcpServers(probe = false): Promise<MCPServerStatus[]> {
		return apiFetch<MCPServerStatus[]>(`/api/mcp/servers${probe ? '?probe=true' : ''}`);
	},

	refreshMcpServers(): Promise<MCPServerStatus[]> {
		return apiFetch<MCPServerStatus[]>('/api/mcp/servers/refresh', { method: 'POST' });
	},

	testMcpServer(serverName: string): Promise<MCPServerStatus> {
		return apiFetch<MCPServerStatus>(`/api/mcp/servers/${encodeURIComponent(serverName)}/test`, {
			method: 'POST'
		});
	},

	listMcpActions(status?: string): Promise<MCPPendingAction[]> {
		const qs = status ? `?status=${encodeURIComponent(status)}` : '';
		return apiFetch<MCPPendingAction[]>(`/api/mcp/actions${qs}`);
	},

	approveMcpAction(actionId: string): Promise<MCPPendingAction> {
		return apiFetch<MCPPendingAction>(`/api/mcp/actions/${actionId}/approve`, {
			method: 'POST'
		});
	},

	cancelMcpAction(actionId: string): Promise<MCPPendingAction> {
		return apiFetch<MCPPendingAction>(`/api/mcp/actions/${actionId}/cancel`, {
			method: 'POST'
		});
	},

	// --- Per-User Notifications, Daily Digest & Web Push ---
	getNotificationPreferences(): Promise<Record<string, any>> {
		return apiFetch<Record<string, any>>('/api/notifications/preferences');
	},

	updateNotificationPreferences(patch: Record<string, any>): Promise<Record<string, any>> {
		return apiFetch<Record<string, any>>('/api/notifications/preferences', {
			method: 'PATCH',
			body: JSON.stringify(patch)
		});
	},

	subscribeWebPush(payload: { endpoint: string; keys: { p256dh: string; auth: string } }): Promise<{ ok: boolean }> {
		return apiFetch<{ ok: boolean }>('/api/notifications/push/subscribe', {
			method: 'POST',
			body: JSON.stringify(payload)
		});
	},

	unsubscribeWebPush(endpoint: string): Promise<{ ok: boolean; removed: boolean }> {
		return apiFetch<{ ok: boolean; removed: boolean }>('/api/notifications/push/subscribe', {
			method: 'DELETE',
			body: JSON.stringify({ endpoint })
		});
	},

	sendTestNotification(): Promise<{ ok: boolean; results: Record<string, string> }> {
		return apiFetch<{ ok: boolean; results: Record<string, string> }>('/api/notifications/test', {
			method: 'POST'
		});
	},

	sendDigestNow(): Promise<{ ok: boolean; subject: string; results: Record<string, string> }> {
		return apiFetch<{ ok: boolean; subject: string; results: Record<string, string> }>(
			'/api/notifications/digest/send-now',
			{ method: 'POST' }
		);
	},

	// --- Zero-Friction 1-Click OAuth2 Connectors (Phase 2E) ---
	listConnectors(): Promise<
		Array<{
			provider: string;
			display_name: string;
			description: string;
			capabilities: string[];
			configured: boolean;
			callback_url: string;
			status: string;
			connected: boolean;
			account_email: string | null;
			account_name: string | null;
			scopes: string[];
			config?: Record<string, unknown>;
			sync_cursor?: Record<string, unknown>;
			expires_at?: string | null;
			updated_at: string | null;
		}>
	> {
		return apiFetch('/api/connectors');
	},

	getConnectorAuthorizeUrl(provider: string): Promise<{ ok: boolean; provider: string; authorize_url: string }> {
		return apiFetch(`/api/connectors/${encodeURIComponent(provider)}/connect`);
	},

	updateConnectorConfig(
		provider: string,
		patch: Record<string, unknown>
	): Promise<{ ok: boolean; provider: string; config: Record<string, unknown> }> {
		return apiFetch(`/api/connectors/${encodeURIComponent(provider)}/config`, {
			method: 'PATCH',
			body: JSON.stringify(patch)
		});
	},

	syncConnectorNow(provider: string): Promise<{
		ok: boolean;
		initialized?: boolean;
		reanchored?: boolean;
		mode?: string;
		ingested?: number;
		suggested?: number;
		skipped?: number | string;
		message?: string;
		error?: string;
	}> {
		return apiFetch(`/api/connectors/${encodeURIComponent(provider)}/sync`, { method: 'POST' });
	},

	testConnector(provider: string): Promise<{
		ok: boolean;
		account_email?: string;
		calendar_summary?: string;
		timezone?: string;
		error?: string;
	}> {
		return apiFetch(`/api/connectors/${encodeURIComponent(provider)}/test`, { method: 'POST' });
	},

	disconnectConnector(provider: string): Promise<{ ok: boolean; removed: boolean }> {
		return apiFetch(`/api/connectors/${encodeURIComponent(provider)}`, { method: 'DELETE' });
	},

	listSharedConnectors(): Promise<
		Array<{
			id: string;
			connected_by: string;
			provider: string;
			scope: string;
			label: string | null;
			status: string;
			connected: boolean;
			account_email: string | null;
			account_name: string | null;
			scopes: string[];
			config?: Record<string, unknown>;
			sync_cursor?: Record<string, unknown>;
			updated_at: string | null;
		}>
	> {
		return apiFetch('/api/connectors/shared');
	},

	lookupGoogleEmail(params: {
		q: string;
		fallback_q?: string | null;
		account?: string | null;
		max_results?: number;
	}): Promise<GmailLookupResponse> {
		const qs = new URLSearchParams({ q: params.q });
		if (params.fallback_q?.trim()) qs.set('fallback_q', params.fallback_q.trim());
		if (params.account?.trim()) qs.set('account', params.account.trim());
		if (params.max_results) qs.set('max_results', String(params.max_results));
		return apiFetch<GmailLookupResponse>(`/api/connectors/google/emails/lookup?${qs}`);
	},

	readGoogleEmail(
		messageId: string,
		account?: string | null
	): Promise<{ ok: boolean; message: GmailMessageDetail }> {
		const qs = account?.trim() ? `?account=${encodeURIComponent(account.trim())}` : '';
		return apiFetch<{ ok: boolean; message: GmailMessageDetail }>(
			`/api/connectors/google/emails/${encodeURIComponent(messageId)}${qs}`
		);
	},

	listGmailSuggestions(limit = 25): Promise<GmailSyncSuggestion[]> {
		return apiFetch<GmailSyncSuggestion[]>(`/api/connectors/google/suggestions?limit=${limit}`);
	},

	saveGmailSuggestion(
		suggestionId: string
	): Promise<{ ok: boolean; document_id?: string; subject?: string; already_saved?: boolean }> {
		return apiFetch(`/api/connectors/google/suggestions/${encodeURIComponent(suggestionId)}/save`, {
			method: 'POST'
		});
	},

	dismissGmailSuggestion(suggestionId: string): Promise<{ ok: boolean; dismissed?: boolean }> {
		return apiFetch(`/api/connectors/google/suggestions/${encodeURIComponent(suggestionId)}/dismiss`, {
			method: 'POST'
		});
	},

	dismissAllGmailSuggestions(): Promise<{ ok: boolean; dismissed_count: number }> {
		return apiFetch('/api/connectors/google/suggestions/dismiss-all', {
			method: 'POST'
		});
	},

	listAdminConnectors(): Promise<
		Array<{
			id: string | null;
			username: string;
			provider: string;
			scope: string;
			label: string | null;
			status: string;
			connected: boolean;
			account_email: string | null;
			account_name: string | null;
			scopes: string[];
			config?: Record<string, unknown>;
			sync_cursor?: Record<string, unknown>;
			expires_at?: string | null;
			updated_at: string | null;
		}>
	> {
		return apiFetch('/api/admin/connectors');
	},

	getAdminSharedConnectorAuthorizeUrl(
		provider: string,
		params: { scope: string; label?: string }
	): Promise<{ ok: boolean; provider: string; scope: string; authorize_url: string }> {
		const qs = new URLSearchParams({ scope: params.scope });
		if (params.label?.trim()) qs.set('label', params.label.trim());
		return apiFetch(`/api/admin/connectors/shared/${encodeURIComponent(provider)}/connect?${qs}`);
	},

	updateAdminConnectorConfigById(
		connectorId: string,
		patch: Partial<{
			scope: string;
			label: string;
			sync_enabled: boolean;
			sync_mode: 'label_and_review' | 'label_and_auto' | 'label_only';
			gmail_label: string;
			gmail_query: string;
			default_visibility: string;
			sync_attachments: boolean;
			drop_promotions: boolean;
			max_daily_ingests: number;
			poll_interval_minutes: number;
		}>
	): Promise<{ ok: boolean; id: string; scope: string; label: string | null; config: Record<string, unknown> }> {
		return apiFetch(`/api/admin/connectors/by-id/${encodeURIComponent(connectorId)}/config`, {
			method: 'PATCH',
			body: JSON.stringify(patch)
		});
	},

	syncAdminConnectorNowById(connectorId: string): Promise<{
		ok: boolean;
		initialized?: boolean;
		reanchored?: boolean;
		mode?: string;
		ingested?: number;
		suggested?: number;
		skipped?: number | string;
		message?: string;
		error?: string;
	}> {
		return apiFetch(`/api/admin/connectors/by-id/${encodeURIComponent(connectorId)}/sync`, {
			method: 'POST'
		});
	},

	testAdminConnectorById(connectorId: string): Promise<{
		ok: boolean;
		account_email?: string;
		calendar_summary?: string;
		timezone?: string;
		error?: string;
	}> {
		return apiFetch(`/api/admin/connectors/by-id/${encodeURIComponent(connectorId)}/test`, {
			method: 'POST'
		});
	},

	disconnectAdminConnectorById(connectorId: string): Promise<{ ok: boolean; removed: boolean }> {
		return apiFetch(`/api/admin/connectors/by-id/${encodeURIComponent(connectorId)}`, {
			method: 'DELETE'
		});
	},

	testAdminConnector(
		username: string,
		provider: string
	): Promise<{
		ok: boolean;
		account_email?: string;
		calendar_summary?: string;
		timezone?: string;
		error?: string;
	}> {
		return apiFetch(
			`/api/admin/connectors/${encodeURIComponent(username)}/${encodeURIComponent(provider)}/test`,
			{ method: 'POST' }
		);
	},

	disconnectAdminConnector(username: string, provider: string): Promise<{ ok: boolean; removed: boolean }> {
		return apiFetch(
			`/api/admin/connectors/${encodeURIComponent(username)}/${encodeURIComponent(provider)}`,
			{ method: 'DELETE' }
		);
	},

	// --- Kitchen Deals, Circulars & Deal-Driven Meal Planner (Phase 4B) ---
	listKitchenDeals(params?: {
		store?: string;
		search?: string;
		include_expired?: boolean;
	}): Promise<{
		deals: Array<{
			id: string;
			store: string;
			item_name: string;
			category: string;
			sale_price: string | null;
			regular_price: string | null;
			unit: string | null;
			notes: string | null;
			valid_from: string | null;
			valid_until: string | null;
			days_left: number | null;
			is_expired: boolean;
			source_label: string | null;
		}>;
		matches: Array<{
			id: string;
			store: string;
			item_name: string;
			sale_price: string | null;
			unit: string | null;
			valid_until: string | null;
			matched_reasons: string[];
		}>;
		stores: string[];
	}> {
		const qs = new URLSearchParams();
		if (params?.store) qs.set('store', params.store);
		if (params?.search) qs.set('search', params.search);
		if (params?.include_expired) qs.set('include_expired', 'true');
		const suffix = qs.toString() ? `?${qs}` : '';
		return apiFetch(`/api/kitchen/deals${suffix}`);
	},

	createKitchenDeal(payload: {
		store: string;
		item_name: string;
		sale_price?: string;
		regular_price?: string;
		unit?: string;
		category?: string;
		notes?: string;
		valid_until?: string;
	}): Promise<Record<string, any>> {
		return apiFetch('/api/kitchen/deals', {
			method: 'POST',
			body: JSON.stringify(payload)
		});
	},

	importKitchenCircular(payload: {
		files?: File[];
		raw_text?: string;
		store?: string;
		valid_until?: string;
		notify_matches?: boolean;
	}): Promise<{
		store: string;
		valid_until: string;
		all_expired?: boolean;
		imported_count: number;
		deals: Array<Record<string, any>>;
		matches: Array<{
			id: string;
			store: string;
			item_name: string;
			sale_price: string | null;
			matched_reasons: string[];
		}>;
		notified: boolean;
	}> {
		const form = new FormData();
		for (const f of payload.files ?? []) {
			form.append('files', f);
		}
		if (payload.raw_text?.trim()) form.append('raw_text', payload.raw_text.trim());
		if (payload.store?.trim()) form.append('store', payload.store.trim());
		if (payload.valid_until?.trim()) form.append('valid_until', payload.valid_until.trim());
		form.append('notify_matches', String(payload.notify_matches ?? true));
		return apiFetch('/api/kitchen/deals/import-circular', {
			method: 'POST',
			body: form
		});
	},

	deleteKitchenDeal(dealId: string): Promise<void> {
		return apiFetch(`/api/kitchen/deals/${dealId}`, { method: 'DELETE' });
	},

	clearExpiredKitchenDeals(): Promise<{ removed: number }> {
		return apiFetch('/api/kitchen/deals/clear-expired', { method: 'POST' });
	},

	generateDealMealPlan(payload: {
		num_meals?: number;
		preferences?: string;
		store?: string;
		include_web_recipes?: boolean;
	}): Promise<{
		summary: string;
		active_deal_count: number;
		expiring_pantry_count: number;
		web_search_used?: boolean;
		web_sources?: Array<{ title: string; url: string }>;
		meals: Array<{
			title: string;
			description: string;
			prep_time?: string;
			uses_deals?: string[];
			uses_pantry?: string[];
			saved_recipe_id?: string | null;
			saved_recipe_title?: string | null;
			recipe_url?: string | null;
			recipe_source?: string | null;
			missing_ingredients?: Array<{
				name: string;
				quantity?: string;
				section?: string;
				notes?: string;
			}>;
		}>;
	}> {
		return apiFetch('/api/kitchen/deals/meal-plan', {
			method: 'POST',
			body: JSON.stringify(payload)
		});
	},

	// --- BYO AI Provider & Capability-Driven Model Routing (Phase 6D) ---
	getAiConfig(): Promise<{
		provider: string;
		base_url: string;
		model: string;
		chat_model: string;
		extraction_model: string;
		vision_model: string;
		has_api_key: boolean;
		api_key_hint: string | null;
		source: 'database' | 'env';
		capabilities: {
			api_format: string;
			supports_vision: boolean;
			supports_json_mode: boolean;
			supports_tools: boolean;
			web_search_mode: string;
			max_images_per_call: number;
		};
		presets: Array<{
			id: string;
			display_name: string;
			default_base_url: string;
			default_model: string;
			suggested_models: string[];
			requires_api_key: boolean;
			notes: string;
			capabilities: {
				api_format: string;
				supports_vision: boolean;
				supports_json_mode: boolean;
				supports_tools: boolean;
				web_search_mode: string;
				max_images_per_call: number;
			};
		}>;
	}> {
		return apiFetch('/api/ai/config');
	},

	updateAiConfig(payload: {
		provider: string;
		base_url?: string;
		api_key?: string;
		model: string;
		chat_model?: string;
		extraction_model?: string;
		vision_model?: string;
	}): Promise<Record<string, any>> {
		return apiFetch('/api/ai/config', {
			method: 'PUT',
			body: JSON.stringify(payload)
		});
	},

	resetAiConfig(): Promise<Record<string, any>> {
		return apiFetch('/api/ai/config', { method: 'DELETE' });
	},

	testAiConfig(payload?: {
		provider?: string;
		base_url?: string;
		api_key?: string;
		model?: string;
	}): Promise<{
		ok: boolean;
		provider: string;
		model: string;
		latency_ms?: number;
		reply?: string;
		error?: string;
	}> {
		return apiFetch('/api/ai/config/test', {
			method: 'POST',
			body: JSON.stringify(payload ?? {})
		});
	},

	getPiiShieldConfig(): Promise<PIIShieldConfig> {
		return apiFetch<PIIShieldConfig>('/api/ai/pii-shield');
	},

	updatePiiShieldConfig(payload: {
		categories: Record<string, boolean>;
		custom_terms: string[];
	}): Promise<PIIShieldConfig> {
		return apiFetch<PIIShieldConfig>('/api/ai/pii-shield', {
			method: 'PUT',
			body: JSON.stringify(payload)
		});
	},

	resetPiiShieldConfig(): Promise<PIIShieldConfig> {
		return apiFetch<PIIShieldConfig>('/api/ai/pii-shield', { method: 'DELETE' });
	},

	// --- Generalized Internal Object Links & Context Dossiers (Phase 4C) ---
	getEntityDossier(entityId: string): Promise<EntityDossier> {
		return apiFetch<EntityDossier>(`/api/entities/${entityId}/dossier`);
	},

	getLinks(objectType: string, objectId: string, includeExpired = false): Promise<ResolvedObjectLink[]> {
		const qs = includeExpired ? '?include_expired=true' : '';
		return apiFetch<ResolvedObjectLink[]>(`/api/links/${encodeURIComponent(objectType)}/${objectId}${qs}`);
	},

	createLink(payload: {
		source_type: string;
		source_id: string;
		target_type: string;
		target_id: string;
		relation?: string;
		metadata?: Record<string, unknown>;
	}): Promise<Record<string, any>> {
		return apiFetch('/api/links', {
			method: 'POST',
			body: JSON.stringify(payload)
		});
	},

	deleteLink(linkId: string): Promise<void> {
		return apiFetch<void>(`/api/links/${linkId}`, { method: 'DELETE' });
	}
};
