<script lang="ts">
	import { page } from '$app/state';
	import { tick } from 'svelte';
	import { Globe, Loader2, Lock, Search, Sparkles } from 'lucide-svelte';
	import { api } from '$lib/api/client';
	import type { ChatMessage, ChatThreadDetail, ChatTuning } from '$lib/api/types';
	import MessageBubble from '$lib/components/MessageBubble.svelte';
	import OmniComposer from '$lib/components/OmniComposer.svelte';
	import type { ComposerDraftPayload } from '$lib/composer/types';
	import { appState } from '$lib/stores/user.svelte';
	import { renderMarkdown } from '$lib/utils/markdown';

	let threadId = $derived(page.params.id ?? '');
	let thread = $state<ChatThreadDetail | null>(null);
	let messages = $state<ChatMessage[]>([]);
	let loading = $state(true);
	let busy = $state(false);
	let pendingText = $state<string | null>(null);
	let pendingStatusLabel = $state<string>('Thinking…');
	let liveStatuses = $state<string[]>([]);
	let streamingAnswer = $state<string>('');
	let errorMsg = $state<string | null>(null);
	let scrollContainer = $state<HTMLDivElement | null>(null);

	let renderedStreamingHtml = $derived(streamingAnswer ? renderMarkdown(streamingAnswer) : '');

	let hasPendingCapture = $derived(
		messages.some((m) => {
			const meta = m.metadata;
			if (!meta) return false;
			if (meta.smart_capture_status === 'queued' || meta.smart_capture_status === 'processing') {
				return true;
			}
			const caps = meta.captures;
			if (Array.isArray(caps)) {
				return caps.some(
					(c) =>
						c &&
						typeof c === 'object' &&
						((c as { status?: unknown }).status === 'queued' ||
							(c as { status?: unknown }).status === 'processing')
				);
			}
			return false;
		})
	);

	async function scrollToBottom() {
		await tick();
		if (scrollContainer) {
			scrollContainer.scrollTop = scrollContainer.scrollHeight;
		}
	}

	async function refreshThreadSilently(id: string) {
		if (!id || busy) return;
		try {
			const data = await api.getThread(id);
			if (id !== threadId) return;
			thread = data;
			messages = data.messages;
			appState.upsertThreadInList(data);
		} catch {
			// Ignore transient poll errors; next tick or recordsVersion bump will retry
		}
	}

	$effect(() => {
		const id = threadId;
		if (!id) return;
		loading = true;
		errorMsg = null;
		pendingText = null;
		liveStatuses = [];
		streamingAnswer = '';

		api
			.getThread(id)
			.then((data) => {
				if (id !== threadId) return;
				thread = data;
				messages = data.messages;
				scrollToBottom();
			})
			.catch((err) => {
				if (id !== threadId) return;
				errorMsg = err instanceof Error ? err.message : 'Unable to load chat thread';
				thread = null;
				messages = [];
			})
			.finally(() => {
				if (id === threadId) loading = false;
			});
	});

	$effect(() => {
		const id = threadId;
		void appState.recordsVersion;
		if (!id || !hasPendingCapture || loading || busy) return;
		void refreshThreadSilently(id);
	});

	$effect(() => {
		const id = threadId;
		if (!id || !hasPendingCapture) return;
		const timer = setInterval(() => {
			if (typeof document !== 'undefined' && document.hidden) return;
			void refreshThreadSilently(id);
		}, 3000);
		return () => clearInterval(timer);
	});

	async function toggleShared() {
		if (!thread) return;
		try {
			const updated = await api.updateThread(thread.id, { is_shared: !thread.is_shared });
			thread = { ...thread, ...updated };
			appState.upsertThreadInList(updated);
		} catch (err) {
			console.error('Failed to toggle thread share', err);
		}
	}

	async function sendTextTurn(content: string, tuning?: ChatTuning) {
		if (!thread || !content.trim() || busy) return;
		errorMsg = null;
		busy = true;
		pendingText = content.trim();
		pendingStatusLabel = 'Thinking…';
		liveStatuses = [];
		streamingAnswer = '';
		await scrollToBottom();
		try {
			await api.streamThreadMessage(thread.id, content.trim(), tuning, {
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
					if (thread) {
						thread = { ...thread, ...turn.thread };
					}
					messages = [...messages, turn.user_message, turn.assistant_message];
					appState.upsertThreadInList(turn.thread);
					const caps = turn.assistant_message?.metadata?.captures;
					if (Array.isArray(caps) && caps.length > 0) {
						appState.refreshEntities();
						appState.notifyRecordsChanged();
					}
					pendingText = null;
					liveStatuses = [];
					streamingAnswer = '';
					await scrollToBottom();
				},
				onError: (detail) => {
					errorMsg = detail;
					pendingText = null;
					liveStatuses = [];
					streamingAnswer = '';
				}
			});
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to get response';
			pendingText = null;
			liveStatuses = [];
			streamingAnswer = '';
		} finally {
			busy = false;
		}
	}

	async function handleComposerSubmit(payload: ComposerDraftPayload) {
		if (!thread || busy) return;
		errorMsg = null;

		const files = payload.files?.length ? payload.files : payload.file ? [payload.file] : [];
		const isCircular = payload.domain === 'kitchen_deals';
		const directCapture = files.length > 0 || payload.saveVerbatim || payload.mode === 'note' || isCircular;
		if (directCapture) {
			busy = true;
			pendingText =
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
				if (thread) {
					thread = { ...thread, ...turn.thread };
				}
				messages = [...messages, turn.user_message, turn.assistant_message];
				appState.upsertThreadInList(turn.thread);
				appState.refreshEntities();
				appState.notifyRecordsChanged();
				pendingText = null;
				await scrollToBottom();
			} catch (err) {
				errorMsg = err instanceof Error ? err.message : 'Failed to save item';
				pendingText = null;
			} finally {
				busy = false;
			}
			return;
		}

		await sendTextTurn(payload.text, payload.tuning);
	}
</script>

<div class="flex min-h-0 flex-1 flex-col">
	<!-- Thread Subheader -->
	{#if thread}
		<div
			class="flex shrink-0 items-center justify-between gap-2 border-b border-stone-200/60 bg-[#faf8f5]/80 px-4 py-2.5 md:px-8 dark:border-stone-800/70 dark:bg-[#141413]/80"
		>
			<div class="min-w-0">
				<h1 class="truncate text-sm font-semibold text-stone-900 dark:text-stone-100">
					{thread.title}
				</h1>
				<p class="text-[11px] text-stone-500 dark:text-stone-400">
					{thread.owner_user}'s thread • {messages.length} {messages.length === 1 ? 'message' : 'messages'}
				</p>
			</div>
			<button
				type="button"
				onclick={toggleShared}
				class="inline-flex shrink-0 items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-medium transition {thread.is_shared
					? 'border-amber-300 bg-amber-50 text-amber-900 dark:border-amber-500/40 dark:bg-amber-500/15 dark:text-amber-300'
					: 'border-stone-200 bg-white text-stone-600 hover:bg-stone-100 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-300 dark:hover:bg-stone-800'}"
				title={thread.is_shared ? 'Visible to household when Household toggle is on' : 'Private to your profile'}
			>
				{#if thread.is_shared}
					<Globe class="h-3.5 w-3.5" />
					<span>Shared</span>
				{:else}
					<Lock class="h-3.5 w-3.5" />
					<span>Private</span>
				{/if}
			</button>
		</div>
	{/if}

	<!-- Messages Scroll Area -->
	<div bind:this={scrollContainer} class="flex-1 overflow-y-auto px-4 py-6 md:px-8">
		<div class="mx-auto max-w-3xl space-y-6">
			{#if loading}
				<div class="space-y-4">
					<div class="ml-auto h-10 w-2/3 animate-pulse rounded-2xl bg-stone-200/80 dark:bg-stone-800/80"></div>
					<div class="h-24 w-5/6 animate-pulse rounded-2xl bg-stone-200/60 dark:bg-stone-800/60"></div>
				</div>
			{:else if errorMsg && !thread}
				<div
					class="rounded-2xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800 dark:border-red-900/60 dark:bg-red-950/40 dark:text-red-300"
				>
					{errorMsg}
				</div>
			{:else}
				{#each messages as msg, idx (msg.id)}
					<MessageBubble
						message={msg}
						isLatest={idx === messages.length - 1}
						{busy}
						onQuickReply={(reply) => sendTextTurn(reply)}
					/>
				{/each}

				{#if pendingText}
					<div class="space-y-4">
						<div class="flex justify-end">
							<div
								class="max-w-[85%] rounded-2xl rounded-tr-sm bg-stone-900 px-4 py-2.5 text-[15px] whitespace-pre-wrap text-stone-50 shadow-xs dark:bg-stone-800 dark:text-stone-100"
							>
								{pendingText}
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
			{/if}
		</div>
	</div>

	<!-- Pinned Omni-Composer -->
	<div
		class="shrink-0 bg-gradient-to-t from-[#faf8f5] via-[#faf8f5]/95 to-transparent px-3 pt-2 pb-3 md:px-6 md:pb-5 dark:from-[#141413] dark:via-[#141413]/95"
	>
		<OmniComposer
			{busy}
			placeholderAsk="Reply, refine, ask a follow-up, or attach a file…"
			onSubmit={handleComposerSubmit}
		/>
	</div>
</div>
