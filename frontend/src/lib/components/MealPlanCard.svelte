<script lang="ts">
	import { goto } from '$app/navigation';
	import {
		BookOpen,
		Check,
		ChefHat,
		ExternalLink,
		Globe,
		Loader2,
		Plus,
		ShoppingCart,
		Tag
	} from 'lucide-svelte';
	import { api } from '$lib/api/client';
	import type { InlineObjectLinkInput, MealPlanData, PlannedMeal } from '$lib/api/types';
	import { toastStore } from '$lib/stores/toast.svelte';
	import { safeHttpUrl } from '$lib/utils/markdown';

	let {
		plan,
		onOpenGroceries
	}: {
		plan: MealPlanData;
		onOpenGroceries?: () => void;
	} = $props();

	let addingMealIdx = $state<number | null>(null);
	let addedMealIdxs = $state<Record<number, boolean>>({});
	let savingRecipeIdx = $state<number | null>(null);

	let uniqueWebSources = $derived.by(() => {
		const grouped = new Map<string, { url: string; label: string; count: number }>();
		for (const src of plan.web_sources || []) {
			const sUrl = safeHttpUrl(src.url);
			if (!sUrl) continue;
			const label = sourceChipLabel(src);
			const key = label.toLowerCase();
			const existing = grouped.get(key);
			if (existing) {
				existing.count += 1;
			} else {
				grouped.set(key, { url: sUrl, label, count: 1 });
			}
		}
		return Array.from(grouped.values()).slice(0, 6);
	});
	let savedRecipeIds = $state<Record<number, string>>({});

	function domainLabel(url: string, fallback?: string | null): string {
		if (fallback && fallback.trim()) return fallback.trim();
		try {
			return new URL(url).hostname.replace(/^www\./, '');
		} catch {
			return 'Web Recipe';
		}
	}

	function sourceChipLabel(src: {
		title?: string | null;
		domain?: string | null;
		url?: string | null;
	}): string {
		const rawTitle = (src.title || '').trim();
		let host = (src.domain || '').trim().replace(/^www\./, '');
		let slug = '';
		if (src.url) {
			try {
				const u = new URL(src.url);
				if (!host) host = u.hostname.replace(/^www\./, '');
				const segs = u.pathname.split('/').filter(Boolean);
				const last = segs[segs.length - 1] || '';
				if (last && !/^(index|recipe|recipes)$/i.test(last)) {
					slug = decodeURIComponent(last)
						.replace(/\.[a-z0-9]+$/i, '')
						.replace(/[-_]+/g, ' ')
						.trim();
				}
			} catch {
				// fallback to title/domain
			}
		}
		const isBareHost =
			!rawTitle || rawTitle.toLowerCase().replace(/^www\./, '') === host.toLowerCase();
		if (!isBareHost) return rawTitle;
		if (host && slug) return `${host} · ${slug}`;
		return rawTitle || host || src.url || 'Web Source';
	}

	async function ensureRecipeSaved(meal: PlannedMeal, idx: number): Promise<string | null> {
		const existing = savedRecipeIds[idx] || meal.saved_recipe_id;
		if (existing) return existing;
		const cleanUrl = safeHttpUrl(meal.recipe_url);
		let docId: string | null = null;
		if (cleanUrl) {
			const res = await api.importRecipeUrl({
				url: cleanUrl,
				title: meal.title
			});
			docId = res.document_id;
		} else {
			const ingredientsText = (meal.missing_ingredients || [])
				.map((i) => `- ${i.quantity ? `${i.quantity} ` : ''}${i.name}`)
				.join('\n');
			const body = [
				meal.description,
				meal.prep_time ? `Prep Time: ${meal.prep_time}` : '',
				ingredientsText ? `Ingredients:\n${ingredientsText}` : ''
			]
				.filter(Boolean)
				.join('\n\n');
			const res = await api.createRecipeNote({
				title: meal.title,
				text: body || meal.title,
				tags: ['meal-plan']
			});
			docId = res.document_id;
		}
		if (docId) {
			savedRecipeIds = { ...savedRecipeIds, [idx]: docId };
		}
		return docId;
	}

	async function saveToRecipes(meal: PlannedMeal, idx: number) {
		if (savingRecipeIdx !== null || savedRecipeIds[idx] || meal.saved_recipe_id) return;
		savingRecipeIdx = idx;
		try {
			await ensureRecipeSaved(meal, idx);
			toastStore.success(`Saved "${meal.title}" to Family Recipes!`);
		} catch (err) {
			toastStore.error(err instanceof Error ? err.message : 'Failed to save recipe');
		} finally {
			savingRecipeIdx = null;
		}
	}

	async function addMissingToGroceries(meal: PlannedMeal, idx: number) {
		const items = meal.missing_ingredients || [];
		if (items.length === 0 || addingMealIdx !== null) return;
		addingMealIdx = idx;
		try {
			// Auto-save/import the recipe first so every grocery item links directly back to it
			let linkedRecipeId: string | undefined = savedRecipeIds[idx] || meal.saved_recipe_id || undefined;
			let autoSaved = false;
			if (!linkedRecipeId) {
				try {
					const createdId = await ensureRecipeSaved(meal, idx);
					if (createdId) {
						linkedRecipeId = createdId;
						autoSaved = true;
					}
				} catch {
					// Non-fatal: still add groceries even if recipe URL scrape fails
				}
			}
			await api.addItemsByListName(
				'Groceries',
				items.map((ing) => {
					const links: InlineObjectLinkInput[] = [];
					if (ing.deal_id) {
						links.push({
							target_type: 'kitchen_deal',
							target_id: ing.deal_id,
							relation: 'on_sale_via'
						});
					}
					if (linkedRecipeId) {
						links.push({
							target_type: 'recipe',
							target_id: linkedRecipeId,
							relation: 'ingredient_for'
						});
					}
					// Keep notes clean when live deal link carries price/store/expiry!
					const cleanNote = ing.deal_id
						? meal.title
						: ing.notes || `For ${meal.title}`;
					return {
						name: ing.name,
						quantity: ing.quantity || null,
						section: ing.section || null,
						notes: cleanNote,
						source_recipe_id: linkedRecipeId ?? null,
						links
					};
				})
			);
			addedMealIdxs = { ...addedMealIdxs, [idx]: true };
			toastStore.success(
				autoSaved
					? `Saved "${meal.title}" to Recipes & added ${items.length} item${items.length === 1 ? '' : 's'} to Groceries`
					: `Added ${items.length} item${items.length === 1 ? '' : 's'} for "${meal.title}" to Groceries`
			);
		} catch (err) {
			toastStore.error(err instanceof Error ? err.message : 'Failed to add ingredients to Groceries');
		} finally {
			addingMealIdx = null;
		}
	}
</script>

<div
	class="space-y-3 rounded-2xl border border-stone-200/90 bg-white/95 p-3.5 shadow-2xs dark:border-stone-800 dark:bg-[#1d1d1b]"
>
	<!-- Summary Header -->
	<div class="flex flex-wrap items-start justify-between gap-2">
		<div class="min-w-0 flex-1">
			<div class="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wide text-amber-700 dark:text-amber-400">
				<ChefHat class="h-3.5 w-3.5" />
				<span>Deal-Driven Meal Plan</span>
				{#if plan.web_search_used}
					<span
						class="inline-flex items-center gap-1 rounded-full bg-sky-100 px-2 py-0.5 text-[10px] font-medium normal-case text-sky-800 dark:bg-sky-500/20 dark:text-sky-300"
					>
						<Globe class="h-2.5 w-2.5" />
						Web grounded
					</span>
				{/if}
			</div>
			{#if plan.summary}
				<p class="mt-1 text-xs leading-relaxed text-stone-600 dark:text-stone-300">
					{plan.summary}
				</p>
			{/if}
		</div>
		{#if onOpenGroceries}
			<button
				type="button"
				onclick={onOpenGroceries}
				class="inline-flex shrink-0 items-center gap-1.5 rounded-full border border-stone-200 bg-stone-50 px-2.5 py-1 text-[11px] font-medium text-stone-700 transition hover:bg-stone-100 dark:border-stone-700 dark:bg-stone-800 dark:text-stone-200 dark:hover:bg-stone-700"
			>
				<ShoppingCart class="h-3 w-3 text-amber-700 dark:text-amber-400" />
				<span>Groceries</span>
			</button>
		{/if}
	</div>

	<!-- Meal Cards -->
	<div class="grid gap-2.5 lg:grid-cols-2">
		{#each plan.meals || [] as meal, idx (`${meal.title}-${idx}`)}
			{@const safeUrl = safeHttpUrl(meal.recipe_url)}
			{@const savedId = savedRecipeIds[idx] || meal.saved_recipe_id}
			<div
				class="flex flex-col justify-between gap-2.5 rounded-xl border border-stone-200/80 bg-[#faf8f5]/80 p-3 dark:border-stone-800 dark:bg-stone-900/60"
			>
				<div class="space-y-1.5">
					<div class="flex items-start justify-between gap-2">
						<h4 class="text-sm font-semibold leading-snug text-stone-900 dark:text-stone-100">
							{meal.title}
						</h4>
						{#if meal.prep_time}
							<span
								class="shrink-0 rounded-full bg-stone-200/70 px-2 py-0.5 text-[10px] font-medium text-stone-700 dark:bg-stone-800 dark:text-stone-300"
							>
								{meal.prep_time}
							</span>
						{/if}
					</div>
					{#if meal.description}
						<p class="text-xs leading-relaxed text-stone-600 dark:text-stone-400">
							{meal.description}
						</p>
					{/if}

					<!-- Deal & Pantry Badges -->
					{#if (meal.uses_deals?.length ?? 0) > 0 || (meal.uses_pantry?.length ?? 0) > 0}
						<div class="flex flex-wrap gap-1 pt-0.5">
							{#each meal.uses_deals || [] as d (d)}
								<span
									class="inline-flex items-center gap-1 rounded-full bg-emerald-100/90 px-2 py-0.5 text-[10px] font-medium text-emerald-900 dark:bg-emerald-500/20 dark:text-emerald-300"
								>
									<Tag class="h-2.5 w-2.5" />
									<span>{d}</span>
								</span>
							{/each}
							{#each meal.uses_pantry || [] as p (p)}
								<span
									class="rounded-full bg-amber-100/90 px-2 py-0.5 text-[10px] font-medium text-amber-900 dark:bg-amber-500/20 dark:text-amber-300"
								>
									Fridge: {p}
								</span>
							{/each}
						</div>
					{/if}

					<!-- Guaranteed Web Provenance + 1-Tap Save to Recipes Pill -->
					<div class="flex flex-wrap items-center gap-1.5 pt-1">
						{#if safeUrl}
							<a
								href={safeUrl}
								target="_blank"
								rel="noopener noreferrer"
								class="inline-flex items-center gap-1 rounded-full border border-sky-200 bg-sky-50 px-2.5 py-0.5 text-[11px] font-medium text-sky-800 transition hover:bg-sky-100 dark:border-sky-800/60 dark:bg-sky-950/40 dark:text-sky-300"
							>
								<ExternalLink class="h-3 w-3" />
								<span class="max-w-36 truncate">{domainLabel(safeUrl, meal.recipe_source)}</span>
							</a>
						{/if}

						{#if savedId}
							<button
								type="button"
								onclick={() => goto(`/kitchen?tab=recipes&recipe=${encodeURIComponent(savedId)}`)}
								class="inline-flex items-center gap-1 rounded-full bg-emerald-100 px-2.5 py-0.5 text-[11px] font-medium text-emerald-900 transition hover:bg-emerald-200 dark:bg-emerald-500/20 dark:text-emerald-300"
							>
								<Check class="h-3 w-3" />
								<span>Saved Recipe</span>
							</button>
						{:else}
							<button
								type="button"
								disabled={savingRecipeIdx !== null}
								onclick={() => saveToRecipes(meal, idx)}
								class="inline-flex items-center gap-1 rounded-full border border-amber-300/90 bg-amber-50 px-2.5 py-0.5 text-[11px] font-medium text-amber-900 transition hover:bg-amber-100 disabled:opacity-50 dark:border-amber-500/40 dark:bg-amber-500/15 dark:text-amber-300"
							>
								{#if savingRecipeIdx === idx}
									<Loader2 class="h-3 w-3 animate-spin" />
									<span>Saving…</span>
								{:else}
									<BookOpen class="h-3 w-3" />
									<span>+ Save to Recipes</span>
								{/if}
							</button>
						{/if}
					</div>
				</div>

				<!-- Add Missing Ingredients Button (Creates Live Deal & Recipe Links!) -->
				{#if (meal.missing_ingredients?.length ?? 0) > 0}
					<div class="border-t border-stone-200/70 pt-2 dark:border-stone-800">
						<button
							type="button"
							disabled={addingMealIdx !== null}
							onclick={() => addMissingToGroceries(meal, idx)}
							class="flex w-full items-center justify-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-medium transition {addedMealIdxs[idx]
								? 'bg-emerald-100 text-emerald-900 dark:bg-emerald-500/20 dark:text-emerald-300'
								: 'bg-stone-900 text-white hover:bg-stone-800 dark:bg-amber-600 dark:text-stone-950 dark:hover:bg-amber-500'}"
						>
							{#if addingMealIdx === idx}
								<Loader2 class="h-3.5 w-3.5 animate-spin" />
								<span>Adding…</span>
							{:else if addedMealIdxs[idx]}
								<Check class="h-3.5 w-3.5" />
								<span>Added {meal.missing_ingredients?.length} items to Groceries</span>
							{:else}
								<Plus class="h-3.5 w-3.5" />
								<span>Add {meal.missing_ingredients?.length} missing to Groceries</span>
							{/if}
						</button>
					</div>
				{/if}
			</div>
		{/each}
	</div>

	<!-- Grounded Web Sources Footer (when present) -->
	{#if uniqueWebSources.length > 0}
		<div class="border-t border-stone-200/70 pt-2 dark:border-stone-800">
			<div class="mb-1 text-[10px] font-semibold uppercase tracking-wide text-stone-400">
				Web Sources Checked
			</div>
			<div class="flex flex-wrap gap-1.5">
				{#each uniqueWebSources as src (src.label)}
					<a
						href={src.url}
						target="_blank"
						rel="noopener noreferrer"
						class="inline-flex items-center gap-1 rounded-full bg-stone-100 px-2 py-0.5 text-[10px] text-stone-600 transition hover:bg-stone-200 hover:text-stone-900 dark:bg-stone-800 dark:text-stone-300 dark:hover:bg-stone-700"
					>
						<ExternalLink class="h-2.5 w-2.5" />
						<span class="max-w-44 truncate">{src.label}</span>
						{#if src.count > 1}
							<span class="text-stone-400 dark:text-stone-500">×{src.count}</span>
						{/if}
					</a>
				{/each}
			</div>
		</div>
	{/if}
</div>
