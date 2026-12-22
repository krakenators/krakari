<script lang="ts">
	import {
		AlertTriangle,
		Calendar,
		Check,
		CheckCircle2,
		ExternalLink,
		Loader2,
		Lock,
		Pencil,
		Trash2,
		X
	} from 'lucide-svelte';
	import { api } from '$lib/api/client';
	import type { DerivedEntityResult, EventRecord, IngestResponse } from '$lib/api/types';
	import { appState } from '$lib/stores/user.svelte';
	import { formatShortDate } from '$lib/utils/markdown';

	let {
		result,
		onDeleted
	}: {
		result: IngestResponse;
		onDeleted?: (documentId: string) => void;
	} = $props();

	let currentResult = $state<IngestResponse>({
		document_id: '',
		deduplicated: false,
		status: 'processed',
		title: null,
		summary: null,
		category: null,
		people: [],
		entities: [],
		tags: [],
		chunks_created: 0,
		events_created: 0,
		events: [],
		s3_key: null
	});
	let events = $state<EventRecord[]>([]);
	let derivedEntities = $state<DerivedEntityResult[]>([]);
	let deleted = $state(false);
	let editingEventId = $state<string | null>(null);
	let editingNote = $state(false);
	let loadingNoteEdit = $state(false);
	let editNoteTitle = $state('');
	let editNoteText = $state('');
	let savingNoteEdit = $state(false);

	$effect(() => {
		currentResult = { ...result };
		events = [...(result.events || [])];
		derivedEntities = [...(result.derived_entities || [])];
		deleted = Boolean(result.deleted);
	});

	// Poll background processing status & live stage progress for queued/processing jobs
	$effect(() => {
		if (
			(currentResult.status !== 'queued' && currentResult.status !== 'processing') ||
			!currentResult.document_id
		) {
			return;
		}
		const docId = currentResult.document_id;
		const timer = setInterval(async () => {
			if (typeof document !== 'undefined' && document.hidden) return;
			try {
				const doc = await api.getDocument(docId);
				currentResult = {
					...currentResult,
					status: doc.status,
					error_message: doc.error_message,
					progress_stage: doc.progress_stage,
					progress_detail: doc.progress_detail || {},
					visibility: doc.visibility,
					owner_user: doc.owner_user,
					title: doc.title,
					summary: doc.summary,
					category: doc.category,
					people: doc.people || [],
					entities: doc.entities || [],
					tags: doc.tags || []
				};
				if (doc.status !== 'queued' && doc.status !== 'processing') {
					clearInterval(timer);
					events = [...(doc.events || [])];
					appState.refreshEntities();
					appState.notifyRecordsChanged();
				}
			} catch {
				// Retry on next interval
			}
		}, 2000);
		return () => clearInterval(timer);
	});

	let isInFlight = $derived(currentResult.status === 'queued' || currentResult.status === 'processing');
	let progressMessage = $derived(
		currentResult.progress_detail?.message ||
			(currentResult.status === 'queued'
				? 'Queued for background processing…'
				: 'Processing file in background…')
	);
	let progressPercent = $derived.by(() => {
		const det = currentResult.progress_detail;
		if (!det) return null;
		if (typeof det.percent === 'number') return Math.max(0, Math.min(100, det.percent));
		if (typeof det.done === 'number' && typeof det.total === 'number' && det.total > 0) {
			return Math.max(0, Math.min(100, Math.round((det.done * 100) / det.total)));
		}
		return null;
	});
	let editTitle = $state('');
	let editDate = $state('');
	let editProvider = $state('');
	let saving = $state(false);
	let deletingDoc = $state(false);
	let error = $state<string | null>(null);

	function startEditEvent(ev: EventRecord) {
		editingEventId = ev.id;
		editTitle = ev.title;
		editDate = ev.event_date;
		editProvider = ev.provider_or_location || '';
		error = null;
	}

	async function saveEventEdit(eventId: string) {
		if (!editTitle.trim() || !editDate) return;
		saving = true;
		error = null;
		try {
			const updated = await api.updateEvent(eventId, {
				title: editTitle.trim(),
				event_date: editDate,
				provider_or_location: editProvider.trim() || null
			});
			events = events.map((e) => (e.id === eventId ? updated : e));
			editingEventId = null;
		} catch (err) {
			error = err instanceof Error ? err.message : 'Failed to update event';
		} finally {
			saving = false;
		}
	}

	async function removeEvent(eventId: string) {
		error = null;
		try {
			await api.deleteEvent(eventId);
			events = events.filter((e) => e.id !== eventId);
		} catch (err) {
			error = err instanceof Error ? err.message : 'Failed to delete event';
		}
	}

	async function removeDerivedEntity(entityId: string) {
		error = null;
		try {
			await api.deleteEntity(entityId);
			derivedEntities = derivedEntities.filter((e) => e.id !== entityId);
			await appState.refreshEntities();
		} catch (err) {
			error = err instanceof Error ? err.message : 'Failed to remove directory entry';
		}
	}

	async function startEditNote() {
		if (!currentResult.document_id || loadingNoteEdit) return;
		loadingNoteEdit = true;
		error = null;
		try {
			const doc = await api.getDocument(currentResult.document_id);
			// For large files / PDFs, open the full Source Drawer instead of an inline raw-text box
			if (doc.source_type === 'pdf' || (doc.raw_text || '').length > 4000) {
				appState.openSourceDrawer(currentResult.document_id);
				return;
			}
			editNoteTitle = doc.title || '';
			editNoteText = doc.raw_text || '';
			editingNote = true;
		} catch (err) {
			error = err instanceof Error ? err.message : 'Unable to load note for editing';
		} finally {
			loadingNoteEdit = false;
		}
	}

	async function saveNoteEdit() {
		if (!editNoteText.trim() || savingNoteEdit) return;
		savingNoteEdit = true;
		error = null;
		try {
			const refined = await api.refineDocument(currentResult.document_id, {
				text: editNoteText.trim(),
				title: editNoteTitle.trim() || undefined
			});
			currentResult = { ...refined, updated: true };
			events = [...(refined.events || [])];
			derivedEntities = [...(refined.derived_entities || [])];
			editingNote = false;
			appState.refreshEntities();
			appState.notifyRecordsChanged();
		} catch (err) {
			error = err instanceof Error ? err.message : 'Failed to update saved note';
		} finally {
			savingNoteEdit = false;
		}
	}

	async function removeDocument() {
		if (!confirm(`Delete "${currentResult.title || 'this note'}"?`)) return;
		deletingDoc = true;
		error = null;
		try {
			await api.deleteDocument(currentResult.document_id);
			deleted = true;
			appState.notifyRecordsChanged();
			onDeleted?.(currentResult.document_id);
		} catch (err) {
			error = err instanceof Error ? err.message : 'Failed to delete document';
		} finally {
			deletingDoc = false;
		}
	}
</script>

{#if deleted}
	<div
		class="flex items-center gap-2 rounded-2xl border border-stone-200/80 bg-stone-100/70 px-3.5 py-2.5 text-xs text-stone-500 dark:border-stone-800 dark:bg-stone-900/60 dark:text-stone-400"
	>
		<Trash2 class="h-3.5 w-3.5 shrink-0" />
		<span>Record "{currentResult.title || 'Untitled Note'}" was deleted from Family Brain.</span>
	</div>
{:else}
<div
	class="rounded-2xl border border-emerald-200/90 bg-emerald-50/50 p-4 shadow-2xs dark:border-emerald-900/60 dark:bg-emerald-950/25"
>
	<div class="flex items-start justify-between gap-3">
		<div class="min-w-0">
			{#if isInFlight}
				<div class="space-y-1.5">
					<div class="flex items-center gap-1.5 text-xs font-semibold text-amber-800 dark:text-amber-400">
						<Loader2 class="h-4 w-4 shrink-0 animate-spin" />
						<span>{progressMessage}</span>
					</div>
					{#if progressPercent !== null}
						<div class="h-1.5 w-52 max-w-full overflow-hidden rounded-full bg-amber-200/80 dark:bg-amber-950/80">
							<div
								class="h-full rounded-full bg-amber-600 transition-all duration-500 dark:bg-amber-400"
								style={`width: ${progressPercent}%`}
							></div>
						</div>
					{/if}
				</div>
			{:else if currentResult.status === 'failed'}
				<div class="flex items-center gap-1.5 text-xs font-semibold text-red-700 dark:text-red-400">
					<AlertTriangle class="h-4 w-4 shrink-0" />
					<span>Processing failed: {currentResult.error_message || 'Unknown error'}</span>
				</div>
			{:else}
				<div class="flex flex-wrap items-center gap-1.5 text-xs font-semibold text-emerald-800 dark:text-emerald-400">
					<CheckCircle2 class="h-4 w-4 shrink-0" />
					<span>
						{currentResult.updated
							? 'Updated in Family Brain'
							: currentResult.deduplicated
								? 'Already Saved (Deduplicated)'
								: 'Saved to Family Brain'}
					</span>
					{#if currentResult.visibility === 'private'}
						<span
							class="inline-flex items-center gap-1 rounded-full bg-stone-200/80 px-2 py-0.5 text-[10px] font-semibold text-stone-700 dark:bg-stone-800 dark:text-stone-300"
						>
							<Lock class="h-2.5 w-2.5" />
							<span>Private</span>
						</span>
					{/if}
					{#if currentResult.category}
						<span class="rounded-full bg-emerald-200/70 px-2 py-0.5 text-[10px] capitalize dark:bg-emerald-900/60">
							{currentResult.category}
						</span>
					{/if}
				</div>
			{/if}
			<h3 class="mt-1 text-sm font-semibold text-stone-900 dark:text-stone-100">
				{currentResult.title || 'Untitled Note'}
			</h3>
			{#if currentResult.summary}
				<p class="mt-1 text-xs leading-relaxed text-stone-600 dark:text-stone-300">
					{currentResult.summary}
				</p>
			{/if}
		</div>

		<div class="flex shrink-0 items-center gap-1">
			{#if !isInFlight}
				<button
					type="button"
					disabled={loadingNoteEdit}
					onclick={startEditNote}
					title="Edit saved note in place"
					class="rounded-lg p-1.5 text-stone-500 hover:bg-stone-200/70 hover:text-stone-900 disabled:opacity-40 dark:text-stone-400 dark:hover:bg-stone-800 dark:hover:text-stone-100"
				>
					{#if loadingNoteEdit}
						<Loader2 class="h-4 w-4 animate-spin" />
					{:else}
						<Pencil class="h-4 w-4" />
					{/if}
				</button>
			{/if}
			<button
				type="button"
				onclick={() => appState.openSourceDrawer(currentResult.document_id)}
				title="Open full record"
				class="rounded-lg p-1.5 text-stone-500 hover:bg-stone-200/70 hover:text-stone-900 dark:text-stone-400 dark:hover:bg-stone-800 dark:hover:text-stone-100"
			>
				<ExternalLink class="h-4 w-4" />
			</button>
			<button
				type="button"
				disabled={deletingDoc}
				onclick={removeDocument}
				title="Delete saved record"
				class="rounded-lg p-1.5 text-stone-500 hover:bg-red-100 hover:text-red-700 dark:text-stone-400 dark:hover:bg-red-950/60 dark:hover:text-red-400"
			>
				<Trash2 class="h-4 w-4" />
			</button>
		</div>
	</div>

	{#if editingNote}
		<div class="mt-3 space-y-2 rounded-xl border border-emerald-200/90 bg-white/95 p-3 dark:border-stone-700 dark:bg-[#1e1e1c]">
			<input
				type="text"
				bind:value={editNoteTitle}
				placeholder="Note title"
				class="w-full rounded-lg border border-stone-300 bg-stone-50 px-2.5 py-1.5 text-xs font-medium text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
			/>
			<textarea
				rows={4}
				bind:value={editNoteText}
				placeholder="Edit note content…"
				class="w-full resize-y rounded-lg border border-stone-300 bg-stone-50 px-2.5 py-1.5 text-xs leading-relaxed text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
			></textarea>
			<div class="flex items-center justify-end gap-1.5">
				<button
					type="button"
					onclick={() => (editingNote = false)}
					class="inline-flex items-center gap-1 rounded-lg px-2.5 py-1 text-xs text-stone-600 hover:bg-stone-100 dark:text-stone-300 dark:hover:bg-stone-800"
				>
					<X class="h-3.5 w-3.5" />
					Cancel
				</button>
				<button
					type="button"
					disabled={savingNoteEdit || !editNoteText.trim()}
					onclick={saveNoteEdit}
					class="inline-flex items-center gap-1 rounded-lg bg-emerald-700 px-3 py-1 text-xs font-medium text-white hover:bg-emerald-800 disabled:opacity-50"
				>
					{#if savingNoteEdit}
						<Loader2 class="h-3.5 w-3.5 animate-spin" />
						<span>Re-indexing…</span>
					{:else}
						<Check class="h-3.5 w-3.5" />
						<span>Save & Re-index</span>
					{/if}
				</button>
			</div>
		</div>
	{/if}

	<!-- Linked Entities -->
	{#if (currentResult.entities?.length || currentResult.people?.length)}
		<div class="mt-2.5 flex flex-wrap gap-1.5">
			{#each currentResult.entities?.length ? currentResult.entities : currentResult.people as ent (ent)}
				<span
					class="rounded-full bg-white/90 px-2.5 py-0.5 text-[11px] font-medium text-stone-700 ring-1 ring-stone-200 dark:bg-stone-900/80 dark:text-stone-300 dark:ring-stone-700"
				>
					{ent}
				</span>
			{/each}
		</div>
	{/if}

	<!-- Auto-Derived Household Directory Entities -->
	{#if derivedEntities.length > 0}
		<div class="mt-3 space-y-1.5 border-t border-emerald-200/70 pt-3 dark:border-emerald-900/50">
			<div class="flex items-center justify-between">
				<p class="text-[11px] font-semibold tracking-wider text-emerald-900/70 uppercase dark:text-emerald-300/80">
					Household Directory Updated ({derivedEntities.length})
				</p>
				<a
					href="/directory"
					class="text-[11px] font-medium text-amber-800 hover:underline dark:text-amber-400"
				>
					Open Directory
				</a>
			</div>
			<div class="space-y-1.5">
				{#each derivedEntities as ent (ent.id)}
					<div
						class="flex items-center justify-between gap-2 rounded-xl border border-stone-200/80 bg-white/95 px-3 py-2 dark:border-stone-800 dark:bg-[#1e1e1c]"
					>
						<div class="min-w-0">
							<div class="flex flex-wrap items-center gap-1.5">
								<span
									class="rounded-full px-1.5 py-0.5 text-[10px] font-semibold uppercase {ent.action === 'created'
										? 'bg-amber-100 text-amber-900 dark:bg-amber-500/20 dark:text-amber-300'
										: 'bg-stone-100 text-stone-600 dark:bg-stone-800 dark:text-stone-300'}"
								>
									{ent.action === 'created' ? '+ New' : 'Updated'}
								</span>
								<span class="truncate text-xs font-semibold text-stone-900 dark:text-stone-100">
									{ent.canonical_name}
								</span>
								<span class="text-[11px] capitalize text-stone-500 dark:text-stone-400">
									({ent.entity_type})
								</span>
							</div>
							{#if Object.keys(ent.attributes || {}).length > 0}
								<p class="mt-0.5 truncate text-[11px] text-stone-500 dark:text-stone-400">
									{Object.entries(ent.attributes)
										.slice(0, 3)
										.map(([k, v]) => `${k.replace(/_/g, ' ')}: ${v}`)
										.join(' • ')}
								</p>
							{/if}
						</div>
						{#if ent.action === 'created'}
							<button
								type="button"
								onclick={() => removeDerivedEntity(ent.id)}
								title="Remove from Directory"
								class="rounded p-1 text-stone-400 hover:bg-red-100 hover:text-red-700 dark:hover:bg-red-950/60 dark:hover:text-red-400"
							>
								<Trash2 class="h-3.5 w-3.5" />
							</button>
						{/if}
					</div>
				{/each}
			</div>
		</div>
	{/if}

	<!-- Extracted Dated Events with Quick Edit / Delete -->
	{#if events.length > 0}
		<div class="mt-3 space-y-2 border-t border-emerald-200/70 pt-3 dark:border-emerald-900/50">
			<p class="text-[11px] font-semibold tracking-wider text-emerald-900/70 uppercase dark:text-emerald-300/80">
				Extracted Timeline Events ({events.length})
			</p>
			{#each events as ev (ev.id)}
				<div
					class="rounded-xl border border-stone-200/80 bg-white/95 p-3 dark:border-stone-800 dark:bg-[#1e1e1c]"
				>
					{#if editingEventId === ev.id}
						<div class="space-y-2">
							<input
								type="text"
								bind:value={editTitle}
								placeholder="Event title"
								class="w-full rounded-lg border border-stone-300 bg-stone-50 px-2.5 py-1.5 text-xs text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
							/>
							<div class="grid grid-cols-2 gap-2">
								<input
									type="date"
									bind:value={editDate}
									class="rounded-lg border border-stone-300 bg-stone-50 px-2.5 py-1.5 text-xs text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
								/>
								<input
									type="text"
									bind:value={editProvider}
									placeholder="Provider / location"
									class="rounded-lg border border-stone-300 bg-stone-50 px-2.5 py-1.5 text-xs text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
								/>
							</div>
							<div class="flex justify-end gap-1.5">
								<button
									type="button"
									onclick={() => (editingEventId = null)}
									class="inline-flex items-center gap-1 rounded-lg px-2.5 py-1 text-xs text-stone-600 hover:bg-stone-100 dark:text-stone-300 dark:hover:bg-stone-800"
								>
									<X class="h-3.5 w-3.5" />
									Cancel
								</button>
								<button
									type="button"
									disabled={saving}
									onclick={() => saveEventEdit(ev.id)}
									class="inline-flex items-center gap-1 rounded-lg bg-emerald-700 px-2.5 py-1 text-xs font-medium text-white hover:bg-emerald-800 disabled:opacity-50"
								>
									<Check class="h-3.5 w-3.5" />
									Save
								</button>
							</div>
						</div>
					{:else}
						<div class="flex items-start justify-between gap-2">
							<div class="min-w-0">
								<div class="flex items-center gap-2">
									<span class="text-xs font-semibold text-stone-900 dark:text-stone-100">
										{ev.title}
									</span>
								</div>
								<div class="mt-0.5 flex flex-wrap items-center gap-2 text-[11px] text-stone-500 dark:text-stone-400">
									<span class="inline-flex items-center gap-1">
										<Calendar class="h-3 w-3" />
										{formatShortDate(ev.event_date)}
									</span>
									{#if ev.provider_or_location}
										<span>• {ev.provider_or_location}</span>
									{/if}
								</div>
								{#if ev.details}
									<p class="mt-1 text-xs text-stone-600 dark:text-stone-300">{ev.details}</p>
								{/if}
							</div>
							<div class="flex shrink-0 items-center gap-0.5">
								<button
									type="button"
									onclick={() => startEditEvent(ev)}
									aria-label="Edit event"
									class="rounded p-1 text-stone-400 hover:bg-stone-100 hover:text-stone-700 dark:hover:bg-stone-800 dark:hover:text-stone-200"
								>
									<Pencil class="h-3.5 w-3.5" />
								</button>
								<button
									type="button"
									onclick={() => removeEvent(ev.id)}
									aria-label="Delete event"
									class="rounded p-1 text-stone-400 hover:bg-red-100 hover:text-red-700 dark:hover:bg-red-950/60 dark:hover:text-red-400"
								>
									<Trash2 class="h-3.5 w-3.5" />
								</button>
							</div>
						</div>
					{/if}
				</div>
			{/each}
		</div>
	{/if}

	{#if error}
		<p class="mt-2 text-xs text-red-600 dark:text-red-400">{error}</p>
	{/if}
</div>
{/if}
