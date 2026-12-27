<script lang="ts">
	import {
		BellRing,
		Calendar,
		Check,
		CheckCircle2,
		ChevronDown,
		ChevronUp,
		Circle,
		Clock,
		ExternalLink,
		Lock,
		Mail,
		RefreshCw,
		ShoppingCart,
		SlidersHorizontal,
		Sparkles,
		Sun,
		UtensilsCrossed,
		X
	} from 'lucide-svelte';
	import { api } from '$lib/api/client';
	import type {
		CalendarEventBrief,
		GmailSyncSuggestion,
		InsightsData,
		PantryItem,
		TaskItem
	} from '$lib/api/types';
	import EmailReaderDrawer from '$lib/components/EmailReaderDrawer.svelte';
	import { appState } from '$lib/stores/user.svelte';
	import { formatRelativeDays, formatShortDate, safeHttpUrl } from '$lib/utils/markdown';

	interface BriefingPrefs {
		digest_enabled?: boolean;
		digest_time?: string;
		last_digest_sent_on?: string | null;
		include_calendar?: boolean;
		include_tasks?: boolean;
		include_pantry?: boolean;
		include_upcoming?: boolean;
	}

	let {
		insights,
		loading = false,
		notificationPrefs = null,
		briefingFocused = false,
		onQuickAsk,
		onRefresh
	}: {
		insights: InsightsData | null;
		loading?: boolean;
		notificationPrefs?: BriefingPrefs | null;
		briefingFocused?: boolean;
		onQuickAsk: (prompt: string) => void;
		onRefresh?: () => void;
	} = $props();

	let collapsed = $state(false);
	let busyActionId = $state<string | null>(null);
	let actionToast = $state<string | null>(null);
	let activeEmailEvent = $state<CalendarEventBrief | null>(null);
	let actedSuggestionIds = $state<string[]>([]);

	$effect(() => {
		if (briefingFocused) {
			collapsed = false;
		}
	});

	let showCalendar = $derived(notificationPrefs?.include_calendar ?? true);
	let showTasks = $derived(notificationPrefs?.include_tasks ?? true);
	let showPantry = $derived(notificationPrefs?.include_pantry ?? true);
	let showUpcoming = $derived(notificationPrefs?.include_upcoming ?? true);

	let openTasks = $derived(showTasks ? (insights?.open_tasks ?? []) : []);
	let expiringPantry = $derived(showPantry ? (insights?.expiring_pantry ?? []) : []);
	let calendarToday = $derived(showCalendar ? (insights?.calendar_today ?? []) : []);
	let gmailSuggestions = $derived(
		(insights?.gmail_suggestions ?? []).filter((s) => !actedSuggestionIds.includes(s.id))
	);
	let upcomingItems = $derived.by(() => {
		if (!showUpcoming) return [];
		const raw = insights?.upcoming ?? [];
		const recent = insights?.recent_events ?? [];
		if (recent.length === 0) return raw;
		const recentEventIds = new Set(recent.map((e) => e.id).filter(Boolean));
		const recentDocDates = new Set(
			recent.map((e) => `${e.document_id ?? ''}|${(e.event_date || '').slice(0, 10)}`)
		);
		const recentTitleDates = new Set(
			recent.map((e) => `${e.title.trim().toLowerCase()}|${(e.event_date || '').slice(0, 10)}`)
		);
		return raw.filter((item) => {
			if (item.event_id && recentEventIds.has(item.event_id)) return false;
			const dueDay = (item.due_date || '').slice(0, 10);
			if (dueDay) {
				if (item.document_id && recentDocDates.has(`${item.document_id}|${dueDay}`)) return false;
				if (recentTitleDates.has(`${item.title.trim().toLowerCase()}|${dueDay}`)) return false;
			}
			return true;
		});
	});
	let briefing = $derived(insights?.briefing ?? null);
	let hasBriefingItems = $derived(
		calendarToday.length > 0 ||
			gmailSuggestions.length > 0 ||
			openTasks.length > 0 ||
			expiringPantry.length > 0 ||
			upcomingItems.length > 0
	);
	let todayLabel = $derived(
		new Date().toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric' })
	);

	function formatCalendarTime(iso: string, allDay?: boolean): string {
		if (!iso) return '';
		if (allDay || iso.length <= 10) return 'All day';
		try {
			const d = new Date(iso);
			if (Number.isNaN(d.getTime())) return iso;
			return d.toLocaleString(undefined, {
				weekday: 'short',
				hour: 'numeric',
				minute: '2-digit'
			});
		} catch {
			return iso;
		}
	}

	function showToast(msg: string) {
		actionToast = msg;
		setTimeout(() => {
			if (actionToast === msg) actionToast = null;
		}, 2800);
	}

	async function completeTask(task: TaskItem) {
		if (busyActionId) return;
		busyActionId = task.id;
		try {
			await api.updateTask(task.id, { status: 'done' });
			showToast(`Completed "${task.title}"`);
			onRefresh?.();
		} catch (err) {
			console.error('Complete task failed', err);
		} finally {
			busyActionId = null;
		}
	}

	async function snoozeTask(task: TaskItem) {
		if (busyActionId) return;
		busyActionId = task.id;
		const tomorrow = new Date(Date.now() + 24 * 60 * 60 * 1000).toISOString();
		try {
			await api.updateTask(task.id, { status: 'snoozed', snoozed_until: tomorrow });
			showToast(`Snoozed "${task.title}" until tomorrow`);
			onRefresh?.();
		} catch (err) {
			console.error('Snooze task failed', err);
		} finally {
			busyActionId = null;
		}
	}

	async function finishPantryItem(item: PantryItem, alsoAddToGroceries = false) {
		if (busyActionId) return;
		busyActionId = item.id;
		try {
			await api.updatePantryItem(item.id, { status: 'out', clear_expires_at: true });
			if (alsoAddToGroceries) {
				await api.addItemsByListName('Groceries', [{ name: item.name }]);
				showToast(`Marked "${item.name}" finished & added to Groceries`);
			} else {
				showToast(`Marked "${item.name}" finished`);
			}
			onRefresh?.();
		} catch (err) {
			console.error('Finish pantry item failed', err);
		} finally {
			busyActionId = null;
		}
	}

	async function saveGmailSuggestion(sug: GmailSyncSuggestion) {
		if (busyActionId) return;
		busyActionId = `sug:${sug.id}`;
		try {
			await api.saveGmailSuggestion(sug.id);
			actedSuggestionIds = [...actedSuggestionIds, sug.id];
			showToast(`Saved "${sug.subject}" to Vault`);
			onRefresh?.();
		} catch (err) {
			console.error('Save Gmail suggestion failed', err);
			showToast(err instanceof Error ? err.message : 'Failed to save email');
		} finally {
			busyActionId = null;
		}
	}

	async function dismissGmailSuggestion(sug: GmailSyncSuggestion) {
		if (busyActionId) return;
		busyActionId = `sug:${sug.id}`;
		try {
			await api.dismissGmailSuggestion(sug.id);
			actedSuggestionIds = [...actedSuggestionIds, sug.id];
			showToast('Dismissed suggested email');
			onRefresh?.();
		} catch (err) {
			console.error('Dismiss Gmail suggestion failed', err);
		} finally {
			busyActionId = null;
		}
	}

	function previewSuggestion(sug: GmailSyncSuggestion) {
		activeEmailEvent = {
			title: sug.subject || '(No Subject)',
			start: sug.message_date || '',
			source: sug.account_label || sug.account_email || 'Gmail',
			account_email: sug.account_email,
			email_url: sug.external_url,
			has_direct_email: true,
			message_id: sug.message_id
		};
	}

	function shortSender(from: string): string {
		if (!from) return '';
		const m = from.match(/^([^<]+)</);
		return (m ? m[1] : from).replace(/^"|"$/g, '').trim();
	}

	function expiryBadge(days: number | null): string {
		if (days === null || days === undefined) return '';
		if (days < 0) return `Expired ${Math.abs(days)}d ago`;
		if (days === 0) return 'Expires today';
		if (days === 1) return 'Expires tomorrow';
		return `In ${days}d`;
	}

	function formatCategoryLabel(cat: string | null | undefined): string {
		if (!cat) return '';
		return cat.replace(/_/g, ' ').replace(/\b\w/g, (ch) => ch.toUpperCase());
	}
</script>

<section class="w-full" aria-label="Today's Daily Briefing">
	<div class="mb-2.5 flex flex-wrap items-center justify-between gap-2">
		<div class="flex flex-wrap items-center gap-2">
			<div class="flex items-center gap-1.5">
				<Sun class="h-3.5 w-3.5 text-amber-600 dark:text-amber-400" />
				<h2 class="text-xs font-semibold tracking-wider text-stone-600 uppercase dark:text-stone-300">
					Today's Briefing
				</h2>
			</div>
			<span class="rounded-full bg-stone-200/70 px-2 py-0.5 text-[11px] font-medium text-stone-600 dark:bg-stone-800 dark:text-stone-400">
				{todayLabel}
			</span>
			{#if briefingFocused}
				<span class="rounded-full bg-amber-100 px-2 py-0.5 text-[11px] font-medium text-amber-900 dark:bg-amber-500/20 dark:text-amber-300">
					Daily Digest
				</span>
			{/if}
		</div>
		<div class="flex items-center gap-1">
			{#if onRefresh}
				<button
					type="button"
					onclick={() => onRefresh?.()}
					disabled={loading}
					title="Refresh briefing"
					aria-label="Refresh briefing"
					class="inline-flex items-center justify-center rounded-full p-1 text-stone-500 transition hover:bg-stone-200/70 hover:text-stone-800 disabled:opacity-50 dark:text-stone-400 dark:hover:bg-stone-800 dark:hover:text-stone-200"
				>
					<RefreshCw class="h-3.5 w-3.5 {loading ? 'animate-spin' : ''}" />
				</button>
			{/if}
			<a
				href="/settings"
				title="Briefing & notification preferences"
				aria-label="Briefing & notification preferences"
				class="inline-flex items-center justify-center rounded-full p-1 text-stone-500 transition hover:bg-stone-200/70 hover:text-stone-800 dark:text-stone-400 dark:hover:bg-stone-800 dark:hover:text-stone-200"
			>
				<SlidersHorizontal class="h-3.5 w-3.5" />
			</a>
			<button
				type="button"
				onclick={() => (collapsed = !collapsed)}
				class="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs text-stone-500 hover:bg-stone-200/70 dark:text-stone-400 dark:hover:bg-stone-800"
			>
				<span>{collapsed ? 'Show' : 'Hide'}</span>
				{#if collapsed}
					<ChevronDown class="h-3.5 w-3.5" />
				{:else}
					<ChevronUp class="h-3.5 w-3.5" />
				{/if}
			</button>
		</div>
	</div>

	{#if actionToast}
		<div
			class="mb-2.5 inline-flex items-center gap-1.5 rounded-full bg-emerald-100 px-3 py-1 text-xs font-medium text-emerald-900 dark:bg-emerald-500/20 dark:text-emerald-300"
		>
			<Check class="h-3.5 w-3.5" />
			<span>{actionToast}</span>
		</div>
	{/if}

	{#if !collapsed}
		{#if loading && !insights}
			<div class="grid gap-2.5 sm:grid-cols-2">
				<div class="h-24 animate-pulse rounded-2xl bg-stone-200/70 dark:bg-stone-800/70"></div>
				<div class="h-24 animate-pulse rounded-2xl bg-stone-200/70 dark:bg-stone-800/70"></div>
			</div>
		{:else if insights}
			<div class="space-y-3">
				<!-- Personalized Daily Briefing: Live Calendar + Suggested Emails + Needs Attention (Tasks) + Expiring Fridge/Pantry -->
				{#if calendarToday.length > 0 || gmailSuggestions.length > 0 || openTasks.length > 0 || expiringPantry.length > 0}
					<div
						class="rounded-2xl border bg-gradient-to-br from-amber-50/70 via-white to-white p-3.5 shadow-2xs transition dark:from-amber-950/20 dark:via-[#1d1d1b] dark:to-[#1d1d1b] {briefingFocused
							? 'border-amber-400/90 ring-2 ring-amber-300/50 dark:border-amber-400/60 dark:ring-amber-500/20'
							: 'border-amber-200/80 dark:border-amber-500/25'}"
					>
						{#if briefing?.headline}
							<p class="mb-2.5 text-xs font-medium text-stone-700 dark:text-stone-300">
								{briefing.headline}
							</p>
						{/if}

						{#if calendarToday.length > 0}
							<div class="mb-3 space-y-1.5">
								<div class="flex items-center justify-between">
									<span class="inline-flex items-center gap-1.5 text-xs font-semibold text-sky-900 dark:text-sky-300">
										<Calendar class="h-3.5 w-3.5" />
										<span>Live Calendar ({calendarToday.length})</span>
									</span>
									<button
										type="button"
										onclick={() => onQuickAsk("What's on my calendar this week?")}
										class="text-[11px] font-medium text-sky-700 hover:underline dark:text-sky-400"
									>
										Ask about week
									</button>
								</div>
								<div class="grid gap-1.5 sm:grid-cols-2">
									{#each calendarToday.slice(0, 4) as ev, idx (`${ev.title}-${ev.start}-${idx}`)}
										{@const calHref = safeHttpUrl(ev.html_link)}
										{@const canReadEmail = Boolean(ev.has_direct_email || ev.email_query || ev.email_url)}
										<div
											class="flex min-w-0 items-start justify-between gap-2 rounded-xl border border-stone-200/70 bg-white/80 px-2.5 py-2 dark:border-stone-800 dark:bg-stone-900/50"
										>
											<div class="min-w-0 flex-1">
												{#if ev.has_direct_email && canReadEmail}
													<button
														type="button"
														onclick={() => (activeEmailEvent = ev)}
														title="View source email in Krakari"
														class="block w-full truncate text-left text-xs font-medium text-stone-900 transition hover:text-sky-700 hover:underline dark:text-stone-100 dark:hover:text-sky-300"
													>
														{ev.title}
													</button>
												{:else if calHref}
													<a
														href={calHref}
														target="_blank"
														rel="noopener noreferrer"
														title="Open event in Google Calendar"
														class="block truncate text-xs font-medium text-stone-900 transition hover:text-sky-700 hover:underline dark:text-stone-100 dark:hover:text-sky-300"
													>
														{ev.title}
													</a>
												{:else if canReadEmail}
													<button
														type="button"
														onclick={() => (activeEmailEvent = ev)}
														title="Find related email in Krakari"
														class="block w-full truncate text-left text-xs font-medium text-stone-900 transition hover:text-sky-700 hover:underline dark:text-stone-100 dark:hover:text-sky-300"
													>
														{ev.title}
													</button>
												{:else}
													<p class="truncate text-xs font-medium text-stone-900 dark:text-stone-100">
														{ev.title}
													</p>
												{/if}
												<p class="truncate text-[11px] text-stone-500 dark:text-stone-400">
													{formatCalendarTime(ev.start, ev.all_day)}
													{#if ev.location}
														• {ev.location}
													{/if}
												</p>
											</div>
											<div class="flex shrink-0 items-center gap-1">
												{#if canReadEmail}
													<button
														type="button"
														onclick={() => (activeEmailEvent = ev)}
														title={ev.has_direct_email
															? 'Read source email in Krakari'
															: 'Find related email in Krakari'}
														aria-label={ev.has_direct_email
															? `Read email for ${ev.title}`
															: `Find email for ${ev.title}`}
														class="inline-flex items-center gap-1 rounded-full px-1.5 py-0.5 text-[10px] font-medium transition {ev.has_direct_email
															? 'bg-amber-100/90 text-amber-900 hover:bg-amber-200/80 dark:bg-amber-500/20 dark:text-amber-300 dark:hover:bg-amber-500/30'
															: 'border border-stone-200/90 text-stone-500 hover:bg-stone-100 hover:text-stone-800 dark:border-stone-700 dark:text-stone-400 dark:hover:bg-stone-800'}"
													>
														<Mail class="h-3 w-3" />
														{#if ev.has_direct_email}
															<span>Email</span>
														{/if}
													</button>
												{/if}
												{#if calHref}
													<a
														href={calHref}
														target="_blank"
														rel="noopener noreferrer"
														title="Open in Google Calendar"
														aria-label={`Open ${ev.title} in Google Calendar`}
														class="inline-flex items-center justify-center rounded-full border border-stone-200/90 p-1 text-stone-500 transition hover:bg-stone-100 hover:text-stone-800 dark:border-stone-700 dark:text-stone-400 dark:hover:bg-stone-800"
													>
														<ExternalLink class="h-2.5 w-2.5" />
													</a>
												{:else if ev.source}
													<span class="max-w-28 truncate rounded-full bg-sky-100/80 px-2 py-0.5 text-[10px] font-medium text-sky-900 dark:bg-sky-500/20 dark:text-sky-300">
														{ev.source}
													</span>
												{/if}
											</div>
										</div>
									{/each}
								</div>
							</div>
						{/if}

						<div class="grid gap-3 md:grid-cols-2">
							<!-- Open Tasks / Needs Attention -->
							{#if openTasks.length > 0}
								<div class="min-w-0 space-y-1.5">
									<div class="flex items-center justify-between">
										<span class="inline-flex items-center gap-1.5 text-xs font-semibold text-amber-900 dark:text-amber-300">
											<CheckCircle2 class="h-3.5 w-3.5" />
											<span>Needs Attention</span>
										</span>
										<a
											href="/tasks"
											class="text-[11px] font-medium text-amber-700 hover:underline dark:text-amber-400"
										>
											All tasks
										</a>
									</div>
									{#each openTasks.slice(0, briefingFocused ? 5 : 4) as task (task.id)}
										<div
											class="flex min-w-0 items-start justify-between gap-2 rounded-xl border border-stone-200/70 bg-white/80 px-2.5 py-2 dark:border-stone-800 dark:bg-stone-900/50"
										>
											<div class="flex min-w-0 items-start gap-2">
												<button
													type="button"
													disabled={busyActionId === task.id}
													onclick={() => completeTask(task)}
													aria-label="Mark done"
													class="mt-0.5 shrink-0 text-stone-400 transition hover:text-emerald-600 dark:hover:text-emerald-400"
												>
													<Circle class="h-4 w-4" />
												</button>
												<div class="min-w-0">
													<p class="truncate text-xs font-medium text-stone-900 dark:text-stone-100">
														{task.title}
													</p>
													<p class="truncate text-[11px] text-stone-500 dark:text-stone-400">
														{task.assignee}
														{#if task.due_at}
															• Due {formatShortDate(task.due_at)}
														{/if}
													</p>
												</div>
											</div>
											<button
												type="button"
												disabled={busyActionId === task.id}
												onclick={() => snoozeTask(task)}
												class="shrink-0 rounded-full border border-stone-200/90 px-2 py-0.5 text-[10px] font-medium text-stone-500 transition hover:bg-stone-100 dark:border-stone-700 dark:text-stone-400 dark:hover:bg-stone-800"
											>
												Snooze
											</button>
										</div>
									{/each}
								</div>
							{/if}

							<!-- Expiring Fridge / Pantry Items with 1-Tap Action Pills -->
							{#if expiringPantry.length > 0}
								<div class="min-w-0 space-y-1.5">
									<div class="flex items-center justify-between">
										<span class="inline-flex items-center gap-1.5 text-xs font-semibold text-emerald-800 dark:text-emerald-300">
											<UtensilsCrossed class="h-3.5 w-3.5" />
											<span>Eat Soon ({expiringPantry.length})</span>
										</span>
										<a
											href="/kitchen"
											class="text-[11px] font-medium text-emerald-700 hover:underline dark:text-emerald-400"
										>
											Kitchen
										</a>
									</div>
									{#each expiringPantry.slice(0, briefingFocused ? 4 : 3) as item (item.id)}
										<div
											class="min-w-0 space-y-1.5 rounded-xl border border-stone-200/70 bg-white/80 px-2.5 py-2 dark:border-stone-800 dark:bg-stone-900/50"
										>
											<div class="flex items-center justify-between gap-2">
												<p class="truncate text-xs font-medium text-stone-900 dark:text-stone-100">
													{item.name}
													<span class="font-normal text-stone-500 dark:text-stone-400">
														({item.location})
													</span>
												</p>
												<span
													class="shrink-0 rounded-full px-2 py-0.5 text-[10px] font-medium {(item.days_until_expiry ?? 99) <= 2
														? 'bg-red-100 text-red-800 dark:bg-red-500/20 dark:text-red-300'
														: 'bg-amber-100 text-amber-900 dark:bg-amber-500/20 dark:text-amber-300'}"
												>
													{expiryBadge(item.days_until_expiry)}
												</span>
											</div>
											<div class="flex flex-wrap gap-1.5">
												<button
													type="button"
													disabled={busyActionId === item.id}
													onclick={() => finishPantryItem(item, false)}
													class="inline-flex items-center gap-1 rounded-full border border-emerald-200 bg-emerald-50/80 px-2 py-0.5 text-[10px] font-medium text-emerald-900 transition hover:bg-emerald-100 dark:border-emerald-500/30 dark:bg-emerald-500/15 dark:text-emerald-200 dark:hover:bg-emerald-500/25"
												>
													<Check class="h-3 w-3" />
													<span>I finished it</span>
												</button>
												<button
													type="button"
													disabled={busyActionId === item.id}
													onclick={() => finishPantryItem(item, true)}
													class="inline-flex items-center gap-1 rounded-full border border-stone-200 bg-stone-50 px-2 py-0.5 text-[10px] font-medium text-stone-700 transition hover:bg-stone-100 dark:border-stone-700 dark:bg-stone-800 dark:text-stone-200 dark:hover:bg-stone-700"
												>
													<ShoppingCart class="h-3 w-3" />
													<span>Finished + Groceries</span>
												</button>
											</div>
										</div>
									{/each}
								</div>
							{/if}
						</div>

						{#if gmailSuggestions.length > 0}
							<div
								class="{calendarToday.length > 0 || openTasks.length > 0 || expiringPantry.length > 0
									? 'mt-3 border-t border-amber-200/70 pt-3 dark:border-amber-500/20'
									: ''} space-y-1.5"
							>
								<div class="flex items-center justify-between gap-2">
									<span class="inline-flex items-center gap-1.5 text-xs font-semibold text-amber-900 dark:text-amber-300">
										<Mail class="h-3.5 w-3.5" />
										<span>Suggested from Gmail ({gmailSuggestions.length})</span>
									</span>
									<a
										href="/vault?tab=inbox"
										class="text-[11px] font-medium text-amber-700 hover:underline dark:text-amber-400"
									>
										{gmailSuggestions.length > 2 ? `Review all (${gmailSuggestions.length}) →` : 'Open Inbox →'}
									</a>
								</div>
								<div class="grid gap-1.5 sm:grid-cols-2">
									{#each gmailSuggestions.slice(0, 2) as sug (sug.id)}
										{@const isBusy = busyActionId === `sug:${sug.id}`}
										<div class="flex min-w-0 items-start justify-between gap-2 rounded-xl border border-amber-200/80 bg-white/90 px-2.5 py-2 dark:border-amber-500/25 dark:bg-stone-900/60">
											<div class="min-w-0 flex-1">
												<button
													type="button"
													onclick={() => previewSuggestion(sug)}
													title="Preview email text in Krakari"
													class="block w-full truncate text-left text-xs font-medium text-stone-900 transition hover:text-amber-700 hover:underline dark:text-stone-100 dark:hover:text-amber-300"
												>
													{sug.subject}
												</button>
												<p class="truncate text-[11px] text-stone-500 dark:text-stone-400">
													{shortSender(sug.sender)}
													{#if sug.triage_reason}
														• {sug.triage_reason}
													{/if}
												</p>
												<div class="mt-1 flex flex-wrap items-center gap-1">
													{#if sug.triage_category && sug.triage_category !== 'other'}
														<span class="rounded-full bg-amber-100/90 px-1.5 py-0.5 text-[10px] font-medium capitalize text-amber-900 dark:bg-amber-500/20 dark:text-amber-300">
															{sug.triage_category}
														</span>
													{/if}
													{#if sug.account_label}
														<span class="max-w-36 truncate rounded-full bg-stone-100 px-1.5 py-0.5 text-[10px] text-stone-600 dark:bg-stone-800 dark:text-stone-400">
															{sug.account_label}
														</span>
													{/if}
												</div>
											</div>
											<div class="flex shrink-0 items-center gap-1">
												<button
													type="button"
													disabled={isBusy}
													onclick={() => saveGmailSuggestion(sug)}
													title="Save this email to Krakari Vault"
													class="inline-flex items-center gap-1 rounded-full bg-emerald-600 px-2 py-0.5 text-[10px] font-semibold text-white transition hover:bg-emerald-700 disabled:opacity-50"
												>
													<Check class="h-2.5 w-2.5" />
													<span>Save</span>
												</button>
												<button
													type="button"
													disabled={isBusy}
													onclick={() => dismissGmailSuggestion(sug)}
													title="Dismiss suggestion"
													aria-label={`Dismiss ${sug.subject}`}
													class="inline-flex items-center justify-center rounded-full border border-stone-200 p-1 text-stone-500 transition hover:bg-stone-100 hover:text-stone-800 disabled:opacity-50 dark:border-stone-700 dark:text-stone-400 dark:hover:bg-stone-800"
												>
													<X class="h-2.5 w-2.5" />
												</button>
											</div>
										</div>
									{/each}
								</div>
							</div>
						{/if}
					</div>
				{:else if !hasBriefingItems}
					<div
						class="flex items-center justify-between gap-3 rounded-2xl border bg-gradient-to-br from-emerald-50/60 via-white to-white px-4 py-3 shadow-2xs dark:from-emerald-950/20 dark:via-[#1d1d1b] dark:to-[#1d1d1b] {briefingFocused
							? 'border-emerald-300/90 ring-2 ring-emerald-200/60 dark:border-emerald-500/40 dark:ring-emerald-500/15'
							: 'border-emerald-200/70 dark:border-emerald-500/20'}"
					>
						<div class="flex items-center gap-2.5">
							<CheckCircle2 class="h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-400" />
							<p class="text-xs font-medium text-stone-700 dark:text-stone-200">
								All clear for today — no open tasks, expiring kitchen items, or urgent upcoming records.
							</p>
						</div>
						<a
							href="/tasks"
							class="shrink-0 text-[11px] font-medium text-emerald-700 hover:underline dark:text-emerald-400"
						>
							Add task
						</a>
					</div>
				{/if}

				<!-- Upcoming & Recent Grid -->
				{#if upcomingItems.length > 0 || insights.recent_events.length > 0}
					<div class="grid gap-3 md:grid-cols-2">
						<!-- Upcoming / Expiring Soon -->
						{#if upcomingItems.length > 0}
							<div
								class="min-w-0 rounded-2xl border border-stone-200/80 bg-white/90 p-3.5 shadow-2xs dark:border-stone-800 dark:bg-[#1d1d1b]"
							>
								<div class="mb-2 flex items-center gap-1.5 text-xs font-semibold text-amber-800 dark:text-amber-400">
									<BellRing class="h-3.5 w-3.5" />
									<span>Upcoming &amp; Expiring</span>
								</div>
								<div class="space-y-1.5">
									{#each upcomingItems.slice(0, briefingFocused ? 5 : 3) as item, idx (`${item.title}-${idx}`)}
										<button
											type="button"
											onclick={() => {
												if (item.document_id) {
													appState.openSourceDrawer(item.document_id);
												} else {
													onQuickAsk(`Tell me more about ${item.title}`);
												}
											}}
											class="flex w-full items-start justify-between gap-2 rounded-xl px-2.5 py-2 text-left transition hover:bg-stone-100/90 dark:hover:bg-stone-800/80"
										>
											<div class="min-w-0">
												<p class="truncate text-xs font-medium text-stone-900 dark:text-stone-100">
													{item.title}
												</p>
												<p class="truncate text-[11px] text-stone-500 dark:text-stone-400">
													{item.subtitle}
												</p>
											</div>
											{#if item.days_until !== null && item.days_until !== undefined}
												<span
													class="shrink-0 rounded-full px-2 py-0.5 text-[10px] font-medium {item.days_until <= 60
														? 'bg-amber-100 text-amber-900 dark:bg-amber-500/20 dark:text-amber-300'
														: 'bg-stone-100 text-stone-600 dark:bg-stone-800 dark:text-stone-300'}"
												>
													{formatRelativeDays(item.days_until)}
												</span>
											{/if}
										</button>
									{/each}
								</div>
							</div>
						{/if}

						<!-- Recent Activity -->
						{#if insights.recent_events.length > 0}
							<div
								class="min-w-0 rounded-2xl border border-stone-200/80 bg-white/90 p-3.5 shadow-2xs dark:border-stone-800 dark:bg-[#1d1d1b]"
							>
								<div class="mb-2 flex items-center gap-1.5 text-xs font-semibold text-stone-700 dark:text-stone-300">
									<Clock class="h-3.5 w-3.5 text-stone-500" />
									<span>Recent Household Activity</span>
								</div>
								<div class="space-y-1.5">
									{#each insights.recent_events.slice(0, 3) as ev (ev.id)}
										<button
											type="button"
											onclick={() => {
												if (ev.document_id) {
													appState.openSourceDrawer(ev.document_id);
												} else {
													onQuickAsk(`Tell me about ${ev.title} on ${ev.event_date}`);
												}
											}}
											class="flex w-full min-w-0 items-start justify-between gap-2 rounded-xl px-2.5 py-2 text-left transition hover:bg-stone-100/90 dark:hover:bg-stone-800/80"
										>
											<div class="min-w-0">
												<div class="flex items-center gap-1.5">
													<p class="truncate text-xs font-medium text-stone-900 dark:text-stone-100">
														{ev.title}
													</p>
													{#if ev.visibility === 'private'}
														<span
															class="inline-flex shrink-0 items-center gap-0.5 rounded-full bg-stone-100 px-1.5 py-0.5 text-[10px] font-medium text-stone-600 dark:bg-stone-800 dark:text-stone-300"
															title="Private record — visible only to you"
														>
															<Lock class="h-2.5 w-2.5" />
															<span>Private</span>
														</span>
													{/if}
												</div>
												<p class="truncate text-[11px] text-stone-500 dark:text-stone-400">
													{ev.provider_or_location || formatCategoryLabel(ev.category)}
													{#if ev.people?.length}
														• {ev.people.join(', ')}
													{/if}
												</p>
											</div>
											<span
												class="inline-flex shrink-0 items-center gap-1 text-[11px] text-stone-500 dark:text-stone-400"
											>
												<Calendar class="h-3 w-3 opacity-70" />
												{formatShortDate(ev.event_date)}
											</span>
										</button>
									{/each}
								</div>
							</div>
						{/if}
					</div>
				{/if}

				<!-- Quick Ask Starter Chips -->
				{#if insights.suggested_prompts.length > 0}
					<div class="flex flex-wrap gap-2">
						{#each insights.suggested_prompts as chip (chip.label)}
							<button
								type="button"
								onclick={() => onQuickAsk(chip.prompt)}
								class="inline-flex items-center gap-1.5 rounded-full border border-stone-200/90 bg-white px-3 py-1.5 text-xs font-medium text-stone-700 shadow-2xs transition hover:border-amber-400/80 hover:bg-amber-50/70 hover:text-amber-950 active:scale-[0.99] dark:border-stone-700/80 dark:bg-[#1d1d1b] dark:text-stone-200 dark:hover:border-amber-500/60 dark:hover:bg-amber-500/10"
							>
								<Sparkles class="h-3 w-3 text-amber-600 dark:text-amber-400" />
								<span>{chip.label}</span>
							</button>
						{/each}
					</div>
				{/if}
			</div>
		{/if}
	{/if}
</section>

<EmailReaderDrawer event={activeEmailEvent} onClose={() => (activeEmailEvent = null)} />
