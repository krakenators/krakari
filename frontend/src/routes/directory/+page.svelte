<script lang="ts">
	import {
		Building2,
		Calendar,
		Car,
		Check,
		ChevronDown,
		ChevronRight,
		FileBadge,
		FileText,
		GitMerge,
		Home,
		Loader2,
		MapPin,
		Paperclip,
		PawPrint,
		Pencil,
		Plus,
		Search,
		Sparkles,
		Star,
		Trash2,
		User,
		Users,
		X
	} from 'lucide-svelte';
	import { api } from '$lib/api/client';
	import type { DocumentSummary, EntityItem, EntityType, EventRecord } from '$lib/api/types';
	import { appState } from '$lib/stores/user.svelte';
	import { formatShortDate } from '$lib/utils/markdown';

	interface GroupDef {
		key: string;
		label: string;
		types: EntityType[];
	}

	const GROUPS: GroupDef[] = [
		{ key: 'people', label: 'People', types: ['person'] },
		{ key: 'pets', label: 'Pets', types: ['pet'] },
		{ key: 'vehicles', label: 'Vehicles', types: ['vehicle'] },
		{ key: 'assets', label: 'Home & Assets', types: ['asset'] },
		{ key: 'providers', label: 'Providers', types: ['provider'] },
		{ key: 'other', label: 'Policies, Places & Concepts', types: ['policy', 'place', 'concept'] }
	];

	const ENTITY_TYPES: { value: EntityType; label: string }[] = [
		{ value: 'person', label: 'Person' },
		{ value: 'pet', label: 'Pet' },
		{ value: 'vehicle', label: 'Vehicle' },
		{ value: 'asset', label: 'Home / Asset' },
		{ value: 'provider', label: 'Provider / Clinic' },
		{ value: 'policy', label: 'Insurance / Policy' },
		{ value: 'place', label: 'Place' },
		{ value: 'concept', label: 'Concept' }
	];

	interface AttrRow {
		id: number;
		key: string;
		value: string;
	}

	type TabKey = 'core' | 'all' | 'family' | 'home_auto' | 'providers' | 'other';

	const TABS: { key: TabKey; label: string; types?: EntityType[] }[] = [
		{ key: 'core', label: 'Core' },
		{ key: 'all', label: 'All' },
		{ key: 'family', label: 'People & Pets', types: ['person', 'pet'] },
		{ key: 'home_auto', label: 'Vehicles & Home', types: ['vehicle', 'asset'] },
		{ key: 'providers', label: 'Providers', types: ['provider'] },
		{ key: 'other', label: 'Policies & Places', types: ['policy', 'place', 'concept'] }
	];

	const INITIAL_SECTION_LIMIT = 8;

	let search = $state('');
	let activeTab = $state<TabKey>('core');
	let collapsedSections = $state<Record<string, boolean>>({});
	let expandedLimits = $state<Record<string, boolean>>({});
	let errorMsg = $state<string | null>(null);

	// Slide-over entity detail drawer state
	let selectedEntityId = $state<string | null>(null);
	let relatedDocs = $state<DocumentSummary[]>([]);
	let relatedEvents = $state<EventRecord[]>([]);
	let relatedLoading = $state(false);

	let selectedEntity = $derived(
		selectedEntityId ? appState.entities.find((e) => e.id === selectedEntityId) ?? null : null
	);

	// Default to 'all' if user has no core entities yet
	$effect(() => {
		if (appState.entitiesLoaded && activeTab === 'core') {
			const hasCore = appState.entities.some((e) => e.is_core);
			if (!hasCore && appState.entities.length > 0) {
				activeTab = 'all';
			}
		}
	});

	// Load linked documents & timeline events when opening an entity drawer
	$effect(() => {
		const ent = selectedEntity;
		void appState.currentUser;
		void appState.recordsVersion;
		if (!ent) {
			relatedDocs = [];
			relatedEvents = [];
			return;
		}
		relatedLoading = true;
		Promise.all([
			api.listDocuments({ entity: ent.canonical_name, limit: 8 }).catch(() => []),
			api.listEvents({ entity: ent.canonical_name, limit: 8 }).catch(() => [])
		])
			.then(([docs, evs]) => {
				relatedDocs = docs;
				relatedEvents = evs;
			})
			.finally(() => {
				relatedLoading = false;
			});
	});

	function tabCount(key: TabKey): number {
		if (key === 'all') return appState.entities.length;
		if (key === 'core') return appState.entities.filter((e) => e.is_core).length;
		const def = TABS.find((t) => t.key === key);
		if (!def?.types) return 0;
		return appState.entities.filter((e) => def.types!.includes(e.entity_type)).length;
	}

	function toggleSection(key: string) {
		collapsedSections = { ...collapsedSections, [key]: !collapsedSections[key] };
	}

	function expandSectionLimit(key: string) {
		expandedLimits = { ...expandedLimits, [key]: true };
	}

	// Modal state
	let modalOpen = $state(false);
	let editingEntityId = $state<string | null>(null);
	let formType = $state<EntityType>('asset');
	let formName = $state('');
	let formAliases = $state('');
	let formDescription = $state('');
	let formIsCore = $state(false);
	let formAttrs = $state<AttrRow[]>([]);
	let nextAttrId = 1;
	let saving = $state(false);

	// Merge modal state
	let mergeSource = $state<EntityItem | null>(null);
	let mergeTargetId = $state<string>('');
	let merging = $state(false);

	let mergeCandidates = $derived.by(() => {
		if (!mergeSource) return [];
		const src = mergeSource;
		return appState.entities
			.filter((e) => e.id !== src.id)
			.sort((a, b) => {
				const aSame = a.entity_type === src.entity_type ? 0 : 1;
				const bSame = b.entity_type === src.entity_type ? 0 : 1;
				if (aSame !== bSame) return aSame - bSame;
				return a.canonical_name.localeCompare(b.canonical_name);
			});
	});

	let filteredEntities = $derived.by(() => {
		const q = search.trim().toLowerCase();
		const tabDef = TABS.find((t) => t.key === activeTab);
		return appState.entities
			.filter((ent) => {
				// Searching always spans the full directory so nothing is hidden
				if (!q) {
					if (activeTab === 'core' && !ent.is_core) return false;
					if (tabDef?.types && !tabDef.types.includes(ent.entity_type)) return false;
				} else {
					const matches =
						ent.canonical_name.toLowerCase().includes(q) ||
						(ent.description || '').toLowerCase().includes(q) ||
						ent.aliases.some((a) => a.toLowerCase().includes(q)) ||
						JSON.stringify(ent.attributes || {}).toLowerCase().includes(q);
					if (!matches) return false;
				}
				return true;
			})
			.sort((a, b) => {
				if (a.is_core !== b.is_core) return a.is_core ? -1 : 1;
				return a.canonical_name.localeCompare(b.canonical_name);
			});
	});

	let groupedSections = $derived.by(() => {
		return GROUPS.map((g) => ({
			...g,
			items: filteredEntities.filter((e) => g.types.includes(e.entity_type))
		})).filter((g) => g.items.length > 0);
	});

	function iconForType(t: EntityType) {
		switch (t) {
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
			case 'concept':
				return Sparkles;
		}
	}

	function openCreateModal(defaultType: EntityType = 'asset') {
		editingEntityId = null;
		formType = defaultType;
		formName = '';
		formAliases = '';
		formDescription = '';
		formIsCore = defaultType === 'person' || defaultType === 'pet' || defaultType === 'vehicle';
		formAttrs = [{ id: nextAttrId++, key: '', value: '' }];
		errorMsg = null;
		modalOpen = true;
	}

	function openEditModal(ent: EntityItem) {
		editingEntityId = ent.id;
		formType = ent.entity_type;
		formName = ent.canonical_name;
		formAliases = ent.aliases.join(', ');
		formDescription = ent.description || '';
		formIsCore = ent.is_core;
		const entries = Object.entries(ent.attributes || {});
		formAttrs =
			entries.length > 0
				? entries.map(([k, v]) => ({ id: nextAttrId++, key: k, value: String(v ?? '') }))
				: [{ id: nextAttrId++, key: '', value: '' }];
		errorMsg = null;
		modalOpen = true;
	}

	function addAttrRow() {
		formAttrs = [...formAttrs, { id: nextAttrId++, key: '', value: '' }];
	}

	function removeAttrRow(id: number) {
		formAttrs = formAttrs.filter((r) => r.id !== id);
	}

	async function saveEntity() {
		if (!formName.trim()) return;
		saving = true;
		errorMsg = null;

		const aliases = formAliases
			.split(',')
			.map((s) => s.trim())
			.filter(Boolean);
		const attributes: Record<string, string> = {};
		for (const row of formAttrs) {
			const k = row.key.trim();
			const v = row.value.trim();
			if (k && v) attributes[k] = v;
		}

		try {
			if (editingEntityId) {
				await api.updateEntity(editingEntityId, {
					entity_type: formType,
					canonical_name: formName.trim(),
					aliases,
					description: formDescription.trim() || null,
					attributes,
					is_core: formIsCore
				});
			} else {
				await api.createEntity({
					entity_type: formType,
					canonical_name: formName.trim(),
					aliases,
					description: formDescription.trim() || null,
					attributes,
					is_core: formIsCore
				});
			}
			await appState.refreshEntities();
			modalOpen = false;
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to save directory entry';
		} finally {
			saving = false;
		}
	}

	async function toggleCore(ent: EntityItem) {
		errorMsg = null;
		try {
			await api.updateEntity(ent.id, { is_core: !ent.is_core });
			await appState.refreshEntities();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to update entity';
		}
	}

	async function deleteEntity(ent: EntityItem) {
		if (!confirm(`Delete "${ent.canonical_name}" from the Household Directory?`)) return;
		errorMsg = null;
		try {
			await api.deleteEntity(ent.id);
			if (selectedEntityId === ent.id) {
				selectedEntityId = null;
			}
			await appState.refreshEntities();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to delete entity';
		}
	}

	function openMergeModal(ent: EntityItem) {
		mergeSource = ent;
		const sameType = appState.entities.find(
			(e) => e.id !== ent.id && e.entity_type === ent.entity_type
		);
		const fallback = appState.entities.find((e) => e.id !== ent.id);
		mergeTargetId = sameType?.id || fallback?.id || '';
		errorMsg = null;
	}

	async function confirmMerge() {
		if (!mergeSource || !mergeTargetId) return;
		merging = true;
		errorMsg = null;
		try {
			await api.mergeEntity(mergeSource.id, mergeTargetId);
			if (selectedEntityId === mergeSource.id) {
				selectedEntityId = mergeTargetId;
			}
			await appState.refreshEntities();
			appState.notifyRecordsChanged();
			mergeSource = null;
			mergeTargetId = '';
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to merge entities';
		} finally {
			merging = false;
		}
	}

	function formatAttrKey(k: string): string {
		return k.replace(/_/g, ' ');
	}

	function handleDirectoryKeydown(e: KeyboardEvent) {
		if (e.key !== 'Escape') return;
		if (mergeSource) {
			mergeSource = null;
		} else if (modalOpen) {
			modalOpen = false;
		} else if (selectedEntityId) {
			selectedEntityId = null;
		}
	}
</script>

<svelte:window onkeydown={handleDirectoryKeydown} />

<div class="flex-1 overflow-y-auto px-4 py-6 md:px-8">
	<div class="mx-auto max-w-4xl space-y-5 pb-10">
		<!-- Header -->
		<div class="flex flex-wrap items-center justify-between gap-3">
			<div>
				<h1 class="text-xl font-semibold tracking-tight text-stone-900 sm:text-2xl dark:text-stone-100">
					Household Directory
				</h1>
				<p class="text-xs text-stone-500 dark:text-stone-400">
					Standing facts, aliases, microchips, VINs, filter sizes &amp; providers searchable via <code class="rounded bg-stone-200/70 px-1 py-0.5 text-[11px] dark:bg-stone-800">lookup_entity</code>.
				</p>
			</div>
			<button
				type="button"
				onclick={() => openCreateModal('asset')}
				class="inline-flex items-center gap-1.5 rounded-xl bg-stone-900 px-3.5 py-2 text-xs font-medium text-stone-50 shadow-xs transition hover:bg-stone-800 dark:bg-amber-600 dark:text-stone-950 dark:hover:bg-amber-500"
			>
				<Plus class="h-4 w-4" />
				<span>Add Entry</span>
			</button>
		</div>

		<!-- Search Bar -->
		<div class="relative">
			<Search class="pointer-events-none absolute top-1/2 left-3.5 h-4 w-4 -translate-y-1/2 text-stone-400" />
			<input
				type="text"
				bind:value={search}
				placeholder="Search all entries by name, alias, microchip, VIN, filter size…"
				class="w-full rounded-2xl border border-stone-200/90 bg-white py-2.5 pr-9 pl-10 text-sm text-stone-900 shadow-2xs outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-[#1d1d1b] dark:text-stone-100"
			/>
			{#if search}
				<button
					type="button"
					aria-label="Clear search"
					onclick={() => (search = '')}
					class="absolute top-1/2 right-2.5 -translate-y-1/2 rounded-full p-1 text-stone-400 hover:bg-stone-100 dark:hover:bg-stone-800"
				>
					<X class="h-3.5 w-3.5" />
				</button>
			{/if}
		</div>

		<!-- Category Tabs with Live Counts -->
		{#if !search.trim()}
			<div class="flex flex-wrap items-center gap-1.5">
				{#each TABS as tab (tab.key)}
					{@const count = tabCount(tab.key)}
					{@const active = activeTab === tab.key}
					<button
						type="button"
						onclick={() => (activeTab = tab.key)}
						class="inline-flex items-center gap-1.5 rounded-full px-3 py-1.5 text-xs font-medium transition {active
							? 'bg-stone-900 text-stone-50 shadow-2xs dark:bg-amber-600 dark:text-stone-950'
							: 'border border-stone-200/90 bg-white text-stone-600 hover:bg-stone-100 dark:border-stone-700/80 dark:bg-[#1d1d1b] dark:text-stone-300 dark:hover:bg-stone-800'}"
					>
						{#if tab.key === 'core'}
							<Star class="h-3 w-3 {active ? 'fill-current' : 'text-amber-500'}" />
						{/if}
						<span>{tab.label}</span>
						<span
							class="rounded-full px-1.5 py-0.2 text-[10px] {active
								? 'bg-white/20 text-inherit dark:bg-black/15'
								: 'bg-stone-100 text-stone-500 dark:bg-stone-800 dark:text-stone-400'}"
						>
							{count}
						</span>
					</button>
				{/each}
			</div>
		{:else}
			<p class="text-xs text-stone-500 dark:text-stone-400">
				Showing {filteredEntities.length} {filteredEntities.length === 1 ? 'match' : 'matches'} across all {appState.entities.length} directory entries.
			</p>
		{/if}

		{#if errorMsg && !modalOpen}
			<div
				class="rounded-2xl border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-800 dark:border-red-900/60 dark:bg-red-950/40 dark:text-red-300"
			>
				{errorMsg}
			</div>
		{/if}

		<!-- Collapsible Compact Ontology Sections -->
		{#if !appState.entitiesLoaded}
			<div class="space-y-2.5">
				{#each [1, 2, 3, 4, 5] as n (n)}
					<div class="h-16 animate-pulse rounded-2xl bg-stone-200/70 dark:bg-stone-800/70"></div>
				{/each}
			</div>
		{:else if groupedSections.length === 0}
			<div
				class="rounded-2xl border border-dashed border-stone-300 p-10 text-center dark:border-stone-700"
			>
				<Users class="mx-auto h-7 w-7 text-stone-400" />
				<p class="mt-2 text-sm font-medium text-stone-700 dark:text-stone-300">
					No directory entries found
				</p>
				<p class="mt-1 text-xs text-stone-500 dark:text-stone-400">
					{#if activeTab === 'core' && !search.trim()}
						Star important household entries to pin them to Core, or switch to All.
					{:else}
						Add your vehicles, home appliances, vet clinics, or standing facts so Krakari always knows them.
					{/if}
				</p>
			</div>
		{:else}
			<div class="space-y-5">
				{#each groupedSections as section (section.key)}
					{@const isCollapsed = Boolean(collapsedSections[section.key]) && !search.trim()}
					{@const showAll = Boolean(expandedLimits[section.key]) || Boolean(search.trim()) || activeTab !== 'all'}
					{@const visibleItems = showAll ? section.items : section.items.slice(0, INITIAL_SECTION_LIMIT)}
					{@const hiddenCount = section.items.length - visibleItems.length}
					<section class="space-y-2">
						<div class="flex items-center justify-between">
							<button
								type="button"
								onclick={() => toggleSection(section.key)}
								class="inline-flex items-center gap-1.5 text-xs font-semibold tracking-wider text-stone-500 uppercase hover:text-stone-800 dark:text-stone-400 dark:hover:text-stone-200"
							>
								{#if isCollapsed}
									<ChevronRight class="h-3.5 w-3.5" />
								{:else}
									<ChevronDown class="h-3.5 w-3.5" />
								{/if}
								<span>{section.label} ({section.items.length})</span>
							</button>
							<button
								type="button"
								onclick={() => openCreateModal(section.types[0])}
								class="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium text-stone-500 hover:bg-stone-200/70 hover:text-stone-800 dark:text-stone-400 dark:hover:bg-stone-800 dark:hover:text-stone-200"
							>
								<Plus class="h-3 w-3" />
								<span>Add</span>
							</button>
						</div>

						{#if !isCollapsed}
							<div class="overflow-hidden rounded-2xl border border-stone-200/80 bg-white divide-y divide-stone-100 shadow-2xs dark:border-stone-800 dark:bg-[#1d1d1b] dark:divide-stone-800/80">
								{#each visibleItems as ent (ent.id)}
									{@const Icon = iconForType(ent.entity_type)}
									{@const attrEntries = Object.entries(ent.attributes || {}).filter(([, v]) => v !== null && String(v).trim() !== '')}
									<button
										type="button"
										onclick={() => (selectedEntityId = ent.id)}
										class="flex w-full items-center gap-3 px-4 py-3 text-left transition hover:bg-amber-50/40 dark:hover:bg-stone-800/50"
									>
										<span
											class="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-amber-100/80 text-amber-800 dark:bg-amber-500/15 dark:text-amber-400"
										>
											<Icon class="h-4 w-4" />
										</span>
										<div class="min-w-0 flex-1">
											<div class="flex items-center gap-1.5">
												<span class="truncate text-sm font-semibold text-stone-900 dark:text-stone-100">
													{ent.canonical_name}
												</span>
												{#if ent.is_core}
													<Star class="h-3.5 w-3.5 shrink-0 fill-amber-500 text-amber-500" />
												{/if}
												{#if ent.aliases.length > 0}
													<span class="hidden shrink-0 rounded-full bg-stone-100 px-1.5 py-0.5 text-[10px] text-stone-500 sm:inline dark:bg-stone-800 dark:text-stone-400">
														{ent.aliases.slice(0, 2).join(', ')}{ent.aliases.length > 2 ? ` +${ent.aliases.length - 2}` : ''}
													</span>
												{/if}
											</div>
											{#if attrEntries.length > 0}
												<p class="mt-0.5 truncate text-xs text-stone-500 dark:text-stone-400">
													{attrEntries
														.slice(0, 2)
														.map(([k, v]) => `${formatAttrKey(k)}: ${v}`)
														.join(' • ')}
													{#if attrEntries.length > 2}
														<span> • +{attrEntries.length - 2} more</span>
													{/if}
												</p>
											{:else if ent.description}
												<p class="mt-0.5 truncate text-xs text-stone-500 dark:text-stone-400">
													{ent.description}
												</p>
											{:else}
												<p class="mt-0.5 text-xs capitalize text-stone-400 dark:text-stone-500">
													{ent.entity_type}
												</p>
											{/if}
										</div>
										<ChevronRight class="h-4 w-4 shrink-0 text-stone-300 dark:text-stone-600" />
									</button>
								{/each}
							</div>

							{#if hiddenCount > 0}
								<button
									type="button"
									onclick={() => expandSectionLimit(section.key)}
									class="w-full rounded-xl border border-stone-200/80 bg-white/80 py-2 text-xs font-medium text-stone-600 transition hover:bg-stone-100 hover:text-stone-900 dark:border-stone-800 dark:bg-[#1d1d1b] dark:text-stone-300 dark:hover:bg-stone-800"
								>
									Show {hiddenCount} more {section.label.toLowerCase()}
								</button>
							{/if}
						{/if}
					</section>
				{/each}
			</div>
		{/if}
	</div>
</div>

<!-- Slide-Over Entity Detail Drawer -->
{#if selectedEntity}
	{@const Icon = iconForType(selectedEntity.entity_type)}
	{@const attrEntries = Object.entries(selectedEntity.attributes || {}).filter(([, v]) => v !== null && String(v).trim() !== '')}
	<div
		role="dialog"
		aria-modal="true"
		aria-label={`${selectedEntity.canonical_name} details`}
		class="fixed inset-0 z-[60] flex justify-end"
	>
		<button
			type="button"
			aria-label="Close entity details"
			onclick={() => (selectedEntityId = null)}
			class="fixed inset-0 bg-stone-950/40 backdrop-blur-[1px]"
		></button>
		<div
			class="relative z-10 flex h-full w-full max-w-lg flex-col bg-[#faf8f5] shadow-2xl dark:bg-[#1a1a18]"
		>
			<!-- Drawer Header -->
			<div class="flex items-start justify-between gap-3 border-b border-stone-200/80 px-5 py-4 dark:border-stone-800">
				<div class="flex min-w-0 items-start gap-3">
					<span
						class="mt-0.5 flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-amber-100/80 text-amber-800 dark:bg-amber-500/15 dark:text-amber-400"
					>
						<Icon class="h-5 w-5" />
					</span>
					<div class="min-w-0">
						<span class="text-[11px] font-semibold tracking-wider uppercase text-amber-700 dark:text-amber-400">
							{selectedEntity.entity_type}
						</span>
						<h2 class="truncate text-base font-semibold text-stone-900 dark:text-stone-100">
							{selectedEntity.canonical_name}
						</h2>
					</div>
				</div>
				<div class="flex shrink-0 items-center gap-0.5">
					<button
						type="button"
						onclick={() => selectedEntity && toggleCore(selectedEntity)}
						title={selectedEntity.is_core ? 'Core entity (click to unstar)' : 'Pin to Core Household'}
						class="rounded-lg p-1.5 transition {selectedEntity.is_core
							? 'text-amber-500 hover:bg-amber-50 dark:hover:bg-amber-500/10'
							: 'text-stone-400 hover:bg-stone-200/70 hover:text-stone-700 dark:hover:bg-stone-800'}"
					>
						<Star class="h-4 w-4 {selectedEntity.is_core ? 'fill-current' : ''}" />
					</button>
					<button
						type="button"
						onclick={() => selectedEntity && openMergeModal(selectedEntity)}
						title="Merge duplicate into another entry"
						class="rounded-lg p-1.5 text-stone-500 hover:bg-stone-200/70 hover:text-stone-900 dark:text-stone-400 dark:hover:bg-stone-800"
					>
						<GitMerge class="h-4 w-4" />
					</button>
					<button
						type="button"
						onclick={() => selectedEntity && openEditModal(selectedEntity)}
						title="Edit entry"
						class="rounded-lg p-1.5 text-stone-500 hover:bg-stone-200/70 hover:text-stone-900 dark:text-stone-400 dark:hover:bg-stone-800"
					>
						<Pencil class="h-4 w-4" />
					</button>
					<button
						type="button"
						onclick={() => selectedEntity && deleteEntity(selectedEntity)}
						title="Delete entry"
						class="rounded-lg p-1.5 text-stone-500 hover:bg-red-100 hover:text-red-700 dark:text-stone-400 dark:hover:bg-red-950/60 dark:hover:text-red-400"
					>
						<Trash2 class="h-4 w-4" />
					</button>
					<button
						type="button"
						onclick={() => (selectedEntityId = null)}
						aria-label="Close"
						class="rounded-lg p-1.5 text-stone-500 hover:bg-stone-200/70 dark:text-stone-400 dark:hover:bg-stone-800"
					>
						<X class="h-5 w-5" />
					</button>
				</div>
			</div>

			<!-- Drawer Body -->
			<div class="flex-1 space-y-5 overflow-y-auto px-5 py-4">
				{#if selectedEntity.aliases.length > 0}
					<div>
						<p class="text-[11px] font-semibold tracking-wider text-stone-400 uppercase">Also Known As</p>
						<div class="mt-1.5 flex flex-wrap gap-1.5">
							{#each selectedEntity.aliases as alias (alias)}
								<span class="rounded-full bg-stone-200/70 px-2.5 py-0.5 text-xs text-stone-700 dark:bg-stone-800 dark:text-stone-300">
									{alias}
								</span>
							{/each}
						</div>
					</div>
				{/if}

				{#if selectedEntity.description}
					<div>
						<p class="text-[11px] font-semibold tracking-wider text-stone-400 uppercase">Description</p>
						<p class="mt-1 text-sm leading-relaxed text-stone-700 dark:text-stone-300">
							{selectedEntity.description}
						</p>
					</div>
				{/if}

				{#if attrEntries.length > 0}
					<div>
						<p class="text-[11px] font-semibold tracking-wider text-stone-400 uppercase">Standing Facts</p>
						<dl class="mt-1.5 divide-y divide-stone-200/70 rounded-2xl border border-stone-200/80 bg-white px-3.5 py-1 text-xs dark:divide-stone-800 dark:border-stone-800 dark:bg-[#1e1e1c]">
							{#each attrEntries as [k, v] (k)}
								<div class="flex items-baseline justify-between gap-3 py-2">
									<dt class="shrink-0 capitalize text-stone-500 dark:text-stone-400">
										{formatAttrKey(k)}
									</dt>
									<dd class="text-right font-medium break-words text-stone-900 dark:text-stone-100">
										{String(v)}
									</dd>
								</div>
							{/each}
						</dl>
					</div>
				{/if}

				<!-- Linked Records & Timeline -->
				<div class="space-y-4 border-t border-stone-200/80 pt-4 dark:border-stone-800">
					{#if relatedLoading}
						<div class="flex items-center gap-2 text-xs text-stone-500">
							<Loader2 class="h-3.5 w-3.5 animate-spin text-amber-600" />
							<span>Loading linked records…</span>
						</div>
					{:else}
						<div>
							<p class="text-[11px] font-semibold tracking-wider text-stone-400 uppercase">
								Linked Notes &amp; Documents ({relatedDocs.length})
							</p>
							{#if relatedDocs.length === 0}
								<p class="mt-1.5 text-xs text-stone-500 dark:text-stone-400">
									No linked documents yet.
								</p>
							{:else}
								<div class="mt-2 space-y-1.5">
									{#each relatedDocs as doc (doc.id)}
										<button
											type="button"
											onclick={() => appState.openSourceDrawer(doc.id)}
											class="flex w-full items-center gap-2.5 rounded-xl border border-stone-200/80 bg-white px-3 py-2 text-left transition hover:border-amber-400/70 dark:border-stone-800 dark:bg-[#1e1e1c] dark:hover:border-amber-500/50"
										>
											{#if doc.file_url || doc.s3_key}
												<Paperclip class="h-3.5 w-3.5 shrink-0 text-amber-700 dark:text-amber-400" />
											{:else}
												<FileText class="h-3.5 w-3.5 shrink-0 text-stone-400" />
											{/if}
											<div class="min-w-0 flex-1">
												<div class="truncate text-xs font-medium text-stone-900 dark:text-stone-100">
													{doc.title || 'Untitled Document'}
												</div>
												<div class="text-[11px] text-stone-400">
													{formatShortDate(doc.doc_date || doc.ingested_at)}
												</div>
											</div>
											<ChevronRight class="h-3.5 w-3.5 shrink-0 text-stone-300 dark:text-stone-600" />
										</button>
									{/each}
								</div>
							{/if}
						</div>

						{#if relatedEvents.length > 0}
							<div>
								<p class="text-[11px] font-semibold tracking-wider text-stone-400 uppercase">
									Timeline History ({relatedEvents.length})
								</p>
								<div class="mt-2 space-y-1.5">
									{#each relatedEvents as ev (ev.id)}
										<button
											type="button"
											disabled={!ev.document_id}
											onclick={() => ev.document_id && appState.openSourceDrawer(ev.document_id)}
											class="flex w-full items-start gap-2.5 rounded-xl border border-stone-200/80 bg-white px-3 py-2 text-left transition hover:border-amber-400/70 disabled:cursor-default disabled:hover:border-stone-200/80 dark:border-stone-800 dark:bg-[#1e1e1c]"
										>
											<Calendar class="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-700 dark:text-amber-400" />
											<div class="min-w-0 flex-1">
												<div class="truncate text-xs font-medium text-stone-900 dark:text-stone-100">
													{ev.title}
												</div>
												<div class="text-[11px] text-stone-400">
													{formatShortDate(ev.event_date)}{ev.provider_or_location ? ` • ${ev.provider_or_location}` : ''}
												</div>
											</div>
										</button>
									{/each}
								</div>
							</div>
						{/if}
					{/if}
				</div>
			</div>
		</div>
	</div>
{/if}

<!-- Create / Edit Entity Modal -->
{#if modalOpen}
	<div class="fixed inset-0 z-50 flex items-center justify-center p-4">
		<button
			type="button"
			aria-label="Close modal"
			onclick={() => (modalOpen = false)}
			class="fixed inset-0 bg-stone-950/50 backdrop-blur-[1px]"
		></button>

		<div
			class="relative z-10 flex max-h-[90dvh] w-full max-w-lg flex-col overflow-hidden rounded-3xl border border-stone-200 bg-[#faf8f5] shadow-2xl dark:border-stone-800 dark:bg-[#1a1a18]"
		>
			<div class="flex items-center justify-between border-b border-stone-200/80 px-5 py-4 dark:border-stone-800">
				<h2 class="text-base font-semibold text-stone-900 dark:text-stone-100">
					{editingEntityId ? 'Edit Directory Entry' : 'Add Directory Entry'}
				</h2>
				<button
					type="button"
					onclick={() => (modalOpen = false)}
					aria-label="Close"
					class="rounded-lg p-1.5 text-stone-500 hover:bg-stone-200/70 dark:text-stone-400 dark:hover:bg-stone-800"
				>
					<X class="h-5 w-5" />
				</button>
			</div>

			<form
				onsubmit={(e) => {
					e.preventDefault();
					saveEntity();
				}}
				class="flex-1 space-y-4 overflow-y-auto px-5 py-4"
			>
				{#if errorMsg}
					<div
						class="rounded-xl border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800 dark:border-red-900/60 dark:bg-red-950/40 dark:text-red-300"
					>
						{errorMsg}
					</div>
				{/if}

				<div class="grid gap-3 sm:grid-cols-2">
					<label class="block text-xs font-medium text-stone-600 dark:text-stone-300">
						Type
						<select
							bind:value={formType}
							class="mt-1 w-full rounded-xl border border-stone-300 bg-white px-3 py-2 text-sm text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
						>
							{#each ENTITY_TYPES as t (t.value)}
								<option value={t.value}>{t.label}</option>
							{/each}
						</select>
					</label>

					<label class="block text-xs font-medium text-stone-600 dark:text-stone-300">
						Canonical Name
						<input
							type="text"
							required
							bind:value={formName}
							placeholder="e.g. 2022 Subaru Outback"
							class="mt-1 w-full rounded-xl border border-stone-300 bg-white px-3 py-2 text-sm text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
						/>
					</label>
				</div>

				<label class="block text-xs font-medium text-stone-600 dark:text-stone-300">
					Aliases / Nicknames (comma-separated)
					<input
						type="text"
						bind:value={formAliases}
						placeholder="e.g. Subaru, Outback, Subie"
						class="mt-1 w-full rounded-xl border border-stone-300 bg-white px-3 py-2 text-sm text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
					/>
				</label>

				<label class="block text-xs font-medium text-stone-600 dark:text-stone-300">
					Description
					<textarea
						rows={2}
						bind:value={formDescription}
						placeholder="Short description or relationship"
						class="mt-1 w-full rounded-xl border border-stone-300 bg-white px-3 py-2 text-sm text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
					></textarea>
				</label>

				<!-- Standing Facts Key/Value Editor -->
				<div class="space-y-2">
					<div class="flex items-center justify-between">
						<span class="text-xs font-medium text-stone-600 dark:text-stone-300">
							Standing Facts (Key / Value)
						</span>
						<button
							type="button"
							onclick={addAttrRow}
							class="inline-flex items-center gap-1 rounded-lg px-2 py-1 text-xs font-medium text-amber-800 hover:bg-amber-100/70 dark:text-amber-400 dark:hover:bg-amber-500/15"
						>
							<Plus class="h-3.5 w-3.5" />
							<span>Add Fact</span>
						</button>
					</div>
					<div class="space-y-2">
						{#each formAttrs as row (row.id)}
							<div class="flex items-center gap-2">
								<input
									type="text"
									bind:value={row.key}
									placeholder="Key (e.g. filter_size)"
									class="w-2/5 rounded-xl border border-stone-300 bg-white px-2.5 py-1.5 text-xs text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
								/>
								<input
									type="text"
									bind:value={row.value}
									placeholder="Value (e.g. 16x25x4 MERV 11)"
									class="flex-1 rounded-xl border border-stone-300 bg-white px-2.5 py-1.5 text-xs text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
								/>
								<button
									type="button"
									onclick={() => removeAttrRow(row.id)}
									aria-label="Remove fact"
									class="rounded-lg p-1.5 text-stone-400 hover:bg-red-100 hover:text-red-700 dark:hover:bg-red-950/60"
								>
									<X class="h-3.5 w-3.5" />
								</button>
							</div>
						{/each}
					</div>
				</div>

				<!-- Core Entity Toggle -->
				<label
					class="flex cursor-pointer items-start gap-3 rounded-2xl border border-stone-200 bg-white p-3 dark:border-stone-800 dark:bg-[#222220]"
				>
					<input
						type="checkbox"
						bind:checked={formIsCore}
						class="mt-0.5 h-4 w-4 rounded accent-amber-600"
					/>
					<div class="text-xs">
						<div class="font-semibold text-stone-900 dark:text-stone-100">Core Household Entity</div>
						<p class="mt-0.5 text-stone-500 dark:text-stone-400">
							Included in ingestion prompts for automatic nickname/alias resolution. Non-core entries stay searchable via <code class="text-[10px]">lookup_entity</code>.
						</p>
					</div>
				</label>

				<div class="flex justify-end gap-2 border-t border-stone-200/80 pt-3 dark:border-stone-800">
					<button
						type="button"
						onclick={() => (modalOpen = false)}
						class="rounded-xl px-4 py-2 text-xs font-medium text-stone-600 hover:bg-stone-200/70 dark:text-stone-300 dark:hover:bg-stone-800"
					>
						Cancel
					</button>
					<button
						type="submit"
						disabled={saving}
						class="inline-flex items-center gap-1.5 rounded-xl bg-stone-900 px-4 py-2 text-xs font-medium text-stone-50 hover:bg-stone-800 disabled:opacity-50 dark:bg-amber-600 dark:text-stone-950 dark:hover:bg-amber-500"
					>
						<Check class="h-3.5 w-3.5" />
						<span>{saving ? 'Saving…' : editingEntityId ? 'Save Changes' : 'Create Entry'}</span>
					</button>
				</div>
			</form>
		</div>
	</div>
{/if}

<!-- Merge Entity Modal -->
{#if mergeSource}
	<div class="fixed inset-0 z-50 flex items-center justify-center p-4">
		<button
			type="button"
			aria-label="Close merge modal"
			onclick={() => (mergeSource = null)}
			class="fixed inset-0 bg-stone-950/50 backdrop-blur-[1px]"
		></button>

		<div
			class="relative z-10 w-full max-w-md overflow-hidden rounded-3xl border border-stone-200 bg-[#faf8f5] shadow-2xl dark:border-stone-800 dark:bg-[#1a1a18]"
		>
			<div class="flex items-center justify-between border-b border-stone-200/80 px-5 py-4 dark:border-stone-800">
				<div class="flex items-center gap-2">
					<GitMerge class="h-4 w-4 text-amber-600 dark:text-amber-400" />
					<h2 class="text-base font-semibold text-stone-900 dark:text-stone-100">Merge Duplicate</h2>
				</div>
				<button
					type="button"
					onclick={() => (mergeSource = null)}
					aria-label="Close"
					class="rounded-lg p-1.5 text-stone-500 hover:bg-stone-200/70 dark:text-stone-400 dark:hover:bg-stone-800"
				>
					<X class="h-5 w-5" />
				</button>
			</div>

			<div class="space-y-4 px-5 py-4">
				<p class="text-xs leading-relaxed text-stone-600 dark:text-stone-300">
					Merge <strong class="text-stone-900 dark:text-stone-100">{mergeSource.canonical_name}</strong> into a target entry. Its name and aliases become aliases on the target, standing facts are combined, and linked documents &amp; events are updated automatically.
				</p>

				<label class="block text-xs font-medium text-stone-600 dark:text-stone-300">
					Merge into target entry
					<select
						bind:value={mergeTargetId}
						class="mt-1.5 w-full rounded-xl border border-stone-300 bg-white px-3 py-2.5 text-sm text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
					>
						{#each mergeCandidates as cand (cand.id)}
							<option value={cand.id}>
								{cand.canonical_name} ({cand.entity_type})
							</option>
						{/each}
					</select>
				</label>

				{#if errorMsg}
					<div
						class="rounded-xl border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800 dark:border-red-900/60 dark:bg-red-950/40 dark:text-red-300"
					>
						{errorMsg}
					</div>
				{/if}

				<div class="flex justify-end gap-2 border-t border-stone-200/80 pt-3 dark:border-stone-800">
					<button
						type="button"
						onclick={() => (mergeSource = null)}
						class="rounded-xl px-4 py-2 text-xs font-medium text-stone-600 hover:bg-stone-200/70 dark:text-stone-300 dark:hover:bg-stone-800"
					>
						Cancel
					</button>
					<button
						type="button"
						disabled={merging || !mergeTargetId}
						onclick={confirmMerge}
						class="inline-flex items-center gap-1.5 rounded-xl bg-amber-700 px-4 py-2 text-xs font-medium text-white hover:bg-amber-800 disabled:opacity-50 dark:bg-amber-600 dark:text-stone-950 dark:hover:bg-amber-500"
					>
						<GitMerge class="h-3.5 w-3.5" />
						<span>{merging ? 'Merging…' : 'Merge Entries'}</span>
					</button>
				</div>
			</div>
		</div>
	</div>
{/if}
