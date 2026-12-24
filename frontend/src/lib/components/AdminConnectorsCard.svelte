<script lang="ts">
	import { Check, Link2, Loader2, RefreshCw, ShieldCheck, Unplug } from 'lucide-svelte';
	import { api } from '$lib/api/client';

	interface AdminConnectorRow {
		username: string;
		provider: string;
		status: string;
		connected: boolean;
		account_email: string | null;
		account_name: string | null;
		scopes: string[];
		config?: Record<string, unknown>;
		sync_cursor?: {
			history_id?: string;
			last_synced_at?: string;
			daily_ingest_count?: number;
			last_error?: string | null;
		};
		expires_at?: string | null;
		updated_at: string | null;
	}

	let rows = $state<AdminConnectorRow[]>([]);
	let loading = $state(true);
	let busyKey = $state<string | null>(null);
	let toast = $state<string | null>(null);
	let errorMsg = $state<string | null>(null);

	function flash(msg: string) {
		toast = msg;
		setTimeout(() => {
			if (toast === msg) toast = null;
		}, 4000);
	}

	async function loadAll() {
		loading = true;
		errorMsg = null;
		try {
			rows = await api.listAdminConnectors();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to load household connections';
		} finally {
			loading = false;
		}
	}

	async function handleTest(row: AdminConnectorRow) {
		const key = `${row.username}:${row.provider}`;
		busyKey = key;
		errorMsg = null;
		try {
			const res = await api.testAdminConnector(row.username, row.provider);
			if (res.ok) {
				flash(`${row.username} (${row.provider}): OK — ${res.calendar_summary || res.account_email || 'healthy'}`);
			} else {
				errorMsg = `${row.username} (${row.provider}): ${res.error || 'health check failed'}`;
			}
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Health check failed';
		} finally {
			busyKey = null;
		}
	}

	async function handleDisconnect(row: AdminConnectorRow) {
		const key = `${row.username}:${row.provider}`;
		busyKey = key;
		errorMsg = null;
		try {
			await api.disconnectAdminConnector(row.username, row.provider);
			flash(`Disconnected ${row.username}'s ${row.provider} connector`);
			await loadAll();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to disconnect';
		} finally {
			busyKey = null;
		}
	}

	$effect(() => {
		loadAll();
	});
</script>

<section class="space-y-3 rounded-2xl border border-stone-200/80 bg-white p-4 shadow-2xs dark:border-stone-800 dark:bg-[#1d1d1b]">
	<div class="flex flex-wrap items-center justify-between gap-2">
		<div>
			<div class="flex items-center gap-2">
				<Link2 class="h-4 w-4 text-amber-600 dark:text-amber-400" />
				<h2 class="text-sm font-semibold text-stone-900 dark:text-stone-100">
					All Connected Accounts (Metadata Health)
				</h2>
			</div>
			<p class="mt-0.5 text-xs text-stone-500 dark:text-stone-400">
				Shows connection status, email, sync cursor &amp; health checks across all members. OAuth tokens and email contents are never exposed here.
			</p>
		</div>
		<div class="flex items-center gap-2">
			{#if toast}
				<span class="inline-flex items-center gap-1 rounded-full bg-emerald-100 px-2.5 py-0.5 text-[11px] font-medium text-emerald-900 dark:bg-emerald-500/20 dark:text-emerald-300">
					<Check class="h-3 w-3" />
					{toast}
				</span>
			{/if}
			<button
				type="button"
				onclick={loadAll}
				class="inline-flex items-center gap-1 rounded-lg border border-stone-200 bg-white px-2.5 py-1 text-[11px] font-medium text-stone-700 hover:bg-stone-100 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
			>
				<RefreshCw class="h-3 w-3" />
				<span>Refresh</span>
			</button>
		</div>
	</div>

	{#if errorMsg}
		<div class="rounded-xl border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800 dark:border-red-900/50 dark:bg-red-950/40 dark:text-red-300">
			{errorMsg}
		</div>
	{/if}

	{#if loading}
		<div class="h-16 animate-pulse rounded-xl bg-stone-100 dark:bg-stone-800/60"></div>
	{:else if rows.length === 0}
		<p class="text-xs text-stone-500 dark:text-stone-400">
			No household members have connected external accounts yet.
		</p>
	{:else}
		<div class="space-y-2">
			{#each rows as row (`${row.username}:${row.provider}`)}
				{@const key = `${row.username}:${row.provider}`}
				<div class="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-stone-200/70 bg-stone-50/60 px-3 py-2.5 dark:border-stone-800 dark:bg-stone-900/40">
					<div class="min-w-0 flex-1 space-y-0.5">
						<div class="flex flex-wrap items-center gap-2">
							<span class="text-sm font-medium text-stone-900 dark:text-stone-100">{row.username}</span>
							<span class="rounded-full bg-stone-200/80 px-2 py-0.5 text-[10px] font-semibold uppercase text-stone-700 dark:bg-stone-800 dark:text-stone-300">
								{row.provider}
							</span>
							<span class="rounded-full px-2 py-0.5 text-[10px] font-semibold {row.connected
								? 'bg-emerald-100 text-emerald-800 dark:bg-emerald-500/20 dark:text-emerald-300'
								: 'bg-amber-100 text-amber-900 dark:bg-amber-500/20 dark:text-amber-300'}">
								{row.status}
							</span>
						</div>
						<p class="text-[11px] text-stone-500 dark:text-stone-400">
							{row.account_email || 'No email'} · Sync: {row.config?.sync_enabled ? 'ON' : 'OFF'}
							{#if row.sync_cursor?.last_error}
								· <span class="text-amber-700 dark:text-amber-400">{row.sync_cursor.last_error}</span>
							{/if}
						</p>
					</div>
					<div class="flex items-center gap-1.5">
						<button
							type="button"
							disabled={busyKey === key}
							onclick={() => handleTest(row)}
							class="inline-flex items-center gap-1 rounded-lg border border-stone-200 bg-white px-2.5 py-1 text-[11px] font-medium text-stone-700 hover:bg-stone-100 disabled:opacity-60 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
						>
							{#if busyKey === key}
								<Loader2 class="h-3 w-3 animate-spin" />
							{:else}
								<ShieldCheck class="h-3 w-3" />
							{/if}
							<span>Test</span>
						</button>
						<button
							type="button"
							disabled={busyKey === key}
							onclick={() => handleDisconnect(row)}
							class="inline-flex items-center gap-1 rounded-lg border border-red-200 bg-white px-2.5 py-1 text-[11px] font-medium text-red-700 hover:bg-red-50 disabled:opacity-60 dark:border-red-900/50 dark:bg-stone-900 dark:text-red-400"
						>
							<Unplug class="h-3 w-3" />
							<span>Disconnect</span>
						</button>
					</div>
				</div>
			{/each}
		</div>
	{/if}
</section>
