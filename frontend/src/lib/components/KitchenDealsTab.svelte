<script lang="ts">
	import {
		BellRing,
		Check,
		Plus,
		Search,
		ShoppingCart,
		Tag,
		Trash2
	} from 'lucide-svelte';
	import { api } from '$lib/api/client';
	import { appState } from '$lib/stores/user.svelte';

	interface DealItem {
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
	}

	interface MatchedDeal {
		id: string;
		store: string;
		item_name: string;
		sale_price: string | null;
		unit: string | null;
		valid_until: string | null;
		matched_reasons: string[];
		on_shopping_list?: boolean;
	}

	let {
		onToast,
		onError,
		onOpenGroceries
	}: {
		onToast: (msg: string, showListsLink?: boolean) => void;
		onError: (msg: string) => void;
		onOpenGroceries?: () => void;
	} = $props();

	let deals = $state<DealItem[]>([]);
	let matches = $state<MatchedDeal[]>([]);
	let stores = $state<string[]>([]);
	let loading = $state(false);
	let selectedStore = $state<string>('all');
	let searchQuery = $state('');
	let includeExpired = $state(false);
	let showOnList = $state(false);

	// Optional manual deal quick-add
	let showManualForm = $state(false);
	let manualStore = $state('');
	let manualItem = $state('');
	let manualPrice = $state('');
	let manualValidUntil = $state('');
	let addedDealIds = $state<Record<string, boolean>>({});

	const onListDealIds = $derived.by(() => {
		const ids = new Set<string>(Object.keys(addedDealIds).filter((id) => addedDealIds[id]));
		for (const m of matches) {
			if (m.on_shopping_list || m.matched_reasons.some((r) => r.startsWith('On your '))) {
				ids.add(m.id);
			}
		}
		return ids;
	});

	const actionableMatches = $derived(matches.filter((m) => !onListDealIds.has(m.id)));
	const hiddenOnListCount = $derived(deals.filter((d) => onListDealIds.has(d.id)).length);
	const visibleDeals = $derived(showOnList ? deals : deals.filter((d) => !onListDealIds.has(d.id)));

	async function loadDeals() {
		loading = true;
		try {
			const res = await api.listKitchenDeals({
				store: selectedStore === 'all' ? undefined : selectedStore,
				search: searchQuery.trim() || undefined,
				include_expired: includeExpired
			});
			deals = res.deals;
			matches = res.matches;
			if (selectedStore === 'all') {
				stores = res.stores;
			}
		} catch (err) {
			onError(err instanceof Error ? err.message : 'Failed to load store deals');
		} finally {
			loading = false;
		}
	}

	$effect(() => {
		if (!appState.configLoaded) return;
		void appState.currentUser;
		void appState.recordsVersion;
		void selectedStore;
		void includeExpired;
		const q = searchQuery.trim();
		const delay = q ? 250 : 0;
		const timer = setTimeout(() => {
			void loadDeals();
		}, delay);
		return () => clearTimeout(timer);
	});

	async function handleAddManualDeal(e: Event) {
		e.preventDefault();
		if (!manualStore.trim() || !manualItem.trim()) return;
		try {
			await api.createKitchenDeal({
				store: manualStore.trim(),
				item_name: manualItem.trim(),
				sale_price: manualPrice.trim() || undefined,
				valid_until: manualValidUntil || undefined
			});
			onToast(`Saved deal: ${manualItem.trim()}`);
			manualItem = '';
			manualPrice = '';
			await loadDeals();
		} catch (err) {
			onError(err instanceof Error ? err.message : 'Failed to save deal');
		}
	}

	async function handleDeleteDeal(deal: DealItem) {
		try {
			await api.deleteKitchenDeal(deal.id);
			deals = deals.filter((d) => d.id !== deal.id);
			matches = matches.filter((m) => m.id !== deal.id);
		} catch (err) {
			onError(err instanceof Error ? err.message : 'Failed to delete deal');
		}
	}

	async function handleClearExpired() {
		try {
			const res = await api.clearExpiredKitchenDeals();
			onToast(`Cleared ${res.removed} expired deal${res.removed === 1 ? '' : 's'}`);
			await loadDeals();
		} catch (err) {
			onError(err instanceof Error ? err.message : 'Failed to clear expired deals');
		}
	}

	async function addDealToList(deal: { id?: string; store: string; item_name: string; sale_price?: string | null; unit?: string | null }) {
		const targetList = deal.store.toLowerCase().includes('costco') ? 'Costco' : 'Groceries';
		try {
			await api.addItemsByListName(targetList, [
				{
					name: deal.item_name,
					quantity: deal.unit || null,
					notes: deal.id ? null : [deal.sale_price, deal.unit, `Deal at ${deal.store}`].filter(Boolean).join(' · '),
					links: deal.id
						? [{ target_type: 'kitchen_deal', target_id: deal.id, relation: 'on_sale_via' }]
						: []
				}
			]);
			if (deal.id) {
				addedDealIds = { ...addedDealIds, [deal.id]: true };
			}
			onToast(`Added "${deal.item_name}" to ${targetList}`, true);
		} catch (err) {
			onError(err instanceof Error ? err.message : 'Failed to add deal to list');
		}
	}

	function expiryTag(deal: DealItem): string {
		if (deal.days_left === null || deal.days_left === undefined) return '';
		if (deal.days_left < 0) return 'Expired';
		if (deal.days_left === 0) return 'Ends today';
		if (deal.days_left === 1) return 'Ends tomorrow';
		return `${deal.days_left}d left`;
	}
</script>

<div class="space-y-4">
	<!-- Smart Match Banner: Only deals matching low/out pantry items NOT already on a shopping list -->
	{#if actionableMatches.length > 0}
		<div class="rounded-2xl border border-emerald-200/90 bg-gradient-to-br from-emerald-50/80 via-white to-white p-4 shadow-2xs dark:border-emerald-500/30 dark:from-emerald-950/25 dark:via-[#1d1d1b] dark:to-[#1d1d1b]">
			<div class="mb-2.5 flex items-center gap-2 text-xs font-semibold text-emerald-900 dark:text-emerald-300">
				<BellRing class="h-4 w-4" />
				<span>Deals for Low Pantry Items ({actionableMatches.length})</span>
			</div>
			<div class="grid gap-2 sm:grid-cols-2">
				{#each actionableMatches as m (m.id)}
					<div class="flex min-w-0 items-center justify-between gap-2 rounded-xl border border-emerald-200/70 bg-white/90 px-3 py-2 dark:border-emerald-500/20 dark:bg-stone-900/60">
						<div class="min-w-0">
							<p class="truncate text-xs font-semibold text-stone-900 dark:text-stone-100">
								{m.item_name}
								{#if m.sale_price}
									<span class="ml-1 font-medium text-emerald-700 dark:text-emerald-400">{m.sale_price}</span>
								{/if}
							</p>
							<p class="truncate text-[11px] text-stone-500 dark:text-stone-400">
								{m.store} · {m.matched_reasons.join(', ')}
							</p>
						</div>
						<button
							type="button"
							onclick={() => addDealToList(m)}
							class="inline-flex shrink-0 items-center gap-1 rounded-full bg-emerald-100 px-2.5 py-1 text-[11px] font-medium text-emerald-900 transition hover:bg-emerald-200 dark:bg-emerald-500/20 dark:text-emerald-200"
						>
							<ShoppingCart class="h-3 w-3" />
							<span>Add</span>
						</button>
					</div>
				{/each}
			</div>
		</div>
	{/if}

	<!-- Optional Manual Quick-Add Deal Form -->
	{#if showManualForm}
		<form
			onsubmit={handleAddManualDeal}
			class="flex flex-wrap items-center gap-2 rounded-2xl border border-stone-200/90 bg-white p-3.5 shadow-2xs dark:border-stone-800 dark:bg-[#1d1d1b]"
		>
			<input
				type="text"
				bind:value={manualStore}
				placeholder="Store (e.g. Costco)"
				required
				class="w-36 rounded-xl border border-stone-200 bg-stone-50 px-3 py-1.5 text-xs dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
			/>
			<input
				type="text"
				bind:value={manualItem}
				placeholder="Item on sale (e.g. Kerrygold Butter)"
				required
				class="min-w-44 flex-1 rounded-xl border border-stone-200 bg-stone-50 px-3 py-1.5 text-xs dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
			/>
			<input
				type="text"
				bind:value={manualPrice}
				placeholder="Price / deal (e.g. $3.50 off)"
				class="w-36 rounded-xl border border-stone-200 bg-stone-50 px-3 py-1.5 text-xs dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
			/>
			<input
				type="date"
				bind:value={manualValidUntil}
				class="rounded-xl border border-stone-200 bg-stone-50 px-2.5 py-1.5 text-xs dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
			/>
			<button
				type="submit"
				class="inline-flex items-center gap-1 rounded-xl bg-stone-900 px-3 py-1.5 text-xs font-medium text-white dark:bg-amber-600 dark:text-stone-950"
			>
				<Plus class="h-3.5 w-3.5" />
				<span>Add</span>
			</button>
		</form>
	{/if}

	<!-- Active Deals Filter Bar -->
	<div class="flex flex-wrap items-center justify-between gap-2">
		<div class="flex flex-wrap items-center gap-1.5">
			<button
				type="button"
				onclick={() => (selectedStore = 'all')}
				class="rounded-full px-3 py-1 text-xs font-medium transition {selectedStore === 'all'
					? 'bg-stone-900 text-white dark:bg-amber-500 dark:text-stone-950'
					: 'border border-stone-200 bg-white text-stone-600 hover:bg-stone-100 dark:border-stone-800 dark:bg-stone-900 dark:text-stone-300'}"
			>
				All Stores
			</button>
			{#each stores as st (st)}
				<button
					type="button"
					onclick={() => (selectedStore = st)}
					class="rounded-full px-3 py-1 text-xs font-medium transition {selectedStore === st
						? 'bg-stone-900 text-white dark:bg-amber-500 dark:text-stone-950'
						: 'border border-stone-200 bg-white text-stone-600 hover:bg-stone-100 dark:border-stone-800 dark:bg-stone-900 dark:text-stone-300'}"
				>
					{st}
				</button>
			{/each}
			<button
				type="button"
				onclick={() => (showManualForm = !showManualForm)}
				class="rounded-full border border-dashed border-amber-400/70 px-2.5 py-1 text-[11px] font-medium text-amber-800 transition hover:bg-amber-50 dark:border-amber-500/40 dark:text-amber-300 dark:hover:bg-amber-500/10"
			>
				{showManualForm ? 'Hide manual' : '+ Manual deal'}
			</button>
		</div>

		<div class="flex items-center gap-2">
			<div class="relative">
				<Search class="pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2 text-stone-400" />
				<input
					type="text"
					bind:value={searchQuery}
					placeholder="Filter deals…"
					class="w-40 rounded-full border border-stone-200 bg-white py-1 pr-3 pl-8 text-xs outline-none focus:border-amber-500 dark:border-stone-800 dark:bg-stone-900 dark:text-stone-100"
				/>
			</div>
			{#if hiddenOnListCount > 0}
				<label class="inline-flex items-center gap-1.5 text-xs text-stone-500 dark:text-stone-400">
					<input type="checkbox" bind:checked={showOnList} class="rounded" />
					<span>Show on list ({hiddenOnListCount})</span>
				</label>
			{/if}
			<label class="inline-flex items-center gap-1.5 text-xs text-stone-500 dark:text-stone-400">
				<input type="checkbox" bind:checked={includeExpired} class="rounded" />
				<span>Show expired</span>
			</label>
			{#if includeExpired}
				<button
					type="button"
					onclick={handleClearExpired}
					class="rounded-full border border-stone-200 px-2.5 py-1 text-[11px] font-medium text-stone-600 hover:bg-stone-100 dark:border-stone-700 dark:text-stone-300"
				>
					Purge expired
				</button>
			{/if}
		</div>
	</div>

	<!-- Deals Grid -->
	{#if loading && deals.length === 0}
		<div class="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-3">
			<div class="h-24 animate-pulse rounded-2xl bg-stone-200/70 dark:bg-stone-800/70"></div>
			<div class="h-24 animate-pulse rounded-2xl bg-stone-200/70 dark:bg-stone-800/70"></div>
			<div class="h-24 animate-pulse rounded-2xl bg-stone-200/70 dark:bg-stone-800/70"></div>
		</div>
	{:else if visibleDeals.length === 0}
		<div class="rounded-2xl border border-dashed border-stone-300 bg-white/70 px-6 py-10 text-center dark:border-stone-800 dark:bg-[#1d1d1b]/60">
			<Tag class="mx-auto mb-2 h-6 w-6 text-stone-400" />
			{#if deals.length > 0 && hiddenOnListCount > 0}
				<p class="text-sm font-medium text-stone-700 dark:text-stone-200">All matching deals are already on your list</p>
				<p class="mt-1 text-xs text-stone-500 dark:text-stone-400">
					Check <strong>Show on list ({hiddenOnListCount})</strong> above to view them.
				</p>
			{:else}
				<p class="text-sm font-medium text-stone-700 dark:text-stone-200">No active store deals yet</p>
				<p class="mt-1 text-xs text-stone-500 dark:text-stone-400">
					Drop a grocery circular PDF or photos into the chat bar below to extract deals, match your lists, and plan dinners.
				</p>
			{/if}
		</div>
	{:else}
		<div class="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-3">
			{#each visibleDeals as deal (deal.id)}
				<div
					class="flex flex-col justify-between rounded-2xl border bg-white p-3.5 shadow-2xs dark:bg-[#1d1d1b] {deal.is_expired
						? 'border-stone-200/60 opacity-60 dark:border-stone-800/60'
						: 'border-stone-200/90 dark:border-stone-800'}"
				>
					<div>
						<div class="flex items-start justify-between gap-2">
							<span class="rounded-full bg-stone-100 px-2 py-0.5 text-[10px] font-semibold text-stone-700 dark:bg-stone-800 dark:text-stone-300">
								{deal.store}
							</span>
							<div class="flex items-center gap-1">
								{#if expiryTag(deal)}
									<span
										class="rounded-full px-2 py-0.5 text-[10px] font-medium {deal.is_expired
											? 'bg-stone-200 text-stone-600 dark:bg-stone-800 dark:text-stone-400'
											: (deal.days_left ?? 99) <= 2
												? 'bg-red-100 text-red-800 dark:bg-red-500/20 dark:text-red-300'
												: 'bg-amber-100 text-amber-900 dark:bg-amber-500/20 dark:text-amber-300'}"
									>
										{expiryTag(deal)}
									</span>
								{/if}
								<button
									type="button"
									onclick={() => handleDeleteDeal(deal)}
									aria-label="Delete deal"
									class="rounded p-0.5 text-stone-400 hover:text-red-600 dark:hover:text-red-400"
								>
									<Trash2 class="h-3.5 w-3.5" />
								</button>
							</div>
						</div>

						<h3 class="mt-2 text-sm font-semibold text-stone-900 dark:text-stone-100">
							{deal.item_name}
						</h3>

						<div class="mt-1 flex flex-wrap items-baseline gap-1.5">
							{#if deal.sale_price}
								<span class="text-sm font-bold text-emerald-700 dark:text-emerald-400">
									{deal.sale_price}
								</span>
							{/if}
							{#if deal.regular_price}
								<span class="text-xs text-stone-400 line-through">{deal.regular_price}</span>
							{/if}
							{#if deal.unit}
								<span class="text-xs text-stone-500 dark:text-stone-400">({deal.unit})</span>
							{/if}
						</div>

						{#if deal.notes}
							<p class="mt-1 text-[11px] text-stone-500 dark:text-stone-400">{deal.notes}</p>
						{/if}
					</div>

					<div class="mt-3 flex items-center justify-between border-t border-stone-100 pt-2 dark:border-stone-800">
						<span class="text-[10px] capitalize text-stone-400">{deal.category}</span>
						{#if !deal.is_expired}
							{#if onListDealIds.has(deal.id)}
								<button
									type="button"
									onclick={() => onOpenGroceries?.()}
									class="inline-flex items-center gap-1 rounded-full border border-emerald-300/80 bg-emerald-50 px-2.5 py-1 text-[11px] font-medium text-emerald-800 transition hover:bg-emerald-100 dark:border-emerald-500/30 dark:bg-emerald-500/15 dark:text-emerald-300"
								>
									<Check class="h-3 w-3" />
									<span>On list</span>
								</button>
							{:else}
								<button
									type="button"
									onclick={() => addDealToList(deal)}
									class="inline-flex items-center gap-1 rounded-full bg-amber-100/90 px-2.5 py-1 text-[11px] font-medium text-amber-950 transition hover:bg-amber-200 dark:bg-amber-500/20 dark:text-amber-200"
								>
									<ShoppingCart class="h-3 w-3" />
									<span>Add to List</span>
								</button>
							{/if}
						{/if}
					</div>
				</div>
			{/each}
		</div>
	{/if}
</div>
