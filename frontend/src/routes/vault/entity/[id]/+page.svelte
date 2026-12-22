<script lang="ts">
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import {
		ArrowLeft,
		Building2,
		Calendar,
		Car,
		Check,
		CheckCircle2,
		Clock,
		FileBadge,
		FileText,
		Home,
		Loader2,
		MapPin,
		PawPrint,
		Plus,
		ShoppingCart,
		Sparkles,
		Star,
		User
	} from 'lucide-svelte';
	import { api } from '$lib/api/client';
	import type { EntityDossier, EntityType, TaskItem } from '$lib/api/types';
	import { toastStore } from '$lib/stores/toast.svelte';
	import { appState } from '$lib/stores/user.svelte';
	import { formatShortDate } from '$lib/utils/markdown';

	let entityId = $derived(page.params.id ?? '');
	let dossier = $state<EntityDossier | null>(null);
	let loading = $state(true);
	let errorMsg = $state<string | null>(null);
	let historyTab = $state<'timeline' | 'docs'>('timeline');
	let busyTaskId = $state<string | null>(null);

	// Inline quick-add vital fact
	let addingFact = $state(false);
	let newFactKey = $state('');
	let newFactVal = $state('');
	let savingFact = $state(false);

	// Scoped quick ask
	let quickPrompt = $state('');
	let asking = $state(false);

	async function loadDossier() {
		if (!entityId) return;
		loading = true;
		errorMsg = null;
		try {
			dossier = await api.getEntityDossier(entityId);
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to load context dossier';
		} finally {
			loading = false;
		}
	}

	$effect(() => {
		void entityId;
		void appState.currentUser;
		void appState.recordsVersion;
		loadDossier();
	});

	function entityIcon(type?: EntityType) {
		switch (type) {
			case 'person':
				return User;
			case 'pet':
				return PawPrint;
			case 'vehicle':
				return Car;
			case 'asset':
				return Home;
			case 'provider':
				return Building2;
			case 'policy':
				return FileBadge;
			case 'place':
				return MapPin;
			default:
				return Sparkles;
		}
	}

	async function handleAddFact(e: Event) {
		e.preventDefault();
		if (!dossier || !newFactKey.trim() || !newFactVal.trim() || savingFact) return;
		savingFact = true;
		try {
			const nextAttrs = {
				...(dossier.entity.attributes || {}),
				[newFactKey.trim()]: newFactVal.trim()
			};
			const updated = await api.updateEntity(dossier.entity.id, { attributes: nextAttrs });
			dossier = { ...dossier, entity: updated };
			newFactKey = '';
			newFactVal = '';
			addingFact = false;
			appState.refreshEntities();
			toastStore.success('Pinned vital fact');
		} catch (err) {
			toastStore.error(err instanceof Error ? err.message : 'Failed to save fact');
		} finally {
			savingFact = false;
		}
	}

	async function completeTask(task: TaskItem) {
		if (!dossier || busyTaskId) return;
		busyTaskId = task.id;
		try {
			await api.updateTask(task.id, { status: 'done' });
			dossier = { ...dossier, tasks: dossier.tasks.filter((t) => t.id !== task.id) };
			toastStore.success(`Completed "${task.title}"`);
		} catch (err) {
			toastStore.error(err instanceof Error ? err.message : 'Failed to complete task');
		} finally {
			busyTaskId = null;
		}
	}

	async function checkListItem(itemId: string, name: string) {
		if (!dossier) return;
		try {
			await api.updateListItem(itemId, { checked: true });
			dossier = {
				...dossier,
				list_items: dossier.list_items.filter((i) => i.id !== itemId)
			};
			toastStore.success(`Checked off "${name}"`);
		} catch (err) {
			toastStore.error(err instanceof Error ? err.message : 'Failed to update list item');
		}
	}

	async function handleScopedAsk(e: Event) {
		e.preventDefault();
		if (!dossier || !quickPrompt.trim() || asking) return;
		asking = true;
		const q = quickPrompt.trim();
		quickPrompt = '';
		try {
			const entName = dossier.entity.canonical_name;
			const thread = await api.createThread({
				title: `${entName}: ${q.slice(0, 42)}`,
				tuning_context: { focus_entities: [entName] }
			});
			const turn = await api.sendThreadMessage(thread.id, q, { focus_entities: [entName] });
			appState.upsertThreadInList(turn.thread);
			await goto(`/chat/${turn.thread.id}`);
		} catch (err) {
			toastStore.error(err instanceof Error ? err.message : 'Failed to ask about context');
			quickPrompt = q;
		} finally {
			asking = false;
		}
	}

	let attrEntries = $derived(
		Object.entries(dossier?.entity.attributes || {}).filter(
			([, v]) => v !== null && v !== undefined && String(v).trim() !== ''
		)
	);
</script>

<div class="flex-1 overflow-y-auto px-4 pt-4 pb-8 md:px-8">
	<div class="mx-auto max-w-4xl space-y-5">
		<!-- Top Back Bar -->
		<div class="flex items-center justify-between gap-2">
			<a
				href="/vault"
				class="inline-flex items-center gap-1.5 rounded-full border border-stone-200 bg-white px-3 py-1.5 text-xs font-medium text-stone-700 transition hover:bg-stone-100 dark:border-stone-800 dark:bg-[#1d1d1b] dark:text-stone-300 dark:hover:bg-stone-800"
			>
				<ArrowLeft class="h-3.5 w-3.5" />
				<span>Vault</span>
			</a>
			{#if dossier}
				<span class="rounded-full bg-stone-100 px-2.5 py-1 text-[11px] font-medium capitalize text-stone-600 dark:bg-stone-800 dark:text-stone-300">
					{dossier.entity.entity_type} Dossier
				</span>
			{/if}
		</div>

		{#if loading}
			<div class="flex items-center justify-center py-16 text-sm text-stone-500">
				<Loader2 class="mr-2 h-4 w-4 animate-spin text-amber-600" />
				Loading context dossier…
			</div>
		{:else if errorMsg || !dossier}
			<div class="rounded-2xl border border-red-200 bg-red-50 p-4 text-sm text-red-800 dark:border-red-900/50 dark:bg-red-950/30 dark:text-red-300">
				{errorMsg || 'Context not found.'}
			</div>
		{:else}
			{@const Icon = entityIcon(dossier.entity.entity_type)}

			<!-- Hero Identity + Pinned Vital Facts -->
			<section class="rounded-3xl border border-stone-200/90 bg-white p-5 shadow-2xs dark:border-stone-800 dark:bg-[#1d1d1b]">
				<div class="flex items-start justify-between gap-3">
					<div class="flex items-start gap-3">
						<span class="flex h-11 w-11 shrink-0 items-center justify-center rounded-2xl bg-amber-100 text-amber-800 dark:bg-amber-500/20 dark:text-amber-300">
							<Icon class="h-5 w-5" />
						</span>
						<div>
							<div class="flex items-center gap-2">
								<h1 class="text-xl font-semibold tracking-tight text-stone-900 dark:text-stone-100">
									{dossier.entity.canonical_name}
								</h1>
								{#if dossier.entity.is_core}
									<Star class="h-4 w-4 fill-amber-500 text-amber-500" />
								{/if}
							</div>
							{#if dossier.entity.description}
								<p class="mt-0.5 text-sm text-stone-600 dark:text-stone-400">
									{dossier.entity.description}
								</p>
							{/if}
						</div>
					</div>
					<button
						type="button"
						onclick={() => (addingFact = !addingFact)}
						class="inline-flex shrink-0 items-center gap-1 rounded-full border border-stone-200 px-2.5 py-1 text-xs font-medium text-stone-700 transition hover:bg-stone-100 dark:border-stone-700 dark:text-stone-300 dark:hover:bg-stone-800"
					>
						<Plus class="h-3.5 w-3.5" />
						<span>Pin Fact</span>
					</button>
				</div>

				{#if addingFact}
					<form onsubmit={handleAddFact} class="mt-4 flex flex-wrap items-center gap-2 rounded-2xl bg-stone-50 p-3 dark:bg-stone-900/70">
						<input
							type="text"
							bind:value={newFactKey}
							placeholder="Label (e.g. Weight, VIN, Policy #)"
							required
							class="min-w-32 flex-1 rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-xs outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
						/>
						<input
							type="text"
							bind:value={newFactVal}
							placeholder="Value (e.g. 67.4 lbs, 0W-16)"
							required
							class="min-w-40 flex-1 rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-xs outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
						/>
						<button
							type="submit"
							disabled={savingFact}
							class="rounded-lg bg-stone-900 px-3 py-1.5 text-xs font-medium text-white dark:bg-amber-600 dark:text-stone-950"
						>
							{savingFact ? 'Saving…' : 'Save'}
						</button>
					</form>
				{/if}

				{#if attrEntries.length > 0}
					<div class="mt-4 grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
						{#each attrEntries as [k, v] (k)}
							<div class="rounded-xl border border-stone-200/70 bg-[#faf8f5] px-3 py-2 dark:border-stone-800 dark:bg-stone-900/60">
								<div class="text-[10px] font-semibold uppercase tracking-wide text-stone-400">
									{k.replace(/_/g, ' ')}
								</div>
								<div class="mt-0.5 text-sm font-medium text-stone-900 dark:text-stone-100">
									{String(v)}
								</div>
							</div>
						{/each}
					</div>
				{/if}

				<!-- Context-Scoped Quick Ask Bar -->
				<form onsubmit={handleScopedAsk} class="mt-4 flex items-center gap-2">
					<div class="relative flex-1">
						<Sparkles class="pointer-events-none absolute top-1/2 left-3 h-3.5 w-3.5 -translate-y-1/2 text-amber-600" />
						<input
							type="text"
							bind:value={quickPrompt}
							placeholder={`Ask anything about ${dossier.entity.canonical_name}…`}
							class="w-full rounded-xl border border-stone-200 bg-[#faf8f5] py-2 pr-3 pl-8 text-xs text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
						/>
					</div>
					<button
						type="submit"
						disabled={asking || !quickPrompt.trim()}
						class="inline-flex shrink-0 items-center gap-1 rounded-xl bg-stone-900 px-3.5 py-2 text-xs font-medium text-white disabled:opacity-40 dark:bg-amber-600 dark:text-stone-950"
					>
						{#if asking}
							<Loader2 class="h-3.5 w-3.5 animate-spin" />
						{:else}
							<span>Ask</span>
						{/if}
					</button>
				</form>
			</section>

			<!-- Active Tasks & Linked List Items (2-col on desktop, stacked on mobile) -->
			{#if dossier.tasks.length > 0 || dossier.list_items.length > 0}
				<div class="grid gap-4 md:grid-cols-2">
					{#if dossier.tasks.length > 0}
						<section class="space-y-2.5 rounded-2xl border border-stone-200/90 bg-white p-4 dark:border-stone-800 dark:bg-[#1d1d1b]">
							<h2 class="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-amber-700 dark:text-amber-400">
								<CheckCircle2 class="h-3.5 w-3.5" />
								<span>Open Tasks &amp; Deadlines ({dossier.tasks.length})</span>
							</h2>
							<div class="space-y-2">
								{#each dossier.tasks as task (task.id)}
									<div class="flex items-start justify-between gap-2 rounded-xl bg-[#faf8f5] p-2.5 dark:bg-stone-900/60">
										<div class="min-w-0">
											<div class="text-sm font-medium text-stone-900 dark:text-stone-100">
												{task.title}
											</div>
											{#if task.due_at}
												<div class="mt-0.5 flex items-center gap-1 text-[11px] text-amber-700 dark:text-amber-400">
													<Clock class="h-3 w-3" />
													<span>Due {formatShortDate(task.due_at)}</span>
												</div>
											{/if}
										</div>
										<button
											type="button"
											disabled={busyTaskId === task.id}
											onclick={() => completeTask(task)}
											class="shrink-0 rounded-lg border border-stone-200 bg-white px-2 py-1 text-[11px] font-medium text-stone-700 hover:bg-emerald-50 hover:text-emerald-800 dark:border-stone-700 dark:bg-stone-800 dark:text-stone-200"
										>
											Done
										</button>
									</div>
								{/each}
							</div>
						</section>
					{/if}

					{#if dossier.list_items.length > 0}
						<section class="space-y-2.5 rounded-2xl border border-stone-200/90 bg-white p-4 dark:border-stone-800 dark:bg-[#1d1d1b]">
							<h2 class="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-emerald-700 dark:text-emerald-400">
								<ShoppingCart class="h-3.5 w-3.5" />
								<span>To Buy / Linked List Items ({dossier.list_items.length})</span>
							</h2>
							<div class="space-y-1.5">
								{#each dossier.list_items as item (item.id)}
									<button
										type="button"
										onclick={() => checkListItem(item.id, item.name)}
										class="flex w-full items-center justify-between gap-2 rounded-xl bg-[#faf8f5] px-3 py-2 text-left transition hover:bg-stone-100 dark:bg-stone-900/60 dark:hover:bg-stone-800"
									>
										<div class="min-w-0">
											<div class="text-sm font-medium text-stone-900 dark:text-stone-100">
												{item.name}
											</div>
											{#if item.list_name}
												<div class="text-[11px] text-stone-500">{item.list_name}</div>
											{/if}
										</div>
										<span class="flex h-5 w-5 shrink-0 items-center justify-center rounded-md border border-stone-300 text-stone-400 dark:border-stone-600">
											<Check class="h-3 w-3 opacity-0 hover:opacity-100" />
										</span>
									</button>
								{/each}
							</div>
						</section>
					{/if}
				</div>
			{/if}

			<!-- Timeline & Documents History -->
			<section class="space-y-3">
				<div class="inline-flex rounded-full border border-stone-200 bg-stone-100/90 p-0.5 text-xs font-medium dark:border-stone-800 dark:bg-stone-900">
					<button
						type="button"
						onclick={() => (historyTab = 'timeline')}
						class="rounded-full px-3.5 py-1.5 transition {historyTab === 'timeline'
							? 'bg-white text-stone-950 shadow-2xs dark:bg-stone-800 dark:text-stone-100'
							: 'text-stone-600 dark:text-stone-400'}"
					>
						History ({dossier.events.length})
					</button>
					<button
						type="button"
						onclick={() => (historyTab = 'docs')}
						class="rounded-full px-3.5 py-1.5 transition {historyTab === 'docs'
							? 'bg-white text-stone-950 shadow-2xs dark:bg-stone-800 dark:text-stone-100'
							: 'text-stone-600 dark:text-stone-400'}"
					>
						Records &amp; PDFs ({dossier.documents.length})
					</button>
				</div>

				{#if historyTab === 'timeline'}
					{#if dossier.events.length === 0}
						<p class="rounded-2xl border border-dashed border-stone-300 p-6 text-center text-xs text-stone-500 dark:border-stone-800">
							No timeline events recorded for {dossier.entity.canonical_name} yet.
						</p>
					{:else}
						<div class="space-y-2">
							{#each dossier.events as ev (ev.id)}
								<button
									type="button"
									onclick={() => ev.document_id && appState.openSourceDrawer(ev.document_id)}
									class="flex w-full items-start justify-between gap-3 rounded-2xl border border-stone-200/80 bg-white p-3.5 text-left transition hover:border-amber-400/70 dark:border-stone-800 dark:bg-[#1d1d1b]"
								>
									<div class="min-w-0 space-y-0.5">
										<div class="flex items-center gap-1.5 text-[11px] font-medium text-amber-700 dark:text-amber-400">
											<Calendar class="h-3 w-3" />
											<span>{formatShortDate(ev.event_date)}</span>
											{#if ev.provider_or_location}
												<span class="text-stone-400">· {ev.provider_or_location}</span>
											{/if}
										</div>
										<div class="text-sm font-semibold text-stone-900 dark:text-stone-100">
											{ev.title}
										</div>
										{#if ev.details}
											<p class="line-clamp-2 text-xs text-stone-600 dark:text-stone-400">
												{ev.details}
											</p>
										{/if}
									</div>
									<FileText class="mt-0.5 h-4 w-4 shrink-0 text-stone-400" />
								</button>
							{/each}
						</div>
					{/if}
				{:else if dossier.documents.length === 0}
					<p class="rounded-2xl border border-dashed border-stone-300 p-6 text-center text-xs text-stone-500 dark:border-stone-800">
						No documents linked to {dossier.entity.canonical_name} yet.
					</p>
				{:else}
					<div class="grid gap-2.5 sm:grid-cols-2">
						{#each dossier.documents as doc (doc.id)}
							<button
								type="button"
								onclick={() => appState.openSourceDrawer(doc.id)}
								class="flex flex-col gap-1 rounded-2xl border border-stone-200/80 bg-white p-3.5 text-left transition hover:border-amber-400/70 dark:border-stone-800 dark:bg-[#1d1d1b]"
							>
								<div class="flex items-center justify-between text-[11px] text-stone-500">
									<span class="capitalize">{doc.category || 'general'}</span>
									<span>{formatShortDate(doc.doc_date || doc.ingested_at)}</span>
								</div>
								<div class="line-clamp-1 text-sm font-semibold text-stone-900 dark:text-stone-100">
									{doc.title || 'Untitled'}
								</div>
								{#if doc.summary}
									<p class="line-clamp-2 text-xs text-stone-600 dark:text-stone-400">
										{doc.summary}
									</p>
								{/if}
							</button>
						{/each}
					</div>
				{/if}
			</section>
		{/if}
	</div>
</div>
