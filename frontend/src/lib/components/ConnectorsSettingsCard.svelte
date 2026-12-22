<script lang="ts">
	import { browser } from '$app/environment';
	import { page } from '$app/state';
	import { Check, ExternalLink, Link2, Loader2, RefreshCw, Unplug } from 'lucide-svelte';
	import { api } from '$lib/api/client';
	import { appState } from '$lib/stores/user.svelte';

	interface ConnectorItem {
		provider: string;
		display_name: string;
		description: string;
		capabilities: string[];
		configured: boolean;
		callback_url: string;
		status: string;
		connected: boolean;
		account_email: string | null;
		account_name: string | null;
		scopes: string[];
		updated_at: string | null;
	}

	let connectors = $state<ConnectorItem[]>([]);
	let loading = $state(true);
	let busyProvider = $state<string | null>(null);
	let toast = $state<string | null>(null);
	let errorMsg = $state<string | null>(null);

	function flash(msg: string) {
		toast = msg;
		setTimeout(() => {
			if (toast === msg) toast = null;
		}, 4000);
	}

	async function loadConnectors() {
		loading = true;
		try {
			connectors = await api.listConnectors();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to load connectors';
		} finally {
			loading = false;
		}
	}

	$effect(() => {
		void appState.currentUser;
		loadConnectors();
	});

	$effect(() => {
		if (!browser) return;
		const provider = page.url.searchParams.get('connector');
		const status = page.url.searchParams.get('status');
		const detail = page.url.searchParams.get('detail');
		if (!provider || !status) return;
		if (status === 'connected') {
			flash(`Connected ${provider.charAt(0).toUpperCase() + provider.slice(1)} account successfully!`);
			loadConnectors();
		} else if (status === 'error') {
			errorMsg = `Could not connect ${provider}: ${detail || 'OAuth error'}`;
		}
		const cleanUrl = `${window.location.pathname}`;
		window.history.replaceState({}, '', cleanUrl);
	});

	async function handleConnect(provider: string) {
		busyProvider = provider;
		errorMsg = null;
		try {
			const res = await api.getConnectorAuthorizeUrl(provider);
			if (res.authorize_url) {
				window.location.href = res.authorize_url;
			}
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Unable to start connection';
			busyProvider = null;
		}
	}

	async function handleTest(provider: string) {
		busyProvider = provider;
		errorMsg = null;
		try {
			const res = await api.testConnector(provider);
			if (res.ok) {
				flash(`Connected cleanly to ${res.calendar_summary || res.account_email || provider}`);
			} else {
				errorMsg = res.error || 'Connection test failed';
			}
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Connection test failed';
		} finally {
			busyProvider = null;
		}
	}

	async function handleDisconnect(provider: string) {
		busyProvider = provider;
		errorMsg = null;
		try {
			await api.disconnectConnector(provider);
			flash(`Disconnected ${provider}`);
			await loadConnectors();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to disconnect';
		} finally {
			busyProvider = null;
		}
	}
</script>

<section class="rounded-2xl border border-stone-200/80 bg-white p-5 shadow-2xs dark:border-stone-800 dark:bg-[#1c1c1a]">
	<div class="mb-4 flex flex-wrap items-start justify-between gap-2">
		<div>
			<div class="flex items-center gap-2">
				<Link2 class="h-4 w-4 text-amber-600 dark:text-amber-400" />
				<h2 class="text-sm font-semibold text-stone-900 dark:text-stone-100">
					Connected Accounts (Connectors)
				</h2>
			</div>
			<p class="mt-0.5 text-xs text-stone-500 dark:text-stone-400">
				1-click OAuth connections scoped strictly to <span class="font-medium text-stone-700 dark:text-stone-200">{appState.currentUser}</span> — no passwords or secrets to copy-paste.
			</p>
		</div>
		{#if toast}
			<span class="inline-flex items-center gap-1 rounded-full bg-emerald-100 px-2.5 py-1 text-xs font-medium text-emerald-900 dark:bg-emerald-500/20 dark:text-emerald-300">
				<Check class="h-3.5 w-3.5" />
				{toast}
			</span>
		{/if}
	</div>

	{#if errorMsg}
		<div class="mb-3 rounded-xl border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800 dark:border-red-900/60 dark:bg-red-950/40 dark:text-red-300">
			{errorMsg}
		</div>
	{/if}

	{#if loading}
		<div class="h-20 animate-pulse rounded-xl bg-stone-100 dark:bg-stone-900"></div>
	{:else}
		<div class="space-y-3">
			{#each connectors as conn (conn.provider)}
				<div class="rounded-xl border border-stone-200/80 bg-stone-50/70 p-3.5 dark:border-stone-800 dark:bg-stone-900/50">
					<div class="flex flex-wrap items-center justify-between gap-3">
						<div class="min-w-0 flex-1 space-y-1">
							<div class="flex flex-wrap items-center gap-2">
								<span class="text-sm font-semibold text-stone-900 dark:text-stone-100">
									{conn.display_name}
								</span>
								{#if conn.connected}
									<span class="inline-flex items-center gap-1 rounded-full bg-emerald-100 px-2 py-0.5 text-[11px] font-medium text-emerald-800 dark:bg-emerald-500/20 dark:text-emerald-300">
										<Check class="h-3 w-3" />
										Connected{conn.account_email ? ` · ${conn.account_email}` : ''}
									</span>
								{:else if conn.status === 'needs_reauth'}
									<span class="rounded-full bg-amber-100 px-2 py-0.5 text-[11px] font-medium text-amber-900 dark:bg-amber-500/20 dark:text-amber-300">
										Needs Reconnection
									</span>
								{:else}
									<span class="rounded-full bg-stone-200/80 px-2 py-0.5 text-[11px] font-medium text-stone-600 dark:bg-stone-800 dark:text-stone-400">
										Not connected
									</span>
								{/if}
							</div>
							<p class="text-xs text-stone-500 dark:text-stone-400">
								{conn.description}
							</p>
						</div>

						<div class="flex items-center gap-1.5">
							{#if conn.connected}
								<button
									type="button"
									disabled={busyProvider === conn.provider}
									onclick={() => handleTest(conn.provider)}
									class="inline-flex items-center gap-1 rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-xs font-medium text-stone-700 transition hover:bg-stone-100 disabled:opacity-60 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200 dark:hover:bg-stone-800"
								>
									{#if busyProvider === conn.provider}
										<Loader2 class="h-3.5 w-3.5 animate-spin" />
									{:else}
										<RefreshCw class="h-3.5 w-3.5" />
									{/if}
									<span>Test</span>
								</button>
								<button
									type="button"
									disabled={busyProvider === conn.provider}
									onclick={() => handleDisconnect(conn.provider)}
									class="inline-flex items-center gap-1 rounded-lg border border-red-200 bg-white px-2.5 py-1.5 text-xs font-medium text-red-700 transition hover:bg-red-50 disabled:opacity-60 dark:border-red-900/60 dark:bg-stone-900 dark:text-red-400 dark:hover:bg-red-950/40"
								>
									<Unplug class="h-3.5 w-3.5" />
									<span>Disconnect</span>
								</button>
							{:else}
								<button
									type="button"
									disabled={!conn.configured || busyProvider === conn.provider}
									onclick={() => handleConnect(conn.provider)}
									class="inline-flex items-center gap-1.5 rounded-lg bg-stone-900 px-3 py-1.5 text-xs font-medium text-white transition hover:bg-stone-800 disabled:cursor-not-allowed disabled:opacity-50 dark:bg-amber-500 dark:text-stone-950 dark:hover:bg-amber-400"
								>
									{#if busyProvider === conn.provider}
										<Loader2 class="h-3.5 w-3.5 animate-spin" />
									{:else}
										<ExternalLink class="h-3.5 w-3.5" />
									{/if}
									<span>{conn.status === 'needs_reauth' ? 'Reconnect' : 'Connect'}</span>
								</button>
							{/if}
						</div>
					</div>

					{#if !conn.configured}
						<div class="mt-2.5 rounded-lg border border-amber-200/70 bg-amber-50/70 px-3 py-2 text-[11px] text-amber-950 dark:border-amber-500/25 dark:bg-amber-950/20 dark:text-amber-200">
							<span class="font-semibold">One-time operator setup:</span> Add <code class="font-mono">GOOGLE_OAUTH_CLIENT_ID</code> &amp; <code class="font-mono">GOOGLE_OAUTH_CLIENT_SECRET</code> to OpenBao/env, and register this Authorized Redirect URI in Google Cloud Console:
							<code class="mt-1 block break-all rounded bg-white/80 px-2 py-1 font-mono text-[11px] text-stone-800 dark:bg-stone-950/60 dark:text-stone-200">
								{conn.callback_url}
							</code>
						</div>
					{/if}
				</div>
			{/each}
		</div>
	{/if}
</section>
