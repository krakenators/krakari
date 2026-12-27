<script lang="ts">
	import { browser } from '$app/environment';
	import { page } from '$app/state';
	import {
		Check,
		ExternalLink,
		Link2,
		Loader2,
		RefreshCw,
		Save,
		ShieldCheck,
		SlidersHorizontal,
		Unplug,
		Users
	} from 'lucide-svelte';
	import { api } from '$lib/api/client';
	import { appState } from '$lib/stores/user.svelte';

	interface ConnectorConfig {
		sync_enabled?: boolean;
		sync_mode?: 'label_and_review' | 'label_and_auto' | 'label_only';
		gmail_label?: string;
		gmail_query?: string;
		default_visibility?: string;
		sync_attachments?: boolean;
		drop_promotions?: boolean;
		max_daily_ingests?: number;
		poll_interval_minutes?: number;
	}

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
		config?: ConnectorConfig;
		sync_cursor?: {
			history_id?: string;
			last_synced_at?: string;
			last_ingested_count?: number;
			last_suggested_count?: number;
			last_skipped_count?: number;
			daily_ingest_count?: number;
			last_error?: string | null;
		};
		expires_at?: string | null;
		updated_at: string | null;
	}

	interface SharedConnectorSummary {
		id: string;
		provider: string;
		scope: string;
		label: string | null;
		status: string;
		connected: boolean;
		account_email: string | null;
		config?: ConnectorConfig;
	}

	let connectors = $state<ConnectorItem[]>([]);
	let sharedConnectors = $state<SharedConnectorSummary[]>([]);
	let loading = $state(true);
	let busyProvider = $state<string | null>(null);
	let expandedPolicy = $state<string | null>(null);
	let policyDrafts = $state<Record<string, ConnectorConfig>>({});
	let toast = $state<string | null>(null);
	let errorMsg = $state<string | null>(null);

	function flash(msg: string) {
		toast = msg;
		setTimeout(() => {
			if (toast === msg) toast = null;
		}, 4500);
	}

	async function loadConnectors() {
		loading = true;
		try {
			const [data, shared] = await Promise.all([
				api.listConnectors(),
				api.listSharedConnectors().catch(() => [])
			]);
			connectors = data;
			sharedConnectors = shared;
			const nextDrafts: Record<string, ConnectorConfig> = {};
			for (const c of data) {
				const rawMode = String(c.config?.sync_mode ?? 'label_and_review');
				const mode: ConnectorConfig['sync_mode'] =
					rawMode === 'label_and_auto' || rawMode === 'label_only' ? rawMode : 'label_and_review';
				nextDrafts[c.provider] = {
					sync_enabled: Boolean(c.config?.sync_enabled),
					sync_mode: mode,
					gmail_label: String(c.config?.gmail_label ?? 'Krakari'),
					gmail_query: String(c.config?.gmail_query ?? ''),
					default_visibility: String(c.config?.default_visibility ?? 'private'),
					sync_attachments: c.config?.sync_attachments !== false,
					drop_promotions: c.config?.drop_promotions !== false,
					max_daily_ingests: Number(c.config?.max_daily_ingests ?? 50),
					poll_interval_minutes: Number(c.config?.poll_interval_minutes ?? 15)
				};
			}
			policyDrafts = nextDrafts;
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
		window.history.replaceState({}, '', `${window.location.pathname}`);
	});

	async function handleConnect(provider: string) {
		busyProvider = provider;
		errorMsg = null;
		try {
			const res = await api.getConnectorAuthorizeUrl(provider);
			if (res.authorize_url) window.location.href = res.authorize_url;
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

	async function handleSavePolicy(provider: string) {
		const draft = policyDrafts[provider];
		if (!draft) return;
		busyProvider = provider;
		errorMsg = null;
		try {
			await api.updateConnectorConfig(provider, { ...draft });
			flash(`Saved ${provider} sync policy`);
			await loadConnectors();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to save sync policy';
		} finally {
			busyProvider = null;
		}
	}

	async function handleSyncNow(provider: string) {
		busyProvider = provider;
		errorMsg = null;
		try {
			const res = await api.syncConnectorNow(provider);
			if (!res.ok) {
				errorMsg = res.error || 'Sync failed';
			} else if (res.initialized) {
				flash('Cursor initialized — future matching emails will sync cleanly.');
			} else if (res.skipped === 'label_not_found') {
				errorMsg = res.message || 'Configured Gmail label was not found.';
			} else {
				const parts = [`${res.ingested ?? 0} saved`];
				if (res.suggested) parts.push(`${res.suggested} for review`);
				parts.push(`${res.skipped ?? 0} filtered`);
				flash(`Sync done: ${parts.join(', ')}`);
			}
			await loadConnectors();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Sync failed';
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

	function wizardStep(conn: ConnectorItem): 1 | 2 | 3 {
		if (!conn.connected || conn.status === 'needs_reauth') return 1;
		return 3;
	}

	function fmtSyncMode(mode?: string): string {
		if (mode === 'label_and_auto') return 'Label + Auto-Triage';
		if (mode === 'label_only') return 'Label Only';
		return 'Label + 1-Tap Review';
	}

	function fmtTime(iso?: string | null): string {
		if (!iso) return 'Never';
		try {
			return new Date(iso).toLocaleString();
		} catch {
			return iso;
		}
	}
</script>

<section class="rounded-2xl border border-stone-200/80 bg-white p-5 shadow-2xs dark:border-stone-800 dark:bg-[#1c1c1a]">
	<div class="mb-4 flex flex-wrap items-start justify-between gap-2">
		<div>
			<div class="flex items-center gap-2">
				<Link2 class="h-4 w-4 text-amber-600 dark:text-amber-400" />
				<h2 class="text-sm font-semibold text-stone-900 dark:text-stone-100">
					Connected Accounts (3-State Setup)
				</h2>
			</div>
			<p class="mt-0.5 text-xs text-stone-500 dark:text-stone-400">
				1-click OAuth connections scoped strictly to <span class="font-medium text-stone-700 dark:text-stone-200">{appState.currentUser}</span> — encrypted at rest and protected by the Phase 5B PII Shield.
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
		<div class="h-24 animate-pulse rounded-xl bg-stone-100 dark:bg-stone-900"></div>
	{:else}
		<div class="space-y-3">
			{#each connectors as conn (conn.provider)}
				{@const step = wizardStep(conn)}
				{@const draft = policyDrafts[conn.provider]}
				<div class="rounded-xl border border-stone-200/80 bg-stone-50/70 p-3.5 dark:border-stone-800 dark:bg-stone-900/50">
					<!-- 3-State Stepper Indicator -->
					<div class="mb-3 flex flex-wrap items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wide sm:gap-2">
						<span class="rounded-full px-2 py-0.5 {step >= 1 ? 'bg-amber-100 text-amber-900 dark:bg-amber-500/20 dark:text-amber-300' : 'bg-stone-200 text-stone-500'}">
							1. Connect
						</span>
						<span class="hidden text-stone-300 sm:inline dark:text-stone-700" aria-hidden="true">→</span>
						<span class="rounded-full px-2 py-0.5 {step >= 2 ? 'bg-amber-100 text-amber-900 dark:bg-amber-500/20 dark:text-amber-300' : 'bg-stone-200 text-stone-500 dark:bg-stone-800'}">
							2. Scoped Policy
						</span>
						<span class="hidden text-stone-300 sm:inline dark:text-stone-700" aria-hidden="true">→</span>
						<span class="rounded-full px-2 py-0.5 {step === 3 ? 'bg-emerald-100 text-emerald-800 dark:bg-emerald-500/20 dark:text-emerald-300' : 'bg-stone-200 text-stone-500 dark:bg-stone-800'}">
							3. Active &amp; Healthy
						</span>
					</div>

					<div class="flex flex-wrap items-center justify-between gap-3">
						<div class="min-w-60 flex-1 space-y-1">
							<div class="flex flex-wrap items-center gap-2">
								<span class="text-sm font-semibold text-stone-900 dark:text-stone-100">
									{conn.display_name}
								</span>
								{#if conn.connected}
									<span class="inline-flex items-center gap-1 rounded-full bg-emerald-100 px-2 py-0.5 text-[11px] font-medium text-emerald-800 dark:bg-emerald-500/20 dark:text-emerald-300">
										<Check class="h-3 w-3" />
										Connected{conn.account_email ? ` · ${conn.account_email}` : ''}
									</span>
									{#if !conn.config?.sync_enabled}
										<span class="rounded-full bg-stone-200/80 px-2 py-0.5 text-[11px] font-medium text-stone-600 dark:bg-stone-800 dark:text-stone-400">
											Auto-sync off
										</span>
									{:else}
										<span class="rounded-full bg-amber-100/90 px-2 py-0.5 text-[11px] font-medium text-amber-900 dark:bg-amber-500/20 dark:text-amber-300">
											{fmtSyncMode(conn.config?.sync_mode)}
										</span>
									{/if}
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
							<p class="text-xs text-stone-500 dark:text-stone-400">{conn.description}</p>
							{#if conn.connected && conn.sync_cursor?.last_synced_at}
								<p class="text-[11px] text-stone-500 dark:text-stone-400">
									Last sync: <span class="font-medium text-stone-700 dark:text-stone-300">{fmtTime(conn.sync_cursor.last_synced_at)}</span>
									· Today: {conn.sync_cursor.daily_ingest_count ?? 0}/{conn.config?.max_daily_ingests ?? 50}
									{#if conn.sync_cursor.history_id}
										· Cursor: <code class="font-mono">{conn.sync_cursor.history_id}</code>
									{/if}
								</p>
							{/if}
							{#if conn.sync_cursor?.last_error}
								<p class="text-[11px] text-amber-700 dark:text-amber-400">
									Note: {conn.sync_cursor.last_error}
								</p>
							{/if}
						</div>

						<div class="flex flex-wrap items-center gap-1.5">
							{#if conn.connected}
								<button
									type="button"
									onclick={() => (expandedPolicy = expandedPolicy === conn.provider ? null : conn.provider)}
									class="inline-flex items-center gap-1 rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-xs font-medium text-stone-700 transition hover:bg-stone-100 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200 dark:hover:bg-stone-800"
								>
									<SlidersHorizontal class="h-3.5 w-3.5" />
									<span>Policy</span>
								</button>
								<button
									type="button"
									disabled={busyProvider === conn.provider}
									onclick={() => handleSyncNow(conn.provider)}
									class="inline-flex items-center gap-1 rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-xs font-medium text-stone-700 transition hover:bg-stone-100 disabled:opacity-60 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200 dark:hover:bg-stone-800"
								>
									{#if busyProvider === conn.provider}
										<Loader2 class="h-3.5 w-3.5 animate-spin" />
									{:else}
										<RefreshCw class="h-3.5 w-3.5" />
									{/if}
									<span>Sync Now</span>
								</button>
								<button
									type="button"
									disabled={busyProvider === conn.provider}
									onclick={() => handleTest(conn.provider)}
									class="inline-flex items-center gap-1 rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-xs font-medium text-stone-700 transition hover:bg-stone-100 disabled:opacity-60 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200 dark:hover:bg-stone-800"
								>
									<ShieldCheck class="h-3.5 w-3.5" />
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

					{#if conn.connected && expandedPolicy === conn.provider && draft}
						<div class="mt-3 grid gap-3 border-t border-stone-200/80 pt-3 sm:grid-cols-2 dark:border-stone-800">
							<label class="flex items-center gap-2 text-xs font-medium text-stone-800 sm:col-span-2 dark:text-stone-200">
								<input type="checkbox" bind:checked={draft.sync_enabled} class="rounded border-stone-300 text-amber-600" />
								<span>Enable automated read-only Gmail sync (incremental History ID + PII Shield)</span>
							</label>
							<label class="block space-y-1 sm:col-span-2">
								<span class="text-[11px] font-medium text-stone-600 dark:text-stone-400">Sync Mode</span>
								<select
									bind:value={draft.sync_mode}
									class="w-full rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-xs dark:border-stone-700 dark:bg-stone-950 dark:text-stone-100"
								>
									<option value="label_and_review">Label + 1-Tap Review (Recommended) — labeled auto-saves; unlabeled relevant emails ask first</option>
									<option value="label_and_auto">Label + Auto-Ingest Relevant — labeled + high-signal unlabeled inbox emails auto-save</option>
									<option value="label_only">Label Only (Strictest) — only emails with your Gmail label</option>
								</select>
							</label>
							<label class="block space-y-1">
								<span class="text-[11px] font-medium text-stone-600 dark:text-stone-400">VIP Gmail Label (always auto-saves)</span>
								<input
									type="text"
									bind:value={draft.gmail_label}
									placeholder="Krakari"
									class="w-full rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-xs dark:border-stone-700 dark:bg-stone-950 dark:text-stone-100"
								/>
							</label>
							<label class="block space-y-1">
								<span class="text-[11px] font-medium text-stone-600 dark:text-stone-400">Default Visibility</span>
								<select
									bind:value={draft.default_visibility}
									class="w-full rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-xs dark:border-stone-700 dark:bg-stone-950 dark:text-stone-100"
								>
									<option value="private">Private (only me)</option>
									<option value="parents">Parents</option>
									<option value="household">Household</option>
								</select>
							</label>
							<label class="block space-y-1">
								<span class="text-[11px] font-medium text-stone-600 dark:text-stone-400">Max Daily Ingests (Cost Cap)</span>
								<input
									type="number"
									min="1"
									max="500"
									bind:value={draft.max_daily_ingests}
									class="w-full rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-xs dark:border-stone-700 dark:bg-stone-950 dark:text-stone-100"
								/>
							</label>
							<label class="block space-y-1">
								<span class="text-[11px] font-medium text-stone-600 dark:text-stone-400">Poll Interval (minutes)</span>
								<input
									type="number"
									min="5"
									max="1440"
									bind:value={draft.poll_interval_minutes}
									class="w-full rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-xs dark:border-stone-700 dark:bg-stone-950 dark:text-stone-100"
								/>
							</label>
							<label class="flex items-center gap-2 text-xs text-stone-700 dark:text-stone-300">
								<input type="checkbox" bind:checked={draft.drop_promotions} class="rounded border-stone-300 text-amber-600" />
								<span>Drop newsletters, OTP codes &amp; promotions (0 tokens)</span>
							</label>
							<div class="flex justify-end">
								<button
									type="button"
									disabled={busyProvider === conn.provider}
									onclick={() => handleSavePolicy(conn.provider)}
									class="inline-flex items-center gap-1.5 rounded-lg bg-amber-600 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-amber-700 disabled:opacity-60"
								>
									<Save class="h-3.5 w-3.5" />
									<span>Save Policy</span>
								</button>
							</div>
						</div>
					{/if}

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

		{#if sharedConnectors.length > 0}
			<div class="mt-4 space-y-2 border-t border-stone-200/80 pt-3.5 dark:border-stone-800">
				<div class="flex flex-wrap items-center justify-between gap-2">
					<div class="flex items-center gap-1.5 text-xs font-semibold text-stone-700 dark:text-stone-200">
						<Users class="h-3.5 w-3.5 text-amber-600 dark:text-amber-400" />
						<span>Shared Household Accounts (Active for You)</span>
					</div>
					{#if appState.isAdmin}
						<a
							href="/admin"
							class="text-[11px] font-medium text-amber-700 hover:underline dark:text-amber-400"
						>
							Manage in Admin →
						</a>
					{/if}
				</div>
				<div class="space-y-1.5">
					{#each sharedConnectors as sc (sc.id)}
						<div class="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-stone-200/70 bg-stone-50/70 px-3 py-2 text-xs dark:border-stone-800 dark:bg-stone-900/40">
							<div class="flex min-w-0 flex-wrap items-center gap-1.5">
								<span class="font-medium text-stone-900 dark:text-stone-100">
									{sc.label || sc.account_email || sc.provider}
								</span>
								{#if sc.label && sc.account_email}
									<span class="text-[11px] text-stone-500 dark:text-stone-400">· {sc.account_email}</span>
								{/if}
								<span class="rounded-full bg-amber-100 px-2 py-0.5 text-[10px] font-semibold capitalize text-amber-900 dark:bg-amber-500/20 dark:text-amber-300">
									{sc.scope}
								</span>
							</div>
							<span class="text-[11px] text-stone-500 dark:text-stone-400">
								{sc.connected ? (sc.config?.sync_enabled ? 'Calendar & Auto-Sync Active' : 'Calendar & Chat Active') : sc.status}
							</span>
						</div>
					{/each}
				</div>
			</div>
		{/if}
	{/if}
</section>
