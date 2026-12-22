<script lang="ts">
	import {
		AlertTriangle,
		CheckCircle2,
		ExternalLink,
		Loader2,
		Lock,
		RefreshCw,
		UploadCloud,
		X
	} from 'lucide-svelte';
	import { api } from '$lib/api/client';
	import type { QueueActivityItem } from '$lib/api/types';
	import { appState } from '$lib/stores/user.svelte';

	let open = $state(false);
	let retryingId = $state<string | null>(null);

	let activeCount = $derived(appState.activeUploads.length);
	let failedCount = $derived(appState.recentUploads.filter((r) => r.status === 'failed').length);
	let hasAny = $derived(activeCount > 0 || appState.recentUploads.length > 0);

	let primaryPercent = $derived.by(() => {
		const first = appState.activeUploads[0];
		if (!first?.progress_detail) return null;
		const det = first.progress_detail;
		if (typeof det.percent === 'number') return Math.max(0, Math.min(100, det.percent));
		if (typeof det.done === 'number' && typeof det.total === 'number' && det.total > 0) {
			return Math.max(0, Math.min(100, Math.round((det.done * 100) / det.total)));
		}
		return null;
	});

	function itemPercent(item: QueueActivityItem): number | null {
		const det = item.progress_detail;
		if (!det) return null;
		if (typeof det.percent === 'number') return Math.max(0, Math.min(100, det.percent));
		if (typeof det.done === 'number' && typeof det.total === 'number' && det.total > 0) {
			return Math.max(0, Math.min(100, Math.round((det.done * 100) / det.total)));
		}
		return null;
	}

	function itemMessage(item: QueueActivityItem): string {
		if (item.status === 'failed') {
			return item.error_message || 'Processing failed';
		}
		if (item.status === 'processed') {
			return 'Ready & searchable';
		}
		return (
			item.progress_detail?.message ||
			(item.status === 'queued' ? 'Queued for processing…' : 'Processing in background…')
		);
	}

	function openItem(item: QueueActivityItem) {
		open = false;
		appState.openSourceDrawer(item.id);
	}

	async function handleRetry(item: QueueActivityItem, e: MouseEvent) {
		e.stopPropagation();
		if (retryingId) return;
		retryingId = item.id;
		try {
			await api.retryDocument(item.id);
			await appState.refreshUploadActivity();
		} catch (err) {
			console.error('Retry failed', err);
		} finally {
			retryingId = null;
		}
	}
</script>

{#if hasAny}
	<div class="relative">
		<button
			type="button"
			onclick={() => {
				open = !open;
				if (open) void appState.refreshUploadActivity();
			}}
			aria-label="Upload activity"
			aria-expanded={open}
			class="inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs font-medium transition active:scale-95 {activeCount > 0
				? 'border-amber-300 bg-amber-50 text-amber-900 hover:bg-amber-100/80 dark:border-amber-500/40 dark:bg-amber-500/15 dark:text-amber-300'
				: failedCount > 0
					? 'border-red-300 bg-red-50 text-red-800 hover:bg-red-100/80 dark:border-red-500/40 dark:bg-red-950/50 dark:text-red-300'
					: 'border-stone-200/90 bg-white text-stone-600 hover:bg-stone-100 dark:border-stone-700/80 dark:bg-stone-900 dark:text-stone-300 dark:hover:bg-stone-800'}"
		>
			{#if activeCount > 0}
				<Loader2 class="h-3.5 w-3.5 animate-spin text-amber-600 dark:text-amber-400" />
				<span class="hidden sm:inline">
					Processing {activeCount}{primaryPercent !== null ? ` (${primaryPercent}%)` : ''}
				</span>
				<span class="sm:hidden">{activeCount}</span>
			{:else if failedCount > 0}
				<AlertTriangle class="h-3.5 w-3.5 text-red-600 dark:text-red-400" />
				<span class="hidden sm:inline">{failedCount} failed</span>
			{:else}
				<UploadCloud class="h-3.5 w-3.5 text-emerald-600 dark:text-emerald-400" />
				<span class="hidden sm:inline">Uploads</span>
			{/if}
		</button>

		{#if open}
			<button
				type="button"
				aria-label="Close upload activity"
				onclick={() => (open = false)}
				class="fixed inset-0 z-40 cursor-default"
			></button>

			<div
				class="fixed inset-x-3 top-14 z-50 overflow-hidden rounded-2xl border border-stone-200/90 bg-white shadow-2xl sm:absolute sm:inset-x-auto sm:top-full sm:right-0 sm:mt-2 sm:w-96 dark:border-stone-700/80 dark:bg-[#1e1e1c]"
			>
				<div class="flex items-center justify-between border-b border-stone-100 px-4 py-2.5 dark:border-stone-800">
					<span class="text-xs font-semibold tracking-wider text-stone-500 uppercase dark:text-stone-400">
						Upload Activity
					</span>
					<button
						type="button"
						onclick={() => (open = false)}
						aria-label="Close"
						class="rounded-lg p-1 text-stone-400 hover:bg-stone-100 hover:text-stone-700 dark:hover:bg-stone-800 dark:hover:text-stone-200"
					>
						<X class="h-4 w-4" />
					</button>
				</div>

				<div class="max-h-96 divide-y divide-stone-100 overflow-y-auto dark:divide-stone-800/80">
					{#if appState.activeUploads.length > 0}
						<div class="space-y-2.5 p-3">
							<p class="px-1 text-[11px] font-semibold tracking-wider text-amber-800/80 uppercase dark:text-amber-400/80">
								In Progress ({appState.activeUploads.length})
							</p>
							{#each appState.activeUploads as item (item.id)}
								{@const pct = itemPercent(item)}
								<button
									type="button"
									onclick={() => openItem(item)}
									class="block w-full rounded-xl border border-amber-200/80 bg-amber-50/40 p-3 text-left transition hover:border-amber-300 dark:border-amber-500/25 dark:bg-amber-500/10"
								>
									<div class="flex items-center justify-between gap-2">
										<div class="flex min-w-0 items-center gap-1.5">
											<Loader2 class="h-3.5 w-3.5 shrink-0 animate-spin text-amber-600 dark:text-amber-400" />
											<span class="truncate text-xs font-semibold text-stone-900 dark:text-stone-100">
												{item.title || item.original_filename || 'Uploaded file'}
											</span>
										</div>
										{#if item.visibility === 'private'}
											<span class="inline-flex shrink-0 items-center gap-0.5 rounded-full bg-stone-200/80 px-1.5 py-0.5 text-[10px] font-medium text-stone-700 dark:bg-stone-800 dark:text-stone-300">
												<Lock class="h-2.5 w-2.5" />
												<span>Private</span>
											</span>
										{/if}
									</div>
									<p class="mt-1 truncate text-[11px] text-amber-900/80 dark:text-amber-300/90">
										{itemMessage(item)}
									</p>
									{#if pct !== null}
										<div class="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-amber-200/70 dark:bg-amber-950/80">
											<div
												class="h-full rounded-full bg-amber-600 transition-all duration-500 dark:bg-amber-400"
												style={`width: ${pct}%`}
											></div>
										</div>
									{/if}
								</button>
							{/each}
						</div>
					{/if}

					{#if appState.recentUploads.length > 0}
						<div class="space-y-1.5 p-3">
							<p class="px-1 text-[11px] font-semibold tracking-wider text-stone-400 uppercase">
								Recent (24h)
							</p>
							{#each appState.recentUploads as item (item.id)}
								<div
									class="flex items-center justify-between gap-2 rounded-xl px-2.5 py-2 transition hover:bg-stone-100/80 dark:hover:bg-stone-800/60"
								>
									<button
										type="button"
										onclick={() => openItem(item)}
										class="flex min-w-0 flex-1 items-start gap-2 text-left"
									>
										{#if item.status === 'failed'}
											<AlertTriangle class="mt-0.5 h-3.5 w-3.5 shrink-0 text-red-600 dark:text-red-400" />
										{:else}
											<CheckCircle2 class="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-600 dark:text-emerald-400" />
										{/if}
										<div class="min-w-0 flex-1">
											<div class="flex items-center gap-1.5">
												<span class="truncate text-xs font-medium text-stone-900 dark:text-stone-100">
													{item.title || item.original_filename || 'Untitled upload'}
												</span>
												{#if item.visibility === 'private'}
													<Lock class="h-2.5 w-2.5 shrink-0 text-stone-400" />
												{/if}
											</div>
											<p
												class="truncate text-[11px] {item.status === 'failed'
													? 'text-red-600 dark:text-red-400'
													: 'text-stone-500 dark:text-stone-400'}"
											>
												{itemMessage(item)}
											</p>
										</div>
									</button>

									{#if item.status === 'failed'}
										<button
											type="button"
											disabled={retryingId === item.id}
											onclick={(e) => handleRetry(item, e)}
											class="inline-flex shrink-0 items-center gap-1 rounded-lg border border-stone-200 bg-white px-2 py-1 text-[11px] font-medium text-stone-700 hover:bg-stone-100 disabled:opacity-40 dark:border-stone-700 dark:bg-stone-800 dark:text-stone-200"
										>
											<RefreshCw class="h-3 w-3 {retryingId === item.id ? 'animate-spin' : ''}" />
											<span>Retry</span>
										</button>
									{:else}
										<button
											type="button"
											onclick={() => openItem(item)}
											title="Open record"
											class="shrink-0 rounded-lg p-1 text-stone-400 hover:bg-stone-200/70 hover:text-stone-700 dark:hover:bg-stone-700"
										>
											<ExternalLink class="h-3.5 w-3.5" />
										</button>
									{/if}
								</div>
							{/each}
						</div>
					{/if}
				</div>
			</div>
		{/if}
	</div>
{/if}
