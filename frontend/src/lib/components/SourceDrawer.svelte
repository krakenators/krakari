<script lang="ts">
	import {
		BookOpen,
		Calendar,
		Check,
		Download,
		ExternalLink,
		FileText,
		Globe,
		History,
		Loader2,
		Lock,
		Pencil,
		RotateCcw,
		ShoppingCart,
		Tag,
		Trash2,
		X
	} from 'lucide-svelte';
	import { goto } from '$app/navigation';
	import { api } from '$lib/api/client';
	import type { DocumentDetail } from '$lib/api/types';
	import { appState } from '$lib/stores/user.svelte';
	import { formatShortDate, renderMarkdown, safeHttpUrl } from '$lib/utils/markdown';

	const DOC_CATEGORIES = [
		'medical',
		'dental',
		'pet',
		'home',
		'car',
		'finance',
		'travel',
		'school',
		'general'
	];

	let doc = $state<DocumentDetail | null>(null);
	let loading = $state<boolean>(false);
	let error = $state<string | null>(null);
	let deleting = $state<boolean>(false);
	let togglingVisibility = $state<boolean>(false);
	let clearingSupersede = $state<boolean>(false);
	let addingGroceries = $state<boolean>(false);
	let groceryToast = $state<string | null>(null);

	let isRecipe = $derived(
		Boolean(doc && (doc.domain === 'kitchen' || doc.category === 'recipe'))
	);

	function openInKitchen() {
		if (!doc) return;
		const id = doc.id;
		appState.closeSourceDrawer();
		goto(`/kitchen?tab=recipes&recipe=${encodeURIComponent(id)}`);
	}

	async function addRecipeToGroceries() {
		if (!doc || addingGroceries) return;
		addingGroceries = true;
		groceryToast = null;
		error = null;
		try {
			const res = await api.recipeToList(doc.id, 'Groceries');
			groceryToast = `Added ${res.added_count} ingredients to ${res.list.name}`;
		} catch (err) {
			error = err instanceof Error ? err.message : 'Failed to add ingredients to Groceries';
		} finally {
			addingGroceries = false;
		}
	}

	let editing = $state<boolean>(false);
	let saving = $state<boolean>(false);
	let editTitle = $state('');
	let editSummary = $state('');
	let editCategory = $state('general');
	let editEntities = $state('');
	let editTags = $state('');

	$effect(() => {
		const id = appState.activeSourceDocId;
		if (!id) {
			doc = null;
			error = null;
			editing = false;
			return;
		}
		loading = true;
		error = null;
		editing = false;
		groceryToast = null;
		api
			.getDocument(id)
			.then((res) => {
				doc = res;
			})
			.catch((err) => {
				error = err instanceof Error ? err.message : 'Failed to load document';
			})
			.finally(() => {
				loading = false;
			});
	});

	function beginEdit() {
		if (!doc) return;
		editTitle = doc.title || '';
		editSummary = doc.summary || '';
		editCategory = doc.category || 'general';
		editEntities = (doc.entities?.length ? doc.entities : doc.people || []).join(', ');
		editTags = (doc.tags || []).join(', ');
		editing = true;
		error = null;
	}

	async function saveEdit() {
		if (!doc || !editTitle.trim()) return;
		saving = true;
		error = null;
		try {
			const parsedEntities = editEntities
				.split(',')
				.map((s) => s.trim())
				.filter(Boolean);
			const parsedTags = editTags
				.split(',')
				.map((s) => s.trim().toLowerCase())
				.filter(Boolean);
			const updated = await api.updateDocument(doc.id, {
				title: editTitle.trim(),
				summary: editSummary.trim() || null,
				category: editCategory,
				entities: parsedEntities,
				people: parsedEntities,
				tags: parsedTags
			});
			doc = updated;
			editing = false;
			appState.notifyRecordsChanged();
		} catch (err) {
			error = err instanceof Error ? err.message : 'Failed to update document';
		} finally {
			saving = false;
		}
	}

	async function cycleVisibility() {
		if (!doc || togglingVisibility) return;
		togglingVisibility = true;
		error = null;
		try {
			const order = appState.availableCircles.filter(
				(c) => c === 'household' || c === 'private' || appState.currentUserCircles.includes(c)
			);
			const curr = doc.visibility || 'household';
			const idx = order.indexOf(curr);
			const nextVis = order[(idx + 1) % order.length] || 'household';
			doc = await api.updateDocument(doc.id, { visibility: nextVis });
			appState.notifyRecordsChanged();
		} catch (err) {
			error = err instanceof Error ? err.message : 'Failed to update visibility';
		} finally {
			togglingVisibility = false;
		}
	}

	async function handleClearSupersede(targetDocumentId: string) {
		if (!doc || clearingSupersede) return;
		clearingSupersede = true;
		error = null;
		try {
			await api.clearDocumentSupersede(targetDocumentId);
			doc = await api.getDocument(doc.id);
			appState.notifyRecordsChanged();
		} catch (err) {
			error = err instanceof Error ? err.message : 'Failed to restore superseded record';
		} finally {
			clearingSupersede = false;
		}
	}

	async function handleDelete() {
		if (!doc || !confirm(`Delete "${doc.title || 'this document'}" and its extracted events?`)) return;
		deleting = true;
		try {
			await api.deleteDocument(doc.id);
			appState.notifyRecordsChanged();
			appState.closeSourceDrawer();
		} catch (err) {
			error = err instanceof Error ? err.message : 'Failed to delete document';
		} finally {
			deleting = false;
		}
	}

	function handleDrawerKeydown(e: KeyboardEvent) {
		if (appState.activeSourceDocId && e.key === 'Escape') {
			e.preventDefault();
			appState.closeSourceDrawer();
		}
	}
</script>

<svelte:window onkeydown={handleDrawerKeydown} />

{#if appState.activeSourceDocId}
	<div class="fixed inset-0 z-50 flex items-end justify-end md:items-stretch">
		<!-- Backdrop -->
		<button
			type="button"
			aria-label="Close source drawer"
			onclick={() => appState.closeSourceDrawer()}
			class="fixed inset-0 bg-stone-950/45 backdrop-blur-[2px] transition"
		></button>

		<!-- Mobile Bottom Sheet -> Desktop Side Drawer -->
		<div
			class="pb-safe relative z-10 flex max-h-[88dvh] w-full flex-col overflow-hidden rounded-t-3xl border-t border-stone-200 bg-[#faf8f5] shadow-2xl md:h-full md:max-h-none md:max-w-lg md:rounded-none md:border-t-0 md:border-l dark:border-stone-700/90 dark:bg-[#1a1a18]"
		>
			<div class="flex shrink-0 justify-center pt-2.5 pb-0.5 md:hidden">
				<div class="h-1 w-10 rounded-full bg-stone-300 dark:bg-stone-600"></div>
			</div>
			<div
				class="flex items-start justify-between gap-3 border-b border-stone-200/80 px-5 py-4 dark:border-stone-800"
			>
				<div class="min-w-0">
					<div class="flex items-center gap-2 text-xs font-medium text-amber-700 dark:text-amber-400">
						<FileText class="h-3.5 w-3.5" />
						<span class="uppercase">{doc?.source_type || 'Document'}</span>
						{#if doc?.category}
							<span>•</span>
							<span class="capitalize">{doc.category}</span>
						{/if}
					</div>
					<h2 class="mt-1 truncate text-base font-semibold text-stone-900 dark:text-stone-100">
						{doc?.title || (loading ? 'Loading document…' : 'Document Details')}
					</h2>
					{#if doc?.doc_date || doc?.ingested_at}
						<p class="mt-0.5 text-xs text-stone-500 dark:text-stone-400">
							{formatShortDate(doc.doc_date || doc.ingested_at)}
							{#if doc.ingested_by}
								• Saved by {doc.ingested_by}
							{/if}
						</p>
					{/if}
				</div>
				<div class="flex shrink-0 items-center gap-1">
					{#if doc && !editing}
						<button
							type="button"
							disabled={togglingVisibility}
							onclick={cycleVisibility}
							title="Click to switch sharing circle (Household / Parents / Private)"
							class="inline-flex items-center gap-1 rounded-full border px-2 py-1 text-[11px] font-medium capitalize transition disabled:opacity-40 {doc.visibility === 'private'
								? 'border-stone-300 bg-stone-100 text-stone-700 hover:bg-stone-200/70 dark:border-stone-700 dark:bg-stone-800 dark:text-stone-200'
								: doc.visibility && doc.visibility !== 'household'
									? 'border-violet-200 bg-violet-50 text-violet-900 hover:bg-violet-100 dark:border-violet-500/30 dark:bg-violet-500/15 dark:text-violet-200'
									: 'border-amber-200/90 bg-amber-50/80 text-amber-900 hover:bg-amber-100/80 dark:border-amber-500/30 dark:bg-amber-500/15 dark:text-amber-300'}"
						>
							{#if togglingVisibility}
								<Loader2 class="h-3 w-3 animate-spin" />
							{:else if doc.visibility === 'private'}
								<Lock class="h-3 w-3" />
								<span>Private</span>
							{:else}
								<Globe class="h-3 w-3" />
								<span>{doc.visibility || 'Household'}</span>
							{/if}
						</button>
						<button
							type="button"
							onclick={beginEdit}
							title="Edit metadata"
							class="rounded-lg p-1.5 text-stone-500 hover:bg-stone-200/70 hover:text-stone-900 dark:text-stone-400 dark:hover:bg-stone-800 dark:hover:text-stone-100"
						>
							<Pencil class="h-4 w-4" />
						</button>
					{/if}
					<button
						type="button"
						onclick={() => appState.closeSourceDrawer()}
						aria-label="Close"
						class="rounded-lg p-1.5 text-stone-500 hover:bg-stone-200/70 dark:text-stone-400 dark:hover:bg-stone-800"
					>
						<X class="h-5 w-5" />
					</button>
				</div>
			</div>

			<div class="flex-1 space-y-5 overflow-y-auto px-5 py-4">
				{#if loading}
					<div class="space-y-3">
						<div class="h-4 w-3/4 animate-pulse rounded bg-stone-200 dark:bg-stone-800"></div>
						<div class="h-20 animate-pulse rounded-xl bg-stone-200/80 dark:bg-stone-800/80"></div>
						<div class="h-36 animate-pulse rounded-xl bg-stone-200/60 dark:bg-stone-800/60"></div>
					</div>
				{:else if error}
					<div
						class="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800 dark:border-red-900/60 dark:bg-red-950/40 dark:text-red-300"
					>
						{error}
					</div>
				{/if}

				{#if doc}
					{#if doc.superseded_by}
						<div
							class="rounded-2xl border border-amber-300/90 bg-amber-50/90 p-3.5 text-xs text-amber-950 dark:border-amber-500/40 dark:bg-amber-950/30 dark:text-amber-200"
						>
							<div class="flex items-start gap-2">
								<History class="mt-0.5 h-4 w-4 shrink-0 text-amber-700 dark:text-amber-400" />
								<div class="min-w-0 flex-1 space-y-2">
									<p class="leading-relaxed">
										<span class="font-semibold">Superseded</span> by
										<span class="font-semibold">
											{doc.superseded_by.title || 'a newer record'}
										</span>
										— archived from default search while preserved in history.
									</p>
									<div class="flex flex-wrap items-center gap-2">
										<button
											type="button"
											onclick={() =>
												doc?.superseded_by &&
												appState.openSourceDrawer(doc.superseded_by.document_id)}
											class="inline-flex items-center gap-1 rounded-lg bg-amber-700 px-2.5 py-1 text-[11px] font-medium text-white transition hover:bg-amber-800 dark:bg-amber-600 dark:text-stone-950 dark:hover:bg-amber-500"
										>
											<ExternalLink class="h-3 w-3" />
											<span>Open Newer Version</span>
										</button>
										<button
											type="button"
											disabled={clearingSupersede}
											onclick={() =>
												doc?.superseded_by &&
												handleClearSupersede(doc.superseded_by.document_id)}
											class="inline-flex items-center gap-1 rounded-lg border border-amber-300 bg-white px-2.5 py-1 text-[11px] font-medium text-amber-900 transition hover:bg-amber-100/70 disabled:opacity-50 dark:border-amber-500/40 dark:bg-stone-900 dark:text-amber-200 dark:hover:bg-stone-800"
										>
											<RotateCcw class="h-3 w-3" />
											<span>{clearingSupersede ? 'Restoring…' : 'Restore Record'}</span>
										</button>
									</div>
								</div>
							</div>
						</div>
					{:else if doc.supersedes_document_id}
						<div
							class="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-stone-200/90 bg-white px-3.5 py-2.5 text-xs text-stone-600 dark:border-stone-800 dark:bg-[#222220] dark:text-stone-300"
						>
							<div class="flex items-center gap-1.5">
								<History class="h-3.5 w-3.5 text-amber-600 dark:text-amber-400" />
								<span>Replaces an earlier archived record</span>
							</div>
							<div class="flex items-center gap-1.5">
								<button
									type="button"
									onclick={() =>
										doc?.supersedes_document_id &&
										appState.openSourceDrawer(doc.supersedes_document_id)}
									class="rounded-lg border border-stone-200 px-2 py-1 text-[11px] font-medium text-stone-700 hover:bg-stone-100 dark:border-stone-700 dark:text-stone-200 dark:hover:bg-stone-800"
								>
									View Older
								</button>
								<button
									type="button"
									disabled={clearingSupersede}
									onclick={() => doc && handleClearSupersede(doc.id)}
									class="inline-flex items-center gap-1 rounded-lg border border-stone-200 px-2 py-1 text-[11px] font-medium text-stone-600 hover:bg-stone-100 disabled:opacity-50 dark:border-stone-700 dark:text-stone-300 dark:hover:bg-stone-800"
								>
									<RotateCcw class="h-3 w-3" />
									<span>{clearingSupersede ? 'Undoing…' : 'Undo Link'}</span>
								</button>
							</div>
						</div>
					{/if}

					{#if editing}
						<form
							onsubmit={(e) => {
								e.preventDefault();
								saveEdit();
							}}
							class="space-y-3 rounded-2xl border border-amber-300/80 bg-white p-4 dark:border-amber-500/40 dark:bg-[#222220]"
						>
							<div class="text-xs font-semibold tracking-wider text-amber-800 uppercase dark:text-amber-400">
								Edit Document Metadata
							</div>
							<label class="block text-xs text-stone-500 dark:text-stone-400">
								Title
								<input
									type="text"
									required
									bind:value={editTitle}
									class="mt-1 w-full rounded-xl border border-stone-300 bg-stone-50 px-3 py-2 text-sm text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
								/>
							</label>
							<label class="block text-xs text-stone-500 dark:text-stone-400">
								Category
								<select
									bind:value={editCategory}
									class="mt-1 w-full rounded-xl border border-stone-300 bg-stone-50 px-3 py-2 text-sm text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
								>
									{#each DOC_CATEGORIES as cat (cat)}
										<option value={cat}>{cat}</option>
									{/each}
								</select>
							</label>
							<label class="block text-xs text-stone-500 dark:text-stone-400">
								Summary
								<textarea
									rows={3}
									bind:value={editSummary}
									class="mt-1 w-full rounded-xl border border-stone-300 bg-stone-50 px-3 py-2 text-xs text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
								></textarea>
							</label>
							<label class="block text-xs text-stone-500 dark:text-stone-400">
								Entities / People (comma-separated)
								<input
									type="text"
									bind:value={editEntities}
									placeholder="Alex, Buddy, 2021 Subaru Outback"
									class="mt-1 w-full rounded-xl border border-stone-300 bg-stone-50 px-3 py-2 text-xs text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
								/>
							</label>
							<label class="block text-xs text-stone-500 dark:text-stone-400">
								Tags (comma-separated)
								<input
									type="text"
									bind:value={editTags}
									placeholder="warranty, receipt"
									class="mt-1 w-full rounded-xl border border-stone-300 bg-stone-50 px-3 py-2 text-xs text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
								/>
							</label>
							<div class="flex justify-end gap-2 pt-1">
								<button
									type="button"
									onclick={() => (editing = false)}
									class="rounded-xl px-3 py-1.5 text-xs font-medium text-stone-600 hover:bg-stone-100 dark:text-stone-300 dark:hover:bg-stone-800"
								>
									Cancel
								</button>
								<button
									type="submit"
									disabled={saving}
									class="inline-flex items-center gap-1 rounded-xl bg-amber-700 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-amber-800 disabled:opacity-50 dark:bg-amber-600 dark:text-stone-950"
								>
									<Check class="h-3.5 w-3.5" />
									<span>{saving ? 'Saving…' : 'Save Changes'}</span>
								</button>
							</div>
						</form>
					{/if}

					<!-- Inline Photo Preview for Vision OCR images -->
					{#if doc.file_url && (doc.source_type === 'photo' || doc.mime_type?.startsWith('image/'))}
						<div class="overflow-hidden rounded-2xl border border-stone-200/80 bg-stone-100 dark:border-stone-800 dark:bg-stone-900">
							<img
								src={doc.file_url}
								alt={doc.title || 'Uploaded photo'}
								class="max-h-72 w-full object-contain"
							/>
						</div>
					{/if}

					<!-- Kitchen Recipe Deep-Link & Quick Actions -->
					{#if isRecipe}
						<div class="space-y-2 rounded-2xl border border-amber-200/80 bg-amber-50/60 p-3 dark:border-amber-500/30 dark:bg-amber-950/20">
							<div class="flex flex-wrap items-center gap-2">
								<button
									type="button"
									onclick={openInKitchen}
									class="inline-flex items-center gap-1.5 rounded-xl bg-stone-900 px-3 py-1.5 text-xs font-medium text-white shadow-2xs transition hover:bg-stone-800 dark:bg-amber-600 dark:text-stone-950 dark:hover:bg-amber-500"
								>
									<BookOpen class="h-3.5 w-3.5" />
									<span>Open in Kitchen Recipes</span>
								</button>
								<button
									type="button"
									disabled={addingGroceries}
									onclick={addRecipeToGroceries}
									class="inline-flex items-center gap-1.5 rounded-xl border border-amber-300/90 bg-white px-3 py-1.5 text-xs font-medium text-amber-950 transition hover:bg-amber-100/70 disabled:opacity-50 dark:border-amber-500/40 dark:bg-stone-900 dark:text-amber-200 dark:hover:bg-stone-800"
								>
									<ShoppingCart class="h-3.5 w-3.5" />
									<span>{addingGroceries ? 'Adding…' : '+ Add to Groceries'}</span>
								</button>
								{#if safeHttpUrl(doc.external_url)}
									<a
										href={safeHttpUrl(doc.external_url)!}
										target="_blank"
										rel="noopener noreferrer"
										class="inline-flex items-center gap-1.5 rounded-xl border border-stone-300 bg-white px-3 py-1.5 text-xs font-medium text-stone-700 transition hover:bg-stone-100 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200 dark:hover:bg-stone-800"
									>
										<ExternalLink class="h-3.5 w-3.5" />
										<span>Original Page</span>
									</a>
								{/if}
							</div>
							{#if groceryToast}
								<p class="flex items-center gap-1 text-xs font-medium text-emerald-700 dark:text-emerald-400">
									<Check class="h-3.5 w-3.5" />
									<span>{groceryToast}</span>
								</p>
							{/if}
						</div>
					{/if}

					<!-- Proxied Garage file actions & Paperless-ngx companion link -->
					{#if doc.file_url || typeof doc.metadata?.paperless_url === 'string'}
						<div class="flex flex-wrap items-center gap-2">
							{#if doc.file_url}
								<a
									href={doc.file_url}
									target="_blank"
									rel="noopener noreferrer"
									class="inline-flex items-center gap-1.5 rounded-xl bg-amber-700 px-3.5 py-2 text-xs font-medium text-white shadow-xs transition hover:bg-amber-800 dark:bg-amber-600 dark:text-stone-950 dark:hover:bg-amber-500"
								>
									<ExternalLink class="h-3.5 w-3.5" />
									<span>Preview Original File</span>
								</a>
								<a
									href={`${doc.file_url}?download=true`}
									class="inline-flex items-center gap-1.5 rounded-xl border border-stone-300 bg-white px-3.5 py-2 text-xs font-medium text-stone-700 transition hover:bg-stone-100 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200 dark:hover:bg-stone-800"
								>
									<Download class="h-3.5 w-3.5" />
									<span>Download</span>
								</a>
							{/if}
							{#if typeof doc.metadata?.paperless_url === 'string' && safeHttpUrl(doc.metadata.paperless_url)}
								<a
									href={safeHttpUrl(doc.metadata.paperless_url)!}
									target="_blank"
									rel="noopener noreferrer"
									class="inline-flex items-center gap-1.5 rounded-xl border border-emerald-300 bg-emerald-50 px-3.5 py-2 text-xs font-medium text-emerald-900 transition hover:bg-emerald-100 dark:border-emerald-700/70 dark:bg-emerald-950/40 dark:text-emerald-300 dark:hover:bg-emerald-900/50"
								>
									<ExternalLink class="h-3.5 w-3.5" />
									<span>Open in Paperless-ngx</span>
								</a>
							{/if}
						</div>
					{/if}

					{#if doc.summary}
						<div
							class="rounded-xl border border-stone-200/80 bg-white p-3.5 text-sm leading-relaxed text-stone-700 dark:border-stone-800 dark:bg-[#222220] dark:text-stone-200"
						>
							<div class="mb-1 text-[11px] font-semibold tracking-wider text-stone-400 uppercase">
								Summary
							</div>
							{doc.summary}
						</div>
					{/if}

					<!-- Entities & Tags -->
					{#if (doc.entities?.length || doc.people?.length || doc.tags?.length)}
						<div class="flex flex-wrap gap-1.5">
							{#each doc.entities?.length ? doc.entities : doc.people as ent (ent)}
								<span
									class="inline-flex items-center rounded-full bg-amber-100/80 px-2.5 py-0.5 text-xs font-medium text-amber-900 dark:bg-amber-500/20 dark:text-amber-300"
								>
									{ent}
								</span>
							{/each}
							{#each doc.tags || [] as tag (tag)}
								<span
									class="inline-flex items-center gap-1 rounded-full bg-stone-200/70 px-2.5 py-0.5 text-xs text-stone-600 dark:bg-stone-800 dark:text-stone-300"
								>
									<Tag class="h-3 w-3 opacity-70" />
									{tag}
								</span>
							{/each}
						</div>
					{/if}

					<!-- Linked Events -->
					{#if doc.events && doc.events.length > 0}
						<div>
							<h3
								class="mb-2 text-xs font-semibold tracking-wider text-stone-500 uppercase dark:text-stone-400"
							>
								Extracted Timeline Events ({doc.events.length})
							</h3>
							<div class="space-y-2">
								{#each doc.events as ev (ev.id)}
									<div
										class="rounded-xl border border-stone-200/80 bg-white p-3 dark:border-stone-800 dark:bg-[#222220]"
									>
										<div class="flex items-center justify-between gap-2">
											<span class="text-sm font-medium text-stone-900 dark:text-stone-100">
												{ev.title}
											</span>
											<span
												class="inline-flex shrink-0 items-center gap-1 text-xs text-stone-500 dark:text-stone-400"
											>
												<Calendar class="h-3 w-3" />
												{formatShortDate(ev.event_date)}
											</span>
										</div>
										{#if ev.provider_or_location}
											<p class="mt-0.5 text-xs text-amber-800 dark:text-amber-400">
												{ev.provider_or_location}
											</p>
										{/if}
										{#if ev.details}
											<p class="mt-1 text-xs leading-relaxed text-stone-600 dark:text-stone-300">
												{ev.details}
											</p>
										{/if}
									</div>
								{/each}
							</div>
						</div>
					{/if}

					<!-- Full Text (Rendered Markdown for Recipes, Raw Text otherwise) -->
					<div>
						<h3
							class="mb-2 text-xs font-semibold tracking-wider text-stone-500 uppercase dark:text-stone-400"
						>
							{isRecipe ? 'Recipe' : 'Original Text'}
						</h3>
						{#if isRecipe}
							<div
								class="prose-brain max-h-[32rem] overflow-y-auto rounded-xl border border-stone-200/80 bg-white p-4 text-sm text-stone-800 dark:border-stone-800 dark:bg-[#222220] dark:text-stone-200"
							>
								<!-- eslint-disable-next-line svelte/no-at-html-tags -->
								{@html renderMarkdown(doc.raw_text || doc.summary || '')}
							</div>
						{:else}
							<pre
								class="max-h-96 overflow-y-auto rounded-xl border border-stone-200/80 bg-white p-3.5 font-sans text-xs leading-relaxed whitespace-pre-wrap text-stone-700 dark:border-stone-800 dark:bg-[#222220] dark:text-stone-300">{doc.raw_text}</pre>
						{/if}
					</div>
				{/if}
			</div>

			{#if doc}
				<div
					class="flex items-center justify-between border-t border-stone-200/80 px-5 py-3 dark:border-stone-800"
				>
					<span class="text-[11px] text-stone-400">ID: {doc.id.slice(0, 8)}</span>
					<button
						type="button"
						disabled={deleting}
						onclick={handleDelete}
						class="inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-medium text-red-600 transition hover:bg-red-50 dark:text-red-400 dark:hover:bg-red-950/40"
					>
						<Trash2 class="h-3.5 w-3.5" />
						<span>{deleting ? 'Deleting…' : 'Delete Record'}</span>
					</button>
				</div>
			{/if}
		</div>
	</div>
{/if}
