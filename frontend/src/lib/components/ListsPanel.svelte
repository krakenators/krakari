<script lang="ts">
	import { BookOpen, Check, Pencil, Plus, ShoppingCart, Tag, Trash2, UtensilsCrossed, X } from 'lucide-svelte';
	import { api } from '$lib/api/client';
	import type { HouseholdList, ListItem, ResolvedObjectLink, VisibilityScope } from '$lib/api/types';
	import ObjectPreviewSheet from '$lib/components/ObjectPreviewSheet.svelte';
	import { appState } from '$lib/stores/user.svelte';

	let {
		initialListSlug = ''
	}: {
		initialListSlug?: string;
	} = $props();

	let previewLink = $state<ResolvedObjectLink | null>(null);

	const SECTION_OPTIONS = [
		'Auto & Tires',
		'Hardware & Home',
		'Pharmacy & Personal Care',
		'Pet Supplies',
		'Electronics & Office',
		'Produce',
		'Dairy & Eggs',
		'Meat & Seafood',
		'Pantry & Baking',
		'Bakery',
		'Frozen',
		'Beverages',
		'Household',
		'Other'
	];

	let lists = $state<HouseholdList[]>([]);
	let selectedListId = $state<string | null>(null);
	let listItems = $state<ListItem[]>([]);
	let loading = $state(true);
	let quickItemInput = $state('');
	let newListName = $state('');
	let newListType = $state<'shopping' | 'packing' | 'general'>('shopping');
	let newListVisibility = $state<VisibilityScope>('household');
	let showNewListForm = $state(false);
	let editingList = $state(false);
	let editListName = $state('');
	let editListType = $state<'shopping' | 'packing' | 'general'>('shopping');
	let editListVisibility = $state<VisibilityScope>('household');
	let toast = $state<string | null>(null);
	let errorMsg = $state<string | null>(null);

	// Inline item editor state
	let editingItemId = $state<string | null>(null);
	let editName = $state('');
	let editQuantity = $state('');
	let editNotes = $state('');
	let editSection = $state('Other');
	let savingEdit = $state(false);

	function matchedEntityName(item: ListItem): string | null {
		const hay = `${item.name} ${item.notes || ''}`.toLowerCase();
		if (!hay.trim()) return null;
		for (const ent of appState.entities) {
			if (!['vehicle', 'asset', 'pet', 'person', 'provider'].includes(ent.entity_type)) continue;
			const names = [ent.canonical_name, ...(ent.aliases || [])].filter(
				(n) => n && n.trim().length >= 3
			);
			for (const candidate of names) {
				const low = candidate.trim().toLowerCase();
				if (hay.includes(low)) return ent.canonical_name;
			}
		}
		return null;
	}

	function startEditItem(item: ListItem) {
		editingItemId = item.id;
		editName = item.name;
		editQuantity = item.quantity || '';
		editNotes = item.notes || '';
		editSection = item.section || 'Other';
	}

	async function saveEditItem(e: Event) {
		e.preventDefault();
		if (!editingItemId || !editName.trim() || savingEdit) return;
		savingEdit = true;
		errorMsg = null;
		try {
			const updated = await api.updateListItem(editingItemId, {
				name: editName.trim(),
				quantity: editQuantity.trim() || null,
				notes: editNotes.trim() || null,
				section: editSection
			});
			listItems = listItems.map((it) => (it.id === updated.id ? updated : it));
			editingItemId = null;
			flashToast('Updated item');
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to update item';
		} finally {
			savingEdit = false;
		}
	}

	let circleOptions = $derived(
		appState.availableCircles.filter(
			(c) => c === 'household' || c === 'private' || appState.currentUserCircles.includes(c)
		)
	);

	function flashToast(msg: string) {
		toast = msg;
		setTimeout(() => {
			if (toast === msg) toast = null;
		}, 2800);
	}

	async function loadLists() {
		loading = true;
		errorMsg = null;
		try {
			lists = await api.listLists();
			if (!selectedListId && lists.length > 0) {
				const preferred = initialListSlug
					? lists.find((l) => l.slug.toLowerCase() === initialListSlug.toLowerCase())
					: null;
				selectedListId = preferred?.id ?? lists[0].id;
			} else if (selectedListId && !lists.some((l) => l.id === selectedListId)) {
				selectedListId = lists[0]?.id ?? null;
			}
			if (selectedListId) {
				listItems = await api.getListItems(selectedListId, true);
			} else {
				listItems = [];
			}
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to load lists';
		} finally {
			loading = false;
		}
	}

	$effect(() => {
		void appState.currentUser;
		loadLists();
	});

	async function selectList(id: string) {
		selectedListId = id;
		editingList = false;
		editingItemId = null;
		try {
			listItems = await api.getListItems(id, true);
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to load list items';
		}
	}

	async function handleAddItems(e: Event) {
		e.preventDefault();
		if (!selectedListId || !quickItemInput.trim()) return;
		const parts = quickItemInput
			.split(/[\n,]+/)
			.map((s) => s.trim())
			.filter(Boolean);
		if (parts.length === 0) return;
		quickItemInput = '';
		try {
			await api.addListItems(
				selectedListId,
				parts.map((name) => ({ name }))
			);
			await loadLists();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to add items';
		}
	}

	async function toggleItem(item: ListItem) {
		const nextChecked = !item.checked;
		listItems = listItems.map((it) => (it.id === item.id ? { ...it, checked: nextChecked } : it));
		try {
			await api.updateListItem(item.id, { checked: nextChecked });
			lists = await api.listLists();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to update item';
			await loadLists();
		}
	}

	async function removeItem(item: ListItem) {
		const prev = listItems;
		listItems = listItems.filter((it) => it.id !== item.id);
		try {
			await api.deleteListItem(item.id);
			lists = await api.listLists();
		} catch (err) {
			listItems = prev;
			errorMsg = err instanceof Error ? err.message : 'Failed to remove item';
		}
	}

	async function handleClearChecked() {
		if (!selectedListId) return;
		try {
			const res = await api.clearCheckedItems(selectedListId);
			flashToast(`Cleared ${res.deleted} checked item${res.deleted === 1 ? '' : 's'}`);
			await loadLists();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to clear checked items';
		}
	}

	async function handleCreateList(e: Event) {
		e.preventDefault();
		if (!newListName.trim()) return;
		try {
			const created = await api.createList({
				name: newListName.trim(),
				list_type: newListType,
				visibility: newListVisibility
			});
			newListName = '';
			newListType = 'shopping';
			newListVisibility = 'household';
			showNewListForm = false;
			selectedListId = created.id;
			flashToast(`Created "${created.name}"`);
			await loadLists();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to create list';
		}
	}

	function startEditCurrentList() {
		const current = lists.find((l) => l.id === selectedListId);
		if (!current || ['groceries', 'costco', 'home-depot'].includes(current.slug)) return;
		editListName = current.name;
		editListType = current.list_type;
		editListVisibility = current.visibility || 'household';
		editingList = true;
		showNewListForm = false;
	}

	async function handleSaveEditList(e: Event) {
		e.preventDefault();
		if (!selectedListId || !editListName.trim()) return;
		errorMsg = null;
		try {
			const updated = await api.updateList(selectedListId, {
				name: editListName.trim(),
				list_type: editListType,
				visibility: editListVisibility
			});
			editingList = false;
			flashToast(`Updated "${updated.name}"`);
			await loadLists();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to update list';
		}
	}

	async function handleDeleteCurrentList() {
		const current = lists.find((l) => l.id === selectedListId);
		if (!current || ['groceries', 'costco', 'home-depot'].includes(current.slug)) return;
		if (!confirm(`Delete list "${current.name}" and all its items?`)) return;
		try {
			await api.deleteList(current.id);
			selectedListId = null;
			flashToast(`Deleted "${current.name}"`);
			await loadLists();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to delete list';
		}
	}

	let activeList = $derived(lists.find((l) => l.id === selectedListId) ?? null);
	let groupedUnchecked = $derived.by(() => {
		const map = new Map<string, ListItem[]>();
		for (const item of listItems) {
			if (item.checked) continue;
			const sec = activeList?.list_type === 'shopping' ? item.section || 'Other' : 'Items';
			const arr = map.get(sec) || [];
			arr.push(item);
			map.set(sec, arr);
		}
		return Array.from(map.entries()).sort((a, b) => {
			if (a[0] === 'Other') return 1;
			if (b[0] === 'Other') return -1;
			return a[0].localeCompare(b[0]);
		});
	});
	let checkedItems = $derived(listItems.filter((i) => i.checked));
</script>

<div class="space-y-4">
	{#if toast}
		<div class="inline-flex items-center gap-1.5 rounded-full bg-emerald-100 px-3 py-1 text-xs font-medium text-emerald-900 dark:bg-emerald-500/20 dark:text-emerald-300">
			<Check class="h-3.5 w-3.5" />
			<span>{toast}</span>
		</div>
	{/if}

	{#if errorMsg}
		<div class="rounded-xl border border-red-200 bg-red-50 px-3.5 py-2.5 text-xs text-red-800 dark:border-red-900/50 dark:bg-red-950/40 dark:text-red-300">
			{errorMsg}
		</div>
	{/if}

	<!-- List Selector Pills -->
	<div class="flex flex-wrap items-center gap-2">
		{#each lists as lst (lst.id)}
			<button
				type="button"
				onclick={() => selectList(lst.id)}
				class="inline-flex items-center gap-1.5 rounded-full border px-3.5 py-1.5 text-xs font-medium transition {selectedListId === lst.id
					? 'border-amber-400 bg-amber-100/90 text-amber-950 dark:border-amber-500/50 dark:bg-amber-500/20 dark:text-amber-200'
					: 'border-stone-200 bg-white text-stone-600 hover:bg-stone-100 dark:border-stone-800 dark:bg-[#1d1d1b] dark:text-stone-300'}"
			>
				<span>{lst.name}</span>
				{#if lst.visibility && lst.visibility !== 'household'}
					<span class="rounded bg-stone-900/10 px-1 py-0.2 text-[9px] capitalize dark:bg-white/10">
						{lst.visibility}
					</span>
				{/if}
				{#if lst.unchecked_count > 0}
					<span class="rounded-full bg-stone-900/10 px-1.5 py-0.2 text-[10px] font-bold dark:bg-white/10">
						{lst.unchecked_count}
					</span>
				{/if}
			</button>
		{/each}
		<button
			type="button"
			onclick={() => (showNewListForm = !showNewListForm)}
			class="inline-flex items-center gap-1 rounded-full border border-dashed border-stone-300 px-3 py-1.5 text-xs font-medium text-stone-500 hover:border-amber-400 hover:text-stone-800 dark:border-stone-700 dark:text-stone-400"
		>
			<Plus class="h-3.5 w-3.5" />
			<span>New List</span>
		</button>
	</div>

	{#if showNewListForm}
		<form
			onsubmit={handleCreateList}
			class="flex flex-wrap items-center gap-2 rounded-2xl border border-stone-200/80 bg-white p-3 shadow-2xs dark:border-stone-800 dark:bg-[#1d1d1b]"
		>
			<input
				type="text"
				bind:value={newListName}
				placeholder="List name (e.g. Target, Banff Packing, Gift Ideas…)"
				class="min-w-48 flex-1 rounded-xl border border-stone-200 bg-stone-50 px-3 py-1.5 text-xs outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
			/>
			<select
				bind:value={newListType}
				class="rounded-xl border border-stone-200 bg-stone-50 px-2.5 py-1.5 text-xs capitalize dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
			>
				<option value="shopping">Shopping</option>
				<option value="packing">Packing</option>
				<option value="general">General</option>
			</select>
			<select
				bind:value={newListVisibility}
				class="rounded-xl border border-stone-200 bg-stone-50 px-2.5 py-1.5 text-xs capitalize dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
			>
				{#each circleOptions as c (c)}
					<option value={c}>{c}</option>
				{/each}
			</select>
			<button
				type="submit"
				disabled={!newListName.trim()}
				class="rounded-xl bg-stone-900 px-3.5 py-1.5 text-xs font-medium text-white disabled:opacity-40 dark:bg-amber-600 dark:text-stone-950"
			>
				Create
			</button>
		</form>
	{/if}

	{#if editingList && activeList}
		<form
			onsubmit={handleSaveEditList}
			class="flex flex-wrap items-center gap-2 rounded-2xl border border-amber-300/80 bg-amber-50/40 p-3 shadow-2xs dark:border-amber-500/30 dark:bg-amber-950/15"
		>
			<input
				type="text"
				required
				bind:value={editListName}
				placeholder="List name"
				class="min-w-44 flex-1 rounded-xl border border-stone-200 bg-white px-3 py-1.5 text-xs outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
			/>
			<select
				bind:value={editListType}
				class="rounded-xl border border-stone-200 bg-white px-2.5 py-1.5 text-xs capitalize dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
			>
				<option value="shopping">Shopping</option>
				<option value="packing">Packing</option>
				<option value="general">General</option>
			</select>
			<select
				bind:value={editListVisibility}
				class="rounded-xl border border-stone-200 bg-white px-2.5 py-1.5 text-xs capitalize dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
			>
				{#each circleOptions as c (c)}
					<option value={c}>{c}</option>
				{/each}
			</select>
			<button
				type="button"
				onclick={() => (editingList = false)}
				class="rounded-xl px-2.5 py-1.5 text-xs text-stone-500 hover:bg-stone-200/70 dark:hover:bg-stone-800"
			>
				Cancel
			</button>
			<button
				type="submit"
				disabled={!editListName.trim()}
				class="rounded-xl bg-stone-900 px-3.5 py-1.5 text-xs font-medium text-white disabled:opacity-40 dark:bg-amber-600 dark:text-stone-950"
			>
				Save
			</button>
		</form>
	{/if}

	<!-- Fast Comma-Separated Quick-Add -->
	<form
		onsubmit={handleAddItems}
		class="flex items-center gap-2 rounded-2xl border border-stone-200/90 bg-white p-2.5 shadow-2xs dark:border-stone-800 dark:bg-[#1d1d1b]"
	>
		<input
			type="text"
			bind:value={quickItemInput}
			placeholder="Add to {activeList?.name || 'list'} — comma-separated works too…"
			class="flex-1 bg-transparent px-2 py-1 text-sm text-stone-900 outline-none dark:text-stone-100"
		/>
		{#if activeList && !['groceries', 'costco', 'home-depot'].includes(activeList.slug)}
			<button
				type="button"
				onclick={startEditCurrentList}
				title="Rename or edit this custom list"
				class="rounded-lg p-1.5 text-stone-400 hover:bg-amber-50 hover:text-amber-700 dark:hover:bg-amber-950/40 dark:hover:text-amber-400"
			>
				<Pencil class="h-4 w-4" />
			</button>
			<button
				type="button"
				onclick={handleDeleteCurrentList}
				title="Delete this custom list"
				class="rounded-lg p-1.5 text-stone-400 hover:bg-red-50 hover:text-red-600 dark:hover:bg-red-950/40"
			>
				<Trash2 class="h-4 w-4" />
			</button>
		{/if}
		<button
			type="submit"
			disabled={!quickItemInput.trim()}
			class="inline-flex items-center gap-1 rounded-xl bg-stone-900 px-3.5 py-2 text-xs font-medium text-white transition hover:bg-stone-800 disabled:opacity-40 dark:bg-amber-600 dark:text-stone-950"
		>
			<Plus class="h-4 w-4" />
			<span>Add</span>
		</button>
	</form>

	<!-- Items Grid -->
	{#if loading && listItems.length === 0}
		<div class="h-32 animate-pulse rounded-2xl bg-stone-200/70 dark:bg-stone-800/70"></div>
	{:else if listItems.length === 0}
		<div class="rounded-2xl border border-dashed border-stone-300 bg-white/60 p-8 text-center dark:border-stone-800 dark:bg-[#1a1a18]">
			<ShoppingCart class="mx-auto h-7 w-7 text-stone-400" />
			<p class="mt-2 text-sm font-medium text-stone-700 dark:text-stone-300">
				{activeList?.name || 'This list'} is empty.
			</p>
			<p class="mt-1 text-xs text-stone-500">
				Add items above or tell Chat: "Add oat milk and berries to Groceries" or "Add painter's tape to Home Depot".
			</p>
		</div>
	{:else}
		<div class="grid gap-3 md:grid-cols-2">
			{#each groupedUnchecked as [section, items] (section)}
				<div class="rounded-2xl border border-stone-200/80 bg-white p-3.5 shadow-2xs dark:border-stone-800 dark:bg-[#1d1d1b]">
					<h3 class="mb-2 text-[11px] font-semibold tracking-wider text-stone-500 uppercase dark:text-stone-400">
						{section}
					</h3>
					<div class="space-y-1">
						{#each items as item (item.id)}
							{@const linkedEntity = matchedEntityName(item)}
							{#if editingItemId === item.id}
								<form
									onsubmit={saveEditItem}
									class="space-y-2 rounded-xl border border-amber-300/80 bg-amber-50/40 p-2.5 dark:border-amber-500/30 dark:bg-amber-950/15"
								>
									<div class="grid gap-1.5 sm:grid-cols-2">
										<input
											type="text"
											bind:value={editName}
											placeholder="Item name"
											class="rounded-lg border border-stone-200 bg-white px-2.5 py-1 text-xs outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
										/>
										<input
											type="text"
											bind:value={editQuantity}
											placeholder="Qty (optional)"
											class="rounded-lg border border-stone-200 bg-white px-2.5 py-1 text-xs outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
										/>
									</div>
									<div class="grid gap-1.5 sm:grid-cols-2">
										<input
											type="text"
											bind:value={editNotes}
											placeholder="Context / note (e.g. For 2019 Honda Civic)"
											class="rounded-lg border border-stone-200 bg-white px-2.5 py-1 text-xs outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
										/>
										<select
											bind:value={editSection}
											class="rounded-lg border border-stone-200 bg-white px-2 py-1 text-xs text-stone-800 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
										>
											{#each SECTION_OPTIONS as sec (sec)}
												<option value={sec}>{sec}</option>
											{/each}
										</select>
									</div>
									<div class="flex justify-end gap-1.5">
										<button
											type="button"
											onclick={() => (editingItemId = null)}
											class="inline-flex items-center gap-1 rounded-lg px-2 py-1 text-[11px] text-stone-500 hover:bg-stone-200/70 dark:hover:bg-stone-800"
										>
											<X class="h-3 w-3" />
											<span>Cancel</span>
										</button>
										<button
											type="submit"
											disabled={savingEdit || !editName.trim()}
											class="inline-flex items-center gap-1 rounded-lg bg-stone-900 px-2.5 py-1 text-[11px] font-medium text-white disabled:opacity-50 dark:bg-amber-600 dark:text-stone-950"
										>
											<Check class="h-3 w-3" />
											<span>Save</span>
										</button>
									</div>
								</form>
							{:else}
								<div class="group flex items-start justify-between gap-2 rounded-xl px-2 py-1.5 hover:bg-stone-100/70 dark:hover:bg-stone-800/60">
									<div class="flex min-w-0 flex-1 items-start gap-2.5">
										<button
											type="button"
											onclick={() => toggleItem(item)}
											aria-label={`Mark ${item.name} done`}
											class="mt-0.5 flex h-4.5 w-4.5 shrink-0 items-center justify-center rounded-md border border-stone-300 transition hover:border-amber-500 dark:border-stone-600"
										></button>
										<div class="min-w-0 flex-1">
											<button
												type="button"
												onclick={() => toggleItem(item)}
												class="flex flex-wrap items-center gap-1.5 text-left"
											>
												<span class="text-sm text-stone-800 dark:text-stone-100">
													{item.name}
													{#if item.quantity}
														<span class="ml-1 text-xs text-stone-500">({item.quantity})</span>
													{/if}
												</span>
												{#if linkedEntity && !item.name.toLowerCase().includes(linkedEntity.toLowerCase())}
													<span class="inline-flex items-center gap-0.5 rounded-full bg-amber-100/80 px-2 py-0.2 text-[10px] font-medium text-amber-900 dark:bg-amber-500/20 dark:text-amber-300">
														<Tag class="h-2.5 w-2.5" />
														<span>{linkedEntity}</span>
													</span>
												{/if}
											</button>
											{#if (item.links?.length ?? 0) > 0}
												<div class="mt-1 flex flex-wrap gap-1">
													{#each item.links || [] as lnk (lnk.id)}
														<button
															type="button"
															onclick={() => (previewLink = lnk)}
															class="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-medium transition {lnk.target_type === 'kitchen_deal'
																? 'bg-emerald-100/90 text-emerald-900 hover:bg-emerald-200/80 dark:bg-emerald-500/20 dark:text-emerald-300'
																: lnk.target_type === 'recipe'
																	? 'bg-amber-100/90 text-amber-900 hover:bg-amber-200/80 dark:bg-amber-500/20 dark:text-amber-300'
																	: 'bg-stone-200/80 text-stone-700 hover:bg-stone-300/80 dark:bg-stone-800 dark:text-stone-300'}"
														>
															{#if lnk.target_type === 'kitchen_deal'}
																<Tag class="h-2.5 w-2.5" />
															{:else if lnk.target_type === 'recipe'}
																<UtensilsCrossed class="h-2.5 w-2.5" />
															{:else}
																<BookOpen class="h-2.5 w-2.5" />
															{/if}
															<span class="max-w-36 truncate">{lnk.label}</span>
															{#if lnk.sublabel && lnk.target_type === 'kitchen_deal'}
																<span class="opacity-75">· {lnk.sublabel}</span>
															{/if}
														</button>
													{/each}
												</div>
											{/if}
											{#if item.notes}
												<p class="mt-0.5 text-[11px] text-stone-500 dark:text-stone-400">
													{item.notes}
												</p>
											{/if}
										</div>
									</div>
									<div class="flex shrink-0 items-center gap-0.5">
										<button
											type="button"
											onclick={() => startEditItem(item)}
											aria-label="Edit item"
											class="rounded p-1 text-stone-400 opacity-50 transition hover:text-amber-700 group-hover:opacity-100 dark:hover:text-amber-400"
										>
											<Pencil class="h-3.5 w-3.5" />
										</button>
										<button
											type="button"
											onclick={() => removeItem(item)}
											aria-label="Remove item"
											class="rounded p-1 text-stone-400 opacity-50 transition hover:text-red-600 group-hover:opacity-100"
										>
											<Trash2 class="h-3.5 w-3.5" />
										</button>
									</div>
								</div>
							{/if}
						{/each}
					</div>
				</div>
			{/each}
		</div>

		{#if checkedItems.length > 0}
			<div class="rounded-2xl border border-stone-200/70 bg-stone-100/60 p-3.5 dark:border-stone-800/80 dark:bg-stone-900/40">
				<div class="mb-2 flex items-center justify-between">
					<span class="text-xs font-semibold text-stone-500 dark:text-stone-400">
						Checked ({checkedItems.length})
					</span>
					<button
						type="button"
						onclick={handleClearChecked}
						class="rounded-full bg-white px-2.5 py-1 text-[11px] font-medium text-stone-700 shadow-2xs hover:bg-stone-200 dark:bg-stone-800 dark:text-stone-200"
					>
						Clear checked
					</button>
				</div>
				<div class="flex flex-wrap gap-1.5">
					{#each checkedItems as item (item.id)}
						<button
							type="button"
							onclick={() => toggleItem(item)}
							class="inline-flex items-center gap-1.5 rounded-full border border-stone-200 bg-white/80 px-2.5 py-1 text-xs text-stone-500 line-through dark:border-stone-700 dark:bg-stone-800/70 dark:text-stone-400"
						>
							<Check class="h-3 w-3 text-emerald-600" />
							<span>{item.name}</span>
						</button>
					{/each}
				</div>
			</div>
		{/if}
	{/if}
</div>

<ObjectPreviewSheet link={previewLink} onClose={() => (previewLink = null)} />
