<script lang="ts">
	import { goto } from '$app/navigation';
	import {
		ArrowUpRight,
		BookOpen,
		Calendar,
		ExternalLink,
		FileText,
		Tag,
		User,
		UtensilsCrossed
	} from 'lucide-svelte';
	import type { ResolvedObjectLink } from '$lib/api/types';
	import BottomSheet from '$lib/components/BottomSheet.svelte';
	import { appState } from '$lib/stores/user.svelte';
	import { formatShortDate, safeHttpUrl } from '$lib/utils/markdown';

	let {
		link = null,
		onClose
	}: {
		link: ResolvedObjectLink | null;
		onClose: () => void;
	} = $props();

	let preview = $derived(link?.preview ?? {});
	let safeUrl = $derived(safeHttpUrl(preview?.source_url));

	function openFullView() {
		if (!link) return;
		const target = link;
		onClose();
		if (target.target_type === 'document') {
			appState.openSourceDrawer(target.target_id);
			return;
		}
		if (target.href) {
			goto(target.href);
		}
	}
</script>

<BottomSheet
	open={Boolean(link)}
	title={link?.label ?? ''}
	subtitle={link?.sublabel ?? ''}
	maxHeightClass="max-h-[72dvh]"
	{onClose}
>
	{#if link}
		<div class="space-y-4">
			{#if link.target_type === 'kitchen_deal'}
				<div
					class="rounded-2xl border border-emerald-200/80 bg-emerald-50/70 p-4 dark:border-emerald-800/50 dark:bg-emerald-950/30"
				>
					<div class="flex items-start justify-between gap-2">
						<div>
							<div class="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-emerald-700 dark:text-emerald-400">
								<Tag class="h-3.5 w-3.5" />
								<span>{preview.store || 'Store Deal'}</span>
							</div>
							<h3 class="mt-1 text-base font-semibold text-stone-900 dark:text-stone-100">
								{preview.item_name || link.label}
							</h3>
						</div>
						{#if preview.sale_price}
							<span
								class="rounded-full bg-emerald-600 px-2.5 py-1 text-xs font-bold text-white shadow-2xs"
							>
								{preview.sale_price}
							</span>
						{/if}
					</div>

					<div class="mt-3 flex flex-wrap gap-2 text-xs text-stone-600 dark:text-stone-300">
						{#if preview.regular_price}
							<span class="rounded-lg bg-white/80 px-2 py-1 line-through dark:bg-stone-900/60">
								Reg. {preview.regular_price}
							</span>
						{/if}
						{#if preview.unit}
							<span class="rounded-lg bg-white/80 px-2 py-1 dark:bg-stone-900/60">
								{preview.unit}
							</span>
						{/if}
						{#if preview.valid_until}
							<span class="inline-flex items-center gap-1 rounded-lg bg-white/80 px-2 py-1 dark:bg-stone-900/60">
								<Calendar class="h-3 w-3 text-emerald-700 dark:text-emerald-400" />
								<span>Valid through {formatShortDate(preview.valid_until)}</span>
							</span>
						{/if}
					</div>

					{#if preview.notes}
						<p class="mt-3 text-xs text-stone-600 dark:text-stone-300">{preview.notes}</p>
					{/if}
				</div>
			{:else if link.target_type === 'recipe' || link.target_type === 'document'}
				<div
					class="rounded-2xl border border-stone-200/80 bg-white p-4 dark:border-stone-800 dark:bg-[#222220]"
				>
					<div class="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-amber-700 dark:text-amber-400">
						{#if link.target_type === 'recipe'}
							<UtensilsCrossed class="h-3.5 w-3.5" />
							<span>Saved Recipe</span>
						{:else}
							<FileText class="h-3.5 w-3.5" />
							<span>{preview.category || 'Household Record'}</span>
						{/if}
					</div>
					<h3 class="mt-1 text-base font-semibold text-stone-900 dark:text-stone-100">
						{preview.title || link.label}
					</h3>
					{#if preview.summary}
						<p class="mt-2 text-sm leading-relaxed text-stone-600 dark:text-stone-300">
							{preview.summary}
						</p>
					{/if}
					{#if safeUrl}
						<a
							href={safeUrl}
							target="_blank"
							rel="noopener noreferrer"
							class="mt-3 inline-flex items-center gap-1.5 rounded-full border border-sky-200 bg-sky-50 px-3 py-1.5 text-xs font-medium text-sky-800 transition hover:bg-sky-100 dark:border-sky-800/60 dark:bg-sky-950/40 dark:text-sky-300"
						>
							<ExternalLink class="h-3.5 w-3.5" />
							<span>Open Original Web Source</span>
						</a>
					{/if}
				</div>
			{:else if link.target_type === 'entity'}
				<div
					class="rounded-2xl border border-stone-200/80 bg-white p-4 dark:border-stone-800 dark:bg-[#222220]"
				>
					<div class="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-amber-700 dark:text-amber-400">
						<User class="h-3.5 w-3.5" />
						<span>{preview.entity_type || 'Context'}</span>
					</div>
					<h3 class="mt-1 text-base font-semibold text-stone-900 dark:text-stone-100">
						{preview.canonical_name || link.label}
					</h3>
					{#if preview.description}
						<p class="mt-1.5 text-sm text-stone-600 dark:text-stone-300">{preview.description}</p>
					{/if}
					{#if preview.attributes && Object.keys(preview.attributes).length > 0}
						<div class="mt-3 flex flex-wrap gap-1.5">
							{#each Object.entries(preview.attributes).slice(0, 6) as [k, v] (k)}
								<span
									class="rounded-lg bg-stone-100 px-2.5 py-1 text-xs text-stone-700 dark:bg-stone-800 dark:text-stone-200"
								>
									<span class="font-medium text-stone-500 dark:text-stone-400">{k}:</span>
									{String(v)}
								</span>
							{/each}
						</div>
					{/if}
				</div>
			{:else}
				<div
					class="rounded-2xl border border-stone-200/80 bg-white p-4 dark:border-stone-800 dark:bg-[#222220]"
				>
					<div class="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-stone-500">
						<BookOpen class="h-3.5 w-3.5" />
						<span>{link.relation.replace(/_/g, ' ')}</span>
					</div>
					<h3 class="mt-1 text-base font-semibold text-stone-900 dark:text-stone-100">
						{link.label}
					</h3>
				</div>
			{/if}

			{#if link.href || link.target_type === 'document'}
				<div class="flex justify-end">
					<button
						type="button"
						onclick={openFullView}
						class="inline-flex items-center gap-1.5 rounded-xl bg-stone-900 px-4 py-2 text-xs font-semibold text-white transition hover:bg-stone-800 dark:bg-amber-600 dark:text-stone-950 dark:hover:bg-amber-500"
					>
						<span>Open Full View</span>
						<ArrowUpRight class="h-3.5 w-3.5" />
					</button>
				</div>
			{/if}
		</div>
	{/if}
</BottomSheet>
