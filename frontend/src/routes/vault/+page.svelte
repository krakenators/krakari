<script lang="ts">
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import {
		ArrowRight,
		BookOpen,
		Building2,
		CalendarClock,
		Car,
		Check,
		FileBadge,
		FileText,
		Home,
		Inbox,
		Layers,
		Loader2,
		Lock,
		Mail,
		MapPin,
		PawPrint,
		RefreshCw,
		Search,
		Shield,
		Sparkles,
		Star,
		Trash2,
		User,
		Users,
		X
	} from 'lucide-svelte';
	import { api } from '$lib/api/client';
	import type {
		CalendarEventBrief,
		DocumentSummary,
		EntityItem,
		EntityType,
		EventRecord,
		GmailSyncSuggestion
	} from '$lib/api/types';
	import EmailReaderDrawer from '$lib/components/EmailReaderDrawer.svelte';
	import { appState } from '$lib/stores/user.svelte';
	import { formatShortDate } from '$lib/utils/markdown';
	import { matchesVaultLens, type VaultLens } from '$lib/utils/vaultLens';

	type VaultTab = 'contexts' | 'timeline' | 'library' | 'inbox';

	const VAULT_LENSES: { key: VaultLens; label: string }[] = [
		{ key: 'all', label: 'All' },
		{ key: 'for_me', label: 'For Me' },
		{ key: 'household', label: 'Household' },
		{ key: 'private', label: 'Private' }
	];

	let activeTab = $state<VaultTab>('contexts');
	let activeLens = $state<VaultLens>('all');
	let searchQuery = $state('');
	let showAllEntities = $state(false);
	let events = $state<EventRecord[]>([]);
	let docs = $state<DocumentSummary[]>([]);
	let suggestions = $state<GmailSyncSuggestion[]>([]);
	let loadingFeed = $state(false);
	let busySuggestionId = $state<string | null>(null);
	let inboxToast = $state<string | null>(null);
	let activeEmailEvent = $state<CalendarEventBrief | null>(null);

	$effect(() => {
		const t = page.url.searchParams.get('tab');
		if (t === 'documents') {
			activeTab = 'library';
		} else if (t === 'timeline' || t === 'library' || t === 'contexts' || t === 'inbox') {
			activeTab = t;
		}
		const lensParam = page.url.searchParams.get('lens');
		if (
			lensParam === 'all' ||
			lensParam === 'for_me' ||
			lensParam === 'household' ||
			lensParam === 'private'
		) {
			activeLens = lensParam;
		}
		const qParam = page.url.searchParams.get('q');
		if (qParam && !searchQuery) {
			searchQuery = qParam;
		}
		const docId = page.url.searchParams.get('doc');
		if (docId) {
			appState.openSourceDrawer(docId);
		}
	});

	function showInboxToast(msg: string) {
		inboxToast = msg;
		setTimeout(() => {
			if (inboxToast === msg) inboxToast = null;
		}, 3200);
	}

	async function loadSuggestions() {
		try {
			suggestions = await api.listGmailSuggestions(50);
		} catch (err) {
			console.error('Failed to load Gmail suggestions', err);
		}
	}

	async function loadFeed() {
		if (activeTab === 'contexts') return;
		loadingFeed = true;
		try {
			if (activeTab === 'timeline') {
				events = await api.listEvents({
					limit: 60
				});
			} else if (activeTab === 'library') {
				const visParam =
					activeLens === 'household' || activeLens === 'private' ? activeLens : undefined;
				docs = await api.listDocuments({
					search: searchQuery.trim() || undefined,
					visibility: visParam,
					limit: 60
				});
			} else if (activeTab === 'inbox') {
				await loadSuggestions();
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
		void loadSuggestions();
	});

	async function handleSaveSuggestion(sug: GmailSyncSuggestion) {
		if (busySuggestionId) return;
		busySuggestionId = sug.id;
		try {
			await api.saveGmailSuggestion(sug.id);
			suggestions = suggestions.filter((s) => s.id !== sug.id);
			appState.notifyRecordsChanged();
			showInboxToast(`Saved "${sug.subject}" to Vault`);
		} catch (err) {
			showInboxToast(err instanceof Error ? err.message : 'Failed to save email');
		} finally {
			busySuggestionId = null;
		}
	}

	async function handleDismissSuggestion(sug: GmailSyncSuggestion) {
		if (busySuggestionId) return;
		busySuggestionId = sug.id;
		try {
			await api.dismissGmailSuggestion(sug.id);
			suggestions = suggestions.filter((s) => s.id !== sug.id);
			showInboxToast('Dismissed suggested email');
		} catch (err) {
			showInboxToast(err instanceof Error ? err.message : 'Failed to dismiss');
		} finally {
			busySuggestionId = null;
		}
	}

	async function handleDismissAll() {
		if (busySuggestionId || suggestions.length === 0) return;
		if (!confirm(`Dismiss all ${suggestions.length} pending Gmail suggestions?`)) return;
		busySuggestionId = 'all';
		try {
			const res = await api.dismissAllGmailSuggestions();
			suggestions = [];
			showInboxToast(`Dismissed ${res.dismissed_count} suggestion${res.dismissed_count === 1 ? '' : 's'}`);
		} catch (err) {
			showInboxToast(err instanceof Error ? err.message : 'Failed to dismiss suggestions');
		} finally {
			busySuggestionId = null;
		}
	}

	function previewSuggestion(sug: GmailSyncSuggestion) {
		activeEmailEvent = {
			title: sug.subject || '(No Subject)',
			start: sug.message_date || '',
			source: sug.account_label || sug.account_email || 'Gmail',
			account_email: sug.account_email,
			email_url: sug.external_url,
			has_direct_email: true,
			message_id: sug.message_id
		};
	}

	function shortSender(from: string): string {
		if (!from) return '';
		const m = from.match(/^([^<]+)</);
		return (m ? m[1] : from).replace(/^"|"$/g, '').trim();
	}

	$effect(() => {
		void appState.currentUser;
		void appState.recordsVersion;
		void activeTab;
		void activeLens;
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
		return events.filter((ev) => {
			if (!matchesVaultLens(ev, activeLens, appState.currentUser)) return false;
			if (!q) return true;
			return `${ev.title} ${ev.details || ''} ${ev.category} ${(ev.entities || []).join(' ')}`
				.toLowerCase()
				.includes(q);
		});
	});

	let filteredDocs = $derived.by(() => {
		return docs.filter((doc) => matchesVaultLens(doc, activeLens, appState.currentUser));
	});

	let filteredSuggestions = $derived.by(() => {
		const q = searchQuery.trim().toLowerCase();
		if (!q) return suggestions;
		return suggestions.filter((sug) =>
			`${sug.subject} ${sug.sender} ${sug.snippet} ${sug.triage_category} ${sug.triage_reason} ${sug.account_label || ''}`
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

			<div class="inline-flex flex-wrap rounded-2xl border border-stone-200 bg-stone-100/90 p-0.5 text-xs font-medium dark:border-stone-800 dark:bg-stone-900">
				<button
					type="button"
					onclick={() => (activeTab = 'contexts')}
					class="inline-flex items-center gap-1.5 rounded-full px-3 py-1.5 transition {activeTab === 'contexts'
						? 'bg-white text-stone-950 shadow-2xs dark:bg-stone-800 dark:text-stone-100'
						: 'text-stone-600 hover:text-stone-900 dark:text-stone-400'}"
				>
					<Users class="h-3.5 w-3.5" />
					<span>Contexts</span>
				</button>
				<button
					type="button"
					onclick={() => (activeTab = 'timeline')}
					class="inline-flex items-center gap-1.5 rounded-full px-3 py-1.5 transition {activeTab === 'timeline'
						? 'bg-white text-stone-950 shadow-2xs dark:bg-stone-800 dark:text-stone-100'
						: 'text-stone-600 hover:text-stone-900 dark:text-stone-400'}"
				>
					<CalendarClock class="h-3.5 w-3.5" />
					<span>Timeline</span>
				</button>
				<button
					type="button"
					onclick={() => (activeTab = 'library')}
					class="inline-flex items-center gap-1.5 rounded-full px-3 py-1.5 transition {activeTab === 'library'
						? 'bg-white text-stone-950 shadow-2xs dark:bg-stone-800 dark:text-stone-100'
						: 'text-stone-600 hover:text-stone-900 dark:text-stone-400'}"
				>
					<BookOpen class="h-3.5 w-3.5" />
					<span>Documents</span>
				</button>
				<button
					type="button"
					onclick={() => (activeTab = 'inbox')}
					class="inline-flex items-center gap-1.5 rounded-full px-3 py-1.5 transition {activeTab === 'inbox'
						? 'bg-white text-stone-950 shadow-2xs dark:bg-stone-800 dark:text-stone-100'
						: 'text-stone-600 hover:text-stone-900 dark:text-stone-400'}"
				>
					<Inbox class="h-3.5 w-3.5" />
					<span>Inbox</span>
					{#if suggestions.length > 0}
						<span class="rounded-full bg-amber-500 px-1.5 py-0.2 text-[10px] font-semibold text-white">
							{suggestions.length}
						</span>
					{/if}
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
							: activeTab === 'inbox'
								? 'Filter suggested emails by sender, subject, or category…'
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
			{:else if activeTab === 'timeline' || activeTab === 'library'}
				<div
					role="group"
					aria-label="Filter by lens"
					class="inline-flex flex-wrap items-center rounded-xl border border-stone-200 bg-stone-100/90 p-0.5 text-xs font-medium dark:border-stone-800 dark:bg-stone-900"
				>
					{#each VAULT_LENSES as lens (lens.key)}
						{@const isSelected = activeLens === lens.key}
						<button
							type="button"
							aria-pressed={isSelected}
							onclick={() => (activeLens = lens.key)}
							class="inline-flex items-center gap-1 rounded-lg px-2.5 py-1.5 transition {isSelected
								? 'bg-white text-stone-950 shadow-2xs dark:bg-stone-800 dark:text-stone-100'
								: 'text-stone-600 hover:text-stone-900 dark:text-stone-400 dark:hover:text-stone-200'}"
						>
							{#if lens.key === 'private'}
								<Lock class="h-3 w-3" />
							{:else if lens.key === 'for_me'}
								<User class="h-3 w-3" />
							{:else if lens.key === 'household'}
								<Home class="h-3 w-3" />
							{/if}
							<span>{lens.label}</span>
						</button>
					{/each}
				</div>
			{:else if activeTab === 'inbox'}
				<button
					type="button"
					disabled={loadingFeed}
					onclick={() => loadFeed()}
					class="inline-flex items-center gap-1 rounded-xl border border-stone-200 bg-white px-3 py-2 text-xs font-medium text-stone-700 transition hover:bg-stone-100 disabled:opacity-50 dark:border-stone-800 dark:bg-[#1d1d1b] dark:text-stone-300 dark:hover:bg-stone-800"
				>
					<RefreshCw class="h-3.5 w-3.5 {loadingFeed ? 'animate-spin' : ''}" />
					<span>Refresh</span>
				</button>
				{#if suggestions.length > 0}
					<button
						type="button"
						disabled={Boolean(busySuggestionId)}
						onclick={handleDismissAll}
						class="inline-flex items-center gap-1 rounded-xl border border-red-200 bg-white px-3 py-2 text-xs font-medium text-red-700 transition hover:bg-red-50 disabled:opacity-50 dark:border-red-900/50 dark:bg-[#1d1d1b] dark:text-red-400 dark:hover:bg-red-950/30"
					>
						<Trash2 class="h-3.5 w-3.5" />
						<span>Dismiss All</span>
					</button>
				{/if}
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
					<p>No timeline events match your filter.</p>
					{#if activeLens !== 'all' || searchQuery.trim()}
						<button
							type="button"
							onclick={() => {
								activeLens = 'all';
								searchQuery = '';
							}}
							class="mt-2.5 rounded-lg border border-stone-200 bg-white px-3 py-1 text-xs font-medium text-stone-700 hover:bg-stone-100 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
						>
							Show all timeline events
						</button>
					{/if}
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
									{#if ev.visibility === 'private'}
										<span class="inline-flex items-center gap-0.5 rounded-full bg-stone-200/80 px-2 py-0.5 text-[10px] font-semibold text-stone-700 dark:bg-stone-800 dark:text-stone-300">
											<Lock class="h-2.5 w-2.5" />
											<span>Private</span>
										</span>
									{:else if ev.visibility && ev.visibility !== 'household'}
										<span class="inline-flex items-center gap-0.5 rounded-full bg-violet-100 px-2 py-0.5 text-[10px] font-semibold capitalize text-violet-900 dark:bg-violet-500/20 dark:text-violet-300">
											<Shield class="h-2.5 w-2.5" />
											<span>{ev.visibility}</span>
										</span>
									{/if}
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
			{:else if filteredDocs.length === 0}
				<div class="rounded-2xl border border-dashed border-stone-300 p-8 text-center text-sm text-stone-500 dark:border-stone-700 dark:text-stone-400">
					<p>No documents found.</p>
					{#if activeLens !== 'all' || searchQuery.trim()}
						<button
							type="button"
							onclick={() => {
								activeLens = 'all';
								searchQuery = '';
							}}
							class="mt-2.5 rounded-lg border border-stone-200 bg-white px-3 py-1 text-xs font-medium text-stone-700 hover:bg-stone-100 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
						>
							Show all documents
						</button>
					{/if}
				</div>
			{:else}
				<div class="grid gap-2.5 sm:grid-cols-2">
					{#each filteredDocs as doc (doc.id)}
						<button
							type="button"
							onclick={() => appState.openSourceDrawer(doc.id)}
							class="flex flex-col justify-between gap-2 rounded-2xl border border-stone-200/80 bg-white p-3.5 text-left transition hover:border-amber-400/70 dark:border-stone-800 dark:bg-[#1d1d1b]"
						>
							<div class="space-y-1">
								<div class="flex items-center justify-between gap-2 text-[11px] text-stone-500">
									<div class="flex flex-wrap items-center gap-1.5">
										<span class="capitalize">{doc.category || 'general'}</span>
										{#if doc.visibility === 'private'}
											<span class="inline-flex items-center gap-0.5 rounded-full bg-stone-200/80 px-2 py-0.5 text-[10px] font-semibold text-stone-700 dark:bg-stone-800 dark:text-stone-300">
												<Lock class="h-2.5 w-2.5" />
												<span>Private</span>
											</span>
										{:else if doc.visibility && doc.visibility !== 'household'}
											<span class="inline-flex items-center gap-0.5 rounded-full bg-violet-100 px-2 py-0.5 text-[10px] font-semibold capitalize text-violet-900 dark:bg-violet-500/20 dark:text-violet-300">
												<Shield class="h-2.5 w-2.5" />
												<span>{doc.visibility}</span>
											</span>
										{/if}
									</div>
									<span class="shrink-0">{formatShortDate(doc.doc_date || doc.ingested_at)}</span>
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

		<!-- TAB 4: INBOX REVIEW QUEUE -->
		{:else if activeTab === 'inbox'}
			{#if inboxToast}
				<div class="rounded-xl border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs font-medium text-emerald-900 dark:border-emerald-500/30 dark:bg-emerald-950/30 dark:text-emerald-200">
					{inboxToast}
				</div>
			{/if}

			{#if loadingFeed}
				<div class="flex items-center justify-center py-12 text-sm text-stone-500">
					<Loader2 class="mr-2 h-4 w-4 animate-spin text-amber-600" />
					Loading suggested emails…
				</div>
			{:else if filteredSuggestions.length === 0}
				<div class="rounded-2xl border border-dashed border-stone-300 p-8 text-center dark:border-stone-700">
					<Mail class="mx-auto h-7 w-7 text-stone-400" />
					<p class="mt-2 text-sm font-medium text-stone-800 dark:text-stone-200">
						{suggestions.length === 0 ? 'Inbox review queue is all caught up' : 'No suggested emails match your filter'}
					</p>
					<p class="mt-1 text-xs text-stone-500 dark:text-stone-400">
						Unlabeled emails flagged as household-relevant in <span class="font-medium">Label + 1-Tap Review</span> mode appear here before saving to Vault. Manage Gmail sync policies in <a href="/settings" class="text-amber-700 hover:underline dark:text-amber-400">Settings</a> or <a href="/admin" class="text-amber-700 hover:underline dark:text-amber-400">Admin</a>.
					</p>
				</div>
			{:else}
				<div class="space-y-2.5">
					{#each filteredSuggestions as sug (sug.id)}
						{@const isBusy = busySuggestionId === sug.id || busySuggestionId === 'all'}
						<div class="flex flex-wrap items-start justify-between gap-3 rounded-2xl border border-stone-200/90 bg-white p-4 shadow-2xs dark:border-stone-800 dark:bg-[#1d1d1b]">
							<div class="min-w-0 flex-1 space-y-1">
								<div class="flex flex-wrap items-center gap-1.5 text-[11px] text-stone-500 dark:text-stone-400">
									{#if sug.triage_category && sug.triage_category !== 'other'}
										<span class="rounded-full bg-amber-100/90 px-2 py-0.5 text-[10px] font-semibold capitalize text-amber-900 dark:bg-amber-500/20 dark:text-amber-300">
											{sug.triage_category}
										</span>
									{/if}
									{#if sug.account_label}
										<span class="rounded-full bg-stone-100 px-2 py-0.5 text-[10px] text-stone-600 dark:bg-stone-800 dark:text-stone-300">
											{sug.account_label}
										</span>
									{/if}
									<span class="capitalize text-stone-400">· {sug.visibility}</span>
									{#if sug.message_date}
										<span class="truncate text-stone-400">· {sug.message_date}</span>
									{/if}
								</div>
								<button
									type="button"
									onclick={() => previewSuggestion(sug)}
									class="block max-w-full truncate text-left text-sm font-semibold text-stone-900 transition hover:text-amber-700 hover:underline dark:text-stone-100 dark:hover:text-amber-300"
								>
									{sug.subject}
								</button>
								<p class="text-xs text-stone-600 dark:text-stone-300">
									<span class="font-medium text-stone-500 dark:text-stone-400">From:</span> {shortSender(sug.sender)}
									{#if sug.triage_reason}
										<span class="text-stone-400"> · {sug.triage_reason}</span>
									{/if}
								</p>
								{#if sug.snippet}
									<p class="line-clamp-2 text-xs text-stone-500 dark:text-stone-400">
										{sug.snippet}
									</p>
								{/if}
							</div>
							<div class="flex shrink-0 items-center gap-1.5">
								<button
									type="button"
									onclick={() => previewSuggestion(sug)}
									class="inline-flex items-center gap-1 rounded-xl border border-stone-200 bg-white px-2.5 py-1.5 text-xs font-medium text-stone-700 transition hover:bg-stone-100 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200 dark:hover:bg-stone-800"
								>
									<Mail class="h-3.5 w-3.5" />
									<span>Preview</span>
								</button>
								<button
									type="button"
									disabled={isBusy}
									onclick={() => handleSaveSuggestion(sug)}
									class="inline-flex items-center gap-1 rounded-xl bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-emerald-700 disabled:opacity-50"
								>
									{#if isBusy}
										<Loader2 class="h-3.5 w-3.5 animate-spin" />
									{:else}
										<Check class="h-3.5 w-3.5" />
									{/if}
									<span>Save</span>
								</button>
								<button
									type="button"
									disabled={isBusy}
									onclick={() => handleDismissSuggestion(sug)}
									title="Dismiss suggestion"
									aria-label={`Dismiss ${sug.subject}`}
									class="inline-flex items-center justify-center rounded-xl border border-stone-200 p-1.5 text-stone-500 transition hover:bg-stone-100 hover:text-stone-800 disabled:opacity-50 dark:border-stone-700 dark:text-stone-400 dark:hover:bg-stone-800"
								>
									<X class="h-3.5 w-3.5" />
								</button>
							</div>
						</div>
					{/each}
				</div>
			{/if}
		{/if}
	</div>
</div>

<EmailReaderDrawer event={activeEmailEvent} onClose={() => (activeEmailEvent = null)} />
