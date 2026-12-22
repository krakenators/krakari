<script lang="ts">
	import { page } from '$app/state';
	import { Share2 } from 'lucide-svelte';
	import { api } from '$lib/api/client';
	import type { IngestResponse } from '$lib/api/types';
	import CaptureResultCard from '$lib/components/CaptureResultCard.svelte';
	import OmniComposer from '$lib/components/OmniComposer.svelte';
	import type { ComposerDraftPayload } from '$lib/composer/types';
	import { appState } from '$lib/stores/user.svelte';

	let sharedText = $derived.by(() => {
		const params = page.url.searchParams;
		const parts = [params.get('title'), params.get('text'), params.get('url')]
			.map((p) => (p || '').trim())
			.filter(Boolean);
		return parts.join('\n\n');
	});

	let busy = $state(false);
	let saved = $state<IngestResponse | null>(null);
	let errorMsg = $state<string | null>(null);

	async function handleSave(payload: ComposerDraftPayload) {
		busy = true;
		errorMsg = null;
		try {
			let res: IngestResponse;
			if (payload.file) {
				const isImage = payload.file.type.startsWith('image/');
				res = await api.ingestFile({
					file: payload.file,
					title: !isImage && payload.text ? payload.text : undefined,
					caption: isImage && payload.text ? payload.text : undefined,
					category: payload.category || undefined,
					entities: payload.entities.length > 0 ? payload.entities : undefined,
					doc_date: payload.noteDate ? `${payload.noteDate}T12:00:00Z` : undefined,
					visibility: payload.visibility
				});
			} else {
				res = await api.ingestNote({
					text: payload.text,
					category: payload.category || undefined,
					entities: payload.entities.length > 0 ? payload.entities : undefined,
					doc_date: payload.noteDate ? `${payload.noteDate}T12:00:00Z` : undefined,
					visibility: payload.visibility
				});
			}
			saved = res;
			if (res.derived_entities && res.derived_entities.length > 0) {
				appState.refreshEntities();
			}
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to save shared item';
		} finally {
			busy = false;
		}
	}
</script>

<div class="flex min-h-0 flex-1 flex-col">
	<div class="flex-1 overflow-y-auto px-4 py-6 md:px-8">
		<div class="mx-auto max-w-3xl space-y-5">
			<div class="flex items-center gap-2.5">
				<span
					class="flex h-9 w-9 items-center justify-center rounded-xl bg-amber-100 text-amber-800 dark:bg-amber-500/20 dark:text-amber-300"
				>
					<Share2 class="h-4 w-4" />
				</span>
				<div>
					<h1 class="text-lg font-semibold text-stone-900 dark:text-stone-100">
						Save Shared Item
					</h1>
					<p class="text-xs text-stone-500 dark:text-stone-400">
						Review, tag entities or category with +, and save directly to Family Brain.
					</p>
				</div>
			</div>

			{#if saved}
				<CaptureResultCard result={saved} onDeleted={() => (saved = null)} />
				<a
					href="/"
					class="inline-flex items-center rounded-xl bg-stone-900 px-4 py-2 text-xs font-medium text-stone-50 hover:bg-stone-800 dark:bg-amber-600 dark:text-stone-950"
				>
					Back to Home
				</a>
			{/if}

			{#if errorMsg}
				<div
					class="rounded-2xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800 dark:border-red-900/60 dark:bg-red-950/40 dark:text-red-300"
				>
					{errorMsg}
				</div>
			{/if}
		</div>
	</div>

	<div
		class="shrink-0 bg-gradient-to-t from-[#faf8f5] via-[#faf8f5]/95 to-transparent px-3 pt-2 pb-3 md:px-6 md:pb-5 dark:from-[#141413] dark:via-[#141413]/95"
	>
		<OmniComposer
			{busy}
			initialMode="note"
			initialText={sharedText}
			allowModeSwitch={false}
			onSubmit={handleSave}
		/>
	</div>
</div>
