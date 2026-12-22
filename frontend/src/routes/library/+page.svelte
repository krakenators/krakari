<script lang="ts">
	import {
		BookOpen,
		Download,
		ExternalLink,
		FileText,
		Loader2,
		Lock,
		Mail,
		Paperclip,
		Search,
		Sparkles,
		Tag,
		Trash2,
		Upload,
		X
	} from 'lucide-svelte';
	import { api } from '$lib/api/client';
	import type { DocumentSummary, SearchChunkHit } from '$lib/api/types';
	import { appState } from '$lib/stores/user.svelte';
	import { formatShortDate } from '$lib/utils/markdown';

	const PAGE_SIZE = 40;
	const DOC_CATEGORIES = [
		{ value: '', label: 'All Categories' },
		{ value: 'medical', label: 'Medical' },
		{ value: 'dental', label: 'Dental' },
		{ value: 'pet', label: 'Pet / Vet' },
		{ value: 'home', label: 'Home' },
		{ value: 'car', label: 'Car' },
		{ value: 'finance', label: 'Finance' },
		{ value: 'travel', label: 'Travel' },
		{ value: 'general', label: 'General' }
	];

	let docs = $state<DocumentSummary[]>([]);
	let searchChunks = $state<SearchChunkHit[]>([]);
	let loading = $state(true);
	let loadingMore = $state(false);
	let hasMore = $state(false);
	let uploading = $state(false);
	let errorMsg = $state<string | null>(null);

	let query = $state('');
	let semanticMode = $state(false);
	let selectedCategory = $state('');
	let selectedEntity = $state('');
	let selectedVisibility = $state<string>('');
	let filesOnly = $state(false);
	let fileInputEl = $state<HTMLInputElement | null>(null);

	let entityChips = $derived(appState.entities.map((e) => e.canonical_name));
	let visibleDocs = $derived(filesOnly ? docs.filter((d) => Boolean(d.file_url || d.s3_key)) : docs);

	async function loadDocuments(reset = true) {
		if (semanticMode && query.trim()) {
			await runSemanticSearch();
			return;
		}
		searchChunks = [];
		if (reset) {
			loading = true;
			errorMsg = null;
		} else {
			loadingMore = true;
		}
		try {
			const offset = reset ? 0 : docs.length;
			const batch = await api.listDocuments({
				limit: PAGE_SIZE,
				offset,
				category: selectedCategory || undefined,
				entity: selectedEntity || undefined,
				search: query.trim() || undefined,
				visibility: selectedVisibility || undefined
			});
			docs = reset ? batch : [...docs, ...batch];
			hasMore = batch.length === PAGE_SIZE;
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to load library';
		} finally {
			loading = false;
			loadingMore = false;
		}
	}

	async function runSemanticSearch() {
		if (!query.trim()) {
			searchChunks = [];
			await loadDocuments(true);
			return;
		}
		loading = true;
		errorMsg = null;
		try {
			const res = await api.hybridSearch({
				query: query.trim(),
				category: selectedCategory || undefined,
				entity: selectedEntity || undefined,
				limit: 15
			});
			searchChunks = res.chunks;
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Semantic search failed';
		} finally {
			loading = false;
		}
	}

	$effect(() => {
		void selectedCategory;
		void selectedEntity;
		void selectedVisibility;
		void appState.currentUser;
		void appState.recordsVersion;
		if (!semanticMode || !query.trim()) {
			loadDocuments(true);
		} else {
			runSemanticSearch();
		}
	});

	async function handleUploadFile(e: Event) {
		const input = e.currentTarget as HTMLInputElement;
		const file = input.files?.[0];
		input.value = '';
		if (!file) return;

		uploading = true;
		errorMsg = null;
		try {
			const res = await api.ingestFile({
				file,
				category: selectedCategory || undefined,
				entities: selectedEntity ? [selectedEntity] : undefined
			});
			appState.notifyRecordsChanged();
			appState.openSourceDrawer(res.document_id);
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'File upload failed';
		} finally {
			uploading = false;
		}
	}

	async function handleDelete(doc: DocumentSummary, e: MouseEvent) {
		e.stopPropagation();
		if (!confirm(`Delete "${doc.title || 'this document'}" and its stored file/events?`)) return;
		try {
			await api.deleteDocument(doc.id);
			docs = docs.filter((d) => d.id !== doc.id);
			searchChunks = searchChunks.filter((c) => c.document_id !== doc.id);
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to delete document';
		}
	}

	function iconForSource(sourceType: string, hasFile: boolean) {
		if (sourceType === 'email') return Mail;
		if (hasFile) return Paperclip;
		return FileText;
	}
</script>

<div class="flex-1 overflow-y-auto px-4 py-6 md:px-8">
	<div class="mx-auto max-w-3xl space-y-5 pb-10">
		<!-- Hidden file upload input -->
		<input
			bind:this={fileInputEl}
			type="file"
			accept=".pdf,.txt,.eml,.md,.csv,.json,image/*,application/pdf,text/plain,message/rfc822"
			class="hidden"
			onchange={handleUploadFile}
		/>

		<!-- Header -->
		<div class="flex flex-wrap items-center justify-between gap-3">
			<div>
				<h1 class="text-xl font-semibold tracking-tight text-stone-900 sm:text-2xl dark:text-stone-100">
					Library
				</h1>
				<p class="text-xs text-stone-500 dark:text-stone-400">
					Searchable archive of notes, receipts, emails, and PDFs stored in Garage.
				</p>
			</div>
			<button
				type="button"
				disabled={uploading}
				onclick={() => fileInputEl?.click()}
				class="inline-flex items-center gap-1.5 rounded-xl bg-stone-900 px-3.5 py-2 text-xs font-medium text-stone-50 shadow-xs transition hover:bg-stone-800 disabled:opacity-50 dark:bg-amber-600 dark:text-stone-950 dark:hover:bg-amber-500"
			>
				{#if uploading}
					<Loader2 class="h-3.5 w-3.5 animate-spin" />
					<span>Uploading…</span>
				{:else}
					<Upload class="h-3.5 w-3.5" />
					<span>Upload File</span>
				{/if}
			</button>
		</div>

		<!-- Search Bar + Mode Toggle -->
		<form
			onsubmit={(e) => {
				e.preventDefault();
				loadDocuments(true);
			}}
			class="flex flex-col gap-2 sm:flex-row"
		>
			<div class="relative flex-1">
				<Search class="pointer-events-none absolute top-1/2 left-3.5 h-4 w-4 -translate-y-1/2 text-stone-400" />
				<input
					type="text"
					bind:value={query}
					placeholder={semanticMode ? 'Hybrid AI search (concepts, specs, medications)…' : 'Filter by title, summary, or text…'}
					class="w-full rounded-2xl border border-stone-200/90 bg-white py-2.5 pr-9 pl-10 text-sm text-stone-900 shadow-2xs outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-[#1d1d1b] dark:text-stone-100"
				/>
				{#if query}
					<button
						type="button"
						aria-label="Clear search"
						onclick={() => {
							query = '';
							searchChunks = [];
							loadDocuments(true);
						}}
						class="absolute top-1/2 right-2.5 -translate-y-1/2 rounded-full p-1 text-stone-400 hover:bg-stone-100 dark:hover:bg-stone-800"
					>
						<X class="h-3.5 w-3.5" />
					</button>
				{/if}
			</div>

			<div class="flex items-center gap-2">
				<button
					type="button"
					onclick={() => {
						semanticMode = !semanticMode;
						loadDocuments(true);
					}}
					class="inline-flex items-center gap-1.5 rounded-2xl border px-3.5 py-2.5 text-xs font-medium transition {semanticMode
						? 'border-amber-400 bg-amber-50 text-amber-950 dark:border-amber-500/60 dark:bg-amber-500/15 dark:text-amber-300'
						: 'border-stone-200 bg-white text-stone-600 hover:bg-stone-50 dark:border-stone-700 dark:bg-[#1d1d1b] dark:text-stone-300'}"
					title="Use Ollama hybrid vector + full-text search"
				>
					<Sparkles class="h-3.5 w-3.5" />
					<span>AI Search</span>
				</button>

				<button
					type="submit"
					class="rounded-2xl bg-stone-900 px-4 py-2.5 text-xs font-medium text-stone-50 hover:bg-stone-800 dark:bg-stone-100 dark:text-stone-900 dark:hover:bg-white"
				>
					Search
				</button>
			</div>
		</form>

		<!-- Filter Controls -->
		<div class="flex flex-wrap items-center gap-2">
			<select
				aria-label="Filter by category"
				bind:value={selectedCategory}
				class="rounded-full border border-stone-200 bg-white px-3 py-1 text-xs font-medium text-stone-700 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-[#1d1d1b] dark:text-stone-200"
			>
				{#each DOC_CATEGORIES as cat (cat.value)}
					<option value={cat.value}>{cat.label}</option>
				{/each}
			</select>

			<button
				type="button"
				onclick={() => (filesOnly = !filesOnly)}
				class="inline-flex items-center gap-1 rounded-full px-3 py-1 text-xs font-medium transition {filesOnly
					? 'bg-amber-700 text-white dark:bg-amber-600 dark:text-stone-950'
					: 'border border-stone-200 bg-white text-stone-600 hover:bg-stone-100 dark:border-stone-700 dark:bg-[#1d1d1b] dark:text-stone-300'}"
			>
				<Paperclip class="h-3 w-3" />
				<span>Files Only</span>
			</button>

			<div class="inline-flex items-center rounded-full border border-stone-200 bg-white p-0.5 dark:border-stone-700 dark:bg-[#1d1d1b]">
				{#each [
					{ value: '', label: 'All' },
					...appState.availableCircles
						.filter((c) => c === 'household' || c === 'private' || appState.currentUserCircles.includes(c))
						.map((c) => ({ value: c, label: c.charAt(0).toUpperCase() + c.slice(1) }))
				] as opt (opt.value)}
					<button
						type="button"
						onclick={() => (selectedVisibility = opt.value)}
						class="inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-xs font-medium transition {selectedVisibility === opt.value
							? 'bg-stone-900 text-stone-50 dark:bg-amber-600 dark:text-stone-950'
							: 'text-stone-600 hover:text-stone-900 dark:text-stone-300 dark:hover:text-stone-100'}"
					>
						{#if opt.value === 'private'}
							<Lock class="h-2.5 w-2.5" />
						{/if}
						<span>{opt.label}</span>
					</button>
				{/each}
			</div>

			{#each entityChips.slice(0, 8) as name (name)}
				<button
					type="button"
					onclick={() => (selectedEntity = selectedEntity === name ? '' : name)}
					class="rounded-full px-3 py-1 text-xs font-medium transition {selectedEntity === name
						? 'bg-stone-900 text-stone-50 dark:bg-amber-600 dark:text-stone-950'
						: 'border border-stone-200 bg-white text-stone-600 hover:bg-stone-100 dark:border-stone-700 dark:bg-[#1d1d1b] dark:text-stone-300'}"
				>
					{name}
				</button>
			{/each}
		</div>

		{#if errorMsg}
			<div
				class="rounded-2xl border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-800 dark:border-red-900/60 dark:bg-red-950/40 dark:text-red-300"
			>
				{errorMsg}
			</div>
		{/if}

		<!-- Results -->
		{#if loading}
			<div class="space-y-2.5">
				{#each [1, 2, 3, 4] as n (n)}
					<div class="h-22 animate-pulse rounded-2xl bg-stone-200/70 dark:bg-stone-800/70"></div>
				{/each}
			</div>
		{:else if semanticMode && query.trim()}
			{#if searchChunks.length === 0}
				<div
					class="rounded-2xl border border-dashed border-stone-300 p-10 text-center dark:border-stone-700"
				>
					<Sparkles class="mx-auto h-7 w-7 text-stone-400" />
					<p class="mt-2 text-sm font-medium text-stone-700 dark:text-stone-300">
						No semantic matches for "{query}"
					</p>
				</div>
			{:else}
				<div class="space-y-2.5">
					<p class="text-xs text-stone-500 dark:text-stone-400">
						Showing {searchChunks.length} hybrid vector + keyword matches
					</p>
					{#each searchChunks as hit (`${hit.document_id}-${hit.chunk_index}`)}
						<button
							type="button"
							onclick={() => appState.openSourceDrawer(hit.document_id)}
							class="block w-full rounded-2xl border border-stone-200/80 bg-white p-4 text-left shadow-2xs transition hover:border-amber-400/80 dark:border-stone-800 dark:bg-[#1d1d1b] dark:hover:border-amber-500/50"
						>
							<div class="flex items-start justify-between gap-2">
								<span class="text-sm font-semibold text-stone-900 dark:text-stone-100">
									{hit.title || 'Untitled Document'}
								</span>
								<div class="flex shrink-0 items-center gap-1.5">
									{#if hit.cosine_similarity}
										<span
											class="rounded-full bg-amber-100 px-2 py-0.5 text-[10px] font-medium text-amber-900 dark:bg-amber-500/20 dark:text-amber-300"
										>
											{Math.round(hit.cosine_similarity * 100)}% match
										</span>
									{/if}
									<span class="text-xs text-stone-400">
										{formatShortDate(hit.doc_date || hit.ingested_at)}
									</span>
								</div>
							</div>
							<p class="mt-1.5 line-clamp-3 text-xs leading-relaxed text-stone-600 dark:text-stone-300">
								{hit.content}
							</p>
						</button>
					{/each}
				</div>
			{/if}
		{:else if visibleDocs.length === 0}
			<div
				class="rounded-2xl border border-dashed border-stone-300 p-10 text-center dark:border-stone-700"
			>
				<BookOpen class="mx-auto h-7 w-7 text-stone-400" />
				<p class="mt-2 text-sm font-medium text-stone-700 dark:text-stone-300">No documents found</p>
				<p class="mt-1 text-xs text-stone-500 dark:text-stone-400">
					Upload a PDF/email above or save a note from Home.
				</p>
			</div>
		{:else}
			<div class="space-y-2.5">
				{#each visibleDocs as doc (doc.id)}
					{@const hasFile = Boolean(doc.file_url || doc.s3_key)}
					{@const Icon = iconForSource(doc.source_type, hasFile)}
					<div
						class="group rounded-2xl border border-stone-200/80 bg-white p-4 shadow-2xs transition hover:border-amber-400/70 dark:border-stone-800 dark:bg-[#1d1d1b] dark:hover:border-amber-500/50"
					>
						<div class="flex items-start justify-between gap-3">
							<button
								type="button"
								onclick={() => appState.openSourceDrawer(doc.id)}
								class="flex min-w-0 flex-1 items-start gap-3 text-left"
							>
								<span
									class="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-xl {hasFile
										? 'bg-amber-100/80 text-amber-800 dark:bg-amber-500/15 dark:text-amber-400'
										: 'bg-stone-100 text-stone-500 dark:bg-stone-800 dark:text-stone-400'}"
								>
									<Icon class="h-4 w-4" />
								</span>
								<div class="min-w-0 flex-1">
									<div class="flex flex-wrap items-center gap-2">
										<span class="truncate text-sm font-semibold text-stone-900 dark:text-stone-100">
											{doc.title || 'Untitled Document'}
										</span>
										{#if doc.status === 'queued' || doc.status === 'processing'}
											<span
												class="inline-flex items-center gap-1 rounded-full bg-amber-100 px-2 py-0.5 text-[10px] font-medium text-amber-900 dark:bg-amber-500/20 dark:text-amber-300"
											>
												<Loader2 class="h-2.5 w-2.5 animate-spin" />
												<span>{doc.progress_detail?.message || (doc.status === 'queued' ? 'Queued' : 'Processing')}</span>
											</span>
										{/if}
										{#if doc.visibility === 'private'}
											<span
												class="inline-flex items-center gap-0.5 rounded-full bg-stone-200/80 px-2 py-0.5 text-[10px] font-medium text-stone-700 dark:bg-stone-800 dark:text-stone-300"
											>
												<Lock class="h-2.5 w-2.5" />
												<span>Private</span>
											</span>
										{/if}
										{#if doc.category}
											<span
												class="rounded-full bg-stone-100 px-2 py-0.5 text-[10px] font-medium capitalize text-stone-600 dark:bg-stone-800 dark:text-stone-300"
											>
												{doc.category}
											</span>
										{/if}
									</div>
									{#if doc.summary}
										<p class="mt-1 line-clamp-2 text-xs leading-relaxed text-stone-600 dark:text-stone-300">
											{doc.summary}
										</p>
									{/if}
									<div class="mt-2 flex flex-wrap items-center gap-1.5 text-[11px] text-stone-400">
										<span>{formatShortDate(doc.doc_date || doc.ingested_at)}</span>
										{#each (doc.entities?.length ? doc.entities : doc.people).slice(0, 4) as ent (ent)}
											<span
												class="rounded-full bg-amber-100/70 px-2 py-0.5 text-[10px] font-medium text-amber-950 dark:bg-amber-500/15 dark:text-amber-300"
											>
												{ent}
											</span>
										{/each}
										{#each (doc.tags || []).slice(0, 3) as t (t)}
											<span class="inline-flex items-center gap-0.5 rounded-full bg-stone-100 px-2 py-0.5 text-[10px] text-stone-500 dark:bg-stone-800 dark:text-stone-400">
												<Tag class="h-2.5 w-2.5" />
												{t}
											</span>
										{/each}
									</div>
								</div>
							</button>

							<!-- Quick File & Delete Actions -->
							<div class="flex shrink-0 items-center gap-1">
								{#if doc.file_url}
									<a
										href={doc.file_url}
										target="_blank"
										rel="noopener noreferrer"
										title="Preview file"
										class="rounded-lg p-1.5 text-stone-500 hover:bg-amber-50 hover:text-amber-800 dark:text-stone-400 dark:hover:bg-stone-800 dark:hover:text-amber-400"
									>
										<ExternalLink class="h-4 w-4" />
									</a>
									<a
										href={`${doc.file_url}?download=true`}
										title="Download file"
										class="rounded-lg p-1.5 text-stone-500 hover:bg-stone-100 hover:text-stone-800 dark:text-stone-400 dark:hover:bg-stone-800 dark:hover:text-stone-100"
									>
										<Download class="h-4 w-4" />
									</a>
								{/if}
								<button
									type="button"
									onclick={(e) => handleDelete(doc, e)}
									title="Delete document"
									class="rounded-lg p-1.5 text-stone-400 hover:bg-red-100 hover:text-red-700 dark:hover:bg-red-950/60 dark:hover:text-red-400"
								>
									<Trash2 class="h-4 w-4" />
								</button>
							</div>
						</div>
					</div>
				{/each}

				{#if hasMore}
					<div class="pt-2 text-center">
						<button
							type="button"
							disabled={loadingMore}
							onclick={() => loadDocuments(false)}
							class="inline-flex items-center gap-2 rounded-full border border-stone-300 bg-white px-5 py-2 text-xs font-medium text-stone-700 shadow-2xs transition hover:bg-stone-50 disabled:opacity-50 dark:border-stone-700 dark:bg-[#1d1d1b] dark:text-stone-200 dark:hover:bg-stone-800"
						>
							{#if loadingMore}
								<Loader2 class="h-3.5 w-3.5 animate-spin" />
							{/if}
							<span>{loadingMore ? 'Loading…' : 'Load more documents'}</span>
						</button>
					</div>
				{/if}
			</div>
		{/if}
	</div>
</div>
