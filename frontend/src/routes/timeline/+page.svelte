<script lang="ts">
	import {
		Calendar,
		CalendarClock,
		Car,
		Check,
		ChevronDown,
		ChevronRight,
		FileText,
		GraduationCap,
		Home,
		Loader2,
		Lock,
		MapPin,
		Paperclip,
		PawPrint,
		Pencil,
		Pill,
		Plane,
		Search,
		Shield,
		ShoppingBag,
		Stethoscope,
		Trash2,
		X
	} from 'lucide-svelte';
	import { api } from '$lib/api/client';
	import type { EventRecord } from '$lib/api/types';
	import { appState } from '$lib/stores/user.svelte';
	import { formatShortDate, localTodayIso } from '$lib/utils/markdown';

	const PAGE_SIZE = 60;

	const EVENT_CATEGORIES = [
		{ value: '', label: 'All Categories' },
		{ value: 'doctor_visit', label: 'Doctor Visit' },
		{ value: 'dental', label: 'Dental' },
		{ value: 'vaccine', label: 'Vaccine' },
		{ value: 'prescription', label: 'Prescription' },
		{ value: 'home_maintenance', label: 'Home Maintenance' },
		{ value: 'car_service', label: 'Car Service' },
		{ value: 'purchase', label: 'Purchase' },
		{ value: 'travel', label: 'Travel' },
		{ value: 'school', label: 'School' },
		{ value: 'general', label: 'General' }
	];

	let events = $state<EventRecord[]>([]);
	let loading = $state(true);
	let loadingMore = $state(false);
	let hasMore = $state(false);
	let errorMsg = $state<string | null>(null);

	// Filters
	let selectedEntity = $state<string>('');
	let selectedCategory = $state<string>('');
	let selectedVisibility = $state<string>('');
	let selectedTimeframe = $state<string>('all'); // 'all' | 'upcoming' | '2026' | '2025' ...
	let searchQuery = $state<string>('');

	// Expandable rows & collapsible months
	let expandedEventId = $state<string | null>(null);
	let collapsedMonths = $state<Record<string, boolean>>({});

	// Inline editing state
	let editingId = $state<string | null>(null);
	let editTitle = $state('');
	let editDate = $state('');
	let editCategory = $state('general');
	let editProvider = $state('');
	let editPeople = $state('');
	let editDetails = $state('');
	let saving = $state(false);

	const todayIso = localTodayIso();

	// Core-only quick filter chips (avoids giant wall of derived clinics/contractors)
	let coreEntityChips = $derived(
		appState.entities
			.filter((e) => e.is_core)
			.sort((a, b) => a.canonical_name.localeCompare(b.canonical_name))
			.map((e) => e.canonical_name)
	);

	let circleOptions = $derived(
		appState.availableCircles.filter(
			(c) => c === 'household' || c === 'private' || appState.currentUserCircles.includes(c)
		)
	);

	async function loadEvents(reset = true) {
		if (reset) {
			loading = true;
			errorMsg = null;
		} else {
			loadingMore = true;
		}
		try {
			const offset = reset ? 0 : events.length;
			const batch = await api.listEvents({
				limit: PAGE_SIZE,
				offset,
				entity: selectedEntity || undefined,
				category: selectedCategory || undefined
			});
			events = reset ? batch : [...events, ...batch];
			hasMore = batch.length === PAGE_SIZE;
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to load events';
		} finally {
			loading = false;
			loadingMore = false;
		}
	}

	$effect(() => {
		void selectedEntity;
		void selectedCategory;
		void appState.currentUser;
		void appState.recordsVersion;
		loadEvents(true);
	});

	let availableYears = $derived.by(() => {
		const years = new Set<string>();
		for (const ev of events) {
			const y = (ev.event_date || '').slice(0, 4);
			if (/^\d{4}$/.test(y)) years.add(y);
		}
		return Array.from(years).sort((a, b) => b.localeCompare(a));
	});

	let filteredEvents = $derived.by(() => {
		const q = searchQuery.trim().toLowerCase();
		return events.filter((ev) => {
			if (selectedVisibility) {
				const vis = ev.visibility || 'household';
				if (vis !== selectedVisibility) return false;
			}
			if (selectedTimeframe === 'upcoming') {
				if (!ev.event_date || ev.event_date <= todayIso) return false;
			} else if (selectedTimeframe !== 'all') {
				if (!(ev.event_date || '').startsWith(selectedTimeframe)) return false;
			}
			if (q) {
				const hay = [
					ev.title,
					ev.provider_or_location || '',
					ev.details || '',
					ev.category || '',
					...(ev.entities || []),
					...(ev.people || []),
					ev.document_title || ''
				]
					.join(' ')
					.toLowerCase();
				if (!hay.includes(q)) return false;
			}
			return true;
		});
	});

	let upcomingEvents = $derived(
		filteredEvents
			.filter((ev) => ev.event_date && ev.event_date > todayIso)
			.sort((a, b) => a.event_date.localeCompare(b.event_date))
	);

	let pastEvents = $derived(
		filteredEvents.filter((ev) => !ev.event_date || ev.event_date <= todayIso)
	);

	let groupedPastEvents = $derived.by(() => {
		const groups: { key: string; label: string; items: EventRecord[] }[] = [];
		const map = new Map<string, { key: string; label: string; items: EventRecord[] }>();
		for (const ev of pastEvents) {
			const ym = (ev.event_date || '').slice(0, 7) || 'unknown';
			let label = 'Undated';
			if (ym !== 'unknown') {
				const [y, m] = ym.split('-').map(Number);
				const dt = new Date(Date.UTC(y, (m || 1) - 1, 1));
				label = dt.toLocaleDateString(undefined, { month: 'long', year: 'numeric', timeZone: 'UTC' });
			}
			let group = map.get(ym);
			if (!group) {
				group = { key: ym, label, items: [] };
				map.set(ym, group);
				groups.push(group);
			}
			group.items.push(ev);
		}
		return groups;
	});

	function toggleMonth(key: string) {
		collapsedMonths = { ...collapsedMonths, [key]: !collapsedMonths[key] };
	}

	function beginEdit(ev: EventRecord) {
		editingId = ev.id;
		editTitle = ev.title;
		editDate = ev.event_date;
		editCategory = ev.category || 'general';
		editProvider = ev.provider_or_location || '';
		editPeople = (ev.entities?.length ? ev.entities : ev.people || []).join(', ');
		editDetails = ev.details || '';
		errorMsg = null;
	}

	async function saveEdit(eventId: string) {
		if (!editTitle.trim() || !editDate) return;
		saving = true;
		errorMsg = null;
		try {
			const parsedNames = editPeople
				.split(',')
				.map((s) => s.trim())
				.filter(Boolean);
			const updated = await api.updateEvent(eventId, {
				title: editTitle.trim(),
				event_date: editDate,
				category: editCategory,
				provider_or_location: editProvider.trim() || null,
				people: parsedNames,
				entities: parsedNames,
				details: editDetails.trim() || null
			});
			events = events.map((e) => (e.id === eventId ? updated : e));
			editingId = null;
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to save event';
		} finally {
			saving = false;
		}
	}

	async function deleteEvent(ev: EventRecord) {
		if (!confirm(`Delete event "${ev.title}"?`)) return;
		errorMsg = null;
		try {
			await api.deleteEvent(ev.id);
			events = events.filter((e) => e.id !== ev.id);
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to delete event';
		}
	}

	function categoryLabel(cat: string): string {
		return cat.replace(/_/g, ' ');
	}

	function categoryBadgeTone(cat: string): string {
		switch (cat) {
			case 'doctor_visit':
			case 'dental':
				return 'bg-rose-100 text-rose-700 ring-rose-200/80 dark:bg-rose-500/20 dark:text-rose-300 dark:ring-rose-500/30';
			case 'vaccine':
			case 'pet':
				return 'bg-emerald-100 text-emerald-700 ring-emerald-200/80 dark:bg-emerald-500/20 dark:text-emerald-300 dark:ring-emerald-500/30';
			case 'prescription':
				return 'bg-pink-100 text-pink-700 ring-pink-200/80 dark:bg-pink-500/20 dark:text-pink-300 dark:ring-pink-500/30';
			case 'car_service':
				return 'bg-sky-100 text-sky-700 ring-sky-200/80 dark:bg-sky-500/20 dark:text-sky-300 dark:ring-sky-500/30';
			case 'home_maintenance':
				return 'bg-amber-100 text-amber-800 ring-amber-200/80 dark:bg-amber-500/20 dark:text-amber-300 dark:ring-amber-500/30';
			case 'travel':
				return 'bg-violet-100 text-violet-700 ring-violet-200/80 dark:bg-violet-500/20 dark:text-violet-300 dark:ring-violet-500/30';
			case 'purchase':
				return 'bg-orange-100 text-orange-700 ring-orange-200/80 dark:bg-orange-500/20 dark:text-orange-300 dark:ring-orange-500/30';
			case 'school':
				return 'bg-indigo-100 text-indigo-700 ring-indigo-200/80 dark:bg-indigo-500/20 dark:text-indigo-300 dark:ring-indigo-500/30';
			default:
				return 'bg-stone-200/90 text-stone-700 ring-stone-300/70 dark:bg-stone-800 dark:text-stone-300 dark:ring-stone-700';
		}
	}

	function formatDayMonth(iso: string): string {
		if (!iso || iso.length < 10) return iso || '—';
		const [y, m, d] = iso.slice(0, 10).split('-').map(Number);
		const dt = new Date(Date.UTC(y, (m || 1) - 1, d || 1));
		return dt.toLocaleDateString(undefined, { month: 'short', day: 'numeric', timeZone: 'UTC' });
	}
</script>

{#snippet categoryIcon(cat: string)}
	{#if cat === 'doctor_visit' || cat === 'dental'}
		<Stethoscope class="h-3.5 w-3.5" />
	{:else if cat === 'vaccine' || cat === 'pet'}
		<PawPrint class="h-3.5 w-3.5" />
	{:else if cat === 'prescription'}
		<Pill class="h-3.5 w-3.5" />
	{:else if cat === 'car_service'}
		<Car class="h-3.5 w-3.5" />
	{:else if cat === 'home_maintenance'}
		<Home class="h-3.5 w-3.5" />
	{:else if cat === 'travel'}
		<Plane class="h-3.5 w-3.5" />
	{:else if cat === 'purchase'}
		<ShoppingBag class="h-3.5 w-3.5" />
	{:else if cat === 'school'}
		<GraduationCap class="h-3.5 w-3.5" />
	{:else}
		<Calendar class="h-3.5 w-3.5" />
	{/if}
{/snippet}

{#snippet eventRow(ev: EventRecord, isUpcoming = false)}
	{@const isExpanded = expandedEventId === ev.id}
	{@const rowEntities = ev.entities?.length ? ev.entities : ev.people || []}
	<div class="group relative pl-8 sm:pl-9">
		<!-- Timeline Rail Icon Node -->
		<span
			class="absolute top-2.5 left-0 flex h-6 w-6 items-center justify-center rounded-full ring-2 {categoryBadgeTone(ev.category)}"
			title={categoryLabel(ev.category)}
		>
			{@render categoryIcon(ev.category)}
		</span>

		<div
			class="rounded-xl border px-3.5 py-2.5 transition {isUpcoming
				? 'border-amber-200/90 bg-amber-50/40 hover:border-amber-300 dark:border-amber-500/25 dark:bg-amber-950/15'
				: 'border-stone-200/75 bg-white/95 hover:border-stone-300 dark:border-stone-800/90 dark:bg-[#1d1d1b] dark:hover:border-stone-700'}"
		>
			{#if editingId === ev.id}
				<form
					onsubmit={(e) => {
						e.preventDefault();
						saveEdit(ev.id);
					}}
					class="space-y-2.5 py-1"
				>
					<input
						type="text"
						required
						bind:value={editTitle}
						placeholder="Event title"
						class="w-full rounded-xl border border-stone-300 bg-stone-50 px-3 py-1.5 text-sm text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
					/>
					<div class="grid gap-2 sm:grid-cols-3">
						<input
							type="date"
							required
							bind:value={editDate}
							class="rounded-xl border border-stone-300 bg-stone-50 px-2.5 py-1.5 text-xs text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
						/>
						<select
							bind:value={editCategory}
							class="rounded-xl border border-stone-300 bg-stone-50 px-2.5 py-1.5 text-xs text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
						>
							{#each EVENT_CATEGORIES.filter((c) => c.value) as cat (cat.value)}
								<option value={cat.value}>{cat.label}</option>
							{/each}
						</select>
						<input
							type="text"
							bind:value={editProvider}
							placeholder="Provider / location"
							class="rounded-xl border border-stone-300 bg-stone-50 px-2.5 py-1.5 text-xs text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
						/>
					</div>
					<input
						type="text"
						bind:value={editPeople}
						placeholder="People / entities (comma-separated)"
						class="w-full rounded-xl border border-stone-300 bg-stone-50 px-2.5 py-1.5 text-xs text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
					/>
					<textarea
						rows={2}
						bind:value={editDetails}
						placeholder="Details (diagnosis, cost, follow-up)"
						class="w-full rounded-xl border border-stone-300 bg-stone-50 px-2.5 py-1.5 text-xs text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
					></textarea>
					<div class="flex justify-end gap-2">
						<button
							type="button"
							onclick={() => (editingId = null)}
							class="inline-flex items-center gap-1 rounded-xl px-3 py-1.5 text-xs text-stone-600 hover:bg-stone-100 dark:text-stone-300 dark:hover:bg-stone-800"
						>
							<X class="h-3.5 w-3.5" />
							Cancel
						</button>
						<button
							type="submit"
							disabled={saving}
							class="inline-flex items-center gap-1 rounded-xl bg-amber-700 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-amber-800 disabled:opacity-50 dark:bg-amber-600 dark:text-stone-950"
						>
							<Check class="h-3.5 w-3.5" />
							<span>{saving ? 'Saving…' : 'Save'}</span>
						</button>
					</div>
				</form>
			{:else}
				<div class="flex items-start justify-between gap-2">
					<button
						type="button"
						onclick={() => (expandedEventId = isExpanded ? null : ev.id)}
						class="min-w-0 flex-1 text-left"
					>
						<!-- Compact Top Line: Date + Title + Provider -->
						<div class="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
							<span class="shrink-0 font-mono text-[11px] font-semibold text-amber-800 dark:text-amber-400">
								{isUpcoming ? formatShortDate(ev.event_date) : formatDayMonth(ev.event_date)}
							</span>
							<span class="text-sm font-semibold text-stone-900 dark:text-stone-100">
								{ev.title}
							</span>
							{#if ev.provider_or_location}
								<span class="inline-flex items-center gap-0.5 text-xs text-stone-500 dark:text-stone-400">
									<MapPin class="h-3 w-3 shrink-0 opacity-60" />
									<span class="truncate">{ev.provider_or_location}</span>
								</span>
							{/if}
						</div>

						<!-- 1-Line Truncated Preview (Expands on click) -->
						{#if ev.details}
							<p
								class="mt-1 text-xs leading-relaxed text-stone-600 dark:text-stone-300 {isExpanded
									? ''
									: 'line-clamp-1'}"
							>
								{ev.details}
							</p>
						{/if}
					</button>

					<!-- Hover-reveal Actions -->
					<div class="flex shrink-0 items-center gap-0.5 opacity-80 transition md:opacity-0 md:group-hover:opacity-100">
						<button
							type="button"
							onclick={() => beginEdit(ev)}
							aria-label="Edit event"
							class="rounded-lg p-1 text-stone-400 hover:bg-stone-100 hover:text-stone-700 dark:hover:bg-stone-800 dark:hover:text-stone-200"
						>
							<Pencil class="h-3.5 w-3.5" />
						</button>
						<button
							type="button"
							onclick={() => deleteEvent(ev)}
							aria-label="Delete event"
							class="rounded-lg p-1 text-stone-400 hover:bg-red-100 hover:text-red-700 dark:hover:bg-red-950/60 dark:hover:text-red-400"
						>
							<Trash2 class="h-3.5 w-3.5" />
						</button>
					</div>
				</div>

				<!-- Tamed Compact Meta Strip (Max 3 entity tags + source + circle) -->
				<div class="mt-2 flex flex-wrap items-center gap-1.5">
					<span class="rounded-full bg-stone-100 px-2 py-0.5 text-[10px] font-medium capitalize text-stone-500 dark:bg-stone-800 dark:text-stone-400">
						{categoryLabel(ev.category)}
					</span>

					{#each (isExpanded ? rowEntities : rowEntities.slice(0, 2)) as ent (ent)}
						<button
							type="button"
							onclick={() => (selectedEntity = selectedEntity === ent ? '' : ent)}
							class="rounded-full bg-amber-100/70 px-2 py-0.5 text-[10px] font-medium text-amber-950 transition hover:bg-amber-200/80 dark:bg-amber-500/15 dark:text-amber-300"
						>
							{ent}
						</button>
					{/each}
					{#if !isExpanded && rowEntities.length > 2}
						<button
							type="button"
							onclick={() => (expandedEventId = ev.id)}
							class="rounded-full bg-stone-100 px-2 py-0.5 text-[10px] font-medium text-stone-500 dark:bg-stone-800 dark:text-stone-400"
						>
							+{rowEntities.length - 2}
						</button>
					{/if}

					{#if ev.visibility === 'private'}
						<span class="inline-flex items-center gap-0.5 rounded-full bg-stone-200/80 px-2 py-0.5 text-[10px] font-medium text-stone-700 dark:bg-stone-800 dark:text-stone-300">
							<Lock class="h-2.5 w-2.5" />
							Private
						</span>
					{:else if ev.visibility && ev.visibility !== 'household'}
						<span class="inline-flex items-center gap-0.5 rounded-full bg-violet-100 px-2 py-0.5 text-[10px] font-medium capitalize text-violet-900 dark:bg-violet-500/20 dark:text-violet-300">
							<Shield class="h-2.5 w-2.5" />
							{ev.visibility}
						</span>
					{/if}

					{#if ev.document_id}
						<button
							type="button"
							onclick={() => ev.document_id && appState.openSourceDrawer(ev.document_id)}
							class="ml-auto inline-flex items-center gap-1 rounded-full border border-stone-200/90 px-2 py-0.5 text-[10px] text-stone-600 transition hover:border-amber-400 hover:text-amber-800 dark:border-stone-700 dark:text-stone-300 dark:hover:border-amber-500/60"
						>
							{#if ev.s3_key || ev.file_url}
								<Paperclip class="h-2.5 w-2.5 text-amber-600 dark:text-amber-400" />
							{:else}
								<FileText class="h-2.5 w-2.5 opacity-70" />
							{/if}
							<span class="max-w-36 truncate">{ev.document_title || 'Source'}</span>
						</button>
					{/if}
				</div>
			{/if}
		</div>
	</div>
{/snippet}

<div class="flex-1 overflow-y-auto px-4 py-6 md:px-8">
	<div class="mx-auto max-w-3xl space-y-4 pb-10">
		<!-- Compact Header -->
		<div class="flex flex-wrap items-center justify-between gap-3">
			<div>
				<h1 class="text-xl font-semibold tracking-tight text-stone-900 sm:text-2xl dark:text-stone-100">
					Timeline
					{#if !loading}
						<span class="ml-1.5 text-sm font-normal text-stone-400">({filteredEvents.length})</span>
					{/if}
				</h1>
				<p class="text-xs text-stone-500 dark:text-stone-400">
					Chronological household log — click any entry to expand details or open its source.
				</p>
			</div>

			<div class="flex flex-wrap items-center gap-2">
				<select
					aria-label="Filter by category"
					bind:value={selectedCategory}
					class="rounded-xl border border-stone-200 bg-white px-3 py-1.5 text-xs font-medium text-stone-700 shadow-2xs outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-[#1d1d1b] dark:text-stone-200"
				>
					{#each EVENT_CATEGORIES as cat (cat.value)}
						<option value={cat.value}>{cat.label}</option>
					{/each}
				</select>

				<div class="inline-flex items-center rounded-full border border-stone-200 bg-white p-0.5 dark:border-stone-700 dark:bg-[#1d1d1b]">
					{#each [
						{ value: '', label: 'All' },
						...circleOptions.map((c) => ({ value: c, label: c.charAt(0).toUpperCase() + c.slice(1) }))
					] as opt (opt.value)}
						<button
							type="button"
							onclick={() => (selectedVisibility = opt.value)}
							class="rounded-full px-2.5 py-0.5 text-[11px] font-medium transition {selectedVisibility === opt.value
								? 'bg-stone-900 text-stone-50 dark:bg-amber-600 dark:text-stone-950'
								: 'text-stone-600 hover:text-stone-900 dark:text-stone-300'}"
						>
							{opt.label}
						</button>
					{/each}
				</div>
			</div>
		</div>

		<!-- Search + Timeframe Bar -->
		<div class="flex flex-wrap items-center gap-2">
			<div class="relative min-w-52 flex-1">
				<Search class="pointer-events-none absolute top-2.5 left-3 h-3.5 w-3.5 text-stone-400" />
				<input
					type="text"
					bind:value={searchQuery}
					placeholder="Search timeline (doctor, clinic, car, vaccine…)"
					class="w-full rounded-full border border-stone-200 bg-white py-1.5 pr-8 pl-8 text-xs text-stone-900 outline-none focus:border-amber-500 dark:border-stone-800 dark:bg-[#1d1d1b] dark:text-stone-100"
				/>
				{#if searchQuery}
					<button
						type="button"
						onclick={() => (searchQuery = '')}
						aria-label="Clear search"
						class="absolute top-2 right-2.5 text-stone-400 hover:text-stone-700"
					>
						<X class="h-3.5 w-3.5" />
					</button>
				{/if}
			</div>

			<div class="flex flex-wrap items-center gap-1">
				{#each ['all', 'upcoming', ...availableYears.slice(0, 4)] as tf (tf)}
					<button
						type="button"
						onclick={() => (selectedTimeframe = tf)}
						class="rounded-full border px-2.5 py-1 text-[11px] font-medium capitalize transition {selectedTimeframe === tf
							? 'border-amber-400 bg-amber-100/90 text-amber-950 dark:border-amber-500/50 dark:bg-amber-500/20 dark:text-amber-200'
							: 'border-stone-200 bg-white text-stone-600 hover:bg-stone-100 dark:border-stone-800 dark:bg-[#1d1d1b] dark:text-stone-300'}"
					>
						{tf === 'all' ? 'All Time' : tf}
					</button>
				{/each}
			</div>
		</div>

		<!-- Core Entity Filter Chips Only (Clean & Compact) -->
		<div class="flex flex-wrap items-center gap-1.5">
			<button
				type="button"
				onclick={() => (selectedEntity = '')}
				class="rounded-full px-2.5 py-1 text-xs font-medium transition {selectedEntity === ''
					? 'bg-stone-900 text-stone-50 dark:bg-amber-600 dark:text-stone-950'
					: 'border border-stone-200 bg-white text-stone-600 hover:bg-stone-100 dark:border-stone-700 dark:bg-[#1d1d1b] dark:text-stone-300'}"
			>
				All Household
			</button>
			{#each coreEntityChips as name (name)}
				<button
					type="button"
					onclick={() => (selectedEntity = selectedEntity === name ? '' : name)}
					class="rounded-full px-2.5 py-1 text-xs font-medium transition {selectedEntity === name
						? 'bg-stone-900 text-stone-50 dark:bg-amber-600 dark:text-stone-950'
						: 'border border-stone-200 bg-white text-stone-600 hover:bg-stone-100 dark:border-stone-700 dark:bg-[#1d1d1b] dark:text-stone-300'}"
				>
					{name}
				</button>
			{/each}
			{#if selectedEntity && !coreEntityChips.includes(selectedEntity)}
				<button
					type="button"
					onclick={() => (selectedEntity = '')}
					class="inline-flex items-center gap-1 rounded-full bg-amber-600 px-2.5 py-1 text-xs font-medium text-white"
				>
					<span>{selectedEntity}</span>
					<X class="h-3 w-3" />
				</button>
			{/if}
		</div>

		{#if errorMsg}
			<div class="rounded-2xl border border-red-200 bg-red-50 px-4 py-3 text-xs text-red-800 dark:border-red-900/60 dark:bg-red-950/40 dark:text-red-300">
				{errorMsg}
			</div>
		{/if}

		<!-- Timeline Rail Content -->
		{#if loading}
			<div class="space-y-2.5">
				{#each [1, 2, 3, 4] as n (n)}
					<div class="h-16 animate-pulse rounded-xl bg-stone-200/70 dark:bg-stone-800/70"></div>
				{/each}
			</div>
		{:else if filteredEvents.length === 0}
			<div class="rounded-2xl border border-dashed border-stone-300 p-10 text-center dark:border-stone-700">
				<CalendarClock class="mx-auto h-7 w-7 text-stone-400" />
				<p class="mt-2 text-sm font-medium text-stone-700 dark:text-stone-300">No matching events</p>
				<p class="mt-1 text-xs text-stone-500 dark:text-stone-400">
					Try clearing a filter or search term.
				</p>
			</div>
		{:else}
			<div class="space-y-5">
				<!-- Upcoming Section -->
				{#if upcomingEvents.length > 0}
					<section class="space-y-2">
						<div class="flex items-center gap-2 text-xs font-semibold tracking-wider text-amber-800 uppercase dark:text-amber-400">
							<span>Upcoming ({upcomingEvents.length})</span>
						</div>
						<div class="relative space-y-2 before:absolute before:top-3 before:bottom-3 before:left-[11px] before:w-0.5 before:bg-amber-200/90 dark:before:bg-amber-500/30">
							{#each upcomingEvents as ev (ev.id)}
								{@render eventRow(ev, true)}
							{/each}
						</div>
					</section>

					{#if groupedPastEvents.length > 0}
						<div class="flex items-center gap-3 py-1">
							<div class="h-px flex-1 bg-amber-300/70 dark:bg-amber-500/30"></div>
							<span class="rounded-full bg-amber-100/90 px-2.5 py-0.5 text-[10px] font-semibold tracking-wider text-amber-900 uppercase dark:bg-amber-500/20 dark:text-amber-300">
								Today
							</span>
							<div class="h-px flex-1 bg-amber-300/70 dark:bg-amber-500/30"></div>
						</div>
					{/if}
				{/if}

				<!-- Past Months (Collapsible Vertical Rail) -->
				{#each groupedPastEvents as group (group.key)}
					{@const isCollapsed = Boolean(collapsedMonths[group.key])}
					<section class="space-y-2">
						<button
							type="button"
							onclick={() => toggleMonth(group.key)}
							class="sticky top-0 z-10 -mx-1 flex w-full items-center justify-between rounded-lg bg-[#faf8f5]/95 px-1.5 py-1 text-left backdrop-blur-xs transition hover:bg-stone-200/50 dark:bg-[#141413]/95 dark:hover:bg-stone-800/50"
						>
							<span class="inline-flex items-center gap-1.5 text-xs font-semibold tracking-wider text-stone-500 uppercase dark:text-stone-400">
								{#if isCollapsed}
									<ChevronRight class="h-3.5 w-3.5" />
								{:else}
									<ChevronDown class="h-3.5 w-3.5" />
								{/if}
								<span>{group.label}</span>
							</span>
							<span class="text-[11px] font-medium text-stone-400">
								{group.items.length} {group.items.length === 1 ? 'event' : 'events'}
							</span>
						</button>

						{#if !isCollapsed}
							<div class="relative space-y-2 before:absolute before:top-3 before:bottom-3 before:left-[11px] before:w-0.5 before:bg-stone-200/90 dark:before:bg-stone-800">
								{#each group.items as ev (ev.id)}
									{@render eventRow(ev, false)}
								{/each}
							</div>
						{/if}
					</section>
				{/each}

				{#if hasMore}
					<div class="pt-2 text-center">
						<button
							type="button"
							disabled={loadingMore}
							onclick={() => loadEvents(false)}
							class="inline-flex items-center gap-2 rounded-full border border-stone-300 bg-white px-5 py-2 text-xs font-medium text-stone-700 shadow-2xs transition hover:bg-stone-50 disabled:opacity-50 dark:border-stone-700 dark:bg-[#1d1d1b] dark:text-stone-200 dark:hover:bg-stone-800"
						>
							{#if loadingMore}
								<Loader2 class="h-3.5 w-3.5 animate-spin" />
							{/if}
							<span>{loadingMore ? 'Loading…' : 'Load earlier events'}</span>
						</button>
					</div>
				{/if}
			</div>
		{/if}
	</div>
</div>
