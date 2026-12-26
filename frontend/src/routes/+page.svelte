<script lang="ts">
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { tick } from 'svelte';
	import { Car, Home, Loader2, PawPrint, Search, ShoppingCart, Sparkles, User } from 'lucide-svelte';
	import { api } from '$lib/api/client';
	import type { EntityType, InsightsData } from '$lib/api/types';
	import BottomSheet from '$lib/components/BottomSheet.svelte';
	import InsightsStrip from '$lib/components/InsightsStrip.svelte';
	import ListsPanel from '$lib/components/ListsPanel.svelte';
	import OmniComposer from '$lib/components/OmniComposer.svelte';
	import type { ComposerDraftPayload } from '$lib/composer/types';
	import { appState } from '$lib/stores/user.svelte';
	import { renderMarkdown } from '$lib/utils/markdown';

	let insights = $state<InsightsData | null>(null);
	let notificationPrefs = $state<Record<string, any> | null>(null);
	let insightsLoading = $state(true);
	let busy = $state(false);
	let pendingQuestion = $state<string | null>(null);
	let pendingStatusLabel = $state<string>('Searching family records…');
	let liveStatuses = $state<string[]>([]);
	let streamingAnswer = $state<string>('');
	let errorMsg = $state<string | null>(null);
	let scrollContainer = $state<HTMLDivElement | null>(null);
	let groceriesSheetOpen = $state(false);

	let quickContexts = $derived(
		appState.entities
			.filter((e) => e.is_core)
			.slice(0, 6)
	);

	function quickContextIcon(type: EntityType) {
		if (type === 'pet') return PawPrint;
		if (type === 'vehicle') return Car;
		if (type === 'asset') return Home;
		return User;
	}

	let isBriefingLanding = $derived(page.url.searchParams.get('briefing') !== null);
	let renderedStreamingHtml = $derived(streamingAnswer ? renderMarkdown(streamingAnswer) : '');

	function greeting(): string {
		const hour = new Date().getHours();
		if (hour < 12) return 'Good morning';
		if (hour < 17) return 'Good afternoon';
		return 'Good evening';
	}

	async function loadInsights() {
		insightsLoading = true;
		try {
			const [ins, prefs] = await Promise.all([
				api.getInsights(),
				api.getNotificationPreferences().catch(() => null)
			]);
			insights = ins;
			notificationPrefs = prefs;
		} catch (err) {
			console.error('Failed to load insights', err);
		} finally {
			insightsLoading = false;
		}
	}

	$effect(() => {
		void appState.currentUser;
		loadInsights();
	});

	async function scrollToBottom() {
		await tick();
		if (scrollContainer) {
			scrollContainer.scrollTop = scrollContainer.scrollHeight;
		}
	}

	async function startAsk(question: string, tuning?: ComposerDraftPayload['tuning']) {
		if (!question.trim() || busy) return;
		busy = true;
		errorMsg = null;
		pendingQuestion = question.trim();
		pendingStatusLabel = 'Thinking…';
		liveStatuses = [];
		streamingAnswer = '';
		await scrollToBottom();

		try {
			const thread = await api.createThread({
				title: 'New Chat',
				tuning_context: tuning && Object.keys(tuning).length > 0 ? { ...tuning } : {}
			});

			await api.streamThreadMessage(thread.id, question.trim(), tuning, {
				onStatus: (st) => {
					if (!liveStatuses.includes(st.label)) {
						liveStatuses = [...liveStatuses, st.label];
					}
					scrollToBottom();
				},
				onToken: (tok) => {
					streamingAnswer += tok;
					scrollToBottom();
				},
				onDone: async (turn) => {
					appState.upsertThreadInList(turn.thread);
					const caps = turn.assistant_message?.metadata?.captures;
					if (Array.isArray(caps) && caps.length > 0) {
						appState.refreshEntities();
						appState.notifyRecordsChanged();
					}
					await goto(`/chat/${turn.thread.id}`);
				},
				onError: (detail) => {
					errorMsg = detail;
					pendingQuestion = null;
					liveStatuses = [];
					streamingAnswer = '';
				}
			});
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Something went wrong while talking to Krakari.';
			pendingQuestion = null;
			liveStatuses = [];
			streamingAnswer = '';
		} finally {
			busy = false;
		}
	}

	async function handleComposerSubmit(payload: ComposerDraftPayload) {
		const files = payload.files?.length ? payload.files : payload.file ? [payload.file] : [];
		const isCircular = payload.domain === 'kitchen_deals';
		const directCapture = files.length > 0 || payload.saveVerbatim || payload.mode === 'note' || isCircular;
		if (!directCapture) {
			await startAsk(payload.text, payload.tuning);
			return;
		}

		busy = true;
		errorMsg = null;
		pendingQuestion =
			files.length > 1
				? `Attached ${files.length} files: ${files.map((f) => f.name).join(', ')}${payload.text ? `\n${payload.text}` : ''}`
				: files.length === 1
					? `Attached ${files[0].name}${payload.text ? `\n${payload.text}` : ''}`
					: payload.text;
		pendingStatusLabel = isCircular
			? 'Extracting store deals from circular…'
			: files.length > 1
				? `Uploading ${files.length} files…`
				: files.length === 1
					? `Uploading ${files[0].name}…`
					: 'Saving note to Krakari…';
		liveStatuses = [];
		streamingAnswer = '';
		await scrollToBottom();

		try {
			const thread = await api.createThread({ title: 'New Chat' });
			const isSingleImage = files.length === 1 && files[0].type.startsWith('image/');
			const turn = await api.captureInThread(thread.id, {
				files,
				text: payload.text || undefined,
				title: files.length === 1 && !isSingleImage && payload.text ? payload.text : undefined,
				caption:
					files.length > 1 && payload.text
						? payload.text
						: isSingleImage && payload.text
							? payload.text
							: undefined,
				category: payload.category || undefined,
				entities: payload.entities.length > 0 ? payload.entities : undefined,
				doc_date: payload.noteDate ? `${payload.noteDate}T12:00:00Z` : undefined,
				visibility: payload.visibility,
				domain: payload.domain
			});
			appState.upsertThreadInList(turn.thread);
			appState.refreshEntities();
			appState.notifyRecordsChanged();
			await goto(`/chat/${turn.thread.id}`);
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to save item';
			pendingQuestion = null;
		} finally {
			busy = false;
		}
	}
</script>

<div class="flex min-h-0 flex-1 flex-col">
	<div bind:this={scrollContainer} class="flex-1 overflow-y-auto px-4 pt-6 pb-6 md:px-8">
		<div class="mx-auto flex max-w-3xl flex-col gap-6">
			<!-- Warm Header -->
			<div class="space-y-1 pt-2">
				<h1 class="text-2xl font-semibold tracking-tight text-stone-900 sm:text-3xl dark:text-stone-100">
					{greeting()}, {appState.currentUser}
				</h1>
				<p class="text-sm text-stone-500 dark:text-stone-400">
					{#if isBriefingLanding}
						Here's your live household briefing — check off items below or ask a follow-up in the composer.
					{:else}
						Your live household briefing, plus ask anything or tap <span class="font-medium text-stone-700 dark:text-stone-300">+</span> to attach a photo or PDF.
					{/if}
				</p>
			</div>

			<!-- Quick Context Strip: 1-tap into Core Dossiers & Groceries Sheet -->
			<div class="-mx-1 flex items-center gap-1.5 overflow-x-auto px-1 pb-0.5 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
				<button
					type="button"
					onclick={() => (groceriesSheetOpen = true)}
					class="inline-flex shrink-0 items-center gap-1.5 rounded-full border border-amber-300/80 bg-amber-50/90 px-3 py-1.5 text-xs font-medium text-amber-950 transition hover:bg-amber-100 dark:border-amber-500/40 dark:bg-amber-500/15 dark:text-amber-200"
				>
					<ShoppingCart class="h-3.5 w-3.5" />
					<span>Groceries</span>
				</button>
				{#each quickContexts as ent (ent.id)}
					{@const Icon = quickContextIcon(ent.entity_type)}
					<a
						href={`/vault/entity/${ent.id}`}
						class="inline-flex shrink-0 items-center gap-1.5 rounded-full border border-stone-200/90 bg-white px-3 py-1.5 text-xs font-medium text-stone-700 shadow-2xs transition hover:border-amber-400/70 hover:text-stone-950 dark:border-stone-800 dark:bg-[#1d1d1b] dark:text-stone-200 dark:hover:border-amber-500/50"
					>
						<Icon class="h-3.5 w-3.5 text-amber-700 dark:text-amber-400" />
						<span>{ent.canonical_name}</span>
					</a>
				{/each}
			</div>

			<!-- Unified Daily Briefing & Activity Strip -->
			<InsightsStrip
				{insights}
				{notificationPrefs}
				briefingFocused={isBriefingLanding}
				loading={insightsLoading}
				onQuickAsk={(prompt) => startAsk(prompt)}
				onRefresh={() => loadInsights()}
			/>

			<!-- Live Streaming Pending Turn -->
			{#if pendingQuestion}
				<div class="space-y-4 pt-2">
					<div class="flex justify-end">
						<div
							class="max-w-[85%] rounded-2xl rounded-tr-sm bg-stone-900 px-4 py-2.5 text-[15px] text-stone-50 shadow-xs dark:bg-stone-800 dark:text-stone-100"
						>
							{pendingQuestion}
						</div>
					</div>
					<div class="flex items-start gap-3">
						<div
							class="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-amber-100 text-amber-700 dark:bg-amber-500/20 dark:text-amber-300"
						>
							<Sparkles class="h-3.5 w-3.5" />
						</div>
						<div class="min-w-0 flex-1 space-y-2.5">
							{#if liveStatuses.length > 0}
								<div class="flex flex-wrap gap-1.5">
									{#each liveStatuses as label, idx (`${idx}-${label}`)}
										{@const isLatest = idx === liveStatuses.length - 1 && !streamingAnswer}
										<span
											class="inline-flex items-center gap-1.5 rounded-full border border-stone-200/80 bg-white px-2.5 py-1 text-xs text-stone-600 dark:border-stone-800 dark:bg-[#1e1e1c] dark:text-stone-300"
										>
											{#if isLatest}
												<Loader2 class="h-3 w-3 animate-spin text-amber-600 dark:text-amber-400" />
											{:else}
												<Search class="h-3 w-3 text-amber-600/80 dark:text-amber-400/80" />
											{/if}
											<span>{label}</span>
										</span>
									{/each}
								</div>
							{:else if !streamingAnswer}
								<div class="inline-flex items-center gap-2 text-sm text-stone-500 dark:text-stone-400">
									<Loader2 class="h-4 w-4 animate-spin text-amber-600 dark:text-amber-400" />
									<span>{pendingStatusLabel}</span>
								</div>
							{/if}

							{#if streamingAnswer}
								<div class="prose-brain text-stone-800 dark:text-stone-200">
									<!-- eslint-disable-next-line svelte/no-at-html-tags -->
									{@html renderedStreamingHtml}
								</div>
							{/if}
						</div>
					</div>
				</div>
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

	<!-- Pinned Omni-Composer -->
	<div
		class="shrink-0 bg-gradient-to-t from-[#faf8f5] via-[#faf8f5]/95 to-transparent px-3 pt-2 pb-3 md:px-6 md:pb-5 dark:from-[#141413] dark:via-[#141413]/95"
	>
		<OmniComposer {busy} onSubmit={handleComposerSubmit} />
	</div>
</div>

<BottomSheet
	open={groceriesSheetOpen}
	title="Groceries & Lists"
	subtitle="Check off items or add new ones right from Today"
	onClose={() => (groceriesSheetOpen = false)}
>
	<ListsPanel initialListSlug="groceries" />
</BottomSheet>
