<script lang="ts">
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import {
		ArrowRight,
		BookOpen,
		Building2,
		CalendarClock,
		Car,
		FileBadge,
		FileText,
		Home,
		Layers,
		Loader2,
		MapPin,
		PawPrint,
		Search,
		Sparkles,
		Star,
		User,
		Users
	} from 'lucide-svelte';
	import { api } from '$lib/api/client';
	import type { DocumentSummary, EntityItem, EntityType, EventRecord } from '$lib/api/types';
	import { appState } from '$lib/stores/user.svelte';
	import { formatShortDate } from '$lib/utils/markdown';

	type VaultTab = 'contexts' | 'timeline' | 'library';

	let activeTab = $state<VaultTab>('contexts');
	let searchQuery = $state('');
	let showAllEntities = $state(false);
	let events = $state<EventRecord[]>([]);
	let docs = $state<DocumentSummary[]>([]);
	let loadingFeed = $state(false);

	$effect(() => {
		const t = page.url.searchParams.get('tab');
		if (t === 'timeline' || t === 'library' || t === 'contexts') {
			activeTab = t;
		}
		const docId = page.url.searchParams.get('doc');
		if (docId) {
			appState.openSourceDrawer(docId);
		}
	});

	async function loadFeed() {
		if (activeTab === 'contexts') return;
		loadingFeed = true;
		try {
			if (activeTab === 'timeline') {
				events = await api.listEvents({
					limit: 60
				});
			} else if (activeTab === 'library') {
				docs = await api.listDocuments({
					search: searchQuery.trim() || undefined,
					limit: 60
				});
			}
		} catch (err) {
			console.error('Vault load error', err);
		} finally {
			loadingFeed = false;
		}
	}

	$effect(() => {
		void appState.currentUser;
		void appState.recordsVersion;
		void activeTab;
		const q = searchQuery.trim();
		const delay = activeTab === 'library' && q ? 220 : 0;
		const timer = setTimeout(() => {
			void loadFeed();
		}, delay);
		return () => clearTimeout(timer);
	});

	function entityIcon(type: EntityType) {
		switch (type) {
			case 'person':
				return User;
			case 'pet':
				return PawPrint;
			case 'vehicle':
				return Car;
			case 'asset':
				return Home;
			case 'provider':
				return Building2;
			case 'policy':
				return FileBadge;
			case 'place':
				return MapPin;
			default:
				return Sparkles;
		}
	}

	let filteredEntities = $derived.by(() => {
		const q = searchQuery.trim().toLowerCase();
		const hasCore = appState.entities.some((e) => e.is_core);
		return appState.entities
			.filter((ent) => {
				if (!q && !showAllEntities && hasCore && !ent.is_core) return false;
				if (!q) return true;
				const hay = [
					ent.canonical_name,
					ent.entity_type,
					ent.description || '',
					...(ent.aliases || [])
				]
					.join(' ')
					.toLowerCase();
				return hay.includes(q);
			})
			.sort((a, b) => {
				if (a.is_core !== b.is_core) return a.is_core ? -1 : 1;
				return a.canonical_name.localeCompare(b.canonical_name);
			});
	});

	let filteredEvents = $derived.by(() => {
		const q = searchQuery.trim().toLowerCase();
		if (!q) return events;
		return events.filter((ev) =>
			`${ev.title} ${ev.details || ''} ${ev.category} ${(ev.entities || []).join(' ')}`
				.toLowerCase()
				.includes(q)
		);
	});

	function topAttributes(ent: EntityItem): Array<[string, string]> {
		const attrs = ent.attributes || {};
		return Object.entries(attrs)
			.filter(([, v]) => v !== null && v !== undefined && String(v).trim() !== '')
			.slice(0, 3)
			.map(([k, v]) => [k, String(v)]);
	}
</script>

<div class="flex-1 overflow-y-auto px-4 pt-5 pb-8 md:px-8">
	<div class="mx-auto max-w-5xl space-y-5">
		<!-- Header + Segmented Switcher -->
		<div class="flex flex-wrap items-center justify-between gap-3">
			<div>
				<h1 class="flex items-center gap-2 text-2xl font-semibold tracking-tight text-stone-900 dark:text-stone-100">
					<Layers class="h-6 w-6 text-amber-600 dark:text-amber-400" />
					<span>Vault</span>
				</h1>
				<p class="mt-0.5 text-sm text-stone-500 dark:text-stone-400">
					Context dossiers for people, pets, vehicles &amp; home — plus your timeline and original records.
				</p>
			</div>

			<div class="inline-flex rounded-full border border-stone-200 bg-stone-100/90 p-0.5 text-xs font-medium dark:border-stone-800 dark:bg-stone-900">
				<button
					type="button"
					onclick={() => (activeTab = 'contexts')}
					class="inline-flex items-center gap-1.5 rounded-full px-3.5 py-1.5 transition {activeTab === 'contexts'
						? 'bg-white text-stone-950 shadow-2xs dark:bg-stone-800 dark:text-stone-100'
						: 'text-stone-600 hover:text-stone-900 dark:text-stone-400'}"
				>
					<Users class="h-3.5 w-3.5" />
					<span>Contexts</span>
				</button>
				<button
					type="button"
					onclick={() => (activeTab = 'timeline')}
					class="inline-flex items-center gap-1.5 rounded-full px-3.5 py-1.5 transition {activeTab === 'timeline'
						? 'bg-white text-stone-950 shadow-2xs dark:bg-stone-800 dark:text-stone-100'
						: 'text-stone-600 hover:text-stone-900 dark:text-stone-400'}"
				>
					<CalendarClock class="h-3.5 w-3.5" />
					<span>Timeline</span>
				</button>
				<button
					type="button"
					onclick={() => (activeTab = 'library')}
					class="inline-flex items-center gap-1.5 rounded-full px-3.5 py-1.5 transition {activeTab === 'library'
						? 'bg-white text-stone-950 shadow-2xs dark:bg-stone-800 dark:text-stone-100'
						: 'text-stone-600 hover:text-stone-900 dark:text-stone-400'}"
				>
					<BookOpen class="h-3.5 w-3.5" />
					<span>Documents</span>
				</button>
			</div>
		</div>

		<!-- Search & Filter Bar -->
		<div class="flex flex-wrap items-center gap-2">
			<div class="relative min-w-52 flex-1">
				<Search class="pointer-events-none absolute top-1/2 left-3.5 h-4 w-4 -translate-y-1/2 text-stone-400" />
				<input
					type="search"
					bind:value={searchQuery}
					placeholder={activeTab === 'contexts'
						? 'Jump to a person, pet, vehicle, or provider…'
						: activeTab === 'timeline'
							? 'Filter timeline events…'
							: 'Search documents, PDFs & notes…'}
					class="w-full rounded-xl border border-stone-200/90 bg-white py-2 pr-3 pl-9 text-sm text-stone-900 outline-none focus:border-amber-500 dark:border-stone-800 dark:bg-[#1d1d1b] dark:text-stone-100"
				/>
			</div>
			{#if activeTab === 'contexts'}
				<button
					type="button"
					onclick={() => (showAllEntities = !showAllEntities)}
					class="rounded-xl border border-stone-200 bg-white px-3 py-2 text-xs font-medium text-stone-700 transition hover:bg-stone-100 dark:border-stone-800 dark:bg-[#1d1d1b] dark:text-stone-300 dark:hover:bg-stone-800"
				>
					{showAllEntities ? 'Core Only' : `All (${appState.entities.length})`}
				</button>
				<a
					href="/directory"
					class="rounded-xl border border-stone-200 bg-white px-3 py-2 text-xs font-medium text-stone-600 transition hover:bg-stone-100 dark:border-stone-800 dark:bg-[#1d1d1b] dark:text-stone-400 dark:hover:bg-stone-800"
				>
					Manage
				</a>
			{/if}
		</div>

		<!-- TAB 1: CONTEXT DOSSIERS -->
		{#if activeTab === 'contexts'}
			{#if filteredEntities.length === 0}
				<div class="rounded-2xl border border-dashed border-stone-300 p-8 text-center text-sm text-stone-500 dark:border-stone-700 dark:text-stone-400">
					No matching contexts found. Drop a vet invoice, car receipt, or medical note below to start building your family dossiers.
				</div>
			{:else}
				<div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
					{#each filteredEntities as ent (ent.id)}
						{@const Icon = entityIcon(ent.entity_type)}
						{@const attrs = topAttributes(ent)}
						<button
							type="button"
							onclick={() => goto(`/vault/entity/${ent.id}`)}
							class="group flex flex-col justify-between gap-3 rounded-2xl border border-stone-200/90 bg-white p-4 text-left shadow-2xs transition hover:border-amber-400/80 hover:shadow-sm active:scale-[0.99] dark:border-stone-800 dark:bg-[#1d1d1b] dark:hover:border-amber-500/50"
						>
							<div class="space-y-2">
								<div class="flex items-start justify-between gap-2">
									<div class="flex items-center gap-2.5">
										<span
											class="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-amber-100/80 text-amber-800 dark:bg-amber-500/15 dark:text-amber-300"
										>
											<Icon class="h-4.5 w-4.5" />
										</span>
										<div class="min-w-0">
											<div class="flex items-center gap-1.5">
												<h3 class="truncate text-sm font-semibold text-stone-900 dark:text-stone-100">
													{ent.canonical_name}
												</h3>
												{#if ent.is_core}
													<Star class="h-3 w-3 shrink-0 fill-amber-500 text-amber-500" />
												{/if}
											</div>
											<span class="text-[11px] capitalize text-stone-500 dark:text-stone-400">
												{ent.entity_type}
											</span>
										</div>
									</div>
									<ArrowRight class="h-4 w-4 shrink-0 text-stone-300 transition group-hover:translate-x-0.5 group-hover:text-amber-600 dark:text-stone-600" />
								</div>

								{#if ent.description}
									<p class="line-clamp-2 text-xs leading-relaxed text-stone-600 dark:text-stone-400">
										{ent.description}
									</p>
								{/if}

								{#if attrs.length > 0}
									<div class="flex flex-wrap gap-1 pt-0.5">
										{#each attrs as [k, v] (k)}
											<span
												class="max-w-full truncate rounded-md bg-stone-100 px-2 py-0.5 text-[10px] text-stone-700 dark:bg-stone-800 dark:text-stone-300"
											>
												<span class="text-stone-400">{k}:</span> {v}
											</span>
										{/each}
									</div>
								{/if}
							</div>

							<div class="flex items-center justify-between border-t border-stone-100 pt-2 text-[11px] font-medium text-amber-700 dark:border-stone-800/80 dark:text-amber-400">
								<span>Open Context Dossier</span>
								<span class="text-[10px] text-stone-400">Facts · Tasks · Docs</span>
							</div>
						</button>
					{/each}
				</div>
			{/if}

		<!-- TAB 2: TIMELINE -->
		{:else if activeTab === 'timeline'}
			{#if loadingFeed}
				<div class="flex items-center justify-center py-12 text-sm text-stone-500">
					<Loader2 class="mr-2 h-4 w-4 animate-spin text-amber-600" />
					Loading timeline…
				</div>
			{:else if filteredEvents.length === 0}
				<div class="rounded-2xl border border-dashed border-stone-300 p-8 text-center text-sm text-stone-500 dark:border-stone-700 dark:text-stone-400">
					No timeline events match your filter.
				</div>
			{:else}
				<div class="space-y-2">
					{#each filteredEvents as ev (ev.id)}
						<button
							type="button"
							onclick={() => ev.document_id && appState.openSourceDrawer(ev.document_id)}
							class="flex w-full items-start justify-between gap-3 rounded-2xl border border-stone-200/80 bg-white p-3.5 text-left transition hover:border-amber-400/70 dark:border-stone-800 dark:bg-[#1d1d1b]"
						>
							<div class="min-w-0 flex-1 space-y-1">
								<div class="flex flex-wrap items-center gap-1.5 text-[11px] text-stone-500 dark:text-stone-400">
									<span class="font-semibold text-amber-700 dark:text-amber-400">
										{formatShortDate(ev.event_date)}
									</span>
									<span>·</span>
									<span class="capitalize">{ev.category}</span>
									{#each (ev.entities || []).slice(0, 3) as ename (ename)}
										<span class="rounded-full bg-stone-100 px-2 py-0.2 text-[10px] text-stone-700 dark:bg-stone-800 dark:text-stone-300">
											{ename}
										</span>
									{/each}
								</div>
								<div class="text-sm font-semibold text-stone-900 dark:text-stone-100">
									{ev.title}
								</div>
								{#if ev.details}
									<p class="line-clamp-2 text-xs text-stone-600 dark:text-stone-400">
										{ev.details}
									</p>
								{/if}
							</div>
							<FileText class="mt-0.5 h-4 w-4 shrink-0 text-stone-400" />
						</button>
					{/each}
				</div>
			{/if}

		<!-- TAB 3: DOCUMENTS (LIBRARY) -->
		{:else if activeTab === 'library'}
			{#if loadingFeed}
				<div class="flex items-center justify-center py-12 text-sm text-stone-500">
					<Loader2 class="mr-2 h-4 w-4 animate-spin text-amber-600" />
					Loading documents…
				</div>
			{:else if docs.length === 0}
				<div class="rounded-2xl border border-dashed border-stone-300 p-8 text-center text-sm text-stone-500 dark:border-stone-700 dark:text-stone-400">
					No documents found.
				</div>
			{:else}
				<div class="grid gap-2.5 sm:grid-cols-2">
					{#each docs as doc (doc.id)}
						<button
							type="button"
							onclick={() => appState.openSourceDrawer(doc.id)}
							class="flex flex-col justify-between gap-2 rounded-2xl border border-stone-200/80 bg-white p-3.5 text-left transition hover:border-amber-400/70 dark:border-stone-800 dark:bg-[#1d1d1b]"
						>
							<div class="space-y-1">
								<div class="flex items-center justify-between gap-2 text-[11px] text-stone-500">
									<span class="capitalize">{doc.category || 'general'}</span>
									<span>{formatShortDate(doc.doc_date || doc.ingested_at)}</span>
								</div>
								<div class="line-clamp-1 text-sm font-semibold text-stone-900 dark:text-stone-100">
									{doc.title || 'Untitled document'}
								</div>
								{#if doc.summary}
									<p class="line-clamp-2 text-xs text-stone-600 dark:text-stone-400">
										{doc.summary}
									</p>
								{/if}
							</div>
							{#if (doc.entities?.length ?? 0) > 0}
								<div class="flex flex-wrap gap-1 pt-1">
									{#each (doc.entities || []).slice(0, 4) as ename (ename)}
										<span class="rounded-full bg-amber-100/70 px-2 py-0.5 text-[10px] font-medium text-amber-900 dark:bg-amber-500/15 dark:text-amber-300">
											{ename}
										</span>
									{/each}
								</div>
							{/if}
						</button>
					{/each}
				</div>
			{/if}
		{/if}
	</div>
</div>
