<script lang="ts">
	import {
		AlertTriangle,
		BookOpen,
		Check,
		Clock,
		ExternalLink,
		Link2,
		Loader2,
		Package,
		Pencil,
		Plus,
		RefreshCw,
		Search,
		ShoppingCart,
		Sparkles,
		Tag,
		Trash2,
		Upload,
		UtensilsCrossed,
		X
	} from 'lucide-svelte';
	import { page } from '$app/state';
	import { api } from '$lib/api/client';
	import BottomSheet from '$lib/components/BottomSheet.svelte';
	import KitchenDealsTab from '$lib/components/KitchenDealsTab.svelte';
	import ListsPanel from '$lib/components/ListsPanel.svelte';
	import type {
		PantryItem,
		PantryLocation,
		PantryStatus,
		RecipeSummary
	} from '$lib/api/types';
	import { appState } from '$lib/stores/user.svelte';
	import { renderMarkdown, safeHttpUrl } from '$lib/utils/markdown';

	let activeTab = $state<'pantry' | 'recipes' | 'deals'>('deals');
	let groceriesSheetOpen = $state(false);
	let deepLinkRecipeId = $state<string | null>(null);
	let toast = $state<string | null>(null);
	let toastShowListsLink = $state(false);
	let errorMsg = $state<string | null>(null);

	function flashToast(msg: string, showListsLink = false) {
		toast = msg;
		toastShowListsLink = showListsLink;
		setTimeout(() => {
			if (toast === msg) {
				toast = null;
				toastShowListsLink = false;
			}
		}, 3500);
	}

	// =========================================================================
	// 1. Pantry, Fridge & Backstock
	// =========================================================================
	let pantryItems = $state<PantryItem[]>([]);
	let pantryLoading = $state(false);
	let pantryLocation = $state<string>('all');
	let pantrySearch = $state('');
	let newPantryName = $state('');
	let newPantryLoc = $state<PantryLocation>('pantry');
	let newPantryStatus = $state<PantryStatus>('in_stock');
	let newPantryQty = $state('');
	let newPantryStore = $state('');
	let newPantryExpires = $state('');
	let showPantryExtra = $state(false);

	// Pantry inline edit state
	let editingPantryId = $state<string | null>(null);
	let editPantryName = $state('');
	let editPantryLoc = $state<PantryLocation>('pantry');
	let editPantryStatus = $state<PantryStatus>('in_stock');
	let editPantryQty = $state('');
	let editPantryStore = $state('');
	let editPantryExpires = $state('');
	let savingPantryEdit = $state(false);

	function startEditPantry(item: PantryItem) {
		editingPantryId = item.id;
		editPantryName = item.name;
		editPantryLoc = item.location;
		editPantryStatus = item.status;
		editPantryQty = item.quantity_note || '';
		editPantryStore = item.source_store || '';
		editPantryExpires = item.expires_at ? item.expires_at.slice(0, 10) : '';
	}

	async function saveEditPantry(e: Event) {
		e.preventDefault();
		if (!editingPantryId || !editPantryName.trim() || savingPantryEdit) return;
		savingPantryEdit = true;
		errorMsg = null;
		try {
			const updated = await api.updatePantryItem(editingPantryId, {
				name: editPantryName.trim(),
				location: editPantryLoc,
				status: editPantryStatus,
				quantity_note: editPantryQty.trim() || null,
				source_store: editPantryStore.trim() || null,
				expires_at: editPantryExpires || null,
				clear_expires_at: !editPantryExpires
			});
			pantryItems = pantryItems.map((p) => (p.id === updated.id ? updated : p));
			editingPantryId = null;
			flashToast(`Updated "${updated.name}"`);
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to update pantry item';
		} finally {
			savingPantryEdit = false;
		}
	}

	async function loadPantry() {
		pantryLoading = true;
		try {
			pantryItems = await api.listPantry({
				location: pantryLocation === 'all' ? undefined : pantryLocation,
				search: pantrySearch.trim() || undefined
			});
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to load pantry';
		} finally {
			pantryLoading = false;
		}
	}

	async function handleAddPantry(e: Event) {
		e.preventDefault();
		if (!newPantryName.trim()) return;
		try {
			await api.upsertPantryItem({
				name: newPantryName.trim(),
				location: newPantryLoc,
				status: newPantryStatus,
				quantity_note: newPantryQty.trim() || undefined,
				source_store: newPantryStore.trim() || undefined,
				expires_at: newPantryExpires || undefined
			});
			flashToast(`Saved "${newPantryName.trim()}" to ${newPantryLoc}`);
			newPantryName = '';
			newPantryQty = '';
			newPantryStore = '';
			newPantryExpires = '';
			await loadPantry();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to save pantry item';
		}
	}

	async function setPantryStatus(item: PantryItem, status: PantryStatus) {
		try {
			const updated = await api.updatePantryItem(item.id, {
				status,
				clear_expires_at: status === 'out'
			});
			pantryItems = pantryItems.map((p) => (p.id === item.id ? updated : p));
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to update status';
		}
	}

	async function addPantryToGroceries(item: PantryItem) {
		try {
			await api.addItemsByListName('Groceries', [{ name: item.name }]);
			flashToast(`Added "${item.name}" to Groceries`, true);
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to add to Groceries';
		}
	}

	async function removePantryItem(item: PantryItem) {
		const prev = pantryItems;
		pantryItems = pantryItems.filter((p) => p.id !== item.id);
		try {
			await api.deletePantryItem(item.id);
		} catch (err) {
			pantryItems = prev;
			errorMsg = err instanceof Error ? err.message : 'Failed to remove item';
		}
	}

	// =========================================================================
	// 2. Isolated Recipe Vault (`domain = 'kitchen'`)
	// =========================================================================
	let recipes = $state<RecipeSummary[]>([]);
	let recipesLoading = $state(false);
	let recipeSearch = $state('');
	let addRecipeMode = $state<'none' | 'url' | 'note' | 'file'>('none');
	let recipeUrl = $state('');
	let recipeUrlNotes = $state('');
	let recipeTitle = $state('');
	let recipeText = $state('');
	let recipeFile = $state<File | null>(null);
	let importingRecipe = $state(false);
	let activeRecipe = $state<RecipeSummary | null>(null);
	let recipeTweakInput = $state('');
	let adaptingRecipe = $state(false);
	let adaptMessage = $state<string | null>(null);

	async function handleAdaptActiveRecipe(e: Event) {
		e.preventDefault();
		if (!activeRecipe || !recipeTweakInput.trim() || adaptingRecipe) return;
		adaptingRecipe = true;
		adaptMessage = null;
		errorMsg = null;
		try {
			const updated = await api.adaptRecipe(activeRecipe.id, {
				note: recipeTweakInput.trim(),
				apply_to_recipe: true
			});
			activeRecipe = updated;
			recipes = recipes.map((r) => (r.id === updated.id ? updated : r));
			recipeTweakInput = '';
			adaptMessage = updated.adaptation?.mutated
				? `Updated recipe & logged original: ${updated.adaptation.summary || 'Applied family tweak'}`
				: 'Added family note';
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to adapt recipe';
		} finally {
			adaptingRecipe = false;
		}
	}

	async function loadRecipes() {
		recipesLoading = true;
		try {
			recipes = await api.listRecipes({ search: recipeSearch.trim() || undefined });
			if (deepLinkRecipeId) {
				const found = recipes.find((r) => r.id === deepLinkRecipeId);
				if (found) {
					activeRecipe = found;
					deepLinkRecipeId = null;
				}
			}
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to load recipes';
		} finally {
			recipesLoading = false;
		}
	}

	async function handleImportUrl(e: Event) {
		e.preventDefault();
		if (!recipeUrl.trim() || importingRecipe) return;
		importingRecipe = true;
		errorMsg = null;
		try {
			const res = await api.importRecipeUrl({
				url: recipeUrl.trim(),
				notes: recipeUrlNotes.trim() || undefined
			});
			const isAsync = res.status === 'queued' || res.status === 'processing';
			flashToast(
				isAsync
					? `Queued "${res.title || 'Recipe'}" — importing in background`
					: res.deduplicated
						? `"${res.title || 'Recipe'}" is already in your Recipe Vault`
						: `Imported "${res.title || 'Recipe'}"`
			);
			recipeUrl = '';
			recipeUrlNotes = '';
			addRecipeMode = 'none';
			appState.notifyRecordsChanged();
			await loadRecipes();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to import recipe URL';
		} finally {
			importingRecipe = false;
		}
	}

	async function handleSaveRecipeNote(e: Event) {
		e.preventDefault();
		if (!recipeText.trim() || importingRecipe) return;
		importingRecipe = true;
		errorMsg = null;
		try {
			const res = await api.createRecipeNote({
				title: recipeTitle.trim() || undefined,
				text: recipeText.trim()
			});
			const isAsync = res.status === 'queued' || res.status === 'processing';
			flashToast(
				isAsync
					? `Queued "${res.title || 'Recipe'}" — structuring in background`
					: `Saved "${res.title || 'Recipe'}"`
			);
			recipeTitle = '';
			recipeText = '';
			addRecipeMode = 'none';
			appState.notifyRecordsChanged();
			await loadRecipes();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to save recipe';
		} finally {
			importingRecipe = false;
		}
	}

	async function retryRecipe(recipe: RecipeSummary) {
		try {
			await api.retryDocument(recipe.id);
			flashToast(`Retrying "${recipe.title || 'Recipe'}"…`);
			appState.notifyRecordsChanged();
			await loadRecipes();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to retry recipe import';
		}
	}

	async function deleteRecipe(recipe: RecipeSummary) {
		if (recipe.status !== 'failed' && !confirm(`Delete recipe "${recipe.title || 'Untitled Recipe'}"?`)) {
			return;
		}
		try {
			await api.deleteDocument(recipe.id);
			recipes = recipes.filter((r) => r.id !== recipe.id);
			if (activeRecipe?.id === recipe.id) {
				activeRecipe = null;
				adaptMessage = null;
				recipeTweakInput = '';
			}
			flashToast(`Deleted "${recipe.title || 'Recipe'}"`);
			appState.notifyRecordsChanged();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to remove recipe';
		}
	}

	async function handleUploadRecipeFile(e: Event) {
		e.preventDefault();
		if (!recipeFile || importingRecipe) return;
		importingRecipe = true;
		errorMsg = null;
		try {
			await api.ingestFile({
				file: recipeFile,
				title: recipeTitle.trim() || undefined,
				category: 'recipe',
				domain: 'kitchen',
				visibility: 'household'
			});
			flashToast(`Queued "${recipeFile.name}" for Kitchen OCR`);
			recipeFile = null;
			recipeTitle = '';
			addRecipeMode = 'none';
			appState.notifyRecordsChanged();
			await loadRecipes();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to upload recipe file';
		} finally {
			importingRecipe = false;
		}
	}

	async function sendRecipeToGroceries(recipe: RecipeSummary) {
		try {
			const res = await api.recipeToList(recipe.id, 'Groceries');
			flashToast(`Added ${res.added_count} ingredients to ${res.list.name}`, true);
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to add ingredients to Groceries';
		}
	}

	$effect(() => {
		const params = page.url.searchParams;
		const tab = params.get('tab');
		const recId = params.get('recipe');
		if (tab === 'deals') {
			activeTab = 'deals';
		} else if (tab === 'recipes' || recId) {
			activeTab = 'recipes';
		}
		if (recId) {
			const existing = recipes.find((r) => r.id === recId);
			if (existing) {
				activeRecipe = existing;
				deepLinkRecipeId = null;
			} else {
				deepLinkRecipeId = recId;
			}
		}
	});

	$effect(() => {
		void appState.currentUser;
		void pantryLocation;
		const q = pantrySearch.trim();
		const delay = q ? 250 : 0;
		const timer = setTimeout(() => {
			void loadPantry();
		}, delay);
		return () => clearTimeout(timer);
	});

	$effect(() => {
		void appState.currentUser;
		const q = recipeSearch.trim();
		const delay = q ? 250 : 0;
		const timer = setTimeout(() => {
			void loadRecipes();
		}, delay);
		return () => clearTimeout(timer);
	});

	let hasPendingRecipes = $derived(
		recipes.some((r) => r.status === 'queued' || r.status === 'processing')
	);

	$effect(() => {
		if (!hasPendingRecipes) return;
		const timer = setInterval(() => {
			if (typeof document !== 'undefined' && document.hidden) return;
			void loadRecipes();
		}, 3000);
		return () => clearInterval(timer);
	});
</script>

<div class="flex-1 overflow-y-auto px-4 py-6 md:px-8">
	<div class="mx-auto max-w-5xl space-y-5">
		<!-- Header + Subtabs -->
		<div class="flex flex-wrap items-center justify-between gap-3">
			<div>
				<h1 class="flex items-center gap-2 text-2xl font-semibold tracking-tight text-stone-900 dark:text-stone-100">
					<UtensilsCrossed class="h-6 w-6 text-amber-600 dark:text-amber-400" />
					<span>Kitchen</span>
				</h1>
				<p class="mt-0.5 text-sm text-stone-500 dark:text-stone-400">
					Deals, meal planning, recipes &amp; pantry inventory.
				</p>
			</div>

			<div class="flex flex-wrap items-center gap-2">
				<button
					type="button"
					onclick={() => (groceriesSheetOpen = true)}
					class="inline-flex items-center gap-1.5 rounded-full border border-amber-300/90 bg-amber-50 px-3 py-1.5 text-xs font-semibold text-amber-950 shadow-2xs transition hover:bg-amber-100 dark:border-amber-500/40 dark:bg-amber-500/15 dark:text-amber-200 dark:hover:bg-amber-500/25"
				>
					<ShoppingCart class="h-3.5 w-3.5" />
					<span>Groceries</span>
				</button>

				<div class="inline-flex rounded-full border border-stone-200 bg-stone-100/90 p-0.5 text-xs font-medium dark:border-stone-800 dark:bg-stone-900">
					<button
						type="button"
						onclick={() => (activeTab = 'deals')}
						class="inline-flex items-center gap-1.5 rounded-full px-3 py-1.5 transition {activeTab === 'deals'
							? 'bg-white text-stone-950 shadow-2xs dark:bg-stone-800 dark:text-stone-100'
							: 'text-stone-600 hover:text-stone-900 dark:text-stone-400'}"
					>
						<Tag class="h-3.5 w-3.5" />
						<span>Deals &amp; Plan</span>
					</button>
					<button
						type="button"
						onclick={() => (activeTab = 'recipes')}
						class="inline-flex items-center gap-1.5 rounded-full px-3 py-1.5 transition {activeTab === 'recipes'
							? 'bg-white text-stone-950 shadow-2xs dark:bg-stone-800 dark:text-stone-100'
							: 'text-stone-600 hover:text-stone-900 dark:text-stone-400'}"
					>
						<BookOpen class="h-3.5 w-3.5" />
						<span>Recipes ({recipes.length})</span>
					</button>
					<button
						type="button"
						onclick={() => (activeTab = 'pantry')}
						class="inline-flex items-center gap-1.5 rounded-full px-3 py-1.5 transition {activeTab === 'pantry'
							? 'bg-white text-stone-950 shadow-2xs dark:bg-stone-800 dark:text-stone-100'
							: 'text-stone-600 hover:text-stone-900 dark:text-stone-400'}"
					>
						<Package class="h-3.5 w-3.5" />
						<span>Pantry</span>
					</button>
				</div>
			</div>
		</div>

		{#if toast}
			<div class="inline-flex items-center gap-2 rounded-full bg-emerald-100 px-3 py-1.5 text-xs font-medium text-emerald-900 dark:bg-emerald-500/20 dark:text-emerald-300">
				<Check class="h-3.5 w-3.5" />
				<span>{toast}</span>
				{#if toastShowListsLink}
					<button
						type="button"
						onclick={() => (groceriesSheetOpen = true)}
						class="font-semibold underline"
					>
						Open Groceries
					</button>
				{/if}
			</div>
		{/if}

		{#if errorMsg}
			<div class="flex items-center justify-between rounded-xl border border-red-200 bg-red-50 px-3.5 py-2.5 text-xs text-red-800 dark:border-red-900/50 dark:bg-red-950/40 dark:text-red-300">
				<span>{errorMsg}</span>
				<button type="button" onclick={() => (errorMsg = null)}><X class="h-3.5 w-3.5" /></button>
			</div>
		{/if}

		<!-- ===================== TAB 1: PANTRY, FRIDGE & BACKSTOCK ===================== -->
		{#if activeTab === 'pantry'}
			<div class="space-y-4">
				<!-- Quick-Add Pantry / Backstock Form -->
				<form
					onsubmit={handleAddPantry}
					class="rounded-2xl border border-stone-200/90 bg-white p-3.5 shadow-2xs dark:border-stone-800 dark:bg-[#1d1d1b]"
				>
					<div class="flex flex-wrap items-center gap-2">
						<input
							type="text"
							bind:value={newPantryName}
							placeholder="Track stock item (e.g. Bread flour, Raspberries, Rana lasagna…)"
							class="min-w-48 flex-1 rounded-xl border border-stone-200 bg-stone-50/70 px-3 py-2 text-sm outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
						/>
						<select
							bind:value={newPantryLoc}
							class="rounded-xl border border-stone-200 bg-stone-50 px-2.5 py-2 text-xs capitalize text-stone-800 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
						>
							<option value="pantry">Pantry</option>
							<option value="fridge">Fridge</option>
							<option value="freezer">Freezer</option>
							<option value="backstock">Backstock</option>
							<option value="garage">Garage</option>
						</select>
						<input
							type="date"
							bind:value={newPantryExpires}
							title="Optional expiration date"
							class="rounded-xl border border-stone-200 bg-stone-50 px-2.5 py-2 text-xs text-stone-700 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
						/>
						<button
							type="button"
							onclick={() => (showPantryExtra = !showPantryExtra)}
							class="rounded-xl border border-stone-200 px-2.5 py-2 text-xs font-medium text-stone-600 dark:border-stone-700 dark:text-stone-300"
						>
							{showPantryExtra ? 'Less' : 'More'}
						</button>
						<button
							type="submit"
							disabled={!newPantryName.trim()}
							class="inline-flex items-center gap-1 rounded-xl bg-stone-900 px-3.5 py-2 text-xs font-medium text-white disabled:opacity-40 dark:bg-amber-600 dark:text-stone-950"
						>
							<Plus class="h-4 w-4" />
							<span>Save</span>
						</button>
					</div>
					{#if showPantryExtra}
						<div class="mt-2.5 grid gap-2 border-t border-stone-200/70 pt-2.5 sm:grid-cols-3 dark:border-stone-800">
							<select
								bind:value={newPantryStatus}
								class="rounded-lg border border-stone-200 bg-stone-50 px-2.5 py-1.5 text-xs dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
							>
								<option value="in_stock">In Stock</option>
								<option value="low">Getting Low</option>
								<option value="out">Out / Finished</option>
							</select>
							<input
								type="text"
								bind:value={newPantryQty}
								placeholder="Quantity (e.g. 2 bags, 1 tray)"
								class="rounded-lg border border-stone-200 bg-stone-50 px-2.5 py-1.5 text-xs dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
							/>
							<input
								type="text"
								bind:value={newPantryStore}
								placeholder="Store (e.g. Costco, Trader Joe's)"
								class="rounded-lg border border-stone-200 bg-stone-50 px-2.5 py-1.5 text-xs dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
							/>
						</div>
					{/if}
				</form>

				<!-- Filter + Instant Aisle Search -->
				<div class="flex flex-wrap items-center justify-between gap-2">
					<div class="flex flex-wrap gap-1.5">
						{#each ['all', 'fridge', 'pantry', 'freezer', 'backstock', 'garage'] as loc (loc)}
							<button
								type="button"
								onclick={() => (pantryLocation = loc)}
								class="rounded-full border px-3 py-1 text-xs font-medium capitalize transition {pantryLocation === loc
									? 'border-amber-400 bg-amber-100/90 text-amber-950 dark:border-amber-500/50 dark:bg-amber-500/20 dark:text-amber-200'
									: 'border-stone-200 bg-white text-stone-600 dark:border-stone-800 dark:bg-[#1d1d1b] dark:text-stone-300'}"
							>
								{loc}
							</button>
						{/each}
					</div>
					<div class="relative w-full sm:w-64">
						<Search class="pointer-events-none absolute top-2.5 left-3 h-3.5 w-3.5 text-stone-400" />
						<input
							type="text"
							bind:value={pantrySearch}
							placeholder="Do we have…"
							class="w-full rounded-full border border-stone-200 bg-white py-1.5 pr-3 pl-8 text-xs outline-none focus:border-amber-500 dark:border-stone-800 dark:bg-[#1d1d1b] dark:text-stone-100"
						/>
					</div>
				</div>

				<!-- Pantry Items Grid -->
				{#if pantryLoading && pantryItems.length === 0}
					<div class="h-32 animate-pulse rounded-2xl bg-stone-200/70 dark:bg-stone-800/70"></div>
				{:else if pantryItems.length === 0}
					<div class="rounded-2xl border border-dashed border-stone-300 bg-white/60 p-8 text-center dark:border-stone-800 dark:bg-[#1a1a18]">
						<Package class="mx-auto h-7 w-7 text-stone-400" />
						<p class="mt-2 text-sm font-medium text-stone-700 dark:text-stone-300">No pantry or fridge items tracked yet.</p>
						<p class="mt-1 text-xs text-stone-500">
							Add items above or tell Chat: "We bought Rana lasagna from Costco and it expires Dec 20".
						</p>
					</div>
				{:else}
					<div class="grid gap-2.5 sm:grid-cols-2">
						{#each pantryItems as item (item.id)}
							<div class="rounded-2xl border border-stone-200/80 bg-white p-3.5 shadow-2xs dark:border-stone-800 dark:bg-[#1d1d1b]">
								{#if editingPantryId === item.id}
									<form onsubmit={saveEditPantry} class="space-y-2">
										<div class="grid gap-1.5 sm:grid-cols-2">
											<input
												type="text"
												required
												bind:value={editPantryName}
												placeholder="Item name"
												class="rounded-lg border border-stone-200 bg-stone-50 px-2.5 py-1.5 text-xs outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
											/>
											<select
												bind:value={editPantryLoc}
												class="rounded-lg border border-stone-200 bg-stone-50 px-2 py-1.5 text-xs capitalize dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
											>
												<option value="pantry">Pantry</option>
												<option value="fridge">Fridge</option>
												<option value="freezer">Freezer</option>
												<option value="backstock">Backstock</option>
												<option value="garage">Garage</option>
												<option value="other">Other</option>
											</select>
										</div>
										<div class="grid gap-1.5 sm:grid-cols-3">
											<select
												bind:value={editPantryStatus}
												class="rounded-lg border border-stone-200 bg-stone-50 px-2 py-1 text-xs dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
											>
												<option value="in_stock">In Stock</option>
												<option value="low">Low</option>
												<option value="out">Out</option>
											</select>
											<input
												type="text"
												bind:value={editPantryQty}
												placeholder="Qty"
												class="rounded-lg border border-stone-200 bg-stone-50 px-2 py-1 text-xs dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
											/>
											<input
												type="text"
												bind:value={editPantryStore}
												placeholder="Store"
												class="rounded-lg border border-stone-200 bg-stone-50 px-2 py-1 text-xs dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
											/>
										</div>
										<div class="flex flex-wrap items-center justify-between gap-2">
											<label class="inline-flex items-center gap-1.5 text-[11px] text-stone-500 dark:text-stone-400">
												<span>Expires:</span>
												<input
													type="date"
													bind:value={editPantryExpires}
													class="rounded-lg border border-stone-200 bg-stone-50 px-2 py-1 text-xs text-stone-700 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
												/>
											</label>
											<div class="flex items-center gap-1.5">
												<button
													type="button"
													onclick={() => (editingPantryId = null)}
													class="rounded-lg px-2.5 py-1 text-xs text-stone-500 hover:bg-stone-100 dark:hover:bg-stone-800"
												>
													Cancel
												</button>
												<button
													type="submit"
													disabled={savingPantryEdit || !editPantryName.trim()}
													class="rounded-lg bg-stone-900 px-3 py-1 text-xs font-medium text-white disabled:opacity-50 dark:bg-amber-600 dark:text-stone-950"
												>
													{savingPantryEdit ? 'Saving…' : 'Save'}
												</button>
											</div>
										</div>
									</form>
								{:else}
								<div class="flex items-start justify-between gap-2">
									<div class="min-w-0">
										<p class="truncate text-sm font-semibold text-stone-900 dark:text-stone-100">
											{item.name}
										</p>
										<p class="text-xs text-stone-500 dark:text-stone-400">
											<span class="capitalize">{item.location}</span>
											{#if item.quantity_note}
												• {item.quantity_note}
											{/if}
											{#if item.source_store}
												• {item.source_store}
											{/if}
										</p>
									</div>
									<div class="flex shrink-0 items-center gap-1">
										<span
											class="rounded-full px-2 py-0.5 text-[10px] font-semibold {item.status === 'in_stock'
												? 'bg-emerald-100 text-emerald-800 dark:bg-emerald-500/20 dark:text-emerald-300'
												: item.status === 'low'
													? 'bg-amber-100 text-amber-900 dark:bg-amber-500/20 dark:text-amber-300'
													: 'bg-stone-200 text-stone-600 dark:bg-stone-800 dark:text-stone-400'}"
										>
											{item.status === 'in_stock' ? 'In Stock' : item.status === 'low' ? 'Low' : 'Out'}
										</span>
										<button
											type="button"
											onclick={() => startEditPantry(item)}
											aria-label="Edit item"
											class="rounded p-1 text-stone-400 hover:text-amber-700 dark:hover:text-amber-400"
										>
											<Pencil class="h-3.5 w-3.5" />
										</button>
										<button
											type="button"
											onclick={() => removePantryItem(item)}
											aria-label="Delete item"
											class="rounded p-1 text-stone-400 hover:text-red-600"
										>
											<Trash2 class="h-3.5 w-3.5" />
										</button>
									</div>
								</div>

								{#if item.expires_at && item.status !== 'out'}
									<div class="mt-2">
										<span
											class="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium {(item.days_until_expiry ?? 99) <= 3
												? 'bg-red-100 text-red-800 dark:bg-red-500/20 dark:text-red-300'
												: 'bg-amber-100/80 text-amber-900 dark:bg-amber-500/20 dark:text-amber-300'}"
										>
											<Clock class="h-3 w-3" />
											{#if (item.days_until_expiry ?? 0) < 0}
												Expired {Math.abs(item.days_until_expiry ?? 0)}d ago ({item.expires_at})
											{:else if item.days_until_expiry === 0}
												Expires today ({item.expires_at})
											{:else}
												Expires in {item.days_until_expiry}d ({item.expires_at})
											{/if}
										</span>
									</div>
								{/if}

								<div class="mt-2.5 flex flex-wrap gap-1.5 border-t border-stone-100 pt-2 dark:border-stone-800/70">
									{#if item.status !== 'in_stock'}
										<button
											type="button"
											onclick={() => setPantryStatus(item, 'in_stock')}
											class="rounded-full border border-emerald-200 bg-emerald-50/70 px-2.5 py-0.5 text-[11px] font-medium text-emerald-900 hover:bg-emerald-100 dark:border-emerald-500/30 dark:bg-emerald-500/15 dark:text-emerald-200"
										>
											Restocked
										</button>
									{/if}
									{#if item.status !== 'low'}
										<button
											type="button"
											onclick={() => setPantryStatus(item, 'low')}
											class="rounded-full border border-amber-200 bg-amber-50/70 px-2.5 py-0.5 text-[11px] font-medium text-amber-900 hover:bg-amber-100 dark:border-amber-500/30 dark:bg-amber-500/15 dark:text-amber-200"
										>
											Getting Low
										</button>
									{/if}
									{#if item.status !== 'out'}
										<button
											type="button"
											onclick={() => setPantryStatus(item, 'out')}
											class="rounded-full border border-stone-200 px-2.5 py-0.5 text-[11px] font-medium text-stone-600 hover:bg-stone-100 dark:border-stone-700 dark:text-stone-300 dark:hover:bg-stone-800"
										>
											Finished
										</button>
									{/if}
									<button
										type="button"
										onclick={() => addPantryToGroceries(item)}
										class="inline-flex items-center gap-1 rounded-full border border-stone-200 px-2.5 py-0.5 text-[11px] font-medium text-stone-700 hover:bg-stone-100 dark:border-stone-700 dark:text-stone-200 dark:hover:bg-stone-800"
									>
										<ShoppingCart class="h-3 w-3" />
										<span>+ Groceries</span>
									</button>
								</div>
								{/if}
							</div>
						{/each}
					</div>
				{/if}
			</div>

		<!-- ===================== TAB 2: RECIPES VAULT ===================== -->
		{:else if activeTab === 'recipes'}
			<div class="space-y-4">
				<!-- Toolbar: Search + Add Recipe Modes -->
				<div class="flex flex-wrap items-center justify-between gap-2">
					<div class="relative w-full sm:w-72">
						<Search class="pointer-events-none absolute top-2.5 left-3 h-3.5 w-3.5 text-stone-400" />
						<input
							type="text"
							bind:value={recipeSearch}
							placeholder="Search recipes by dish or ingredient…"
							class="w-full rounded-full border border-stone-200 bg-white py-1.5 pr-3 pl-8 text-xs outline-none focus:border-amber-500 dark:border-stone-800 dark:bg-[#1d1d1b] dark:text-stone-100"
						/>
					</div>

					<div class="flex flex-wrap items-center gap-2">
						<span class="hidden text-xs text-stone-500 sm:inline dark:text-stone-400">
							Paste a recipe link or drop a cookbook photo in the chat bar below
						</span>
						<button
							type="button"
							onclick={() => (addRecipeMode = addRecipeMode === 'url' ? 'none' : 'url')}
							class="inline-flex items-center gap-1.5 rounded-full border border-stone-200 bg-white px-3 py-1.5 text-xs font-medium text-stone-700 hover:bg-stone-50 dark:border-stone-700 dark:bg-[#1d1d1b] dark:text-stone-200"
						>
							<Link2 class="h-3.5 w-3.5" />
							<span>Import URL</span>
						</button>
					</div>
				</div>

				<!-- Add Recipe Panel -->
				{#if addRecipeMode === 'url'}
					<form
						onsubmit={handleImportUrl}
						class="space-y-2.5 rounded-2xl border border-amber-200/90 bg-white p-4 shadow-2xs dark:border-amber-500/30 dark:bg-[#1d1d1b]"
					>
						<p class="text-xs font-semibold text-stone-800 dark:text-stone-200">
							Import Recipe from URL (automatically strips blog life-story fluff)
						</p>
						<input
							type="url"
							required
							bind:value={recipeUrl}
							placeholder="https://www.seriouseats.com/…"
							class="w-full rounded-xl border border-stone-200 bg-stone-50 px-3 py-2 text-sm outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
						/>
						<input
							type="text"
							bind:value={recipeUrlNotes}
							placeholder="Optional family tweak or note (e.g. 'We use 150g whole wheat and 350g all-purpose flour' — updates ingredients & logs original)"
							class="w-full rounded-xl border border-stone-200 bg-stone-50 px-3 py-2 text-xs outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
						/>
						<div class="flex justify-end gap-2">
							<button type="button" onclick={() => (addRecipeMode = 'none')} class="rounded-xl px-3 py-1.5 text-xs text-stone-500">
								Cancel
							</button>
							<button
								type="submit"
								disabled={importingRecipe}
								class="rounded-xl bg-stone-900 px-4 py-1.5 text-xs font-medium text-white disabled:opacity-50 dark:bg-amber-600 dark:text-stone-950"
							>
								{importingRecipe ? 'Importing…' : 'Import Recipe'}
							</button>
						</div>
					</form>
				{:else if addRecipeMode === 'note'}
					<form
						onsubmit={handleSaveRecipeNote}
						class="space-y-2.5 rounded-2xl border border-stone-200 bg-white p-4 shadow-2xs dark:border-stone-800 dark:bg-[#1d1d1b]"
					>
						<input
							type="text"
							bind:value={recipeTitle}
							placeholder="Recipe title (optional — auto-detected)"
							class="w-full rounded-xl border border-stone-200 bg-stone-50 px-3 py-2 text-sm outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
						/>
						<textarea
							rows="5"
							required
							bind:value={recipeText}
							placeholder="Paste ingredients and steps…"
							class="w-full rounded-xl border border-stone-200 bg-stone-50 px-3 py-2 text-xs outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
						></textarea>
						<div class="flex justify-end gap-2">
							<button type="button" onclick={() => (addRecipeMode = 'none')} class="rounded-xl px-3 py-1.5 text-xs text-stone-500">
								Cancel
							</button>
							<button
								type="submit"
								disabled={importingRecipe}
								class="rounded-xl bg-stone-900 px-4 py-1.5 text-xs font-medium text-white disabled:opacity-50 dark:bg-amber-600 dark:text-stone-950"
							>
								{importingRecipe ? 'Saving…' : 'Save Recipe'}
							</button>
						</div>
					</form>
				{:else if addRecipeMode === 'file'}
					<form
						onsubmit={handleUploadRecipeFile}
						class="space-y-2.5 rounded-2xl border border-stone-200 bg-white p-4 shadow-2xs dark:border-stone-800 dark:bg-[#1d1d1b]"
					>
						<p class="text-xs text-stone-600 dark:text-stone-400">
							Upload a cookbook photo, handwritten recipe card, or PDF — processed via Vision OCR directly into the isolated Kitchen vault.
						</p>
						<input
							type="text"
							bind:value={recipeTitle}
							placeholder="Optional recipe title"
							class="w-full rounded-xl border border-stone-200 bg-stone-50 px-3 py-2 text-xs dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
						/>
						<input
							type="file"
							accept="image/*,application/pdf"
							onchange={(e) => {
								const input = e.currentTarget as HTMLInputElement;
								recipeFile = input.files?.[0] ?? null;
							}}
							class="block w-full text-xs text-stone-600 dark:text-stone-300"
						/>
						<div class="flex justify-end gap-2">
							<button type="button" onclick={() => (addRecipeMode = 'none')} class="rounded-xl px-3 py-1.5 text-xs text-stone-500">
								Cancel
							</button>
							<button
								type="submit"
								disabled={importingRecipe || !recipeFile}
								class="rounded-xl bg-stone-900 px-4 py-1.5 text-xs font-medium text-white disabled:opacity-50 dark:bg-amber-600 dark:text-stone-950"
							>
								{importingRecipe ? 'Uploading…' : 'Upload to Kitchen'}
							</button>
						</div>
					</form>
				{/if}

				<!-- Recipes Grid -->
				{#if recipesLoading && recipes.length === 0}
					<div class="h-32 animate-pulse rounded-2xl bg-stone-200/70 dark:bg-stone-800/70"></div>
				{:else if recipes.length === 0}
					<div class="rounded-2xl border border-dashed border-stone-300 bg-white/60 p-8 text-center dark:border-stone-800 dark:bg-[#1a1a18]">
						<BookOpen class="mx-auto h-7 w-7 text-stone-400" />
						<p class="mt-2 text-sm font-medium text-stone-700 dark:text-stone-300">Your Recipe Vault is empty.</p>
						<p class="mt-1 text-xs text-stone-500">
							Import a URL, paste text, or upload a cookbook photo above. Recipes stay completely separate from your main Library.
						</p>
					</div>
				{:else}
					<div class="grid gap-3 sm:grid-cols-2">
						{#each recipes as recipe (recipe.id)}
							{@const rmeta = (recipe.metadata?.recipe ?? {}) as Record<string, string | undefined>}
							{@const isPending = recipe.status === 'queued' || recipe.status === 'processing'}
							{@const isFailed = recipe.status === 'failed'}
							<div
								class="flex flex-col justify-between rounded-2xl border p-4 shadow-2xs {isPending
									? 'border-amber-300/80 bg-amber-50/40 dark:border-amber-500/30 dark:bg-amber-950/15'
									: isFailed
										? 'border-red-200/90 bg-red-50/40 dark:border-red-900/50 dark:bg-red-950/15'
										: 'border-stone-200/80 bg-white dark:border-stone-800 dark:bg-[#1d1d1b]'}"
							>
								<div>
									<div class="flex items-start justify-between gap-2">
										<button
											type="button"
											disabled={isPending || isFailed}
											onclick={() => (activeRecipe = recipe)}
											class="text-left text-base font-semibold text-stone-900 hover:text-amber-700 disabled:cursor-default disabled:hover:text-stone-900 dark:text-stone-100 dark:hover:text-amber-400"
										>
											{recipe.title || 'Untitled Recipe'}
										</button>
										{#if isPending}
											<span class="inline-flex shrink-0 items-center gap-1 rounded-full bg-amber-100 px-2 py-0.5 text-[10px] font-medium text-amber-900 dark:bg-amber-500/20 dark:text-amber-300">
												<Loader2 class="h-3 w-3 animate-spin" />
												<span>{recipe.status === 'queued' ? 'Queued' : 'Importing'}</span>
											</span>
										{:else if isFailed}
											<span class="inline-flex shrink-0 items-center gap-1 rounded-full bg-red-100 px-2 py-0.5 text-[10px] font-medium text-red-800 dark:bg-red-500/20 dark:text-red-300">
												<AlertTriangle class="h-3 w-3" />
												<span>Failed</span>
											</span>
										{:else}
											<button
												type="button"
												onclick={() => deleteRecipe(recipe)}
												title="Delete recipe"
												aria-label="Delete recipe"
												class="shrink-0 rounded-lg p-1 text-stone-400 transition hover:bg-red-50 hover:text-red-600 dark:hover:bg-red-950/50 dark:hover:text-red-400"
											>
												<Trash2 class="h-3.5 w-3.5" />
											</button>
										{/if}
									</div>

									{#if isPending}
										<p class="mt-2 text-xs text-amber-900/80 dark:text-amber-200/80">
											{recipe.progress_detail?.message || 'Processing in background…'}
										</p>
										<div class="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-amber-200/70 dark:bg-amber-900/40">
											<div
												class="h-full rounded-full bg-amber-500 transition-all duration-500"
												style="width: {Math.max(10, Number(recipe.progress_detail?.percent ?? 15))}%"
											></div>
										</div>
									{:else if isFailed}
										<p class="mt-1.5 text-xs text-red-700 dark:text-red-300">
											{recipe.error_message || 'Recipe import failed. You can retry or delete it.'}
										</p>
									{:else}
										{#if rmeta.prep_time || rmeta.cook_time || rmeta.servings}
											<p class="mt-1 text-xs text-stone-500 dark:text-stone-400">
												{[
													rmeta.prep_time ? `Prep ${rmeta.prep_time}` : '',
													rmeta.cook_time ? `Cook ${rmeta.cook_time}` : '',
													rmeta.servings ? `Serves ${rmeta.servings}` : ''
												]
													.filter(Boolean)
													.join(' · ')}
											</p>
										{/if}
										{#if recipe.summary}
											<p class="mt-1.5 line-clamp-2 text-xs text-stone-600 dark:text-stone-400">
												{recipe.summary}
											</p>
										{/if}
										{#if recipe.tags.length > 0}
											<div class="mt-2 flex flex-wrap gap-1">
												{#each recipe.tags.slice(0, 5) as tag (tag)}
													<span class="rounded-full bg-stone-100 px-2 py-0.5 text-[10px] text-stone-600 dark:bg-stone-800 dark:text-stone-300">
														#{tag}
													</span>
												{/each}
											</div>
										{/if}
									{/if}
								</div>

								<div class="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-stone-100 pt-2.5 dark:border-stone-800">
									{#if isPending}
										<span class="text-[11px] text-stone-500 dark:text-stone-400">
											Updating automatically…
										</span>
									{:else if isFailed}
										<div class="flex items-center gap-2">
											<button
												type="button"
												onclick={() => retryRecipe(recipe)}
												class="inline-flex items-center gap-1 rounded-full bg-stone-900 px-2.5 py-1 text-[11px] font-medium text-white dark:bg-amber-600 dark:text-stone-950"
											>
												<RefreshCw class="h-3 w-3" />
												<span>Retry</span>
											</button>
											<button
												type="button"
												onclick={() => deleteRecipe(recipe)}
												class="inline-flex items-center gap-1 rounded-full border border-stone-200 px-2.5 py-1 text-[11px] font-medium text-stone-600 hover:text-red-600 dark:border-stone-700 dark:text-stone-300"
											>
												<Trash2 class="h-3 w-3" />
												<span>Remove</span>
											</button>
										</div>
									{:else}
										<button
											type="button"
											onclick={() => (activeRecipe = recipe)}
											class="text-xs font-medium text-amber-700 hover:underline dark:text-amber-400"
										>
											Open recipe ({recipe.ingredients.length} ingredients)
										</button>
										{#if recipe.ingredients.length > 0}
											<button
												type="button"
												onclick={() => sendRecipeToGroceries(recipe)}
												class="inline-flex items-center gap-1 rounded-full bg-amber-100/90 px-2.5 py-1 text-[11px] font-medium text-amber-950 transition hover:bg-amber-200/80 dark:bg-amber-500/20 dark:text-amber-200"
											>
												<ShoppingCart class="h-3 w-3" />
												<span>Add to Groceries</span>
											</button>
										{/if}
									{/if}
								</div>
							</div>
						{/each}
					</div>
				{/if}
			</div>
		{:else if activeTab === 'deals'}
			<KitchenDealsTab
				onToast={(msg, showLink) => flashToast(msg, showLink ?? false)}
				onError={(msg) => (errorMsg = msg)}
				onOpenGroceries={() => (groceriesSheetOpen = true)}
			/>
		{/if}
	</div>
</div>

<!-- Recipe Detail Modal / Slide-Over -->
{#if activeRecipe}
	<div class="fixed inset-0 z-50 flex justify-end bg-stone-950/40 backdrop-blur-[1px]">
		<button
			type="button"
			aria-label="Close recipe viewer"
			onclick={() => (activeRecipe = null)}
			class="flex-1"
		></button>
		<div class="flex h-full w-full max-w-xl flex-col bg-[#faf8f5] shadow-2xl dark:bg-[#181816]">
			<div class="flex items-center justify-between border-b border-stone-200 px-5 py-3.5 dark:border-stone-800">
				<h2 class="truncate text-base font-semibold text-stone-900 dark:text-stone-100">
					{activeRecipe.title || 'Recipe'}
				</h2>
				<div class="flex items-center gap-2">
					{#if activeRecipe.ingredients.length > 0}
						<button
							type="button"
							onclick={() => activeRecipe && sendRecipeToGroceries(activeRecipe)}
							class="inline-flex items-center gap-1 rounded-full bg-amber-600 px-3 py-1 text-xs font-medium text-white hover:bg-amber-700"
						>
							<ShoppingCart class="h-3.5 w-3.5" />
							<span>+ Groceries</span>
						</button>
					{/if}
					{#if safeHttpUrl(activeRecipe.external_url)}
						<a
							href={safeHttpUrl(activeRecipe.external_url)!}
							target="_blank"
							rel="noopener noreferrer"
							class="rounded-lg p-1.5 text-stone-500 hover:bg-stone-200 dark:hover:bg-stone-800"
							title="Open original page"
						>
							<ExternalLink class="h-4 w-4" />
						</a>
					{/if}
					<button
						type="button"
						onclick={() => activeRecipe && deleteRecipe(activeRecipe)}
						title="Delete recipe"
						aria-label="Delete recipe"
						class="rounded-lg p-1.5 text-stone-400 transition hover:bg-red-50 hover:text-red-600 dark:hover:bg-red-950/50 dark:hover:text-red-400"
					>
						<Trash2 class="h-4 w-4" />
					</button>
					<button
						type="button"
						onclick={() => {
							activeRecipe = null;
							adaptMessage = null;
							recipeTweakInput = '';
						}}
						class="rounded-lg p-1.5 text-stone-500 hover:bg-stone-200 dark:hover:bg-stone-800"
					>
						<X class="h-4 w-4" />
					</button>
				</div>
			</div>
			<div class="prose-brain flex-1 overflow-y-auto px-5 py-4 text-sm text-stone-800 dark:text-stone-200">
				<!-- eslint-disable-next-line svelte/no-at-html-tags -->
				{@html renderMarkdown(activeRecipe.raw_text || activeRecipe.summary || '')}
			</div>
			<form
				onsubmit={handleAdaptActiveRecipe}
				class="space-y-2 border-t border-stone-200 bg-white/90 px-4 py-3 dark:border-stone-800 dark:bg-[#1d1d1b]"
			>
				{#if adaptMessage}
					<div class="flex items-center gap-1.5 text-xs font-medium text-emerald-700 dark:text-emerald-400">
						<Check class="h-3.5 w-3.5 shrink-0" />
						<span>{adaptMessage}</span>
					</div>
				{/if}
				<div class="flex items-center gap-2">
					<input
						type="text"
						bind:value={recipeTweakInput}
						placeholder="Tweak recipe or add note (e.g. 'Use 150g whole wheat + 350g AP flour')…"
						class="flex-1 rounded-xl border border-stone-200 bg-stone-50 px-3 py-1.5 text-xs outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
					/>
					<button
						type="submit"
						disabled={adaptingRecipe || !recipeTweakInput.trim()}
						class="inline-flex shrink-0 items-center gap-1 rounded-xl bg-stone-900 px-3 py-1.5 text-xs font-medium text-white transition hover:bg-stone-800 disabled:opacity-45 dark:bg-amber-600 dark:text-stone-950"
					>
						<Sparkles class="h-3.5 w-3.5" />
						<span>{adaptingRecipe ? 'Updating…' : 'Apply Tweak'}</span>
					</button>
				</div>
				<p class="text-[10px] text-stone-500 dark:text-stone-400">
					Ingredient or quantity tweaks automatically update the recipe &amp; shopping list while keeping original quantities in Family Adaptations.
				</p>
			</form>
		</div>
	</div>
{/if}

<BottomSheet
	open={groceriesSheetOpen}
	title="Groceries & Lists"
	subtitle="Check off items or review deal links without leaving Kitchen"
	onClose={() => (groceriesSheetOpen = false)}
>
	<ListsPanel initialListSlug="groceries" />
</BottomSheet>
