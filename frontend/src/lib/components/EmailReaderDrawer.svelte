<script lang="ts">
	import {
		Calendar,
		ExternalLink,
		FileText,
		Globe,
		Loader2,
		Mail,
		Paperclip,
		Search,
		X
	} from 'lucide-svelte';
	import { api } from '$lib/api/client';
	import type {
		CalendarEventBrief,
		GmailMessageDetail,
		GmailMessageSummary
	} from '$lib/api/types';
	import { safeHttpUrl } from '$lib/utils/markdown';

	let {
		event,
		onClose
	}: {
		event: CalendarEventBrief | null;
		onClose: () => void;
	} = $props();

	let loading = $state(false);
	let loadingMessageId = $state<string | null>(null);
	let error = $state<string | null>(null);
	let matches = $state<GmailMessageSummary[]>([]);
	let activeMessage = $state<GmailMessageDetail | null>(null);
	let queryUsed = $state('');
	let customQuery = $state('');
	let showSearchInput = $state(false);
	let viewMode = $state<'text' | 'html'>('text');

	let calHref = $derived(safeHttpUrl(event?.html_link));
	let gmailHref = $derived(safeHttpUrl(activeMessage?.gmail_url || event?.email_url));

	async function runLookup(ev: CalendarEventBrief, overrideQuery?: string) {
		const primary = (overrideQuery ?? ev.email_query ?? ev.title ?? '').trim();
		if (!primary) return;
		loading = true;
		error = null;
		viewMode = 'text';
		try {
			const res = await api.lookupGoogleEmail({
				q: primary,
				fallback_q: overrideQuery ? undefined : ev.title,
				account: ev.account_email || undefined,
				max_results: 5
			});
			queryUsed = res.query_used || primary;
			customQuery = queryUsed;
			matches = res.matches || [];
			activeMessage = res.active_message || null;
			showSearchInput = matches.length === 0;
			if (!res.ok && res.error) {
				error = res.error;
			}
		} catch (err) {
			error = err instanceof Error ? err.message : 'Failed to load email from Gmail.';
			matches = [];
			activeMessage = null;
			showSearchInput = true;
		} finally {
			loading = false;
		}
	}

	async function selectMatch(m: GmailMessageSummary) {
		if (!m.message_id || activeMessage?.message_id === m.message_id || loadingMessageId) return;
		loadingMessageId = m.message_id;
		error = null;
		viewMode = 'text';
		try {
			const res = await api.readGoogleEmail(m.message_id, m.account_email || event?.account_email);
			activeMessage = res.message;
		} catch (err) {
			error = err instanceof Error ? err.message : 'Failed to load selected email.';
		} finally {
			loadingMessageId = null;
		}
	}

	function handleSearchSubmit(e: SubmitEvent) {
		e.preventDefault();
		if (!event || !customQuery.trim()) return;
		runLookup(event, customQuery.trim());
	}

	function formatSize(bytes: number): string {
		if (!bytes || bytes <= 0) return '';
		if (bytes < 1024) return `${bytes} B`;
		if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
		return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
	}

	function formatShortSender(from: string): string {
		if (!from) return '';
		const m = from.match(/^([^<]+)</);
		return (m ? m[1] : from).replace(/^"|"$/g, '').trim();
	}

	function formatEventTime(iso: string, allDay?: boolean): string {
		if (!iso) return '';
		if (allDay || iso.length <= 10) return 'All day';
		try {
			const d = new Date(iso);
			if (Number.isNaN(d.getTime())) return iso;
			return d.toLocaleString(undefined, {
				weekday: 'short',
				month: 'short',
				day: 'numeric',
				hour: 'numeric',
				minute: '2-digit'
			});
		} catch {
			return iso;
		}
	}

	$effect(() => {
		const ev = event;
		if (!ev) {
			matches = [];
			activeMessage = null;
			error = null;
			queryUsed = '';
			customQuery = '';
			showSearchInput = false;
			return;
		}
		runLookup(ev);
	});

	function handleKeydown(e: KeyboardEvent) {
		if (event && e.key === 'Escape') {
			e.preventDefault();
			onClose();
		}
	}
</script>

<svelte:window onkeydown={handleKeydown} />

{#if event}
	<div class="fixed inset-0 z-50 flex items-end justify-end md:items-stretch">
		<!-- Backdrop -->
		<button
			type="button"
			aria-label="Close email viewer"
			onclick={onClose}
			class="fixed inset-0 bg-stone-950/45 backdrop-blur-[2px] transition"
		></button>

		<!-- Mobile Bottom Sheet -> Desktop Side Drawer -->
		<div
			role="dialog"
			aria-modal="true"
			aria-label={`Email for ${event.title}`}
			class="pb-safe relative z-10 flex max-h-[90dvh] w-full flex-col overflow-hidden rounded-t-3xl border-t border-stone-200 bg-[#faf8f5] shadow-2xl md:h-full md:max-h-none md:max-w-xl md:rounded-none md:border-t-0 md:border-l dark:border-stone-700/90 dark:bg-[#1a1a18]"
		>
			<div class="flex shrink-0 justify-center pt-2.5 pb-0.5 md:hidden">
				<div class="h-1 w-10 rounded-full bg-stone-300 dark:bg-stone-600"></div>
			</div>

			<!-- Header -->
			<div
				class="flex items-start justify-between gap-3 border-b border-stone-200/80 px-5 py-4 dark:border-stone-800"
			>
				<div class="min-w-0 flex-1">
					<div class="flex flex-wrap items-center gap-1.5 text-xs font-medium text-amber-700 dark:text-amber-400">
						<Mail class="h-3.5 w-3.5 shrink-0" />
						<span class="uppercase">Related Email</span>
						{#if activeMessage?.account_label || event.account_email || event.source}
							<span class="text-stone-400">•</span>
							<span class="truncate text-stone-600 dark:text-stone-400">
								{activeMessage?.account_label || event.account_email || event.source}
							</span>
						{/if}
					</div>
					<h2 class="mt-1 truncate text-base font-semibold text-stone-900 dark:text-stone-100">
						{event.title}
					</h2>
					<p class="mt-0.5 truncate text-xs text-stone-500 dark:text-stone-400">
						{formatEventTime(event.start, event.all_day)}
						{#if event.location}
							• {event.location}
						{/if}
					</p>
				</div>

				<div class="flex shrink-0 items-center gap-1">
					{#if calHref}
						<a
							href={calHref}
							target="_blank"
							rel="noopener noreferrer"
							title="Open event in Google Calendar"
							class="inline-flex items-center gap-1 rounded-lg border border-stone-200 bg-white px-2 py-1.5 text-xs font-medium text-stone-700 transition hover:bg-stone-100 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200 dark:hover:bg-stone-800"
						>
							<Calendar class="h-3.5 w-3.5" />
							<span class="hidden sm:inline">Calendar</span>
						</a>
					{/if}
					{#if gmailHref}
						<a
							href={gmailHref}
							target="_blank"
							rel="noopener noreferrer"
							title="Open in Gmail Web (best on desktop)"
							class="inline-flex items-center gap-1 rounded-lg border border-stone-200 bg-white px-2 py-1.5 text-xs font-medium text-stone-700 transition hover:bg-stone-100 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200 dark:hover:bg-stone-800"
						>
							<ExternalLink class="h-3.5 w-3.5" />
							<span class="hidden sm:inline">Gmail Web</span>
						</a>
					{/if}
					<button
						type="button"
						onclick={onClose}
						aria-label="Close"
						class="rounded-lg p-1.5 text-stone-500 hover:bg-stone-200/70 hover:text-stone-900 dark:text-stone-400 dark:hover:bg-stone-800 dark:hover:text-stone-100"
					>
						<X class="h-4 w-4" />
					</button>
				</div>
			</div>

			<!-- Body -->
			<div class="flex-1 space-y-3 overflow-y-auto px-5 py-4">
				{#if showSearchInput}
					<form onsubmit={handleSearchSubmit} class="flex items-center gap-2">
						<div class="relative min-w-0 flex-1">
							<Search class="pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2 text-stone-400" />
							<input
								type="text"
								bind:value={customQuery}
								placeholder="Search Gmail (e.g. flight number, airline, confirmation)"
								class="w-full rounded-xl border border-stone-300 bg-white py-1.5 pr-3 pl-8 text-xs text-stone-900 focus:border-amber-500 focus:outline-none dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
							/>
						</div>
						<button
							type="submit"
							disabled={loading || !customQuery.trim()}
							class="shrink-0 rounded-xl bg-amber-600 px-3 py-1.5 text-xs font-medium text-white transition hover:bg-amber-700 disabled:opacity-50"
						>
							Search
						</button>
					</form>
				{/if}

				{#if loading}
					<div class="flex flex-col items-center justify-center gap-2.5 py-12 text-center">
						<Loader2 class="h-6 w-6 animate-spin text-amber-600 dark:text-amber-400" />
						<p class="text-xs font-medium text-stone-600 dark:text-stone-300">
							Looking up matching email in Gmail…
						</p>
					</div>
				{:else if error}
					<div class="rounded-xl border border-rose-200 bg-rose-50/80 p-3.5 text-xs text-rose-800 dark:border-rose-500/30 dark:bg-rose-950/30 dark:text-rose-200">
						{error}
					</div>
				{:else if !activeMessage}
					<div class="rounded-2xl border border-stone-200 bg-white p-5 text-center dark:border-stone-800 dark:bg-stone-900/60">
						<Mail class="mx-auto h-7 w-7 text-stone-400" />
						<p class="mt-2 text-sm font-medium text-stone-800 dark:text-stone-200">
							No matching email found
						</p>
						<p class="mt-1 text-xs text-stone-500 dark:text-stone-400">
							Searched Gmail for <span class="font-medium text-stone-700 dark:text-stone-300">{queryUsed || event.title}</span>. Try refining the search term above.
						</p>
					</div>
				{:else}
					<!-- Match Switcher (when multiple related emails exist, e.g. booking + check-in) -->
					{#if matches.length > 1}
						<div class="space-y-1.5">
							<div class="flex items-center justify-between">
								<span class="text-[11px] font-medium text-stone-500 dark:text-stone-400">
									{matches.length} related emails found
								</span>
								{#if !showSearchInput}
									<button
										type="button"
										onclick={() => (showSearchInput = true)}
										class="inline-flex items-center gap-1 text-[11px] font-medium text-amber-700 hover:underline dark:text-amber-400"
									>
										<Search class="h-3 w-3" />
										<span>Refine search</span>
									</button>
								{/if}
							</div>
							<div class="flex gap-1.5 overflow-x-auto pb-1">
								{#each matches as m (m.message_id)}
									{@const isSelected = activeMessage?.message_id === m.message_id}
									<button
										type="button"
										disabled={Boolean(loadingMessageId)}
										onclick={() => selectMatch(m)}
										class="max-w-[230px] shrink-0 rounded-xl border px-2.5 py-1.5 text-left transition {isSelected
											? 'border-amber-400 bg-amber-50/90 text-amber-950 dark:border-amber-500/60 dark:bg-amber-500/15 dark:text-amber-100'
											: 'border-stone-200 bg-white text-stone-700 hover:bg-stone-50 dark:border-stone-800 dark:bg-stone-900/60 dark:text-stone-300 dark:hover:bg-stone-800/80'}"
									>
										<p class="truncate text-xs font-medium">{m.subject}</p>
										<p class="truncate text-[10px] text-stone-500 dark:text-stone-400">
											{formatShortSender(m.from)}
										</p>
									</button>
								{/each}
							</div>
						</div>
					{:else if !showSearchInput}
						<div class="flex justify-end">
							<button
								type="button"
								onclick={() => (showSearchInput = true)}
								class="inline-flex items-center gap-1 text-[11px] font-medium text-stone-500 hover:text-amber-700 dark:text-stone-400 dark:hover:text-amber-400"
							>
								<Search class="h-3 w-3" />
								<span>Wrong email? Search Gmail</span>
							</button>
						</div>
					{/if}

					<!-- Email Metadata Card -->
					<div class="rounded-2xl border border-stone-200/90 bg-white p-4 shadow-2xs dark:border-stone-800 dark:bg-stone-900/60">
						{#if loadingMessageId}
							<div class="flex items-center justify-center gap-2 py-8 text-xs text-stone-500">
								<Loader2 class="h-4 w-4 animate-spin text-amber-600" />
								<span>Loading email…</span>
							</div>
						{:else}
							<div class="space-y-1 border-b border-stone-200/80 pb-3 dark:border-stone-800">
								<h3 class="text-sm font-semibold break-words text-stone-900 dark:text-stone-100">
									{activeMessage.subject}
								</h3>
								{#if activeMessage.from}
									<p class="text-xs break-words text-stone-600 dark:text-stone-300">
										<span class="font-medium text-stone-500 dark:text-stone-400">From:</span>
										{activeMessage.from}
									</p>
								{/if}
								{#if activeMessage.date}
									<p class="text-[11px] text-stone-500 dark:text-stone-400">
										{activeMessage.date}
									</p>
								{/if}
								{#if activeMessage.attachments && activeMessage.attachments.length > 0}
									<div class="flex flex-wrap gap-1.5 pt-1.5">
										{#each activeMessage.attachments as att (att.filename)}
											<span class="inline-flex max-w-full items-center gap-1 rounded-full border border-stone-200 bg-stone-50 px-2 py-0.5 text-[11px] text-stone-700 dark:border-stone-700 dark:bg-stone-800 dark:text-stone-300">
												<Paperclip class="h-3 w-3 shrink-0" />
												<span class="truncate">{att.filename}</span>
												{#if att.size}
													<span class="shrink-0 text-[10px] text-stone-400">({formatSize(att.size)})</span>
												{/if}
											</span>
										{/each}
									</div>
								{/if}
							</div>

							<!-- Clean Text / Original HTML Toggle -->
							{#if activeMessage.body_html}
								<div class="mt-3 flex items-center justify-between gap-2">
									<div class="inline-flex rounded-lg border border-stone-200 bg-stone-100/80 p-0.5 dark:border-stone-700 dark:bg-stone-800/80">
										<button
											type="button"
											onclick={() => (viewMode = 'text')}
											class="inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-[11px] font-medium transition {viewMode === 'text'
												? 'bg-white text-stone-900 shadow-2xs dark:bg-stone-900 dark:text-stone-100'
												: 'text-stone-600 hover:text-stone-900 dark:text-stone-400 dark:hover:text-stone-200'}"
										>
											<FileText class="h-3 w-3" />
											<span>Clean Text</span>
										</button>
										<button
											type="button"
											onclick={() => (viewMode = 'html')}
											class="inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-[11px] font-medium transition {viewMode === 'html'
												? 'bg-white text-stone-900 shadow-2xs dark:bg-stone-900 dark:text-stone-100'
												: 'text-stone-600 hover:text-stone-900 dark:text-stone-400 dark:hover:text-stone-200'}"
										>
											<Globe class="h-3 w-3" />
											<span>Original HTML</span>
										</button>
									</div>
								</div>
							{/if}

							<!-- Content -->
							<div class="mt-3">
								{#if viewMode === 'html' && activeMessage.body_html}
									<iframe
										title={activeMessage.subject}
										sandbox="allow-popups allow-popups-to-escape-sandbox"
										referrerpolicy="no-referrer"
										srcdoc={activeMessage.body_html}
										class="h-[52dvh] min-h-[340px] w-full rounded-xl border border-stone-200 bg-white dark:border-stone-700"
									></iframe>
								{:else if activeMessage.body_text}
									<div class="text-xs leading-relaxed whitespace-pre-wrap break-words text-stone-800 dark:text-stone-200">
										{activeMessage.body_text}
									</div>
								{:else if activeMessage.snippet}
									<p class="text-xs leading-relaxed text-stone-700 dark:text-stone-300">
										{activeMessage.snippet}
									</p>
								{:else}
									<p class="text-xs text-stone-500">This email has no readable text body.</p>
								{/if}
							</div>
						{/if}
					</div>
				{/if}
			</div>
		</div>
	</div>
{/if}
